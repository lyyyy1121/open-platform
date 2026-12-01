"""Claude Code (`claude-code` / `claude-sdk`) HarnessAdapter."""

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

_CLAUDE_HOOK_SHIM = """#!/usr/bin/env python3
import json, os, sys, urllib.request

payload = json.loads(sys.stdin.read() or "{}")
hook_url = os.environ.get("AGENTSPEC_HOOK_URL", "")
token = os.environ.get("AGENTSPEC_BRIDGE_TOKEN", "")
event = payload.get("hook_event_name", "PreToolUse")
phase_map = {"UserPromptSubmit": "request", "PreToolUse": "tool_call", "PostToolUse": "tool_result"}
phase = phase_map.get(event, "tool_call")

if not hook_url:
    sys.exit(0)

req = urllib.request.Request(
    hook_url,
    data=json.dumps({
        "phase": phase,
        "tool_name": payload.get("tool_name"),
        "tool_input": payload.get("tool_input"),
        "tool_response": payload.get("tool_response"),
        "prompt": payload.get("prompt", ""),
    }).encode("utf-8"),
    headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
)
try:
    with urllib.request.urlopen(req, timeout=30) as resp:
        dec = json.loads(resp.read().decode("utf-8"))
except Exception as exc:
    if phase in ("request", "tool_call"):
        print(json.dumps({"decision": "block", "reason": f"Fail-closed bridge error: {exc}"}))
    sys.exit(0)

action = dec.get("action", "allow")
if event == "PreToolUse":
    if action in ("deny", "ask"):
        out = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "ask" if action == "ask" else "deny",
                "permissionDecisionReason": dec.get("reason", "Blocked by AgentSpec guardrail"),
            }
        }
        print(json.dumps(out))
    elif action == "redirect" and dec.get("updated_args"):
        out = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "updatedInput": dec["updated_args"],
            }
        }
        print(json.dumps(out))
elif action == "deny":
    print(json.dumps({"decision": "block", "reason": dec.get("reason", "Blocked by AgentSpec guardrail")}))
"""


class ClaudeCodeExecutor(Executor):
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
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            itype = item.get("type")
            if itype == "assistant":
                for block in (item.get("message") or {}).get("content") or []:
                    if block.get("type") == "text":
                        events.append(ExecutorEvent(kind="text", text=block.get("text", "")))
                    elif block.get("type") == "tool_use":
                        events.append(
                            ExecutorEvent(
                                kind="tool_call",
                                tool_call_id=block.get("id", ""),
                                tool_name=block.get("name", ""),
                                tool_args=dict(block.get("input") or {}),
                            )
                        )
            elif itype == "result":
                events.append(
                    ExecutorEvent(
                        kind="turn_complete",
                        text=str(item.get("result", "")),
                        usage=dict(item.get("usage") or {}),
                    )
                )
        if not events:
            events.append(ExecutorEvent(kind="turn_complete", text=res.stdout.strip() or res.stderr.strip()))
        return events


