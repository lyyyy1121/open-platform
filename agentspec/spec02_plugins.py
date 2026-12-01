"""Static portions of SPEC 0.2 §§7–12. No importing, installing or running packages."""

from __future__ import annotations

import copy
import math
import re

from .spec02_contracts import ContractError, validate_contract, validate_descriptor

_CREDENTIAL = re.compile(r"\$\{credential:([^{}]+)\}")


def validate_extension(extension: dict) -> None:
    validate_contract(extension, "plugin-extension.schema.json")
    for option in extension.get("config", {}).values():
        if "default" not in option:
            continue
        default = option["default"]
        if isinstance(default, float) and not math.isfinite(default):
            raise ContractError("Plugin defaults must be finite JSON values")
        if option.get("sensitive") and not (
            isinstance(default, str) and _CREDENTIAL.fullmatch(default)
        ):
            raise ContractError(
                "Sensitive defaults must not contain literal credential values"
            )
        if (
            not option.get("sensitive")
            and isinstance(default, str)
            and _CREDENTIAL.search(default)
        ):
            raise ContractError("Credential placeholders require a sensitive option")


def validate_reference(
    reference, *, sources: set[str], published: bool = False
) -> tuple[dict, tuple[str, ...]]:
    """Normalize syntax only; returned warnings do not certify resolution/pinning."""
    validate_contract(reference, "plugin-reference.schema.json")
    mount = (
        {"ref": reference} if isinstance(reference, str) else copy.deepcopy(reference)
    )
    if mount.get("enabled", True) is False:
        return mount, ()
    locator = mount["ref"]
    if locator.startswith(("./", "../")):
        return mount, (
            ("Published definitions should avoid path plugin references",)
            if published
            else ()
        )
    name, separator, source = locator.rpartition("@")
    if not separator or not name or source not in sources:
        raise ContractError(
            "Plugin reference must use a declared source or an explicit relative path"
        )
    validate_contract(source, "common.schema.json", "Name")
    if not mount.get("version") and not mount.get("revision"):
        if published:
            raise ContractError(
                "Published definitions must pin non-path plugins with version or revision"
            )
        return mount, (
            "Unpinned plugin: resolver must record the selected version in the build report",
        )
    return mount, ()


def bind_plugin_config(
    extension: dict, supplied: dict, *, credentials: set[str]
) -> dict:
    """Bind declarations and placeholders, never obtain credential values."""
    validate_extension(extension)
    if not isinstance(supplied, dict):
        raise ContractError("Plugin configuration must be an object")
    options = extension.get("config", {})
    if set(supplied) - set(options):
        raise ContractError("Plugin configuration contains undeclared keys")
    bound = {}
    for name, option in options.items():
        if name in supplied:
            value = supplied[name]
        elif "default" in option:
            value = copy.deepcopy(option["default"])
        elif option.get("required", False):
            raise ContractError("A required plugin configuration option is missing")
        else:
            continue
        if option.get("sensitive", False):
            match = _CREDENTIAL.fullmatch(value) if isinstance(value, str) else None
            if match is None or match.group(1) not in credentials:
                raise ContractError(
                    "Sensitive configuration requires a declared credential placeholder"
                )
            validate_contract(match.group(1), "common.schema.json", "Name")
        else:
            if isinstance(value, str) and _CREDENTIAL.search(value):
                raise ContractError(
                    "Credential placeholders cannot enter non-sensitive configuration"
                )
            kind = option["type"]
            valid = (
                (kind == "string" and isinstance(value, str))
                or (kind == "boolean" and type(value) is bool)
                or (
                    kind == "number"
                    and type(value) in (int, float)
                    and math.isfinite(value)
                )
            )
            if not valid:
                raise ContractError(
                    "Plugin configuration value does not match its declared type"
                )
        bound[name] = value
    return bound


def check_module_provider(
    module: str, provider: str, active_plugins: dict[str, dict]
) -> None:
    if module not in {"memory", "rag"}:
        raise ContractError("Unknown optional module")
    if provider == "harness":
        return  # Actual harness module support must be checked separately.
    extension = active_plugins.get(provider)
    if extension is None:
        raise ContractError("Module provider must identify an active plugin")
    validate_extension(extension)
    if module not in extension.get("provides", []):
        raise ContractError("Plugin does not declare the requested module in provides")


def check_component_names(
    components: list[tuple[str | None, str, str]], descriptor: dict
) -> None:
    """Internal inventory tuples: (plugin origin or None for direct/builtin, kind, name).

    Discovery is a caller responsibility; no claim of complete native inventory.
    """
    validate_descriptor(descriptor)
    namespacing = descriptor["plugins"]["namespacing"]
    seen: dict[tuple[str, str], set[str | None]] = {}
    for origin, kind, name in components:
        previous = seen.setdefault((kind, name), set())
        if previous and (
            not namespacing or origin is None or None in previous or origin in previous
        ):
            raise ContractError(
                "Component name conflict: no override, rename or arbitrary selection is permitted"
            )
        previous.add(origin)
