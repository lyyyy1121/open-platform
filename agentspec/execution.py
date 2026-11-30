"""Execution admission is separate from structural/specification validation.

Reserved contracts remain legal YAML. They cannot be silently ignored by a run.
This module does not implement missing sandbox, provider, gateway or judge backends.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

from .types import AgentPlan, StagedBundle


class ExecutionUnsupported(ValueError):
    pass


def execution_issues(
    plan: AgentPlan, *, memory_bound: bool = False, rag_bound: bool = False
) -> list[str]:
    issues = [f"{key}: execution is not implemented" for key in plan.deferred_features]
    for key in ("runtime", "context", "identity", "guardrail_extensions"):
        if getattr(plan, key):
            issues.append(f"{key}: declaration is preserved; platform backend is not implemented")
    if any(k != "trajectory" for k in plan.telemetry):
        issues.append("telemetry: metrics/logs/traces/audit exporters are not implemented")
    if plan.memory and "store" in plan.memory:
        issues.append("memory.store: named store resolution is not implemented")
    if plan.permission_requirements:
        issues.append("permissions: requested access requires platform admission; catalog metadata does not grant access")
    if any(r["phase"] == "run" and r["category"] == "component" for r in plan.reference_requirements):
        issues.append("references: selected implementation versions and dependency activation require a platform resolver; metadata validation alone is not execution support")
    if plan.adapter_id in {
        "omnigent",
        "agents-sdk",
        "cursor",
        "copilot",
        "antigravity",
    }:
        issues.append(
            f"harness.adapter={plan.adapter_id}: only an explicit mock executor is available"
        )
    sandbox = plan.sandbox
    if sandbox.get("type", "none") != "none" or any(k != "type" for k in sandbox):
        issues.append(
            "sandbox: this runtime cannot enforce the declared isolation/network/credential policy"
        )
    if any(m.via_gateway for m in plan.mcp_servers):
        issues.append("mcp: external gateway discovery/forwarding is not implemented")
    if plan.memory and not memory_bound:
        if plan.memory.get("provider") != "builtin" or plan.memory.get("config"):
            issues.append(
                "memory.provider/config: bind the configured provider explicitly; no implicit builtin fallback"
            )
        if plan.memory.get("scopes", ["per_session"]) != ["per_session"]:
            issues.append("memory.scopes: builtin supports per_session only")
    if plan.rag and not rag_bound:
        issues.append(
            "rag.provider: bind a real retrieval provider; synthetic retrieval is mock-only"
        )
    if (
        any(m.allowed_tools is not None for m in plan.mcp_servers)
        and plan.adapter_id != "codex"
    ):
        issues.append(
            "mcp.allowed_tools: allowlist projection is not implemented for this adapter"
        )
    for policy in plan.policies:
        if plan.adapter_id in {"codex", "claude-code", "pi", "deepseek-harness"} and (
            not policy.triggers
            or any(t.startswith(("tool_call", "tool_result")) for t in policy.triggers)
        ):
            issues.append(
                f"guardrails.{policy.name}: end-to-end native tool interception is not verified; bridge unit checks alone are insufficient"
            )
        if policy.policy_type == "prompt":
            issues.append(f"guardrails.{policy.name}: prompt judge is not implemented")
        if policy.enforce_action in {"ask", "invoke_action", "llm_self_examine"}:
            issues.append(
                f"guardrails.{policy.name}: action {policy.enforce_action} is not implemented"
            )
        if any(t in {"llm_request", "llm_response"} for t in policy.triggers):
            issues.append(
                f"guardrails.{policy.name}: model-phase interception is not implemented"
            )
    for fn in plan.functions:
        if fn.timeout is not None:
            issues.append(
                f"tools.{fn.name}.timeout: isolated callable worker is not implemented"
            )
        if fn.runtime != "server":
            issues.append(
                f"tools.{fn.name}: runtime={fn.runtime} has no complete argument/execution contract"
            )
    if plan.builtins:
        issues.append("tools.builtins: no builtin executor registry is installed")
    if plan.trajectory.get("sink", "jsonl") not in {"file", "jsonl"}:
        issues.append("trajectory.sink: only file and jsonl are implemented")
    if plan.trajectory.get("schema_version", "ATIF-v1.8") != "ATIF-v1.8":
        issues.append(
            "trajectory.schema_version: only ATIF-v1.8 emission is implemented"
        )
    if plan.workflow:
        issues.append(
            "workflow: live execution is not implemented; the graph is a specification only"
        )
    if plan.active_vendor_overlay:
        issues.append(
            "x-harness/native plugin execution has not been verified; bundle projection is preview-only"
        )
    for deleg in plan.delegations:
        if deleg.isolation != "shared" or deleg.mode != "sync" or deleg.pass_history:
            issues.append(
                f"tools.agents.{deleg.name}: requested isolation/async/history contract is not implemented"
            )
        issues.extend(
            f"agents.{deleg.name}.{item}" for item in execution_issues(deleg.plan)
        )
    return list(dict.fromkeys(issues))


def require_execution(plan: AgentPlan, **bindings: bool) -> None:
    issues = execution_issues(plan, **bindings)
    if issues:
        raise ExecutionUnsupported(
            "Unsupported execution contracts:\n- " + "\n- ".join(issues)
        )


def process_environment(overrides: dict[str, str]) -> dict[str, str]:
    # Hermetic capability discovery is distinct from deleting PATH, proxy and auth.
    return {**os.environ, **overrides}


def mark_bundle(plan: AgentPlan, bundle: StagedBundle) -> StagedBundle:
    """A preview may be inspected, but its launcher must not claim to enforce gaps."""
    issues = execution_issues(plan)
    if plan.requires_runtime_bridge and not bundle.env.get("AGENTSPEC_BRIDGE_TOKEN"):
        issues.append("platform bridge is required; start through agentspec run")
    manifest = bundle.bundle_dir / "execution-status.json"
    manifest.write_text(
        json.dumps({"ready": not issues, "issues": issues}, indent=2) + "\n",
        encoding="utf-8",
    )
    if issues:
        bundle.entrypoint_script.write_text(
            "#!/usr/bin/env bash\necho 'AgentSpec: preview only; see execution-status.json' >&2\nexit 2\n",
            encoding="utf-8",
        )
    return replace(bundle, generated_files=(*bundle.generated_files, manifest))
