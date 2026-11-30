"""Offline structural, semantic and descriptor-based validation; never executes code."""

from __future__ import annotations
import argparse
import copy
import json
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin
import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry, Resource
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012
import v1_validator as legacy
from capabilities import builtin_catalog
from component_refs import (
    apply_export_defaults,
    bind_inputs,
    export_components,
    resolve_components,
)

BASE = "https://agent-spec.dev/schemas/"
ROOT_SCHEMA_URI = BASE + "agent-spec.schema.json"
SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schema"
load_yaml_12 = legacy.load_yaml_12


@dataclass
class Finding:
    path: str
    message: str
    schema: str = ""
    severity: str = "error"


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    spec_version: int = 2
    normalized: dict | None = None

    def add(self, path, message, schema="", *, severity="error"):
        self.findings.append(Finding(path, message, schema, severity))

    def warn(self, path, message, schema=""):
        self.add(path, message, schema, severity="warning")

    @property
    def errors(self):
        return [x for x in self.findings if x.severity == "error"]

    @property
    def warnings(self):
        return [x for x in self.findings if x.severity == "warning"]

    def is_valid(self, *, strict=False):
        return not (self.findings if strict else self.errors)

    def print(self, *, strict=False, stream=None):
        stream = stream or sys.stdout
        state = "OK" if self.is_valid(strict=strict) else "INVALID"
        scope = (
            "legacy v1 conformance"
            if self.spec_version == 1
            else "v2 static conformance"
        )
        stream.write(
            f"{state}: {scope}; {len(self.errors)} error(s), {len(self.warnings)} warning(s).\n"
        )
        for f in self.findings:
            stream.write(f"  {f.severity.upper()} {f.path}: {f.message}\n")
        stream.write(
            "Deployment admission, implementation availability, signature trust and runtime enforcement are not certified.\n"
        )


def load_schema_registry():
    raw = {}
    for path in SCHEMA_DIR.glob("*.schema.json"):
        schema = json.loads(path.read_text(encoding="utf-8"))
        raw[schema["$id"]] = schema
    return raw, Registry().with_resources(
        (uri, Resource.from_contents(s, default_specification=DRAFT202012))
        for uri, s in raw.items()
    )


def validate_block(
    value, schema_uri, raw_schemas, reg, path, report, *, subschema=None
):
    schema = subschema if subschema is not None else raw_schemas[schema_uri]
    try:
        errors = sorted(
            Draft202012Validator(schema, registry=reg).iter_errors(value),
            key=lambda e: [str(x) for x in e.absolute_path],
        )
    except Unresolvable as exc:
        report.add(path, f"unresolved schema reference: {exc}", schema_uri)
        return
    for err in errors:
        suffix = "".join(
            f"[{x}]" if isinstance(x, int) else "." + str(x) for x in err.absolute_path
        )
        report.add((path + suffix).lstrip("."), err.message, schema_uri)


def duration(value):
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(ms|s|m|h|d)", value)
    if not m:
        raise ValueError("invalid duration")
    return float(m[1]) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}[m[2]]


def budget(value, base):
    return base * float(value[:-1]) / 100 if isinstance(value, str) else value


def merge_overrides(original, patch):
    result = copy.deepcopy(original)
    for k, value in patch.items():
        result[k] = (
            merge_overrides(result[k], value)
            if isinstance(value, dict) and isinstance(result.get(k), dict)
            else copy.deepcopy(value)
        )
    return result


def changed_paths(left, right, prefix=""):
    if isinstance(left, dict) and isinstance(right, dict):
        paths = set()
        for k in left.keys() | right.keys():
            if k not in left or k not in right:
                paths.add(prefix + "/" + k)
            else:
                paths |= changed_paths(left[k], right[k], prefix + "/" + k)
        return paths
    return set() if left == right else {prefix}


def schema_defaults(value, schema, registry, base=ROOT_SCHEMA_URI):
    """Honor schema defaults in existing blocks, including referenced schemas."""
    if "$ref" in schema:
        resolved = registry.resolver(base).lookup(schema["$ref"])
        target_base = resolved.contents.get(
            "$id", urljoin(base, schema["$ref"]).split("#", 1)[0]
        )
        value = schema_defaults(value, resolved.contents, registry, target_base)
    for branch in schema.get("oneOf", []):
        validation_branch = (
            dict(branch, **{"$ref": urljoin(base, branch["$ref"])})
            if "$ref" in branch
            else branch
        )
        if Draft202012Validator(validation_branch, registry=registry).is_valid(value):
            value = schema_defaults(value, branch, registry, base)
            break
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for key, definition in properties.items():
            if key not in value and "default" in definition:
                value[key] = copy.deepcopy(definition["default"])
            if key in value:
                value[key] = schema_defaults(value[key], definition, registry, base)
        additional = schema.get("additionalProperties")
        if isinstance(additional, dict):
            for key in value.keys() - properties.keys():
                value[key] = schema_defaults(value[key], additional, registry, base)
    elif isinstance(value, list) and isinstance(schema.get("items"), dict):
        value = [
            schema_defaults(item, schema["items"], registry, base) for item in value
        ]
    return value


