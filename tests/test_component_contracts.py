"""End-to-end contract checks for explicit reuse, extension and Agent I/O."""

import copy
import unittest
from pathlib import Path
import test_v2 as fixtures


def package_catalog():
    return {
        "version": 1,
        "packages": {
            "org/memory": {
                "version": "1",
                "integrity": "sha256:" + "a" * 64,
                "exports": {"memory": True, "hooks": ["notify"]},
                "inputs_schema": {
                    "type": "object",
                    "properties": {
                        "count": {"type": "integer", "minimum": 1, "default": 3}
                    },
                    "additionalProperties": False,
                },
                "bindings": [
                    {"input": "count", "target": "memory", "path": "/recall/top_k"}
                ],
                "components": {
                    "memory": {"provider": "builtin", "recall": {"top_k": 5}},
                    "hooks/notify": {
                        "id": "notify",
                        "ref": "builtin:observe",
                        "subscribes": ["session.end"],
                    },
                },
            }
        },
    }


def consumer():
    return {
        **fixtures.base(),
        "uses": [{"ref": "org/memory", "version": "1", "as": "pack"}],
        "memory": {"use": "pack/memory"},
        "runtime": {"hooks": [{"use": "pack/hooks/notify", "as": "notifier"}]},
    }


class ComponentContractsTests(unittest.TestCase):
    validate = fixtures.V2Tests.validate
    valid = fixtures.V2Tests.valid
    invalid = fixtures.V2Tests.invalid

    def test_explicit_selection_parameters_and_hook_capabilities(self):
        spec, catalog = consumer(), package_catalog()
        snapshot = copy.deepcopy((spec, catalog))
        result = self.valid(spec, catalog=catalog).normalized
        self.assertEqual(result["memory"]["recall"]["top_k"], 3)
        self.assertEqual(result["runtime"]["hooks"][0]["id"], "notifier")
        self.assertEqual(result["runtime"]["hooks"][0]["subscribes"], ["session.end"])
        self.assertEqual((spec, catalog), snapshot)
        self.assertEqual(fixtures.v.normalize_spec(result), result)
        spec["uses"][0]["with"] = {"count": 7}
        self.assertEqual(
            self.valid(spec, catalog=catalog).normalized["memory"]["recall"]["top_k"], 7
        )

    def test_dependency_does_not_implicitly_activate_components(self):
        spec = consumer()
        del spec["memory"], spec["runtime"]
        result = self.valid(spec, catalog=package_catalog()).normalized
        self.assertNotIn("memory", result)
        self.assertNotIn("runtime", result)

    def test_destination_rejects_implicit_merge(self):
        spec = consumer()
        spec["memory"]["provider"] = "builtin"
        self.invalid(spec, catalog=package_catalog())

    def test_undeclared_namespace_private_exports_and_wrong_kind(self):
        for use in ["other/memory", "pack/memory/private", "pack/hooks/notify"]:
            spec = consumer()
            spec["memory"] = {"use": use}
            self.invalid(spec, catalog=package_catalog())

    def test_missing_definition_cannot_pass_strict(self):
        catalog = package_catalog()
        del catalog["packages"]["org/memory"]["components"]["hooks/notify"]
        report = self.validate(consumer(), catalog=catalog)
        self.assertTrue(report.is_valid())
        self.assertFalse(report.is_valid(strict=True))
        self.assertIsNone(report.normalized)

    def test_required_inputs_defaults_and_unknown_input(self):
        catalog, spec = package_catalog(), consumer()
        inputs = catalog["packages"]["org/memory"]["inputs_schema"]
        del inputs["properties"]["count"]["default"]
        inputs["required"] = ["count"]
        self.invalid(spec, "required", catalog=catalog)
        for values in [{"count": "bad"}, {"count": 0}, {"count": 3, "typo": 1}]:
            spec["uses"][0]["with"] = values
            self.invalid(spec, catalog=catalog)

    def test_binding_must_exist_and_cannot_change_identity(self):
        for path in ["/recall/missing", "/provider", "/recall/top_k/0"]:
            catalog = package_catalog()
            catalog["packages"]["org/memory"]["bindings"][0]["path"] = path
            self.invalid(consumer(), "binding", catalog=catalog)
        catalog = package_catalog()
        catalog["packages"]["org/memory"]["bindings"] = []
        self.invalid(consumer(), "no declared binding", catalog=catalog)

    def test_parameter_types_must_fit_the_destination(self):
        catalog = package_catalog()
        catalog["packages"]["org/memory"]["inputs_schema"]["properties"]["count"] = {
            "type": "string",
            "default": "three",
        }
        self.invalid(consumer(), catalog=catalog)

    def test_binding_cannot_change_nested_implementation_identity(self):
        catalog = package_catalog()
        pkg = catalog["packages"]["org/memory"]
        pkg["components"]["memory"] = {"instances": {"user": {"provider": "builtin"}}}
        pkg["bindings"][0]["path"] = "/instances/user/provider"
        self.invalid(consumer(), "identity", catalog=catalog)

    def test_binding_cannot_replace_ancestor_of_protected_fields(self):
        catalog = package_catalog()
        pkg = catalog["packages"]["org/memory"]
        pkg["components"]["memory"] = {"instances": {"user": {"provider": "builtin"}}}
        pkg["bindings"][0]["path"] = "/instances/user"
        pkg["inputs_schema"]["properties"]["count"] = {
            "type": "object",
            "default": {"provider": "other"},
        }
        self.invalid(consumer(), "identity", catalog=catalog)

    def test_overlapping_bindings_and_private_component_metadata_rejected(self):
        catalog = package_catalog()
        pkg = catalog["packages"]["org/memory"]
        pkg["bindings"].append(copy.deepcopy(pkg["bindings"][0]))
        self.invalid(consumer(), "overlapping", catalog=catalog)
        pkg["bindings"].pop()
        pkg["components"]["hooks/private"] = pkg["components"]["hooks/notify"]
        self.invalid(consumer(), "unexported", catalog=catalog)

    def test_repeated_mounts_require_distinct_names(self):
        spec = consumer()
        spec["runtime"]["hooks"] = [
            {"use": "pack/hooks/notify"},
            {"use": "pack/hooks/notify"},
        ]
        self.invalid(spec, "duplicate", catalog=package_catalog())
        spec["runtime"]["hooks"][1]["as"] = "second"
        self.valid(spec, catalog=package_catalog())

    def test_imported_capabilities_still_enforce_harness_contract(self):
        catalog = package_catalog()
        catalog["harnesses"] = {
            "limited": {
                "config_schema": {"type": "object"},
                "features": [],
                "events": [],
            }
        }
        spec = consumer()
        spec["harness"]["adapter"] = "limited"
        self.invalid(spec, "capability", catalog=catalog)

    def test_malformed_components_are_errors_not_crashes(self):
        for value in [
            None,
            [],
            {"provider": 12},
            {"instances": {"x": {"use": "pack/memory"}}},
        ]:
            catalog = package_catalog()
            pkg = catalog["packages"]["org/memory"]
            pkg["inputs_schema"] = {"type": "object"}
            pkg["bindings"] = []
            pkg["components"]["memory"] = value
            self.invalid(consumer(), catalog=catalog)

    def test_package_files_never_resolve_under_consumer_root(self):
        catalog = package_catalog()
        pkg = catalog["packages"]["org/memory"]
        pkg["exports"]["instructions"] = True
        pkg["components"]["instructions"] = {"file": "AGENTS.md"}
        spec = consumer()
        spec["instructions"] = {"use": "pack/instructions"}
        self.invalid(
            spec, "self-contained", catalog=catalog, files={"AGENTS.md": "wrong root"}
        )

    def test_author_bindings_are_checked_before_publication(self):
        spec = {
            **fixtures.base(),
            "memory": {"provider": "builtin", "recall": {"top_k": 5}},
            "plugin": {
                "name": "org/memory",
                "version": "1",
                "exports": {"memory": True},
                "inputs": {
                    "type": "object",
                    "properties": {"count": {"type": "integer", "minimum": 1}},
                    "required": ["count"],
                },
                "bindings": [
                    {"input": "count", "target": "memory", "path": "/recall/top_k"}
                ],
            },
        }
        self.valid(spec)
        spec["plugin"]["bindings"][0]["path"] = "/missing"
        self.invalid(spec, "binding")
        spec["plugin"]["bindings"][0]["path"] = "/recall/top_k"
        spec["plugin"]["inputs"]["properties"]["count"] = {
            "type": "string",
            "default": "bad",
        }
        self.invalid(spec)

    def test_named_memory_rag_and_context_sources(self):
        spec = {
            **fixtures.base(),
            "memory": {
                "instances": {
                    "user": {"provider": "builtin"},
                    "project": {"provider": "builtin", "store": "project"},
                }
            },
            "rag": {
                "instances": {
                    "docs": {
                        "provider": "builtin",
                        "sources": [{"name": "internal", "ref": "docs"}],
                    },
                    "web": {
                        "provider": "builtin",
                        "sources": [{"name": "public", "ref": "web"}],
                    },
                }
            },
            "context": {
                "sources": [{"ref": "memory.user"}, {"ref": "rag.docs.internal"}],
                "assembly": {"budget": 2000},
            },
        }
        self.valid(spec)
        spec["context"]["sources"][0]["ref"] = "memory"
        self.invalid(spec, "unresolved context source")
        spec["context"]["sources"][0]["ref"] = "memory.user"
        spec["tools"] = {
            "functions": [{**fixtures.tool(), "name": "memory_user_recall"}]
        }
        self.invalid(spec, "duplicate")

    def test_single_and_named_forms_cannot_be_mixed(self):
        self.invalid(
            {
                **fixtures.base(),
                "memory": {
                    "provider": "builtin",
                    "instances": {"x": {"provider": "builtin"}},
                },
            }
        )

    def test_named_instance_exports_can_be_selected_independently(self):
        spec = {
            **fixtures.base(),
            "memory": {"instances": {"user": {"provider": "builtin"}}},
            "plugin": {
                "name": "org/x",
                "version": "1",
                "exports": {"memory": ["user"]},
            },
        }
        self.valid(spec)
        spec["plugin"]["exports"]["memory"] = ["missing"]
        self.invalid(spec, "unresolved export")
        catalog = package_catalog()
        pkg = catalog["packages"]["org/memory"]
        pkg["exports"]["memory"] = ["user"]
        pkg["components"]["memory/user"] = pkg["components"].pop("memory")
        pkg["bindings"][0]["target"] = "memory/user"
        spec = consumer()
        spec["memory"] = {
            "instances": {
                "personal": {"use": "pack/memory/user"},
                "project": {"provider": "builtin"},
            }
        }
        self.valid(spec, catalog=catalog)

    def test_custom_context_source_has_typed_provider(self):
        spec = {
            **fixtures.base(),
            "context": {
                "sources": [
                    {
                        "ref": "custom:crm",
                        "provider": "crm",
                        "config": {"account": "sales"},
                    }
                ],
                "assembly": {"budget": 2000},
            },
        }
        catalog = {
            "version": 1,
            "providers": {
                "context_source:crm": {
                    "features": ["retrieve"],
                    "config_schema": {
                        "type": "object",
                        "properties": {"account": {"type": "string"}},
                        "required": ["account"],
                        "additionalProperties": False,
                    },
                }
            },
        }
        self.valid(spec, catalog=catalog)
        spec["context"]["sources"][0]["config"]["account"] = 1
        self.invalid(spec, catalog=catalog)
        del spec["context"]["sources"][0]["provider"]
        self.invalid(spec, "requires an explicit provider", catalog=catalog)

    def test_custom_strategies_are_capability_checked(self):
        for block, kind in [("dedupe", "dedupe"), ("conflict", "context_conflict")]:
            spec = {
                **fixtures.base(),
                "context": {
                    "assembly": {
                        "budget": 2000,
                        block: {"strategy": "custom:rank", "provider": "rank"},
                    }
                },
            }
            catalog = {
                "version": 1,
                "providers": {
                    kind
                    + ":rank": {
                        "features": [],
                        "config_schema": {"type": "object"},
                        "strategies": ["custom:rank"],
                    }
                },
            }
            self.valid(spec, catalog=catalog)
            catalog["providers"][kind + ":rank"]["strategies"] = ["custom:other"]
            self.invalid(spec, "unsupported", catalog=catalog)
        spec = {
            **fixtures.base(),
            "context": {
                "assembly": {"budget": 2000, "on_overflow": "compress"},
                "compression": {"provider": "rank", "strategy": "custom:rank"},
            },
        }
        catalog = {
            "version": 1,
            "providers": {
                "compression:rank": {
                    "features": [],
                    "config_schema": {"type": "object"},
                    "strategies": ["custom:rank"],
                }
            },
        }
        self.valid(spec, catalog=catalog)
        spec["context"]["compression"]["strategy"] = "typo"
        self.invalid(spec, catalog=catalog)

    def test_agent_io_contracts_validate_embedded_schemas(self):
        spec = {
            **fixtures.base(),
            "io": {
                "input_schema": {
                    "type": "object",
                    "properties": {"ticket": {"type": "string"}},
                    "required": ["ticket"],
                },
                "output_schema": {"type": "object"},
            },
        }
        self.valid(spec)
        spec["io"]["output_schema"] = {"type": "typo"}
        self.invalid(spec, "JSON Schema")
        self.valid({**fixtures.base(), "io": {"output_schema": False}})

    def test_selection_works_for_other_component_slots(self):
        catalog = package_catalog()
        pkg = catalog["packages"]["org/memory"]
        pkg["exports"].update(
            {
                "tools": ["search"],
                "skills": ["review"],
                "mcp": ["service"],
                "guardrails": ["check"],
                "agents": ["child"],
                "instructions": True,
                "harness": True,
                "context": True,
                "sandbox": True,
            }
        )
        pkg["components"].update(
            {
                "tools/search": fixtures.tool(),
                "skills/review": {
                    "name": "review",
                    "description": "Review",
                    "content": "Review the supplied text.",
                },
                "mcp/service": {"type": "stdio", "command": "demo"},
                "guardrails/check": {
                    "name": "check",
                    "type": "rule",
                    "on": ["user.prompt"],
                    "check": {"expr": "true"},
                    "enforce": {"action": "deny"},
                },
                "agents/child": {
                    "spec_version": 2,
                    "name": "child",
                    "instructions": "Help.",
                },
                "instructions": "Follow the task instructions.",
                "harness": {"adapter": "reference"},
                "context": {"assembly": {"budget": 2000}},
                "sandbox": {"provider": "none"},
            }
        )
        spec = consumer()
        spec.update(
            {
                "tools": {"functions": [{"use": "pack/tools/search", "as": "lookup"}]},
                "skills": [{"use": "pack/skills/review"}],
                "mcp": {"local": {"use": "pack/mcp/service"}},
                "guardrails": {"policies": [{"use": "pack/guardrails/check"}]},
                "agents": [{"use": "pack/agents/child"}],
            }
        )
        for slot in ["instructions", "harness", "context", "sandbox"]:
            spec[slot] = {"use": "pack/" + slot}
        self.valid(spec, catalog=catalog)

    def test_function_binding_default_cannot_hide_behind_builtin_shape(self):
        spec = {
            **fixtures.base(),
            "tools": {"functions": [{**fixtures.tool(), "timeout": "2s"}]},
            "plugin": {
                "name": "org/tool",
                "version": "1",
                "exports": {"tools": ["search"]},
                "inputs": {
                    "type": "object",
                    "properties": {"timeout": {"type": "integer", "default": 3}},
                },
                "bindings": [
                    {"input": "timeout", "target": "tools/search", "path": "/timeout"}
                ],
            },
        }
        self.invalid(spec)

    def test_author_defaults_recheck_cross_field_semantics(self):
        spec = {
            **fixtures.base(),
            "memory": {
                "provider": "builtin",
                "write": {"mode": "readonly"},
                "operations": ["recall"],
            },
            "plugin": {
                "name": "org/memory",
                "version": "1",
                "exports": {"memory": True},
                "inputs": {
                    "type": "object",
                    "properties": {"write_mode": {"type": "string", "default": "tool"}},
                },
                "bindings": [
                    {"input": "write_mode", "target": "memory", "path": "/write/mode"}
                ],
            },
        }
        self.invalid(spec, "tool write requires")

    def test_reference_examples_are_strictly_valid(self):
        root = Path(__file__).resolve().parent.parent
        for name, catalog in [
            ("minimal-agent", None),
            ("capability-reuse/producer", None),
            (
                "capability-reuse/consumer",
                root / "examples/capability-reuse/catalog.json",
            ),
        ]:
            with self.subTest(name=name):
                report = fixtures.v.validate_spec_file(
                    root / "examples" / name / "agent.yaml", capabilities=catalog
                )
                self.assertTrue(report.is_valid(strict=True), report.findings)
