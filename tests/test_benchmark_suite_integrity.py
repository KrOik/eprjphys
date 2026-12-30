"""Integrity audit for the canonical EprjPhys multiphysics benchmark suite."""

from __future__ import annotations

import time

from eprjphys.solvers.multiphysics_core.benchmark_report import (
    format_benchmark_json,
    format_benchmark_markdown,
)
from eprjphys.solvers.multiphysics_core.benchmark_suite import (
    run_multiphysics_benchmark_suite,
)


def test_benchmark_suite_global_integrity() -> None:
    t0 = time.perf_counter()
    rep = run_multiphysics_benchmark_suite()
    elapsed_s = time.perf_counter() - t0

    assert rep["all_passed"] is True
    assert rep["total"] == rep["passed"]
    assert rep["total"] >= 155
    assert elapsed_s < 5.0

    keys = [(e["direction"], e["solver"]) for e in rep["entries"]]
    assert len(keys) == len(set(keys)), "Duplicate benchmark (direction, solver) entry!"
    assert all(e["confidence"] in {"verified", "screen_only"} for e in rep["entries"])

    md = format_benchmark_markdown(rep)
    js = format_benchmark_json(rep)
    assert f"{rep['total']}/{rep['total']}" in md
    assert f'"total": {rep["total"]}' in js
