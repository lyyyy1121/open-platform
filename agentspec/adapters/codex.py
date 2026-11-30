"""OpenAI Codex (`codex`) HarnessAdapter."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from ..execution import mark_bundle, process_environment
from ..bridge import HarnessBridge
from ..types import AgentPlan, ExecutorEvent, HarnessCapabilities, HostReadiness, StagedBundle
from .base import (
    Executor,
    HarnessAdapter,
    copy_or_emit_skills,
    expand_mount_placeholders,
    probe_cli_binary,
    write_executable,
)

_CODEX_HOOK_SHIM = """#!/usr/bin/env python3
import json, os, sys, urllib.request

payload = json.loads(sys.stdin.read() or "{}")
hook_url = os.environ.get("AGENTSPEC_HOOK_URL", "")
token = os.environ.get("AGENTSPEC_BRIDGE_TOKEN", "")
event = payload.get("hookEventName") or payload.get("hook_event_name") or "PreToolUse"
phase_map = {"UserPromptSubmit": "request", "PreToolUse": "tool_call", "PostToolUse": "tool_result"}
phase = phase_map.get(event, "tool_call")

if not hook_url:
    print(json.dumps({"continue": True}))
    sys.exit(0)

req = urllib.request.Request(
    hook_url,
    data=json.dumps({
        "phase": phase,
        "tool_name": payload.get("toolName") or payload.get("tool_name"),
        "tool_input": payload.get("toolInput") or payload.get("tool_input"),
        "tool_response": payload.get("toolResponse") or payload.get("tool_response"),
        "prompt": payload.get("prompt", ""),
    }).encode("utf-8"),
    headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
)
try:
    with urllib.request.urlopen(req, timeout=30) as resp:
        dec = json.loads(resp.read().decode("utf-8"))
except Exception as exc:
    if phase in ("request", "tool_call"):
        print(json.dumps({"continue": True, "decision": "block", "reason": f"Fail-closed bridge error: {exc}"}))
    else:
        print(json.dumps({"continue": True}))
    sys.exit(0)

if dec.get("action") in ("deny", "ask"):
    print(json.dumps({"continue": True, "decision": "block", "reason": dec.get("reason", "Blocked by AgentSpec guardrail")}))
else:
    print(json.dumps({"continue": True}))
