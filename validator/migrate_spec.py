#!/usr/bin/env python3
"""Conservative v1 -> v2 migration. Refuses conversions with ambiguous behavior."""

from __future__ import annotations
import argparse
import copy
from pathlib import Path
import yaml
from v2_validator import load_yaml_12, Validator, Report
import v1_validator as legacy


class MigrationError(ValueError):
    pass


def migrate_spec(original):
    if not isinstance(original, dict) or original.get("spec_version") != 1:
        raise MigrationError("input must be a spec_version: 1 mapping")
    schemas, registry = legacy.load_schema_registry()
    report = legacy.Report()
    legacy.validate_block(
        original,
        "https://agent-spec.dev/schemas/agent-spec.schema.json",
        schemas,
        registry,
        "",
        report,
    )
    if not report.is_valid():
        first = report.errors[0]
        raise MigrationError(f"invalid v1 input at {first.path}: {first.message}")
    spec = copy.deepcopy(original)
    # These require decisions or coordinated artifact migration, not a lossy rename.
    for field in ("plugin", "uses", "eval"):
        if field in spec:
            raise MigrationError(
                f"{field}: explicit migration required; see MIGRATION.md. No output was written."
            )
    if any(isinstance(child, str) for child in spec.get("agents", [])):
        raise MigrationError(
            "agents: migrate referenced child files separately, then update the parent"
        )
    spec["spec_version"] = 2
    spec["agents"] = (
        [migrate_spec(child) for child in spec["agents"]] if "agents" in spec else []
    )
    if not spec["agents"]:
        spec.pop("agents")
    instruction = spec.get("instructions")
    if (
        isinstance(instruction, str)
        and "\n" not in instruction
        and instruction.strip().endswith(".md")
    ):
        spec["instructions"] = {"file": instruction.strip()}
    pools = spec.get("models", {})
    if "default" in pools:
        raise MigrationError(
            "models.default: resolve the conflicting default model explicitly"
        )
    main = spec.pop("model", None)
    if main:
        primary = "main"
        while primary in pools:
            primary = "_" + primary
        fallbacks = main.pop("fallback_models", [])
        if fallbacks:
            raise MigrationError(
                "model.fallback_models: choose fallback triggers and retry semantics explicitly"
            )
        pools[primary] = main
        spec["model"] = {"routing": {"primary": primary}}
    for key, model in pools.items():
        unsupported = set(model) - {
            "name",
            "connection",
            "reasoning_effort",
            "max_completion_tokens",
            "extra",
        }
        if unsupported:
            raise MigrationError(
                f"models.{key}: manually bind credentials/capability metadata for {sorted(unsupported)}"
            )
        params = {}
        if "reasoning_effort" in model:
            params["reasoning_effort"] = model.pop("reasoning_effort")
        if "max_completion_tokens" in model:
            params["max_output_tokens"] = model.pop("max_completion_tokens")
        if "extra" in model:
            params["provider_options"] = model.pop("extra")
        if params:
            model["model_params"] = params
    if pools:
        spec["models"] = pools
    harness = spec.get("harness", {})
    if "compaction" in harness or "retry" in harness:
        raise MigrationError(
            "harness: choose context ownership and model retry scope explicitly"
        )
    if "timeout" in harness:
        spec.setdefault("runtime", {}).setdefault("limits", {})["timeout"] = (
            str(harness.pop("timeout")) + "s"
        )
    memory = spec.get("memory")
    if memory:
        mount = memory.pop("mount", "hybrid")
        write = memory.pop("write_policy", "auto_extract")
        memory["recall"] = {
            "mode": {"auto_inject": "auto", "agentic": "tool", "hybrid": "hybrid"}[
                mount
            ],
            "top_k": memory.pop("top_k", 5),
        }
        memory["write"] = {
            "mode": {
                "auto_extract": "auto_extract",
                "explicit_tool": "tool",
                "readonly": "readonly",
            }[write]
        }
        ops = ["recall"] if mount != "auto_inject" else []
        if write != "readonly" and (mount != "auto_inject" or write == "explicit_tool"):
            ops += ["store", "forget"]
        memory["operations"] = ops
    for source in spec.get("rag", {}).get("sources", []):
        source["ref"] = source.pop("index")
    for tool in spec.get("tools", {}).get("functions", []):
        runtime = tool.get("runtime", "server")
        if runtime in ("command", "http") or "retry" in tool:
            raise MigrationError(
                f'tool {tool["name"]}: explicitly choose input binding, result format and retry idempotency'
            )
        tool["runtime"] = "callable" if runtime == "server" else runtime
        timeout = tool.pop("timeout", None)
        if timeout is not None:
            tool["timeout"] = str(timeout) + "s"
    guard = spec.get("guardrails")
    if guard:
        if "ask_timeout" in guard:
            guard["ask_timeout"] = str(guard["ask_timeout"]) + "s"
        events = {
            "request": "user.prompt",
            "response": "turn.end",
            "llm_request": "model.pre",
            "llm_response": "model.post",
            "tool_call": "tool.pre",
            "tool_result": "tool.post",
        }
        for policy in guard.get("policies", []):
            if not policy.get("on"):
                raise MigrationError(
                    "guardrails: every policy requires explicit triggers"
                )
            policy["on"] = [
                events[event.split(":", 1)[0]]
                + (":" + event.split(":", 1)[1] if ":" in event else "")
                for event in policy["on"]
            ]
            for field in ("timeout", "ask_timeout"):
                if field in policy:
                    if field == "ask_timeout":
                        raise MigrationError(
                            "per-policy ask_timeout needs explicit policy migration"
                        )
                    policy[field] = str(policy[field]) + "s"
    sandbox = spec.get("sandbox")
    if sandbox:
        if sandbox.get("type", "none") != "none" or set(sandbox) - {"type"}:
            raise MigrationError(
                "sandbox: bind provider, template, network semantics and credentials explicitly"
            )
        spec["sandbox"] = {"provider": "none"}
    trajectory = spec.pop("trajectory", None)
    if trajectory is not None:
        sink = trajectory.pop("sink", "jsonl")
        path = trajectory.pop("path", None)
        if sink not in ("jsonl", "jsonl.zstd"):
            raise MigrationError("trajectory: explicitly bind exporter for " + sink)
        trajectory["encoding"] = "jsonl"
        trajectory["compression"] = "zstd" if sink == "jsonl.zstd" else "none"
        spec["telemetry"] = {"trajectory": trajectory}
        if path:
            spec["telemetry"]["exporters"] = [
                {
                    "id": "trajectory-file",
                    "provider": "local",
                    "signals": ["trajectory"],
                    "config": {"path": path},
                }
            ]
    for server in spec.get("mcp", {}).values():
        ext = server.get("extensions", {}).get("dev.agent-spec", {})
        if isinstance(ext.get("timeout"), (int, float)):
            ext["timeout"] = str(ext["timeout"]) + "s"
    return spec


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.resolve().parent != args.source.resolve().parent:
        parser.error(
            "output must be beside the source so relative resources keep their meaning"
        )
    try:
        result = migrate_spec(load_yaml_12(args.source.read_text(encoding="utf-8")))
        report = Report()
        Validator(report).validate(result, args.source.resolve().parent)
        if report.errors:
            raise MigrationError(
                "; ".join(f"{f.path}: {f.message}" for f in report.errors)
            )
        with args.output.open("x", encoding="utf-8") as stream:
            yaml.safe_dump(result, stream, allow_unicode=True, sort_keys=False)
        print("Migrated to", args.output)
        if report.warnings:
            print(
                "Capability references remain unverified; use --capabilities and --strict before deployment."
            )
    except (OSError, yaml.YAMLError, MigrationError, KeyError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
