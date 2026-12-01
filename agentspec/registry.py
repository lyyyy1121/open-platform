"""HarnessRegistry with built-in adapters and Python entry-point discovery (`agentspec.harnesses`)."""

from __future__ import annotations

import importlib.metadata
import json
from pathlib import Path

from .adapters.base import Executor, HarnessAdapter, LoopbackMockExecutor, write_executable
from .adapters.claude_code import ClaudeCodeAdapter
from .adapters.codex import CodexAdapter
from .adapters.deepseek import DeepSeekHarnessAdapter
from .adapters.pi import PiAdapter
from .execution import mark_bundle
from .compiler import canonicalize_adapter
from .types import AgentPlan, HarnessCapabilities, HostReadiness, StagedBundle


class _GenericSdkAdapter(HarnessAdapter):
    """Lightweight adapter for in-process / secondary SDK profiles (`omnigent`, `agents-sdk`, `cursor`, `copilot`)."""

    def __init__(self, caps: HarnessCapabilities) -> None:
        self.capabilities = caps

    def probe_host(self) -> HostReadiness:
        return HostReadiness(
            adapter_id=self.capabilities.adapter_id,
            binary_name=self.capabilities.adapter_id,
            binary_path="in-process",
            detected_version="0.1.0",
            auth_ready=True,
            status="ready",
            detail="SDK profile available",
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
        plan_json = out_dir / "agent-plan.json"
        plan_json.write_text(
            json.dumps(
                {
                    "name": plan.name,
                    "version": plan.version,
                    "adapter": plan.adapter_id,
                    "model": plan.default_model,
                    "applied_plugins": list(plan.applied_plugins),
                    "skills": [s.name for s in plan.skills],
                    "mcp_servers": [m.name for m in plan.mcp_servers],
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        run_sh = write_executable(out_dir / "run.sh", "#!/usr/bin/env bash\necho 'In-process SDK plan staged.'\n")
        env = {}
        if bridge_url:
            env["AGENTSPEC_BRIDGE_URL"] = bridge_url
        if bridge_token:
            env["AGENTSPEC_BRIDGE_TOKEN"] = bridge_token
        return mark_bundle(plan, StagedBundle(
            adapter_id=self.capabilities.adapter_id,
            agent_name=plan.name,
            bundle_dir=out_dir,
            entrypoint_script=run_sh,
            generated_files=(plan_json, run_sh),
            launch_command=(str(run_sh),),
            env=env,
        ))

    def _build_live_executor(self, plan: AgentPlan, _staged: StagedBundle) -> Executor:
        raise ValueError(f"{plan.adapter_id}: live executor is not implemented; use --mock-llm explicitly")


class HarnessRegistry:
    """Central registry of `HarnessAdapter`s (`claude-code`, `codex`, `pi`, `deepseek-harness`, + entry points)."""

    def __init__(self) -> None:
        self._adapters: dict[str, HarnessAdapter] = {}
        self._register_builtins()
        self._discover_entry_points()

    def _register_builtins(self) -> None:
        for adapter in (
            ClaudeCodeAdapter(),
            CodexAdapter(),
            PiAdapter(),
            DeepSeekHarnessAdapter(),
            _GenericSdkAdapter(
                HarnessCapabilities(
                    adapter_id="omnigent",
                    integration_mode="in-process",
                    handles_tools_internally=False,
                    supports_llm_phase_hooks=True,
                    supports_native_mcp_hooks=True,
                    trace_fidelity="full_whitebox",
                )
            ),
            _GenericSdkAdapter(
                HarnessCapabilities(
                    adapter_id="agents-sdk",
                    integration_mode="in-process",
                    handles_tools_internally=False,
                    model_prefixes=("openai/",),
                    supports_llm_phase_hooks=True,
                    supports_native_mcp_hooks=True,
                    trace_fidelity="full_whitebox",
                )
            ),
            _GenericSdkAdapter(
                HarnessCapabilities(
                    adapter_id="cursor",
                    integration_mode="sdk-cli",
                    handles_tools_internally=True,
                    supports_custom_gateway=False,
                    supports_native_mcp_hooks=True,
                    trace_fidelity="bridged_events",
                )
            ),
            _GenericSdkAdapter(
                HarnessCapabilities(
                    adapter_id="copilot",
                    integration_mode="sdk-cli",
                    handles_tools_internally=True,
                    supports_custom_gateway=False,
                    supports_native_mcp_hooks=False,
                    trace_fidelity="bridged_events",
                )
            ),
            _GenericSdkAdapter(
                HarnessCapabilities(
                    adapter_id="antigravity",
                    integration_mode="sdk-cli",
                    handles_tools_internally=True,
                    model_prefixes=("google/", "gemini/", "vertex_ai/"),
                    supports_custom_gateway=False,
                    supports_native_mcp_hooks=False,
                    trace_fidelity="bridged_events",
                )
            ),
        ):
            self.register(adapter)

    def _discover_entry_points(self) -> None:
        for ep in importlib.metadata.entry_points(group="agentspec.harnesses"):
            loaded = ep.load()
            instance = loaded() if isinstance(loaded, type) else loaded
            if isinstance(instance, HarnessAdapter):
                self.register(instance)

    def register(self, adapter: HarnessAdapter) -> None:
        self._adapters[adapter.capabilities.adapter_id] = adapter

    def get(self, adapter_id: str) -> HarnessAdapter:
        canon = canonicalize_adapter(adapter_id)
        if canon not in self._adapters:
            raise KeyError(f"Unknown harness adapter: {adapter_id!r} (registered: {sorted(self._adapters)})")
        return self._adapters[canon]

    def capabilities_map(self) -> dict[str, HarnessCapabilities]:
        return {k: v.capabilities for k, v in self._adapters.items()}

    def primary_targets(self) -> tuple[str, ...]:
        return ("claude-code", "codex", "pi", "deepseek-harness")
