"""Pi Coding Agent (`pi`) HarnessAdapter."""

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

_PI_BRIDGE_EXTENSION_TS = """// Auto-generated AgentSpec v0.1 Bridge Extension for Pi (`pi.registerTool` + `tool_call` guardrail hook)
export default async function agentSpecBridge(pi: any) {
  const bridgeUrl = process.env.AGENTSPEC_BRIDGE_URL;
  const token = process.env.AGENTSPEC_BRIDGE_TOKEN || "";

  async function postBridge(path: string, body: unknown): Promise<any> {
    if (!bridgeUrl) return null;
    const resp = await fetch(`${bridgeUrl}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Authorization": `Bearer ${token}` },
      body: JSON.stringify(body),
    });
    return await resp.json();
  }

  // Gate Pi built-in tools (`read`, `write`, `edit`, `bash`) through host GuardrailEngine
  pi.on("tool_call", async (event: any) => {
    const dec = await postBridge("/hooks/evaluate", {
      phase: "tool_call",
      tool_name: event.toolName,
      tool_input: event.input,
    });
    if (dec && (dec.action === "deny" || dec.action === "ask")) {
      return { block: true, reason: dec.reason || "Blocked by AgentSpec guardrail" };
    }
    if (dec && dec.action === "redirect" && dec.updated_args) {
      Object.assign(event.input, dec.updated_args);
    }
  });

  // Dynamically discover and register platform tools (Memory, RAG, Functions, Cross-Harness SubAgents)
  if (bridgeUrl) {
    const listResp = await postBridge("/mcp", { jsonrpc: "2.0", id: 1, method: "tools/list", params: {} });
    const tools = listResp?.result?.tools || [];
    for (const t of tools) {
      pi.registerTool({
        name: t.name,
        label: t.name,
        description: t.description,
        parameters: t.inputSchema,
        async execute(_id: string, params: Record<string, unknown>) {
          const callResp = await postBridge("/mcp", {
            jsonrpc: "2.0",
            id: 2,
            method: "tools/call",
            params: { name: t.name, arguments: params },
          });
          const text = callResp?.result?.content?.[0]?.text || "";
          if (callResp?.result?.isError) throw new Error(text);
          return { content: [{ type: "text", text }] };
        },
      });
    }
  }
}
"""


class PiExecutor(Executor):
    def __init__(self, plan: AgentPlan, staged: StagedBundle) -> None:
        self._plan = plan
        self._staged = staged

    def run_turn(self, prompt: str, *, bridge: HarnessBridge | None = None) -> list[ExecutorEvent]:
        env = process_environment(self._staged.env)
        if bridge is not None:
            env["AGENTSPEC_BRIDGE_URL"] = bridge.base_url
            env["AGENTSPEC_BRIDGE_TOKEN"] = bridge.auth_token
        cmd = [*self._staged.launch_command, "-p", prompt]
        res = subprocess.run(cmd, cwd=self._staged.bundle_dir, env=env, capture_output=True, text=True, check=True, timeout=self._plan.timeout)  # noqa: S603
        return [ExecutorEvent(kind="turn_complete", text=res.stdout.strip() or res.stderr.strip())]


