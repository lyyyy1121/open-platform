"""Static plugin contracts shared by the existing loader and compiler."""

from __future__ import annotations

import copy
import math
from dataclasses import replace
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable

from .diagnostics import DiagnosticReport
from .types import LoadedPluginPackage, PLATFORM_FACETS


def bind_config(
    plugin_id: str,
    options: dict,
    supplied: dict,
    location: str,
    report: DiagnosticReport,
    *,
    require_values: bool = True,
) -> tuple[dict, frozenset[str]]:
    values: dict[str, Any] = {}
    sensitive = frozenset(
        k
        for k, opt in options.items()
        if isinstance(opt, dict) and opt.get("sensitive")
    )
    for key, option in options.items():
        loc = f"{location}.with.{key}"
        if not isinstance(option, dict):
            report.error(
                "E_PLUGIN_CONFIG_SCHEMA", loc, "configuration option must be an object"
            )
            continue
        schema = {
            k: v
            for k, v in option.items()
            if k not in {"required", "sensitive", "title", "description", "default"}
        }
        if schema.get("type") in ("directory", "file"):
            schema["type"] = "string"
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError:
            report.error(
                "E_PLUGIN_CONFIG_SCHEMA", loc, "invalid configuration option schema"
            )
            continue
        validator = Draft202012Validator(schema, registry=Registry())

        def valid(value: Any) -> bool:
            try:
                return validator.is_valid(value) and finite_json(value)
            except Unresolvable:
                report.error(
                    "E_PLUGIN_CONFIG_SCHEMA",
                    loc,
                    "configuration schema has an unresolved reference; no network lookup is performed",
                )
                return False

        # Defaults are checked even when an explicit value overrides them.
        if "default" in option and not valid(option["default"]):
            report.error(
                "E_PLUGIN_CONFIG_DEFAULT",
                loc,
                "configuration default does not satisfy its declared constraints",
            )
        if key in supplied:
            value = supplied[key]
        elif "default" in option:
            value = option["default"]
        elif option.get("required") and require_values:
            report.error(
                "E_PLUGIN_CONFIG_MISSING",
                loc,
                f"plugin {plugin_id!r} requires configuration option {key!r}",
            )
            continue
        else:
            continue
        if not valid(value):
            # Never echo a supplied value, especially a secret, in diagnostics.
            report.error(
                "E_PLUGIN_CONFIG_TYPE",
                loc,
                "configuration value does not satisfy its declared type/constraints",
                expected=str(option.get("type", "JSON value")),
                actual=type(value).__name__,
            )
            continue
        values[key] = copy.deepcopy(value)
    for key in supplied.keys() - options.keys():
        report.error(
            "E_PLUGIN_CONFIG_UNKNOWN",
            f"{location}.with.{key}",
            f"unknown configuration option {key!r} for plugin {plugin_id!r}",
        )
    return values, sensitive


def finite_json(value: Any) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and finite_json(v) for k, v in value.items())
    if isinstance(value, list):
        return all(finite_json(v) for v in value)
    return value is None or isinstance(value, (str, int, bool))


def facet_inventory(package: LoadedPluginPackage) -> dict[str, set[str] | bool]:
    tools = package.tools
    return {
        "skills": {s.name for s in package.skills},
        "mcp": set(package.mcp_servers),
        "tools": {
            x if isinstance(x, str) else x["name"]
            for group in ("builtins", "functions", "agents")
            for x in tools.get(group, [])
        },
        "hooks": set(package.hooks),
        "agents": {
            a["name"] for a in package.agents if isinstance(a, dict) and "name" in a
        },
        "memory": package.memory is not None,
        "rag": package.rag is not None,
        "guardrails": bool(package.guardrails),
        **{k: k in package.platform_facets for k in PLATFORM_FACETS},
    }


def check_selection(
    selection: dict, inventory: dict, location: str, report: DiagnosticReport
) -> None:
    for facet, requested in selection.items():
        available = inventory.get(facet, False)
        if isinstance(requested, list):
            for name in requested:
                if not isinstance(available, set) or name not in available:
                    report.error(
                        "E_COMPONENT_NOT_FOUND",
                        f"{location}.{facet}",
                        f"unknown {facet} component {name!r}",
                    )
        elif requested and not available:
            report.error(
                "E_COMPONENT_NOT_FOUND",
                f"{location}.{facet}",
                f"requested {facet} facet is absent",
            )


def select_plugin(
    package: LoadedPluginPackage,
    selection: dict | None,
    location: str,
    report: DiagnosticReport,
) -> LoadedPluginPackage:
    if selection is None:
        return package
    if (
        package.root_dir is None
        or package.kind == "native"
        or any(v.get("required") for v in package.vendor_overlays.values())
    ):
        report.error(
            "E_PLUGIN_SELECTION_UNSUPPORTED",
            location,
            "component selection requires an inspectable portable package without mandatory native extensions",
        )
        return package
    inventory = facet_inventory(package)
    # File subagents require the existing compiler's isolated root resolution; do not guess names.
    if selection.get("agents") and any(isinstance(a, str) for a in package.agents):
        report.error(
            "E_PLUGIN_SELECTION_UNSUPPORTED",
            location + ".agents",
            "selecting subagents requires inline named definitions",
        )
    check_selection(selection, inventory, location, report)
    names = set(selection.get("tools", []))
    tools = {
        group: [
            copy.deepcopy(x)
            for x in package.tools.get(group, [])
            if (x if isinstance(x, str) else x["name"]) in names
        ]
        for group in ("builtins", "functions", "agents")
    }
    return replace(
        package,
        skills=tuple(
            s for s in package.skills if s.name in selection.get("skills", [])
        ),
        mcp_servers={
            k: copy.deepcopy(v)
            for k, v in package.mcp_servers.items()
            if k in selection.get("mcp", [])
        },
        tools=tools,
        hooks={
            k: copy.deepcopy(v)
            for k, v in package.hooks.items()
            if k in selection.get("hooks", [])
        },
        agents=tuple(
            a
            for a in package.agents
            if isinstance(a, dict) and a.get("name") in selection.get("agents", [])
        ),
        memory=copy.deepcopy(package.memory) if selection.get("memory") else None,
        rag=copy.deepcopy(package.rag) if selection.get("rag") else None,
        platform_facets={k: copy.deepcopy(v) for k, v in package.platform_facets.items() if selection.get(k) or k == "identity"},
        # Guardrails and compatibility/dependency requirements remain mandatory.
        vendor_overlays={},
    )
