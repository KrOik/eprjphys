"""Shared gate report assertions and solver import guardrails."""

from __future__ import annotations

import ast
from collections.abc import Iterable
from pathlib import Path
from typing import Any

DEFAULT_FORBIDDEN_SOLVER_IMPORTS: frozenset[str] = frozenset(
    {"adapters", "trimesh", "FreeCAD", "PIL", "cv2"}
)


def finding_codes(
    report_or_findings: dict[str, Any] | Iterable[Any],
    severity: str | None = None,
) -> list[str]:
    """Return finding codes from a gate report dict or an iterable of finding objects/dicts."""
    if isinstance(report_or_findings, dict):
        items = report_or_findings["findings"]
        return [
            f["code"] for f in items if severity is None or f["severity"] == severity
        ]
    codes: list[str] = []
    for item in report_or_findings:
        if isinstance(item, dict):
            if severity is None or item.get("severity") == severity:
                codes.append(item["code"])
        else:
            if severity is None or getattr(item, "severity", None) == severity:
                codes.append(item.code)
    return codes


def finding_code_set(report: dict[str, Any], severity: str | None = None) -> set[str]:
    """Return the set of finding codes from a gate report dict."""
    return set(finding_codes(report, severity=severity))


def findings_for_code(report: dict[str, Any], code: str) -> list[dict[str, Any]]:
    """Return all findings in a gate report matching ``code``."""
    return [f for f in report["findings"] if f["code"] == code]


def assert_no_forbidden_imports(
    module_names: Iterable[str],
    *,
    forbidden: Iterable[str] | None = None,
    solvers_dir: Path | None = None,
) -> None:
    """Assert that the given solver modules do not import forbidden packages."""
    blocked = frozenset(forbidden) if forbidden is not None else DEFAULT_FORBIDDEN_SOLVER_IMPORTS
    root = (
        solvers_dir
        if solvers_dir is not None
        else Path(__file__).resolve().parents[2] / "src" / "eprjphys" / "solvers"
    )
    for fname in module_names:
        tree = ast.parse((root / fname).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                parts = set(name.split("."))
                assert not (parts & blocked), f"{fname} imports forbidden {name}"
