"""Additional v0.1 contract checks; no live model or runtime service is used."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

import yaml
from agentspec.compiler import SpecCompiler
from agentspec.registry import HarnessRegistry
from agentspec.loader import PluginResolver
from agentspec.diagnostics import DiagnosticReport
from agentspec.plugin_packager import query_compatible_plugins


def plugin(name="pack"):
    return {"spec_version": "0.1", "name": name, "version": "1.0.0"}


def function(name="lookup"):
    return {
        "name": name,
        "description": "Lookup",
        "runtime": "client",
        "parameters": {"type": "object", "properties": {}},
    }


def policy():
    return {
        "policies": [
            {
                "name": "protect",
                "type": "rule",
                "on": ["tool_call"],
                "check": {"expr": "false"},
                "enforce": {"action": "deny"},
            }
        ]
    }


class ContractTests(unittest.TestCase):
    def compile(self, packages=None, mounts=None, **fields):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, package in (packages or {}).items():
                folder = root / name
                folder.mkdir()
                (folder / "plugin.yaml").write_text(
                    yaml.safe_dump(package), encoding="utf-8"
                )
            spec = {
                "spec_version": "0.1",
                "name": "test",
                "harness": {"adapter": "codex"},
                **fields,
            }
            if mounts is not None:
                spec["plugins"] = mounts
            path = root / "agent.yaml"
            path.write_text(yaml.safe_dump(spec), encoding="utf-8")
            return SpecCompiler(HarnessRegistry().capabilities_map()).compile_file(path)

    def valid(self, *args, **kwargs):
        plan, report = self.compile(*args, **kwargs)
        self.assertIsNotNone(plan, [d.to_dict() for d in report.items])
        self.assertTrue(
            report.is_valid(strict=True), [d.to_dict() for d in report.items]
        )
        return plan

    def invalid(self, *args, code=None, **kwargs):
        plan, report = self.compile(*args, **kwargs)
        self.assertIsNone(plan)
        self.assertFalse(report.is_valid())
        if code:
            self.assertIn(code, [d.code for d in report.errors])
        return report

    def test_declared_types_constraints_and_bool_integer_distinction(self):
        for kind, value in [
            ("string", 123),
            ("integer", True),
            ("number", "2"),
            ("boolean", "false"),
            ("file", 3),
        ]:
            with self.subTest(kind=kind):
                p = {
                    **plugin(),
                    "config_schema": {"value": {"type": kind, "required": True}},
                }
                self.invalid(
                    {"pack": p},
                    [{"ref": "./pack", "with": {"value": value}}],
                    code="E_PLUGIN_CONFIG_TYPE",
                )
        p = {
            **plugin(),
            "config_schema": {
                "count": {"type": "integer", "minimum": 1, "maximum": 10}
            },
        }
        self.valid({"pack": p}, [{"ref": "./pack", "with": {"count": 3}}])
        self.invalid(
            {"pack": p},
            [{"ref": "./pack", "with": {"count": 0}}],
            code="E_PLUGIN_CONFIG_TYPE",
        )

    def test_defaults_checked_even_when_overridden(self):
        p = {
            **plugin(),
            "config_schema": {"count": {"type": "integer", "default": "bad"}},
        }
        self.invalid(
            {"pack": p},
            [{"ref": "./pack", "with": {"count": 2}}],
            code="E_PLUGIN_CONFIG_DEFAULT",
        )

    def test_missing_null_unknown_and_empty_schema_inputs(self):
        p = {
            **plugin(),
            "config_schema": {"count": {"type": "integer", "required": True}},
        }
        self.invalid({"pack": p}, [{"ref": "./pack"}], code="E_PLUGIN_CONFIG_MISSING")
        self.invalid(
            {"pack": p},
            [{"ref": "./pack", "with": {"count": None}}],
            code="E_PLUGIN_CONFIG_TYPE",
        )
        self.invalid(
            {"pack": plugin()},
            [{"ref": "./pack", "with": {"unknown": 1}}],
            code="E_PLUGIN_CONFIG_UNKNOWN",
        )

    def test_whole_field_interpolation_preserves_types(self):
        p = {
            **plugin(),
            "config_schema": {"count": {"type": "integer", "default": 3}},
            "memory": {"provider": "builtin", "top_k": "${config.count}"},
        }
        plan = self.valid({"pack": p}, [{"ref": "./pack"}])
        self.assertEqual(plan.memory["top_k"], 3)
        self.assertIsInstance(plan.memory["top_k"], int)

    def test_resolved_values_are_validated_against_facet_schema(self):
        p = {
            **plugin(),
            "config_schema": {"count": {"type": "string", "default": "three"}},
            "memory": {"provider": "builtin", "top_k": "${config.count}"},
        }
        self.invalid({"pack": p}, [{"ref": "./pack"}], code="E_SCHEMA_INVALID")

    def test_unbound_references_are_rejected(self):
        p = {
            **plugin(),
            "memory": {"provider": "builtin", "top_k": "${config.missing}"},
        }
        self.invalid({"pack": p}, [{"ref": "./pack"}], code="E_PLUGIN_CONFIG_REFERENCE")

    def test_template_and_resolved_errors_do_not_echo_secrets(self):
        secret = "sensitive-review-fixture"
        p = {
            **plugin(),
            "config_schema": {"token": {"type": "integer", "sensitive": True}},
        }
        report = self.invalid(
            {"pack": p},
            [{"ref": "./pack", "with": {"token": secret}}],
            code="E_PLUGIN_CONFIG_TYPE",
        )
        self.assertNotIn(secret, json.dumps([d.to_dict() for d in report.items]))
        p["mcp"] = {
            "service": {
                "type": "stdio",
                "command": "demo",
                "env": {"TOKEN": "${config.token}"},
            }
        }
        report = self.invalid(
            {"pack": p},
            [{"ref": "./pack", "with": {"token": 987654321}}],
            code="E_SCHEMA_INVALID",
        )
        self.assertNotIn("987654321", json.dumps([d.to_dict() for d in report.items]))

    def test_selection_filters_optional_facets_but_retains_guardrails(self):
        p = {
            **plugin(),
            "tools": {"functions": [function("first"), function("second")]},
            "memory": {"provider": "builtin"},
            "guardrails": policy(),
        }
        plan = self.valid(
            {"pack": p}, [{"ref": "./pack", "select": {"tools": ["first"]}}]
        )
        self.assertEqual([f.name for f in plan.functions], ["first"])
        self.assertIsNone(plan.memory)
        self.assertEqual([p.name for p in plan.policies], ["protect"])

    def test_omitting_selection_preserves_whole_package(self):
        p = {
            **plugin(),
            "tools": {"functions": [function()]},
            "memory": {"provider": "builtin"},
        }
        plan = self.valid({"pack": p}, [{"ref": "./pack"}])
        self.assertEqual(len(plan.functions), 1)
        self.assertIsNotNone(plan.memory)

    def test_unknown_selection_and_disabled_guardrails_rejected(self):
        p = {**plugin(), "tools": {"functions": [function()]}, "guardrails": policy()}
        self.invalid(
            {"pack": p},
            [{"ref": "./pack", "select": {"tools": ["missing"]}}],
            code="E_COMPONENT_NOT_FOUND",
        )
        self.invalid(
            {"pack": p},
            [{"ref": "./pack", "select": {"guardrails": False}}],
            code="E_SCHEMA_INVALID",
        )

    def test_native_or_unresolved_packages_cannot_claim_component_selection(self):
        self.invalid(
            mounts=[{"ref": "codex:external@1.0.0", "select": {"tools": ["x"]}}],
            code="E_PLUGIN_SELECTION_UNSUPPORTED",
        )
        self.invalid(
            mounts=[{"ref": "org/external", "select": {"memory": True}}],
            code="E_PLUGIN_SELECTION_UNSUPPORTED",
        )

    def test_mandatory_native_overlay_cannot_be_silently_filtered(self):
        p = {**plugin(), "x-harness": {"codex": {"required": True, "settings": {}}}}
        self.invalid(
            {"pack": p},
            [{"ref": "./pack", "select": {}}],
            code="E_PLUGIN_SELECTION_UNSUPPORTED",
        )

    def test_memory_and_rag_require_explicit_plugin_override(self):
        for facet, value in [
            ("memory", {"provider": "builtin"}),
            (
                "rag",
                {"provider": "hybrid", "sources": [{"name": "docs", "index": "docs"}]},
            ),
        ]:
            with self.subTest(facet=facet):
                packages = {
                    "first": {**plugin("first"), facet: value},
                    "second": {**plugin("second"), facet: value},
                }
                mounts = [{"ref": "./first"}, {"ref": "./second"}]
                self.invalid(packages, mounts, code="E_FACET_CONFLICT")
                mounts[1]["override"] = True
                self.valid(packages, mounts)
                mounts[1].pop("override")
                mounts[1]["select"] = {}
                self.valid(packages, mounts)

    def test_self_overlay_precedence_remains_compatible(self):
        p = {**plugin(), "memory": {"provider": "builtin", "top_k": 3}}
        plan = self.valid(
            {"pack": p}, [{"ref": "./pack"}], memory={"provider": "builtin", "top_k": 9}
        )
        self.assertEqual(plan.memory["top_k"], 9)

    def test_builtin_collisions_are_not_silent(self):
        p = {**plugin(), "tools": {"builtins": ["shell"]}}
        q = {**copy.deepcopy(p), "name": "second"}
        self.invalid(
            {"pack": p, "second": q},
            [{"ref": "./pack"}, {"ref": "./second"}],
            code="E_DUPLICATE_TOOL",
        )
        self.valid(
            {"pack": p, "second": q},
            [{"ref": "./pack"}, {"ref": "./second", "override": True}],
        )

    def test_local_package_version_constraint_is_enforced(self):
        self.valid({"pack": plugin()}, [{"ref": "./pack", "version": "^1.0.0"}])
        self.invalid(
            {"pack": plugin()},
            [{"ref": "./pack", "version": ">=2.0.0"}],
            code="E_PLUGIN_VERSION",
        )
        unversioned = plugin()
        del unversioned["version"]
        self.invalid(
            {"pack": unversioned},
            [{"ref": "./pack", "version": "^1.0.0"}],
            code="E_PLUGIN_VERSION",
        )

    def test_unresolved_registry_and_digest_do_not_pass_strict(self):
        _, report = self.compile(mounts=[{"ref": "org/external"}])
        self.assertTrue(report.is_valid())
        self.assertFalse(report.is_valid(strict=True))
        _, report = self.compile(
            {"pack": plugin()}, [{"ref": "./pack", "integrity": "sha256:" + "a" * 64}]
        )
        self.assertTrue(report.is_valid())
        self.assertFalse(report.is_valid(strict=True))

    def test_agent_exports_are_checked_against_the_compiled_agent(self):
        p = {**plugin(), "tools": {"functions": [function()]}, "guardrails": policy()}
        plan = self.valid(
            {"pack": p}, [{"ref": "./pack"}], exports={"tools": ["lookup"]}
        )
        self.assertEqual(plan.exports, {"tools": ["lookup"], "guardrails": True})
        self.invalid(
            {"pack": p},
            [{"ref": "./pack"}],
            exports={"tools": ["missing"]},
            code="E_COMPONENT_NOT_FOUND",
        )
        self.invalid(exports={"memory": False}, code="E_COMPONENT_NOT_FOUND")

    def test_deselected_components_cannot_be_exported(self):
        p = {**plugin(), "tools": {"functions": [function()]}}
        self.invalid(
            {"pack": p},
            [{"ref": "./pack", "select": {}}],
            exports={"tools": ["lookup"]},
            code="E_COMPONENT_NOT_FOUND",
        )

    def test_catalog_metadata_does_not_require_runtime_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "pack"
            folder.mkdir()
            p = {
                **plugin(),
                "config_schema": {
                    "token": {"type": "string", "required": True, "sensitive": True}
                },
                "mcp": {
                    "remote": {
                        "type": "stdio",
                        "command": "demo",
                        "env": {"TOKEN": "${config.token}"},
                    }
                },
            }
            (folder / "plugin.yaml").write_text(yaml.safe_dump(p), encoding="utf-8")
            self.assertEqual(
                [p["name"] for p in query_compatible_plugins([folder], "codex")],
                ["pack"],
            )
            report = DiagnosticReport()
            self.assertIsNone(
                PluginResolver().resolve_mount(
                    "./pack", folder.parent, "plugins[0]", report
                )
            )
            self.assertIn("E_PLUGIN_CONFIG_MISSING", [d.code for d in report.errors])

    def test_old_v2_protocol_is_not_a_second_compilation_path(self):
        self.invalid(spec_version=2, code="E_SCHEMA_INVALID")

    def test_documented_example_passes_strict(self):
        path = (
            Path(__file__).resolve().parent.parent
            / "examples/plugin-selection/agent.yaml"
        )
        plan, report = SpecCompiler(HarnessRegistry().capabilities_map()).compile_file(
            path
        )
        self.assertIsNotNone(plan, report.items)
        self.assertTrue(report.is_valid(strict=True), report.items)