def normalize_spec(spec):
    """Default existing blocks only; omission never enables an optional capability."""
    result = copy.deepcopy(spec)
    if "model" in result:
        r = result["model"]["routing"]
        r.setdefault("fallback", [])
        r.setdefault("total_timeout", "2m")
        r.setdefault("on_partial_response", "fail")
        retry = r.setdefault("retry", {})
        for k, v in dict(
            max_attempts=2,
            timeout="30s",
            backoff="1s",
            max_backoff="30s",
            jitter=True,
            respect_retry_after=True,
        ).items():
            retry.setdefault(k, v)
    for _, m in instances(result.get("memory")):
        read = m.setdefault("recall", {})
        read.setdefault("mode", "hybrid")
        read.setdefault("top_k", 5)
        write = m.setdefault("write", {})
        write.setdefault("mode", "readonly")
        ops = ["recall"] if read["mode"] in ("tool", "hybrid") else []
        if write["mode"] == "tool":
            ops.extend(["store", "forget"])
        m.setdefault("operations", ops)
        m.setdefault("scopes", ["per_session"])
    for h in result.get("runtime", {}).get("hooks", []):
        for k, v in dict(
            mode="observe", priority=0, timeout="5s", on_error="fail"
        ).items():
            h.setdefault(k, v)
    if "context" in result:
        c = result["context"]
        a = c["assembly"]
        a.setdefault("safety_margin", 256)
        a.setdefault("reserve_for_conversation", "25%")
        a.setdefault("on_overflow", "fail")
        a.setdefault("dedupe", {"strategy": "exact", "scope": "within_source"})
        c.setdefault("max_sensitivity", "internal")
        c.setdefault("unknown_sensitivity", "exclude")
    if isinstance(result.get("eval"), dict):
        result["eval"].setdefault("auto_run", "manual")
    for tool in result.get("tools", {}).get("functions", []):
        tool.setdefault("runtime", "callable")
        tool.setdefault("output_binding", {"mode": "json"})
        tool.setdefault("idempotent", False)
    raw, registry = load_schema_registry()
    return schema_defaults(result, raw[ROOT_SCHEMA_URI], registry)


def instances(block):
    if not block:
        return []
    if "instances" in block:
        return list(block["instances"].items())
    return [(None, block)]


