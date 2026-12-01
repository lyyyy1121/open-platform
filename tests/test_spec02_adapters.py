"""0.2 protocol tests use a test adapter, never pretend to verify a harness."""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

from agentspec.adapter_client import inspect_adapter
from agentspec.spec02_contracts import (
    ContractError,
    schema_registry,
    validate_contract,
    validate_descriptor,
    validate_launch,
    validate_build_output,
    validate_collect_output,
)


def descriptor():
    return {
        "spec_version": "0.2",
        "kind": "HarnessDescriptor",
        "adapter": {"name": "test-adapter", "version": "0.1.0"},
        "harness": {
            "base": "test-harness",
            "display_name": "Protocol fixture",
            "versions": ">=1.0.0 <2.0.0",
        },
        "levels": ["build"],
        "plugins": {
            "format": "fixture",
            "source_types": [],
            "namespacing": False,
            "agent_plugins": False,
            "pinning": False,
        },
        "components": {
            "skills": "unsupported",
            "agents": "unsupported",
            "native_code": False,
            "mcp": {"support": "unsupported", "transports": []},
            "hooks": {"support": "unsupported", "events": []},
        },
        "tools": [
            {"name": name, "native": [], "deny": "unsupported", "ask": "unsupported"}
            for name in (
                "shell",
                "file_read",
                "file_write",
                "file_edit",
                "file_search",
                "web_fetch",
                "web_search",
                "subagent",
            )
        ],
        "sandbox": {"filesystem": False, "network": False},
        "credentials": {"injection": []},
    }


class Spec02AdapterTests(unittest.TestCase):
    def test_schemas_and_descriptor_do_not_accept_legacy_fields(self):
        for schema in schema_registry()[0].values():
            Draft202012Validator.check_schema(schema)
        validate_descriptor(descriptor())
        for field, value in (
            ("slot_support", {}),
            ("spec_version", "0.1"),
            ("spec_version", "0.2.0"),
        ):
            with self.assertRaises(ContractError):
                validate_descriptor({**descriptor(), field: value})

    def test_version_ranges_and_tool_mapping(self):
        for version in ("^1.0.0", "1.0", ">=01.0.0"):
            doc = descriptor()
            doc["harness"]["versions"] = version
            with self.assertRaises(ContractError):
                validate_descriptor(doc)
        doc = descriptor()
        doc["tools"].append(copy.deepcopy(doc["tools"][0]))
        with self.assertRaises(ContractError):
            validate_descriptor(doc)
        doc = descriptor()
        doc["components"]["hooks"]["events"] = ["Stop"]
        with self.assertRaises(ContractError):
            validate_descriptor(doc)

    def test_level_dependent_launch_fields(self):
        launch = {"spec_version": "0.2", "kind": "LaunchSpec"}
        validate_launch(launch, descriptor())
        doc = descriptor()
        doc["levels"] = ["interactive"]
        with self.assertRaises(ContractError):
            validate_launch(launch, doc)
        launch.update(
            headless={"command": ["fixture"], "prompt": "stdin"},
            session_log={"paths": [], "format": "fixture"},
            session={"protocol": "acp", "command": ["fixture"]},
        )
        validate_launch(launch, doc)

    def test_report_requires_reason_and_security_enforcement(self):
        for item in (
            {"subject": "#/skills/0", "outcome": "skipped"},
            {"subject": "#/permissions/deny/0", "outcome": "applied"},
        ):
            with self.assertRaises(ContractError):
                validate_build_output({"files": [], "items": [item]})
        validate_build_output(
            {
                "files": ["launch.json"],
                "items": [
                    {
                        "subject": "#/permissions/deny/0",
                        "outcome": "applied",
                        "enforcement": "hard",
                    }
                ],
            }
        )
        for path in ("../escape", "C:\\escape", "/absolute"):
            with self.assertRaises(ContractError):
                validate_build_output({"files": [path], "items": []})

    def test_collect_and_probe_conditions(self):
        result = {"result": {"status": "completed", "output": "ok"}}
        validate_collect_output(result, record=False)
        with self.assertRaises(ContractError):
            validate_collect_output(result, record=True)
        with self.assertRaises(ContractError):
            validate_contract(
                {"installed": False, "ready": True},
                "adapter-wire.schema.json",
                "probeOutput",
            )

    def invoke(self, body, operation="probe", timeout=2):
        with tempfile.TemporaryDirectory() as temporary:
            script = Path(temporary) / "adapter.py"
            script.write_text(
                "import json,sys,time,os\nassert json.load(sys.stdin)=={}\nassert sys.argv[1] in ('probe','describe')\n"
                + body,
                encoding="utf-8",
            )
            return inspect_adapter(
                [sys.executable, str(script)], operation, timeout=timeout
            )

    def test_json_process_contract(self):
        actual = self.invoke(
            "print(" + repr(json.dumps(descriptor())) + ")", "describe"
        )
        self.assertEqual(actual, descriptor())
        self.assertFalse(
            self.invoke(
                'print(json.dumps({"installed":False,"ready":False,"detail":"fixture only"}))'
            )["installed"]
        )

    def test_bad_stdout_errors_and_timeouts_do_not_expose_values(self):
        bodies = [
            'print("diagnostic\\n{}")',
            'print("{} {}")',
            'print(\'{"installed":false,"installed":true}\')',
            'print(json.dumps({"error":{"code":"PRIVATE","message":"SECRET"}}));sys.exit(2)',
            'print(json.dumps({"error":{"code":"PRIVATE","message":"SECRET"}}))',
        ]
        for body in bodies:
            with self.assertRaises(ContractError) as caught:
                self.invoke(body)
            self.assertNotIn("SECRET", str(caught.exception))
        with self.assertRaises(ContractError):
            self.invoke("time.sleep(3)", timeout=0.1)
        with self.assertRaises(ValueError):
            inspect_adapter(["unused"], "build")


if __name__ == "__main__":
    unittest.main()
