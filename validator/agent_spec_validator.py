#!/usr/bin/env python3
"""CLI wrapper delegating `agent_spec_validator.py` to the unified `agentspec` v0.1 compiler."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agentspec.compiler import SpecCompiler, load_schema_registry, validate_json_schema  # noqa: E402
from agentspec.diagnostics import DiagnosticReport  # noqa: E402
from agentspec.registry import HarnessRegistry  # noqa: E402


def validate_spec_file(
    spec_path: Path,
    *,
    harness_override: str | None = None,
) -> DiagnosticReport:
    reg = HarnessRegistry()
    compiler = SpecCompiler(reg.capabilities_map())
    _plan, report = compiler.compile_file(spec_path, harness_override=harness_override)
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate a Composable Agent Spec v0.1 bundle.")
    ap.add_argument("spec", type=Path, help="Path to agent.yaml")
    ap.add_argument("--harness", help="Override target `harness.adapter`.")
    ap.add_argument("--strict", action="store_true", help="Promote degradation warnings to errors.")
    ap.add_argument("--format", choices=["text", "json"], default="text")
    args = ap.parse_args(argv)

    if not args.spec.is_file():
        print(f"agent spec not found: {args.spec}", file=sys.stderr)
        return 2

    try:
        report = validate_spec_file(args.spec, harness_override=args.harness)
    except OSError as exc:
        print(f"Load error: {exc}", file=sys.stderr)
        return 2

    report.render(strict=args.strict, fmt=args.format)
    return 0 if report.is_valid(strict=args.strict) else 1


if __name__ == "__main__":
    raise SystemExit(main())
