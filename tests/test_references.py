"""Architecture contracts: reusable implementations are not platform authority."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

import yaml

from agentspec.compiler import SpecCompiler
from agentspec.execution import execution_issues
from agentspec.plugin_packager import export_plugin_for_target
from agentspec.registry import HarnessRegistry


def descriptor(kind, **extra):
    return {
        "kind": kind,
        "version": "1.2.3",
        "contract": f"agentspec.{kind}/v1",
        "config_schema": {"type": "object", "additionalProperties": False},
        **extra,
    }


def permission(name="papers"):
    return {"actions": ["read"], "resource": {"type": "knowledge", "id": name}}


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.caps = HarnessRegistry().capabilities_map()

    def compile(self, catalog=None, **fields):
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
        return SpecCompiler(self.caps, component_catalog=catalog).compile_file(path)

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

    def test_unresolved_declarations_preserve_requirements_without_claiming_resolution(
        self,
    ):
        plan, report = self.compile(
            memory={
                "provider": {"ref": "mem", "version": "1.2.3", "requires": ["search"]}
            }
        )
        self.assertTrue(report.is_valid(strict=True))
        self.assertTrue(any(d.code == "I_REFERENCE_UNRESOLVED" for d in report.items))
        entry = plan.reference_requirements[0]
        self.assertEqual(entry["status"], "unresolved")
        self.assertEqual(entry["requires"], ["search"])
        self.assertIn("memory.provider.reference", "\n".join(execution_issues(plan)))

    def test_catalog_checks_config_and_preserves_exact_implementation_version(self):
        meta = descriptor(
            "memory",
            capabilities=["search"],
            config_schema={
                "type": "object",
                "properties": {"limit": {"type": "integer", "minimum": 1}},
                "required": ["limit"],
                "additionalProperties": False,
            },
        )
        catalog = {"components": {"mem": meta}, "bindings": {}}
        value = {
            "ref": "mem",
            "version": "1.2.3",
            "config": {"limit": 3},
            "requires": ["search"],
        }
        plan = self.valid(catalog=catalog, memory={"provider": value})
        self.assertEqual(plan.memory["provider"], "mem")
        self.assertEqual(plan.memory["config"], {"limit": 3})
        self.assertEqual(plan.reference_requirements[0]["version"], "1.2.3")
        self.assertEqual(plan.reference_requirements[0]["status"], "resolved")
        self.assertTrue(
            execution_issues(plan)
        )  # metadata resolution does not instantiate a backend
        bad = {**value, "config": {"limit": "sensitive-sentinel-value"}}
        report = self.invalid(
            "E_REFERENCE_CONFIG", catalog=catalog, memory={"provider": bad}
        )
        self.assertNotIn(
            "sensitive-sentinel-value", json.dumps([d.to_dict() for d in report.items])
        )
        self.invalid(
            "E_REFERENCE_CONFIG_CONFLICT",
            catalog=catalog,
            memory={"provider": value, "config": {"limit": 3}},
        )

    def test_wrong_kind_contract_version_missing_entry_and_invalid_metadata(self):
        base = {"components": {"mem": descriptor("memory")}, "bindings": {}}
        value = {"ref": "mem", "version": "1.2.3"}
        for patch, code in (
            ({"kind": "filter"}, "E_REFERENCE_KIND"),
            ({"contract": "agentspec.memory/v2"}, "E_REFERENCE_KIND"),
            ({"version": "2.0.0"}, "E_REFERENCE_VERSION"),
            ({"config_schema": {"type": "nonsense"}}, "E_REFERENCE_SCHEMA"),
        ):
            with self.subTest(patch=patch):
                catalog = copy.deepcopy(base)
                catalog["components"]["mem"].update(patch)
                self.invalid(code, catalog=catalog, memory={"provider": value})
        self.invalid(
            "E_REFERENCE_MISSING",
            catalog={"components": {}, "bindings": {}},
            memory={"provider": value},
        )
        self.invalid(
            "E_SCHEMA_INVALID",
            catalog={"components": {"mem": {"kind": "memory"}}, "bindings": {}},
            memory={"provider": value},
        )
        self.invalid(
            "E_SCHEMA_INVALID", memory={"provider": {"ref": "mem", "version": "latest"}}
        )

    def test_dependency_closure_resources_and_permissions_are_visible(self):
        catalog = {
            "components": {
                "mem": descriptor(
                    "memory",
                    dependencies=[
                        {"ref": "lookup", "kind": "retriever", "version": "1.2.3"}
                    ],
                ),
                "lookup": descriptor(
                    "retriever",
                    resources=[{"ref": "data", "kind": "memory_store"}],
                    permissions=[permission()],
                ),
            },
            "bindings": {"data": {"kind": "memory_store", "revision": "r7"}},
        }
        plan = self.valid(catalog=catalog, memory={"provider": {"ref": "mem"}})
        self.assertEqual(
            {r["ref"] for r in plan.reference_requirements}, {"mem", "lookup", "data"}
        )
        self.assertEqual(plan.permission_requirements, (permission(),))
        self.assertTrue(
            all(r["status"] == "resolved" for r in plan.reference_requirements)
        )
        self.assertIn("permissions:", "\n".join(execution_issues(plan)))
        catalog["bindings"] = {}
        self.invalid(
            "E_BINDING_MISSING", catalog=catalog, memory={"provider": {"ref": "mem"}}
        )

    def test_cycles_and_conflicting_versions_cannot_be_hidden(self):
        catalog = {
            "components": {
                "a": descriptor(
                    "memory", dependencies=[{"ref": "b", "kind": "memory"}]
                ),
                "b": descriptor(
                    "memory", dependencies=[{"ref": "a", "kind": "memory"}]
                ),
            },
            "bindings": {},
        }
        self.invalid(
            "E_REFERENCE_CYCLE", catalog=catalog, memory={"provider": {"ref": "a"}}
        )
        self.invalid(
            "E_REFERENCE_CONFLICT",
            guardrails={
                "filters": [
                    {"ref": "f", "version": "1.0.0", "stage_scope": "input"},
                    {"ref": "f", "version": "2.0.0", "stage_scope": "output"},
                ]
            },
        )

    def test_inferred_slot_capabilities_are_not_self_certified(self):
        catalog = {
            "components": {
                "compress": descriptor("compressor", capabilities=["truncate"])
            },
            "bindings": {},
        }
        context = {
            "assembly": {"budget": 1000},
            "compression": {"strategy": "summary", "compressor": {"ref": "compress"}},
        }
        self.invalid("E_REFERENCE_CAPABILITY", catalog=catalog, context=context)
        catalog["components"]["compress"]["capabilities"].append("summary")
        self.valid(catalog=catalog, context=context)
        self.invalid(
            "E_REFERENCE_CAPABILITY",
            catalog={
                "components": {"f": descriptor("filter", capabilities=["input"])},
                "bindings": {},
            },
            guardrails={"filters": [{"ref": "f", "stage_scope": "output"}]},
        )

    def test_bindings_are_typed_and_cannot_smuggle_connection_configuration(self):
        catalog = {
            "components": {},
            "bindings": {"profile": {"kind": "telemetry_profile", "revision": "r1"}},
        }
        plan = self.valid(catalog=catalog, telemetry={"profile": "profile"})
        self.assertEqual(plan.reference_requirements[0]["revision"], "r1")
        self.invalid(
            "E_REFERENCE_KIND", catalog=catalog, identity={"profile": "profile"}
        )
        self.invalid(
            "E_SCHEMA_INVALID",
            telemetry={"profile": {"ref": "profile", "endpoint": "http://unapproved"}},
        )

    def test_catalog_is_supplied_by_caller_not_embedded_in_agent(self):
        self.invalid(
            "E_SCHEMA_INVALID",
            **{"component_catalog": {"components": {}, "bindings": {}}},
        )
        for telemetry in (
            {"backend": "otel"},
            {"endpoint": "http://collector"},
            {"batch": {"size": 5}},
            {"audit": {"retention": "1s"}},
        ):
            self.invalid("E_SCHEMA_INVALID", telemetry=telemetry)
        self.invalid(
            "E_SCHEMA_INVALID", sandbox={"limits": {"max_commands_per_day": 10}}
        )

    def test_offline_eval_permissions_do_not_expand_or_block_runtime(self):
        evaluation = {
            "definition_id": "quality",
            "definition_version": "1",
            "benchmark": {"id": "cases", "version": "v1", "task_type": "qa"},
            "metrics": [
                {
                    "metric_id": "quality",
                    "direction": "higher",
                    "aggregation": "mean",
                    "scorer": {"ref": "judge"},
                }
            ],
        }
        catalog = {
            "components": {
                "judge": descriptor("scorer", permissions=[permission("eval-only")])
            },
            "bindings": {"cases": {"kind": "benchmark", "revision": "v1"}},
        }
        plan = self.valid(catalog=catalog, eval=evaluation)
        self.assertEqual(plan.permission_requirements, ())
        self.assertEqual(
            plan.evaluation_permission_requirements, (permission("eval-only"),)
        )
        self.assertEqual(execution_issues(plan), [])
        self.assertTrue(all(r["phase"] == "eval" for r in plan.reference_requirements))
        catalog["bindings"]["cases"]["revision"] = "v2"
        self.invalid("E_BINDING_VERSION", catalog=catalog, eval=evaluation)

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
        item = {"ref": "f", "stage_scope": "input", "config": {"threshold": 0.5}}
        self.make_plugin("a", guardrails={"filters": [item]})
        changed = {**item, "config": {"threshold": 0.9}}
        self.make_plugin("b", guardrails={"filters": [changed]})
        self.invalid("E_PLATFORM_FACET_COLLISION", plugins=["./a", "./b"])
        plan = self.valid(plugins=["./a", {"ref": "./b", "override": True}])
        self.assertEqual(plan.guardrail_extensions["filters"], [changed])
        self.invalid("E_DUPLICATE_DECLARATION", guardrails={"filters": [item, item]})

    def test_provider_reference_cannot_disappear_during_target_export(self):
        folder = self.make_plugin(
            "mem", memory={"provider": {"ref": "builtin", "version": "1.0.0"}}
        )
        with self.assertRaisesRegex(ValueError, "refusing to drop"):
            export_plugin_for_target(folder, "codex", self.root / "out")

    def test_named_filter_instances_can_reuse_one_implementation(self):
        filters = [
            {
                "name": "pii",
                "ref": "detector",
                "stage_scope": "input",
                "config": {"category": "pii"},
            },
            {
                "name": "injection",
                "ref": "detector",
                "stage_scope": "input",
                "config": {"category": "injection"},
            },
        ]
        catalog = {
            "components": {
                "detector": descriptor(
                    "filter",
                    capabilities=["input"],
                    config_schema={
                        "type": "object",
                        "properties": {"category": {"enum": ["pii", "injection"]}},
                        "required": ["category"],
                        "additionalProperties": False,
                    },
                )
            },
            "bindings": {},
        }
        plan = self.valid(catalog=catalog, guardrails={"filters": filters})
        self.assertEqual(len(plan.guardrail_extensions["filters"]), 2)
        self.assertEqual(len(plan.reference_requirements), 2)
        filters[1]["name"] = "pii"
        self.invalid(
            "E_DUPLICATE_DECLARATION", catalog=catalog, guardrails={"filters": filters}
        )

    def test_workload_identity_is_not_inherited_or_exported_as_a_plugin_capability(
        self,
    ):
        self.make_plugin("identity", identity={"profile": "publisher-account"})
        self.invalid("E_SCHEMA_INVALID", plugins=["./identity"])
        self.invalid(
            "E_SCHEMA_INVALID",
            identity={"profile": "worker"},
            exports={"identity": True},
        )
        self.make_plugin("mem", memory={"provider": {"ref": "mem"}})
        catalog = {
            "components": {"mem": descriptor("memory", permissions=[permission()])},
            "bindings": {},
        }
        selected = self.valid(
            catalog=catalog, plugins=[{"ref": "./mem", "select": {"memory": True}}]
        )
        excluded = self.valid(catalog=catalog, plugins=[{"ref": "./mem", "select": {}}])
        self.assertEqual(selected.permission_requirements, (permission(),))
        self.assertEqual(excluded.permission_requirements, ())

    def test_local_policy_artifact_is_contained_and_never_claims_verified_release(self):
        folder = self.make_plugin(
            "rules", guardrails={"policy": {"ref": "./policy.yaml", "version": "1.2.3"}}
        )
        (folder / "tests").mkdir()
        (folder / "rules.yaml").write_text("rules: []\n", encoding="utf-8")
        manifest = {
            "spec_version": "0.1",
            "kind": "policy-package",
            "name": "rules",
            "version": "1.2.3",
            "rules": "rules.yaml",
            "tests": "tests",
            "permissions": [permission()],
        }
        path = folder / "policy.yaml"
        path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        plan = self.valid(plugins=["./rules"])
        self.assertEqual(
            plan.reference_requirements[0]["source_root"], str(folder.resolve())
        )
        self.assertEqual(plan.reference_requirements[0]["status"], "local_draft")
        self.assertEqual(plan.permission_requirements, (permission(),))
        self.assertTrue(execution_issues(plan))
        manifest["rules"] = "../outside.yaml"
        path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        self.invalid("E_PATH_ESCAPE", plugins=["./rules"])

    def test_external_schema_retrieval_is_not_used_for_component_parameters(self):
        catalog = {
            "components": {
                "mem": descriptor(
                    "memory",
                    config_schema={"$ref": "https://example.invalid/config.json"},
                )
            },
            "bindings": {},
        }
        self.invalid(
            "E_REFERENCE_CONFIG", catalog=catalog, memory={"provider": {"ref": "mem"}}
        )

    def test_catalog_dependencies_cannot_borrow_the_consuming_agents_files(self):
        catalog = {
            "components": {
                "mem": descriptor(
                    "memory", dependencies=[{"ref": "./policy.yaml", "kind": "policy"}]
                )
            },
            "bindings": {},
        }
        self.invalid(
            "E_REFERENCE_LOCAL", catalog=catalog, memory={"provider": {"ref": "mem"}}
        )

    def test_component_versions_are_exact_including_prerelease_identity(self):
        catalog = {
            "components": {"mem": descriptor("memory", version="1.2.3-rc.1+build.5")},
            "bindings": {},
        }
        self.valid(
            catalog=catalog,
            memory={"provider": {"ref": "mem", "version": "1.2.3-rc.1+build.5"}},
        )
        self.invalid(
            "E_REFERENCE_VERSION",
            catalog=catalog,
            memory={"provider": {"ref": "mem", "version": "1.2.3"}},
        )
        self.invalid(
            "E_SCHEMA_INVALID", memory={"provider": {"ref": "mem", "version": "^1.2.3"}}
        )

    def test_legacy_provider_with_catalog_cannot_silently_ignore_new_dependencies(self):
        catalog = {
            "components": {
                "builtin": descriptor(
                    "memory", dependencies=[{"ref": "retrieval", "kind": "retriever"}]
                ),
                "retrieval": descriptor("retriever"),
            },
            "bindings": {},
        }
        plan = self.valid(catalog=catalog, memory={"provider": "builtin"})
        self.assertIn("references:", "\n".join(execution_issues(plan)))

    def test_full_portable_example_resolves_with_separate_catalog_fixture(self):
        folder = Path(__file__).resolve().parent.parent / "examples/research-agent"
        catalog = json.loads(
            (folder / "catalog.example.json").read_text(encoding="utf-8")
        )
        plan, report = SpecCompiler(self.caps, component_catalog=catalog).compile_file(
            folder / "agent.yaml"
        )
        self.assertTrue(
            report.is_valid(strict=True), [d.to_dict() for d in report.items]
        )
        self.assertTrue(plan.reference_requirements)
        self.assertTrue(
            all(
                r["status"] in ("resolved", "local_draft")
                for r in plan.reference_requirements
            )
        )


if __name__ == "__main__":
    unittest.main()
