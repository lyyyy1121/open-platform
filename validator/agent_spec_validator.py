#!/usr/bin/env python3
"""Composable Agent Spec validator + static compiler check.

Validates an `agent.yaml` bundle (and its referenced artifacts: `AGENTS.md`,
`SKILL.md` frontmatter, `plugin.json`, `mcp.json`, and nested `agents/`) in
three deterministic passes:

  1. SCHEMA pass     -- structural conformance of every block against Draft 2020-12
                        JSON Schemas in `schema/`.
  2. COMPILE pass    -- cross-block references, path containment, sub-agent isolation,
                        tool/skill collision checks, workflow DAG cycle detection,
                        label invariants, and sandbox enforcement invariants.
  3. CAPABILITY pass -- static compatibility check between spec requirements
                        (model family, guardrail phases, ask elicitation) and the
                        declared `harness.adapter` capability profile.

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


SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schema"
SCHEMA_FILES = {
    "https://agent-spec.dev/schemas/agent-spec.schema.json": "agent-spec.schema.json",
    "https://agent-spec.dev/schemas/plugin.schema.json": "plugin.schema.json",
    "https://agent-spec.dev/schemas/skill.schema.json": "skill.schema.json",
    "https://agent-spec.dev/schemas/trajectory.schema.json": "trajectory.schema.json",
    "https://agent-spec.dev/schemas/mcp.schema.json": "mcp.schema.json",
    "https://agent-spec.dev/schemas/function-tool.schema.json": "function-tool.schema.json",
}

_PLUGIN_PLACEHOLDER_RE = re.compile(r"\$\{PLUGIN_(?:ROOT|DATA)\}")
_FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?\r?\n)---\r?\n?(.*)$", re.DOTALL)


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
    supports_llm_phase_hooks: bool = False
    supports_ask_elicitation: bool = True


HARNESS_PROFILES: dict[str, HarnessProfile] = {
    "omnigent": HarnessProfile(model_prefixes=None, supports_llm_phase_hooks=True, supports_ask_elicitation=True),
    "agents-sdk": HarnessProfile(model_prefixes=("openai/",), supports_llm_phase_hooks=True, supports_ask_elicitation=True),
    "claude-sdk": HarnessProfile(model_prefixes=("anthropic/", "databricks/"), supports_llm_phase_hooks=False, supports_ask_elicitation=True),
    "claude-native": HarnessProfile(model_prefixes=("anthropic/", "databricks/"), supports_llm_phase_hooks=False, supports_ask_elicitation=True),
    "codex": HarnessProfile(model_prefixes=("openai/", "databricks/"), supports_llm_phase_hooks=False, supports_ask_elicitation=True),
    "codex-native": HarnessProfile(model_prefixes=("openai/", "databricks/"), supports_llm_phase_hooks=False, supports_ask_elicitation=True),
    "antigravity": HarnessProfile(model_prefixes=("google/", "gemini/", "vertex_ai/"), supports_llm_phase_hooks=False, supports_ask_elicitation=True),
    "antigravity-native": HarnessProfile(model_prefixes=("google/", "gemini/", "vertex_ai/"), supports_llm_phase_hooks=False, supports_ask_elicitation=True),
    "cursor": HarnessProfile(model_prefixes=None, supports_llm_phase_hooks=False, supports_ask_elicitation=True),
    "copilot": HarnessProfile(model_prefixes=None, supports_llm_phase_hooks=False, supports_ask_elicitation=True),
    "pi": HarnessProfile(model_prefixes=None, supports_llm_phase_hooks=False, supports_ask_elicitation=True),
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
) -> None:
    v = Draft202012Validator(raw_schemas[schema_uri], registry=reg)
    for err in sorted(v.iter_errors(value), key=lambda e: [str(x) for x in e.absolute_path]):
        loc = path + "".join(
            f"[{k!r}]" if isinstance(k, int) else (f".{k}" if loc_part_ok(path, idx) else str(k))
            for idx, k in enumerate(err.absolute_path)
        )
        report.add(loc or path or "<root>", err.message, schema_uri.split("/")[-1])


def loc_part_ok(base: str, idx: int) -> bool:
    return bool(base) or idx > 0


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
    state: dict[str, int] = {}  # 0=visiting, 1=done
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
        base = f"{prefix}tools.mcp.{sname}"
        for forbidden_key in ("command", "url"):
            val = srv.get(forbidden_key)
            if isinstance(val, str) and _PLUGIN_PLACEHOLDER_RE.search(val):
                report.add(f"{base}.{forbidden_key}", f"${{PLUGIN_ROOT}}/${{PLUGIN_DATA}} expansion is forbidden in {forbidden_key!r}")
        headers = srv.get("headers")
        if isinstance(headers, dict):
            for hk, hv in headers.items():
                if _PLUGIN_PLACEHOLDER_RE.search(str(hk)) or (isinstance(hv, str) and _PLUGIN_PLACEHOLDER_RE.search(hv)):
                    report.add(f"{base}.headers.{hk}", "${PLUGIN_ROOT}/${PLUGIN_DATA} expansion is forbidden in HTTP headers")


def _capability_pass(spec: dict[str, Any], prefix: str, report: Report) -> None:
    harness = spec.get("harness")
    if not isinstance(harness, dict):
        return
    adapter = harness.get("adapter", "")
    if not isinstance(adapter, str) or not adapter:
        return

    profile = HARNESS_PROFILES.get(adapter)
    if profile is None and adapter.startswith("acp:"):
        profile = HarnessProfile(model_prefixes=None, supports_llm_phase_hooks=False, supports_ask_elicitation=True)
    elif profile is None and adapter.endswith("-native"):
        profile = HarnessProfile(model_prefixes=None, supports_llm_phase_hooks=False, supports_ask_elicitation=True)
    if profile is None:
        return

    model_block = spec.get("model")
    if isinstance(model_block, dict) and profile.model_prefixes is not None:
        model_name = model_block.get("name", "")
        if isinstance(model_name, str) and "/" in model_name and not model_name.startswith(profile.model_prefixes):
            expected = ", ".join(profile.model_prefixes)
            report.add(
                f"{prefix}model.name",
                f"model {model_name!r} is incompatible with harness {adapter!r} (expected prefix: {expected})",
            )

    guardrails = spec.get("guardrails")
    if isinstance(guardrails, dict) and not profile.supports_llm_phase_hooks:
        for idx, pol in enumerate(guardrails.get("policies") or []):
            if not isinstance(pol, dict):
                continue
            for trig in pol.get("on") or []:
                if trig in ("llm_request", "llm_response"):
                    report.warn(
                        f"{prefix}guardrails.policies[{idx}].on",
                        f"phase {trig!r} cannot be intercepted inside external harness {adapter!r}; use request/tool_call/tool_result/response",
                    )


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

    # 0. Instructions file check (when single-line .md path is given)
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
            validate_block(sub_spec, "https://agent-spec.dev/schemas/agent-spec.schema.json", raw_schemas, reg, loc, report)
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

    # 2. Validate tools.agents references + unique tool names across builtins / functions / agents
    tools_block = spec.get("tools") if isinstance(spec.get("tools"), dict) else {}
    seen_tools: dict[str, str] = {}

    for i, b in enumerate(tools_block.get("builtins") or []):
        bname = b if isinstance(b, str) else (b.get("name") if isinstance(b, dict) else None)
        if isinstance(bname, str):
            if bname in seen_tools:
                report.add(f"{prefix}tools.builtins[{i}]", f"duplicate tool name {bname!r} (already in {seen_tools[bname]})")
            seen_tools[bname] = "tools.builtins"

    for i, fn in enumerate(tools_block.get("functions") or []):
        if not isinstance(fn, dict):
            continue
        fname = fn.get("name")
        if isinstance(fname, str):
            if fname in seen_tools:
                report.add(f"{prefix}tools.functions[{i}]", f"duplicate tool name {fname!r} (already in {seen_tools[fname]})")
            seen_tools[fname] = "tools.functions"
        callable_ref = fn.get("callable")
        if isinstance(callable_ref, str) and callable_ref.startswith("./"):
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

    mcp_map = tools_block.get("mcp") if isinstance(tools_block.get("mcp"), dict) else {}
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

    # 4. Model pool + workflow + guardrail cross-references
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
        for tname in workflow.get("tool_names") or []:
            if tname not in seen_tools:
                report.add(f"{prefix}workflow.tool_names", f"references undeclared tool {tname!r}")
        for aname in workflow.get("agent_names") or []:
            if aname not in agents_by_name:
                report.add(f"{prefix}workflow.agent_names", f"references undeclared sub-agent {aname!r}")
        steps = [s for s in (workflow.get("steps") or []) if isinstance(s, dict)]
        step_ids: set[str] = set()
        for idx, st in enumerate(steps):
            sid = st.get("id")
            if isinstance(sid, str):
                if sid in step_ids:
                    report.add(f"{prefix}workflow.steps[{idx}].id", f"duplicate workflow step id {sid!r}")
                step_ids.add(sid)
            if isinstance(st.get("agent"), str) and st["agent"] not in agents_by_name:
                report.add(f"{prefix}workflow.steps[{idx}].agent", f"references undeclared sub-agent {st['agent']!r}")
            if isinstance(st.get("tool"), str) and st["tool"] not in seen_tools:
                report.add(f"{prefix}workflow.steps[{idx}].tool", f"references undeclared tool {st['tool']!r}")
            if isinstance(st.get("llm_name"), str) and "/" not in st["llm_name"] and st["llm_name"] not in valid_models:
                report.add(f"{prefix}workflow.steps[{idx}].llm_name", f"unresolved model key {st['llm_name']!r}")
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

    # 7. On-disk Agent Plugins 1.1.0 companion files (plugin.json / mcp.json)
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

    # 8. Pass 3: Harness capability checks
    _capability_pass(spec, prefix, report)


def validate_spec_file(spec_path: Path) -> Report:
    raw_schemas, reg = load_schema_registry()
    report = Report()
    spec = load_yaml_12(spec_path.read_text(encoding="utf-8"))
    if not isinstance(spec, dict):
        report.add("<root>", f"agent spec must be a YAML mapping, got {type(spec).__name__}")
        return report
    validate_block(spec, "https://agent-spec.dev/schemas/agent-spec.schema.json", raw_schemas, reg, "", report)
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
