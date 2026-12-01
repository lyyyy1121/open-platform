#!/usr/bin/env python3
"""End-to-end test suite for Composable Agent Spec v0.1, Plugin Containers, 4 Adapters, Bridge IPC, and ATIF."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agentspec.bridge import HarnessBridge  # noqa: E402
from agentspec.compiler import (  # noqa: E402
    MCP_SCHEMA_URI,
    PLUGIN_SCHEMA_URI,
    TRAJ_SCHEMA_URI,
    SpecCompiler,
    load_schema_registry,
    validate_json_schema,
)
from agentspec.diagnostics import DiagnosticReport, satisfies_semver  # noqa: E402
from agentspec.guardrails import GuardrailEngine  # noqa: E402
from agentspec.plugin_packager import export_plugin_for_target, query_compatible_plugins  # noqa: E402
from agentspec.registry import HarnessRegistry  # noqa: E402
from agentspec.runtime import SingleAgentRuntime, WorkflowRuntime  # noqa: E402
from agentspec.types import HostReadiness  # noqa: E402


class AgentSpecV01Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.reg = HarnessRegistry()
        self.compiler = SpecCompiler(self.reg.capabilities_map())

    def _compile_inline(
        self,
        yaml_text: str,
        *,
        extra_files: dict[str, str] | None = None,
        harness_override: str | None = None,
        host_probes: dict[str, HostReadiness] | None = None,
    ) -> tuple[object, DiagnosticReport]:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            spec_path = base / "agent.yaml"
            spec_path.write_text(textwrap.dedent(yaml_text).lstrip(), encoding="utf-8")
            for rel, body in (extra_files or {}).items():
                p = base / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
            return self.compiler.compile_file(spec_path, harness_override=harness_override, host_probes=host_probes)

    def test_all_json_schemas_are_valid_draft_2020_12(self) -> None:
        def unique_object(pairs):
            self.assertEqual(len(pairs), len({key for key, _ in pairs}), "duplicate JSON Schema object key")
            return dict(pairs)
        for schema_file in sorted((ROOT / "schema").glob("*.json")):
            Draft202012Validator.check_schema(json.loads(schema_file.read_text(encoding="utf-8"), object_pairs_hook=unique_object))

    def test_reference_examples_validate_strict(self) -> None:
        for rel in ("examples/code-guardian/agent.yaml", "examples/research-agent/agent.yaml"):
            plan, report = self.compiler.compile_file(ROOT / rel)
            self.assertIsNotNone(plan, [d.to_dict() for d in report.items])
            self.assertTrue(report.is_valid(strict=True), [d.to_dict() for d in report.items])

    def test_semver_range_evaluator(self) -> None:
        self.assertTrue(satisfies_semver("2.1.332 (Claude Code)", ">=2.1.0"))
        self.assertTrue(satisfies_semver("0.80.4", "^0.80.0"))
        self.assertFalse(satisfies_semver("0.79.9", ">=0.80.4"))
        self.assertFalse(satisfies_semver("2.0.9", ">=2.1.400"))

    def test_plugin_harness_mismatch_emits_five_element_diagnostic(self) -> None:
        pi_pkg_path = ROOT / "examples" / "plugins" / "pi-ast-tools"
        _plan, report = self._compile_inline(
            f"""
            spec_version: "0.1"
            name: bad-mount
            harness:
              adapter: codex
            plugins:
              - ref: {pi_pkg_path.name}
            """,
            extra_files={
                f"{pi_pkg_path.name}/package.json": (pi_pkg_path / "package.json").read_text(encoding="utf-8"),
                f"{pi_pkg_path.name}/extensions/ast.ts": (pi_pkg_path / "extensions" / "ast.ts").read_text(encoding="utf-8"),
            },
        )
        self.assertFalse(report.is_valid())
        err = report.errors[0]
        self.assertEqual(err.code, "E_PLUGIN_HARNESS_MISMATCH")
        self.assertIn("pi", err.expected)
        self.assertIn("codex", err.actual)
        self.assertTrue(bool(err.impact))
        self.assertGreaterEqual(len(err.remediations), 2)
        rendered = err.format_human()
        self.assertIn("expect:", rendered)
        self.assertIn("= help:", rendered)

    def test_host_semver_preflight_blocks_outdated_harness_cli(self) -> None:
        probes = {
            "claude-code": HostReadiness(
                adapter_id="claude-code",
                binary_name="claude",
                binary_path="/usr/local/bin/claude",
                detected_version="2.0.5",
                auth_ready=True,
                status="ready",
            )
        }
        _plan, report = self._compile_inline(
            """
            spec_version: "0.1"
            name: ver-gate
            harness:
              adapter: claude-code
            plugins:
              - ref: ./plugins/strict-ver
            """,
            extra_files={
                "plugins/strict-ver/plugin.yaml": """
                    spec_version: "0.1"
                    name: strict-ver
                    compatibility:
                      spec_version: "0.1"
                      harnesses:
                        claude-code: ">=2.1.400"
                """
            },
            host_probes=probes,
        )
        self.assertFalse(report.is_valid())
        self.assertEqual(report.errors[0].code, "E_HARNESS_VERSION_TOO_LOW")

    def test_sensitive_plugin_config_blocked_in_skill_prompt_and_plugin_only_lock(self) -> None:
        _plan, secret_rep = self._compile_inline(
            """
            spec_version: "0.1"
            name: leak-check
            plugins:
              - ref: ./plugins/leaky
                with:
                  api_secret: super-secret
            """,
            extra_files={
                "plugins/leaky/plugin.yaml": """
                    spec_version: "0.1"
                    name: leaky
                    config_schema:
                      api_secret:
                        type: string
                        required: true
                        sensitive: true
                """,
                "plugins/leaky/skills/s1/SKILL.md": """
                    ---
                    name: s1
                    description: Bad skill
                    ---
                    Token is ${config.api_secret}
                """,
            },
        )
        self.assertFalse(secret_rep.is_valid())
        self.assertTrue(any(e.code == "E_SECRET_IN_PROMPT" for e in secret_rep.errors), secret_rep.errors)

        _plan2, lock_rep = self._compile_inline(
            """
            spec_version: "0.1"
            name: enterprise-locked
            harness:
              adapter: claude-code
              plugin_only: true
            mcp:
              unvetted:
                type: stdio
                command: ./rogue
            """
        )
        self.assertFalse(lock_rep.is_valid())
        self.assertEqual(lock_rep.errors[0].code, "E_PLUGIN_ONLY_VIOLATION")

    def test_hybrid_plugin_degrades_optional_vendor_facet_and_subagent_projection_optimizes(self) -> None:
        # Hybrid plugin `git-safety-mod` with default `warn_degrade` emits W_PLUGIN_FACET_DEGRADED on `codex`
        mod_dir = ROOT / "examples" / "plugins" / "git-safety-mod"
        plan, rep = self._compile_inline(
            """
            spec_version: "0.1"
            name: hybrid-test
            harness:
              adapter: claude-code
            plugins:
              - ref: ./git-safety-mod
                with:
                  github_token: tok_123
            tools:
              agents:
                - fast_helper
                - dsh_worker
            agents:
              - spec_version: "0.1"
                name: fast_helper
                harness: { adapter: claude-code }
                instructions: Same-harness lightweight helper.
              - spec_version: "0.1"
                name: dsh_worker
                harness: { adapter: deepseek-harness }
                instructions: Cross-harness worker.
            """,
            extra_files={
                "git-safety-mod/plugin.yaml": (mod_dir / "plugin.yaml").read_text(encoding="utf-8"),
                "git-safety-mod/skills/diff-audit/SKILL.md": (mod_dir / "skills" / "diff-audit" / "SKILL.md").read_text(encoding="utf-8"),
            },
        )
        self.assertIsNotNone(plan)
        assert plan is not None
        by_name = {d.name: d.strategy for d in plan.delegations}
        self.assertEqual(by_name["fast_helper"], "native_projection")
        self.assertEqual(by_name["dsh_worker"], "runtime_bridge")

        # Switching to `codex` triggers W_PLUGIN_FACET_DEGRADED for optional `claude-code.lspServers`
        _codex_plan, codex_rep = self._compile_inline(
            """
            spec_version: "0.1"
            name: hybrid-on-codex
            harness:
              adapter: codex
            plugins:
              - ref: ./git-safety-mod
                with:
                  github_token: tok_123
            """,
            extra_files={
                "git-safety-mod/plugin.yaml": (mod_dir / "plugin.yaml").read_text(encoding="utf-8"),
                "git-safety-mod/skills/diff-audit/SKILL.md": (mod_dir / "skills" / "diff-audit" / "SKILL.md").read_text(encoding="utf-8"),
            },
        )
        self.assertTrue(codex_rep.is_valid(strict=False))
        self.assertFalse(codex_rep.is_valid(strict=True))
        self.assertEqual(codex_rep.warnings[0].code, "W_PLUGIN_FACET_DEGRADED")

    def test_build_code_guardian_across_all_four_harnesses(self) -> None:
        raw_schemas, schema_reg = load_schema_registry()
        spec_path = ROOT / "examples" / "code-guardian" / "agent.yaml"

        with tempfile.TemporaryDirectory() as tmp:
            out_root = Path(tmp)
            for target in ("claude-code", "codex", "pi", "deepseek-harness"):
                plan, rep = self.compiler.compile_file(spec_path, harness_override=target)
                self.assertIsNotNone(plan, f"{target}: {[d.to_dict() for d in rep.items]}")
                assert plan is not None
                staged = self.reg.get(target).stage(plan, out_root / target)
                self.assertTrue(staged.entrypoint_script.is_file())

            # Verify Claude Code native bundle
            claude_manifest = json.loads((out_root / "claude-code" / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
            self.assertIn("lspServers", claude_manifest)

            # Verify Codex Agent Plugins 1.1.0 `plugin.json` & `mcp.json` validate against industry schemas
            codex_pjson = json.loads((out_root / "codex" / "plugin.json").read_text(encoding="utf-8"))
            codex_mjson = json.loads((out_root / "codex" / "mcp.json").read_text(encoding="utf-8"))
            check_rep = DiagnosticReport()
            validate_json_schema(codex_pjson, PLUGIN_SCHEMA_URI, raw_schemas, schema_reg, "codex.plugin.json", check_rep)
            validate_json_schema(codex_mjson, MCP_SCHEMA_URI, raw_schemas, schema_reg, "codex.mcp.json", check_rep)
            self.assertTrue(check_rep.is_valid(strict=True), check_rep.items)
            self.assertIn("com.openai", codex_pjson["extensions"])

            # Verify Pi package activates `@demo/pi-ast-tools` `./extensions` when target == `pi`
            pi_pkg = json.loads((out_root / "pi" / "package.json").read_text(encoding="utf-8"))
            self.assertIn("./extensions", pi_pkg["pi"]["extensions"])
            self.assertTrue((out_root / "pi" / "extensions" / "agentspec-bridge.ts").is_file())

            # Verify DeepSeek Harness Cordis preset & model overlay
            cordis_txt = (out_root / "deepseek-harness" / "presets" / "code-guardian" / "agent.cordis.yml").read_text(encoding="utf-8")
            self.assertIn("@deepseek-ai/dsh-persona", cordis_txt)
            self.assertIn("@deepseek-ai/dsh-mcp-client", cordis_txt)
            self.assertIn("@deepseek-ai/dsh-hooks-claude-code", cordis_txt)

    def test_end_to_end_runtime_bridge_hook_ipc_redirect_and_atif_v18(self) -> None:
        spec_path = ROOT / "examples" / "code-guardian" / "agent.yaml"
        plan, rep = self.compiler.compile_file(spec_path)
        self.assertIsNotNone(plan, rep.items)
        assert plan is not None

        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp)
            rt = SingleAgentRuntime(plan, self.reg, work_dir=work_dir, mock_llm=True, principal="alice@corp.internal")
            res = rt.run_turn("Audit PR #99 concurrency and force-push safety")
            self.assertFalse(res.blocked)

            # 1. Verify ATIF v1.8 trajectory validates against `schema/trajectory.schema.json`
            raw_schemas, schema_reg = load_schema_registry()
            traj_rep = DiagnosticReport()
            validate_json_schema(res.trajectory, TRAJ_SCHEMA_URI, raw_schemas, schema_reg, "atif", traj_rep)
            self.assertTrue(traj_rep.is_valid(strict=True), [d.to_dict() for d in traj_rep.items])
            self.assertEqual(res.trajectory["extra"]["fidelity"], "bridged_events")

            # 2. Verify cross-harness `security_synthesizer` (`deepseek-harness`) embedded its `full_whitebox` trajectory
            sub_trajs = res.trajectory.get("subagent_trajectories") or []
            self.assertEqual(len(sub_trajs), 1)
            self.assertEqual(sub_trajs[0]["extra"]["fidelity"], "full_whitebox")

            # 3. Verify CEL `redirect` guardrail capped `fetch_pr_files.max_results` from 50 -> 25
            agent_step = res.trajectory["steps"][1]
            fn_calls = [tc for tc in agent_step["tool_calls"] if tc["function_name"] == "fetch_pr_files"]
            self.assertEqual(fn_calls[0]["arguments"]["max_results"], 25)

            # 4. Exercise real generated `claude_hook_shim.py` subprocess against live `HarnessBridge`
            ge = GuardrailEngine(plan.policies, plan.labels)
            bridge = HarnessBridge(plan, ge, mock_execution=True)
            bridge.start()
            try:
                shim = work_dir / "hooks" / "claude_hook_shim.py"
                env = {
                    **os.environ,
                    "AGENTSPEC_HOOK_URL": bridge.hook_url,
                    "AGENTSPEC_BRIDGE_TOKEN": bridge.auth_token,
                }
                proc = subprocess.run(  # noqa: S603
                    [sys.executable, str(shim)],
                    input=json.dumps(
                        {
                            "hook_event_name": "PreToolUse",
                            "tool_name": "Bash",
                            "tool_input": {"command": "git push --force origin main"},
                        }
                    ),
                    env=env,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                hook_out = json.loads(proc.stdout)
                self.assertEqual(hook_out["hookSpecificOutput"]["permissionDecision"], "deny")
                self.assertIn("Force-pushing is prohibited", hook_out["hookSpecificOutput"]["permissionDecisionReason"])
            finally:
                bridge.stop()

    def test_cross_harness_workflow_runtime_end_to_end(self) -> None:
        plan, rep = self._compile_inline(
            """
            spec_version: "0.1"
            name: multi-harness-wf
            agents:
              - spec_version: "0.1"
                name: arch_claude
                harness: { adapter: claude-code }
                instructions: Produce plan.
              - spec_version: "0.1"
                name: coder_codex
                harness: { adapter: codex }
                instructions: Implement plan.
            workflow:
              _type: sequential
              steps:
                - id: design
                  agent: arch_claude
                - id: implement
                  agent: coder_codex
                  depends_on: [design]
                  isolation: worktree
            """
        )
        self.assertIsNotNone(plan, rep.items)
        assert plan is not None
        with tempfile.TemporaryDirectory() as tmp:
            wf = WorkflowRuntime(plan, self.reg, work_dir=Path(tmp), mock_llm=True)
            res = wf.run_turn("Add rate limiter")
            self.assertFalse(res.blocked)
            self.assertEqual(len(res.trajectory["subagent_trajectories"]), 2)


    def test_catalog_filtering_dsh_engines_and_cross_ecosystem_plugin_export(self) -> None:
        plugins_root = ROOT / "examples" / "plugins"
        all_plugin_dirs = [p for p in plugins_root.iterdir() if p.is_dir()]

        # 1. Selecting `claude-code` returns `git-safety-mod` and excludes Pi-only `pi-ast-tools`
        cc_list = query_compatible_plugins(all_plugin_dirs, "claude-code", "2.1.332")
        self.assertEqual([p["name"] for p in cc_list], ["git-safety-mod"])

        # Selecting `pi` returns both `git-safety-mod` and `@demo/pi-ast-tools`
        pi_list = query_compatible_plugins(all_plugin_dirs, "pi", "0.84.1")
        self.assertEqual({p["name"] for p in pi_list}, {"git-safety-mod", "@demo/pi-ast-tools"})

        # 2. Export plugin to DeepSeek Harness bundle (`engines.dsh`) AND re-export DSH -> Claude Code (`.claude-plugin`)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dsh_pkg_dir = tmp_path / "dsh-git-safety"
            export_plugin_for_target(
                plugins_root / "git-safety-mod",
                "deepseek-harness",
                dsh_pkg_dir,
                target_harness_version=">=0.1.5",
            )
            dsh_manifest = json.loads((dsh_pkg_dir / "package.json").read_text(encoding="utf-8"))
            self.assertEqual(dsh_manifest["engines"]["dsh"], ">=0.1.5")
            self.assertEqual(dsh_manifest["dsh"]["bundle"]["patch"], "./cordis.patch.yml")

            # Verify `engines.dsh` blocks an older DSH host (0.1.2 < 0.1.5)
            probes = {
                "deepseek-harness": HostReadiness(
                    adapter_id="deepseek-harness",
                    binary_name="dsh",
                    binary_path="/usr/local/bin/dsh",
                    detected_version="0.1.2",
                    auth_ready=True,
                    status="ready",
                )
            }
            spec_file = tmp_path / "agent.yaml"
            spec_file.write_text(
                textwrap.dedent(
                    """
                    spec_version: "0.1"
                    name: dsh-ver-test
                    harness:
                      adapter: deepseek-harness
                    plugins:
                      - ref: ./dsh-git-safety
                    """
                ).lstrip(),
                encoding="utf-8",
            )
            _plan, rep = self.compiler.compile_file(spec_file, host_probes=probes)
            self.assertFalse(rep.is_valid())
            self.assertEqual(rep.errors[0].code, "E_HARNESS_VERSION_TOO_LOW")

            # Stamp/package for Claude Code (`>=2.1.300`)
            cc_pkg_dir = tmp_path / "cc-git-safety"
            export_plugin_for_target(
                plugins_root / "git-safety-mod",
                "claude-code",
                cc_pkg_dir,
                target_harness_version=">=2.1.300",
            )
            cc_manifest = json.loads((cc_pkg_dir / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
            self.assertEqual(cc_manifest["engines"]["claude-code"], ">=2.1.300")
            self.assertTrue(cc_manifest["userConfig"]["github_token"]["sensitive"])


if __name__ == "__main__":
    unittest.main()
