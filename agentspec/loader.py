"""YAML 1.2 loader, path-containment helpers, and multi-format PluginResolver."""

from __future__ import annotations

import json
import copy
import re
from pathlib import Path
from typing import Any

import yaml  # type: ignore

from .diagnostics import DiagnosticReport
from .contracts import bind_config
from .types import LoadedPluginPackage, SkillBundle, PLATFORM_FACETS

_FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?\r?\n)---\r?\n?(.*)$", re.DOTALL)
_CONFIG_REF_RE = re.compile(r"\$\{(?:config|user_config)\.([A-Za-z_][A-Za-z0-9_]*)\}")

NATIVE_ECOSYSTEM_PREFIXES = {
    "claude:": "claude-code",
    "claude-code:": "claude-code",
    "codex:": "codex",
    "pi:": "pi",
    "dsh:": "deepseek-harness",
    "deepseek-harness:": "deepseek-harness",
}


class Yaml12SafeLoader(yaml.SafeLoader):
    """YAML 1.2 boolean resolver: only `true`/`false` are booleans (`on`/`off` stay strings)."""


Yaml12SafeLoader.yaml_implicit_resolvers = {
    key: [pair for pair in resolvers if pair[0] != "tag:yaml.org,2002:bool"]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
Yaml12SafeLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


def load_yaml(text: str) -> Any:
    return yaml.load(text, Loader=Yaml12SafeLoader)


def resolve_contained_path(
    root: Path,
    rel: str,
    location: str,
    report: DiagnosticReport,
    *,
    allow_sibling_plugins: bool = False,
) -> Path | None:
    """Resolve a relative path safely. Local plugin mounts may reside in a sibling workspace folder."""
    p = Path(rel)
    if p.is_absolute():
        report.error(
            "E_PATH_NOT_RELATIVE",
            location,
            f"path {rel!r} must be relative, not absolute",
            expected="relative path inside bundle root",
            actual=rel,
        )
        return None
    resolved_root = root.resolve()
    resolved_target = (resolved_root / p).resolve()
    if not allow_sibling_plugins and not resolved_target.is_relative_to(resolved_root):
        report.error(
            "E_PATH_ESCAPE",
            location,
            f"path {rel!r} escapes agent bundle root",
            expected=f"path within {resolved_root}",
            actual=str(resolved_target),
            impact="Rejected to prevent arbitrary host file inclusion.",
            remediations=(f"Move the referenced file inside {root} and use a `./` relative path.",),
        )
        return None
    return resolved_target


def parse_skill_dir_or_inline(
    entry: str | dict[str, Any],
    root: Path | None,
    location: str,
    origin_plugin: str,
    report: DiagnosticReport,
) -> tuple[SkillBundle | None, dict[str, Any] | None]:
    """Return `(SkillBundle, raw_dict_for_schema_validation)`."""
    if isinstance(entry, str):
        if root is None:
            report.error(
                "E_SUBAGENT_ISOLATION",
                location,
                f"inline sub-agent has no isolated directory on disk to load skill {entry!r}",
                remediations=("Declare the sub-agent in its own `agents/<name>/agent.yaml` directory or inline the skill object.",),
            )
            return None, None
        sdir = resolve_contained_path(root, entry, location, report)
        if sdir is None:
            return None, None
        md_file = sdir / "SKILL.md"
        if not md_file.is_file():
            report.error("E_SKILL_NOT_FOUND", location, f"SKILL.md not found at {entry}/SKILL.md")
            return None, None
        raw = _parse_skill_markdown(md_file)
        bundle = SkillBundle(
            name=str(raw.get("name", sdir.name)),
            description=str(raw.get("description", "")),
            content=str(raw.get("content", "")),
            source_dir=sdir,
            user_invocable=bool(raw.get("user_invocable", False)),
            model_invocable=bool(raw.get("model_invocable", True)),
            compatibility=raw.get("compatibility"),
            x_harness=dict(raw.get("x-harness") or {}),
            origin_plugin=origin_plugin,
        )
        return bundle, raw

    if isinstance(entry, dict):
        if "content" not in entry:
            report.error("E_SKILL_INLINE_CONTENT", location, "inline skill object must include `content`")
        bundle = SkillBundle(
            name=str(entry.get("name", "")),
            description=str(entry.get("description", "")),
            content=str(entry.get("content", "")),
            source_dir=None,
            user_invocable=bool(entry.get("user_invocable", False)),
            model_invocable=bool(entry.get("model_invocable", True)),
            compatibility=entry.get("compatibility"),
            x_harness=dict(entry.get("x-harness") or {}),
            origin_plugin=origin_plugin,
        )
        return bundle, entry
    return None, None


def _parse_skill_markdown(md_file: Path) -> dict[str, Any]:
    text = md_file.read_text(encoding="utf-8")
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {"name": md_file.parent.name, "description": "", "content": text}
    front = load_yaml(m.group(1))
    if not isinstance(front, dict):
        front = {}
    front.setdefault("name", md_file.parent.name)
    front["content"] = m.group(2)
    return front


def _interpolate_non_secret_config(
    obj: Any,
    resolved_cfg: dict[str, Any],
    sensitive_keys: frozenset[str],
    allow_secrets: bool,
    location: str,
    plugin_id: str,
    report: DiagnosticReport,
    *,
    typed: bool = False,
) -> Any:
    """Substitute `${config.KEY}` / `${user_config.KEY}`, blocking sensitive keys in model-visible text."""
    if isinstance(obj, str):
        full = _CONFIG_REF_RE.fullmatch(obj)
        def _repl(match: re.Match[str]) -> str:
            key = match.group(1)
            if key in sensitive_keys and not allow_secrets:
                report.error(
                    "E_SECRET_IN_PROMPT",
                    location,
                    f"sensitive config key {key!r} in plugin {plugin_id!r} cannot be interpolated into prompt/skill/markdown content",
                    expected="sensitive values used only in `mcp.*.env` or `sandbox.credential_proxy`",
                    actual=match.group(0),
                    impact="Model-visible secret interpolation risks prompt-injection exfiltration.",
                    remediations=(f"Move `${{config.{key}}}` into `mcp.<server>.env` or `sandbox.credential_proxy`.",),
                    provenance=(plugin_id,),
                )
                return match.group(0)
            if key not in resolved_cfg:
                report.error("E_PLUGIN_CONFIG_REFERENCE", location, f"configuration reference {key!r} has no bound value")
                return match.group(0)
            value = resolved_cfg[key]
            if isinstance(value, (dict, list)):
                report.error("E_PLUGIN_CONFIG_REFERENCE", location, "structured configuration values must occupy an entire typed field")
                return match.group(0)
            return value if isinstance(value, str) else json.dumps(value)

        if typed and full:
            key = full.group(1)
            if key in resolved_cfg and (key not in sensitive_keys or allow_secrets):
                return copy.deepcopy(resolved_cfg[key])
        return _CONFIG_REF_RE.sub(_repl, obj)
    if isinstance(obj, list):
        return [
            _interpolate_non_secret_config(x, resolved_cfg, sensitive_keys, allow_secrets, f"{location}[{i}]", plugin_id, report, typed=typed)
            for i, x in enumerate(obj)
        ]
    if isinstance(obj, dict):
        return {
            k: _interpolate_non_secret_config(v, resolved_cfg, sensitive_keys, allow_secrets, f"{location}.{k}", plugin_id, report, typed=typed)
            for k, v in obj.items()
        }
    return obj


class PluginResolver:
    """Resolves Open (`plugin.yaml`/`plugin.json`), Hybrid, and Native (`.claude-plugin`/`.codex-plugin`/`package.json#pi`/`dsh`) plugins."""

    def __init__(self, schema_validator: Any = None, *, metadata_only: bool = False) -> None:
        self._schema_validator = schema_validator
        self._metadata_only = metadata_only

    def resolve_mount(
        self,
        raw_mount: str | dict[str, Any],
        agent_root: Path | None,
        location: str,
        report: DiagnosticReport,
    ) -> LoadedPluginPackage | None:
        if isinstance(raw_mount, str):
            mount: dict[str, Any] = {"ref": raw_mount}
        elif isinstance(raw_mount, dict):
            mount = raw_mount
        else:
            return None

        if not mount.get("enabled", True):
            report.info("I_PLUGIN_DISABLED", location, f"plugin {mount.get('ref')!r} disabled (`enabled: false`)")
            return None

        ref = str(mount.get("ref", "")).strip()
        with_cfg = dict(mount.get("with") or {})
        target_harness = list(mount.get("target_harness") or [])
        on_mismatch = str(mount.get("on_mismatch", "error"))
        on_partial = str(mount.get("on_partial_match", "warn_degrade"))
        override = bool(mount.get("override", False))

        # 1. Ecosystem-prefixed external native plugin reference (e.g. `claude:rust-lsp@official`, `pi:npm:@foo/bar@1.0`)
        for pfx, eco_adapter in NATIVE_ECOSYSTEM_PREFIXES.items():
            if ref.startswith(pfx):
                native_id = ref[len(pfx) :]
                ver = mount.get("version") or (native_id.rsplit("@", 1)[1] if "@" in native_id else None)
                compat_map = {h: "*" for h in (target_harness or [eco_adapter])}
                return LoadedPluginPackage(
                    plugin_id=ref,
                    kind="native",
                    version=ver,
                    root_dir=None,
                    native_ecosystem=eco_adapter,
                    resolved_config=with_cfg,
                    compatibility_harnesses=compat_map,
                    vendor_overlays={eco_adapter: {"required": True, "native_ref": native_id}},
                    on_mismatch=on_mismatch,
                    on_partial_match=on_partial,
                    override=override,
                )

        # 2. Local directory plugin (`.` / `./...` / `../...` or existing path under agent_root)
        if agent_root is not None and (ref.startswith(("./", "../")) or (agent_root / ref).exists()):
            pkg_dir = resolve_contained_path(agent_root, ref, location, report, allow_sibling_plugins=True)
            if pkg_dir is None or not pkg_dir.is_dir():
                report.error(
                    "E_PLUGIN_NOT_FOUND",
                    location,
                    f"local plugin directory not found: {ref!r}",
                    remediations=(f"Verify plugin directory exists relative to {agent_root}.",),
                )
                return None
            before = len(report.errors)
            package = self._load_plugin_from_dir(
                pkg_dir=pkg_dir,
                with_cfg=with_cfg,
                target_harness=target_harness,
                on_mismatch=on_mismatch,
                on_partial=on_partial,
                override=override,
                location=location,
                report=report,
            )
            return package if len(report.errors) == before else None

        # 3. Symbolic registry reference (`org/pack@1.2.0`) — structural metadata resolution when offline
        pkg_name, _, pkg_ver = ref.partition("@")
        compat_map = {h: "*" for h in target_harness} if target_harness else {}
        return LoadedPluginPackage(
            plugin_id=pkg_name,
            kind="open",
            version=mount.get("version") or (pkg_ver or None),
            root_dir=None,
            resolved_config=with_cfg,
            compatibility_harnesses=compat_map,
            on_mismatch=on_mismatch,
            on_partial_match=on_partial,
            override=override,
        )

    def _load_plugin_from_dir(
        self,
        *,
        pkg_dir: Path,
        with_cfg: dict[str, Any],
        target_harness: list[str],
        on_mismatch: str,
        on_partial: str,
        override: bool,
        location: str,
        report: DiagnosticReport,
    ) -> LoadedPluginPackage | None:
        plugin_yaml = pkg_dir / "plugin.yaml"
        plugin_json = pkg_dir / "plugin.json"
        claude_manifest = pkg_dir / ".claude-plugin" / "plugin.json"
        codex_manifest = pkg_dir / ".codex-plugin" / "plugin.json"
        npm_pkg = pkg_dir / "package.json"

        if plugin_yaml.is_file():
            return self._load_open_or_hybrid_yaml(
                plugin_yaml, pkg_dir, with_cfg, target_harness, on_mismatch, on_partial, override, location, report
            )
        if plugin_json.is_file():
            return self._load_agent_plugins_json(
                plugin_json, pkg_dir, with_cfg, target_harness, on_mismatch, on_partial, override, location, report
            )
        if claude_manifest.is_file():
            return self._load_native_claude_dir(
                claude_manifest, pkg_dir, with_cfg, target_harness, on_mismatch, on_partial, override, location, report
            )
        if codex_manifest.is_file():
            return self._load_native_codex_dir(
                codex_manifest, pkg_dir, with_cfg, target_harness, on_mismatch, on_partial, override, location, report
            )
        if npm_pkg.is_file():
            return self._load_npm_pi_or_dsh_dir(
                npm_pkg, pkg_dir, with_cfg, target_harness, on_mismatch, on_partial, override, location, report
            )

        report.error(
            "E_PLUGIN_MANIFEST_MISSING",
            location,
            f"directory {str(pkg_dir)!r} contains no recognized plugin manifest (`plugin.yaml`, `plugin.json`, `.claude-plugin/plugin.json`, `.codex-plugin/plugin.json`, or `package.json`)",
        )
        return None

    def _validate_and_bind_config(
        self,
        plugin_id: str,
        schema: dict[str, dict[str, Any]],
        supplied: dict[str, Any],
        location: str,
        report: DiagnosticReport,
    ) -> tuple[dict[str, Any], frozenset[str]]:
        resolved, sensitive = bind_config(plugin_id, schema, supplied, location, report, require_values=not self._metadata_only)
        if self._metadata_only:
            for key in schema:
                resolved.setdefault(key, "${config." + key + "}")
        return resolved, sensitive

    def _discover_conventional_skills(
        self, pkg_dir: Path, plugin_id: str, resolved_cfg: dict[str, Any], sensitive: frozenset[str], location: str, report: DiagnosticReport
    ) -> list[SkillBundle]:
        skills: list[SkillBundle] = []
        skills_root = pkg_dir / "skills"
        if skills_root.is_dir():
            for child in sorted(skills_root.iterdir()):
                if child.is_dir() and (child / "SKILL.md").is_file():
                    b, _ = parse_skill_dir_or_inline(f"skills/{child.name}", pkg_dir, location, plugin_id, report)
                    if b is not None:
                        interp_content = _interpolate_non_secret_config(
                            b.content, resolved_cfg, sensitive, False, f"{location}.skills[{b.name}]", plugin_id, report
                        )
                        skills.append(
                            SkillBundle(
                                name=b.name,
                                description=b.description,
                                content=interp_content,
                                source_dir=b.source_dir,
                                user_invocable=b.user_invocable,
                                model_invocable=b.model_invocable,
                                compatibility=b.compatibility,
                                x_harness=b.x_harness,
                                origin_plugin=plugin_id,
                            )
                        )
        return skills

    def _load_open_or_hybrid_yaml(
        self,
        manifest_file: Path,
        pkg_dir: Path,
        with_cfg: dict[str, Any],
        target_harness: list[str],
        on_mismatch: str,
        on_partial: str,
        override: bool,
        location: str,
        report: DiagnosticReport,
    ) -> LoadedPluginPackage | None:
        raw = load_yaml(manifest_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            report.error("E_PLUGIN_INVALID", location, f"{manifest_file} must be a YAML mapping")
            return None
        before = len(report.errors)
        if self._schema_validator is not None:
            self._schema_validator(
                raw,
                "https://agent-spec.dev/schemas/plugin.schema.json",
                location,
                report,
                {"$ref": "https://agent-spec.dev/schemas/plugin.schema.json#/$defs/PluginYaml"},
            )
        if len(report.errors) > before:
            return None
        pid = str(raw.get("name") or pkg_dir.name)
        cfg_schema = dict(raw.get("config_schema") or {})
        resolved_cfg, sensitive = self._validate_and_bind_config(pid, cfg_schema, with_cfg, location, report)

        # Skills: declared or auto-discovered under `skills/`
        skills: list[SkillBundle] = []
        if "skills" in raw:
            for idx, item in enumerate(raw.get("skills") or []):
                b, _ = parse_skill_dir_or_inline(item, pkg_dir, f"{location}.skills[{idx}]", pid, report)
                if b:
                    interp_content = _interpolate_non_secret_config(
                        b.content, resolved_cfg, sensitive, False, f"{location}.skills[{b.name}]", pid, report
                    )
                    skills.append(
                        SkillBundle(
                            name=b.name,
                            description=b.description,
                            content=interp_content,
                            source_dir=b.source_dir,
                            user_invocable=b.user_invocable,
                            model_invocable=b.model_invocable,
                            compatibility=b.compatibility,
                            x_harness=b.x_harness,
                            origin_plugin=pid,
                        )
                    )
        else:
            skills = self._discover_conventional_skills(pkg_dir, pid, resolved_cfg, sensitive, location, report)

        mcp_raw = dict(raw.get("mcp") or {})
        if not mcp_raw and (pkg_dir / "mcp.json").is_file():
            mcp_doc = json.loads((pkg_dir / "mcp.json").read_text(encoding="utf-8"))
            mcp_raw = dict(mcp_doc.get("mcpServers") or {})
        mcp_interp = _interpolate_non_secret_config(mcp_raw, resolved_cfg, sensitive, True, f"{location}.mcp", pid, report, typed=True)

        hooks_obj = _load_hooks_field(raw.get("hooks"), pkg_dir)
        overlays = dict(raw.get("x-harness") or {})
        compat = dict(raw.get("compatibility") or {})
        compat_harnesses = dict(compat.get("harnesses") or {})
        for th in target_harness:
            compat_harnesses.setdefault(th, "*")

        return LoadedPluginPackage(
            plugin_id=pid,
            kind="hybrid" if overlays else "open",
            version=raw.get("version"),
            root_dir=pkg_dir,
            dependencies=dict(raw.get("dependencies") or {}),
            config_schema=cfg_schema,
            resolved_config=resolved_cfg,
            sensitive_keys=sensitive,
            compatibility_harnesses=compat_harnesses,
            required_capabilities=tuple(compat.get("required_capabilities") or ()),
            skills=tuple(skills),
            mcp_servers=mcp_interp,
            tools=_interpolate_non_secret_config(dict(raw.get("tools") or {}), resolved_cfg, sensitive, False, f"{location}.tools", pid, report, typed=True),
            hooks=_interpolate_non_secret_config(hooks_obj, resolved_cfg, sensitive, False, f"{location}.hooks", pid, report, typed=True),
            memory=_interpolate_non_secret_config(raw.get("memory"), resolved_cfg, sensitive, False, f"{location}.memory", pid, report, typed=True),
            rag=_interpolate_non_secret_config(raw.get("rag"), resolved_cfg, sensitive, False, f"{location}.rag", pid, report, typed=True),
            guardrails=_interpolate_non_secret_config(
                raw.get("guardrails"), resolved_cfg, sensitive, False, f"{location}.guardrails", pid, report, typed=True
            ),
            agents=tuple(raw.get("agents") or ()),
            platform_facets=_interpolate_non_secret_config({k: raw[k] for k in PLATFORM_FACETS if k in raw}, resolved_cfg, sensitive, False, f"{location}.platform", pid, report, typed=True),
            vendor_overlays=overlays,
            on_mismatch=on_mismatch,
            on_partial_match=on_partial,
            override=override,
        )

    def _load_agent_plugins_json(
        self,
        manifest_file: Path,
        pkg_dir: Path,
        with_cfg: dict[str, Any],
        target_harness: list[str],
        on_mismatch: str,
        on_partial: str,
        override: bool,
        location: str,
        report: DiagnosticReport,
    ) -> LoadedPluginPackage:
        doc = json.loads(manifest_file.read_text(encoding="utf-8"))
        pid = str(doc.get("name") or pkg_dir.name)
        ext = dict((doc.get("extensions") or {}).get("dev.agent-spec") or {})
        openai_ext = (doc.get("extensions") or {}).get("com.openai")
        cfg_schema = dict(ext.get("config_schema") or {})
        resolved_cfg, sensitive = self._validate_and_bind_config(pid, cfg_schema, with_cfg, location, report)
        skills = self._discover_conventional_skills(pkg_dir, pid, resolved_cfg, sensitive, location, report)
        mcp_raw: dict[str, Any] = {}
        if (pkg_dir / "mcp.json").is_file():
            mcp_raw = dict(json.loads((pkg_dir / "mcp.json").read_text(encoding="utf-8")).get("mcpServers") or {})
        contributes = dict(ext.get("contributes") or {})
        hooks_obj = _load_hooks_field(contributes.get("hooks"), pkg_dir)
        overlays = dict(ext.get("x-harness") or {})
        if isinstance(openai_ext, dict):
            overlays.setdefault("codex", {"required": False, **openai_ext})
        compat = dict(ext.get("compatibility") or {})
        compat_harnesses = dict(compat.get("harnesses") or {})
        for th in target_harness:
            compat_harnesses.setdefault(th, "*")
        return LoadedPluginPackage(
            plugin_id=pid,
            kind="hybrid" if overlays else "open",
            version=doc.get("version"),
            root_dir=pkg_dir,
            dependencies=dict(ext.get("dependencies") or {}),
            config_schema=cfg_schema,
            resolved_config=resolved_cfg,
            sensitive_keys=sensitive,
            compatibility_harnesses=compat_harnesses,
            required_capabilities=tuple(compat.get("required_capabilities") or ()),
            skills=tuple(skills),
            mcp_servers=_interpolate_non_secret_config(mcp_raw, resolved_cfg, sensitive, True, f"{location}.mcp", pid, report, typed=True),
            tools=_interpolate_non_secret_config(dict(contributes.get("tools") or {}), resolved_cfg, sensitive, False, f"{location}.tools", pid, report, typed=True),
            hooks=_interpolate_non_secret_config(hooks_obj, resolved_cfg, sensitive, False, f"{location}.hooks", pid, report, typed=True),
            memory=_interpolate_non_secret_config(contributes.get("memory"), resolved_cfg, sensitive, False, f"{location}.memory", pid, report, typed=True),
            rag=_interpolate_non_secret_config(contributes.get("rag"), resolved_cfg, sensitive, False, f"{location}.rag", pid, report, typed=True),
            guardrails=_interpolate_non_secret_config(contributes.get("guardrails"), resolved_cfg, sensitive, False, f"{location}.guardrails", pid, report, typed=True),
            agents=tuple(contributes.get("agents") or ()),
            platform_facets=_interpolate_non_secret_config({k: contributes[k] for k in PLATFORM_FACETS if k in contributes}, resolved_cfg, sensitive, False, f"{location}.platform", pid, report, typed=True),
            vendor_overlays=overlays,
            on_mismatch=on_mismatch,
            on_partial_match=on_partial,
            override=override,
        )

    def _load_native_claude_dir(
        self,
        manifest_file: Path,
        pkg_dir: Path,
        with_cfg: dict[str, Any],
        target_harness: list[str],
        on_mismatch: str,
        on_partial: str,
        override: bool,
        location: str,
        report: DiagnosticReport,
    ) -> LoadedPluginPackage:
        doc = json.loads(manifest_file.read_text(encoding="utf-8"))
        pid = str(doc.get("name") or pkg_dir.name)
        user_cfg = dict(doc.get("userConfig") or {})
        resolved_cfg, sensitive = self._validate_and_bind_config(pid, user_cfg, with_cfg, location, report)
        skills = self._discover_conventional_skills(pkg_dir, pid, resolved_cfg, sensitive, location, report)
        mcp_raw = dict(doc.get("mcpServers") or {}) if isinstance(doc.get("mcpServers"), dict) else {}
        if (pkg_dir / ".mcp.json").is_file():
            mcp_raw.update(json.loads((pkg_dir / ".mcp.json").read_text(encoding="utf-8")).get("mcpServers") or {})
        overlays: dict[str, dict[str, Any]] = {}
        if any(k in doc for k in ("lspServers", "outputStyles", "channels")):
            overlays["claude-code"] = {
                "required": False,
                **{k: doc[k] for k in ("lspServers", "outputStyles", "channels") if k in doc},
            }
        compat_harnesses = {h: "*" for h in target_harness} if target_harness else {}
        return LoadedPluginPackage(
            plugin_id=pid,
            kind="hybrid" if overlays else "open",
            version=doc.get("version"),
            root_dir=pkg_dir,
            hook_dialect="claude-code",
            config_schema=user_cfg,
            resolved_config=resolved_cfg,
            sensitive_keys=sensitive,
            compatibility_harnesses=compat_harnesses,
            skills=tuple(skills),
            mcp_servers=mcp_raw,
            hooks=_load_hooks_field(None, pkg_dir),
            vendor_overlays=overlays,
            on_mismatch=on_mismatch,
            on_partial_match=on_partial,
            override=override,
        )

    def _load_native_codex_dir(
        self,
        manifest_file: Path,
        pkg_dir: Path,
        with_cfg: dict[str, Any],
        target_harness: list[str],
        on_mismatch: str,
        on_partial: str,
        override: bool,
        location: str,
        report: DiagnosticReport,
    ) -> LoadedPluginPackage:
        doc = json.loads(manifest_file.read_text(encoding="utf-8"))
        pid = str(doc.get("name") or pkg_dir.name)
        skills = self._discover_conventional_skills(pkg_dir, pid, with_cfg, frozenset(), location, report)
        overlays: dict[str, dict[str, Any]] = {}
        if "apps" in doc or "interface" in doc:
            overlays["codex"] = {"required": False, **{k: doc[k] for k in ("apps", "interface") if k in doc}}
        return LoadedPluginPackage(
            plugin_id=pid,
            kind="hybrid" if overlays else "open",
            version=doc.get("version"),
            root_dir=pkg_dir,
            hook_dialect="codex",
            resolved_config=with_cfg,
            compatibility_harnesses={h: "*" for h in target_harness} if target_harness else {},
            skills=tuple(skills),
            hooks=_load_hooks_field(None, pkg_dir),
            vendor_overlays=overlays,
            on_mismatch=on_mismatch,
            on_partial_match=on_partial,
            override=override,
        )

    def _load_npm_pi_or_dsh_dir(
        self,
        npm_pkg: Path,
        pkg_dir: Path,
        with_cfg: dict[str, Any],
        target_harness: list[str],
        on_mismatch: str,
        on_partial: str,
        override: bool,
        location: str,
        report: DiagnosticReport,
    ) -> LoadedPluginPackage | None:
        doc = json.loads(npm_pkg.read_text(encoding="utf-8"))
        pid = str(doc.get("name") or pkg_dir.name)
        ver = doc.get("version")
        if "pi" in doc and isinstance(doc["pi"], dict):
            pi_cfg = doc["pi"]
            skills = self._discover_conventional_skills(pkg_dir, pid, with_cfg, frozenset(), location, report)
            ext_paths = list(pi_cfg.get("extensions") or [])
            if not ext_paths and (pkg_dir / "extensions").is_dir():
                ext_paths = ["./extensions"]
            themes = list(pi_cfg.get("themes") or [])
            # Executable TS extensions are strictly Pi-bound (`required: True`); themes alone are enhancing (`required: False`)
            has_exec_ext = bool(ext_paths)
            compat = {h: "*" for h in (target_harness or (["pi", "pi-native"] if has_exec_ext else []))}
            return LoadedPluginPackage(
                plugin_id=pid,
                kind="native" if has_exec_ext else "hybrid",
                version=ver,
                root_dir=pkg_dir,
                native_ecosystem="pi" if has_exec_ext else None,
                resolved_config=with_cfg,
                compatibility_harnesses=compat,
                skills=tuple(skills),
                vendor_overlays={"pi": {"required": has_exec_ext, "extensions": ext_paths, "themes": themes}},
                on_mismatch=on_mismatch,
                on_partial_match=on_partial,
                override=override,
            )
        if "dsh" in doc and isinstance(doc["dsh"], dict):
            dsh_ver_range = str((doc.get("engines") or {}).get("dsh") or "*")
            compat_map = {h: dsh_ver_range for h in (target_harness or ["deepseek-harness"])}
            return LoadedPluginPackage(
                plugin_id=pid,
                kind="native",
                version=ver,
                root_dir=pkg_dir,
                native_ecosystem="deepseek-harness",
                resolved_config=with_cfg,
                compatibility_harnesses=compat_map,
                vendor_overlays={"deepseek-harness": {"required": True, "dsh": doc["dsh"], "engines": doc.get("engines")}},
                on_mismatch=on_mismatch,
                on_partial_match=on_partial,
                override=override,
            )
        report.error("E_NPM_NOT_AGENT_PLUGIN", location, f"{npm_pkg} has neither a `pi` nor a `dsh` manifest field")
        return None


def _load_hooks_field(raw_hooks: Any, root: Path | None) -> dict[str, list[dict[str, Any]]]:
    if isinstance(raw_hooks, dict):
        return dict(raw_hooks.get("events") or raw_hooks.get("hooks") or {})
    if isinstance(raw_hooks, str) and root is not None:
        hp = (root / raw_hooks).resolve()
        if hp.is_file():
            doc = json.loads(hp.read_text(encoding="utf-8"))
            return dict(doc.get("hooks") or doc.get("events") or doc)
    if root is not None:
        for candidate in (root / "hooks.json", root / "hooks" / "hooks.json"):
            if candidate.is_file():
                doc = json.loads(candidate.read_text(encoding="utf-8"))
                return dict(doc.get("hooks") or doc.get("events") or doc)
    return {}
