"""AgentSpec validator and compiler: JSON Schema validation, plugin resolution, reference checking, and harness compatibility validation."""

from __future__ import annotations

import json
import copy
import re
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from . import SPEC_VERSION
from .diagnostics import DiagnosticReport, satisfies_semver
from .contracts import check_selection, select_plugin, finite_json
from .platform_contracts import normalize_models, validate_platform, validate_eval, deep_merge
from .references import CATALOG_URI, POLICY_URI, validate_references
from .loader import (
    PluginResolver,
    load_yaml,
    parse_skill_dir_or_inline,
    resolve_contained_path,
    _load_hooks_field,
)
from .types import (
    PLATFORM_FACETS,
    AgentPlan,
    CompiledPolicy,
    FunctionToolPlan,
    HarnessCapabilities,
    HostReadiness,
    LoadedPluginPackage,
    McpServerPlan,
    SkillBundle,
    SubAgentDelegationPlan,
)

SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schema"
ROOT_SCHEMA_URI = "https://agent-spec.dev/schemas/agent-spec.schema.json"
PLUGIN_SCHEMA_URI = "https://agent-spec.dev/schemas/plugin.schema.json"
SKILL_SCHEMA_URI = "https://agent-spec.dev/schemas/skill.schema.json"
MCP_SCHEMA_URI = "https://agent-spec.dev/schemas/mcp.schema.json"
FN_SCHEMA_URI = "https://agent-spec.dev/schemas/function-tool.schema.json"
TRAJ_SCHEMA_URI = "https://agent-spec.dev/schemas/trajectory.schema.json"

SCHEMA_FILES = {
    ROOT_SCHEMA_URI: "agent-spec.schema.json",
    PLUGIN_SCHEMA_URI: "plugin.schema.json",
    SKILL_SCHEMA_URI: "skill.schema.json",
    TRAJ_SCHEMA_URI: "trajectory.schema.json",
    MCP_SCHEMA_URI: "mcp.schema.json",
    FN_SCHEMA_URI: "function-tool.schema.json",
    "https://agent-spec.dev/schemas/platform.schema.json": "platform.schema.json",
    CATALOG_URI: "capability.schema.json",
    POLICY_URI: "policy-package.schema.json",
}

_PLUGIN_PLACEHOLDER_RE = re.compile(r"\$\{PLUGIN_(?:ROOT|DATA)\}")
_MEMORY_MCP_TOOLS = ("memory_recall", "memory_store", "memory_forget")
_RAG_MCP_TOOLS = ("knowledge_search", "knowledge_read")

HARNESS_ALIASES: dict[str, str] = {
    "claude": "claude-code",
    "claude-sdk": "claude-code",
    "dsh": "deepseek-harness",
    "deepseek": "deepseek-harness",
    "openai-agents": "agents-sdk",
}


def canonicalize_adapter(adapter_id: str) -> str:
    return HARNESS_ALIASES.get(adapter_id.strip(), adapter_id.strip())


def load_schema_registry() -> tuple[dict[str, Any], Registry]:
    raw: dict[str, Any] = {}
    for uri, fname in SCHEMA_FILES.items():
        raw[uri] = json.loads((SCHEMA_DIR / fname).read_text(encoding="utf-8"))
    resources = [
        (uri, Resource.from_contents(schema, default_specification=DRAFT202012))
        for uri, schema in raw.items()
    ]
    return raw, Registry().with_resources(resources)


def validate_json_schema(
    value: Any,
    schema_uri: str,
    raw_schemas: dict[str, Any],
    reg: Registry,
    base_path: str,
    report: DiagnosticReport,
    *,
    subschema: dict[str, Any] | None = None,
    redact_values: bool = False,
) -> None:
    if not finite_json(value):
        report.error("E_SCHEMA_INVALID", base_path or "<root>", "configuration must contain finite JSON-compatible values")
        return
    target = subschema if subschema is not None else raw_schemas[schema_uri]
    validator = Draft202012Validator(target, registry=reg)
    schema_tag = schema_uri.split("/")[-1]
    for err in sorted(validator.iter_errors(value), key=lambda e: [str(x) for x in e.absolute_path]):
        loc = base_path + "".join(
            f"[{k!r}]" if isinstance(k, int) else (f".{k}" if (bool(base_path) or idx > 0) else str(k))
            for idx, k in enumerate(err.absolute_path)
        )
        report.error(
            "E_SCHEMA_INVALID",
            loc or base_path or "<root>",
            f"{('resolved value violates ' + str(err.validator) + ' constraint') if redact_values else err.message} [{schema_tag}]",
        )


def _detect_dag_cycle(steps: list[dict[str, Any]]) -> list[str] | None:
    graph: dict[str, list[str]] = {s["id"]: list(s.get("depends_on") or []) for s in steps if "id" in s}
    state: dict[str, int] = {}
    trail: list[str] = []

    def dfs(node: str) -> list[str] | None:
        state[node] = 0
        trail.append(node)
        for dep in graph.get(node, ()):
            if dep not in graph:
                continue
            if state.get(dep) == 0:
                return trail[trail.index(dep) :] + [dep]
            if dep not in state:
                cyc = dfs(dep)
                if cyc:
                    return cyc
        trail.pop()
        state[node] = 1
        return None

    for n in graph:
        if n not in state:
            cyc = dfs(n)
            if cyc:
                return cyc
    return None


