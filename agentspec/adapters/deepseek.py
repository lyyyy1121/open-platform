"""DeepSeek Harness (`deepseek-harness` / `dsh`) Cordis Preset & Overlay Adapter."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml  # type: ignore

from ..execution import mark_bundle, process_environment
from ..bridge import HarnessBridge
from ..types import AgentPlan, ExecutorEvent, HarnessCapabilities, HostReadiness, StagedBundle
from .base import (
    Executor,
    HarnessAdapter,
    copy_or_emit_skills,
    expand_mount_placeholders,
    write_executable,
)
from .claude_code import _CLAUDE_HOOK_SHIM


class DeepSeekHarnessExecutor(Executor):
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
        return [ExecutorEvent(kind="turn_complete", text=res.stdout.strip() or res.stderr.strip())]


class DeepSeekHarnessAdapter(HarnessAdapter):
    capabilities = HarnessCapabilities(
        adapter_id="deepseek-harness",
        aliases=("dsh", "deepseek"),
        integration_mode="cordis-bundle",
        handles_tools_internally=True,
        model_prefixes=None,
        supports_custom_gateway=True,
        mcp_transports=("stdio", "streamable-http"),
        supports_native_mcp_hooks=True,
        supports_llm_phase_hooks=True,  # via Cordis `agent/request` & `agent/pre-step` waterfalls
        supports_ask_elicitation=True,
        supports_native_subagents=True,  # native `spawn`, `codex`, `claude-code`, `acp` subagent providers!
        native_plugin_format="dsh-bundle",
        min_recommended_version="0.1.0",
        trace_fidelity="full_whitebox",
    )

    def probe_host(self) -> HostReadiness:
        dsh_bin = shutil.which("dsh")
        workspace_dsh = Path("/Users/von/workspace/deepseek-harness/package.json")
        has_auth = any(bool(os.environ.get(k)) for k in ("DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"))
        if dsh_bin:
            return HostReadiness(
                adapter_id="deepseek-harness",
                binary_name="dsh",
                binary_path=dsh_bin,
                detected_version="0.1.0",
                auth_ready=has_auth,
                status="ready" if has_auth else "needs-auth",
                detail="dsh CLI on PATH",
            )
        if workspace_dsh.is_file():
            doc = json.loads(workspace_dsh.read_text(encoding="utf-8"))
            ver = str(doc.get("version") or "0.1.0")
            return HostReadiness(
                adapter_id="deepseek-harness",
                binary_name="pnpm dsh",
                binary_path=str(workspace_dsh.parent),
                detected_version=ver,
                auth_ready=has_auth,
                status="ready" if has_auth else "needs-auth",
                detail=f"source checkout v{ver}",
            )
        return HostReadiness(
            adapter_id="deepseek-harness",
            binary_name="dsh",
            binary_path=None,
            detected_version=None,
            auth_ready=False,
            status="binary-missing",
            detail="`dsh` binary not found on PATH",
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
        preset_dir = out_dir / "presets" / plan.name
        preset_dir.mkdir(parents=True, exist_ok=True)
        data_dir = out_dir / ".plugin-data"
        data_dir.mkdir(exist_ok=True)
        generated: list[Path] = []

        # 1. Skills -> skills/<name>/SKILL.md
        generated.extend(copy_or_emit_skills(plan, out_dir / "skills"))

        # 2. Hooks -> hooks/hooks.json (consumed by `@deepseek-ai/dsh-hooks-claude-code`)
        hooks_events: dict[str, list[dict[str, Any]]] = {k: list(v) for k, v in plan.hooks_events.items()}
        if plan.policies:
            shim = write_executable(out_dir / "hooks" / "dsh_hook_shim.py", _CLAUDE_HOOK_SHIM)
            generated.append(shim)
            shim_entry = {"hooks": [{"type": "command", "command": f"python3 {shim}"}]}
            for ev in ("UserPromptSubmit", "PreToolUse", "PostToolUse"):
                hooks_events.setdefault(ev, []).insert(0, shim_entry)
        hooks_file = out_dir / "hooks" / "hooks.json"
        hooks_file.parent.mkdir(parents=True, exist_ok=True)
        hooks_file.write_text(json.dumps({"hooks": hooks_events}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        generated.append(hooks_file)

        # 3. Preset metadata (`preset.yml`) + Agent-Plane Cordis tree (`agent.cordis.yml`)
        preset_yml = preset_dir / "preset.yml"
        preset_yml.write_text(
            yaml.safe_dump({"name": plan.name, "description": plan.description or plan.name, "order": 1}, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        generated.append(preset_yml)

        cordis_rows: list[dict[str, Any]] = [
            {
                "id": "persona",
                "name": "@deepseek-ai/dsh-persona",
                "config": {"prefix": plan.instructions.strip() or f"You are {plan.name}."},
            },
            {"id": "tool-bash", "name": "@deepseek-ai/dsh-tool-bash"},
            {"id": "tool-fs", "name": "@deepseek-ai/dsh-tool-fs"},
            {
                "id": "skill-filesystem",
                "name": "@deepseek-ai/dsh-skill-filesystem",
                "config": {
                    "includeDefaultRoots": not plan.hermetic,
                    "customSkillDirs": [str(out_dir / "skills")],
                },
            },
            {"id": "tool-skill", "name": "@deepseek-ai/dsh-tool-skill"},
        ]

        # Mount each external MCP server as a `@deepseek-ai/dsh-mcp-client` row
        for m in plan.mcp_servers:
            if not m.via_gateway:
                cfg = expand_mount_placeholders(dict(m.config), out_dir, data_dir)
                cfg.pop("extensions", None)
                mcp_cfg: dict[str, Any] = {"serverName": m.name, "transport": m.transport}
                if m.transport == "stdio":
                    mcp_cfg["command"] = cfg["command"]
                    if cfg.get("args"):
                        mcp_cfg["args"] = cfg["args"]
                    if cfg.get("env"):
                        mcp_cfg["env"] = cfg["env"]
                else:
                    mcp_cfg["url"] = cfg["url"]
                cordis_rows.append({"id": f"mcp-{m.name}", "name": "@deepseek-ai/dsh-mcp-client", "config": mcp_cfg})

        if plan.requires_runtime_bridge:
            cordis_rows.append(
                {
                    "id": "mcp-agentspec-bridge",
                    "name": "@deepseek-ai/dsh-mcp-client",
                    "config": {
                        "serverName": "agentspec-bridge",
                        "transport": "streamable-http",
                        "url": f"{bridge_url}/mcp" if bridge_url else "http://127.0.0.1:0/mcp",
                        "headers": {"Authorization": f"Bearer {bridge_token or '${AGENTSPEC_BRIDGE_TOKEN}'}"},
                    },
                }
            )

        if hooks_events:
            cordis_rows.append(
                {
                    "id": "hooks-bridge",
                    "name": "@deepseek-ai/dsh-hooks-claude-code",
                    "config": {"configPath": str(hooks_file)},
                }
            )

        # Native DSH sub-agent provider projection (`spawn` / `codex` / `claude-code`)
        native_provider_map = {"deepseek-harness": "spawn", "codex": "codex", "claude-code": "claude-code"}
        for deleg in plan.delegations:
            if deleg.plan.adapter_id in native_provider_map and deleg.isolation == "shared":
                cordis_rows.append(
                    {
                        "id": f"subagent-{deleg.name}",
                        "name": "@deepseek-ai/dsh-tool-subagent",
                        "config": {
                            "provider": native_provider_map[deleg.plan.adapter_id],
                            "toolName": deleg.name,
                            "backgroundMode": "continuable" if deleg.mode == "async" else "one-shot",
                        },
                    }
                )

        for extra_row in plan.active_vendor_overlay.get("cordis") or []:
            if isinstance(extra_row, dict):
                cordis_rows.append(extra_row)

        agent_cordis = preset_dir / "agent.cordis.yml"
        agent_cordis.write_text(yaml.safe_dump(cordis_rows, allow_unicode=True, sort_keys=False), encoding="utf-8")
        generated.append(agent_cordis)

        # 4. Host-plane profile overlay (`host.overlay.cordis.yml`) binding model route
        host_patches: list[dict[str, Any]] = []
        if plan.default_model and plan.default_model.get("name"):
            raw_m = str(plan.default_model["name"])
            prov, _, mslug = raw_m.partition("/")
            host_patches.append(
                {
                    "replace": "agent-default-model",
                    "entry": {
                        "id": "agent-default-model",
                        "name": "@deepseek-ai/dsh-agent-default-model",
                        "config": {"provider": prov or "deepseek-official", "model": mslug or raw_m},
                    },
                }
            )
        overlay_file = out_dir / "host.overlay.cordis.yml"
        overlay_file.write_text(yaml.safe_dump(host_patches, allow_unicode=True, sort_keys=False), encoding="utf-8")
        generated.append(overlay_file)

        cmd = ["dsh", "--profile", "headless", "--patch", str(overlay_file)]
        env: dict[str, str] = {"DSH_HOME": str(out_dir / ".dsh-home")}
        if bridge_url:
            env["AGENTSPEC_HOOK_URL"] = f"{bridge_url}/hooks/evaluate"
        if bridge_token:
            env["AGENTSPEC_BRIDGE_TOKEN"] = bridge_token

        run_sh = write_executable(
            out_dir / "run.sh",
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            f"export DSH_HOME={json.dumps(str(out_dir / '.dsh-home'))}\n"
            + "exec "
            + " ".join(json.dumps(c) for c in cmd)
            + ' "$@"\n',
        )
        generated.append(run_sh)

        return mark_bundle(plan, StagedBundle(
            adapter_id="deepseek-harness",
            agent_name=plan.name,
            bundle_dir=out_dir,
            entrypoint_script=run_sh,
            generated_files=tuple(generated),
            launch_command=tuple(cmd),
            env=env,
        ))

    def _build_live_executor(self, plan: AgentPlan, staged: StagedBundle) -> Executor:
        return DeepSeekHarnessExecutor(plan, staged)
