"""Regressions for executable contracts. No vendor CLI or paid API is invoked."""

import json
import os
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import yaml

from agentspec.bridge import HarnessBridge, InMemoryStoreProvider
from agentspec.compiler import SpecCompiler
from agentspec.execution import (
    ExecutionUnsupported,
    execution_issues,
    require_execution,
)
from agentspec.guardrails import GuardrailEngine, evaluate_cel_subset
from agentspec.plugin_packager import export_plugin_for_target
from agentspec.registry import HarnessRegistry
from agentspec.runtime import SingleAgentRuntime
from agentspec.trajectory import ATIFEmitter
from agentspec.types import ExecutorEvent


def rule(name, expression, action, **enforce):
    return {
        "name": name,
        "type": "rule",
        "on": ["tool_call"],
        "check": {"expr": expression},
        "enforce": {"action": action, **enforce},
    }


def function(name="work", **binding):
    return {
        "name": name,
        "description": "test",
        "runtime": "server",
        "callable": "absent_agentspec_test_module.work",
        "parameters": {
            "type": "object",
            "properties": {"n": {"type": "integer"}},
            "required": ["n"],
            "additionalProperties": False,
        },
        **binding,
    }


class ExecutionContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.reg = HarnessRegistry()
        self.compiler = SpecCompiler(self.reg.capabilities_map())

    def compile(self, **fields):
        doc = {
            "spec_version": "0.1",
            "name": "test",
            "harness": {"adapter": "codex"},
            **fields,
        }
        path = self.root / "agent.yaml"
        path.write_text(yaml.safe_dump(doc), encoding="utf-8")
        return self.compiler.compile_file(path)

    def valid(self, **fields):
        plan, report = self.compile(**fields)
        self.assertTrue(
            report.is_valid(strict=True), [d.to_dict() for d in report.items]
        )
        self.assertIsNotNone(plan)
        return plan

    def package(self, name, **fields):
        folder = self.root / name
        folder.mkdir(exist_ok=True)
        doc = {"spec_version": "0.1", "name": name, "version": "1.0.0", **fields}
        (folder / "plugin.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
        return folder

    def bridge(self, plan, **kwargs):
        return HarnessBridge(
            plan, GuardrailEngine(plan.policies, plan.labels), **kwargs
        )

    def test_dependencies_are_checked_independent_of_mount_order(self):
        self.package("a", dependencies={"b": ">=2.0.0"})
        self.package("b")
        for mounts in (["./a", "./b"], ["./b", "./a"]):
            with self.subTest(mounts=mounts):
                plan, report = self.compile(plugins=mounts)
                self.assertIsNone(plan)
                self.assertIn("E_PLUGIN_DEP_CONFLICT", [d.code for d in report.errors])
        self.package("b", version="2.1.0")
        for mounts in (["./a", "./b"], ["./b", "./a"]):
            self.valid(plugins=mounts)

    def test_missing_disabled_and_skipped_dependencies_fail(self):
        self.package("a", dependencies={"b": ">=1.0.0"})
        self.package("b", compatibility={"harnesses": {"pi": "*"}})
        for mounts in (
            ["./a"],
            ["./a", {"ref": "./b", "enabled": False}],
            ["./a", {"ref": "./b", "on_mismatch": "skip"}],
        ):
            _, report = self.compile(plugins=mounts)
            self.assertIn("E_PLUGIN_DEP_MISSING", [d.code for d in report.errors])

    def test_unknown_harness_is_rejected(self):
        for adapter in ("not-installed", "acp:unregistered"):
            _, report = self.compile(harness={"adapter": adapter})
            self.assertIn("E_HARNESS_UNREGISTERED", [d.code for d in report.errors])

    def test_default_model_has_one_authority(self):
        first = {"name": "openai/first"}
        plan = self.valid(models={"default": first})
        self.assertEqual(plan.default_model, first)
        self.assertEqual(plan.model_pool["default"], first)
        self.valid(model=first, models={"default": first})
        _, report = self.compile(
            model=first, models={"default": {"name": "openai/second"}}
        )
        self.assertIn("E_MODEL_DEFAULT_CONFLICT", [d.code for d in report.errors])

    def test_native_sandbox_requirement_is_not_unconditionally_satisfied(self):
        self.package("a", compatibility={"required_capabilities": ["native_sandbox"]})
        _, report = self.compile(plugins=["./a"])
        self.assertIn("E_CAPABILITY_UNSUPPORTED", [d.code for d in report.errors])

    def test_plugin_file_callable_uses_its_own_root_and_executes(self):
        folder = self.package(
            "a", tools={"functions": [function(callable="./tools/work.py:run")]}
        )
        (folder / "tools").mkdir()
        (folder / "tools/work.py").write_text(
            "def run(n): return n + 1\n", encoding="utf-8"
        )
        plan = self.valid(plugins=["./a"])
        self.assertEqual(plan.functions[0].source_root.resolve(), folder.resolve())
        dec, out, _ = self.bridge(plan).call_tool("work", {"n": 3})
        self.assertEqual(dec.action, "allow")
        self.assertEqual(out, 4)

    def test_skill_auxiliary_files_survive_build_and_export(self):
        folder = self.package("a")
        skill = folder / "skills/demo"
        (skill / "scripts").mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Test\n---\nRun scripts/helper.py\n",
            encoding="utf-8",
        )
        (skill / "scripts/helper.py").write_text("print('test')\n", encoding="utf-8")
        plan = self.valid(plugins=["./a"])
        for target in self.reg.primary_targets():
            output = self.root / target
            self.reg.get(target).stage(plan, output)
            self.assertEqual(
                (output / "skills/demo/scripts/helper.py").read_text(),
                "print('test')\n",
            )
        output = self.root / "export"
        export_plugin_for_target(folder, "claude-code", output)
        self.assertTrue((output / "skills/demo/scripts/helper.py").is_file())

    def test_readonly_memory_cannot_be_written_even_by_direct_call(self):
        plan = self.valid(memory={"provider": "builtin", "write_policy": "readonly"})
        bridge = self.bridge(plan)
        self.assertEqual([t["name"] for t in bridge.tool_schemas()], ["memory_recall"])
        for name, args in (
            ("memory_store", {"content": "secret"}),
            ("memory_forget", {"query": ""}),
        ):
            dec, _, _ = bridge.call_tool(name, args)
            self.assertEqual(dec.action, "deny")
        self.assertEqual(bridge.memory.recall("secret"), [])

    def test_memory_mount_controls_direct_tool_availability(self):
        plan = self.valid(memory={"provider": "builtin", "mount": "auto_inject"})
        self.assertEqual(
            self.bridge(plan).call_tool("memory_store", {"content": "x"})[0].action,
            "deny",
        )

    def test_provider_configuration_never_silently_falls_back(self):
        for fields in (
            {"memory": {"provider": "mem0"}},
            {"memory": {"provider": "builtin", "scopes": ["per_user"]}},
            {
                "rag": {
                    "provider": "real",
                    "sources": [{"name": "a", "index": "kb://a"}],
                }
            },
        ):
            plan = self.valid(**fields)
            with self.assertRaises(ValueError):
                self.bridge(plan)
            with self.assertRaises(ExecutionUnsupported):
                require_execution(plan)

    def test_explicit_memory_binding_is_used(self):
        plan = self.valid(
            memory={"provider": "external", "write_policy": "explicit_tool"}
        )
        store = InMemoryStoreProvider()
        bridge = self.bridge(plan, memory_provider=store)
        bridge.call_tool("memory_store", {"content": "saved"})
        self.assertEqual(store.recall("saved"), ["saved"])

    def test_prompt_judge_and_unknown_actions_fail_closed(self):
        policies = [
            {"name": "judge", "type": "prompt", "on": ["request"], "prompt": "check"}
        ]
        plan = self.valid(guardrails={"policies": policies})
        self.assertEqual(
            GuardrailEngine(plan.policies, {}).evaluate("request").action, "deny"
        )
        for action in ("invoke_action", "llm_self_examine"):
            plan = self.valid(guardrails={"policies": [rule("p", "true", action)]})
            self.assertEqual(
                GuardrailEngine(plan.policies, {}).evaluate("tool_call").action, "deny"
            )

    def test_redirect_is_rechecked_in_both_policy_orders(self):
        deny = rule("limit", "args.n > 10", "deny")
        redirect = rule("change", "true", "redirect", params={"n": 100})
        for policies in ([deny, redirect], [redirect, deny]):
            plan = self.valid(guardrails={"policies": policies})
            decision = GuardrailEngine(plan.policies, {}).evaluate(
                "tool_call", args={"n": 1}
            )
            self.assertEqual(decision.action, "deny")

    def test_original_deny_cannot_be_erased_by_redirect(self):
        policies = [
            rule("fix", "true", "redirect", params={"n": 1}),
            rule("deny", "args.n > 10", "deny"),
        ]
        plan = self.valid(guardrails={"policies": policies})
        self.assertEqual(
            GuardrailEngine(plan.policies, {})
            .evaluate("tool_call", args={"n": 100})
            .action,
            "deny",
        )

    def test_conflicting_redirect_rules_fail_closed(self):
        plan = self.valid(
            guardrails={
                "policies": [
                    rule("one", "true", "redirect", params={"n": 1}),
                    rule("two", "true", "redirect", params={"n": 2}),
                ]
            }
        )
        self.assertEqual(
            GuardrailEngine(plan.policies, {})
            .evaluate("tool_call", args={"n": 2})
            .action,
            "deny",
        )

    def test_cel_translation_preserves_literals(self):
        self.assertTrue(
            evaluate_cel_subset(
                'args.value == "true && false!" && !false',
                {"args": {"value": "true && false!"}},
            )
        )

    def test_harness_controls_can_use_the_default_registered_adapter(self):
        plan = self.valid(harness={"timeout": 5})
        self.assertEqual(plan.adapter_id, "omnigent")
        self.assertEqual(plan.timeout, 5)

    def test_parent_record_policy_redacts_embedded_child_trajectory(self):
        plan = self.valid(
            trajectory={
                "record": ["steps", "subagent_trajectories"],
                "redact": ["SECRET"],
            }
        )
        child = ATIFEmitter(replace(plan, trajectory={}))
        child.record_turn_events(
            [
                ExecutorEvent(kind="reasoning", text="SECRET"),
                ExecutorEvent(kind="turn_complete", text="SECRET"),
            ]
        )
        parent = ATIFEmitter(plan)
        parent.record_turn_events(
            [
                ExecutorEvent(
                    kind="tool_result", subagent_trajectory=child.build_document()
                )
            ]
        )
        rendered = json.dumps(parent.build_document())
        self.assertNotIn("SECRET", rendered)
        self.assertNotIn("reasoning_content", rendered)

    def test_result_policy_failure_does_not_release_output(self):
        pol = rule("broken", "missing.call()", "deny")
        pol["on"] = ["tool_result"]
        plan = self.valid(guardrails={"policies": [pol]})
        self.assertEqual(
            GuardrailEngine(plan.policies, {})
            .evaluate("tool_result", result="secret")
            .action,
            "deny",
        )

    def test_tools_never_report_fake_success(self):
        http_fn = function("http", runtime="http", url="https://example.invalid")
        http_fn.pop("callable")
        plan = self.valid(
            tools={"functions": [function(), http_fn], "builtins": ["builtin"]}
        )
        bridge = self.bridge(plan)
        for name in ("work", "http", "builtin", "undeclared"):
            result = bridge.handle_mcp_rpc(
                {
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": {"n": 3}},
                }
            )
            self.assertTrue(result["result"]["isError"])
            self.assertNotIn("simulated_ok", json.dumps(result))

    def test_tool_arguments_checked_before_and_after_redirect(self):
        redirect = rule("bad", "true", "redirect", params={"n": "invalid"})
        plan = self.valid(
            tools={"functions": [function()]}, guardrails={"policies": [redirect]}
        )
        bridge = self.bridge(plan)
        with patch.object(bridge, "_execute_function_or_builtin") as execute:
            for args in ({}, {"n": "invalid"}, {"n": 3}):
                self.assertEqual(bridge.call_tool("work", args)[0].action, "deny")
            execute.assert_not_called()

    def test_mock_tools_never_import_or_execute_host_code(self):
        plan = self.valid(tools={"functions": [function()]})
        bridge = self.bridge(plan, mock_execution=True)
        with patch("agentspec.bridge.importlib.import_module") as load:
            dec, out, _ = bridge.call_tool("work", {"n": 3})
            load.assert_not_called()
        self.assertEqual(out["status"], "mock")

    def test_gateway_request_is_rejected_before_tools_disappear(self):
        plan = self.valid(
            mcp={"ext": {"type": "stdio", "command": "unused"}},
            guardrails={"mcp_enforcement": "gateway"},
        )
        self.assertTrue(plan.mcp_servers[0].via_gateway)
        with self.assertRaisesRegex(ValueError, "gateway"):
            self.bridge(plan)
        with self.assertRaisesRegex(ExecutionUnsupported, "gateway"):
            require_execution(plan)

    def test_unresolved_plugins_cannot_run_even_without_strict_validation(self):
        plan, report = self.compile(plugins=["corp/unresolved@1.0.0"])
        self.assertIsNotNone(plan)
        self.assertTrue(report.is_valid(strict=False))
        with self.assertRaisesRegex(ExecutionUnsupported, "resolution"):
            require_execution(plan)

    def test_native_tool_policies_require_verified_interception(self):
        plan = self.valid(guardrails={"policies": [rule("block", "true", "deny")]})
        with self.assertRaisesRegex(ExecutionUnsupported, "native tool interception"):
            require_execution(plan)

    def test_empty_codex_mcp_allowlist_remains_empty(self):
        plan = self.valid(
            mcp={
                "server": {
                    "type": "stdio",
                    "command": "unused",
                    "extensions": {"dev.agent-spec": {"allowed_tools": []}},
                }
            }
        )
        staged = self.reg.get("codex").stage(plan, self.root / "out")
        self.assertIn(
            "enabled_tools = []",
            (staged.bundle_dir / ".codex-home/config.toml").read_text(),
        )

    def test_sandbox_preview_cannot_claim_container_enforcement(self):
        plan = self.valid(
            sandbox={
                "type": "container",
                "container_image": "image",
                "allow_network": False,
            }
        )
        staged = self.reg.get("codex").stage(plan, self.root / "build")
        status = json.loads((staged.bundle_dir / "execution-status.json").read_text())
        self.assertFalse(status["ready"])
        self.assertIn("exit 2", staged.entrypoint_script.read_text())
        self.assertNotIn(
            'sandbox_mode = "workspace-write"',
            (staged.bundle_dir / ".codex-home/config.toml").read_text(),
        )
        with patch("agentspec.runtime.HarnessBridge.start") as start:
            with self.assertRaises(ExecutionUnsupported):
                SingleAgentRuntime(plan, self.reg).run_turn("test")
            start.assert_not_called()

    def test_deferred_controls_are_explicit_execution_errors(self):
        plan = self.valid(
            harness={
                "adapter": "codex",
                "max_iterations": 2,
                "compaction": {"recent_window": 1},
            },
            model={"name": "openai/test", "fallback_models": ["backup"]},
        )
        issues = "\n".join(execution_issues(plan))
        for key in (
            "harness.max_iterations",
            "harness.compaction",
            "model.fallback_models",
        ):
            self.assertIn(key, issues)

    def test_generic_live_executor_is_not_a_mock(self):
        plan = self.valid(harness={"adapter": "omnigent"})
        adapter = self.reg.get("omnigent")
        staged = adapter.stage(plan, self.root / "generic")
        with self.assertRaises(ExecutionUnsupported):
            adapter.build_executor(plan, staged)
        self.assertEqual(
            type(adapter.build_executor(plan, staged, mock_llm=True)).__name__,
            "LoopbackMockExecutor",
        )

    def test_live_subprocesses_preserve_env_and_enforce_timeout_and_exit(self):
        for adapter_id in self.reg.primary_targets():
            plan = self.valid(harness={"adapter": adapter_id, "timeout": 7})
            adapter = self.reg.get(adapter_id)
            staged = adapter.stage(plan, self.root / adapter_id)
            executor = adapter.build_executor(plan, staged)
            module = type(executor).__module__
            with patch.dict(os.environ, {"AGENTSPEC_TEST_ENV": "preserved"}), patch(
                module + ".subprocess.run"
            ) as run:
                run.return_value = subprocess.CompletedProcess(
                    [], 0, stdout="", stderr=""
                )
                executor.run_turn("hello")
                self.assertEqual(
                    run.call_args.kwargs["env"]["AGENTSPEC_TEST_ENV"], "preserved"
                )
                self.assertEqual(run.call_args.kwargs["timeout"], 7)
                self.assertTrue(run.call_args.kwargs["check"])
                for error in (
                    subprocess.CalledProcessError(1, ["test"]),
                    subprocess.TimeoutExpired(["test"], 7),
                ):
                    run.side_effect = error
                    with self.assertRaises(type(error)):
                        executor.run_turn("hello")

    def test_record_selection_redaction_and_custom_path(self):
        plan = self.valid(
            trajectory={
                "record": ["metrics"],
                "sink": "jsonl",
                "path": "traces/result.jsonl",
            }
        )
        emitter = ATIFEmitter(plan)
        emitter.record_user_step("private input")
        emitter.record_turn_events(
            [
                ExecutorEvent(kind="reasoning", text="private reasoning"),
                ExecutorEvent(
                    kind="turn_complete",
                    text="private output",
                    usage={"prompt_tokens": 2},
                ),
            ]
        )
        doc = emitter.write(self.root)
        self.assertNotIn("private", json.dumps(doc))
        self.assertEqual(doc["final_metrics"]["total_prompt_tokens"], 2)
        self.assertEqual(
            json.loads((self.root / "traces/result.jsonl").read_text()), doc
        )
        plan = replace(plan, trajectory={"record": [], "sink": "file"})
        emitter = ATIFEmitter(plan)
        emitter.record_user_step("private")
        self.assertEqual(emitter.write(self.root)["steps"], [])

    def test_unsupported_sink_and_path_escape_do_not_fall_back(self):
        for config in (
            {"sink": "otel-logs"},
            {"sink": "jsonl.zstd"},
            {"path": "../outside.json"},
        ):
            emitter = ATIFEmitter(self.valid(trajectory=config))
            with self.assertRaises(ValueError):
                emitter.write(self.root)

    def test_invalid_redaction_regex_is_a_compilation_error(self):
        _, report = self.compile(trajectory={"redact": ["["]})
        self.assertIn("E_REDACTION_PATTERN", [d.code for d in report.errors])

    def test_memory_survives_turns_within_one_runtime(self):
        plan = self.valid(memory={"provider": "builtin"})
        runtime = SingleAgentRuntime(
            plan, self.reg, work_dir=self.root / "run", mock_llm=True
        )
        runtime.run_turn("remember mango")
        first_store = runtime._memory_provider
        runtime.run_turn("what fruit?")
        self.assertIs(runtime._memory_provider, first_store)
        self.assertTrue(first_store.recall("mango"))
        stored = json.loads((self.root / "run/trajectory.atif.jsonl").read_text())
        self.assertEqual(stored["extra"]["execution_mode"], "mock")

    def test_response_denial_sets_blocked_and_prevents_memory_write(self):
        pol = rule("reject_response", "true", "deny", reason="withheld")
        pol["on"] = ["response"]
        plan = self.valid(
            memory={"provider": "builtin"}, guardrails={"policies": [pol]}
        )
        runtime = SingleAgentRuntime(
            plan, self.reg, work_dir=self.root / "run", mock_llm=True
        )
        result = runtime.run_turn("test")
        self.assertTrue(result.blocked)
        self.assertEqual(result.response_text, "withheld")
        self.assertEqual(runtime._memory_provider.recall(""), [])


if __name__ == "__main__":
    unittest.main()
