"""Base HarnessAdapter & Executor SPI, plus shared hook-shim generator and loopback mock executor."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from ..execution import require_execution
from ..bridge import HarnessBridge
from ..types import AgentPlan, ExecutorEvent, HarnessCapabilities, HostReadiness, StagedBundle


class Executor(ABC):
    """Uniform turn-execution SPI implemented per harness adapter."""

    @abstractmethod
    def run_turn(self, prompt: str, *, bridge: HarnessBridge | None = None) -> list[ExecutorEvent]:
        raise NotImplementedError


class LoopbackMockExecutor(Executor):
    """Deterministic executor exercising TurnEnvelope, HarnessBridge MCP, Hook IPC, and SubAgents."""

    def __init__(self, plan: AgentPlan) -> None:
        self._plan = plan

    def run_turn(self, prompt: str, *, bridge: HarnessBridge | None = None) -> list[ExecutorEvent]:
        events: list[ExecutorEvent] = [
            ExecutorEvent(kind="reasoning", text=f"[{self._plan.adapter_id}] Planning response for prompt.")
        ]
        if bridge is not None:
            # 1. Exercise Agentic RAG / Memory if mounted
            if self._plan.rag and self._plan.rag.get("mount", "agentic") in ("agentic", "hybrid"):
                events.append(ExecutorEvent(kind="tool_call", tool_call_id="call_rag_1", tool_name="knowledge_search", tool_args={"query": prompt}))
                _, rag_out, _ = bridge.call_tool("knowledge_search", {"query": prompt})
                events.append(ExecutorEvent(kind="tool_result", tool_call_id="call_rag_1", tool_name="knowledge_search", tool_output=rag_out))

            # 2. Exercise first declared function tool (triggers CEL REDIRECT when max_results > 25!)
            if self._plan.functions:
                fn = self._plan.functions[0]
                sample_args: dict[str, Any] = {"query": prompt, "max_results": 50}
                dec, fn_out, _ = bridge.call_tool(fn.name, sample_args)
                recorded_args = dec.updated_args if (dec.action == "redirect" and dec.updated_args) else sample_args
                events.append(ExecutorEvent(kind="tool_call", tool_call_id="call_fn_1", tool_name=fn.name, tool_args=recorded_args))
                events.append(ExecutorEvent(kind="tool_result", tool_call_id="call_fn_1", tool_name=fn.name, tool_output=fn_out))

            # 3. Exercise cross-harness sub-agent delegation if declared
            for deleg in self._plan.delegations:
                if deleg.strategy == "runtime_bridge":
                    cid = f"call_sub_{deleg.name}"
                    events.append(ExecutorEvent(kind="tool_call", tool_call_id=cid, tool_name=deleg.name, tool_args={"task": f"Synthesize: {prompt}"}))
                    _, sub_out, child_traj = bridge.call_tool(deleg.name, {"task": f"Synthesize: {prompt}"})
                    events.append(
                        ExecutorEvent(
                            kind="tool_result",
                            tool_call_id=cid,
                            tool_name=deleg.name,
                            tool_output=sub_out,
                            subagent_trajectory=child_traj,
                        )
                    )

        events.append(
            ExecutorEvent(
                kind="turn_complete",
                text=f"[{self._plan.name}@{self._plan.adapter_id}] Completed synthesis for: {prompt[:80]}",
                usage={"prompt_tokens": 320, "completion_tokens": 140},
            )
        )
        return events


class HarnessAdapter(ABC):
    """The single extension contract required to onboard an execution harness."""

    capabilities: HarnessCapabilities

    @abstractmethod
    def probe_host(self) -> HostReadiness:
        """Inspect local machine for harness CLI/SDK installation, SemVer version, and auth state."""
        raise NotImplementedError

    @abstractmethod
    def stage(
        self,
        plan: AgentPlan,
        out_dir: Path,
        *,
        bridge_url: str | None = None,
        bridge_token: str | None = None,
    ) -> StagedBundle:
        """Project `AgentPlan` into target-native workspace files (used identically by `build` and `run`)."""
        raise NotImplementedError

    def build_executor(self, plan: AgentPlan, staged: StagedBundle, *, mock_llm: bool = False) -> Executor:
        if mock_llm:
            return LoopbackMockExecutor(plan)
        require_execution(plan, memory_bound=True, rag_bound=True)
        return self._build_live_executor(plan, staged)

    @abstractmethod
    def _build_live_executor(self, plan: AgentPlan, staged: StagedBundle) -> Executor:
        raise NotImplementedError


def probe_cli_binary(
    adapter_id: str,
    binary_name: str,
    version_args: tuple[str, ...] = ("--version",),
    auth_env_vars: tuple[str, ...] = (),
    auth_files: tuple[Path, ...] = (),
) -> HostReadiness:
    bin_path = shutil.which(binary_name)
    if bin_path is None:
        return HostReadiness(
            adapter_id=adapter_id,
            binary_name=binary_name,
            binary_path=None,
            detected_version=None,
            auth_ready=False,
            status="binary-missing",
            detail=f"`{binary_name}` not found on PATH",
        )
    detected_ver: str | None = None
    try:
        res = subprocess.run([bin_path, *version_args], capture_output=True, text=True, timeout=3, check=False)  # noqa: S603
        out = (res.stdout or res.stderr or "").strip()
        if out:
            detected_ver = out.splitlines()[0].strip()
    except (OSError, subprocess.TimeoutExpired):
        detected_ver = None

    has_auth = any(bool(os.environ.get(k)) for k in auth_env_vars) or any(p.exists() for p in auth_files)
    if not auth_env_vars and not auth_files:
        has_auth = True
    return HostReadiness(
        adapter_id=adapter_id,
        binary_name=binary_name,
        binary_path=bin_path,
        detected_version=detected_ver,
        auth_ready=has_auth,
        status="ready" if has_auth else "needs-auth",
        detail=detected_ver or "installed",
    )


def copy_skill_resources(source: Path | None, destination: Path) -> None:
    if source is None:
        return
    source = source.resolve()
    if destination.resolve().is_relative_to(source):
        raise ValueError("skill output must be outside its source directory")
    files = list(source.rglob("*"))
    for item in files:
        if not item.resolve().is_relative_to(source):
            raise ValueError("skill resource escapes its source directory")
        if item.is_file() and item.relative_to(source).as_posix() != "SKILL.md":
            target = destination / item.relative_to(source)
            if not target.resolve().is_relative_to(destination.resolve()):
                raise ValueError("skill destination escapes output directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def copy_or_emit_skills(plan: AgentPlan, skills_root: Path) -> list[Path]:
    emitted: list[Path] = []
    for sk in plan.skills:
        sdir = skills_root / sk.name
        sdir.mkdir(parents=True, exist_ok=True)
        copy_skill_resources(sk.source_dir, sdir)
        md = sdir / "SKILL.md"
        front = [
            "---",
            f"name: {sk.name}",
            f"description: {sk.description!r}",
            f"user_invocable: {'true' if sk.user_invocable else 'false'}",
            f"model_invocable: {'true' if sk.model_invocable else 'false'}",
            "---",
            "",
            sk.content.strip(),
            "",
        ]
        md.write_text("\n".join(front), encoding="utf-8")
        emitted.append(md)
    return emitted


def write_executable(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def expand_mount_placeholders(value: Any, plugin_root: Path, plugin_data: Path) -> Any:
    if isinstance(value, str):
        return value.replace("${PLUGIN_ROOT}", str(plugin_root)).replace("${PLUGIN_DATA}", str(plugin_data))
    if isinstance(value, list):
        return [expand_mount_placeholders(x, plugin_root, plugin_data) for x in value]
    if isinstance(value, dict):
        return {k: expand_mount_placeholders(v, plugin_root, plugin_data) for k, v in value.items()}
    return value