class SpecCompiler:
    """Compiles `agent.yaml` (and nested sub-agents / plugins) into an immutable `AgentPlan`."""

    def __init__(self, capabilities_map: dict[str, HarnessCapabilities], *, model_capabilities: dict | None = None, component_catalog: dict | None = None) -> None:
        self._caps = capabilities_map
        self._model_capabilities = model_capabilities
        self._component_catalog = copy.deepcopy(component_catalog)
        self._raw_schemas, self._reg = load_schema_registry()
        self._plugin_resolver = PluginResolver(
            schema_validator=lambda val, uri, loc, rep, sub: validate_json_schema(
                val, uri, self._raw_schemas, self._reg, loc, rep, subschema=sub
            )
        )

    def compile_file(
        self,
        spec_path: Path,
        *,
        harness_override: str | None = None,
        host_probes: dict[str, HostReadiness] | None = None,
    ) -> tuple[AgentPlan | None, DiagnosticReport]:
        report = DiagnosticReport()
        raw = load_yaml(spec_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            report.error("E_ROOT_NOT_MAPPING", str(spec_path), f"agent spec must be a YAML mapping, got {type(raw).__name__}")
            return None, report
        plan = self._compile_dict(
            raw,
            root=spec_path.parent,
            prefix="",
            harness_override=harness_override,
            inherited_harness=None,
            host_probes=host_probes,
            report=report,
        )
        return (plan if not report.errors else None), report

    def _resolve_capabilities(self, adapter_id: str) -> HarnessCapabilities | None:
        canon = canonicalize_adapter(adapter_id)
        if canon in self._caps:
            return self._caps[canon]
        if canon.startswith("acp:"):
            return HarnessCapabilities(
                adapter_id=canon,
                integration_mode="acp",
                handles_tools_internally=True,
                supports_native_mcp_hooks=False,
                supports_llm_phase_hooks=False,
                trace_fidelity="bridged_events",
            )
        if canon.endswith("-native"):
            return HarnessCapabilities(
                adapter_id=canon,
                integration_mode="native-tui",
                handles_tools_internally=True,
                supports_native_mcp_hooks=False,
                supports_llm_phase_hooks=False,
                trace_fidelity="tui_observed",
            )
        return None

    def _validate_plugin_facets(self, package: LoadedPluginPackage, location: str, report: DiagnosticReport) -> None:
        fields = {"tools": package.tools, "mcp": package.mcp_servers, "memory": package.memory,
                  "rag": package.rag, "guardrails": package.guardrails, "agents": list(package.agents)}
        fields.update(package.platform_facets)
        if package.hooks:
            fields["hooks"] = {"events": package.hooks}
        for name, value in fields.items():
            if value is not None:
                validate_json_schema(value, ROOT_SCHEMA_URI, self._raw_schemas, self._reg,
                                     f"{location}.{name}", report,
                                     subschema={"$ref": ROOT_SCHEMA_URI + "#/properties/" + name},
                                     redact_values=True)

    def _compile_dict(
        self,
        spec: dict[str, Any],
        *,
        root: Path | None,
        prefix: str,
        harness_override: str | None,
        inherited_harness: str | None,
        host_probes: dict[str, HostReadiness] | None,
        report: DiagnosticReport,
        validate_variants: bool = True,
    ) -> AgentPlan | None:
        authored_spec = copy.deepcopy(spec)
        # ── Pass 1: JSON Schema validation ──────────────────────────────────
        validate_json_schema(spec, ROOT_SCHEMA_URI, self._raw_schemas, self._reg, prefix.rstrip("."), report)
        if self._component_catalog is not None:
            validate_json_schema(self._component_catalog, CATALOG_URI, self._raw_schemas, self._reg, "catalog", report, redact_values=True)
        if report.errors:
            return None

        harness_block = dict(spec.get("harness") or {})
        raw_adapter = harness_override or harness_block.get("adapter") or inherited_harness or "omnigent"
        adapter_id = canonicalize_adapter(str(raw_adapter))
        caps = self._caps.get(adapter_id)
        if caps is None:
            report.error("E_HARNESS_UNREGISTERED", f"{prefix}harness.adapter", f"adapter {adapter_id!r} is not registered")
        plugin_only = bool(harness_block.get("plugin_only", False))

        # Enterprise `plugin_only` check against `@self` inline capability blocks
        inline_capability_keys = [k for k in ("skills", "mcp", "tools", "hooks", "memory", "rag") if spec.get(k)]
        if plugin_only and inline_capability_keys:
            report.error(
                "E_PLUGIN_ONLY_VIOLATION",
                f"{prefix}harness.plugin_only",
                f"`plugin_only: true` forbids inline `@self` capability blocks: {inline_capability_keys}",
                expected="all capabilities mounted via vetted `plugins:` entries",
                actual=f"inline blocks {inline_capability_keys}",
                remediations=("Package inline capabilities into a vetted plugin under `plugins:` or set `plugin_only: false`.",),
            )

        # ── Pass 2: Resolve `plugins:` stack + `@self` overlay & Compatibility ──
        active_plugins: list[LoadedPluginPackage] = []
        unimplemented_controls: list[str] = []
        degradation_warnings: list[str] = []

        for idx, pm in enumerate(spec.get("plugins") or []):
            ploc = f"{prefix}plugins[{idx}]"
            before = len(report.errors)
            pkg = self._plugin_resolver.resolve_mount(pm, root, ploc, report)
            if pkg is None:
                continue
            if len(report.errors) > before:
                continue
            self._validate_plugin_facets(pkg, ploc, report)
            if len(report.errors) > before:
                continue
            if pkg.kind == "open" and pkg.root_dir is None:
                report.warn("W_PLUGIN_UNRESOLVED", ploc, "registry plugin contents are unresolved; strict validation requires an inspectable package")
            if isinstance(pm, dict):
                if pm.get("version") and (not pkg.version or not satisfies_semver(pkg.version, pm["version"])):
                    report.error("E_PLUGIN_VERSION", ploc, "resolved plugin version does not satisfy the requested version")
                if pm.get("integrity"):
                    report.warn("W_PLUGIN_INTEGRITY_UNVERIFIED", ploc, "artifact integrity verification is not implemented; this digest cannot be certified")
                pkg = select_plugin(pkg, pm.get("select"), ploc + ".select", report)
            if len(report.errors) > before:
                continue

            # Check plugin <-> harness family compatibility (`compatibility.harnesses` / `native_ecosystem`)
            if not self._check_plugin_harness_match(pkg, adapter_id, caps, host_probes, ploc, report, degradation_warnings):
                continue

            if pkg.root_dir is None:
                unimplemented_controls.append(f"plugins.{pkg.plugin_id}.resolution")
            if isinstance(pm, dict) and pm.get("integrity"):
                unimplemented_controls.append(f"plugins.{pkg.plugin_id}.integrity")
            active_plugins.append(pkg)

        # Resolve the active stack first: dependencies must not depend on mount order.
        by_id: dict[str, LoadedPluginPackage] = {}
        for pkg in active_plugins:
            if pkg.plugin_id in by_id:
                report.error("E_DUPLICATE_PLUGIN", f"{prefix}plugins", f"duplicate plugin id {pkg.plugin_id!r}; mount once and select its components")
            by_id[pkg.plugin_id] = pkg
        for pkg in active_plugins:
            for dep_name, dep_range in pkg.dependencies.items():
                dependency = by_id.get(dep_name)
                if dependency is None:
                    report.error("E_PLUGIN_DEP_MISSING", f"{prefix}plugins", f"{pkg.plugin_id!r} requires active plugin {dep_name!r}")
                elif not dependency.version or not satisfies_semver(dependency.version, dep_range):
                    report.error("E_PLUGIN_DEP_CONFLICT", f"{prefix}plugins", f"{pkg.plugin_id!r} requires {dep_name!r} {dep_range}; resolved version does not satisfy it")

        # Build `@self` overlay layer from inline blocks
        self_pkg = self._build_self_overlay(spec, root, prefix, report)
        active_plugins.append(self_pkg)
        platform_values: dict[str, Any] = {}
        platform_roots: dict[str, Path | None] = {}
        for pkg in active_plugins:
            for key, value in pkg.platform_facets.items():
                if key == "models" and key in platform_values:
                    for name, model in value.items():
                        if name in platform_values[key] and not (pkg.override or pkg.plugin_id == "@self"):
                            report.error("E_PLATFORM_FACET_COLLISION", f"{prefix}models.{name}", "duplicate named model requires explicit override")
                        platform_values[key][name] = copy.deepcopy(model)
                    continue
                if key in platform_values and not (pkg.override or pkg.plugin_id == "@self"):
                    report.error("E_PLATFORM_FACET_COLLISION", f"{prefix}{key}", f"multiple plugins provide {key}; use override or select")
                platform_values[key] = copy.deepcopy(value)
                platform_roots[key] = pkg.root_dir
        spec = {**spec, **platform_values}

        # ── Pass 3: Merge facets, check collisions, isolation, workflow & eval ──
        # Instructions
        instr_raw = spec.get("instructions", "")
        resolved_instructions = ""
        if isinstance(instr_raw, str) and instr_raw:
            if "\n" not in instr_raw and instr_raw.strip().endswith(".md"):
                if root is None:
                    report.error("E_SUBAGENT_ISOLATION", f"{prefix}instructions", f"inline sub-agent has no directory on disk to resolve {instr_raw!r}")
                else:
                    md_path = resolve_contained_path(root, instr_raw.strip(), f"{prefix}instructions", report)
                    if md_path is not None:
                        if not md_path.is_file():
                            report.error("E_INSTRUCTIONS_NOT_FOUND", f"{prefix}instructions", f"instructions file not found: {instr_raw.strip()!r}")
                        else:
                            resolved_instructions = md_path.read_text(encoding="utf-8")
            else:
                resolved_instructions = instr_raw

        # Compile sub-agents (from plugins + `@self`)
        sub_agents_by_name: dict[str, AgentPlan] = {}
        all_sub_entries: list[tuple[Any, Path | None, str]] = []
        for pkg in active_plugins:
            for i, a in enumerate(pkg.agents):
                p_root = root if pkg.plugin_id == "@self" else pkg.root_dir
                all_sub_entries.append((a, p_root, f"{prefix}agents[{i}]"))

        for entry, owner_root, aloc in all_sub_entries:
            sub_dict: dict[str, Any] | None = None
            sub_root: Path | None = None
            if isinstance(entry, str):
                if owner_root is None:
                    report.error("E_SUBAGENT_PATH", aloc, f"cannot resolve sub-agent path {entry!r} without on-disk root")
                    continue
                resolved = resolve_contained_path(owner_root, entry, aloc, report)
                if resolved is None:
                    continue
                yaml_file = resolved / "agent.yaml" if resolved.is_dir() else resolved
                if not yaml_file.is_file():
                    report.error("E_SUBAGENT_NOT_FOUND", aloc, f"sub-agent spec not found at {entry!r}")
                    continue
                sub_dict = load_yaml(yaml_file.read_text(encoding="utf-8"))
                sub_root = yaml_file.parent
            elif isinstance(entry, dict):
                sub_dict = entry
                sname = entry.get("name")
                if owner_root is not None and isinstance(sname, str) and (owner_root / "agents" / sname).is_dir():
                    sub_root = owner_root / "agents" / sname

            if isinstance(sub_dict, dict):
                sname = str(sub_dict.get("name") or aloc)
                if sname in sub_agents_by_name:
                    report.error("E_DUPLICATE_SUBAGENT", aloc, f"duplicate sub-agent name {sname!r}")
                    continue
                sub_plan = self._compile_dict(
                    sub_dict,
                    root=sub_root,
                    prefix=f"{prefix}agents[{sname!r}].",
                    harness_override=None,
                    inherited_harness=adapter_id,
                    host_probes=host_probes,
                    report=report,
                )
                if sub_plan is not None:
                    sub_agents_by_name[sname] = sub_plan

        # Merge memory & rag (local `@self` wins over plugin defaults)
        merged_memory: dict[str, Any] | None = None
        merged_rag: dict[str, Any] | None = None
        for pkg in active_plugins:
            if pkg.memory is not None:
                if merged_memory is not None and not (pkg.override or pkg.plugin_id == "@self"):
                    report.error("E_FACET_CONFLICT", f"{prefix}memory", "multiple plugins supply memory; use explicit override or component selection")
                merged_memory = dict(pkg.memory)
                platform_roots["memory"] = pkg.root_dir
            if pkg.rag is not None:
                if merged_rag is not None and not (pkg.override or pkg.plugin_id == "@self"):
                    report.error("E_FACET_CONFLICT", f"{prefix}rag", "multiple plugins supply rag; use explicit override or component selection")
                merged_rag = dict(pkg.rag)
                platform_roots["rag"] = pkg.root_dir

        if isinstance(merged_rag, dict):
            seen_sources: set[str] = set()
            for idx, src in enumerate(merged_rag.get("sources") or []):
                sname = src.get("name")
                if sname in seen_sources:
                    report.error("E_DUPLICATE_RAG_SOURCE", f"{prefix}rag.sources[{idx}]", f"duplicate rag source {sname!r}")
                seen_sources.add(sname)
                idx_uri = src.get("index", "")
                if isinstance(idx_uri, str) and idx_uri.startswith(("./", "../")) and root is not None:
                    resolve_contained_path(root, idx_uri, f"{prefix}rag.sources[{idx}].index", report)

        # Merge skills, MCP, tools, hooks, policies, vendor overlays
        skills_map: dict[str, SkillBundle] = {}
        mcp_raw_merged: dict[str, tuple[dict[str, Any], str]] = {}
        builtins_merged: dict[str, tuple[dict[str, Any], str]] = {}
        functions_merged: dict[str, FunctionToolPlan] = {}
        delegations_raw: list[tuple[Any, str]] = []
        hooks_merged: dict[str, list[dict[str, Any]]] = {}
        policies_compiled: list[CompiledPolicy] = []
        labels_merged: dict[str, dict[str, Any]] = {}
        ask_timeout = 86400
        mcp_enforcement = "auto"
        active_overlay: dict[str, Any] = {}
        guard_extensions: dict[str, Any] = {}

        for pkg in active_plugins:
            can_override = pkg.override or pkg.plugin_id == "@self"
            for sk in pkg.skills:
                if sk.name in skills_map and not can_override:
                    report.error(
                        "E_DUPLICATE_SKILL",
                        f"{prefix}skills[{sk.name!r}]",
                        f"duplicate skill {sk.name!r} contributed by {pkg.plugin_id!r} and {skills_map[sk.name].origin_plugin!r}",
                        remediations=("Set `override: true` on the later plugin mount if replacement is intentional.",),
                    )
                skills_map[sk.name] = sk

            for sname, scfg in pkg.mcp_servers.items():
                if sname in mcp_raw_merged and not can_override:
                    report.error("E_DUPLICATE_MCP", f"{prefix}mcp.{sname}", f"duplicate MCP server {sname!r}")
                mcp_raw_merged[sname] = (scfg, pkg.plugin_id)

            tblock = pkg.tools
            for b in tblock.get("builtins") or []:
                bobj = {"name": b} if isinstance(b, str) else dict(b)
                if bobj["name"] in builtins_merged and not can_override:
                    report.error("E_DUPLICATE_TOOL", f"{prefix}tools.builtins", f"duplicate builtin tool {bobj['name']!r}")
                builtins_merged[bobj["name"]] = (bobj, pkg.plugin_id)
            for fn in tblock.get("functions") or []:
                unimplemented_controls.extend(f"tools.{fn['name']}.{k}" for k in ("retry", "x-vendor") if k in fn)
                fname = fn["name"]
                if fname in functions_merged and not can_override:
                    report.error("E_DUPLICATE_TOOL", f"{prefix}tools.functions", f"duplicate function tool {fname!r}")
                functions_merged[fname] = FunctionToolPlan(
                    name=fname,
                    description=fn["description"],
                    runtime=fn.get("runtime", "server"),
                    parameters=fn["parameters"],
                    callable_ref=fn.get("callable"),
                    command=fn.get("command"),
                    args=tuple(fn.get("args") or ()),
                    url=fn.get("url"),
                    timeout=fn.get("timeout"),
                    origin_plugin=pkg.plugin_id,
                    source_root=pkg.root_dir,
                )
            for d in tblock.get("agents") or []:
                delegations_raw.append((d, pkg.plugin_id))

            for ev_name, groups in pkg.hooks.items():
                hooks_merged.setdefault(ev_name, []).extend(groups if isinstance(groups, list) else [])

            if isinstance(pkg.guardrails, dict):
                if "filters" in pkg.guardrails:
                    filters = guard_extensions.setdefault("filters", [])
                    package_keys = set()
                    def filter_key(item):
                        return ("name", item["name"]) if "name" in item else ("ref", item["ref"], item["stage_scope"])
                    for item in pkg.guardrails["filters"]:
                        key = filter_key(item)
                        if key in package_keys:
                            report.error("E_DUPLICATE_DECLARATION", prefix + "guardrails.filters", "a package cannot declare a filter/stage twice")
                            continue
                        package_keys.add(key)
                        existing = next((i for i, old in enumerate(filters) if filter_key(old) == key), None)
                        if existing is None:
                            filters.append(copy.deepcopy(item))
                        elif can_override:
                            filters[existing] = copy.deepcopy(item)
                        else:
                            report.error("E_PLATFORM_FACET_COLLISION", prefix + "guardrails.filters", "duplicate filter/stage requires explicit override")
                    platform_roots["guardrails.filters"] = pkg.root_dir
                for key in ("filter_policy", "policy"):
                    if key in pkg.guardrails:
                        if key in guard_extensions and not can_override:
                            report.error("E_PLATFORM_FACET_COLLISION", f"{prefix}guardrails.{key}", "multiple plugin policies require explicit override")
                        guard_extensions[key] = copy.deepcopy(pkg.guardrails[key])
                        platform_roots["guardrails." + key] = pkg.root_dir
                if "ask_timeout" in pkg.guardrails:
                    ask_timeout = int(pkg.guardrails["ask_timeout"])
                if "mcp_enforcement" in pkg.guardrails:
                    mcp_enforcement = str(pkg.guardrails["mcp_enforcement"])
                for lk, lv in (pkg.guardrails.get("labels") or {}).items():
                    labels_merged[lk] = dict(lv)
                for pol in pkg.guardrails.get("policies") or []:
                    unimplemented_controls.extend(f"guardrails.{pol['name']}.{k}" for k in ("timeout", "ask_timeout", "config") if k in pol)
                    enf = dict(pol.get("enforce") or {})
                    cond_norm: dict[str, list[str]] = {}
                    for ck, cv in (pol.get("condition") or {}).items():
                        cond_norm[ck] = [cv] if isinstance(cv, str) else list(cv)
                    fn_field = pol.get("function")
                    fn_path = fn_field if isinstance(fn_field, str) else (fn_field.get("path") if isinstance(fn_field, dict) else None)
                    fn_args = fn_field.get("arguments", {}) if isinstance(fn_field, dict) else {}
                    policies_compiled.append(
                        CompiledPolicy(
                            name=pol["name"],
                            policy_type=pol["type"],
                            triggers=tuple(pol.get("on") or ()),
                            condition=cond_norm,
                            cel_expr=(pol.get("check") or {}).get("expr"),
                            function_path=fn_path,
                            function_args=dict(fn_args or {}),
                            prompt_rubric=pol.get("prompt"),
                            model_ref=pol.get("model"),
                            enforce_action=enf.get("action", "deny"),
                            enforce_reason=enf.get("reason", ""),
                            enforce_params=dict(enf.get("params") or {}),
                            set_labels=tuple(pol.get("set_labels") or ()),
                            origin_plugin=pkg.plugin_id,
                        )
                    )

            if adapter_id in pkg.vendor_overlays:
                active_overlay.update(pkg.vendor_overlays[adapter_id])

        # Check tool collisions across memory/rag/builtins/functions/delegations
        seen_tools: dict[str, str] = {}
        if merged_memory and merged_memory.get("mount", "hybrid") in ("agentic", "hybrid"):
            for mt in _MEMORY_MCP_TOOLS:
                seen_tools[mt] = "memory(agentic)"
        if merged_rag and merged_rag.get("mount", "agentic") in ("agentic", "hybrid"):
            for rt in _RAG_MCP_TOOLS:
                seen_tools[rt] = "rag(agentic)"

        for bname in builtins_merged:
            if bname in seen_tools:
                report.error("E_TOOL_COLLISION", f"{prefix}tools.builtins", f"tool {bname!r} collides with {seen_tools[bname]}")
            seen_tools[bname] = "tools.builtins"

        for fname, fplan in functions_merged.items():
            if fname in seen_tools:
                report.error("E_TOOL_COLLISION", f"{prefix}tools.functions", f"tool {fname!r} collides with {seen_tools[fname]}")
            seen_tools[fname] = "tools.functions"
            if fplan.callable_ref and fplan.callable_ref.startswith(("./", "../")) and fplan.source_root is not None:
                fpart = fplan.callable_ref.split(":", 1)[0]
                tfile = resolve_contained_path(fplan.source_root, fpart, f"{prefix}tools.functions[{fname!r}].callable", report)
                if tfile is not None and not tfile.is_file():
                    report.error("E_CALLABLE_NOT_FOUND", f"{prefix}tools.functions[{fname!r}].callable", f"callable file not found: {fpart!r}")

        delegation_plans: list[SubAgentDelegationPlan] = []
        seen_deleg: set[str] = set()
        for idx, (d_entry, _origin) in enumerate(delegations_raw):
            dobj = {"name": d_entry} if isinstance(d_entry, str) else dict(d_entry)
            aname = dobj["name"]
            dloc = f"{prefix}tools.agents[{idx}]"
            if aname not in sub_agents_by_name:
                report.error("E_UNRESOLVED_SUBAGENT", dloc, f"references sub-agent {aname!r} not declared in `agents`")
                continue
            if aname in seen_deleg:
                report.error("E_DUPLICATE_DELEGATION", dloc, f"duplicate delegation entry for {aname!r}")
                continue
            seen_deleg.add(aname)
            if aname in seen_tools:
                report.error("E_TOOL_COLLISION", dloc, f"sub-agent tool {aname!r} collides with {seen_tools[aname]}")
            seen_tools[aname] = "tools.agents"

            child_plan = sub_agents_by_name[aname]
            iso = dobj.get("isolation", "shared")
            # Compiler Auto-Optimization: Native Projection when same harness & no independent platform-bridged state
            can_project_natively = (
                caps is not None
                and caps.supports_native_subagents
                and child_plan.adapter_id == adapter_id
                and iso == "shared"
                and not child_plan.requires_runtime_bridge
                and child_plan.sandbox.get("type", "none") == "none"
            )
            delegation_plans.append(
                SubAgentDelegationPlan(
                    name=aname,
                    mode=dobj.get("mode", "sync"),
                    isolation=iso,
                    pass_history=bool(dobj.get("pass_history", False)),
                    strategy="native_projection" if can_project_natively else "runtime_bridge",
                    plan=child_plan,
                )
            )

        # ── Pass 4: MCP Placeholders, Anti-Bypass Routing & Capability Gate ──
        has_tool_guardrail = any(
            any(t.startswith(("tool_call", "tool_result")) for t in p.triggers) for p in policies_compiled
        )
        has_ask_guardrail = any(p.enforce_action == "ask" for p in policies_compiled)

        mcp_plans: list[McpServerPlan] = []
        for sname, (srv, origin_plugin) in mcp_raw_merged.items():
            mloc = f"{prefix}mcp.{sname}"
            self._check_mcp_placeholders(sname, srv, mloc, report)
            transport = str(srv.get("type", "stdio"))
            if caps is not None and transport not in caps.mcp_transports:
                report.error(
                    "E_CAPABILITY_UNSUPPORTED",
                    mloc,
                    f"MCP server {sname!r} uses transport {transport!r}, which harness {adapter_id!r} does not support",
                    expected=f"transport in {list(caps.mcp_transports)}",
                    actual=transport,
                    impact=f"MCP server `{sname}` cannot connect on `{adapter_id}`.",
                    remediations=("Switch the MCP server to `stdio` or `streamable-http`.",),
                    provenance=(origin_plugin,) if origin_plugin != "@self" else (),
                )
            ext = dict((srv.get("extensions") or {}).get("dev.agent-spec") or {})
            proxy_mode = ext.get("proxy_mode", "auto")
            needs_proxy = mcp_enforcement == "gateway" or (
                has_tool_guardrail and caps is not None and not caps.supports_native_mcp_hooks
            )
            if needs_proxy and proxy_mode == "direct":
                report.error(
                    "E_MCP_GUARDRAIL_BYPASS",
                    mloc,
                    f"`proxy_mode: direct` on harness {adapter_id!r} (which lacks native MCP hooks) would bypass `guardrails` tool policies",
                    expected="proxy_mode: auto | gateway",
                    actual="proxy_mode: direct",
                    impact="External MCP calls would execute without GuardrailEngine inspection.",
                    remediations=("Remove `proxy_mode: direct` so HarnessBridge proxies calls through GuardrailEngine.",),
                )
            allowed = tuple(ext["allowed_tools"]) if isinstance(ext.get("allowed_tools"), list) else None
            mcp_plans.append(
                McpServerPlan(
                    name=sname,
                    transport=transport,
                    config=srv,
                    allowed_tools=allowed,
                    via_gateway=bool(needs_proxy and proxy_mode != "direct"),
                    origin_plugin=origin_plugin,
                )
            )

        # Model pool, workflow, guardrails & capability checks
        default_model = dict(spec["model"]) if isinstance(spec.get("model"), dict) else None
        model_pool: dict[str, dict[str, Any]] = {}
        if default_model is not None:
            model_pool["default"] = default_model
        for mk, mv in (spec.get("models") or {}).items():
            if mk == "default":
                if default_model is None:
                    default_model = dict(mv)
                elif dict(mv) != default_model:
                    report.error("E_MODEL_DEFAULT_CONFLICT", f"{prefix}models.default", "model and models.default must describe the same model")
            model_pool[mk] = dict(mv)
        if default_model is not None:
            model_pool["default"] = default_model

        default_model, model_pool = normalize_models(default_model, model_pool, report, prefix, self._model_capabilities)

        self._validate_models_and_capabilities(
            default_model, model_pool, policies_compiled, labels_merged, has_ask_guardrail, adapter_id, caps, prefix, report
        )
        for index, fallback in enumerate((default_model or {}).get("routing", {}).get("fallback", [])):
            reference = fallback["model"]
            candidate = model_pool.get(reference, {"name": reference})
            self._validate_models_and_capabilities(candidate, model_pool, [], {}, False, adapter_id, caps,
                                                  f"{prefix}model.routing.fallback[{index}].", report)

        workflow = dict(spec["workflow"]) if isinstance(spec.get("workflow"), dict) else None
        if workflow is not None:
            self._validate_workflow(workflow, set(model_pool), seen_tools, set(sub_agents_by_name), prefix, report)

        sandbox = dict(spec.get("sandbox") or {"type": "none"})
        self._validate_sandbox(sandbox, prefix, report)

        eval_spec = self._validate_eval(spec.get("eval"), platform_roots.get("eval", root), set(model_pool), prefix, report)
        if eval_spec is not None and not report.errors:
            def check_variant(config, index):
                variant = deep_merge({k: v for k, v in authored_spec.items() if k != "eval"}, config)
                # A plugin may itself contribute eval; experiments do not recursively evaluate experiments.
                self._compile_dict(variant, root=root, prefix=f"{prefix}eval.experiments.variants[{index}].", harness_override=harness_override,
                                   inherited_harness=inherited_harness, host_probes=host_probes, report=report, validate_variants=False)
            validate_eval(eval_spec, set(model_pool), prefix, report, check_variant if validate_variants else None)
        telemetry = validate_platform(spec, default_model, merged_memory, merged_rag, guard_extensions, platform_roots, root, prefix, report)
        references, permissions, eval_permissions, reference_controls = validate_references(
            spec, merged_memory, merged_rag, guard_extensions, eval_spec, platform_roots, root, prefix,
            self._component_catalog, report,
            lambda value, uri, path: validate_json_schema(value, uri, self._raw_schemas, self._reg, path, report, redact_values=True),
        )
        unimplemented_controls.extend(reference_controls)
        trajectory = telemetry.get("trajectory", spec.get("trajectory", {"format": "ATIF", "schema_version": "ATIF-v1.8", "sink": "jsonl"}))

        # Validate companion on-disk Agent Plugins 1.1.0 files if present
        if root is not None:
            if (root / "plugin.json").is_file():
                pj_doc = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
                validate_json_schema(pj_doc, PLUGIN_SCHEMA_URI, self._raw_schemas, self._reg, f"{prefix}plugin.json", report)
            if (root / "mcp.json").is_file():
                mj_doc = json.loads((root / "mcp.json").read_text(encoding="utf-8"))
                validate_json_schema(mj_doc, MCP_SCHEMA_URI, self._raw_schemas, self._reg, f"{prefix}mcp.json", report)

        exports = dict(spec.get("exports") or {})
        if exports:
            if not any(value for value in exports.values()):
                report.error("E_COMPONENT_NOT_FOUND", f"{prefix}exports", "export declaration must select at least one capability")
            check_selection(exports, {"skills": set(skills_map), "mcp": set(mcp_raw_merged),
                "tools": set(functions_merged) | set(builtins_merged) | {d.name for d in delegation_plans},
                "hooks": set(hooks_merged), "agents": set(sub_agents_by_name),
                "memory": merged_memory is not None, "rag": merged_rag is not None,
                "guardrails": bool(policies_compiled or labels_merged or guard_extensions),
                **{k: k in spec for k in PLATFORM_FACETS}}, f"{prefix}exports", report)
            if policies_compiled or labels_merged or guard_extensions:
                exports["guardrails"] = True
        for idx, pattern in enumerate(trajectory.get("redact") or []):
            try:
                re.compile(pattern)
            except re.error:
                report.error("E_REDACTION_PATTERN", f"{prefix}trajectory.redact[{idx}]", "invalid regular expression")

        return AgentPlan(
            spec_version=str(spec.get("spec_version", SPEC_VERSION)),
            name=str(spec["name"]),
            version=str(spec.get("version", "0.1.0")),
            description=str(spec.get("description", "")),
            root_dir=root,
            adapter_id=adapter_id,
            hermetic=bool(harness_block.get("hermetic", True)),
            plugin_only=plugin_only,
            stateless=bool(harness_block.get("stateless", False)),
            timeout=int(harness_block.get("timeout", 3600)),
            max_iterations=int(harness_block.get("max_iterations", 1000)),
            retry=dict(harness_block.get("retry") or {}),
            compaction=dict(harness_block.get("compaction") or {"trigger_threshold": 0.8, "recent_window": 5}),
            harness_config=dict(harness_block.get("config") or {}),
            default_model=default_model,
            model_pool=model_pool,
            instructions=resolved_instructions,
            skills=tuple(skills_map.values()),
            mcp_servers=tuple(mcp_plans),
            builtins=tuple(v[0] for v in builtins_merged.values()),
            functions=tuple(functions_merged.values()),
            delegations=tuple(delegation_plans),
            sub_agents=sub_agents_by_name,
            hooks_events=hooks_merged,
            memory=merged_memory,
            rag=merged_rag,
            ask_timeout=ask_timeout,
            labels=labels_merged,
            policies=tuple(policies_compiled),
            sandbox=sandbox,
            trajectory=copy.deepcopy(trajectory),
            workflow=workflow,
            eval_spec=eval_spec,
            active_vendor_overlay=active_overlay,
            applied_plugins=tuple(p.plugin_id for p in active_plugins if p.plugin_id != "@self"),
            trace_fidelity=caps.trace_fidelity if caps else "bridged_events",
            degradation_warnings=tuple(degradation_warnings),
            exports=exports,
            runtime=copy.deepcopy(spec.get("runtime", {})), context=copy.deepcopy(spec.get("context", {})),
            telemetry=telemetry, identity=copy.deepcopy(spec.get("identity", {})),
            guardrail_extensions=guard_extensions,
            platform_origins={k: str(v.resolve()) if v else None for k, v in platform_roots.items()},
            reference_requirements=references, permission_requirements=permissions,
            evaluation_permission_requirements=eval_permissions,
            deferred_features=tuple(
                [f"harness.{k}" for k in ("max_iterations", "compaction", "retry", "config") if k in harness_block]
                + [f"model.{k}" for k in (default_model or {}) if k != "name"
                   and not (k == "reasoning_effort" and adapter_id == "codex")
                   and not (k == "modelParams" and (not default_model[k] or (adapter_id == "codex" and set(default_model[k]) <= {"reasoning_effort"})))]
                + unimplemented_controls
            ),
        )

    def _build_self_overlay(
        self, spec: dict[str, Any], root: Path | None, prefix: str, report: DiagnosticReport
    ) -> LoadedPluginPackage:
        skills: list[SkillBundle] = []
        for idx, s in enumerate(spec.get("skills") or []):
            sloc = f"{prefix}skills[{idx}]"
            bundle, raw_sk = parse_skill_dir_or_inline(s, root, sloc, "@self", report)
            if raw_sk is not None:
                validate_json_schema(raw_sk, SKILL_SCHEMA_URI, self._raw_schemas, self._reg, sloc, report)
            if bundle is not None:
                skills.append(bundle)
        hooks_obj = _load_hooks_field(spec.get("hooks"), root) if "hooks" in spec else {}
        return LoadedPluginPackage(
            platform_facets={k: copy.deepcopy(spec[k]) for k in PLATFORM_FACETS if k in spec},
            plugin_id="@self",
            kind="self",
            version=spec.get("version"),
            root_dir=root,
            skills=tuple(skills),
            mcp_servers=dict(spec.get("mcp") or {}),
            tools=dict(spec.get("tools") or {}),
            hooks=hooks_obj,
            memory=spec.get("memory"),
            rag=spec.get("rag"),
            guardrails=spec.get("guardrails"),
            agents=tuple(spec.get("agents") or ()),
            vendor_overlays=dict(spec.get("x-harness") or {}),
            override=True,
        )

    def _check_plugin_harness_match(
        self,
        pkg: LoadedPluginPackage,
        adapter_id: str,
        caps: HarnessCapabilities | None,
        host_probes: dict[str, HostReadiness] | None,
        location: str,
        report: DiagnosticReport,
        degradation_warnings: list[str],
    ) -> bool:
        allowed_harnesses = {canonicalize_adapter(k): v for k, v in pkg.compatibility_harnesses.items()}

        # 1. Whole-plugin target harness mismatch (e.g. Native Pi / Claude-only plugin on Codex)
        if allowed_harnesses and adapter_id not in allowed_harnesses:
            exp = f"harness in {sorted(allowed_harnesses.keys())}"
            act = f"harness.adapter = {adapter_id!r}"
            impact = f"Plugin `{pkg.plugin_id}` cannot load its native capabilities on `{adapter_id}`."
            rems = (
                f"Switch `harness.adapter` to `{sorted(allowed_harnesses.keys())[0]}` in agent.yaml.",
                "Replace with a portable open MCP/Skill plugin if cross-harness execution is required.",
                "Set `on_mismatch: warn_skip` or `skip` on this plugin entry if it is optional.",
            )
            if pkg.on_mismatch == "skip":
                report.info("I_PLUGIN_SKIPPED", location, f"skipped harness-specific plugin {pkg.plugin_id!r} on {adapter_id!r} (`on_mismatch: skip`)")
                return False
            if pkg.on_mismatch == "warn_skip":
                report.warn("W_PLUGIN_SKIPPED", location, f"skipped mismatched plugin {pkg.plugin_id!r} on {adapter_id!r}", expected=exp, actual=act, impact=impact)
                degradation_warnings.append(f"skipped plugin {pkg.plugin_id} on {adapter_id}")
                return False
            report.error(
                "E_PLUGIN_HARNESS_MISMATCH",
                location,
                f"plugin {pkg.plugin_id!r} is incompatible with harness {adapter_id!r}",
                expected=exp,
                actual=act,
                impact=impact,
                remediations=rems,
                provenance=(pkg.plugin_id,),
            )
            return False

        # 2. Host-installed Harness SemVer check (when `host_probes` supplied by `doctor` / `run`)
        if adapter_id in allowed_harnesses and host_probes and adapter_id in host_probes:
            req_range = allowed_harnesses[adapter_id]
            probe = host_probes[adapter_id]
            if req_range != "*" and probe.detected_version and not satisfies_semver(probe.detected_version, req_range):
                report.error(
                    "E_HARNESS_VERSION_TOO_LOW",
                    location,
                    f"host `{adapter_id}` version does not satisfy plugin {pkg.plugin_id!r}",
                    expected=f"{adapter_id} {req_range}",
                    actual=f"{adapter_id} {probe.detected_version} ({probe.binary_path or 'detected'})",
                    impact=f"Plugin `{pkg.plugin_id}` relies on harness features unavailable in `{probe.detected_version}`.",
                    remediations=(
                        f"Upgrade host `{probe.binary_name}` CLI to satisfy `{req_range}`.",
                        f"Or pin an older version of `{pkg.plugin_id}` compatible with `{probe.detected_version}`.",
                    ),
                    provenance=(pkg.plugin_id,),
                )
                return False

        # 3. Required capability gates on plugin
        if caps is not None:
            for req_cap in pkg.required_capabilities:
                supported = (
                    (req_cap == "mcp_stdio" and "stdio" in caps.mcp_transports)
                    or (req_cap == "mcp_http" and "streamable-http" in caps.mcp_transports)
                    or (req_cap == "mcp_sse" and "sse" in caps.mcp_transports)
                    or (req_cap == "ask_elicitation" and caps.supports_ask_elicitation)
                    or (req_cap == "llm_phase_hooks" and caps.supports_llm_phase_hooks)
                    or (req_cap == "native_sandbox" and caps.supports_native_sandbox)
                )
                if not supported:
                    report.error(
                        "E_CAPABILITY_UNSUPPORTED",
                        location,
                        f"plugin {pkg.plugin_id!r} requires capability {req_cap!r} unsupported by harness {adapter_id!r}",
                        expected=f"harness supporting `{req_cap}`",
                        actual=f"{adapter_id} lacks `{req_cap}`",
                        provenance=(pkg.plugin_id,),
                    )
                    return False

        # 4. Hybrid plugin vendor overlays (`x-harness`): check foreign overlays for `required` vs `enhancing`
        for target_h, ov in pkg.vendor_overlays.items():
            canon_h = canonicalize_adapter(target_h)
            if canon_h == adapter_id:
                continue
            ov_keys = [k for k in ov.keys() if k != "required"]
            if ov.get("required", False):
                if pkg.on_mismatch == "skip":
                    report.info("I_PLUGIN_SKIPPED", location, f"skipped {pkg.plugin_id!r} requiring {canon_h!r} native code")
                    return False
                report.error(
                    "E_PLUGIN_NATIVE_CODE_MISMATCH",
                    location,
                    f"plugin {pkg.plugin_id!r} contains mandatory `{canon_h}` native facet {ov_keys} that cannot run on `{adapter_id}`",
                    expected=f"harness.adapter = {canon_h!r}",
                    actual=f"harness.adapter = {adapter_id!r}",
                    impact=f"Executable/mandatory native facet {ov_keys} cannot be loaded.",
                    remediations=(
                        f"Switch `harness.adapter` to `{canon_h}`.",
                        "Set `on_mismatch: skip` if this plugin is only needed on its native harness.",
                    ),
                    provenance=(pkg.plugin_id,),
                )
                return False
            if pkg.on_partial_match == "error":
                report.error(
                    "E_PLUGIN_FACET_DEGRADED",
                    location,
                    f"optional `{canon_h}` facet {ov_keys} in plugin {pkg.plugin_id!r} is unsupported on `{adapter_id}` (`on_partial_match: error`)",
                    provenance=(pkg.plugin_id,),
                )
                return False
            if pkg.on_partial_match == "warn_degrade" and ov_keys:
                msg = f"optional `{canon_h}` facet {ov_keys} in plugin {pkg.plugin_id!r} skipped on `{adapter_id}`"
                degradation_warnings.append(msg)
                report.warn(
                    "W_PLUGIN_FACET_DEGRADED",
                    location,
                    msg,
                    expected=f"optional `{canon_h}` enhancement {ov_keys}",
                    actual=f"core portable facets mounted on `{adapter_id}`; `{canon_h}` enhancement skipped",
                    remediations=("Set `on_partial_match: silence` to acknowledge, or `--strict` in CI to forbid degradation.",),
                    provenance=(pkg.plugin_id,),
                )

        return True

    def _check_mcp_placeholders(self, sname: str, srv: dict[str, Any], loc: str, report: DiagnosticReport) -> None:
        for forbidden in ("command", "url"):
            val = srv.get(forbidden)
            if isinstance(val, str) and _PLUGIN_PLACEHOLDER_RE.search(val):
                report.error("E_MCP_PLACEHOLDER", f"{loc}.{forbidden}", f"${{PLUGIN_ROOT}}/${{PLUGIN_DATA}} expansion is forbidden in {forbidden!r}")
        headers = srv.get("headers")
        if isinstance(headers, dict):
            for hk, hv in headers.items():
                if _PLUGIN_PLACEHOLDER_RE.search(str(hk)) or (isinstance(hv, str) and _PLUGIN_PLACEHOLDER_RE.search(hv)):
                    report.error("E_MCP_PLACEHOLDER", f"{loc}.headers.{hk}", "${PLUGIN_ROOT}/${PLUGIN_DATA} expansion is forbidden in HTTP headers")

    def _validate_models_and_capabilities(
        self,
        default_model: dict[str, Any] | None,
        model_pool: dict[str, dict[str, Any]],
        policies: list[CompiledPolicy],
        labels: dict[str, dict[str, Any]],
        has_ask_guardrail: bool,
        adapter_id: str,
        caps: HarnessCapabilities | None,
        prefix: str,
        report: DiagnosticReport,
    ) -> None:
        if default_model is not None and caps is not None:
            mname = str(default_model.get("name", ""))
            if caps.model_prefixes is not None and "/" in mname and not mname.startswith(caps.model_prefixes):
                report.error(
                    "E_MODEL_HARNESS_MISMATCH",
                    f"{prefix}model.name",
                    f"model {mname!r} is incompatible with harness {adapter_id!r}",
                    expected=f"model prefix in {list(caps.model_prefixes)}",
                    actual=mname,
                    remediations=(f"Choose a compatible model or switch `harness.adapter` to `pi` / `deepseek-harness` / `omnigent`.",),
                )
            if not caps.supports_custom_gateway:
                conn = default_model.get("connection") or {}
                auth = default_model.get("auth") or {}
                if "base_url" in conn or auth.get("type") in ("databricks", "provider"):
                    report.error(
                        "E_VENDOR_GATEWAY_LOCKED",
                        f"{prefix}model",
                        f"harness {adapter_id!r} is locked to its vendor backend and rejects custom gateway/base_url routing",
                    )

        if has_ask_guardrail and caps is not None and not caps.supports_ask_elicitation:
            report.error("E_CAPABILITY_UNSUPPORTED", f"{prefix}guardrails", f"harness {adapter_id!r} does not support interactive `ask` elicitation")

        for lkey, ldef in labels.items():
            if ldef.get("initial") is not None and isinstance(ldef.get("values"), list):
                if ldef["initial"] not in ldef["values"]:
                    report.error("E_LABEL_INITIAL", f"{prefix}guardrails.labels.{lkey}.initial", f"initial {ldef['initial']!r} not in {ldef['values']!r}")

        for idx, pol in enumerate(policies):
            ploc = f"{prefix}guardrails.policies[{idx}]"
            if pol.model_ref and "/" not in pol.model_ref and pol.model_ref not in model_pool:
                report.error("E_UNRESOLVED_MODEL", f"{ploc}.model", f"unresolved model key {pol.model_ref!r}")
            if caps is not None and not caps.supports_llm_phase_hooks:
                for trig in pol.triggers:
                    if trig in ("llm_request", "llm_response"):
                        report.warn(
                            "W_UNHOOKABLE_PHASE",
                            f"{ploc}.on",
                            f"phase {trig!r} cannot be intercepted inside closed harness {adapter_id!r}",
                            expected="request | tool_call | tool_result | response",
                            actual=trig,
                        )
            if labels:
                for sl in pol.set_labels:
                    if sl not in labels:
                        report.error("E_UNDECLARED_LABEL", f"{ploc}.set_labels", f"label {sl!r} not declared in `guardrails.labels`")
                for ck, cvals in pol.condition.items():
                    if ck not in labels:
                        report.error("E_UNDECLARED_LABEL", f"{ploc}.condition.{ck}", f"label {ck!r} not declared in `guardrails.labels`")
                    elif isinstance(labels[ck].get("values"), list):
                        for v in cvals:
                            if v not in labels[ck]["values"]:
                                report.error("E_LABEL_VALUE", f"{ploc}.condition.{ck}", f"value {v!r} not in {labels[ck]['values']!r}")

    def _validate_workflow(
        self,
        workflow: dict[str, Any],
        valid_models: set[str],
        seen_tools: dict[str, str],
        declared_agents: set[str],
        prefix: str,
        report: DiagnosticReport,
    ) -> None:
        llm_ref = workflow.get("llm_name")
        if isinstance(llm_ref, str) and "/" not in llm_ref and llm_ref not in valid_models:
            report.error("E_UNRESOLVED_MODEL", f"{prefix}workflow.llm_name", f"unresolved model key {llm_ref!r}")
        steps = [s for s in (workflow.get("steps") or []) if isinstance(s, dict)]
        step_ids: set[str] = set()
        shared_parallel = 0
        for idx, st in enumerate(steps):
            sloc = f"{prefix}workflow.steps[{idx}]"
            sid = st["id"]
            if sid in step_ids:
                report.error("E_DUPLICATE_STEP", f"{sloc}.id", f"duplicate step id {sid!r}")
            step_ids.add(sid)
            has_agent = isinstance(st.get("agent"), str)
            has_tool = isinstance(st.get("tool"), str)
            if has_agent == has_tool:
                report.error("E_WORKFLOW_STEP_BINDING", sloc, "workflow step must bind exactly one of `agent` or `tool`")
            if has_agent and st["agent"] not in declared_agents:
                report.error("E_UNRESOLVED_SUBAGENT", f"{sloc}.agent", f"undeclared sub-agent {st['agent']!r}")
            if has_tool and st["tool"] not in seen_tools:
                report.error("E_UNRESOLVED_TOOL", f"{sloc}.tool", f"undeclared tool {st['tool']!r}")
            if has_agent and not st.get("depends_on") and st.get("isolation", "shared") == "shared":
                shared_parallel += 1

        if workflow.get("_type") == "fanout" and shared_parallel >= 2:
            report.warn(
                "W_FANOUT_SHARED_WORKSPACE",
                f"{prefix}workflow.steps",
                "parallel fanout agent steps share workspace (`isolation: shared`); use `worktree` or `cow_sandbox` to prevent concurrent write races",
            )
        for idx, st in enumerate(steps):
            for dep in st.get("depends_on") or []:
                if dep not in step_ids:
                    report.error("E_UNKNOWN_STEP_DEP", f"{prefix}workflow.steps[{idx}].depends_on", f"unknown step id {dep!r}")
        cyc = _detect_dag_cycle(steps)
        if cyc:
            report.error("E_WORKFLOW_CYCLE", f"{prefix}workflow.steps", f"dependency cycle detected: {' -> '.join(cyc)}")

    def _validate_sandbox(self, sandbox: dict[str, Any], prefix: str, report: DiagnosticReport) -> None:
        stype = sandbox.get("type", "auto" if sandbox.get("provider") or sandbox.get("template") else "none")
        if stype == "none":
            if sandbox.get("egress_rules"):
                report.error("E_INERT_SANDBOX", f"{prefix}sandbox.egress_rules", "egress_rules cannot be enforced when sandbox.type is 'none'")
            if sandbox.get("credential_proxy"):
                report.error("E_INERT_SANDBOX", f"{prefix}sandbox.credential_proxy", "credential_proxy requires an isolating sandbox backend, not 'none'")
        if stype == "container" and not (sandbox.get("container_image") or sandbox.get("template")):
            report.error("E_CONTAINER_IMAGE_REQUIRED", f"{prefix}sandbox.container_image", "container_image is required when sandbox.type is 'container'")

    def _validate_eval(
        self, eval_entry: Any, root: Path | None, valid_models: set[str], prefix: str, report: DiagnosticReport
    ) -> dict[str, Any] | None:
        if eval_entry is None:
            return None
        eloc = f"{prefix}eval"
        eval_root = root
        eval_dict: dict[str, Any] | None = None
        if isinstance(eval_entry, str):
            if root is None:
                report.error("E_EVAL_PATH", eloc, f"cannot resolve eval suite {eval_entry!r} without on-disk root")
                return None
            spath = resolve_contained_path(root, eval_entry, eloc, report)
            if spath is None:
                return None
            if not spath.is_file():
                report.error("E_EVAL_NOT_FOUND", eloc, f"eval suite file not found: {eval_entry!r}")
                return None
            eval_dict = load_yaml(spath.read_text(encoding="utf-8"))
            eval_root = spath.parent
            validate_json_schema(
                eval_dict,
                ROOT_SCHEMA_URI,
                self._raw_schemas,
                self._reg,
                eloc,
                report,
                subschema={"$ref": f"{ROOT_SCHEMA_URI}#/$defs/EvalSpec"},
            )
            if report.errors:
                return None
        elif isinstance(eval_entry, dict):
            eval_dict = dict(eval_entry)
        if not isinstance(eval_dict, dict):
            return None
        drel = eval_dict.get("dataset")
        if isinstance(drel, str) and eval_root is not None:
            dpath = resolve_contained_path(eval_root, drel, f"{eloc}.dataset", report)
            if dpath is not None and not dpath.is_file():
                report.error("E_EVAL_DATASET_NOT_FOUND", f"{eloc}.dataset", f"evaluation dataset not found: {drel!r}")
        seen_ev: set[str] = set()
        assignment_file = eval_dict.get("experiments", {}).get("assignment", {}).get("assignment_file")
        if assignment_file:
            if eval_root is None:
                report.error("E_EXPERIMENT_ASSIGNMENT_FILE", eloc, "fixed assignment requires an owning directory")
            else:
                assignment_path = resolve_contained_path(eval_root, assignment_file, eloc + ".experiments.assignment", report)
                if assignment_path is not None and not assignment_path.is_file():
                    report.error("E_EXPERIMENT_ASSIGNMENT_FILE", eloc, "assignment file does not exist")
        for idx, ev in enumerate(eval_dict.get("evaluators") or []):
            if not isinstance(ev, dict):
                continue
            ev_loc = f"{eloc}.evaluators[{idx}]"
            en = ev.get("name", "")
            if en in seen_ev:
                report.error("E_DUPLICATE_EVALUATOR", f"{ev_loc}.name", f"duplicate evaluator {en!r}")
            seen_ev.add(en)
            et = ev.get("type")
            if et == "llm_rubric" and not ev.get("rubric"):
                report.error("E_EVAL_CONFIG", ev_loc, "evaluator type='llm_rubric' requires `rubric`")
            elif et == "script" and not ev.get("script"):
                report.error("E_EVAL_CONFIG", ev_loc, "evaluator type='script' requires `script`")
            elif et == "custom" and not ev.get("callable"):
                report.error("E_EVAL_CONFIG", ev_loc, "evaluator type='custom' requires `callable`")
            em = ev.get("model")
            if isinstance(em, str) and "/" not in em and em not in valid_models:
                report.error("E_UNRESOLVED_MODEL", f"{ev_loc}.model", f"unresolved judge model key {em!r}")
        return eval_dict