class Validator:
    def __init__(self, report, catalog=None):
        self.report = report
        self.raw, self.registry = load_schema_registry()
        self.catalog = builtin_catalog(
            self.raw[BASE + "model.schema.json"]["$defs"]["Parameters"]
        )
        if catalog is not None and self.block(catalog, "capabilities", "capabilities"):
            for kind, entries in catalog.items():
                if kind != "version":
                    self.catalog[kind].update(entries)
        for kind, entries in self.catalog.items():
            if not isinstance(entries, dict):
                continue
            for name, entry in entries.items():
                for key in ("config_schema", "parameters_schema", "inputs_schema"):
                    if key in entry:
                        self.json_schema(
                            entry[key], f"capabilities.{kind}.{name}.{key}"
                        )

    def block(self, data, schema, path):
        before = len(self.report.errors)
        validate_block(
            data,
            BASE + schema + ".schema.json",
            self.raw,
            self.registry,
            path,
            self.report,
        )
        return len(self.report.errors) == before

    def error(self, path, message):
        self.report.add(path, message)

    def json_schema(self, schema, path):
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            self.error(path, "invalid JSON Schema: " + exc.message)

    def contained(self, root, value, path, *, exists=True):
        if root is None:
            self.error(path, "relative resource requires an isolated on-disk root")
            return None
        candidate = (root / value).resolve()
        if Path(value).is_absolute() or not candidate.is_relative_to(root.resolve()):
            self.error(path, "resource path escapes the agent root")
            return None
        if exists and not candidate.exists():
            self.error(path, f"resource not found: {value!r}")
            return None
        return candidate

    def unique(self, entries, key, path):
        seen = set()
        for i, item in enumerate(entries):
            if item[key] in seen:
                self.error(f"{path}[{i}].{key}", f"duplicate {key}: {item[key]}")
            seen.add(item[key])
        return seen

    def descriptor(self, kind, name, path, config=None):
        desc = self.catalog[kind].get(name)
        if desc is None:
            self.report.warn(
                path,
                f"unverified {kind} reference {name!r}; supply a trusted capability catalog",
            )
            return None
        if config is not None:
            validate_block(
                config,
                ROOT_SCHEMA_URI,
                self.raw,
                self.registry,
                path + ".config",
                self.report,
                subschema=desc.get("config_schema", {"type": "object"}),
            )
        return desc

    def require(self, desc, feature, path):
        if desc is not None and feature not in desc.get("features", []):
            self.error(
                path, f"implementation does not support required capability {feature!r}"
            )

    def scalar_checks(self, node, path=""):
        if isinstance(node, dict):
            for k, v in node.items():
                self.scalar_checks(v, path + "." + k)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                self.scalar_checks(v, f"{path}[{i}]")
        elif isinstance(node, float) and not math.isfinite(node):
            self.error(path, "non-finite numbers are not valid configuration")
        elif isinstance(node, str) and re.fullmatch(r"0+(?:\.0+)?(?:ms|s|m|h|d)", node):
            if path.rsplit(".", 1)[-1] in (
                "timeout",
                "total_timeout",
                "backoff",
                "max_backoff",
                "interval",
                "retention",
                "slow_threshold",
                "late_grace",
                "max_duration_per_run",
            ):
                self.error(path, "duration must be positive")

    def model_descriptor(self, model, params, path):
        desc = self.descriptor("models", model["name"], path)
        if desc:
            if params.get("max_output_tokens", 0) > desc.get(
                "context_window", math.inf
            ):
                self.error(
                    path + ".model_params.max_output_tokens",
                    "output limit exceeds model context window",
                )
            validate_block(
                params,
                ROOT_SCHEMA_URI,
                self.raw,
                self.registry,
                path + ".model_params",
                self.report,
                subschema=desc.get(
                    "parameters_schema",
                    {"type": "object", "additionalProperties": False},
                ),
            )
        if params.get("response_format", {}).get("type") == "json_schema":
            self.json_schema(
                params["response_format"]["schema"],
                path + ".model_params.response_format.schema",
            )
        return desc

    def component_shape(self, key, value, path):
        kind, _, name = key.partition("/")
        props = self.raw[ROOT_SCHEMA_URI]["properties"]
        if kind in ("memory", "rag") and name:
            schema = {"$ref": BASE + kind + ".schema.json#/$defs/Single"}
        elif kind in ("instructions", "memory", "rag", "harness", "context", "sandbox"):
            schema = props[kind]
        elif kind == "agents":
            schema = {"$ref": ROOT_SCHEMA_URI}
        elif kind == "skills":
            schema = props[kind]["items"]
        elif kind == "mcp":
            schema = props["mcp"]["additionalProperties"]
        elif kind == "tools":
            choices = props["tools"]["properties"]
            category = (
                "functions"
                if isinstance(value, dict) and "parameters" in value
                else "builtins"
            )
            schema = choices[category]["items"]
        else:
            container, field = (
                ("runtime", "hooks") if kind == "hooks" else ("guardrails", "policies")
            )
            schema = self.raw[BASE + container + ".schema.json"]["properties"][field][
                "items"
            ]
        validate_block(
            value,
            ROOT_SCHEMA_URI,
            self.raw,
            self.registry,
            path + "." + key,
            self.report,
            subschema=schema,
        )

    def events(self, events, desc, path):
        if desc:
            for event in events:
                if event not in desc.get("events", []) and event.split(":", 1)[
                    0
                ] not in desc.get("events", []):
                    self.error(path, f"unsupported event {event!r}")

    def add_tool(self, names, name, path):
        if name in names:
            self.error(path, f"duplicate or reserved tool name {name!r}")
        names.add(name)

    def validate(self, spec, root, prefix="", stack=(), variant=False):
        if not self.block(spec, "agent-spec", prefix):
            return
        spec = resolve_components(spec, self, prefix)
        if spec is None or not self.block(spec, "agent-spec", prefix):
            return
        self.scalar_checks(spec, prefix)
        authored = spec
        spec = normalize_spec(spec)
        if not prefix and not variant:
            self.report.normalized = spec
        if len(stack) > 64:
            self.error(prefix + "agents", "sub-agent nesting exceeds 64 levels")
            return
        if isinstance(spec.get("instructions"), dict):
            self.contained(
                root, spec["instructions"]["file"], prefix + "instructions.file"
            )
        pools = spec.get("models", {})
        routed = []
        for name, model in pools.items():
            self.model_descriptor(
                model, model.get("model_params", {}), prefix + "models." + name
            )
        if "model" in spec:
            route = spec["model"]["routing"]
            names = [route["primary"]] + [x["model"] for x in route["fallback"]]
            retry = route["retry"]
            if len(names) != len(set(names)):
                self.error(
                    prefix + "model.routing",
                    "primary and fallback references must be unique",
                )
            if duration(retry["timeout"]) > duration(route["total_timeout"]):
                self.error(
                    prefix + "model.routing",
                    "attempt timeout exceeds total routing timeout",
                )
            if duration(retry["backoff"]) > duration(retry["max_backoff"]):
                self.error(
                    prefix + "model.routing.retry", "backoff exceeds max_backoff"
                )
            for name in names:
                if name not in pools:
                    self.error(
                        prefix + "model.routing", f"unresolved model reference {name!r}"
                    )
                    continue
                params = merge_overrides(
                    pools[name].get("model_params", {}),
                    spec["model"].get("model_params", {}),
                )
                desc = self.model_descriptor(
                    pools[name], params, prefix + "model.routing." + name
                )
                for feature in route.get("capability_filter", {}).get("require", []):
                    self.require(desc, feature, prefix + "model.routing." + name)
                routed.append((name, desc, params))
        harness = None
        if "harness" in spec:
            harness = self.descriptor(
                "harnesses",
                spec["harness"]["adapter"],
                prefix + "harness",
                spec["harness"].get("config", {}),
            )
            for name, desc, params in routed:
                prefixes = (harness or {}).get("model_prefixes", [])
                if prefixes and not pools[name]["name"].startswith(tuple(prefixes)):
                    self.error(
                        prefix + "model.routing." + name,
                        "model is incompatible with the harness",
                    )
        # A dependency alone activates no components; explicit slot selections were resolved above.
        imported = {}
        subagents = self.children(
            spec, root, prefix, stack, set(imported.get("agents", []))
        )
        skills = set(imported.get("skills", []))
        for i, item in enumerate(spec.get("skills", [])):
            loc = prefix + f"skills[{i}]"
            if isinstance(item, str):
                target = self.contained(root, item, loc)
                if target is None:
                    continue
                try:
                    skill = legacy.parse_skill_md(target / "SKILL.md")
                except (OSError, ValueError, yaml.YAMLError) as exc:
                    self.error(loc, str(exc))
                    continue
            else:
                skill = item
                if "content" not in skill:
                    self.error(loc, "inline skill requires content")
            if not self.block(skill, "skill", loc):
                continue
            if skill["name"] in skills:
                self.error(loc, "duplicate skill " + skill["name"])
            skills.add(skill["name"])
        tools = set(imported.get("tools", []))
        memory = spec.get("memory")
        sources = set()
        for instance, item in instances(memory):
            self.memory(item, tools, prefix, instance)
        for instance, rag in instances(spec.get("rag")):
            rag_loc = prefix + "rag" + (".instances." + instance if instance else "")
            desc = self.descriptor(
                "providers",
                "rag:" + rag["provider"],
                rag_loc,
                rag.get("config", {}),
            )
            self.require(desc, "retrieve", rag_loc)
            source_names = self.unique(rag["sources"], "name", rag_loc + ".sources")
            sources.update(
                (instance + "." if instance else "") + name for name in source_names
            )
            if rag.get("mount", "agentic") in ("agentic", "hybrid"):
                for operation in ("search", "read"):
                    self.add_tool(
                        tools,
                        "knowledge_" + (instance + "_" if instance else "") + operation,
                        rag_loc,
                    )
        self.tools(spec, tools, subagents, root, prefix)
        mcp = spec.get("mcp", {})
        legacy._check_mcp_placeholders(mcp, prefix, self.report)
        hooks = spec.get("runtime", {}).get("hooks", [])
        hook_events = []
        hook_ids = self.unique(hooks, "id", prefix + "runtime.hooks")
        if hooks and harness is None:
            self.report.warn(
                prefix + "runtime.hooks", "harness hook capabilities are unresolved"
            )
        for hook in hooks:
            loc = prefix + "runtime.hooks." + hook["id"]
            desc = self.descriptor("hooks", hook["ref"], loc, hook.get("config", {}))
            self.require(harness, "hooks", loc)
            if desc and hook["mode"] not in desc.get("modes", []):
                self.error(loc, "hook does not support requested mode")
            events = hook.get("subscribes", (desc or {}).get("events", []))
            hook_events.extend(events)
            self.events(events, desc, loc)
            self.events(events, harness, loc)
            if hook["mode"] == "transform" and hook["on_error"] == "continue":
                self.error(loc, "transform hook must fail closed")
        if "context" in spec:
            self.context(spec["context"], memory, sources, harness, routed, prefix)
        self.guardrails(
            spec.get("guardrails", {}), pools, harness, mcp, prefix, hook_events
        )
        if "sandbox" in spec:
            self.sandbox(spec["sandbox"], root, prefix)
        if "telemetry" in spec:
            self.telemetry(spec["telemetry"], prefix)
        access = spec.get("access", {})
        self.unique(access.get("statements", []), "sid", prefix + "access.statements")
        for statement in access.get("statements", []):
            if statement["resource"]["id"] not in ("self", "self/*"):
                self.error(
                    prefix + "access.statements",
                    "Agent-local resources must use self or self/*; tenant bindings belong to platform admission",
                )
        if "eval" in spec:
            self.evaluation(spec, root, prefix, variant, stack)
        for name, schema in spec.get("io", {}).items():
            self.json_schema(schema, prefix + "io." + name)
        if "workflow" in spec:
            self.workflow(spec["workflow"], tools, subagents, pools, prefix)
        if "plugin" in spec:
            p = spec["plugin"]
            self.json_schema(p.get("inputs", {}), prefix + "plugin.inputs")
            inv = {
                "skills": skills,
                "tools": tools,
                "mcp": set(mcp) | set(imported.get("mcp", [])),
                "agents": subagents,
                "hooks": hook_ids,
                "guardrails": {
                    x["name"] for x in spec.get("guardrails", {}).get("policies", [])
                },
                "memory": set(spec.get("memory", {}).get("instances", {})),
                "rag": set(spec.get("rag", {}).get("instances", {})),
            }
            for kind, values in p["exports"].items():
                if values is True:
                    if kind not in spec:
                        self.error(
                            prefix + "plugin.exports." + kind,
                            "exported singleton block is absent",
                        )
                else:
                    for name in values:
                        if name not in inv.get(kind, set()):
                            self.error(
                                prefix + "plugin.exports." + kind,
                                f"unresolved export {name!r}",
                            )
            for path in p.get("files", []):
                self.contained(root, path, prefix + "plugin.files")
            components = export_components(authored)
            bound, _ = bind_inputs(
                self,
                p.get("inputs", {}),
                p.get("bindings", []),
                components,
                p["exports"],
                {},
                prefix + "plugin",
                author=True,
            )
            for key, value in bound.items():
                if value != components[key]:
                    self.component_shape(key, value, prefix + "plugin.bindings")
            if bound != components and not self.report.errors:
                self.validate(
                    apply_export_defaults(authored, bound),
                    root,
                    prefix + "plugin.defaults.",
                    stack,
                    variant=True,
                )
            self.unique(
                p.get("dependencies", []), "ref", prefix + "plugin.dependencies"
            )
            for i, dependency in enumerate(p.get("dependencies", [])):
                loc = prefix + f"plugin.dependencies[{i}]"
                descriptor = self.descriptor("packages", dependency["ref"], loc)
                if descriptor and dependency["version"] != descriptor["version"]:
                    self.error(loc, "package version differs from resolved descriptor")

    def children(self, spec, root, prefix, stack, names):
        for i, item in enumerate(spec.get("agents", [])):
            loc = prefix + f"agents[{i}]"
            child_root = None
            if isinstance(item, str):
                target = self.contained(root, item, loc)
                if target is None:
                    continue
                if target.is_dir():
                    target = target / "agent.yaml"
                if target.resolve() in stack:
                    self.error(loc, "sub-agent file reference cycle detected")
                    continue
                try:
                    child = load_yaml_12(target.read_text(encoding="utf-8"))
                except (OSError, yaml.YAMLError) as exc:
                    self.error(loc, str(exc))
                    continue
                child_root = target.parent
                child_stack = stack + (target.resolve(),)
            else:
                child = item
                child_stack = stack + (loc,)
                if root is not None and isinstance(child, dict):
                    candidate = root / "agents" / child.get("name", "")
                    if candidate.is_dir():
                        child_root = candidate
            if isinstance(child, dict):
                if not self.block(child, "agent-spec", loc):
                    continue
                name = child.get("name")
                if name in names:
                    self.error(loc, f"duplicate sub-agent name {name!r}")
                names.add(name)
            self.validate(child, child_root, loc + ".", child_stack)
        return names

    def memory(self, m, tools, prefix, instance=None):
        loc = prefix + "memory" + (".instances." + instance if instance else "")
        desc = self.descriptor(
            "providers", "memory:" + m["provider"], loc, m.get("config", {})
        )
        ops = m["operations"]
        read = m["recall"]["mode"]
        write = m["write"]["mode"]
        if read == "auto" and "recall" in ops:
            self.error(loc + ".operations", "auto recall does not expose a recall tool")
        if read in ("tool", "hybrid") and "recall" not in ops:
            self.error(loc + ".operations", "tool recall requires the recall operation")
        if write == "readonly" and {"store", "forget"} & set(ops):
            self.error(
                loc + ".operations", "readonly memory cannot expose mutating operations"
            )
        if write == "tool" and "store" not in ops:
            self.error(loc + ".operations", "tool write requires the store operation")
        if write == "auto_extract":
            self.require(desc, "auto_extract", loc + ".write")
        for op in set(ops) | {"recall"}:
            self.require(desc, op, loc + ".operations")
        for op in ops:
            self.add_tool(
                tools, "memory_" + (instance + "_" if instance else "") + op, loc
            )

    def tools(self, spec, names, subagents, root, prefix):
        for i, item in enumerate(spec.get("tools", {}).get("builtins", [])):
            name = item if isinstance(item, str) else item["name"]
            self.add_tool(names, name, prefix + f"tools.builtins[{i}]")
            config = (
                {}
                if isinstance(item, str)
                else {k: v for k, v in item.items() if k != "name"}
            )
            self.descriptor("tools", name, prefix + f"tools.builtins[{i}]", config)
        for i, t in enumerate(spec.get("tools", {}).get("functions", [])):
            loc = prefix + f"tools.functions[{i}]"
            self.add_tool(names, t["name"], loc)
            self.json_schema(t["parameters"], loc + ".parameters")
            if "result_schema" in t:
                self.json_schema(t["result_schema"], loc + ".result_schema")
            runtime = t["runtime"]
            allowed = {
                "callable": {"callable"},
                "command": {"command", "args", "input_binding"},
                "http": {"url", "method", "input_binding", "credential_ref"},
                "client": set(),
            }[runtime]
            for key in {
                "callable",
                "command",
                "args",
                "url",
                "method",
                "input_binding",
                "credential_ref",
            } - allowed:
                if key in t:
                    self.error(
                        loc + "." + key, f"field is not applicable to runtime {runtime}"
                    )
            if (
                t.get("retry", {}).get("max_attempts", 2 if "retry" in t else 1) > 1
                and not t["idempotent"]
            ):
                self.error(
                    loc + ".retry",
                    "automatic retry requires an explicitly idempotent tool",
                )
            source = t.get("callable", t.get("command", ""))
            if source.startswith(("./", "../")):
                self.contained(root, source.split(":", 1)[0], loc)
        for item in spec.get("tools", {}).get("agents", []):
            name = item if isinstance(item, str) else item["name"]
            if name not in subagents:
                self.error(prefix + "tools.agents", f"unresolved sub-agent {name!r}")
            self.add_tool(names, name, prefix + "tools.agents")

    def context(self, ctx, memory, sources, harness, routed, prefix):
        loc = prefix + "context"
        self.require(harness, "context_assembly", loc)
        if harness is None:
            self.report.warn(
                loc,
                "context ownership is unresolved without a known harness descriptor",
            )
        known = {"history", "tool_results"} | {"rag." + s for s in sources}
        for instance, _ in instances(memory):
            known.add("memory" + ("." + instance if instance else ""))
        for item in ctx.get("sources", []):
            if item["ref"].startswith("custom:"):
                if not re.fullmatch(r"custom:[a-zA-Z0-9][a-zA-Z0-9_./-]*", item["ref"]):
                    self.error(
                        loc + ".sources",
                        "custom context source requires a nonempty namespaced identifier",
                    )
                if not item.get("provider"):
                    self.error(
                        loc + ".sources",
                        "custom context source requires an explicit provider",
                    )
                else:
                    desc = self.descriptor(
                        "providers",
                        "context_source:" + item["provider"],
                        loc + ".sources." + item["ref"],
                        item.get("config", {}),
                    )
                    self.require(desc, "retrieve", loc + ".sources")
                known.add(item["ref"])
            elif "provider" in item or "config" in item:
                self.error(
                    loc + ".sources",
                    "provider/config are only valid on custom context sources",
                )
        selected = self.unique(ctx.get("sources", []), "ref", loc + ".sources")
        for name in selected - known:
            self.error(loc + ".sources", f"unresolved context source {name!r}")
        a = ctx["assembly"]
        quotas = a.get("quotas", {})
        for name in quotas.keys() - selected:
            self.error(
                loc + ".assembly.quotas", f"quota references undeclared source {name!r}"
            )
        for value in [a["budget"], a["reserve_for_conversation"], *quotas.values()]:
            if isinstance(value, str) and float(value[:-1]) <= 0:
                self.error(loc + ".assembly", "percentage budgets must be positive")
        if sum(float(x[:-1]) for x in quotas.values() if isinstance(x, str)) > 100:
            self.error(
                loc + ".assembly.quotas",
                "source percentages exceed 100% of the source pool",
            )
        budgets = [a["budget"]] if isinstance(a["budget"], int) else []
        for name, desc, params in routed:
            if desc and "context_window" in desc:
                if "max_output_tokens" not in params:
                    self.report.warn(
                        loc,
                        "output reservation is unresolved; specify max_output_tokens for static budget verification",
                    )
                    continue
                available = (
                    desc["context_window"]
                    - params["max_output_tokens"]
                    - a["safety_margin"]
                )
                requested = budget(a["budget"], available)
                if available <= 0 or requested > available:
                    self.error(
                        loc + ".assembly.budget",
                        f"input budget exceeds available window for {name}",
                    )
                budgets.append(requested)
        for size in budgets:
            remainder = size - budget(a["reserve_for_conversation"], size)
            if (
                remainder < 0
                or sum(budget(x, remainder) for x in quotas.values()) > remainder
            ):
                self.error(
                    loc + ".assembly.quotas",
                    "conversation reservation and source quotas exceed budget",
                )
        dedupe = a.get("dedupe", {})
        if dedupe.get("strategy") == "semantic" or dedupe.get(
            "strategy", ""
        ).startswith("custom:"):
            if not dedupe.get("provider"):
                self.error(
                    loc + ".assembly.dedupe",
                    "semantic or custom dedupe requires an explicit provider",
                )
            else:
                desc = self.descriptor(
                    "providers",
                    "dedupe:" + dedupe["provider"],
                    loc + ".assembly.dedupe",
                    dedupe.get("config", {}),
                )
                if (
                    dedupe["strategy"].startswith("custom:")
                    and desc
                    and dedupe["strategy"] not in desc.get("strategies", [])
                ):
                    self.error(
                        loc + ".assembly.dedupe", "unsupported custom dedupe strategy"
                    )
        elif "provider" in dedupe or "config" in dedupe:
            self.error(
                loc + ".assembly.dedupe",
                "exact dedupe does not accept provider configuration",
            )
        conflict = a.get("conflict", {})
        if conflict.get("strategy", "").startswith("custom:"):
            if not conflict.get("provider"):
                self.error(
                    loc + ".assembly.conflict",
                    "custom conflict strategy requires an explicit provider",
                )
            else:
                desc = self.descriptor(
                    "providers",
                    "context_conflict:" + conflict["provider"],
                    loc + ".assembly.conflict",
                    conflict.get("config", {}),
                )
                if desc and conflict["strategy"] not in desc.get("strategies", []):
                    self.error(
                        loc + ".assembly.conflict",
                        "unsupported custom conflict strategy",
                    )
        elif "provider" in conflict or "config" in conflict:
            self.error(
                loc + ".assembly.conflict",
                "built-in conflict strategies do not accept provider configuration",
            )
        if a["on_overflow"] == "compress" and "compression" not in ctx:
            self.error(loc + ".compression", "compress overflow requires a compressor")
        if (
            a.get("history", {}).get("summarize_beyond") == "summarize"
            and "compression" not in ctx
        ):
            self.error(
                loc + ".assembly.history", "history summarization requires a compressor"
            )
        for key in ("compression", "entry_compaction"):
            if key not in ctx:
                continue
            comp = ctx[key]
            desc = self.descriptor(
                "providers",
                "compression:" + comp["provider"],
                loc + "." + key,
                comp.get("config", {}),
            )
            if (
                "strategy" in comp
                and desc
                and comp["strategy"] not in desc.get("strategies", [])
            ):
                self.error(loc + "." + key, "unsupported compression strategy")
            if key == "compression" and not {"tool_call_and_result", "system"} <= set(
                comp.get(
                    "protected_spans",
                    ["tool_call_and_result", "error", "citation", "system"],
                )
            ):
                self.error(
                    loc + ".compression.protected_spans",
                    "system and tool-call/result structure must remain protected",
                )

    def guardrails(self, g, pools, harness, mcp, prefix, hook_events=()):
        loc = prefix + "guardrails"
        policies = g.get("policies", [])
        self.unique(policies, "name", loc + ".policies")
        labels = g.get("labels", {})
        for name, label in labels.items():
            if (
                label.get("initial") is not None
                and label.get("values") is not None
                and label["initial"] not in label["values"]
            ):
                self.error(
                    loc + ".labels." + name, "initial value is outside declared values"
                )
        for p in policies:
            self.events(p["on"], harness, loc + ".policies." + p["name"])
            if p.get("model") and p["model"] not in pools:
                self.error(loc + ".policies", "unresolved judge model")
            for label in p.get("set_labels", []):
                if label not in labels:
                    self.error(
                        loc + ".policies", "set_labels references an undeclared label"
                    )
            for label, value in p.get("condition", {}).items():
                if label not in labels:
                    self.error(
                        loc + ".policies", "condition references an undeclared label"
                    )
                elif labels[label].get("values") is not None:
                    for item in value if isinstance(value, list) else [value]:
                        if item not in labels[label]["values"]:
                            self.error(
                                loc + ".policies", "condition value is not declared"
                            )
        filters = g.get("filters", [])
        self.unique(filters, "id", loc + ".filters")
        for f in filters:
            desc = self.descriptor(
                "filters", f["ref"], loc + ".filters." + f["id"], f.get("config", {})
            )
            self.events(f["on"], desc, loc + ".filters")
            self.events(f["on"], harness, loc + ".filters")
        if policies or filters:
            self.require(harness, "guardrails", loc)
            if harness is None:
                self.report.warn(
                    loc, "guardrail interception capabilities are unresolved"
                )
        fp = g.get("filter_policy", {})
        if fp and not filters:
            self.error(
                loc + ".filter_policy", "filter policy requires configured filters"
            )
        for category in fp.get("critical_categories", []):
            if fp.get("categories", {}).get(category, {}).get("action") not in (
                "block",
                "redact",
            ):
                self.error(
                    loc + ".filter_policy",
                    "critical categories must have a block or redact action",
                )
        for package in g.get("packages", []):
            descriptor = self.descriptor("packages", package["ref"], loc + ".packages")
            if descriptor:
                if (
                    package.get("integrity", descriptor["integrity"])
                    != descriptor["integrity"]
                ):
                    self.error(
                        loc + ".packages",
                        "package integrity differs from resolved descriptor",
                    )
                if (
                    package.get("signature", {}).get("digest", descriptor["integrity"])
                    != descriptor["integrity"]
                ):
                    self.error(
                        loc + ".packages",
                        "signature digest differs from resolved descriptor",
                    )
                if not descriptor.get("exports", {}).get("guardrails"):
                    self.error(loc + ".packages", "package does not export guardrails")
        intercepted = list(hook_events) + [
            event for p in policies + filters for event in p["on"]
        ]
        if any(event.startswith("tool.") for event in intercepted):
            for name, server in mcp.items():
                direct = (
                    server.get("extensions", {})
                    .get("dev.agent-spec", {})
                    .get("proxy_mode")
                    == "direct"
                )
                native = "native_mcp_hooks" in (harness or {}).get("features", [])
                if direct and not native:
                    self.error(
                        prefix + "mcp." + name,
                        "direct MCP connection cannot enforce tool policies, filters or hooks without native hooks",
                    )
                elif not native:
                    self.require(harness, "mcp_proxy", prefix + "mcp." + name)

    def sandbox(self, s, root, prefix):
        loc = prefix + "sandbox"
        desc = self.descriptor(
            "providers", "sandbox:" + s["provider"], loc, s.get("config", {})
        )
        if desc and desc.get("requires_template") and "template" not in s:
            self.error(loc + ".template", "provider requires a template")
        for key, feature in [
            ("files", "filesystem"),
            ("requirements", "resources"),
            ("limits", "quotas"),
            ("ports", "ports"),
            ("credential_proxy", "credentials"),
        ]:
            if s.get(key):
                self.require(desc, feature, loc + "." + key)
        for item in s.get("files", []):
            self.contained(root, item["source"], loc + ".files.source")
            if ".." in item["target"].split("/"):
                self.error(
                    loc + ".files.target", "target cannot contain parent traversal"
                )
        if s.get("network") is not None:
            self.require(desc, "network_l3", loc + ".network")
            for rule in s["network"].get("allowlist", []):
                if "methods" in rule or "path" in rule:
                    self.require(desc, "network_l7", loc + ".network")
        if s["provider"] == "none" and any(
            s.get(k)
            for k in [
                "read_paths",
                "write_paths",
                "mask_paths",
                "env_passthrough",
                "template",
            ]
        ):
            self.error(loc, "provider none cannot enforce isolation settings")
        ports = [(x["port"], x.get("protocol", "tcp")) for x in s.get("ports", [])]
        if len(ports) != len(set(ports)):
            self.error(loc + ".ports", "duplicate port mapping")

    def telemetry(self, t, prefix):
        loc = prefix + "telemetry"
        self.unique(t.get("exporters", []), "id", loc + ".exporters")
        for e in t.get("exporters", []):
            desc = self.descriptor(
                "providers",
                "telemetry:" + e["provider"],
                loc + ".exporters." + e["id"],
                e.get("config", {}),
            )
            if desc:
                for signal in e["signals"]:
                    if signal not in desc.get("signals", []):
                        self.error(
                            loc + ".exporters",
                            "exporter does not support signal " + signal,
                        )
            if e["provider"] != "local" and "endpoint" not in e:
                self.error(loc + ".exporters", "remote exporter requires endpoint")
        values = [duration(x) for x in t.get("metrics", {}).get("latency_buckets", [])]
        if any(x <= 0 for x in values) or values != sorted(set(values)):
            self.error(
                loc + ".metrics.latency_buckets",
                "histogram boundaries must be positive, unique and increasing",
            )

    def gates(self, gates, metrics, path):
        for gate in gates:
            if gate["metric"] not in metrics:
                self.error(path, "gate references an unknown metric " + gate["metric"])
            if gate.get("min", -math.inf) > gate.get("max", math.inf):
                self.error(path, "gate min exceeds max")

    def evaluation(self, spec, root, prefix, variant, stack):
        e = spec["eval"]
        loc = prefix + "eval"
        spec_root = root
        if isinstance(e, str):
            path = self.contained(root, e, loc)
            if path is None:
                return
            try:
                e = load_yaml_12(path.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError) as exc:
                self.error(loc, str(exc))
                return
            root = path.parent
            if not self.block(e, "eval", loc):
                return
        self.scalar_checks(e, loc)
        bench = e["benchmark"]
        if "backend" in e:
            self.descriptor("providers", "eval:" + e["backend"], loc + ".backend", {})
        if "path" in bench:
            self.contained(root, bench["path"], loc + ".benchmark.path")
        else:
            desc = self.descriptor("benchmarks", bench["id"], loc + ".benchmark")
            if desc and (
                desc["version"] != bench["version"]
                or desc["task_type"] != bench["task_type"]
            ):
                self.error(loc + ".benchmark", "benchmark version/task type mismatch")
        metrics = self.unique(e["metrics"], "metric_id", loc + ".metrics")
        for m in e["metrics"]:
            s = m["scorer"]
            self.descriptor(
                "scorers",
                s["ref"],
                loc + ".metrics." + m["metric_id"],
                s.get("config", {}),
            )
            if m.get("requires_reference") and "reference_field" not in m:
                self.error(
                    loc + ".metrics", "reference metric requires reference_field"
                )
            if s.get("model") and s["model"] not in spec.get("models", {}):
                self.error(loc + ".metrics", "unresolved scorer model")
        self.gates(e.get("gates", []), metrics, loc + ".gates")
        for name in e.get("matrix", {}).get("models", []):
            if name not in spec.get("models", {}):
                self.error(loc + ".matrix.models", "unresolved model " + name)
        for name in e.get("matrix", {}).get("harnesses", []):
            self.descriptor("harnesses", name, loc + ".matrix.harnesses")
        if spec.get("telemetry", {}).get("trajectory", {}).get("sample_ratio", 1) != 1:
            self.error(
                loc,
                "evaluation requires unsampled trajectory recording when trajectory capture is configured",
            )
        x = e.get("experiments")
        if not x or variant:
            return
        if x["significance"]["method"] == "bayesian":
            self.descriptor(
                "statistics",
                x["significance"]["model_ref"],
                loc + ".experiments.significance",
            )
        names = self.unique(x["variants"], "name", loc + ".experiments.variants")
        if x["baseline"] not in names:
            self.error(loc + ".experiments.baseline", "unknown baseline variant")
        if not set(x["metrics"]) <= metrics:
            self.error(loc + ".experiments.metrics", "unknown comparison metric")
        if x["primary_metric"] not in x["metrics"]:
            self.error(
                loc + ".experiments.primary_metric",
                "primary metric must be in compared metrics",
            )
        self.gates(x.get("gates", []), metrics, loc + ".experiments.gates")
        variants = {}
        for item in x["variants"]:
            patch = item["overrides"]
            path = loc + ".experiments.variants." + item["name"]
            forbidden = {
                "spec_version",
                "name",
                "version",
                "uses",
                "plugin",
                "access",
                "eval",
            } & patch.keys()
            if forbidden:
                self.error(
                    path,
                    "variant cannot override identity, packages, admission, or evaluation: "
                    + ",".join(sorted(forbidden)),
                )
                continue
            candidate = merge_overrides(spec, patch)
            variants[item["name"]] = candidate
            self.validate(candidate, spec_root, path + ".", stack, variant=True)
        if x.get("single_factor") and x["baseline"] in variants:
            differences = set()
            for name, candidate in variants.items():
                if name != x["baseline"]:
                    differences |= changed_paths(variants[x["baseline"]], candidate)
            if len(differences) != 1:
                self.error(
                    loc + ".experiments",
                    "single_factor requires exactly one differing configuration path",
                )

    def workflow(self, w, tools, agents, pools, prefix):
        loc = prefix + "workflow"
        steps = w["steps"]
        names = self.unique(steps, "id", loc + ".steps")
        for s in steps:
            if ("tool" in s) == ("agent" in s):
                self.error(loc + ".steps", "step must bind exactly one tool or agent")
            if "tool" in s and s["tool"] not in tools:
                self.error(loc + ".steps", "unresolved tool")
            if "agent" in s and s["agent"] not in agents:
                self.error(loc + ".steps", "unresolved agent")
            if not set(s.get("depends_on", [])) <= names:
                self.error(loc + ".steps", "unresolved dependency")
        if legacy._detect_dag_cycle(steps):
            self.error(loc + ".steps", "dependency cycle detected")
        if w.get("llm_name") and w["llm_name"] not in pools:
            self.error(loc + ".llm_name", "unresolved model")
        self.report.warn(
            loc,
            "workflow is reserved; execution capability is not implemented by this specification package",
        )


