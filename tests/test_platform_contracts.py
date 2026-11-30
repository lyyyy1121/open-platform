"""Declaration and cross-reference checks for the eleven platform capability areas."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, FormatChecker

from agentspec.compiler import SpecCompiler, load_schema_registry
from agentspec.execution import execution_issues
from agentspec.loader import load_yaml
from agentspec.plugin_packager import export_plugin_for_target
from agentspec.registry import HarnessRegistry


def evaluation():
    return {
        "definition_id": "quality",
        "definition_version": "1",
        "benchmark": {"id": "questions", "version": "1", "task_type": "qa"},
        "metrics": [
            {
                "metric_id": "correct",
                "direction": "higher",
                "aggregation": "mean",
                "scorer": "exact_match",
            }
        ],
        "correctness": {"method": "reference", "reference_field": "expected"},
    }


def experiment():
    return {
        "variants": [
            {"name": "a", "config": {"instructions": "concise"}},
            {"name": "b", "config": {"instructions": "detailed"}},
        ],
        "assignment": {"mode": "paired", "seed": 42},
        "sample_size": 100,
        "metrics": ["correct"],
        "significance": {"method": "bootstrap", "alpha": 0.05},
        "decision_rule": "manual",
    }


class PlatformContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.registry = HarnessRegistry()

    def compile(self, catalog=None, **fields):
        spec = {
            "spec_version": "0.1",
            "name": "test",
            "harness": {"adapter": "codex"},
            **fields,
        }
        path = self.root / "agent.yaml"
        path.write_text(yaml.safe_dump(spec), encoding="utf-8")
        return SpecCompiler(
            self.registry.capabilities_map(), model_capabilities=catalog
        ).compile_file(path)

    def valid(self, **fields):
        plan, report = self.compile(**fields)
        self.assertIsNotNone(plan, [d.to_dict() for d in report.items])
        self.assertTrue(
            report.is_valid(strict=True), [d.to_dict() for d in report.items]
        )
        return plan

    def invalid(self, code=None, **fields):
        plan, report = self.compile(**fields)
        self.assertIsNone(plan)
        self.assertTrue(report.errors)
        if code:
            self.assertIn(code, [d.code for d in report.errors])

    def test_all_top_level_extensions_are_optional(self):
        self.valid()

    def test_model_params_types_limits_and_legacy_aliases(self):
        plan = self.valid(
            model={
                "name": "openai/example",
                "modelParams": {
                    "temperature": 0.2,
                    "top_p": 0.9,
                    "max_output_tokens": 512,
                    "thinking_budget": 128,
                },
            }
        )
        self.assertEqual(plan.default_model["modelParams"]["max_output_tokens"], 512)
        for params in (
            {"temperature": -1},
            {"temperature": "0.2"},
            {"top_p": 1.1},
            {"max_output_tokens": True},
            {"top_k": 0},
            {"stop": []},
            {"unknown": 1},
        ):
            with self.subTest(params=params):
                self.invalid(model={"name": "openai/example", "modelParams": params})
        self.invalid(
            "E_MODEL_PARAM_CONFLICT",
            model={
                "name": "openai/example",
                "max_completion_tokens": 200,
                "modelParams": {"max_output_tokens": 100},
            },
        )
        self.invalid(
            "E_MODEL_BUDGET",
            model={
                "name": "openai/example",
                "modelParams": {"thinking_budget": 200, "max_output_tokens": 100},
            },
        )
        self.invalid(
            "E_OUTPUT_SCHEMA",
            model={
                "name": "openai/example",
                "modelParams": {"response_format": {"type": "invalid"}},
            },
        )
        plan = self.valid(
            model={"name": "openai/example", "max_completion_tokens": 100}
        )
        self.assertEqual(plan.default_model["modelParams"]["max_output_tokens"], 100)

    def test_routing_targets_retry_and_capabilities(self):
        models = {"main": {"name": "openai/a"}, "backup": {"name": "openai/b"}}
        routing = {
            "primary": "main",
            "fallback": [{"model": "backup", "when": ["timeout"]}],
            "retry": {"maxAttempts": 2, "timeout": "5s"},
            "capabilityFilter": {"require": ["vision"]},
        }
        plan = self.valid(
            models=models,
            model={"routing": routing, "modelParams": {"temperature": 0.2}},
        )
        self.assertEqual(plan.default_model["name"], "openai/a")
        metadata = {
            "parameters": {
                "type": "object",
                "properties": {"temperature": {"type": "number"}},
                "additionalProperties": False,
            },
            "capabilities": ["vision"],
        }
        self.valid(
            catalog={"openai/a": metadata, "openai/b": metadata},
            models=models,
            model={"routing": routing, "modelParams": {"temperature": 0.2}},
        )
        unsupported = copy.deepcopy(metadata)
        unsupported["capabilities"] = []
        self.invalid(
            "E_MODEL_CAPABILITY",
            catalog={"openai/a": metadata, "openai/b": unsupported},
            models=models,
            model={"routing": routing},
        )
        self.invalid(
            "E_MODEL_PARAMETER_UNSUPPORTED",
            catalog={"openai/a": metadata},
            model={"name": "openai/a", "modelParams": {"top_k": 2}},
        )
        bad = copy.deepcopy(routing)
        bad["fallback"][0]["model"] = "missing"
        self.invalid("E_UNRESOLVED_MODEL", models=models, model={"routing": bad})
        bad["fallback"][0]["model"] = "main"
        self.invalid("E_MODEL_ROUTING_CYCLE", models=models, model={"routing": bad})
        self.invalid(
            "E_MODEL_ROUTING_CONFLICT",
            models=models,
            model={"routing": routing, "fallback_models": ["backup"]},
        )
        bad = copy.deepcopy(routing)
        bad["retry"]["timeoutMs"] = 5000
        self.invalid("E_MODEL_ROUTING_CONFLICT", models=models, model={"routing": bad})

    def test_runtime_budgets_and_existing_hook_slot(self):
        plan = self.valid(
            runtime={"max_duration": "5m", "max_tool_calls": 20},
            hooks={
                "events": {
                    "Stop": [{"hooks": [{"type": "command", "command": "echo done"}]}]
                }
            },
        )
        self.assertEqual(plan.runtime["max_duration"], "5m")
        self.assertIn("Stop", plan.hooks_events)
        self.invalid(
            runtime={"hooks": []}
        )  # reuse hooks, never a parallel hook language
        self.invalid("E_DURATION", runtime={"max_duration": "0s"})
        self.invalid(runtime={"max_duration": "five minutes"})
        self.invalid(hooks={"packages": [{"id": "notify", "subscribes": ["tool.pre"]}]})
        self.invalid(hooks={"packages": [{"id": "notify"}]})

    def test_context_sources_budget_and_compressor(self):
        context = {
            "sources": [{"name": "mem", "ref": "memory"}],
            "assembly": {
                "budget": 6000,
                "reserve_for_conversation": 1000,
                "quotas": {"mem": 5000},
            },
            "compression": {
                "strategy": "summary",
                "compressor": {"compressor_id": "summary", "methods": ["summary"]},
                "protected_spans": ["system", "tool_call_and_result"],
            },
        }
        fields = {
            "memory": {"provider": "builtin"},
            "context": context,
            "model": {
                "name": "openai/a",
                "context_window": 10000,
                "modelParams": {"max_output_tokens": 1000},
            },
        }
        self.valid(**fields)
        for edit, code in (
            ({"sources": [{"name": "mem", "ref": "rag.absent"}]}, "E_CONTEXT_SOURCE"),
            ({"assembly": {"budget": 9500}}, "E_CONTEXT_BUDGET"),
            (
                {"assembly": {"budget": 6000, "quotas": {"missing": "20%"}}},
                "E_CONTEXT_QUOTA_SOURCE",
            ),
            (
                {"assembly": {"budget": 6000, "quotas": {"mem": "101%"}}},
                "E_SCHEMA_INVALID",
            ),
            ({"compression": {"protected_spans": ["error"]}}, "E_CONTEXT_PROTECTION"),
            (
                {
                    "compression": {
                        "strategy": "summary",
                        "compressor": {"compressor_id": "x", "methods": ["truncate"]},
                    }
                },
                "E_COMPRESSOR_METHOD",
            ),
        ):
            with self.subTest(edit=edit):
                self.invalid(code, **{**fields, "context": {**context, **edit}})
        self.invalid(
            "E_CONTEXT_CONFLICT",
            **{**fields, "harness": {"adapter": "codex", "compaction": {}}}
        )
        self.invalid(
            "E_CONTEXT_QUOTAS",
            **{
                **fields,
                "context": {
                    **context,
                    "assembly": {"budget": 2000, "quotas": {"mem": 2000}},
                },
            }
        )

    def test_context_mixed_budget_requires_capacity(self):
        self.invalid(
            "E_CONTEXT_CAPACITY",
            memory={"provider": "builtin"},
            context={
                "sources": [{"name": "mem", "ref": "memory"}],
                "assembly": {"budget": "80%", "quotas": {"mem": 1000}},
            },
        )
        self.valid(
            context={
                "sources": [
                    {
                        "name": "remote",
                        "index": "kb",
                        "endpoint": "builtin",
                        "timeout": "2s",
                    }
                ],
                "assembly": {"budget": "80%", "quotas": {"remote": "100%"}},
            }
        )

    def test_telemetry_and_trajectory_have_unambiguous_ownership(self):
        trajectory = {"sink": "file", "record": ["metrics"]}
        plan = self.valid(
            telemetry={
                "trace": {"sample_ratio": 0.1, "retention": "7d"},
                "trajectory": trajectory,
                "metrics": {
                    "latency_buckets": [50, 100, 500],
                    "quantiles": [0.5, 0.95],
                },
                "logs": {"level": "warn"},
            }
        )
        self.assertEqual(plan.trajectory, trajectory)
        self.valid(trajectory=trajectory, telemetry={"trajectory": trajectory})
        self.invalid(
            "E_TRAJECTORY_CONFLICT",
            trajectory={"sink": "jsonl"},
            telemetry={"trajectory": trajectory},
        )
        self.invalid(
            "E_METRIC_BUCKETS", telemetry={"metrics": {"latency_buckets": [100, 50]}}
        )
        self.invalid(telemetry={"trace": {"sample_ratio": 2}})
        self.invalid(
            telemetry={"trace": {"format": "ATIF"}}
        )  # ATIF belongs to trajectory

    def test_audit_cannot_remove_platform_events(self):
        from agentspec.platform_contracts import AUDIT_EVENTS

        self.valid(
            telemetry={
                "audit": {
                    "backend": "builtin",
                    "events": sorted(AUDIT_EVENTS),
                    "retention": "180d",
                }
            }
        )
        self.valid(telemetry={"audit": {"backend": "builtin"}})
        self.invalid(
            "E_AUDIT_FLOOR",
            telemetry={"audit": {"backend": "builtin", "events": ["secret_read"]}},
        )
        self.invalid(telemetry={"audit": {"retention": "180d"}})

    def test_memory_management_is_distinct_from_agent_writes(self):
        plan = self.valid(
            memory={
                "provider": "builtin",
                "store": "users",
                "write_policy": "readonly",
                "management": {"allow": ["update", "list"]},
            }
        )
        self.assertEqual(plan.memory["store"], "users")
        self.assertIn("memory.store", "\n".join(execution_issues(plan)))
        self.invalid(memory={"provider": "builtin", "management": {"allow": ["run"]}})

    def test_memory_entry_contract(self):
        raw, reg = load_schema_registry()
        validator = Draft202012Validator(
            {
                "$ref": "https://agent-spec.dev/schemas/platform.schema.json#/$defs/MemoryEntry"
            },
            registry=reg,
            format_checker=FormatChecker(),
        )
        item = {
            "id": "1",
            "content": "fact",
            "type": "preference",
            "scope": "per_user",
            "subject": "alice",
            "source": "user",
            "expires_at": "2027-01-01T00:00:00Z",
        }
        self.assertTrue(validator.is_valid(item))
        self.assertFalse(validator.is_valid({**item, "expires_at": "tomorrow"}))
        self.assertFalse(
            validator.is_valid({k: v for k, v in item.items() if k != "subject"})
        )

    def test_sandbox_resources_network_files_and_credentials(self):
        (self.root / "asset.txt").write_text("example", encoding="utf-8")
        sandbox = {
            "provider": {"type": "platform-hosted"},
            "template": "python",
            "requirements": {"size": "2c8g", "gpu": False},
            "limits": {"max_duration_per_run": "4h", "max_commands_per_day": 100},
            "exposed_ports": [8080],
            "files": [{"source": "asset.txt", "target": "/work/asset.txt"}],
            "network": {"allowlist": ["GET example.com/**"]},
            "credential_proxy": [
                {"host": "example.com", "scheme": "bearer", "cred_id": "key-ref"}
            ],
        }
        self.assertEqual(self.valid(sandbox=sandbox).sandbox, sandbox)
        self.invalid(
            "E_SANDBOX_NETWORK_CONFLICT", sandbox={**sandbox, "allow_network": True}
        )
        self.invalid(
            "E_SANDBOX_TEMPLATE_CONFLICT",
            sandbox={**sandbox, "container_image": "image"},
        )
        self.invalid(sandbox={**sandbox, "exposed_ports": [65536]})
        self.invalid(
            "E_PATH_ESCAPE",
            sandbox={
                **sandbox,
                "files": [{"source": "../escape", "target": "/work/a"}],
            },
        )
        self.invalid(
            sandbox={
                **sandbox,
                "credential_proxy": [
                    {
                        "host": "example.com",
                        "scheme": "bearer",
                        "cred_id": "id",
                        "from_env": "KEY",
                    }
                ],
            }
        )

    def test_filters_buffer_blocking_output_and_policy_packages(self):
        (self.root / "rules/tests").mkdir(parents=True)
        guards = {
            "filters": [{"filter_id": "pii", "stage_scope": "output"}],
            "filter_policy": {
                "categories": {"pii": {"action": "redact", "threshold": 0.7}},
                "critical_categories": ["pii"],
                "streaming": {"stream_first": False},
            },
            "policy": {
                "package": {"version": "1", "rules": "rules", "tests": "rules/tests"},
                "publish": {"require_tests_pass": True},
            },
        }
        plan = self.valid(guardrails=guards)
        self.assertEqual(plan.guardrail_extensions["filters"][0]["filter_id"], "pii")
        bad = copy.deepcopy(guards)
        bad["filter_policy"]["streaming"]["stream_first"] = True
        self.invalid("E_FILTER_STREAMING", guardrails=bad)
        bad = copy.deepcopy(guards)
        bad["filter_policy"]["critical_categories"] = ["missing"]
        self.invalid("E_FILTER_CATEGORY", guardrails=bad)
        bad = copy.deepcopy(guards)
        bad["policy"]["publish"]["require_tests_pass"] = False
        self.invalid(guardrails=bad)
        bad = copy.deepcopy(guards)
        bad["policy"]["package"]["signature"] = "sha256:not-a-signature"
        self.invalid(guardrails=bad)

    def test_identity_roles_bindings_and_explicit_decisions(self):
        permissions = {
            "roles": [{"name": "reader"}],
            "bindings": [
                {"principal": {"type": "group", "id": "team"}, "roles": ["reader"]}
            ],
            "statements": [
                {
                    "sid": "read",
                    "effect": "allow",
                    "principal": {"type": "role", "id": "reader"},
                    "actions": ["read"],
                    "resource": {"type": "trajectory", "id": "*"},
                }
            ],
        }
        self.valid(identity={"permissions": permissions})
        bad = copy.deepcopy(permissions)
        bad["roles"] = []
        self.invalid("E_ROLE_REFERENCE", identity={"permissions": bad})
        bad = copy.deepcopy(permissions)
        bad["statements"] *= 2
        self.invalid("E_DUPLICATE_DECLARATION", identity={"permissions": bad})
        self.invalid(
            "E_ROLE_REDEFINITION",
            identity={"permissions": {"roles": [{"name": "auditor"}]}},
        )
        self.invalid(
            identity={
                "permissions": {"backend": {"type": "iam-delegate", "params": {}}}
            }
        )

    def test_eval_new_contract_preserves_quality_cost_and_efficiency_gates(self):
        ev = evaluation()
        ev.update(
            robustness={"repeats": 3, "perturbations": ["tool_failure"]},
            efficiency={"p95": "8s", "token_limit": 1000},
            gates={"min_pass_rate": 0.9, "max_cost_usd": 1.5},
        )
        self.assertEqual(self.valid(eval=ev).eval_spec, ev)
        bad = copy.deepcopy(ev)
        bad["metrics"] *= 2
        self.invalid("E_EVAL_METRIC", eval=bad)
        bad = copy.deepcopy(ev)
        bad["correctness"] = {"method": "llm_judge"}
        self.invalid("E_EVAL_CORRECTNESS", eval=bad)
        bad = copy.deepcopy(ev)
        bad["correctness"] = {
            "method": "llm_judge",
            "judge": {"model": "missing", "rubric": "score"},
        }
        self.invalid("E_UNRESOLVED_MODEL", eval=bad)
        bad = copy.deepcopy(ev)
        bad["gates"]["max_p95_latency_s"] = 8
        self.invalid("E_EVAL_CONFLICT", eval=bad)

    def test_legacy_eval_remains_valid_but_cannot_mix_scoring_contracts(self):
        (self.root / "cases.jsonl").write_text("{}\n", encoding="utf-8")
        legacy = {
            "dataset": "cases.jsonl",
            "evaluators": [{"name": "check", "type": "trajectory_match"}],
            "gates": {"max_cost_usd": 1},
        }
        self.valid(eval=legacy)
        self.invalid("E_EVAL_CONFLICT", eval={**legacy, **evaluation()})

    def test_experiments_are_validated_against_agent_and_metrics(self):
        ev = {**evaluation(), "experiments": experiment()}
        self.valid(eval=ev)
        bad = copy.deepcopy(ev)
        bad["experiments"]["metrics"] = ["unknown"]
        self.invalid("E_EXPERIMENT_METRIC", eval=bad)
        bad = copy.deepcopy(ev)
        bad["experiments"]["variants"][1]["config"]["harness"] = {"timeout": 3}
        self.valid(eval=bad)
        bad["experiments"]["single_factor"] = True
        self.invalid("E_EXPERIMENT_FACTOR", eval=bad)
        bad = copy.deepcopy(ev)
        bad["experiments"]["variants"][1]["config"] = {"prompt": "not an Agent field"}
        self.invalid("E_EXPERIMENT_CONFIG", eval=bad)
        bad = copy.deepcopy(ev)
        for variant, n in zip(bad["experiments"]["variants"], (0.2, 9)):
            variant["config"] = {
                "model": {"name": "openai/a", "modelParams": {"temperature": n}}
            }
        self.invalid("E_SCHEMA_INVALID", eval=bad)

    def test_experiment_assignment_and_statistical_methods(self):
        ev = {**evaluation(), "experiments": experiment()}
        ev["experiments"]["assignment"] = {"mode": "random", "ratios": [0.5, 0.5]}
        self.valid(eval=ev)
        bad = copy.deepcopy(ev)
        bad["experiments"]["assignment"]["ratios"] = [0.4, 0.4]
        self.invalid("E_EXPERIMENT_ASSIGNMENT", eval=bad)
        bad = copy.deepcopy(ev)
        bad["experiments"]["significance"] = {"method": "bayesian", "alpha": 0.05}
        self.invalid("E_EXPERIMENT_SIGNIFICANCE", eval=bad)
        ev["experiments"]["significance"] = {
            "method": "bayesian",
            "posterior_probability": 0.95,
        }
        self.valid(eval=ev)
        bad = copy.deepcopy(ev)
        bad["experiments"]["guardrails"] = [{"metric": "correct", "min": 1, "max": 0}]
        self.invalid("E_EXPERIMENT_GATE", eval=bad)

    def test_external_eval_file_is_validated(self):
        p = self.root / "eval.yaml"
        p.write_text(yaml.safe_dump(evaluation()), encoding="utf-8")
        self.valid(eval="eval.yaml")
        p.write_text("metrics: wrong\n", encoding="utf-8")
        self.invalid(eval="eval.yaml")

    def test_platform_facets_are_reusable_and_not_silently_exported(self):
        folder = self.root / "pack"
        folder.mkdir()
        package = {
            "spec_version": "0.1",
            "name": "pack",
            "version": "1",
            "config_schema": {"budget": {"type": "integer", "required": True}},
            "context": {"assembly": {"budget": "${config.budget}"}},
            "runtime": {"max_duration": "2m"},
            "identity": {"permissions": {"roles": [{"name": "viewer"}]}},
            "hooks": {
                "events": {
                    "Stop": [{"hooks": [{"type": "command", "command": "echo done"}]}]
                }
            },
        }
        (folder / "plugin.yaml").write_text(yaml.safe_dump(package), encoding="utf-8")
        plan = self.valid(
            plugins=[
                {
                    "ref": "./pack",
                    "with": {"budget": 1000},
                    "select": {"context": True, "hooks": ["Stop"]},
                }
            ],
            exports={"context": True},
        )
        self.assertEqual(plan.context["assembly"]["budget"], 1000)
        self.assertEqual(plan.runtime, {})
        self.assertTrue(plan.identity)
        self.assertIn("Stop", plan.hooks_events)
        self.assertTrue(plan.exports["identity"])
        with self.assertRaisesRegex(ValueError, "refusing to drop"):
            export_plugin_for_target(folder, "codex", self.root / "out")

    def test_platform_facet_collisions_require_override(self):
        for name in ("a", "b"):
            folder = self.root / name
            folder.mkdir()
            (folder / "plugin.yaml").write_text(
                yaml.safe_dump(
                    {
                        "spec_version": "0.1",
                        "name": name,
                        "context": {"assembly": {"budget": 1000}},
                    }
                ),
                encoding="utf-8",
            )
        self.invalid("E_PLATFORM_FACET_COLLISION", plugins=["./a", "./b"])
        self.valid(plugins=["./a", {"ref": "./b", "override": True}])

    def test_declarations_survive_compilation_and_execution_remains_honest(self):
        plan = self.valid(
            runtime={"max_turns": 3},
            context={"assembly": {"budget": 2000}},
            telemetry={"logs": {"level": "warn"}},
            identity={"permissions": {"roles": [{"name": "viewer"}]}},
            eval=evaluation(),
        )
        messages = "\n".join(execution_issues(plan))
        for name in ("runtime", "context", "telemetry", "identity"):
            self.assertIn(name, messages)

    def test_full_research_example_covers_all_eleven_areas(self):
        path = (
            Path(__file__).resolve().parent.parent
            / "examples/research-agent/agent.yaml"
        )
        plan, report = SpecCompiler(self.registry.capabilities_map()).compile_file(path)
        self.assertTrue(
            report.is_valid(strict=True), [d.to_dict() for d in report.items]
        )
        for key in (
            "runtime",
            "context",
            "telemetry",
            "identity",
            "guardrail_extensions",
            "hooks_events",
        ):
            self.assertTrue(getattr(plan, key), key)
        self.assertIn("routing", plan.default_model)
        self.assertIn("modelParams", plan.default_model)
        self.assertIn("store", plan.memory)
        self.assertIn("requirements", plan.sandbox)
        self.assertIn("experiments", plan.eval_spec)

    def test_nonfinite_values_and_zero_durations_are_rejected(self):
        self.invalid(
            model={"name": "openai/a", "modelParams": {"temperature": float("nan")}}
        )
        self.invalid("E_DURATION", eval={**evaluation(), "efficiency": {"p95": "0s"}})
        self.invalid("E_DURATION", eval={**evaluation(), "scorer": {"timeout": "0ms"}})
        self.invalid(
            "E_SANDBOX_DISABLED", sandbox={"type": "none", "template": "python"}
        )

    def test_experiment_recompilation_preserves_plugin_file_roots(self):
        folder = self.root / "pack"
        folder.mkdir()
        (folder / "asset.txt").write_text("asset", encoding="utf-8")
        package = {
            "spec_version": "0.1",
            "name": "pack",
            "sandbox": {
                "template": "python",
                "files": [{"source": "asset.txt", "target": "/work/asset.txt"}],
            },
        }
        (folder / "plugin.yaml").write_text(yaml.safe_dump(package), encoding="utf-8")
        self.valid(
            plugins=["./pack"], eval={**evaluation(), "experiments": experiment()}
        )

    def test_fixed_assignment_requires_existing_contained_file(self):
        ev = {**evaluation(), "experiments": experiment()}
        ev["experiments"]["assignment"] = {
            "mode": "fixed",
            "ratios": [0.5, 0.5],
            "assignment_file": "assignment.jsonl",
        }
        self.invalid("E_EXPERIMENT_ASSIGNMENT_FILE", eval=ev)
        (self.root / "assignment.jsonl").write_text("{}\n", encoding="utf-8")
        self.valid(eval=ev)
        ev["experiments"]["assignment"]["assignment_file"] = "../outside.jsonl"
        self.invalid("E_PATH_ESCAPE", eval=ev)

    def test_eval_and_memory_management_do_not_block_normal_agent_run(self):
        plan = self.valid(
            eval=evaluation(),
            memory={
                "provider": "builtin",
                "mount": "agentic",
                "write_policy": "readonly",
                "management": {"allow": ["list"]},
            },
        )
        self.assertEqual(execution_issues(plan), [])
        self.assertEqual(plan.eval_spec, evaluation())
        self.assertEqual(plan.memory["management"]["allow"], ["list"])

    def test_catalog_capacity_and_route_compatibility(self):
        metadata = {
            "parameters": {"type": "object", "additionalProperties": False},
            "capabilities": [],
            "context_window": 1000,
        }
        self.invalid(
            "E_MODEL_BUDGET",
            catalog={"openai/a": metadata},
            model={"name": "openai/a", "context_window": 2000},
        )
        self.invalid(
            "E_CONTEXT_BUDGET",
            catalog={"openai/a": metadata},
            model={"name": "openai/a"},
            context={"assembly": {"budget": 2000}},
        )
        self.invalid(
            "E_MODEL_PARAMETER_UNSUPPORTED",
            catalog={"openai/judge": metadata},
            models={
                "judge": {"name": "openai/judge", "modelParams": {"temperature": 0.2}}
            },
        )
        self.invalid(
            "E_MODEL_HARNESS_MISMATCH",
            model={
                "name": "openai/a",
                "routing": {
                    "primary": "openai/a",
                    "fallback": [{"model": "anthropic/b", "when": ["timeout"]}],
                },
            },
        )
        self.invalid(
            "E_CONTEXT_CAPACITY",
            context={"assembly": {"budget": "80%", "reserve_for_conversation": 100}},
        )

    def test_platform_owned_telemetry_identity_is_not_author_configurable(self):
        self.invalid(
            "E_TELEMETRY_IDENTITY",
            telemetry={"resource_attributes": {"tenant_id": "forged"}},
        )
        self.valid(telemetry={"resource_attributes": {"application": "research"}})

    def test_codex_reasoning_alias_does_not_regress_existing_projection(self):
        from agentspec.adapters.codex import _render_codex_config_toml

        for values in (
            {"reasoning_effort": "high"},
            {"modelParams": {"reasoning_effort": "high"}},
        ):
            with self.subTest(values=values):
                plan = self.valid(model={"name": "openai/a", **values})
                self.assertEqual(execution_issues(plan), [])
                self.assertIn(
                    'model_reasoning_effort = "high"',
                    _render_codex_config_toml(plan, {}),
                )

    def test_portable_manifest_uses_existing_hooks_and_platform_contributions(self):
        folder = self.root / "portable"
        folder.mkdir()
        manifest = {
            "$schema": "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json",
            "name": "portable",
            "extensions": {
                "dev.agent-spec": {
                    "contributes": {
                        "runtime": {"max_turns": 5},
                        "hooks": {
                            "events": {
                                "Stop": [
                                    {
                                        "hooks": [
                                            {"type": "command", "command": "echo done"}
                                        ]
                                    }
                                ]
                            }
                        },
                    }
                }
            },
        }
        (folder / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
        plan = self.valid(plugins=["./portable"])
        self.assertEqual(plan.runtime["max_turns"], 5)
        self.assertIn("Stop", plan.hooks_events)

    def test_unprojectable_new_memory_and_filter_fields_cannot_disappear(self):
        for name, fields in (
            (
                "filters",
                {
                    "guardrails": {
                        "filters": [{"filter_id": "pii", "stage_scope": "output"}]
                    }
                },
            ),
            ("memory", {"memory": {"provider": "builtin", "store": "named"}}),
        ):
            folder = self.root / name
            folder.mkdir()
            (folder / "plugin.yaml").write_text(
                yaml.safe_dump({"spec_version": "0.1", "name": name, **fields}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "refusing to drop"):
                export_plugin_for_target(folder, "codex", self.root / "out")


if __name__ == "__main__":
    unittest.main()
