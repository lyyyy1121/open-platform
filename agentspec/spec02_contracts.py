"""Partial 0.2 document contracts, independent of the legacy 0.1 compiler."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path, PurePosixPath, PureWindowsPath

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schema" / "0.2"
BASE = "https://agent-spec.dev/schemas/0.2/"


class ContractError(ValueError):
    """Invalid contract; messages contain paths, never submitted values."""


@lru_cache(maxsize=1)
def schema_registry():
    schemas = {}
    registry = Registry()
    for path in SCHEMA_DIR.glob("*.schema.json"):
        schema = json.loads(path.read_text(encoding="utf-8"))
        schemas[path.name] = schema
        registry = registry.with_resource(schema["$id"], Resource.from_contents(schema))
    return schemas, registry


def validate_contract(value, filename: str, definition: str | None = None) -> None:
    schemas, registry = schema_registry()
    schema = (
        schemas[filename]
        if definition is None
        else {"$ref": BASE + filename + "#/$defs/" + definition}
    )
    errors = list(
        Draft202012Validator(
            schema, registry=registry, format_checker=FormatChecker()
        ).iter_errors(value)
    )
    if errors:
        error = errors[0]
        path = "/".join(str(part) for part in error.absolute_path)
        raise ContractError(f"{filename}#/{path}: violates {error.validator}")


def validate_descriptor(value: dict) -> None:
    validate_contract(value, "harness-descriptor.schema.json")
    names = [tool["name"] for tool in value["tools"]]
    expected = {
        "shell",
        "file_read",
        "file_write",
        "file_edit",
        "file_search",
        "web_fetch",
        "web_search",
        "subagent",
    }
    if len(names) != len(set(names)) or set(names) != expected:
        raise ContractError(
            "HarnessDescriptor.tools must map each Appendix B tool exactly once"
        )
    for tool in value["tools"]:
        if not tool["native"] and (
            tool["deny"] != "unsupported" or tool["ask"] != "unsupported"
        ):
            raise ContractError("Absent native tools cannot claim enforcement support")
    # Unsupported components cannot simultaneously advertise usable transports/events.
    for kind, detail in (("mcp", "transports"), ("hooks", "events")):
        component = value["components"][kind]
        if component["support"] == "unsupported" and component[detail]:
            raise ContractError(f"Unsupported {kind} cannot advertise {detail}")


def validate_launch(value: dict, descriptor: dict) -> None:
    validate_descriptor(descriptor)
    validate_contract(value, "launch-spec.schema.json")
    levels = set(descriptor["levels"])
    if levels & {"exec", "interactive"} and not {"headless", "session_log"}.issubset(
        value
    ):
        raise ContractError("Execution level requires headless and session_log")
    if "interactive" in levels and "session" not in value:
        raise ContractError("Interactive level requires session")


def validate_build_output(value: dict) -> None:
    validate_contract(value, "adapter-wire.schema.json", "buildOutput")
    for filename in value["files"]:
        posix, windows = PurePosixPath(filename), PureWindowsPath(filename)
        if (
            posix.is_absolute()
            or windows.is_absolute()
            or windows.drive
            or ".." in posix.parts
            or ".." in windows.parts
        ):
            raise ContractError("Build file paths must be relative and contained")
    # Filesystem existence, symlink containment and complete rule coverage belong to build.py.


def validate_collect_output(value: dict, *, record: bool) -> None:
    validate_contract(value, "adapter-wire.schema.json", "collectOutput")
    if record != ("trajectory" in value):
        raise ContractError("collect trajectory presence must match trajectory.record")
