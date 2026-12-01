import copy
import json
import unittest
from pathlib import Path

from agentspec.spec02_contracts import ContractError
from agentspec.spec02_plugins import (
    validate_extension,
    validate_reference,
    bind_plugin_config,
    check_module_provider,
    check_component_names,
)
from tests.test_spec02_adapters import descriptor


class Spec02PluginTests(unittest.TestCase):
    def test_only_spec02_extension_fields_are_accepted(self):
        extension = {
            "spec_version": "0.2",
            "provides": ["memory", "rag"],
            "config": {},
            "native": [
                {
                    "harness": "fixture",
                    "version": ">=1.0.0",
                    "capabilities": ["tools"],
                    "essential": True,
                }
            ],
        }
        validate_extension(extension)
        for field in (
            "contributes",
            "exports",
            "config_schema",
            "dependencies",
            "model",
            "guardrails",
            "eval",
        ):
            with self.assertRaises(ContractError):
                validate_extension({field: {}})
        for module in ("context", "eval", "guardrails"):
            with self.assertRaises(ContractError):
                validate_extension({"provides": [module]})

    def test_reference_source_pinning_and_no_override_select(self):
        value, warnings = validate_reference(
            {"ref": "@org/pkg@npm", "version": "1.2.3"}, sources={"npm"}, published=True
        )
        self.assertFalse(warnings)
        self.assertEqual(value["ref"], "@org/pkg@npm")
        self.assertTrue(validate_reference("pkg@npm", sources={"npm"})[1])
        validate_reference("../local", sources=set())
        validate_reference({"ref": "disabled@missing", "enabled": False}, sources=set())
        for value in (
            {"ref": "pkg@missing"},
            {"ref": "pkg@npm", "version": "^1.2.3"},
            {"ref": "pkg@npm", "override": True},
            {"ref": "./local", "select": {}},
        ):
            with self.assertRaises(ContractError):
                validate_reference(value, sources={"npm"})
        with self.assertRaises(ContractError):
            validate_reference("pkg@npm", sources={"npm"}, published=True)

    def test_configuration_is_typed_and_credentials_are_not_resolved(self):
        ext = {
            "config": {
                "count": {"type": "number", "default": 3},
                "token": {"type": "string", "required": True, "sensitive": True},
            }
        }
        original = copy.deepcopy(ext)
        self.assertEqual(
            bind_plugin_config(
                ext, {"token": "${credential:access}"}, credentials={"access"}
            ),
            {"count": 3, "token": "${credential:access}"},
        )
        self.assertEqual(ext, original)
        for values in (
            {},
            {"token": "SECRET"},
            {"token": "${credential:unknown}"},
            {"count": True, "token": "${credential:access}"},
            {"unknown": 1, "token": "${credential:access}"},
        ):
            with self.assertRaises(ContractError) as caught:
                bind_plugin_config(ext, values, credentials={"access"})
            self.assertNotIn("SECRET", str(caught.exception))
        with self.assertRaises(ContractError):
            validate_extension(
                {
                    "config": {
                        "token": {
                            "type": "string",
                            "sensitive": True,
                            "default": "SECRET",
                        }
                    }
                }
            )
        with self.assertRaises(ContractError):
            validate_extension(
                {"config": {"count": {"type": "number", "default": False}}}
            )

    def test_module_requires_active_provider_declaration(self):
        check_module_provider("memory", "harness", {})
        check_module_provider("memory", "store", {"store": {"provides": ["memory"]}})
        for plugins in ({}, {"store": {"provides": ["rag"]}}):
            with self.assertRaises(ContractError):
                check_module_provider("memory", "store", plugins)

    def test_namespacing_never_enables_overrides_or_local_duplicates(self):
        desc = descriptor()
        components = [("one", "skills", "review"), ("two", "skills", "review")]
        with self.assertRaises(ContractError):
            check_component_names(components, desc)
        desc["plugins"]["namespacing"] = True
        check_component_names(components, desc)
        for components in (
            [(None, "skills", "review"), (None, "skills", "review")],
            [("one", "skills", "review"), ("one", "skills", "review")],
        ):
            with self.assertRaises(ContractError):
                check_component_names(components, desc)

    def test_example_extension_and_configuration(self):
        root = Path(__file__).resolve().parent.parent / "examples/0.2/plugin-contract"
        extension = json.loads(
            (root / "plugin-extension.json").read_text(encoding="utf-8")
        )
        validate_extension(extension)
        bind_plugin_config(
            extension,
            {
                "endpoint": "https://example.invalid",
                "access-token": "${credential:service}",
            },
            credentials={"service"},
        )


if __name__ == "__main__":
    unittest.main()
