"""Unit tests for unified 8-direction multi-physics benchmark suite runner."""

from __future__ import annotations

from eprjphys.solvers.multiphysics_core.benchmark_report import (
    format_benchmark_json,
    format_benchmark_markdown,
)
from eprjphys.solvers.multiphysics_core.benchmark_suite import (
    run_multiphysics_benchmark_suite,
)


def test_multiphysics_benchmark_suite_all_pass() -> None:
    report = run_multiphysics_benchmark_suite()
    assert report["total"] == 200
    assert report["all_passed"] is True
    assert all(e["passed"] for e in report["entries"])
    md = format_benchmark_markdown(report)
    assert "200/200" in md and "**PASS**" in md
    js = format_benchmark_json(report)
    assert '"total": 200' in js
