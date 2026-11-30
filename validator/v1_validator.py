#!/usr/bin/env python3
"""Composable Agent Spec validator + static compiler check.

Validates an `agent.yaml` bundle (and its referenced artifacts: `AGENTS.md`,
`SKILL.md` frontmatter, `plugin.json`, `mcp.json`, `eval` datasets/suites, and
nested `agents/`) in three deterministic passes:

  1. SCHEMA pass     -- structural conformance of every block against Draft 2020-12
                        JSON Schemas in `schema/`.
  2. COMPILE pass    -- cross-block references, path containment, sub-agent isolation,
                        tool/skill/memory/rag collision checks, cross-harness workflow
                        DAG & isolation checks, eval dataset/judge validation, and
                        sandbox enforcement invariants.
  3. CAPABILITY pass -- static compatibility between spec requirements (model family,
                        custom gateway/auth lock-in, hookable guardrail phases, MCP
                        proxy fallback) and the declared `harness.adapter` profile.

Exit codes: 0 = valid, 1 = validation error(s), 2 = unrecoverable load error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore
except ImportError:
    sys.exit("Missing dependency: pyyaml. Install with: pip install pyyaml")

try:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012
except ImportError:
    sys.exit("Missing dependency: jsonschema/referencing. Install with: pip install jsonschema referencing")


SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schema" / "v1"
ROOT_SCHEMA_URI = "https://agent-spec.dev/schemas/agent-spec.schema.json"
SCHEMA_FILES = {
    ROOT_SCHEMA_URI: "agent-spec.schema.json",
    "https://agent-spec.dev/schemas/plugin.schema.json": "plugin.schema.json",
    "https://agent-spec.dev/schemas/skill.schema.json": "skill.schema.json",
    "https://agent-spec.dev/schemas/trajectory.schema.json": "trajectory.schema.json",
    "https://agent-spec.dev/schemas/mcp.schema.json": "mcp.schema.json",
    "https://agent-spec.dev/schemas/function-tool.schema.json": "function-tool.schema.json",
}

_PLUGIN_PLACEHOLDER_RE = re.compile(r"\$\{PLUGIN_(?:ROOT|DATA)\}")
_FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?\r?\n)---\r?\n?(.*)$", re.DOTALL)
_MEMORY_MCP_TOOLS = ("memory_recall", "memory_store", "memory_forget")
_RAG_MCP_TOOLS = ("knowledge_search", "knowledge_read")


class _Yaml12SafeLoader(yaml.SafeLoader):
    """YAML 1.2 boolean resolver: only true/false are booleans (never on/off/yes/no)."""


_Yaml12SafeLoader.yaml_implicit_resolvers = {
    key: [pair for pair in resolvers if pair[0] != "tag:yaml.org,2002:bool"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Yaml12SafeLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


def load_yaml_12(text_or_stream: Any) -> Any:
    return yaml.load(text_or_stream, Loader=_Yaml12SafeLoader)


@dataclass(frozen=True)
class HarnessProfile:
    """Static capability descriptor used during Pass 3 compatibility checks."""

    model_prefixes: tuple[str, ...] | None = None  # None = multi-vendor
    supports_custom_gateway: bool = True
    supports_llm_phase_hooks: bool = False
    supports_native_mcp_hooks: bool = True
    trace_fidelity: str = "bridged_events"  # full_whitebox | bridged_events | tui_observed


HARNESS_PROFILES: dict[str, HarnessProfile] = {
    "omnigent": HarnessProfile(
        model_prefixes=None,
        supports_custom_gateway=True,
        supports_llm_phase_hooks=True,
        supports_native_mcp_hooks=True,
        trace_fidelity="full_whitebox",
    ),
    "agents-sdk": HarnessProfile(
        model_prefixes=("openai/",),
        supports_custom_gateway=True,
        supports_llm_phase_hooks=True,
        supports_native_mcp_hooks=True,
        trace_fidelity="full_whitebox",
    ),
    "claude-sdk": HarnessProfile(
        model_prefixes=("anthropic/", "databricks/"),
        supports_custom_gateway=True,
        supports_llm_phase_hooks=False,
        supports_native_mcp_hooks=True,
        trace_fidelity="bridged_events",
    ),
    "claude-native": HarnessProfile(
        model_prefixes=("anthropic/", "databricks/"),
        supports_custom_gateway=True,
        supports_llm_phase_hooks=False,
        supports_native_mcp_hooks=True,
        trace_fidelity="tui_observed",
    ),
    "codex": HarnessProfile(
        model_prefixes=("openai/", "databricks/"),
        supports_custom_gateway=True,
        supports_llm_phase_hooks=False,
        supports_native_mcp_hooks=True,
        trace_fidelity="bridged_events",
    ),
    "codex-native": HarnessProfile(
        model_prefixes=("openai/", "databricks/"),
        supports_custom_gateway=True,
        supports_llm_phase_hooks=False,
        supports_native_mcp_hooks=True,
        trace_fidelity="tui_observed",
    ),
    "antigravity": HarnessProfile(
        model_prefixes=("google/", "gemini/", "vertex_ai/"),
        supports_custom_gateway=False,
        supports_llm_phase_hooks=False,
        supports_native_mcp_hooks=False,
        trace_fidelity="bridged_events",
    ),
    "antigravity-native": HarnessProfile(
        model_prefixes=("google/", "gemini/", "vertex_ai/"),
        supports_custom_gateway=True,
        supports_llm_phase_hooks=False,
        supports_native_mcp_hooks=False,
        trace_fidelity="tui_observed",
    ),
    "cursor": HarnessProfile(
        model_prefixes=None,
        supports_custom_gateway=False,
        supports_llm_phase_hooks=False,
        supports_native_mcp_hooks=True,
        trace_fidelity="bridged_events",
    ),
    "copilot": HarnessProfile(
        model_prefixes=None,
        supports_custom_gateway=False,
        supports_llm_phase_hooks=False,
        supports_native_mcp_hooks=False,
        trace_fidelity="bridged_events",
    ),
    "pi": HarnessProfile(
        model_prefixes=None,
        supports_custom_gateway=True,
        supports_llm_phase_hooks=False,
        supports_native_mcp_hooks=True,
        trace_fidelity="bridged_events",
    ),
}


@dataclass
class Finding:
    path: str
    message: str
    schema: str = ""
    severity: str = "error"  # "error" | "warning"


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)

    def add(self, path: str, message: str, schema: str = "", *, severity: str = "error") -> None:
        self.findings.append(Finding(path=path, message=message, schema=schema, severity=severity))

    def warn(self, path: str, message: str, schema: str = "") -> None:
        self.add(path, message, schema, severity="warning")

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "warning"]

    def is_valid(self, *, strict: bool = False) -> bool:
        return not self.findings if strict else not self.errors

    def print(self, *, strict: bool = False, stream: Any = sys.stdout) -> None:
        if self.is_valid(strict=strict):
            suffix = f" ({len(self.warnings)} warning(s))" if self.warnings else ""
            stream.write(f"OK: agent spec validates (schema + compile + capability passes){suffix}.\n")
            for w in self.warnings:
                tag = f" [{w.schema}]" if w.schema else ""
                stream.write(f"  WARN {w.path}{tag}: {w.message}\n")
            return
        total = len(self.findings) if strict else len(self.errors)
        stream.write(f"INVALID: {total} error(s), {len(self.warnings)} warning(s)\n")
        for f in self.findings:
            prefix = "ERROR" if f.severity == "error" or strict else "WARN"
            tag = f" [{f.schema}]" if f.schema else ""
            stream.write(f"  {prefix} {f.path}{tag}: {f.message}\n")


def load_schema_registry() -> tuple[dict[str, Any], Registry]:
    raw: dict[str, Any] = {}
    for uri, fname in SCHEMA_FILES.items():
        with (SCHEMA_DIR / fname).open(encoding="utf-8") as fh:
            raw[uri] = json.load(fh)
    resources = [
        (uri, Resource.from_contents(schema, default_specification=DRAFT202012))
        for uri, schema in raw.items()
    ]
    return raw, Registry().with_resources(resources)


def validate_block(
    value: Any,
    schema_uri: str,
    raw_schemas: dict[str, Any],
    reg: Registry,
    path: str,
    report: Report,
    *,
    subschema: dict[str, Any] | None = None,
) -> None:
    target_schema = subschema if subschema is not None else raw_schemas[schema_uri]
    v = Draft202012Validator(target_schema, registry=reg)
    for err in sorted(v.iter_errors(value), key=lambda e: [str(x) for x in e.absolute_path]):
        loc = path + "".join(
            f"[{k!r}]" if isinstance(k, int) else (f".{k}" if (bool(path) or idx > 0) else str(k))
            for idx, k in enumerate(err.absolute_path)
        )
        report.add(loc or path or "<root>", err.message, schema_uri.split("/")[-1])


def _resolve_contained_path(root: Path, rel: str, field_path: str, report: Report) -> Path | None:
    """Resolve `rel` under `root`, rejecting absolute paths or `..` escapes."""
    p = Path(rel)
    if p.is_absolute():
        report.add(field_path, f"path {rel!r} must be relative to the agent root, not absolute")
        return None
    resolved_root = root.resolve()
    resolved_target = (resolved_root / p).resolve()
    if not resolved_target.is_relative_to(resolved_root):
        report.add(field_path, f"path {rel!r} escapes agent root {str(root)!r}")
        return None
    return resolved_target


def parse_skill_md(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {"name": path.parent.name, "description": "", "content": text}
    front = load_yaml_12(m.group(1))
    if not isinstance(front, dict):
        return {"name": path.parent.name, "description": "", "content": m.group(2)}
    front.setdefault("name", path.parent.name)
    front["content"] = m.group(2)
    return front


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
                idx = trail.index(dep)
                return trail[idx:] + [dep]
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


def _check_mcp_placeholders(mcp_map: dict[str, Any], prefix: str, report: Report) -> None:
    """Enforce Agent Plugins 1.1.0 §7.2: ${PLUGIN_ROOT}/${PLUGIN_DATA} forbidden in command/url/headers."""
    for sname, srv in mcp_map.items():
        if not isinstance(srv, dict):
            continue
        base = f"{prefix}mcp.{sname}"
        for forbidden_key in ("command", "url"):
            val = srv.get(forbidden_key)
            if isinstance(val, str) and _PLUGIN_PLACEHOLDER_RE.search(val):
                report.add(f"{base}.{forbidden_key}", f"${{PLUGIN_ROOT}}/${{PLUGIN_DATA}} expansion is forbidden in {forbidden_key!r}")
        headers = srv.get("headers")
        if isinstance(headers, dict):
            for hk, hv in headers.items():
                if _PLUGIN_PLACEHOLDER_RE.search(str(hk)) or (isinstance(hv, str) and _PLUGIN_PLACEHOLDER_RE.search(hv)):
                    report.add(f"{base}.headers.{hk}", "${PLUGIN_ROOT}/${PLUGIN_DATA} expansion is forbidden in HTTP headers")


def _resolve_profile(adapter: str) -> HarnessProfile | None:
    if adapter in HARNESS_PROFILES:
        return HARNESS_PROFILES[adapter]
    if adapter.startswith("acp:"):
        return HarnessProfile(
            model_prefixes=None,
            supports_custom_gateway=True,
            supports_llm_phase_hooks=False,
            supports_native_mcp_hooks=False,
            trace_fidelity="bridged_events",
        )
    if adapter.endswith("-native"):
        return HarnessProfile(
            model_prefixes=None,
            supports_custom_gateway=True,
            supports_llm_phase_hooks=False,
            supports_native_mcp_hooks=False,
            trace_fidelity="tui_observed",
        )
    return None


def _capability_pass(spec: dict[str, Any], prefix: str, report: Report) -> None:
    harness = spec.get("harness")
    if not isinstance(harness, dict):
        return
    adapter = harness.get("adapter", "")
    if not isinstance(adapter, str) or not adapter:
        return
    profile = _resolve_profile(adapter)
    if profile is None:
        return

    model_block = spec.get("model")
    if isinstance(model_block, dict):
        model_name = model_block.get("name", "")
        if profile.model_prefixes is not None and isinstance(model_name, str) and "/" in model_name:
            if not model_name.startswith(profile.model_prefixes):
                expected = ", ".join(profile.model_prefixes)
                report.add(
                    f"{prefix}model.name",
                    f"model {model_name!r} is incompatible with harness {adapter!r} (expected prefix: {expected})",
                )
        if not profile.supports_custom_gateway:
            conn = model_block.get("connection")
            auth = model_block.get("auth")
            if (isinstance(conn, dict) and "base_url" in conn) or (
                isinstance(auth, dict) and auth.get("type") in ("databricks", "provider")
            ):
                report.add(
                    f"{prefix}model",
                    f"harness {adapter!r} is locked to its vendor backend and rejects custom gateway/base_url routing",
                )

    guardrails = spec.get("guardrails")
    if isinstance(guardrails, dict):
        has_tool_policy = False
        for idx, pol in enumerate(guardrails.get("policies") or []):
            if not isinstance(pol, dict):
                continue
            for trig in pol.get("on") or []:
                if trig in ("llm_request", "llm_response") and not profile.supports_llm_phase_hooks:
                    report.warn(
                        f"{prefix}guardrails.policies[{idx}].on",
                        f"phase {trig!r} cannot be intercepted inside external harness {adapter!r}; use request/tool_call/tool_result/response",
                    )
                if isinstance(trig, str) and (trig.startswith("tool_call") or trig.startswith("tool_result")):
                    has_tool_policy = True

        # Verify external MCP servers won't bypass guardrails when harness lacks native MCP hooks
        if has_tool_policy and spec.get("mcp") and not profile.supports_native_mcp_hooks:
            for sname, srv in (spec.get("mcp") or {}).items():
                ext = (srv.get("extensions") or {}).get("dev.agent-spec") if isinstance(srv, dict) else None
                if isinstance(ext, dict) and ext.get("proxy_mode") == "direct":
                    report.add(
                        f"{prefix}mcp.{sname}",
                        f"proxy_mode='direct' on harness {adapter!r} (which lacks native MCP hooks) would bypass `guardrails` tool policies",
                    )


def _validate_eval_block(
    eval_entry: Any,
    root: Path | None,
    valid_models: set[str],
    raw_schemas: dict[str, Any],
    reg: Registry,
    prefix: str,
    report: Report,
) -> None:
    eloc = f"{prefix}eval"
    eval_spec: dict[str, Any] | None = None
    eval_root = root

    if isinstance(eval_entry, str):
        if root is None:
            report.add(eloc, f"cannot resolve eval suite path {eval_entry!r} without an on-disk root")
            return
        suite_path = _resolve_contained_path(root, eval_entry, eloc, report)
        if suite_path is None:
            return
        if not suite_path.is_file():
            report.add(eloc, f"eval suite file not found: {eval_entry!r}")
            return
        try:
            eval_spec = load_yaml_12(suite_path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            report.add(eloc, f"YAML parse error in {eval_entry!r}: {exc}")
            return
        eval_root = suite_path.parent
        validate_block(
            eval_spec,
            ROOT_SCHEMA_URI,
            raw_schemas,
            reg,
            eloc,
            report,
            subschema={"$ref": f"{ROOT_SCHEMA_URI}#/$defs/EvalSpec"},
        )
    elif isinstance(eval_entry, dict):
        eval_spec = eval_entry

    if not isinstance(eval_spec, dict):
        return

    dataset_rel = eval_spec.get("dataset")
    if isinstance(dataset_rel, str):
        if eval_root is None:
            report.add(f"{eloc}.dataset", f"cannot resolve dataset {dataset_rel!r} without an on-disk root")
        else:
            dpath = _resolve_contained_path(eval_root, dataset_rel, f"{eloc}.dataset", report)
            if dpath is not None and not dpath.is_file():
                report.add(f"{eloc}.dataset", f"evaluation dataset not found: {dataset_rel!r}")

    seen_evals: set[str] = set()
    for idx, ev in enumerate(eval_spec.get("evaluators") or []):
        if not isinstance(ev, dict):
            continue
        ev_loc = f"{eloc}.evaluators[{idx}]"
        ename = ev.get("name")
        if isinstance(ename, str):
            if ename in seen_evals:
                report.add(f"{ev_loc}.name", f"duplicate evaluator name {ename!r}")
            seen_evals.add(ename)
        etype = ev.get("type")
        if etype == "llm_rubric" and not ev.get("rubric"):
            report.add(ev_loc, "evaluator type='llm_rubric' requires `rubric`")
        elif etype == "script" and not ev.get("script"):
            report.add(ev_loc, "evaluator type='script' requires `script`")
        elif etype == "custom" and not ev.get("callable"):
            report.add(ev_loc, "evaluator type='custom' requires `callable`")
        emodel = ev.get("model")
        if isinstance(emodel, str) and "/" not in emodel and emodel not in valid_models:
            report.add(f"{ev_loc}.model", f"unresolved judge model key {emodel!r}")


def compile_pass(
    spec: dict[str, Any],
    root: Path | None,
    raw_schemas: dict[str, Any],
    reg: Registry,
    report: Report,
    prefix: str = "",
) -> None:
    """Cross-block semantic checks, containment verification, and recursive sub-agent compilation."""
    if not isinstance(spec, dict):
        return

    # 0. Instructions file check
    instr = spec.get("instructions")
    if isinstance(instr, str) and "\n" not in instr and instr.strip().endswith(".md"):
        if root is None:
            report.add(f"{prefix}instructions", f"inline sub-agent has no directory on disk to resolve {instr!r}")
        else:
            target = _resolve_contained_path(root, instr.strip(), f"{prefix}instructions", report)
            if target is not None and not target.is_file():
                report.add(f"{prefix}instructions", f"instructions file not found: {instr.strip()!r}")

    # 1. Load & validate sub-agents (inline or directory/file reference)
    agents_by_name: dict[str, tuple[dict[str, Any], Path | None]] = {}
    for i, entry in enumerate(spec.get("agents") or []):
        sub_spec: dict[str, Any] | None = None
        sub_root: Path | None = None
        loc = f"{prefix}agents[{i}]"

        if isinstance(entry, str):
            if root is None:
                report.add(loc, f"cannot resolve sub-agent path {entry!r} without an on-disk agent root")
                continue
            resolved = _resolve_contained_path(root, entry, loc, report)
            if resolved is None:
                continue
            yaml_path = resolved / "agent.yaml" if resolved.is_dir() else resolved
            if not yaml_path.is_file():
                report.add(loc, f"sub-agent spec not found at {entry!r}")
                continue
            try:
                sub_spec = load_yaml_12(yaml_path.read_text(encoding="utf-8"))
            except yaml.YAMLError as exc:
                report.add(loc, f"YAML parse error in {entry!r}: {exc}")
                continue
            sub_root = yaml_path.parent
            validate_block(sub_spec, ROOT_SCHEMA_URI, raw_schemas, reg, loc, report)
        elif isinstance(entry, dict):
            sub_spec = entry
            sname = entry.get("name")
            if root is not None and isinstance(sname, str):
                candidate = root / "agents" / sname
                sub_root = candidate if candidate.is_dir() else None

        if isinstance(sub_spec, dict):
            sname = sub_spec.get("name")
            if isinstance(sname, str):
                if sname in agents_by_name:
                    report.add(loc, f"duplicate sub-agent name {sname!r}")
                else:
                    agents_by_name[sname] = (sub_spec, sub_root)
                sub_prefix = f"{prefix}agents[{sname!r}]."
            else:
                sub_prefix = f"{loc}."
            compile_pass(sub_spec, sub_root, raw_schemas, reg, report, prefix=sub_prefix)

    # 2. Validate tools + synthesized memory/rag MCP tool collisions + top-level mcp
    tools_block = spec.get("tools") if isinstance(spec.get("tools"), dict) else {}
    seen_tools: dict[str, str] = {}

    memory_block = spec.get("memory")
    if isinstance(memory_block, dict) and memory_block.get("mount", "hybrid") in ("agentic", "hybrid"):
        for mt in _MEMORY_MCP_TOOLS:
            seen_tools[mt] = "memory(agentic)"

    rag_block = spec.get("rag")
    if isinstance(rag_block, dict):
        if rag_block.get("mount", "agentic") in ("agentic", "hybrid"):
            for rt in _RAG_MCP_TOOLS:
                seen_tools[rt] = "rag(agentic)"
        seen_rag_sources: set[str] = set()
        for i, src in enumerate(rag_block.get("sources") or []):
            if not isinstance(src, dict):
                continue
            sname = src.get("name")
            if isinstance(sname, str):
                if sname in seen_rag_sources:
                    report.add(f"{prefix}rag.sources[{i}].name", f"duplicate rag source name {sname!r}")
                seen_rag_sources.add(sname)
            idx_val = src.get("index")
            if isinstance(idx_val, str) and idx_val.startswith(("./", "../")):
                if root is None:
                    report.add(f"{prefix}rag.sources[{i}].index", f"relative rag index {idx_val!r} requires an on-disk root")
                else:
                    _resolve_contained_path(root, idx_val, f"{prefix}rag.sources[{i}].index", report)

    for i, b in enumerate(tools_block.get("builtins") or []):
        bname = b if isinstance(b, str) else (b.get("name") if isinstance(b, dict) else None)
        if isinstance(bname, str):
            if bname in seen_tools:
                report.add(f"{prefix}tools.builtins[{i}]", f"duplicate tool name {bname!r} (already reserved by {seen_tools[bname]})")
            seen_tools[bname] = "tools.builtins"

    for i, fn in enumerate(tools_block.get("functions") or []):
        if not isinstance(fn, dict):
            continue
        fname = fn.get("name")
        if isinstance(fname, str):
            if fname in seen_tools:
                report.add(f"{prefix}tools.functions[{i}]", f"duplicate tool name {fname!r} (already reserved by {seen_tools[fname]})")
            seen_tools[fname] = "tools.functions"
        callable_ref = fn.get("callable")
        if isinstance(callable_ref, str) and callable_ref.startswith(("./", "../")):
            file_part = callable_ref.split(":", 1)[0]
            if root is None:
                report.add(f"{prefix}tools.functions[{i}].callable", f"relative callable {callable_ref!r} requires an on-disk root")
            else:
                target = _resolve_contained_path(root, file_part, f"{prefix}tools.functions[{i}].callable", report)
                if target is not None and not target.is_file():
                    report.add(f"{prefix}tools.functions[{i}].callable", f"callable file not found: {file_part!r}")

    seen_delegations: set[str] = set()
    for i, ref in enumerate(tools_block.get("agents") or []):
        aname = ref if isinstance(ref, str) else (ref.get("name") if isinstance(ref, dict) else None)
        if not isinstance(aname, str):
            continue
        if aname not in agents_by_name:
            report.add(f"{prefix}tools.agents[{i}]", f"references sub-agent {aname!r} not declared in `agents`")
        if aname in seen_delegations:
            report.add(f"{prefix}tools.agents[{i}]", f"duplicate delegation entry for sub-agent {aname!r}")
        seen_delegations.add(aname)
        if aname in seen_tools:
            report.add(f"{prefix}tools.agents[{i}]", f"sub-agent tool {aname!r} collides with {seen_tools[aname]}")
        seen_tools[aname] = "tools.agents"

    mcp_map = spec.get("mcp") if isinstance(spec.get("mcp"), dict) else {}
    _check_mcp_placeholders(mcp_map, prefix, report)

    # 3. Skills: containment + SKILL.md schema + uniqueness
    skill_names: set[str] = set()
    for i, s in enumerate(spec.get("skills") or []):
        skill_obj: dict[str, Any] | None = None
        sloc = f"{prefix}skills[{i}]"
        if isinstance(s, str):
            if root is None:
                report.add(sloc, f"inline sub-agent has no isolated directory to load skill {s!r}")
                continue
            skill_dir = _resolve_contained_path(root, s, sloc, report)
            if skill_dir is None:
                continue
            skill_obj = parse_skill_md(skill_dir / "SKILL.md")
            if skill_obj is None:
                report.add(sloc, f"SKILL.md not found at {s}/SKILL.md")
                continue
        elif isinstance(s, dict):
            skill_obj = s
            if "content" not in skill_obj:
                report.add(sloc, "inline skill object must include `content`")
        if isinstance(skill_obj, dict):
            validate_block(skill_obj, "https://agent-spec.dev/schemas/skill.schema.json", raw_schemas, reg, sloc, report)
            n = skill_obj.get("name")
            if isinstance(n, str):
                if n in skill_names:
                    report.add(f"{sloc}.name", f"duplicate skill name {n!r}")
                skill_names.add(n)

    # 4. Model pool + cross-harness workflow validation
    valid_models: set[str] = set()
    if isinstance(spec.get("model"), dict):
        valid_models.add("default")
    if isinstance(spec.get("models"), dict):
        valid_models.update(spec["models"].keys())

    workflow = spec.get("workflow")
    if isinstance(workflow, dict):
        llm_ref = workflow.get("llm_name")
        if isinstance(llm_ref, str) and "/" not in llm_ref and llm_ref not in valid_models:
            report.add(f"{prefix}workflow.llm_name", f"unresolved model key {llm_ref!r} (declare `model` for 'default' or add to `models`)")
        steps = [s for s in (workflow.get("steps") or []) if isinstance(s, dict)]
        step_ids: set[str] = set()
        shared_parallel_agents = 0
        for idx, st in enumerate(steps):
            sloc = f"{prefix}workflow.steps[{idx}]"
            sid = st.get("id")
            if isinstance(sid, str):
                if sid in step_ids:
                    report.add(f"{sloc}.id", f"duplicate workflow step id {sid!r}")
                step_ids.add(sid)
            has_agent = isinstance(st.get("agent"), str)
            has_tool = isinstance(st.get("tool"), str)
            if has_agent == has_tool:
                report.add(sloc, "workflow step must bind exactly one of `agent` or `tool`")
            if has_agent and st["agent"] not in agents_by_name:
                report.add(f"{sloc}.agent", f"references undeclared sub-agent {st['agent']!r}")
            if has_tool and st["tool"] not in seen_tools:
                report.add(f"{sloc}.tool", f"references undeclared tool {st['tool']!r}")
            if has_agent and not st.get("depends_on") and st.get("isolation", "shared") == "shared":
                shared_parallel_agents += 1

        if workflow.get("_type") == "fanout" and shared_parallel_agents >= 2:
            report.warn(
                f"{prefix}workflow.steps",
                "parallel fanout agent steps share workspace (`isolation: shared`); set `isolation: worktree` or `cow_sandbox` to prevent concurrent write races",
            )

        for idx, st in enumerate(steps):
            for dep in st.get("depends_on") or []:
                if dep not in step_ids:
                    report.add(f"{prefix}workflow.steps[{idx}].depends_on", f"references unknown step id {dep!r}")
        cyc = _detect_dag_cycle(steps)
        if cyc:
            report.add(f"{prefix}workflow.steps", f"dependency cycle detected: {' -> '.join(cyc)}")

    # 5. Guardrail label & model invariants
    guardrails = spec.get("guardrails")
    if isinstance(guardrails, dict):
        labels_decl = guardrails.get("labels") if isinstance(guardrails.get("labels"), dict) else {}
        for lkey, ldef in labels_decl.items():
            if isinstance(ldef, dict) and ldef.get("initial") is not None and isinstance(ldef.get("values"), list):
                if ldef["initial"] not in ldef["values"]:
                    report.add(f"{prefix}guardrails.labels.{lkey}.initial", f"initial value {ldef['initial']!r} not in allowed values {ldef['values']!r}")
        for idx, pol in enumerate(guardrails.get("policies") or []):
            if not isinstance(pol, dict):
                continue
            ploc = f"{prefix}guardrails.policies[{idx}]"
            pmodel = pol.get("model")
            if isinstance(pmodel, str) and "/" not in pmodel and pmodel not in valid_models:
                report.add(f"{ploc}.model", f"unresolved model key {pmodel!r}")
            if labels_decl:
                for sl in pol.get("set_labels") or []:
                    if sl not in labels_decl:
                        report.add(f"{ploc}.set_labels", f"label {sl!r} is not declared in `guardrails.labels`")
                cond = pol.get("condition")
                if isinstance(cond, dict):
                    for ck, cv in cond.items():
                        if ck not in labels_decl:
                            report.add(f"{ploc}.condition.{ck}", f"label {ck!r} is not declared in `guardrails.labels`")
                        else:
                            allowed = labels_decl[ck].get("values") if isinstance(labels_decl[ck], dict) else None
                            vals = [cv] if isinstance(cv, str) else (cv if isinstance(cv, list) else [])
                            if isinstance(allowed, list):
                                for v in vals:
                                    if v not in allowed:
                                        report.add(f"{ploc}.condition.{ck}", f"value {v!r} not in allowed values {allowed!r}")

    # 6. Sandbox enforcement invariants
    sandbox = spec.get("sandbox")
    if isinstance(sandbox, dict):
        stype = sandbox.get("type", "none")
        if stype == "none":
            if sandbox.get("egress_rules"):
                report.add(f"{prefix}sandbox.egress_rules", "egress_rules cannot be enforced when sandbox.type is 'none'")
            if sandbox.get("credential_proxy"):
                report.add(f"{prefix}sandbox.credential_proxy", "credential_proxy requires an isolating sandbox backend, not 'none'")
        if stype == "container" and not sandbox.get("container_image"):
            report.add(f"{prefix}sandbox.container_image", "container_image is required when sandbox.type is 'container'")

    # 7. Evaluation block check
    if "eval" in spec:
        _validate_eval_block(spec["eval"], root, valid_models, raw_schemas, reg, prefix, report)

    # 8. On-disk Agent Plugins 1.1.0 companion files (plugin.json / mcp.json)
    if root is not None:
        pj = root / "plugin.json"
        if pj.is_file():
            try:
                pj_doc = json.loads(pj.read_text(encoding="utf-8"))
                validate_block(pj_doc, "https://agent-spec.dev/schemas/plugin.schema.json", raw_schemas, reg, f"{prefix}plugin.json", report)
                inline_plugin = spec.get("plugin")
                if isinstance(inline_plugin, dict) and inline_plugin.get("name") != pj_doc.get("name"):
                    report.warn(f"{prefix}plugin.json", f"plugin.json name {pj_doc.get('name')!r} differs from inline plugin.name {inline_plugin.get('name')!r}")
            except json.JSONDecodeError as exc:
                report.add(f"{prefix}plugin.json", f"invalid JSON: {exc}")

        mcp_json = root / "mcp.json"
        if mcp_json.is_file():
            try:
                mcp_doc = json.loads(mcp_json.read_text(encoding="utf-8"))
                validate_block(mcp_doc, "https://agent-spec.dev/schemas/mcp.schema.json", raw_schemas, reg, f"{prefix}mcp.json", report)
            except json.JSONDecodeError as exc:
                report.add(f"{prefix}mcp.json", f"invalid JSON: {exc}")

    # 9. Pass 3: Harness capability checks
    _capability_pass(spec, prefix, report)


def validate_spec_file(spec_path: Path) -> Report:
    raw_schemas, reg = load_schema_registry()
    report = Report()
    spec = load_yaml_12(spec_path.read_text(encoding="utf-8"))
    if not isinstance(spec, dict):
        report.add("<root>", f"agent spec must be a YAML mapping, got {type(spec).__name__}")
        return report
    validate_block(spec, ROOT_SCHEMA_URI, raw_schemas, reg, "", report)
    compile_pass(spec, spec_path.parent, raw_schemas, reg, report)
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate a composable agent.yaml spec.")
    ap.add_argument("spec", type=Path, help="Path to agent.yaml")
    ap.add_argument("--strict", action="store_true", help="Treat capability/portability warnings as errors.")
    args = ap.parse_args(argv)

    if not args.spec.is_file():
        print(f"agent spec not found: {args.spec}", file=sys.stderr)
        return 2

    try:
        report = validate_spec_file(args.spec)
    except (yaml.YAMLError, OSError) as exc:
        print(f"Load error: {exc}", file=sys.stderr)
        return 2

    report.print(strict=args.strict)
    return 0 if report.is_valid(strict=args.strict) else 1


if __name__ == "__main__":
    raise SystemExit(main())
