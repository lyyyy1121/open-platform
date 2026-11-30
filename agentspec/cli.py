"""Unified CLI for AgentSpec v0.1: `validate`, `doctor`, `build`, and `run`."""

from __future__ import annotations

import argparse
import subprocess
import json
import sys
from pathlib import Path

from .execution import ExecutionUnsupported, execution_issues, require_execution
from .compiler import SpecCompiler, canonicalize_adapter
from .plugin_packager import export_plugin_for_target, query_compatible_plugins
from .registry import HarnessRegistry
from .runtime import SingleAgentRuntime, WorkflowRuntime


def cmd_validate(args: argparse.Namespace) -> int:
    reg = HarnessRegistry()
    catalog = None
    if getattr(args, "catalog", None):
        try:
            catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
            if not isinstance(catalog, dict):
                raise ValueError("catalog must be an object")
        except (OSError, ValueError):
            print("Cannot read catalog as a JSON object", file=sys.stderr)
            return 2
    compiler = SpecCompiler(reg.capabilities_map(), component_catalog=catalog)
    _plan, report = compiler.compile_file(args.spec, harness_override=args.harness)
    if _plan is not None and getattr(args, "execution", False):
        for issue in execution_issues(_plan):
            report.error("E_EXECUTION_UNSUPPORTED", "execution", issue)
    report.render(strict=args.strict, fmt=args.format)
    return 0 if report.is_valid(strict=args.strict) else 1


def cmd_doctor(args: argparse.Namespace) -> int:
    reg = HarnessRegistry()
    targets = [canonicalize_adapter(args.harness)] if args.harness else list(reg.primary_targets())
    probes = {t: reg.get(t).probe_host() for t in targets}

    print("=== Host Harness Readiness Preflight (AgentSpec v0.1) ===")
    for tid, p in probes.items():
        ver = p.detected_version or "n/a"
        loc = p.binary_path or "missing"
        print(f"  [{p.status:14s}] {tid:18s} | version: {ver:24s} | path: {loc}")

    if args.spec is not None:
        print("\n=== Spec <-> Host Compatibility Check ===")
        compiler = SpecCompiler(reg.capabilities_map())
        _plan, report = compiler.compile_file(args.spec, harness_override=args.harness, host_probes=probes)
        report.render(strict=args.strict, fmt=args.format)
        return 0 if report.is_valid(strict=args.strict) else 1
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    reg = HarnessRegistry()
    compiler = SpecCompiler(reg.capabilities_map())
    targets = list(reg.primary_targets()) if args.target == "all" else [canonicalize_adapter(args.target)]
    out_base: Path = args.out

    exit_code = 0
    for target in targets:
        plan, report = compiler.compile_file(args.spec, harness_override=_adapt_model_compatible_harness_check(args.spec, target) if args.relax_model else target)
        if plan is None or not report.is_valid(strict=args.strict):
            print(f"[{target}] BUILD FAILED:", file=sys.stderr)
            report.render(strict=args.strict, stream=sys.stderr)
            exit_code = 1
            continue
        target_dir = out_base / target if args.target == "all" else out_base
        staged = reg.get(target).stage(plan, target_dir)
        status_file = staged.bundle_dir / "execution-status.json"
        issues = json.loads(status_file.read_text(encoding="utf-8"))["issues"] if status_file.is_file() else execution_issues(plan)
        if issues:
            exit_code = 1
            print(f"[{target}] PREVIEW ONLY: " + "; ".join(issues), file=sys.stderr)
        print(f"[{target}] Emitted {len(staged.generated_files)} files -> {staged.bundle_dir}")
        for gf in staged.generated_files:
            print(f"    - {gf.relative_to(staged.bundle_dir)}")
    return exit_code


def _adapt_model_compatible_harness_check(_spec: Path, target: str) -> str:
    return target


