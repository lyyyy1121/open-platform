"""Behavioral boundaries across v2 contracts, not just field-presence tests."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "validator"))
import agent_spec_validator as v
from migrate_spec import migrate_spec, MigrationError


def base():
    return {"spec_version": 2, "name": "test", "harness": {"adapter": "reference"}}


def modeled():
    return {
        **base(),
        "models": {
            "main": {"name": "reference/vision"},
            "backup": {"name": "reference/text"},
        },
        "model": {
            "routing": {"primary": "main"},
            "model_params": {"max_output_tokens": 1024},
        },
    }


def tool(runtime="callable"):
    item = {
        "name": "search",
        "description": "Search",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
        "runtime": runtime,
    }
    if runtime == "callable":
        item["callable"] = "example.search"
    elif runtime == "command":
        item.update(command="search-cli", input_binding={"mode": "json_stdin"})
    elif runtime == "http":
        item.update(
            url="https://example.com/search",
            method="POST",
            input_binding={"mode": "json_body"},
        )
    return item


def evaluation():
    return {
        "definition_id": "quality",
        "definition_version": "1",
        "benchmark": {"path": "cases.jsonl", "task_type": "qa"},
        "metrics": [
            {
                "metric_id": "quality",
                "direction": "higher",
                "aggregation": "mean",
                "scorer": {"ref": "builtin:exact_match"},
            }
        ],
    }


class V2Tests(unittest.TestCase):
    def validate(self, spec, catalog=None, files=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "agent.yaml"
            path.write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
            for name, content in (files or {}).items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            return v.validate_spec_file(path, capabilities=catalog)

    def valid(self, spec, **kw):
        report = self.validate(spec, **kw)
        self.assertTrue(
            report.is_valid(strict=True), [(x.path, x.message) for x in report.findings]
        )
        return report

    def invalid(self, spec, contains=None, **kw):
        report = self.validate(spec, **kw)
        self.assertFalse(report.is_valid(), report.findings)
        if contains:
            self.assertTrue(
                any(contains in x.message for x in report.errors), report.findings
            )
        self.assertFalse(
            any(x.path == "<load>" for x in report.errors), report.findings
        )
        return report

    def test_schemas_and_references_are_valid(self):
        raw, registry = v.load_schema_registry()
        for schema in raw.values():
            Draft202012Validator.check_schema(schema)

            def walk(node):
                if isinstance(node, dict):
                    if "$ref" in node:
                        registry.resolver(schema["$id"]).lookup(node["$ref"])
                    for value in node.values():
                        walk(value)
                elif isinstance(node, list):
                    for value in node:
                        walk(value)

            walk(schema)

    def test_minimal_and_omission_does_not_enable_blocks(self):
        report = self.valid({"spec_version": 2, "name": "minimal"})
        self.assertEqual(report.normalized, {"spec_version": 2, "name": "minimal"})

    def test_tool_result_distinguishes_success_and_error(self):
        raw, registry = v.load_schema_registry()
        validator = Draft202012Validator(
            raw[v.BASE + "tool-result.schema.json"], registry=registry
        )
        for result in [
            {"ok": True, "output": None},
            {"ok": False, "error": {"code": "timeout", "message": "Timed out"}},
        ]:
            self.assertTrue(validator.is_valid(result))
        for result in [
            {"ok": True, "error": {}},
            {"ok": False, "output": 1},
            {"ok": False, "error": {"message": "Missing code"}},
        ]:
            self.assertFalse(validator.is_valid(result))

    def test_unresolved_catalog_schema_is_reported_without_network_lookup(self):
        spec = {**base(), "memory": {"provider": "custom"}}
        catalog = {
            "version": 1,
            "providers": {
                "memory:custom": {
                    "features": ["recall"],
                    "config_schema": {
                        "$ref": "https://unavailable.invalid/config.schema.json"
                    },
                }
            },
        }
        self.invalid(spec, "unresolved schema reference", catalog=catalog)

    def test_output_reservation_checked_without_context_block(self):
        spec = modeled()
        spec["model"]["model_params"]["max_output_tokens"] = 40000
        self.invalid(spec, "output limit exceeds")

    def test_default_normalization_is_idempotent(self):
        spec = {**modeled(), "memory": {"provider": "builtin"}}
        report = self.valid(spec)
        normalized = report.normalized
        self.assertEqual(normalized, v.normalize_spec(normalized))
        self.assertEqual(normalized["memory"]["write"]["mode"], "readonly")
        self.assertEqual(normalized["memory"]["operations"], ["recall"])
        self.assertEqual(normalized["model"]["routing"]["retry"]["max_attempts"], 2)
        self.assertNotIn("write", spec["memory"])

    def test_unknown_version_and_shapes_do_not_crash(self):
        for spec in [
            [],
            None,
            {"spec_version": 3, "name": "x"},
            {**base(), "agents": 3},
            {**base(), "guardrails": {"policies": 3}},
        ]:
            with self.subTest(spec=spec):
                self.invalid(spec)

    def test_model_pool_and_parameter_constraints(self):
        spec = modeled()
        self.valid(spec)
        spec["model"]["routing"]["primary"] = "missing"
        self.invalid(spec, "unresolved model")
        spec = modeled()
        spec["model"]["model_params"]["top_p"] = 1.1
        self.invalid(spec)
        spec = modeled()
        spec["model"]["model_params"]["response_format"] = {
            "type": "json_schema",
            "schema": {"type": "wrong"},
        }
        self.invalid(spec, "invalid JSON Schema")

    def test_fallback_capabilities_and_parameters_are_checked(self):
        spec = modeled()
        spec["model"]["routing"].update(
            fallback=[{"model": "backup", "when": ["timeout"]}],
            capability_filter={"require": ["vision"]},
        )
        self.invalid(spec, "vision")
        spec["model"]["routing"].pop("capability_filter")
        catalog = {
            "version": 1,
            "models": {
                "reference/text": {
                    "features": ["text"],
                    "config_schema": {"type": "object"},
                    "parameters_schema": {
                        "type": "object",
                        "properties": {
                            "max_output_tokens": {"type": "integer", "maximum": 512}
                        },
                        "additionalProperties": False,
                    },
                    "context_window": 8192,
                }
            },
        }
        self.invalid(spec, "greater than", catalog=catalog)

    def test_retry_bounds_and_duplicate_fallback(self):
        spec = modeled()
        spec["model"]["routing"]["retry"] = {"timeout": "3m"}
        self.invalid(spec, "attempt timeout")
        spec = modeled()
        spec["model"]["routing"]["fallback"] = [{"model": "main", "when": ["timeout"]}]
        self.invalid(spec, "unique")
        spec = modeled()
        spec["model"]["routing"]["retry"] = {"backoff": "30s", "max_backoff": "1s"}
        self.invalid(spec, "backoff")

    def test_unknown_descriptors_are_not_silently_verified(self):
        spec = base()
        spec["harness"]["adapter"] = "custom:unknown"
        report = self.validate(spec)
        self.assertTrue(report.is_valid())
        self.assertFalse(report.is_valid(strict=True))
        self.assertIn("unverified", report.warnings[0].message)

    def test_catalog_shapes_and_embedded_schemas(self):
        self.invalid(
            base(), catalog={"version": 1, "harnesses": {"x": {"features": []}}}
        )
        self.invalid(
            base(),
            "invalid JSON Schema",
            catalog={
                "version": 1,
                "providers": {"x": {"features": [], "config_schema": {"type": "bad"}}},
            },
        )

    def test_hook_mode_event_and_error_contract(self):
        spec = {
            **base(),
            "runtime": {"hooks": [{"id": "notice", "ref": "builtin:observe"}]},
        }
        self.valid(spec)
        spec["runtime"]["hooks"][0]["mode"] = "transform"
        self.invalid(spec, "mode")
        spec["runtime"]["hooks"][0].update(mode="transform", on_error="continue")
        self.invalid(spec, "fail closed")
        spec["runtime"]["hooks"][0] = {
            "id": "notice",
            "ref": "builtin:observe",
            "subscribes": ["invented.event"],
        }
        self.invalid(spec)

    def test_unsupported_harness_event(self):
        spec = {
            **base(),
            "runtime": {
                "hooks": [
                    {"id": "h", "ref": "builtin:observe", "subscribes": ["tool.pre"]}
                ]
            },
        }
        catalog = {
            "version": 1,
            "harnesses": {
                "reference": {
                    "features": ["hooks"],
                    "config_schema": {"type": "object"},
                    "events": ["turn.end"],
                }
            },
        }
        self.invalid(spec, "unsupported event", catalog=catalog)

    def test_context_source_references_and_quotas(self):
        spec = {
            **modeled(),
            "memory": {"provider": "builtin"},
            "context": {
                "sources": [{"ref": "memory"}],
                "assembly": {"budget": "80%", "quotas": {"memory": "100%"}},
            },
        }
        self.valid(spec)
        spec["context"]["assembly"]["quotas"] = {"missing": "30%"}
        self.invalid(spec, "undeclared source")
        spec["context"]["sources"] = [{"ref": "rag.missing"}]
        self.invalid(spec, "unresolved context source")

    def test_context_budget_checks_every_fallback(self):
        spec = modeled()
        spec["model"]["routing"]["fallback"] = [
            {"model": "backup", "when": ["timeout"]}
        ]
        spec["context"] = {"assembly": {"budget": 16000}}
        self.invalid(spec, "backup")
        spec["model"]["routing"]["fallback"] = []
        self.valid(spec)

    def test_context_mixed_quota_arithmetic(self):
        spec = {
            **modeled(),
            "memory": {"provider": "builtin"},
            "context": {
                "sources": [{"ref": "memory"}, {"ref": "history"}],
                "assembly": {
                    "budget": 1000,
                    "reserve_for_conversation": "25%",
                    "quotas": {"memory": 500, "history": "50%"},
                },
            },
        }
        self.invalid(spec, "exceed budget")
        spec["context"]["assembly"]["quotas"]["memory"] = 300
        self.valid(spec)

    def test_context_compression_and_dedupe_dependencies(self):
        spec = {
            **modeled(),
            "context": {"assembly": {"budget": "80%", "on_overflow": "compress"}},
        }
        self.invalid(spec, "requires a compressor")
        spec["context"]["compression"] = {
            "provider": "builtin:truncate",
            "strategy": "truncate",
        }
        self.valid(spec)
        spec["context"]["compression"]["protected_spans"] = ["system"]
        self.invalid(spec, "structure")
        spec["context"].pop("compression")
        spec["context"]["assembly"] = {
            "budget": "80%",
            "dedupe": {"strategy": "semantic"},
        }
        self.invalid(spec, "explicit provider")

    def test_memory_read_write_modes_and_collision(self):
        spec = {
            **base(),
            "memory": {
                "provider": "builtin",
                "recall": {"mode": "auto"},
                "write": {"mode": "tool"},
            },
        }
        result = self.valid(spec)
        self.assertEqual(result.normalized["memory"]["operations"], ["store", "forget"])
        spec["memory"]["write"]["mode"] = "readonly"
        spec["memory"]["operations"] = ["store"]
        self.invalid(spec, "readonly")
        spec["memory"] = {"provider": "builtin", "write": {"mode": "tool"}}
        spec["tools"] = {"functions": [dict(tool(), name="memory_store")]}
        self.invalid(spec, "reserved")

    def test_memory_admin_permissions_are_not_agent_operations(self):
        self.invalid(
            {
                **base(),
                "memory": {"provider": "builtin", "management": {"allow": ["delete"]}},
            }
        )

    def test_rag_sources_are_logical_references(self):
        spec = {
            **base(),
            "rag": {
                "provider": "builtin",
                "sources": [{"name": "papers", "ref": "https://example.org/query"}],
            },
        }
        self.valid(spec)
        spec["rag"]["sources"].append(spec["rag"]["sources"][0])
        self.invalid(spec, "duplicate")

    def test_tool_bindings_result_schema_and_retry(self):
        for runtime in ["callable", "client", "command", "http"]:
            with self.subTest(runtime=runtime):
                self.valid({**base(), "tools": {"functions": [tool(runtime)]}})
        t = tool("command")
        del t["input_binding"]
        self.invalid({**base(), "tools": {"functions": [t]}})
        t = tool()
        t["url"] = "https://example.com"
        self.invalid({**base(), "tools": {"functions": [t]}}, "not applicable")
        t = tool()
        t["retry"] = {"max_attempts": 2}
        self.invalid({**base(), "tools": {"functions": [t]}}, "idempotent")
        t["idempotent"] = True
        self.valid({**base(), "tools": {"functions": [t]}})
        t["result_schema"] = {"type": "invalid"}
        self.invalid({**base(), "tools": {"functions": [t]}}, "JSON Schema")

    def test_literal_instructions_and_file_containment(self):
        self.valid({**base(), "instructions": "Please read README.md"})
        self.valid(
            {**base(), "instructions": {"file": "prompt.md"}},
            files={"prompt.md": "hello"},
        )
        self.invalid({**base(), "instructions": {"file": "../private.md"}}, "escapes")

    def test_recursive_file_cycles(self):
        self.invalid({**base(), "agents": ["agent.yaml"]}, "cycle")

    def test_inline_child_cannot_read_parent_files(self):
        self.invalid(
            {
                **base(),
                "agents": [
                    {
                        "spec_version": 2,
                        "name": "child",
                        "instructions": {"file": "prompt.md"},
                    }
                ],
            },
            "isolated",
            files={"prompt.md": "parent only"},
        )

    def test_sandbox_template_network_and_files(self):
        spec = {
            **base(),
            "sandbox": {
                "provider": "reference-container",
                "template": "python",
                "network": {
                    "allowlist": [
                        {"host": "api.example.com", "methods": ["GET"], "path": "/v1/*"}
                    ]
                },
            },
        }
        self.valid(spec)
        del spec["sandbox"]["template"]
        self.invalid(spec, "requires a template")
        spec["sandbox"] = {"provider": "none", "network": {"allowlist": []}}
        self.invalid(spec, "network_l3")
        spec["sandbox"] = {
            "provider": "reference-container",
            "template": "x",
            "files": [{"source": "../secret", "target": "/x"}],
        }
        self.invalid(spec, "escapes")

    def test_sandbox_l7_requires_specific_capability(self):
        spec = {
            **base(),
            "sandbox": {
                "provider": "l3",
                "network": {"allowlist": [{"host": "example.com", "path": "/v1"}]},
            },
        }
        catalog = {
            "version": 1,
            "providers": {
                "sandbox:l3": {
                    "features": ["network_l3"],
                    "config_schema": {"type": "object"},
                }
            },
        }
        self.invalid(spec, "network_l7", catalog=catalog)

    def test_quota_accounting_and_ports(self):
        spec = {
            **base(),
            "sandbox": {
                "provider": "reference-container",
                "template": "x",
                "limits": {"max_commands_per_day": 10},
            },
        }
        self.invalid(spec)
        spec["sandbox"]["limits"]["accounting_scope"] = "agent"
        self.valid(spec)
        spec["sandbox"]["ports"] = [{"port": 3000}, {"port": 3000}]
        self.invalid(spec, "duplicate port")

    def test_policy_triggers_and_final_decision_contract(self):
        spec = {
            **base(),
            "guardrails": {
                "policies": [
                    {"name": "check", "type": "function", "function": "pkg.check"}
                ]
            },
        }
        self.invalid(spec)
        spec["guardrails"]["policies"][0]["on"] = ["tool.pre"]
        self.valid(spec)
        spec["guardrails"]["resolution"] = "first_match"
        self.invalid(spec)

    def test_filter_streaming_and_fail_open_critical_categories(self):
        spec = {
            **base(),
            "guardrails": {
                "filters": [
                    {"id": "f", "ref": "reference:content-filter", "on": ["model.post"]}
                ],
                "filter_policy": {
                    "categories": {"pii": {"action": "redact"}},
                    "critical_categories": ["pii"],
                    "streaming": {"stream_first": False},
                },
            },
        }
        self.valid(spec)
        spec["guardrails"]["filter_policy"]["streaming"]["stream_first"] = True
        self.invalid(spec)
        spec["guardrails"]["filter_policy"]["streaming"]["stream_first"] = False
        spec["guardrails"]["filter_policy"]["categories"]["pii"]["action"] = "allow"
        self.invalid(spec, "critical categories")

    def test_digest_alone_is_not_signature(self):
        spec = {
            **base(),
            "guardrails": {
                "packages": [
                    {"ref": "org/policy", "signature": {"digest": "sha256:" + "a" * 64}}
                ]
            },
        }
        self.invalid(spec)

    def test_mcp_platform_extensions_are_typed(self):
        spec = {
            **base(),
            "mcp": {
                "x": {
                    "type": "stdio",
                    "command": "demo",
                    "extensions": {"dev.agent-spec": {"allowed_tools": 3}},
                }
            },
        }
        self.invalid(spec)

    def test_mcp_direct_connection_with_tool_policy_rejected(self):
        spec = {
            **base(),
            "mcp": {
                "x": {
                    "type": "stdio",
                    "command": "demo",
                    "extensions": {"dev.agent-spec": {"proxy_mode": "direct"}},
                }
            },
            "guardrails": {
                "policies": [
                    {
                        "name": "check",
                        "type": "rule",
                        "on": ["tool.pre"],
                        "check": {"expr": "true"},
                        "enforce": {"action": "deny"},
                    }
                ]
            },
        }
        self.invalid(spec, "direct MCP")
        spec["guardrails"] = {
            "filters": [
                {"id": "check", "ref": "reference:content-filter", "on": ["tool.post"]}
            ]
        }
        self.invalid(spec, "direct MCP")
        del spec["guardrails"]
        spec["runtime"] = {
            "hooks": [
                {"id": "observe", "ref": "builtin:observe", "subscribes": ["tool.pre"]}
            ]
        }
        self.invalid(spec, "direct MCP")

    def test_telemetry_signal_and_histogram_contracts(self):
        spec = {
            **base(),
            "telemetry": {
                "exporters": [
                    {
                        "id": "local",
                        "provider": "local",
                        "signals": ["metrics"],
                        "config": {"path": "out"},
                    }
                ],
                "metrics": {
                    "latency_buckets": ["10ms", "1s"],
                    "quantiles": [0.5, 0.95],
                },
            },
        }
        self.valid(spec)
        spec["telemetry"]["metrics"]["latency_buckets"] = ["1s", "10ms"]
        self.invalid(spec, "increasing")
        spec["telemetry"]["metrics"]["latency_buckets"] = [50, 95, 99]
        self.invalid(spec)

    def test_audit_and_access_cannot_configure_tenant_authority(self):
        self.invalid(
            {**base(), "telemetry": {"audit": {"backend": "custom", "events": []}}}
        )
        spec = {
            **base(),
            "access": {
                "statements": [
                    {
                        "sid": "x",
                        "effect": "deny",
                        "principal": {"type": "group", "id": "external"},
                        "actions": ["read_raw"],
                        "resource": {"type": "trajectory", "id": "self/*"},
                    }
                ]
            },
        }
        self.valid(spec)
        spec["access"]["statements"][0]["resource"]["id"] = "*"
        self.invalid(spec, "Agent-local")
        self.invalid({**base(), "access": {"backend": {"type": "iam-delegate"}}})

    def test_eval_local_benchmark_and_quality_cost_gates(self):
        e = evaluation()
        e["metrics"].append(
            {
                "metric_id": "cost",
                "direction": "lower",
                "aggregation": "mean",
                "scorer": {"ref": "builtin:cost_usd"},
            }
        )
        e["gates"] = [{"metric": "quality", "min": 0.9}, {"metric": "cost", "max": 1}]
        self.valid({**base(), "eval": e}, files={"cases.jsonl": '{"input":"x"}\n'})
        e["gates"][0]["metric"] = "unknown"
        self.invalid(
            {**base(), "eval": e}, "unknown metric", files={"cases.jsonl": "{}"}
        )

    def test_eval_external_suite_resolves_dataset_relative_to_suite(self):
        e = evaluation()
        self.valid(
            {**base(), "eval": "evals/suite.yaml"},
            files={"evals/suite.yaml": yaml.safe_dump(e), "evals/cases.jsonl": "{}"},
        )

    def test_eval_reference_requirements_and_trace_completeness(self):
        e = evaluation()
        e["metrics"][0]["requires_reference"] = True
        self.invalid(
            {**base(), "eval": e}, "reference_field", files={"cases.jsonl": "{}"}
        )
        e["metrics"][0]["reference_field"] = "expected"
        self.invalid(
            {**base(), "eval": e, "telemetry": {"trajectory": {"sample_ratio": 0.1}}},
            "unsampled",
            files={"cases.jsonl": "{}"},
        )

    def experiment(self):
        e = evaluation()
        e["experiments"] = {
            "baseline": "a",
            "variants": [
                {"name": "a", "overrides": {}},
                {"name": "b", "overrides": {"instructions": "short"}},
            ],
            "sample_size": 20,
            "metrics": ["quality"],
            "primary_metric": "quality",
            "min_effect": 0.02,
            "significance": {"method": "bootstrap"},
        }
        return {**base(), "instructions": "long", "eval": e}

    def test_paired_experiment_and_scoped_variant_validation(self):
        spec = self.experiment()
        self.valid(spec, files={"cases.jsonl": "{}"})
        spec["eval"]["experiments"]["variants"][1]["overrides"] = {
            "prompt": "invalid-field"
        }
        self.invalid(spec, "Additional properties", files={"cases.jsonl": "{}"})

    def test_experiment_names_metrics_baseline_and_single_factor(self):
        spec = self.experiment()
        x = spec["eval"]["experiments"]
        x["baseline"] = "missing"
        self.invalid(spec, "baseline", files={"cases.jsonl": "{}"})
        x["baseline"] = "a"
        x["primary_metric"] = "missing"
        self.invalid(spec, "primary metric", files={"cases.jsonl": "{}"})
        x["primary_metric"] = "quality"
        x["single_factor"] = True
        x["variants"][1]["overrides"]["runtime"] = {"limits": {"timeout": "1m"}}
        self.invalid(spec, "single_factor", files={"cases.jsonl": "{}"})

    def test_experiment_statistics_have_method_specific_fields(self):
        spec = self.experiment()
        spec["eval"]["experiments"]["significance"] = {
            "method": "bayesian",
            "alpha": 0.05,
        }
        self.invalid(spec, files={"cases.jsonl": "{}"})
        spec["eval"]["experiments"]["significance"] = {
            "method": "bayesian",
            "posterior_threshold": 0.95,
            "model_ref": "org/posterior-v1",
        }
        catalog = {
            "version": 1,
            "statistics": {
                "org/posterior-v1": {
                    "config_schema": {"type": "object"},
                    "features": [],
                }
            },
        }
        self.valid(spec, files={"cases.jsonl": "{}"}, catalog=catalog)

    def test_plugin_exports_are_references_and_validate_inputs_schema(self):
        spec = {
            **base(),
            "tools": {"functions": [tool()]},
            "plugin": {
                "name": "org/search",
                "version": "1",
                "exports": {"tools": ["search"]},
            },
        }
        self.valid(spec)
        spec["plugin"]["exports"]["tools"] = ["missing"]
        self.invalid(spec, "unresolved export")
        spec["plugin"]["exports"]["tools"] = ["search"]
        spec["plugin"]["inputs"] = {"type": "bad"}
        self.invalid(spec, "JSON Schema")

    def test_import_versions_integrity_and_configuration(self):
        spec = {
            **base(),
            "uses": [{"ref": "org/search", "version": "1", "with": {"limit": 5}}],
        }
        report = self.validate(spec)
        self.assertFalse(report.is_valid(strict=True))
        self.assertTrue(report.is_valid())
        catalog = {
            "version": 1,
            "packages": {
                "org/search": {
                    "version": "1",
                    "exports": {"tools": ["search"]},
                    "integrity": "sha256:" + "a" * 64,
                    "inputs_schema": {
                        "type": "object",
                        "properties": {"limit": {"type": "integer"}},
                        "required": ["limit"],
                        "additionalProperties": False,
                    },
                    "components": {
                        "tools/search": {
                            **tool(),
                            "idempotent": True,
                            "retry": {"max_attempts": 1},
                        }
                    },
                    "bindings": [
                        {
                            "input": "limit",
                            "target": "tools/search",
                            "path": "/retry/max_attempts",
                        }
                    ],
                }
            },
        }
        self.valid(spec, catalog=catalog)
        spec["uses"][0]["version"] = "2"
        self.invalid(spec, "version", catalog=catalog)
        spec["uses"][0]["version"] = "1"
        spec["uses"][0]["with"]["limit"] = "bad"
        self.invalid(spec, catalog=catalog)

    def test_v1_migration_preserves_simple_values_and_does_not_mutate(self):
        original = {
            "spec_version": 1,
            "name": "old",
            "model": {
                "name": "reference/text",
                "reasoning_effort": "high",
                "max_completion_tokens": 1000,
            },
            "instructions": "AGENTS.md",
            "memory": {"provider": "builtin", "write_policy": "readonly"},
            "trajectory": {"sink": "jsonl.zstd", "path": "out"},
        }
        snapshot = copy.deepcopy(original)
        result = migrate_spec(original)
        self.assertEqual(snapshot, original)
        self.assertEqual(result["model"]["routing"]["primary"], "main")
        self.assertEqual(
            result["models"]["main"]["model_params"]["max_output_tokens"], 1000
        )
        self.assertEqual(result["telemetry"]["trajectory"]["compression"], "zstd")
        self.valid(result, files={"AGENTS.md": "prompt"})

    def test_invalid_v1_input_is_rejected_before_migration(self):
        for fields in [{"model": 2}, {"agents": 3}, {"memory": "wrong"}]:
            with self.subTest(fields=fields), self.assertRaises(MigrationError):
                migrate_spec({"spec_version": 1, "name": "broken", **fields})

    def test_package_dependencies_and_guardrail_digests(self):
        descriptor = {
            "version": "1",
            "exports": {"guardrails": ["deny"]},
            "integrity": "sha256:" + "a" * 64,
            "inputs_schema": {"type": "object"},
        }
        catalog = {"version": 1, "packages": {"org/policy": descriptor}}
        spec = {
            **base(),
            "plugin": {
                "name": "test",
                "version": "1",
                "exports": {"harness": True},
                "dependencies": [{"ref": "org/policy", "version": "1"}],
            },
        }
        self.valid(spec, catalog=catalog)
        spec["plugin"]["dependencies"][0]["version"] = "2"
        self.invalid(spec, "version", catalog=catalog)
        spec = {
            **base(),
            "guardrails": {
                "packages": [{"ref": "org/policy", "integrity": "sha256:" + "b" * 64}]
            },
        }
        self.invalid(spec, "integrity", catalog=catalog)
        spec["guardrails"]["packages"][0]["integrity"] = descriptor["integrity"]
        self.valid(spec, catalog=catalog)
        spec["guardrails"]["packages"][0]["signature"] = {
            "digest": "sha256:" + "b" * 64,
            "bundle": "signed.bundle",
            "signer": "example",
        }
        self.invalid(spec, "signature digest", catalog=catalog)

    def test_ambiguous_migrations_fail_without_partial_result(self):
        for fields in [
            {"model": {"name": "x", "fallback_models": ["y"]}},
            {"plugin": {"name": "x"}},
            {"harness": {"adapter": "x", "compaction": {}}},
            {"eval": {"dataset": "x"}},
            {"sandbox": {"type": "container", "container_image": "x"}},
        ]:
            with self.subTest(fields=fields), self.assertRaises(MigrationError):
                migrate_spec({"spec_version": 1, "name": "x", **fields})

    def test_cli_strict_exit_code_and_normalized_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "agent.yaml"
            out = root / "normalized.yaml"
            source.write_text(yaml.safe_dump(modeled()), encoding="utf-8")
            cmd = [
                sys.executable,
                "-B",
                str(ROOT / "validator/agent_spec_validator.py"),
                "--strict",
                str(source),
                "--normalized-output",
                str(out),
            ]
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(out.exists())
            before = out.read_bytes()
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(out.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
