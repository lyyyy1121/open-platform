#!/usr/bin/env python3
"""Regression suite for Composable Agent Spec schemas and 3-pass compiler validator."""

from __future__ import annotations

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "validator"))

import agent_spec_validator as v  # noqa: E402


class AgentSpecValidatorTests(unittest.TestCase):
    def _validate_yaml(self, content: str, extra_files: dict[str, str] | None = None) -> v.Report:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            spec_file = base / "agent.yaml"
            spec_file.write_text(textwrap.dedent(content).lstrip(), encoding="utf-8")
            for rel, body in (extra_files or {}).items():
                target = base / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
            return v.validate_spec_file(spec_file)

    def test_reference_research_agent_validates_strict(self) -> None:
        report = v.validate_spec_file(ROOT / "examples" / "research-agent" / "agent.yaml")
        self.assertTrue(report.is_valid(strict=True), [f.message for f in report.findings])

    def test_removed_params_and_interaction_are_rejected(self) -> None:
        for obsolete_key in ("params: { foo: 1 }", "interaction: { conversational: true }"):
            bad = self._validate_yaml(
                f"""
                spec_version: 1
                name: obsolete-test
                {obsolete_key}
                """
            )
            self.assertFalse(bad.is_valid(), f"Expected {obsolete_key} to be rejected")

    def test_yaml12_unquoted_on_key_is_validated_not_coerced_to_bool(self) -> None:
        bad = self._validate_yaml(
            """
            spec_version: 1
            name: demo
            guardrails:
              policies:
                - name: invalid_phase_narrowing
                  type: rule
                  on: [request:not_allowed]
                  check: { expr: "true" }
                  enforce: { action: deny }
            """
        )
        self.assertFalse(bad.is_valid())
        self.assertTrue(any("on[0]" in f.path for f in bad.errors), bad.errors)

    def test_cross_harness_workflow_and_fanout_isolation_guard(self) -> None:
        # 1. Valid cross-harness workflow (claude-sdk -> codex/claude worktrees -> tool gate -> pi review)
        ok = self._validate_yaml(
            """
            spec_version: 1
            name: cross-harness-pipeline
            tools:
              functions:
                - name: run_ci_gate
                  description: Deterministic verification gate.
                  runtime: command
                  command: ./scripts/verify.sh
                  parameters:
                    type: object
                    properties: {}
            agents:
              - spec_version: 1
                name: planner
                harness: { adapter: claude-sdk }
              - spec_version: 1
                name: impl_codex
                harness: { adapter: codex }
              - spec_version: 1
                name: reviewer_pi
                harness: { adapter: pi }
            workflow:
              _type: sequential
              steps:
                - id: plan
                  agent: planner
                  handoff_schema:
                    type: object
                    required: [subtasks]
                - id: code
                  agent: impl_codex
                  depends_on: [plan]
                  isolation: worktree
                - id: gate
                  tool: run_ci_gate
                  depends_on: [code]
                - id: review
                  agent: reviewer_pi
                  depends_on: [gate]
                  isolation: readonly
            """
        )
        self.assertTrue(ok.is_valid(strict=True), ok.findings)

        # 2. Fanout with shared workspace warns (fails under --strict)
        race = self._validate_yaml(
            """
            spec_version: 1
            name: fanout-race
            agents:
              - { spec_version: 1, name: w1, harness: { adapter: codex } }
              - { spec_version: 1, name: w2, harness: { adapter: claude-sdk } }
            workflow:
              _type: fanout
              steps:
                - { id: s1, agent: w1, isolation: shared }
                - { id: s2, agent: w2, isolation: shared }
            """
        )
        self.assertTrue(race.is_valid(strict=False))
        self.assertFalse(race.is_valid(strict=True))
        self.assertTrue(any("concurrent write races" in w.message for w in race.warnings))

        # 3. Cyclic workflow DAG fails
        cyclic = self._validate_yaml(
            """
            spec_version: 1
            name: wf-cycle
            agents:
              - { spec_version: 1, name: a1 }
            workflow:
              _type: loop
              steps:
                - { id: s1, agent: a1, depends_on: [s2] }
                - { id: s2, agent: a1, depends_on: [s1] }
            """
        )
        self.assertFalse(cyclic.is_valid())
        self.assertTrue(any("cycle detected" in e.message for e in cyclic.errors))

    def test_memory_and_rag_first_class_blocks_and_tool_collisions(self) -> None:
        collision = self._validate_yaml(
            """
            spec_version: 1
            name: mem-rag-collision
            memory:
              provider: mem0
              mount: hybrid
            rag:
              provider: codegraph
              mount: agentic
              sources:
                - { name: repo, index: "cg://workspace" }
            tools:
              functions:
                - name: knowledge_search
                  description: Collides with synthesized agentic RAG tool.
                  callable: pkg.mod.fn
                  parameters:
                    type: object
                    properties: {}
            """
        )
        self.assertFalse(collision.is_valid())
        self.assertTrue(any("reserved by rag(agentic)" in e.message for e in collision.errors), collision.errors)

    def test_top_level_mcp_guardrail_bypass_protection(self) -> None:
        # `copilot` lacks native PreToolUse MCP hooks; forcing proxy_mode='direct' with tool_call guardrails must fail
        bypass = self._validate_yaml(
            """
            spec_version: 1
            name: mcp-bypass-attempt
            harness:
              adapter: copilot
            mcp:
              prod-db:
                type: streamable-http
                url: https://mcp.example.com/db
                extensions:
                  dev.agent-spec:
                    proxy_mode: direct
            guardrails:
              policies:
                - name: block_drops
                  type: rule
                  on: [tool_call]
                  check: { expr: "true" }
                  enforce: { action: ask }
            """
        )
        self.assertFalse(bypass.is_valid())
        self.assertTrue(any("bypass `guardrails`" in e.message for e in bypass.errors), bypass.errors)

    def test_eval_suite_and_external_file_resolution(self) -> None:
        ok = self._validate_yaml(
            """
            spec_version: 1
            name: eval-ext
            models:
              grader:
                name: openai/gpt-5.4-mini
            eval: evals/suite.yaml
            """,
            extra_files={
                "evals/suite.yaml": """
                    dataset: data/cases.jsonl
                    isolation: cow_sandbox
                    matrix:
                      harnesses: [claude-sdk, codex]
                    evaluators:
                      - name: quality
                        type: llm_rubric
                        model: grader
                        rubric: "Check factual accuracy."
                """,
                "evals/data/cases.jsonl": '{"id": "1", "input": "test"}\n',
            },
        )
        self.assertTrue(ok.is_valid(strict=True), ok.findings)

    def test_directory_subagent_and_inline_subagent_isolation(self) -> None:
        leak_attempt = self._validate_yaml(
            """
            spec_version: 1
            name: parent
            agents:
              - spec_version: 1
                name: inline_child
                skills:
                  - skills/parent-skill
            """,
            extra_files={
                "skills/parent-skill/SKILL.md": """
                    ---
                    name: parent-skill
                    description: Parent only.
                    ---
                    Body.
                """
            },
        )
        self.assertFalse(leak_attempt.is_valid())
        self.assertTrue(any("no isolated directory" in f.message for f in leak_attempt.errors))

    def test_vendor_locked_gateway_and_sandbox_checks(self) -> None:
        locked = self._validate_yaml(
            """
            spec_version: 1
            name: cursor-custom-gw
            model:
              name: openai/qwen-coder
              connection:
                base_url: http://10.0.0.10:8000/v1
            harness:
              adapter: cursor
            """
        )
        self.assertFalse(locked.is_valid())
        self.assertTrue(any("locked to its vendor backend" in e.message for e in locked.errors), locked.errors)

        inert_sandbox = self._validate_yaml(
            """
            spec_version: 1
            name: bad-sandbox
            sandbox:
              type: none
              egress_rules: ["GET api.example.com/**"]
            """
        )
        self.assertFalse(inert_sandbox.is_valid())

    def test_atif_fidelity_and_subagent_trajectory_schema(self) -> None:
        raw_schemas, reg = v.load_schema_registry()
        report_ok = v.Report()
        valid_traj = {
            "schema_version": "ATIF-v1.8",
            "agent": {"name": "root", "version": "1.0.0"},
            "extra": {"fidelity": "full_whitebox"},
            "steps": [{"step_id": 1, "source": "user", "message": "hi"}],
            "subagent_trajectories": [
                {
                    "schema_version": "ATIF-v1.8",
                    "session_id": "sess-child-1",
                    "trajectory_id": "traj-child-1",
                    "agent": {"name": "sub", "version": "1.0.0"},
                    "steps": [{"step_id": 1, "source": "agent", "message": "done"}],
                }
            ],
        }
        v.validate_block(valid_traj, "https://agent-spec.dev/schemas/trajectory.schema.json", raw_schemas, reg, "traj", report_ok)
        self.assertTrue(report_ok.is_valid(), report_ok.findings)

        report_bad_fidelity = v.Report()
        invalid_fidelity = dict(valid_traj, extra={"fidelity": "unknown_level"})
        v.validate_block(invalid_fidelity, "https://agent-spec.dev/schemas/trajectory.schema.json", raw_schemas, reg, "traj", report_bad_fidelity)
        self.assertFalse(report_bad_fidelity.is_valid())


if __name__ == "__main__":
    unittest.main()
