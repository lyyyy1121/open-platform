"""Validation errors, plugin compatibility warnings, and SemVer version range matching."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, TextIO


class Severity(str, Enum):
    ERROR = "error"
    WARN = "warning"
    INFO = "info"


@dataclass(frozen=True)
class Diagnostic:
    """Five-element structured diagnostic: code/severity, location/provenance, expected/actual, impact, remediations."""

    code: str
    severity: Severity
    message: str
    location: str
    expected: str = ""
    actual: str = ""
    impact: str = ""
    remediations: tuple[str, ...] = ()
    provenance: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity.value,
            "message": self.message,
            "location": self.location,
            "provenance": list(self.provenance),
            "expected": self.expected,
            "actual": self.actual,
            "impact": self.impact,
            "remediations": list(self.remediations),
        }

    def format_human(self, *, promote_warn: bool = False) -> str:
        eff_sev = (
            "ERROR"
            if self.severity == Severity.ERROR or (promote_warn and self.severity == Severity.WARN)
            else ("WARN" if self.severity == Severity.WARN else "INFO")
        )
        chain = f" ({' -> '.join(self.provenance)})" if self.provenance else ""
        lines = [
            f"{eff_sev} [{self.code}] {self.message}",
            f"  --> {self.location}{chain}",
        ]
        if self.expected or self.actual or self.impact:
            lines.append("   |")
            if self.expected:
                lines.append(f"   |  expect: {self.expected}")
            if self.actual:
                lines.append(f"   |  actual: {self.actual}")
            if self.impact:
                lines.append(f"   |  impact: {self.impact}")
            lines.append("   |")
        if self.remediations:
            if len(self.remediations) == 1:
                lines.append(f"   = help: {self.remediations[0]}")
            else:
                lines.append("   = help: Choose one of:")
                for idx, rem in enumerate(self.remediations, 1):
                    lines.append(f"     {idx}. {rem}")
        return "\n".join(lines)


@dataclass
class DiagnosticReport:
    items: list[Diagnostic] = field(default_factory=list)

    def add(self, diag: Diagnostic) -> None:
        self.items.append(diag)

    def error(
        self,
        code: str,
        location: str,
        message: str,
        *,
        expected: str = "",
        actual: str = "",
        impact: str = "",
        remediations: tuple[str, ...] | list[str] = (),
        provenance: tuple[str, ...] | list[str] = (),
    ) -> None:
        self.items.append(
            Diagnostic(
                code=code,
                severity=Severity.ERROR,
                message=message,
                location=location,
                expected=expected,
                actual=actual,
                impact=impact,
                remediations=tuple(remediations),
                provenance=tuple(provenance),
            )
        )

    def warn(
        self,
        code: str,
        location: str,
        message: str,
        *,
        expected: str = "",
        actual: str = "",
        impact: str = "",
        remediations: tuple[str, ...] | list[str] = (),
        provenance: tuple[str, ...] | list[str] = (),
    ) -> None:
        self.items.append(
            Diagnostic(
                code=code,
                severity=Severity.WARN,
                message=message,
                location=location,
                expected=expected,
                actual=actual,
                impact=impact,
                remediations=tuple(remediations),
                provenance=tuple(provenance),
            )
        )

    def info(self, code: str, location: str, message: str) -> None:
        self.items.append(Diagnostic(code=code, severity=Severity.INFO, message=message, location=location))

    @property
    def errors(self) -> list[Diagnostic]:
        return [d for d in self.items if d.severity == Severity.ERROR]

    @property
    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.items if d.severity == Severity.WARN]

    def is_valid(self, *, strict: bool = False) -> bool:
        if self.errors:
            return False
        if strict and self.warnings:
            return False
        return True

    def render(self, *, strict: bool = False, fmt: str = "text", stream: TextIO = sys.stdout) -> None:
        if fmt == "json":
            payload = {
                "valid": self.is_valid(strict=strict),
                "error_count": len(self.errors) + (len(self.warnings) if strict else 0),
                "warning_count": 0 if strict else len(self.warnings),
                "diagnostics": [d.to_dict() for d in self.items],
            }
            stream.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            return

        if self.is_valid(strict=strict):
            warn_note = f" ({len(self.warnings)} warning(s))" if self.warnings else ""
            stream.write(f"OK: agent spec v0.1 validates{warn_note}.\n")
            for item in self.items:
                if item.severity in (Severity.WARN, Severity.INFO):
                    stream.write(item.format_human(promote_warn=False) + "\n")
            return

        err_total = len(self.errors) + (len(self.warnings) if strict else 0)
        stream.write(f"INVALID: {err_total} error(s), {len(self.warnings)} warning(s)\n")
        for item in self.items:
            stream.write(item.format_human(promote_warn=strict) + "\n")


# ── SemVer Parser & Range Evaluator (Pure Stdlib) ──────────────────────────

_SEMVER_EXTRACT_RE = re.compile(r"v?(\d+)\.(\d+)(?:\.(\d+))?")
_CLAUSE_RE = re.compile(r"^(>=|<=|>|<|=|\^|~)?\s*v?(\d+)(?:\.(\d+|x|\*))?(?:\.(\d+|x|\*))?$")


def parse_semver(raw: str) -> tuple[int, int, int] | None:
    """Extract `(major, minor, patch)` from a version string or `--version` output."""
    m = _SEMVER_EXTRACT_RE.search(raw.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)


def satisfies_semver(version_str: str, range_expr: str) -> bool:
    """Evaluate comma/space-separated SemVer constraints (`>=2.1.0`, `^0.80.4`, `~1.2.0`)."""
    ver = parse_semver(version_str)
    if ver is None:
        return False
    tokens = [t.strip() for t in re.split(r"[,]+|\s+(?=[><=^~])", range_expr.strip()) if t.strip()]
    if not tokens:
        return True

    for tok in tokens:
        if tok in ("*", "x", "latest"):
            continue
        m = _CLAUSE_RE.match(tok)
        if not m:
            return False
        op = m.group(1) or "="
        maj = int(m.group(2))
        min_raw, pat_raw = m.group(3), m.group(4)
        wild_min = min_raw in (None, "x", "*")
        wild_pat = pat_raw in (None, "x", "*")
        minor = 0 if wild_min else int(min_raw)  # type: ignore[arg-type]
        patch = 0 if wild_pat else int(pat_raw)  # type: ignore[arg-type]
        target = (maj, minor, patch)

        if op == "=":
            if wild_min:
                if ver[0] != maj:
                    return False
            elif wild_pat:
                if ver[:2] != (maj, minor):
                    return False
            elif ver != target:
                return False
        elif op == ">=":
            if ver < target:
                return False
        elif op == ">":
            if ver <= target:
                return False
        elif op == "<=":
            upper = (maj, 999999, 999999) if wild_min else ((maj, minor, 999999) if wild_pat else target)
            if ver > upper:
                return False
        elif op == "<":
            if ver >= target:
                return False
        elif op == "^":
            if ver < target:
                return False
            if maj > 0:
                upper = (maj + 1, 0, 0)
            elif minor > 0:
                upper = (0, minor + 1, 0)
            else:
                upper = (0, 0, patch + 1)
            if ver >= upper:
                return False
        elif op == "~":
            if ver < target:
                return False
            upper = (maj + 1, 0, 0) if wild_min else (maj, minor + 1, 0)
            if ver >= upper:
                return False
    return True
