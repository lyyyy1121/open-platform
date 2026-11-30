"""Pluggability uses existing Plugin composition and explicit capability selectors."""

import json
import tempfile
import unittest
from pathlib import Path
import yaml
from agentspec.compiler import SpecCompiler
from agentspec.execution import execution_issues
from agentspec.registry import HarnessRegistry


class PluggableSlotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.caps = HarnessRegistry().capabilities_map()

    def compile(self, **fields):
        path = self.root / "agent.yaml"
        path.write_text(
            yaml.safe_dump(
                {
                    "spec_version": "0.1",
                    "name": "sample",
                    "harness": {"adapter": "codex"},
                    **fields,
                }
            ),
            encoding="utf-8",
        )
        return SpecCompiler(self.caps).compile_file(path)

    def valid(self, **fields):
        plan, report = self.compile(**fields)
        self.assertIsNotNone(plan, [d.to_dict() for d in report.items])
        self.assertTrue(report.is_valid(strict=True))
        return plan

    def invalid(self, code, **fields):
        plan, report = self.compile(**fields)
        self.assertIsNone(plan)
        self.assertIn(code, [d.code for d in report.errors])
        return report

    def make_plugin(self, name, **values):
        folder = self.root / name
        folder.mkdir()
        (folder / "plugin.yaml").write_text(
            yaml.safe_dump({"spec_version": "0.1", "name": name, **values}),
            encoding="utf-8",
        )
        return folder

    def test_named_model_maps_merge_by_name_and_override_only_collisions(self):
        self.make_plugin(
            "a", models={"writer": {"name": "openai/a"}, "judge": {"name": "openai/b"}}
        )
        self.make_plugin("b", models={"reviewer": {"name": "openai/c"}})
        plan = self.valid(plugins=["./a", "./b"])
        self.assertEqual(set(plan.model_pool), {"writer", "judge", "reviewer"})
        self.make_plugin("c", models={"writer": {"name": "openai/d"}})
        self.invalid("E_PLATFORM_FACET_COLLISION", plugins=["./a", "./c"])
        plan = self.valid(plugins=["./a", {"ref": "./c", "override": True}])
        self.assertEqual(plan.model_pool["writer"]["name"], "openai/d")
        self.assertIn("judge", plan.model_pool)

    def test_filter_override_is_explicit_and_inline_duplicates_are_errors(self):
        item = {"filter_id": "f", "stage_scope": "input", "config": {"threshold": 0.5}}
        self.make_plugin("a", guardrails={"filters": [item]})
        changed = {**item, "config": {"threshold": 0.9}}
        self.make_plugin("b", guardrails={"filters": [changed]})
        self.invalid("E_PLATFORM_FACET_COLLISION", plugins=["./a", "./b"])
        plan = self.valid(plugins=["./a", {"ref": "./b", "override": True}])
        self.assertEqual(plan.guardrail_extensions["filters"], [changed])
        self.invalid("E_DUPLICATE_DECLARATION", guardrails={"filters": [item, item]})

    def test_named_instances_reuse_one_filter_without_colliding(self):
        filters = [
            {
                "name": category,
                "filter_id": "detector",
                "stage_scope": "input",
                "config": {"category": category},
            }
            for category in ("pii", "injection")
        ]
        self.assertEqual(
            self.valid(guardrails={"filters": filters}).guardrail_extensions["filters"],
            filters,
        )
        filters[1]["name"] = "pii"
        self.invalid("E_DUPLICATE_DECLARATION", guardrails={"filters": filters})

    def test_old_plugin_ref_and_parameter_binding_supply_new_capabilities(self):
        self.make_plugin(
            "capabilities",
            config_schema={"limit": {"type": "integer", "required": True}},
            runtime={"max_tool_calls": "${config.limit}"},
            context={"assembly": {"budget": 1000}},
            memory={
                "provider": "custom:memory",
                "config": {"limit": "${config.limit}"},
            },
        )
        plan = self.valid(
            plugins=[
                {
                    "ref": "./capabilities",
                    "with": {"limit": 5},
                    "select": {"memory": True, "runtime": True},
                }
            ]
        )
        self.assertEqual(
            plan.memory, {"provider": "custom:memory", "config": {"limit": 5}}
        )
        self.assertEqual(plan.runtime, {"max_tool_calls": 5})
        self.assertEqual(plan.context, {})

    def test_no_second_generic_reference_or_catalog_language(self):
        for fields in (
            {"memory": {"provider": {"ref": "mem"}}},
            {"memory": {"provider": "builtin", "store": {"ref": "store"}}},
            {"rag": {"provider": {"ref": "rag"}, "sources": []}},
            {"sandbox": {"provider": {"ref": "sandbox"}, "template": "python"}},
            {"telemetry": {"profile": {"ref": "profile"}}},
            {"identity": {"profile": {"ref": "identity"}}},
            {"guardrails": {"filters": [{"ref": "filter", "stage_scope": "input"}]}},
            {
                "context": {
                    "assembly": {"budget": 1000},
                    "compression": {"compressor": {"ref": "c"}},
                }
            },
            {"component_catalog": {"components": {}, "bindings": {}}},
        ):
            with self.subTest(fields=fields):
                self.invalid("E_SCHEMA_INVALID", **fields)

    def test_context_selects_existing_sources_without_alias_or_second_retriever(self):
        fields = {
            "memory": {"provider": "builtin"},
            "rag": {
                "provider": "custom:retrieval",
                "sources": [{"name": "memory", "index": "kb://memory"}],
            },
        }
        ctx = {
            "sources": [{"name": "memory"}, {"name": "rag.memory"}],
            "assembly": {
                "budget": 1000,
                "quotas": {"memory": "40%", "rag.memory": "60%"},
            },
        }
        self.valid(**fields, context=ctx)
        self.invalid(
            "E_CONTEXT_SOURCE",
            context={"sources": [{"name": "memory"}], "assembly": {"budget": 1000}},
        )
        self.invalid(
            "E_SCHEMA_INVALID",
            **fields,
            context={**ctx, "sources": [{"name": "alias", "ref": "memory"}]}
        )
        self.invalid(
            "E_SCHEMA_INVALID",
            **fields,
            context={
                **ctx,
                "sources": [{"name": "remote", "retriever": {"ref": "remote"}}],
            }
        )

    def test_workload_identity_cannot_be_inherited_from_a_plugin(self):
        self.make_plugin("identity", identity={"profile": "publisher-account"})
        self.invalid("E_SCHEMA_INVALID", plugins=["./identity"])
        self.invalid(
            "E_SCHEMA_INVALID",
            identity={"profile": "worker"},
            exports={"identity": True},
        )

    def test_agent_cannot_configure_platform_governance(self):
        for fields in (
            {"telemetry": {"endpoint": "http://collector"}},
            {"telemetry": {"audit": {"retention": "1s"}}},
            {"sandbox": {"limits": {"max_commands_per_day": 10}}},
            {"identity": {"permissions": {"bindings": []}}},
        ):
            self.invalid("E_SCHEMA_INVALID", **fields)

    def policy_fixture(self):
        folder = self.make_plugin(
            "rules",
            guardrails={
                "policy": {
                    "package": "./policy.yaml",
                    "version": "v1",
                    "config": {"limit": 5},
                }
            },
        )
        (folder / "tests").mkdir()
        (folder / "rules.yaml").write_text("rules: []\n", encoding="utf-8")
        manifest = {
            "spec_version": "0.1",
            "kind": "policy-package",
            "name": "rules",
            "version": "v1",
            "rules": "rules.yaml",
            "tests": "tests",
            "config_schema": {
                "type": "object",
                "properties": {"limit": {"type": "integer"}},
                "additionalProperties": False,
            },
        }
        path = folder / "policy.yaml"
        path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        return path, manifest

    def test_local_policy_uses_plugin_root_and_remains_an_unexecuted_draft(self):
        path, manifest = self.policy_fixture()
        plan, report = self.compile(plugins=["./rules"])
        self.assertIsNotNone(plan)
        self.assertIn("I_POLICY_RELEASE_PENDING", [d.code for d in report.items])
        self.assertTrue(execution_issues(plan))
        self.assertEqual(
            plan.platform_origins["guardrails.policy"], str(path.parent.resolve())
        )
        manifest["rules"] = "../outside.yaml"
        path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        self.invalid("E_PATH_ESCAPE", plugins=["./rules"])

    def test_local_policy_checks_artifact_version_and_configuration(self):
        path, manifest = self.policy_fixture()
        manifest["version"] = "v2"
        path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        self.invalid("E_POLICY_VERSION", plugins=["./rules"])
        manifest["version"] = "v1"
        manifest["config_schema"] = {"type": "nonsense"}
        path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        self.invalid("E_POLICY_CONFIG_SCHEMA", plugins=["./rules"])
        manifest["config_schema"] = {"$ref": "https://example.invalid/config.json"}
        path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        self.invalid("E_POLICY_CONFIG", plugins=["./rules"])

    def test_policy_configuration_errors_do_not_disclose_values(self):
        path, manifest = self.policy_fixture()
        plugin = yaml.safe_load(
            (path.parent / "plugin.yaml").read_text(encoding="utf-8")
        )
        plugin["guardrails"]["policy"]["config"]["limit"] = "secret-sentinel"
        (path.parent / "plugin.yaml").write_text(
            yaml.safe_dump(plugin), encoding="utf-8"
        )
        report = self.invalid("E_POLICY_CONFIG", plugins=["./rules"])
        self.assertNotIn(
            "secret-sentinel", json.dumps([d.to_dict() for d in report.items])
        )

    def test_streaming_does_not_release_output_before_fail_closed_checks(self):
        guards = {
            "filters": [{"filter_id": "detector", "stage_scope": "output"}],
            "filter_policy": {
                "categories": {"pii": {"action": "warn"}},
                "streaming": {"stream_first": True},
            },
        }
        self.invalid("E_FILTER_STREAMING", guardrails=guards)
        guards["filter_policy"]["fail_policy"] = "fail-open"
        self.valid(guardrails=guards)
        guards["filter_policy"]["critical_categories"] = ["pii"]
        self.invalid("E_FILTER_STREAMING", guardrails=guards)
