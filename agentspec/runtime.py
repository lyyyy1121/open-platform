"""SingleAgentRuntime & WorkflowRuntime executing compiled AgentPlans across heterogeneous harnesses."""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .bridge import HarnessBridge
from .guardrails import GuardrailEngine
from .registry import HarnessRegistry
from .trajectory import ATIFEmitter
from .types import AgentPlan, ExecutorEvent


@dataclass(frozen=True)
class TurnRunResult:
    agent_name: str
    adapter_id: str
    blocked: bool
    response_text: str
    trajectory: dict[str, Any]
    audit_log: list[dict[str, Any]]
    staged_dir: Path


class SingleAgentRuntime:
    """Executes one `AgentPlan` across all five Harness Integration Surfaces."""

    def __init__(
        self,
        plan: AgentPlan,
        registry: HarnessRegistry,
        *,
        work_dir: Path | None = None,
        mock_llm: bool = False,
        principal: str | None = None,
    ) -> None:
        self.plan = plan
        self._registry = registry
        self._work_dir = work_dir
        self._mock_llm = mock_llm
        self._principal = principal
        self.guardrails = GuardrailEngine(plan.policies, plan.labels)
        self.emitter = ATIFEmitter(plan)

    def _compose_turn_envelope(self, user_input: str, bridge: HarnessBridge) -> str:
        """Surface 1 (Turn Envelope): Append-only `<untrusted_memory>` and `<untrusted_knowledge>` framing."""
        blocks: list[str] = []
        if bridge.memory and self.plan.memory and self.plan.memory.get("mount", "hybrid") in ("auto_inject", "hybrid"):
            recalled = bridge.memory.recall(user_input, top_k=int(self.plan.memory.get("top_k", 5)))
            if recalled:
                blocks.append("<untrusted_memory>\n" + "\n".join(recalled) + "\n</untrusted_memory>")
        if bridge.rag and self.plan.rag and self.plan.rag.get("mount", "agentic") in ("passive", "hybrid"):
            chunks = bridge.rag.retrieve(user_input, principal=self._principal, top_k=int(self.plan.rag.get("top_k", 8)))
            if chunks:
                blocks.append("<untrusted_knowledge>\n" + json.dumps(chunks, ensure_ascii=False) + "\n</untrusted_knowledge>")
        blocks.append(user_input)
        return "\n\n".join(blocks)

    def run_turn(self, user_input: str) -> TurnRunResult:
        # 1. Pre-turn REQUEST guardrail check
        req_dec = self.guardrails.evaluate("request", text=user_input)
        self.emitter.record_user_step(user_input)
        stage_dir = self._work_dir or Path(tempfile.mkdtemp(prefix=f"agentspec-{self.plan.name}-"))

        if req_dec.action in ("deny", "ask"):
            msg = req_dec.reason or f"Request blocked by policy `{req_dec.policy_name}` ({req_dec.action})"
            self.emitter.record_turn_events([ExecutorEvent(kind="turn_complete", text=msg)])
            return TurnRunResult(
                agent_name=self.plan.name,
                adapter_id=self.plan.adapter_id,
                blocked=True,
                response_text=msg,
                trajectory=self.emitter.flush(),
                audit_log=[{"phase": "request", "decision": req_dec.action, "policy": req_dec.policy_name}],
                staged_dir=stage_dir,
            )

        # 2. Sub-agent runner callback for heterogeneous delegation
        def _run_child(sub_name: str, task: str) -> tuple[str, dict[str, Any]]:
            child_plan = self.plan.sub_agents[sub_name]
            child_rt = SingleAgentRuntime(
                child_plan,
                self._registry,
                work_dir=stage_dir / "subagents" / sub_name,
                mock_llm=self._mock_llm,
                principal=self._principal,
            )
            res = child_rt.run_turn(task)
            return res.response_text, res.trajectory

        bridge = HarnessBridge(
            self.plan,
            self.guardrails,
            subagent_runner=_run_child,
            principal=self._principal,
        )
        bridge.start()
        try:
            adapter = self._registry.get(self.plan.adapter_id)
            staged = adapter.stage(
                self.plan,
                stage_dir,
                bridge_url=bridge.base_url,
                bridge_token=bridge.auth_token,
            )
            executor = adapter.build_executor(self.plan, staged, mock_llm=self._mock_llm)
            envelope_input = self._compose_turn_envelope(user_input, bridge)
            events = executor.run_turn(envelope_input, bridge=bridge)

            final_text = "".join(ev.text for ev in events if ev.kind in ("text", "turn_complete") and ev.text)
            resp_dec = self.guardrails.evaluate("response", text=final_text)
            if resp_dec.action == "deny":
                final_text = resp_dec.reason or "Response suppressed by policy."
                events = [ExecutorEvent(kind="turn_complete", text=final_text)]

            # Post-turn async memory extraction
            if bridge.memory and self.plan.memory and self.plan.memory.get("write_policy", "auto_extract") == "auto_extract":
                bridge.memory.store(f"Q: {user_input[:120]} -> A: {final_text[:120]}")

            self.emitter.record_turn_events(events)
            traj_doc = self.emitter.flush(stage_dir / "trajectory.atif.json")
            return TurnRunResult(
                agent_name=self.plan.name,
                adapter_id=self.plan.adapter_id,
                blocked=False,
                response_text=final_text,
                trajectory=traj_doc,
                audit_log=list(bridge.audit_log),
                staged_dir=stage_dir,
            )
        finally:
            bridge.stop()


