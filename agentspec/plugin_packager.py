"""Plugin catalog compatibility filtering and multi-ecosystem plugin packaging (`claude-code` / `codex` / `deepseek-harness`)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import yaml  # type: ignore

from .adapters.base import copy_skill_resources
from .compiler import canonicalize_adapter
from .diagnostics import DiagnosticReport, satisfies_semver
from .loader import PluginResolver


def query_compatible_plugins(
    plugin_dirs: list[Path],
    harness_id: str,
    harness_version: str | None = None,
) -> list[dict[str, Any]]:
    """Backend catalog filter: given a selected `harness_id` (and optional version), return matching plugins."""
    canon_harness = canonicalize_adapter(harness_id)
    resolver = PluginResolver(metadata_only=True)
    results: list[dict[str, Any]] = []

    for pdir in sorted(plugin_dirs):
        rep = DiagnosticReport()
        pkg = resolver.resolve_mount(str(pdir.name), pdir.parent, str(pdir), rep)
        fatal_errors = [e for e in rep.errors if e.code != "E_PLUGIN_CONFIG_MISSING"]
        if pkg is None or fatal_errors:
            continue
        compat_map = {canonicalize_adapter(k): v for k, v in pkg.compatibility_harnesses.items()}
        if compat_map and canon_harness not in compat_map:
            continue
        req_range = compat_map.get(canon_harness, "*")
        if harness_version and req_range != "*" and not satisfies_semver(harness_version, req_range):
            continue
        # Reject plugins carrying mandatory native code bound to a different harness
        if any(
            canonicalize_adapter(vh) != canon_harness and ov.get("required", False)
            for vh, ov in pkg.vendor_overlays.items()
        ):
            continue
        results.append(
            {
                "name": pkg.plugin_id,
                "version": pkg.version or "0.1.0",
                "kind": pkg.kind,
                "required_harness_range": req_range,
                "skills": [s.name for s in pkg.skills],
                "mcp_servers": sorted(pkg.mcp_servers.keys()),
            }
        )
    return results


def export_plugin_for_target(
    plugin_dir: Path,
    target: str,
    out_dir: Path,
    *,
    target_harness_version: str | None = None,
) -> list[Path]:
    """Package a portable/DSH/Claude plugin directory into a native `claude-code`, `codex`, or `deepseek-harness` plugin."""
    canon_target = canonicalize_adapter(target)
    rep = DiagnosticReport()
    resolver = PluginResolver(metadata_only=True)
    pkg = resolver.resolve_mount(plugin_dir.name, plugin_dir.parent, str(plugin_dir), rep)
    if pkg is None or rep.errors:
        raise ValueError(f"Failed to load plugin at {plugin_dir}: {[e.message for e in rep.errors]}")

    if (pkg.platform_facets
            or any(k in (pkg.guardrails or {}) for k in ("filters", "filter_policy", "policy"))
            or "store" in (pkg.memory or {})
            or isinstance((pkg.memory or {}).get("provider"), dict)
            or isinstance((pkg.rag or {}).get("provider"), dict)
            or isinstance((pkg.rag or {}).get("reranker"), dict)):
        raise ValueError("Target plugin exporters do not support platform declarations; refusing to drop them")
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    # Copy portable skills
    for sk in pkg.skills:
        sdir = out_dir / "skills" / sk.name
        sdir.mkdir(parents=True, exist_ok=True)
        copy_skill_resources(sk.source_dir, sdir)
        if sk.source_dir and (sk.source_dir / "SKILL.md").is_file():
            shutil.copy2(sk.source_dir / "SKILL.md", sdir / "SKILL.md")
        else:
            (sdir / "SKILL.md").write_text(
                f"---\nname: {sk.name}\ndescription: {sk.description!r}\n---\n\n{sk.content}\n",
                encoding="utf-8",
            )
        written.append(sdir / "SKILL.md")

    if canon_target == "claude-code":
        mcp_file = out_dir / ".mcp.json"
        mcp_clean = {k: {fk: fv for fk, fv in v.items() if fk != "extensions"} for k, v in pkg.mcp_servers.items()}
        mcp_file.write_text(json.dumps({"mcpServers": mcp_clean}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written.append(mcp_file)

        if pkg.hooks:
            hfile = out_dir / "hooks" / "hooks.json"
            hfile.parent.mkdir(parents=True, exist_ok=True)
            hfile.write_text(json.dumps({"hooks": pkg.hooks}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            written.append(hfile)

        cc_manifest: dict[str, Any] = {
            "name": pkg.plugin_id.lstrip("@").replace("/", "-"),
            "version": pkg.version or "0.1.0",
            "skills": "./skills",
            "mcpServers": "./.mcp.json",
        }
        if pkg.hooks:
            cc_manifest["hooks"] = "./hooks/hooks.json"
        if pkg.config_schema:
            cc_manifest["userConfig"] = {
                k: {
                    "type": v.get("type", "string"),
                    "title": v.get("title", k),
                    "description": v.get("description", k),
                    "required": bool(v.get("required", False)),
                    "sensitive": bool(v.get("sensitive", False)),
                }
                for k, v in pkg.config_schema.items()
            }
        if target_harness_version:
            cc_manifest["engines"] = {"claude-code": target_harness_version}
        mpath = out_dir / ".claude-plugin" / "plugin.json"
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps(cc_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written.append(mpath)
        return written

    if canon_target == "codex":
        mpath = out_dir / "mcp.json"
        mpath.write_text(
            json.dumps(
                {"$schema": "https://agent-plugins.org/schemas/1.1.0/mcp.schema.json", "mcpServers": pkg.mcp_servers},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        written.append(mpath)
        pjson = out_dir / "plugin.json"
        pjson.write_text(
            json.dumps(
                {
                    "$schema": "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json",
                    "name": pkg.plugin_id.lstrip("@").replace("/", "-"),
                    "version": pkg.version or "0.1.0",
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        written.append(pjson)
        return written

    if canon_target == "deepseek-harness":
        insert_rows: list[dict[str, Any]] = []
        if pkg.skills:
            insert_rows.append(
                {
                    "id": f"{pkg.plugin_id}-skills",
                    "name": "@deepseek-ai/dsh-skill-filesystem",
                    "config": {"customSkillDirs": ["./skills"]},
                }
            )
        for sname, scfg in pkg.mcp_servers.items():
            insert_rows.append(
                {
                    "id": f"{pkg.plugin_id}-mcp-{sname}",
                    "name": "@deepseek-ai/dsh-mcp-client",
                    "config": {"serverName": sname, "transport": scfg.get("type", "stdio"), **{k: v for k, v in scfg.items() if k not in ("type", "extensions")}},
                }
            )
        if pkg.hooks:
            hfile = out_dir / "hooks" / "hooks.json"
            hfile.parent.mkdir(parents=True, exist_ok=True)
            hfile.write_text(json.dumps({"hooks": pkg.hooks}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            written.append(hfile)
            insert_rows.append(
                {
                    "id": f"{pkg.plugin_id}-hooks",
                    "name": "@deepseek-ai/dsh-hooks-claude-code",
                    "config": {"configPath": "./hooks/hooks.json"},
                }
            )
        patch_file = out_dir / "cordis.patch.yml"
        patch_file.write_text(yaml.safe_dump([{"insert": insert_rows}], allow_unicode=True, sort_keys=False), encoding="utf-8")
        written.append(patch_file)

        dsh_range = target_harness_version or pkg.compatibility_harnesses.get("deepseek-harness", ">=0.1.0")
        pkg_json = out_dir / "package.json"
        pkg_json.write_text(
            json.dumps(
                {
                    "name": pkg.plugin_id if pkg.plugin_id.startswith("@") else f"@agentspec/{pkg.plugin_id}",
                    "version": pkg.version or "0.1.0",
                    "type": "module",
                    "engines": {"node": ">=22.19", "dsh": dsh_range},
                    "peerDependencies": {"@deepseek-ai/cordis": "*"},
                    "dsh": {"manifestVersion": 1, "bundle": {"patch": "./cordis.patch.yml"}},
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        written.append(pkg_json)
        return written

    raise ValueError(f"Unsupported plugin export target: {target!r}")