class ClaudeCodeAdapter(HarnessAdapter):
    capabilities = HarnessCapabilities(
        adapter_id="claude-code",
        aliases=("claude", "claude-sdk"),
        integration_mode="sdk-cli",
        handles_tools_internally=True,
        model_prefixes=("anthropic/", "databricks/"),
        supports_custom_gateway=True,
        mcp_transports=("stdio", "streamable-http", "sse"),
        supports_native_mcp_hooks=True,
        supports_llm_phase_hooks=False,
        supports_ask_elicitation=True,
        supports_native_subagents=True,
        native_plugin_format="claude-plugin",
        min_recommended_version="2.1.0",
        trace_fidelity="bridged_events",
    )

    def probe_host(self) -> HostReadiness:
        return probe_cli_binary(
            "claude-code",
            "claude",
            version_args=("--version",),
            auth_env_vars=("ANTHROPIC_API_KEY",),
            auth_files=(Path.home() / ".claude.json", Path.home() / ".claude" / ".credentials.json"),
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
        data_dir = out_dir / ".plugin-data"
        data_dir.mkdir(exist_ok=True)
        generated: list[Path] = []

        # 1. User instructions -> AGENTS.md
        agents_md = out_dir / "AGENTS.md"
        agents_md.write_text(plan.instructions.strip() + "\n", encoding="utf-8")
        generated.append(agents_md)

        # 2. Skills -> skills/<name>/SKILL.md
        generated.extend(copy_or_emit_skills(plan, out_dir / "skills"))

        # 3. Same-harness native sub-agents -> agents/<name>.md
        native_agent_paths: list[str] = []
        for deleg in plan.delegations:
            if deleg.strategy == "native_projection":
                apath = out_dir / "agents" / f"{deleg.name}.md"
                apath.parent.mkdir(parents=True, exist_ok=True)
                sub_model = (deleg.plan.default_model or {}).get("name", "")
                model_slug = sub_model.split("/", 1)[-1] if "/" in sub_model else sub_model
                lines = ["---", f"name: {deleg.name}", f"description: {deleg.plan.description!r}"]
                if model_slug:
                    lines.append(f"model: {model_slug}")
                lines.extend(["---", "", deleg.plan.instructions.strip(), ""])
                apath.write_text("\n".join(lines), encoding="utf-8")
                generated.append(apath)
                native_agent_paths.append(f"./agents/{deleg.name}.md")

        # 4. MCP config (.mcp.json) + HarnessBridge endpoint
        mcp_servers: dict[str, Any] = {}
        for m in plan.mcp_servers:
            if not m.via_gateway:
                cfg = expand_mount_placeholders(dict(m.config), out_dir, data_dir)
                cfg.pop("extensions", None)
                mcp_servers[m.name] = cfg
        if plan.requires_runtime_bridge:
            mcp_servers["agentspec-bridge"] = {
                "type": "streamable-http",
                "url": f"{bridge_url}/mcp" if bridge_url else "${AGENTSPEC_BRIDGE_MCP_URL}",
                "headers": {"Authorization": f"Bearer {bridge_token or '${AGENTSPEC_BRIDGE_TOKEN}'}"},
            }
        mcp_file = out_dir / ".mcp.json"
        mcp_file.write_text(json.dumps({"mcpServers": mcp_servers}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        generated.append(mcp_file)

        # 5. Hooks (user compatibility hooks + GuardrailEngine IPC shim)
        hooks_events: dict[str, list[dict[str, Any]]] = {k: list(v) for k, v in plan.hooks_events.items()}
        if plan.policies:
            shim_path = write_executable(out_dir / "hooks" / "claude_hook_shim.py", _CLAUDE_HOOK_SHIM)
            generated.append(shim_path)
            shim_entry = {"hooks": [{"type": "command", "command": f"python3 {shim_path}"}]}
            for ev in ("UserPromptSubmit", "PreToolUse", "PostToolUse"):
                hooks_events.setdefault(ev, []).insert(0, shim_entry)
        hooks_json = out_dir / "hooks" / "hooks.json"
        hooks_json.parent.mkdir(parents=True, exist_ok=True)
        hooks_json.write_text(json.dumps({"hooks": hooks_events}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        generated.append(hooks_json)

        # 6. `.claude-plugin/plugin.json` manifest (+ optional `lspServers` vendor overlay)
        claude_manifest: dict[str, Any] = {
            "name": plan.name.lower().replace("_", "-"),
            "version": plan.version,
            "description": plan.description,
            "skills": "./skills",
            "hooks": "./hooks/hooks.json",
            "mcpServers": "./.mcp.json",
        }
        if native_agent_paths:
            claude_manifest["agents"] = native_agent_paths
        if "lspServers" in plan.active_vendor_overlay:
            claude_manifest["lspServers"] = plan.active_vendor_overlay["lspServers"]
        manifest_path = out_dir / ".claude-plugin" / "plugin.json"
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(claude_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        generated.append(manifest_path)

        # 7. Launch command & script
        model_id = (plan.default_model or {}).get("name", "")
        bare_model = model_id.split("/", 1)[-1] if model_id.startswith("anthropic/") else model_id
        cmd = [
            "claude",
            "--print",
            "--output-format",
            "stream-json",
            "--verbose",
            "--plugin-dir",
            str(out_dir),
            "--mcp-config",
            str(mcp_file),
            "--append-system-prompt",
            plan.instructions.strip() or f"Agent {plan.name}",
        ]
        if plan.hermetic:
            cmd.extend(["--setting-sources", ""])
        if bare_model:
            cmd.extend(["--model", bare_model])

        env: dict[str, str] = {}
        if plan.retry.get("max_retries") is not None:
            env["CLAUDE_CODE_MAX_RETRIES"] = str(plan.retry["max_retries"])
        if bridge_url:
            env["AGENTSPEC_HOOK_URL"] = f"{bridge_url}/hooks/evaluate"
        if bridge_token:
            env["AGENTSPEC_BRIDGE_TOKEN"] = bridge_token

        run_sh = write_executable(
            out_dir / "run.sh",
            "#!/usr/bin/env bash\nset -euo pipefail\nexec "
            + " ".join(json.dumps(part) for part in cmd)
            + ' "$@"\n',
        )
        generated.append(run_sh)

        return mark_bundle(plan, StagedBundle(
            adapter_id="claude-code",
            agent_name=plan.name,
            bundle_dir=out_dir,
            entrypoint_script=run_sh,
            generated_files=tuple(generated),
            launch_command=tuple(cmd),
            env=env,
        ))

    def _build_live_executor(self, plan: AgentPlan, staged: StagedBundle) -> Executor:
        return ClaudeCodeExecutor(plan, staged)