class WorkflowRuntime:
    """Executes cross-harness `workflow` graphs (`sequential` / `fanout`) over child `SingleAgentRuntime`s."""

    def __init__(
        self,
        plan: AgentPlan,
        registry: HarnessRegistry,
        *,
        work_dir: Path | None = None,
        mock_llm: bool = False,
        principal: str | None = None,
    ) -> None:
        self.plan = plan
        self._registry = registry
        self._work_dir = work_dir or Path(tempfile.mkdtemp(prefix=f"agentspec-wf-{plan.name}-"))
        self._mock_llm = mock_llm
        self._principal = principal
        self.emitter = ATIFEmitter(plan)

    def run_turn(self, user_input: str) -> TurnRunResult:
        assert self.plan.workflow is not None
        self.emitter.record_user_step(user_input)
        step_outputs: dict[str, str] = {}
        events: list[ExecutorEvent] = []
        audit_all: list[dict[str, Any]] = []

        for st in self.plan.workflow.get("steps") or []:
            sid = st["id"]
            upstream = {dep: step_outputs[dep] for dep in (st.get("depends_on") or []) if dep in step_outputs}
            step_prompt = user_input if not upstream else f"{user_input}\n\nUpstream Handoff:\n{json.dumps(upstream, ensure_ascii=False)}"
            if st.get("agent"):
                aname = st["agent"]
                child_plan = self.plan.sub_agents[aname]
                step_dir = self._work_dir / "steps" / f"{sid}-{aname}"
                child_rt = SingleAgentRuntime(
                    child_plan,
                    self._registry,
                    work_dir=step_dir,
                    mock_llm=self._mock_llm,
                    principal=self._principal,
                )
                res = child_rt.run_turn(step_prompt)
                step_outputs[sid] = res.response_text
                audit_all.extend(res.audit_log)
                events.append(ExecutorEvent(kind="tool_call", tool_call_id=f"wf_{sid}", tool_name=aname, tool_args={"step": sid}))
                events.append(
                    ExecutorEvent(
                        kind="tool_result",
                        tool_call_id=f"wf_{sid}",
                        tool_name=aname,
                        tool_output=res.response_text,
                        subagent_trajectory=res.trajectory,
                    )
                )
            elif st.get("tool"):
                tname = st["tool"]
                step_outputs[sid] = f"[tool {tname} ok]"
                events.append(ExecutorEvent(kind="tool_call", tool_call_id=f"wf_{sid}", tool_name=tname, tool_args={}))
                events.append(ExecutorEvent(kind="tool_result", tool_call_id=f"wf_{sid}", tool_name=tname, tool_output=step_outputs[sid]))

        summary = step_outputs[list(step_outputs)[-1]] if step_outputs else ""
        events.append(ExecutorEvent(kind="turn_complete", text=summary, usage={"prompt_tokens": 200, "completion_tokens": 100}))
        self.emitter.record_turn_events(events)
        traj = self.emitter.flush(self._work_dir / "trajectory.atif.json")
        return TurnRunResult(
            agent_name=self.plan.name,
            adapter_id=f"workflow:{self.plan.workflow['_type']}",
            blocked=False,
            response_text=summary,
            trajectory=traj,
            audit_log=audit_all,
            staged_dir=self._work_dir,
        )