def validate_spec_file(
    spec_path: Path, *, capabilities: Path | dict | None = None
) -> Report:
    report = Report()
    spec_path = Path(spec_path).resolve()
    try:
        spec = load_yaml_12(spec_path.read_text(encoding="utf-8"))
        if isinstance(spec, dict) and spec.get("spec_version") == 1:
            old = legacy.validate_spec_file(spec_path)
            report.spec_version = 1
            report.findings = old.findings
            return report
        catalog = capabilities
        if isinstance(capabilities, (str, Path)):
            catalog = json.loads(Path(capabilities).read_text(encoding="utf-8"))
        validator = Validator(report, catalog)
        if not report.errors:
            validator.validate(spec, spec_path.parent, stack=(spec_path,))
    except (
        OSError,
        yaml.YAMLError,
        json.JSONDecodeError,
        RecursionError,
        TypeError,
        ValueError,
    ) as exc:
        report.add("<load>", f"{type(exc).__name__}: {exc}")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spec", type=Path)
    parser.add_argument("--strict", action="store_true")
    parser.add_argument(
        "--capabilities",
        type=Path,
        help="Explicit trusted offline registry descriptors; never implicitly read from Agent bundles.",
    )
    parser.add_argument(
        "--normalized-output",
        type=Path,
        help="Write normalized v2 YAML; refuses to overwrite existing files.",
    )
    args = parser.parse_args(argv)
    report = validate_spec_file(args.spec, capabilities=args.capabilities)
    report.print(strict=args.strict)
    if not report.is_valid(strict=args.strict):
        return 1
    if args.normalized_output:
        if report.normalized is None:
            parser.error("normalization is available only for v2")
        try:
            with args.normalized_output.open("x", encoding="utf-8") as fh:
                yaml.safe_dump(
                    report.normalized, fh, allow_unicode=True, sort_keys=False
                )
        except OSError as exc:
            parser.error(str(exc))
    return 0
