#!/usr/bin/env python3
"""Regression suite for Composable Agent Spec schemas and 3-pass validator."""

from __future__ import annotations

import json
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

    def test_policy_variants_rule_function_prompt(self) -> None:
        ok = self._validate_yaml(
            """
            spec_version: 1
            name: policy-demo
            models:
              judge:
                name: openai/gpt-5.4-mini
            guardrails:
              policies:
                - name: r1
                  type: rule
                  on: [tool_call:shell]
                  check: { expr: "args.timeout > 60" }
                  enforce: { action: deny, reason: "timeout too high" }
                - name: f1
                  type: function
                  on: [tool_call]
                  function:
                    path: myorg.guards.rate_limit
                    arguments: { max_calls: 5 }
                - name: p1
                  type: prompt
                  on: [response]
                  model: judge
                  prompt: "Reject responses leaking PII."
                  enforce: { action: llm_self_examine }
            """
        )
        self.assertTrue(ok.is_valid(strict=True), ok.findings)

        missing_prompt = self._validate_yaml(
            """
            spec_version: 1
            name: bad-prompt-policy
            guardrails:
              policies:
                - name: p1
                  type: prompt
                  on: [response]
            """
        )
        self.assertFalse(missing_prompt.is_valid())

    def test_uses_models_and_workflow_dag_cycle_detection(self) -> None:
        cyclic = self._validate_yaml(
            """
            spec_version: 1
            name: wf-agent
            uses:
              - org/security-pack@1.0.0
              - ref: ./local-pack
                override: true
            models:
              planner:
                name: anthropic/claude-sonnet-4-20250514
            workflow:
              _type: sequential
              llm_name: planner
              steps:
                - id: step_a
                  depends_on: [step_b]
                - id: step_b
                  depends_on: [step_a]
            """
        )
        self.assertFalse(cyclic.is_valid())
        self.assertTrue(any("cycle detected" in f.message for f in cyclic.errors), cyclic.errors)

    def test_directory_subagent_and_inline_subagent_isolation(self) -> None:
        # 1. Valid directory-referenced sub-agent
        ok = self._validate_yaml(
            """
            spec_version: 1
            name: orchestrator
            tools:
              agents:
                - name: coder
                  mode: async
                  isolation: worktree
            agents:
              - agents/coder
            """,
            extra_files={
                "agents/coder/agent.yaml": """
                    spec_version: 1
                    name: coder
                    harness:
                      adapter: codex
                    instructions: AGENTS.md
                """,
                "agents/coder/AGENTS.md": "Write minimal, tested diffs.\n",
            },
        )
        self.assertTrue(ok.is_valid(strict=True), ok.findings)

        # 2. Inline sub-agent without its own directory cannot read parent's skills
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
        self.assertTrue(any("no isolated directory" in f.message for f in leak_attempt.errors), leak_attempt.errors)

    def test_duplicate_tool_names_across_builtins_functions_and_agents(self) -> None:
        dup = self._validate_yaml(
            """
            spec_version: 1
            name: dup-tools
            tools:
              builtins: [web_search]
              functions:
                - name: web_search
                  description: Collides with builtin.
                  callable: pkg.mod.fn
                  parameters:
                    type: object
                    properties: {}
            """
        )
        self.assertFalse(dup.is_valid())
        self.assertTrue(any("duplicate tool name" in f.message for f in dup.errors), dup.errors)

    def test_path_traversal_and_mcp_placeholder_rules(self) -> None:
        escaped = self._validate_yaml(
            """
            spec_version: 1
            name: bad-paths
            instructions: ../outside.md
            tools:
              mcp:
                bad-srv:
                  type: stdio
                  command: "${PLUGIN_ROOT}/bin/srv"
            """
        )
        self.assertFalse(escaped.is_valid())
        msgs = [f.message for f in escaped.errors]
        self.assertTrue(any("escapes agent root" in m for m in msgs), msgs)
        self.assertTrue(any("forbidden in 'command'" in m for m in msgs), msgs)

    def test_sandbox_and_harness_capability_checks(self) -> None:
        inert_sandbox = self._validate_yaml(
            """
            spec_version: 1
            name: bad-sandbox
            sandbox:
              type: none
              egress_rules: ["GET api.example.com/**"]
              credential_proxy:
                - host: api.example.com
                  scheme: bearer
                  from_env: API_TOKEN
            """
        )
        self.assertFalse(inert_sandbox.is_valid())
        self.assertEqual(len(inert_sandbox.errors), 2, inert_sandbox.errors)

        mismatch = self._validate_yaml(
            """
            spec_version: 1
            name: wrong-model-family
            model:
              name: openai/gpt-5.4
            harness:
              adapter: claude-sdk
            guardrails:
              policies:
                - name: p_llm
                  type: rule
                  on: [llm_request]
                  check: { expr: "true" }
                  enforce: { action: allow }
            """
        )
        self.assertFalse(mismatch.is_valid())
        self.assertTrue(any("incompatible with harness 'claude-sdk'" in f.message for f in mismatch.errors))
        self.assertEqual(len(mismatch.warnings), 1, mismatch.warnings)

    def test_function_tool_and_atif_subagent_trajectory_schemas(self) -> None:
        raw_schemas, reg = v.load_schema_registry()
        report = v.Report()
        # Missing trajectory_id & session_id on embedded subagent trajectory must fail
        bad_traj = {
            "schema_version": "ATIF-v1.8",
            "agent": {"name": "root", "version": "1.0.0"},
            "steps": [{"step_id": 1, "source": "user", "message": "hi"}],
            "subagent_trajectories": [
                {
                    "schema_version": "ATIF-v1.8",
                    "agent": {"name": "sub", "version": "1.0.0"},
                    "steps": [{"step_id": 1, "source": "agent", "message": "done"}],
                }
            ],
        }
        v.validate_block(bad_traj, "https://agent-spec.dev/schemas/trajectory.schema.json", raw_schemas, reg, "traj", report)
        self.assertFalse(report.is_valid())

        # Client function tool with callable must fail
        report_fn = v.Report()
        bad_fn = {
            "name": "ask_browser",
            "description": "Runs in client.",
            "runtime": "client",
            "callable": "should.not.be.set",
            "parameters": {"type": "object", "properties": {}},
        }
        v.validate_block(bad_fn, "https://agent-spec.dev/schemas/function-tool.schema.json", raw_schemas, reg, "fn", report_fn)
        self.assertFalse(report_fn.is_valid())


if __name__ == "__main__":
    unittest.main()