"""


def _toml_quote(val: str) -> str:
    return json.dumps(val, ensure_ascii=False)


def _render_codex_config_toml(plan: AgentPlan, mcp_entries: dict[str, dict[str, Any]]) -> str:
    lines: list[str] = ["# Auto-generated hermetic Codex configuration (AgentSpec v0.1)"]
    if plan.default_model:
        mname = str(plan.default_model.get("name", ""))
        bare = mname.split("/", 1)[-1] if mname.startswith("openai/") else mname
        if bare:
            lines.append(f"model = {_toml_quote(bare)}")
        effort = plan.default_model.get("modelParams", {}).get("reasoning_effort", plan.default_model.get("reasoning_effort"))
        if effort:
            lines.append(f"model_reasoning_effort = {_toml_quote(str(effort))}")
    if plan.sandbox.get("type", "none") == "none":
        lines.append('sandbox_mode = "danger-full-access"')
    else:
        lines.append("# Requested sandbox is unsupported; this bundle cannot be launched.")
    lines.append("")

    for sname, cfg in mcp_entries.items():
        lines.append(f"[mcp_servers.{_toml_quote(sname)}]")
        if cfg.get("type") == "stdio":
            lines.append(f"command = {_toml_quote(str(cfg['command']))}")
            if cfg.get("args"):
                args_str = ", ".join(_toml_quote(str(a)) for a in cfg["args"])
                lines.append(f"args = [{args_str}]")
            if cfg.get("cwd"):
                lines.append(f"cwd = {_toml_quote(str(cfg['cwd']))}")
        else:
            lines.append(f"url = {_toml_quote(str(cfg['url']))}")
        if cfg.get("allowed_tools") is not None:
            en_str = ", ".join(_toml_quote(str(t)) for t in cfg["allowed_tools"])
            lines.append(f"enabled_tools = [{en_str}]")
        if cfg.get("headers"):
            lines.append(f"[mcp_servers.{_toml_quote(sname)}.http_headers]")
            for key, value in cfg["headers"].items():
                lines.append(f"{_toml_quote(str(key))} = {_toml_quote(str(value))}")
        if cfg.get("env") and isinstance(cfg["env"], dict):
            lines.append(f"[mcp_servers.{_toml_quote(sname)}.env]")
            for ek, ev in cfg["env"].items():
                lines.append(f"{_toml_quote(str(ek))} = {_toml_quote(str(ev))}")
        lines.append("")

    for deleg in plan.delegations:
        if deleg.strategy == "native_projection":
            lines.append(f"[agents.{_toml_quote(deleg.name)}]")
            lines.append(f"description = {_toml_quote(deleg.plan.description or deleg.name)}")
            lines.append("")

    return "\n".join(lines) + "\n"


class CodexExecutor(Executor):
    def __init__(self, plan: AgentPlan, staged: StagedBundle) -> None:
        self._plan = plan
        self._staged = staged

    def run_turn(self, prompt: str, *, bridge: HarnessBridge | None = None) -> list[ExecutorEvent]:
        env = process_environment(self._staged.env)
        if bridge is not None:
            env["AGENTSPEC_HOOK_URL"] = bridge.hook_url
            env["AGENTSPEC_BRIDGE_TOKEN"] = bridge.auth_token
        cmd = [*self._staged.launch_command, prompt]
        res = subprocess.run(cmd, cwd=self._staged.bundle_dir, env=env, capture_output=True, text=True, check=True, timeout=self._plan.timeout)  # noqa: S603
        events: list[ExecutorEvent] = []
        for line in res.stdout.splitlines():
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("type") == "item.completed":
                item = ev.get("item") or {}
                if item.get("type") == "agent_message":
                    events.append(ExecutorEvent(kind="text", text=str(item.get("text", ""))))
            elif ev.get("type") == "turn.completed":
                events.append(ExecutorEvent(kind="turn_complete", usage=dict(ev.get("usage") or {})))
        if not events:
            events.append(ExecutorEvent(kind="turn_complete", text=res.stdout.strip() or res.stderr.strip()))
        return events


class CodexAdapter(HarnessAdapter):
    capabilities = HarnessCapabilities(
        adapter_id="codex",
        aliases=("codex-cli",),
        integration_mode="sdk-cli",
        handles_tools_internally=True,
        model_prefixes=("openai/", "databricks/"),
        supports_custom_gateway=True,
        mcp_transports=("stdio", "streamable-http"),
        supports_native_mcp_hooks=True,
        supports_llm_phase_hooks=False,
        supports_ask_elicitation=True,
        supports_native_subagents=True,
        native_plugin_format="codex-plugin",
        min_recommended_version="0.19.0",
        trace_fidelity="bridged_events",
    )

    def probe_host(self) -> HostReadiness:
        return probe_cli_binary(
            "codex",
            "codex",
            version_args=("--version",),
            auth_env_vars=("OPENAI_API_KEY",),
            auth_files=(Path.home() / ".codex" / "auth.json",),
        )

    def stage(
        self,
        plan: AgentPlan,
        out_dir: Path,
        *,
        bridge_url: str | None = None,
        bridge_token: str | None = None,
    ) -> StagedBundle:
        out_dir.mkdir(parents=True, exist_ok=True)
        codex_home = out_dir / ".codex-home"
        codex_home.mkdir(exist_ok=True)
        data_dir = out_dir / ".plugin-data"
        data_dir.mkdir(exist_ok=True)
        generated: list[Path] = []

        # 1. Instructions -> AGENTS.md
        agents_md = out_dir / "AGENTS.md"
        agents_md.write_text(plan.instructions.strip() + "\n", encoding="utf-8")
        generated.append(agents_md)

        # 2. Skills -> skills/<name>/SKILL.md (and linked under CODEX_HOME/skills)
        generated.extend(copy_or_emit_skills(plan, out_dir / "skills"))
        copy_or_emit_skills(plan, codex_home / "skills")

        # 3. MCP servers -> mcp.json (Agent Plugins 1.1.0) + codex_home/config.toml
        mcp_for_toml: dict[str, dict[str, Any]] = {}
        mcp_for_json: dict[str, Any] = {}
        for m in plan.mcp_servers:
            if not m.via_gateway:
                mcp_for_json[m.name] = dict(m.config)
                cfg = expand_mount_placeholders(dict(m.config), out_dir, data_dir)
                toml_entry = dict(cfg)
                if m.allowed_tools is not None:
                    toml_entry["allowed_tools"] = list(m.allowed_tools)
                mcp_for_toml[m.name] = toml_entry

        if plan.requires_runtime_bridge:
            mcp_for_toml["agentspec-bridge"] = {
                "type": "streamable-http",
                "url": f"{bridge_url}/mcp" if bridge_url else "http://127.0.0.1:0/mcp",
                "headers": {"Authorization": f"Bearer {bridge_token or '${AGENTSPEC_BRIDGE_TOKEN}'}"},
            }

        mcp_json = out_dir / "mcp.json"
        mcp_json.write_text(
            json.dumps(
                {
                    "$schema": "https://agent-plugins.org/schemas/1.1.0/mcp.schema.json",
                    "mcpServers": mcp_for_json,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        generated.append(mcp_json)

        config_toml = codex_home / "config.toml"
        config_toml.write_text(_render_codex_config_toml(plan, mcp_for_toml), encoding="utf-8")
        generated.append(config_toml)

        # 4. Hooks -> hooks/hooks.json + codex_hook_shim.py
        hooks_events: dict[str, list[dict[str, Any]]] = {k: list(v) for k, v in plan.hooks_events.items()}
        if plan.policies:
            shim = write_executable(out_dir / "hooks" / "codex_hook_shim.py", _CODEX_HOOK_SHIM)
            generated.append(shim)
            entry = {"hooks": [{"type": "command", "command": f"python3 {shim}"}]}
            for ev in ("UserPromptSubmit", "PreToolUse", "PostToolUse"):
                hooks_events.setdefault(ev, []).insert(0, entry)
        hooks_file = out_dir / "hooks" / "hooks.json"
        hooks_file.parent.mkdir(parents=True, exist_ok=True)
        hooks_file.write_text(json.dumps({"hooks": hooks_events}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        generated.append(hooks_file)

        # 5. Agent Plugins 1.1.0 root `plugin.json` with `extensions["com.openai"]` (matches codex-rs!)
        openai_ext: dict[str, Any] = {"hooks": "./hooks/hooks.json"}
        if "apps" in plan.active_vendor_overlay:
            openai_ext["apps"] = plan.active_vendor_overlay["apps"]
        plugin_doc = {
            "$schema": "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json",
            "name": plan.name.lower().replace("_", "-"),
            "version": plan.version,
            "description": plan.description,
            "extensions": {"com.openai": openai_ext},
        }
        pjson = out_dir / "plugin.json"
        pjson.write_text(json.dumps(plugin_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        generated.append(pjson)

        cmd = ["codex", "exec", "--json", "-C", str(out_dir)]
        env: dict[str, str] = {"CODEX_HOME": str(codex_home)}
        if plan.retry.get("max_retries") is not None:
            env["OPENAI_MAX_RETRIES"] = str(plan.retry["max_retries"])
        if bridge_url:
            env["AGENTSPEC_HOOK_URL"] = f"{bridge_url}/hooks/evaluate"
        if bridge_token:
            env["AGENTSPEC_BRIDGE_TOKEN"] = bridge_token

        run_sh = write_executable(
            out_dir / "run.sh",
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            f"export CODEX_HOME={json.dumps(str(codex_home))}\n"
            + "exec "
            + " ".join(json.dumps(c) for c in cmd)
            + ' "$@"\n',
        )
        generated.append(run_sh)

        return mark_bundle(plan, StagedBundle(
            adapter_id="codex",
            agent_name=plan.name,
            bundle_dir=out_dir,
            entrypoint_script=run_sh,
            generated_files=tuple(generated),
            launch_command=tuple(cmd),
            env=env,
        ))

    def _build_live_executor(self, plan: AgentPlan, staged: StagedBundle) -> Executor:
        return CodexExecutor(plan, staged)