class PiAdapter(HarnessAdapter):
    capabilities = HarnessCapabilities(
        adapter_id="pi",
        aliases=("pi-coding-agent",),
        integration_mode="sdk-cli",
        handles_tools_internally=True,
        model_prefixes=None,
        supports_custom_gateway=True,
        mcp_transports=("stdio", "streamable-http"),  # Pi rejects legacy SSE transport
        supports_native_mcp_hooks=True,
        supports_llm_phase_hooks=True,  # via `before_provider_request` / `context` extension hooks
        supports_ask_elicitation=True,
        supports_native_subagents=False,
        native_plugin_format="pi-package",
        min_recommended_version="0.80.4",
        trace_fidelity="bridged_events",
    )

    def probe_host(self) -> HostReadiness:
        res = probe_cli_binary(
            "pi",
            "pi",
            version_args=("--version",),
            auth_env_vars=("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"),
            auth_files=(Path.home() / ".pi" / "agent" / "auth.json",),
        )
        if res.status != "binary-missing":
            return res
        workspace_pi = Path("/Users/von/workspace/pi/packages/coding-agent/package.json")
        if workspace_pi.is_file():
            doc = json.loads(workspace_pi.read_text(encoding="utf-8"))
            ver = str(doc.get("version") or "0.80.4")
            return HostReadiness(
                adapter_id="pi",
                binary_name="pi (workspace)",
                binary_path=str(workspace_pi.parent),
                detected_version=ver,
                auth_ready=res.auth_ready,
                status="ready" if res.auth_ready else "needs-auth",
                detail=f"source checkout v{ver}",
            )
        return res

    def stage(
        self,
        plan: AgentPlan,
        out_dir: Path,
        *,
        bridge_url: str | None = None,
        bridge_token: str | None = None,
    ) -> StagedBundle:
        out_dir.mkdir(parents=True, exist_ok=True)
        pi_agent_dir = out_dir / ".pi-agent"
        pi_agent_dir.mkdir(exist_ok=True)
        data_dir = out_dir / ".plugin-data"
        data_dir.mkdir(exist_ok=True)
        generated: list[Path] = []

        # 1. System prompt -> SYSTEM.md
        sys_md = out_dir / "SYSTEM.md"
        sys_md.write_text(plan.instructions.strip() + "\n", encoding="utf-8")
        generated.append(sys_md)

        # 2. Skills -> skills/<name>/SKILL.md
        skill_files = copy_or_emit_skills(plan, out_dir / "skills")
        generated.extend(skill_files)

        # 3. Pi Bridge Extension -> extensions/agentspec-bridge.ts
        ext_file = out_dir / "extensions" / "agentspec-bridge.ts"
        ext_file.parent.mkdir(parents=True, exist_ok=True)
        ext_file.write_text(_PI_BRIDGE_EXTENSION_TS, encoding="utf-8")
        generated.append(ext_file)

        # 4. Pi settings (`.pi-agent/settings.json` with RetryPolicy + trust) & `.pi-agent/mcp.json`
        max_retries = int(plan.retry.get("max_retries", 7))
        settings = {
            "defaultProjectTrust": "always",
            "retry": {
                "enabled": max_retries > 0,
                "maxRetries": max_retries,
                "baseDelayMs": int(float(plan.retry.get("backoff_base_s", 2.0)) * 1000),
                "maxDelayMs": int(float(plan.retry.get("backoff_max_s", 60.0)) * 1000),
            },
        }
        settings_path = pi_agent_dir / "settings.json"
        settings_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
        generated.append(settings_path)

        pi_mcp: dict[str, Any] = {}
        for m in plan.mcp_servers:
            if not m.via_gateway:
                cfg = expand_mount_placeholders(dict(m.config), out_dir, data_dir)
                cfg.pop("extensions", None)
                cfg.pop("type", None)
                pi_mcp[m.name] = cfg
        mcp_path = pi_agent_dir / "mcp.json"
        mcp_path.write_text(json.dumps({"mcpServers": pi_mcp}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        generated.append(mcp_path)

        # 5. Pi Package `package.json` manifest
        ext_list = ["./extensions", *(plan.active_vendor_overlay.get("extensions") or [])]
        pkg_doc: dict[str, Any] = {
            "name": plan.name.lower().replace("_", "-"),
            "version": plan.version,
            "keywords": ["pi-package"],
            "pi": {
                "extensions": list(dict.fromkeys(ext_list)),
                "skills": ["./skills"],
            },
        }
        if plan.active_vendor_overlay.get("themes"):
            pkg_doc["pi"]["themes"] = plan.active_vendor_overlay["themes"]
        pkg_json = out_dir / "package.json"
        pkg_json.write_text(json.dumps(pkg_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        generated.append(pkg_json)

        cmd = ["pi", "--system-prompt", str(sys_md)]
        if plan.hermetic:
            cmd.extend(["--no-context-files", "--no-skills", "--no-extensions"])
        cmd.extend(["-e", str(ext_file)])
        for sf in skill_files:
            cmd.extend(["--skill", str(sf.parent)])
        if plan.default_model and plan.default_model.get("name"):
            cmd.extend(["--model", str(plan.default_model["name"])])

        env: dict[str, str] = {"PI_CODING_AGENT_DIR": str(pi_agent_dir)}
        if bridge_url:
            env["AGENTSPEC_BRIDGE_URL"] = bridge_url
        if bridge_token:
            env["AGENTSPEC_BRIDGE_TOKEN"] = bridge_token

        run_sh = write_executable(
            out_dir / "run.sh",
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            f"export PI_CODING_AGENT_DIR={json.dumps(str(pi_agent_dir))}\n"
            + "exec "
            + " ".join(json.dumps(c) for c in cmd)
            + ' "$@"\n',
        )
        generated.append(run_sh)

        return mark_bundle(plan, StagedBundle(
            adapter_id="pi",
            agent_name=plan.name,
            bundle_dir=out_dir,
            entrypoint_script=run_sh,
            generated_files=tuple(generated),
            launch_command=tuple(cmd),
            env=env,
        ))

    def _build_live_executor(self, plan: AgentPlan, staged: StagedBundle) -> Executor:
        return PiExecutor(plan, staged)