def cmd_run(args: argparse.Namespace) -> int:
    reg = HarnessRegistry()
    compiler = SpecCompiler(reg.capabilities_map())
    plan, report = compiler.compile_file(args.spec, harness_override=args.harness)
    if plan is None or not report.is_valid(strict=args.strict):
        report.render(strict=args.strict)
        return 1

    if not args.mock_llm:
        try:
            require_execution(plan)
        except ExecutionUnsupported as exc:
            print(str(exc), file=sys.stderr)
            return 2
        adapters = {plan.adapter_id}
        pending = list(plan.sub_agents.values())
        while pending:
            child = pending.pop()
            adapters.add(child.adapter_id)
            pending.extend(child.sub_agents.values())
        probes = {target: reg.get(target).probe_host() for target in adapters}
        for target, probe in probes.items():
            if probe.status != "ready":
                print(f"Harness {target!r} is not ready: {probe.status}", file=sys.stderr)
                return 2
        plan, report = compiler.compile_file(args.spec, harness_override=args.harness, host_probes=probes)
        if plan is None or not report.is_valid(strict=args.strict):
            report.render(strict=args.strict)
            return 1

    runner = (
        WorkflowRuntime(plan, reg, work_dir=args.work_dir, mock_llm=args.mock_llm)
        if plan.workflow is not None
        else SingleAgentRuntime(plan, reg, work_dir=args.work_dir, mock_llm=args.mock_llm)
    )
    try:
        result = runner.run_turn(args.prompt)
    except ExecutionUnsupported as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"Execution failed ({type(exc).__name__}); no successful result was produced", file=sys.stderr)
        return 2
    if args.format == "json":
        print(
            json.dumps(
                {
                    "agent": result.agent_name,
                    "adapter": result.adapter_id,
                    "blocked": result.blocked,
                    "response": result.response_text,
                    "staged_dir": str(result.staged_dir),
                    "audit_log": result.audit_log,
                    "trajectory": result.trajectory,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"Agent     : {result.agent_name} (harness={result.adapter_id})")
        print(f"Staged Dir: {result.staged_dir}")
        print(f"Fidelity  : {result.trajectory['extra']['fidelity']}")
        print(f"Response  : {result.response_text}")
        print(f"ATIF Steps: {len(result.trajectory['steps'])}")
    return 1 if result.blocked else 0


def cmd_list_plugins(args: argparse.Namespace) -> int:
    subdirs = [p for p in args.catalog_dir.iterdir() if p.is_dir()]
    matched = query_compatible_plugins(subdirs, args.harness, args.harness_version)
    print(json.dumps(matched, ensure_ascii=False, indent=2))
    return 0


def cmd_build_plugin(args: argparse.Namespace) -> int:
    targets = ["claude-code", "codex", "deepseek-harness"] if args.target == "all" else [args.target]
    for tgt in targets:
        dest = args.out / tgt if args.target == "all" else args.out
        files = export_plugin_for_target(args.plugin_dir, tgt, dest, target_harness_version=args.harness_version)
        print(f"[{tgt}] Exported {len(files)} plugin file(s) -> {dest}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="agentspec", description="Composable Agent Spec v0.1 Compiler, Stager & Runtime")
    sub = ap.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Run 4-pass schema, plugin, semantic, and capability validation.")
    p_val.add_argument("spec", type=Path)
    p_val.add_argument("--harness", help="Override `harness.adapter` during validation.")
    p_val.add_argument("--strict", action="store_true", help="Treat degradation warnings as errors.")
    p_val.add_argument("--catalog", type=Path, help="Trusted offline JSON catalog snapshot for implementation and resource-reference checks; does not grant access or load backends.")
    p_val.add_argument("--format", choices=["text", "json"], default="text")
    p_val.add_argument("--execution", action="store_true", help="Also check support for contracts required by an ordinary Agent run (not offline evaluation or management APIs).")
    p_val.set_defaults(func=cmd_validate)

    p_doc = sub.add_parser("doctor", help="Probe host CLIs (claude, codex, pi, dsh) and verify plugin SemVer compatibility.")
    p_doc.add_argument("spec", type=Path, nargs="?")
    p_doc.add_argument("--harness", help="Probe a specific harness adapter.")
    p_doc.add_argument("--strict", action="store_true")
    p_doc.add_argument("--format", choices=["text", "json"], default="text")
    p_doc.set_defaults(func=cmd_doctor)

    p_bld = sub.add_parser("build", help="Generate native harness bundles (`claude-code`, `codex`, `pi`, `deepseek-harness`, or `all`).")
    p_bld.add_argument("spec", type=Path)
    p_bld.add_argument("--target", required=True, help="Target harness id or `all`.")
    p_bld.add_argument("--out", type=Path, required=True, help="Output directory.")
    p_bld.add_argument("--strict", action="store_true")
    p_bld.add_argument("--relax-model", action="store_true")
    p_bld.set_defaults(func=cmd_build)

    p_run = sub.add_parser("run", help="Execute a turn through local MCP/Hook bridge + GuardrailEngine + ATIFEmitter.")
    p_run.add_argument("spec", type=Path)
    p_run.add_argument("--prompt", required=True)
    p_run.add_argument("--harness", help="Override target `harness.adapter`.")
    p_run.add_argument("--work-dir", type=Path, default=None)
    p_run.add_argument("--mock-llm", action="store_true", help="Run deterministic loopback executor without paid API calls.")
    p_run.add_argument("--strict", action="store_true")
    p_run.add_argument("--format", choices=["text", "json"], default="text")
    p_run.set_defaults(func=cmd_run)

    p_lp = sub.add_parser("list-plugins", help="Filter plugins in a catalog directory compatible with a selected harness and version.")
    p_lp.add_argument("catalog_dir", type=Path, help="Directory containing plugin folders.")
    p_lp.add_argument("--harness", required=True, help="Selected harness id (e.g. claude-code, codex, pi, deepseek-harness).")
    p_lp.add_argument("--harness-version", default=None, help="Optional target harness SemVer (e.g. 2.1.332 or 0.1.6-alpha.2).")
    p_lp.set_defaults(func=cmd_list_plugins)

    p_bp = sub.add_parser("build-plugin", help="Export a plugin package to Claude Code, Codex, or DeepSeek Harness native format.")
    p_bp.add_argument("plugin_dir", type=Path, help="Source plugin directory.")
    p_bp.add_argument("--target", required=True, choices=["claude-code", "codex", "deepseek-harness", "all"])
    p_bp.add_argument("--out", type=Path, required=True, help="Output directory.")
    p_bp.add_argument("--harness-version", default=None, help="Target harness SemVer constraint to stamp on manifest.")
    p_bp.set_defaults(func=cmd_build_plugin)

    return ap


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "spec", None) is not None and not args.spec.is_file():
        print(f"agent spec not found: {args.spec}", file=sys.stderr)
        return 2
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
