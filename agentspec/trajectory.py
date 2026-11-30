"""ATIF v1.8 trajectory aggregator with trace-fidelity grading and secret redaction."""

from __future__ import annotations

import datetime as dt
import json
import re
import uuid
from pathlib import Path
from typing import Any

from .types import AgentPlan, ExecutorEvent


class ATIFEmitter:
    """Buffers streaming `ExecutorEvent`s into an ATIF v1.8 Trajectory document."""

    def __init__(self, plan: AgentPlan, session_id: str | None = None) -> None:
        self._plan = plan
        self.session_id = session_id or f"sess-{uuid.uuid4().hex[:12]}"
        self.trajectory_id = f"traj-{uuid.uuid4().hex[:12]}"
        self._redact_res = [re.compile(p) for p in (plan.trajectory.get("redact") or ())]
        self._steps: list[dict[str, Any]] = []
        self._subagent_trajectories: list[dict[str, Any]] = []
        self._total_prompt = 0
        self._total_completion = 0

    def _scrub(self, value: Any) -> Any:
        if isinstance(value, str):
            out = value
            for rx in self._redact_res:
                out = rx.sub("[REDACTED]", out)
            return out
        if isinstance(value, list):
            return [self._scrub(x) for x in value]
        if isinstance(value, dict):
            return {k: self._scrub(v) for k, v in value.items()}
        return value

    def record_user_step(self, message: str) -> None:
        self._steps.append(
            {
                "step_id": len(self._steps) + 1,
                "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
                "source": "user",
                "message": self._scrub(message),
            }
        )

    def record_turn_events(self, events: list[ExecutorEvent]) -> None:
        text_chunks: list[str] = []
        reasoning_chunks: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        obs_results: list[dict[str, Any]] = []
        usage: dict[str, int] = {}

        for ev in events:
            if ev.kind == "text":
                text_chunks.append(ev.text)
            elif ev.kind == "reasoning":
                reasoning_chunks.append(ev.text)
            elif ev.kind == "tool_call":
                tool_calls.append(
                    {
                        "tool_call_id": ev.tool_call_id or f"call_{len(tool_calls) + 1}",
                        "function_name": ev.tool_name,
                        "arguments": self._scrub(ev.tool_args),
                    }
                )
            elif ev.kind == "tool_result":
                obs_entry: dict[str, Any] = {
                    "source_call_id": ev.tool_call_id or f"call_{len(obs_results) + 1}",
                    "content": self._scrub(
                        ev.tool_output if isinstance(ev.tool_output, str) else json.dumps(ev.tool_output, ensure_ascii=False)
                    ),
                }
                if ev.subagent_trajectory is not None:
                    child_tid = ev.subagent_trajectory.get("trajectory_id", f"sub-{uuid.uuid4().hex[:8]}")
                    obs_entry["subagent_trajectory_ref"] = [child_tid]
                    self._subagent_trajectories.append(ev.subagent_trajectory)
                obs_results.append(obs_entry)
            elif ev.kind == "turn_complete":
                if ev.text and not text_chunks:
                    text_chunks.append(ev.text)
                usage = dict(ev.usage or {})

        step: dict[str, Any] = {
            "step_id": len(self._steps) + 1,
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
            "source": "agent",
            "model_name": (self._plan.default_model or {}).get("name", "harness-default"),
            "message": self._scrub("".join(text_chunks)),
        }
        if reasoning_chunks:
            step["reasoning_content"] = self._scrub("".join(reasoning_chunks))
        if tool_calls:
            step["tool_calls"] = tool_calls
        if obs_results:
            step["observation"] = {"results": obs_results}
        if usage:
            pt = int(usage.get("prompt_tokens", usage.get("input_tokens", 0)))
            ct = int(usage.get("completion_tokens", usage.get("output_tokens", 0)))
            self._total_prompt += pt
            self._total_completion += ct
            step["metrics"] = {"prompt_tokens": pt, "completion_tokens": ct}
        self._steps.append(step)

    def build_document(self) -> dict[str, Any]:
        extra: dict[str, Any] = {
            "fidelity": self._plan.trace_fidelity,
            "harness": self._plan.adapter_id,
        }
        if self._plan.degradation_warnings:
            extra["warnings"] = list(self._plan.degradation_warnings)
        doc: dict[str, Any] = {
            "schema_version": str(self._plan.trajectory.get("schema_version", "ATIF-v1.8")),
            "session_id": self.session_id,
            "trajectory_id": self.trajectory_id,
            "agent": {
                "name": self._plan.name,
                "version": self._plan.version,
                "model_name": (self._plan.default_model or {}).get("name", "harness-default"),
            },
            "steps": self._steps,
            "final_metrics": {
                "total_prompt_tokens": self._total_prompt,
                "total_completion_tokens": self._total_completion,
                "total_steps": len(self._steps),
            },
            "extra": extra,
        }
        if self._subagent_trajectories:
            doc["subagent_trajectories"] = self._subagent_trajectories
        return doc

    def flush(self, out_path: Path | None = None) -> dict[str, Any]:
        doc = self.build_document()
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return doc
