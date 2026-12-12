"""Reproducible end-to-end sweep and hot/cold copper preview benchmarks.

Run from the repo root with single-threaded BLAS. Optionally pass --baseline
pointing to a trusted checkout of the pre-change tree.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from dataclasses import replace
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

import numpy as np
import scipy

from benchmark_field_studies import bind, coupon
from eprjphys.core.ir import TraceSegment
from eprjphys.solvers import BoardDiscretization, CopperCellEdit, DcViaStudy, ReturnStudy
from eprjphys.solvers import gnd_return as gnd


def config(module, budget):
    return module.GndReturnScanConfig(
        gnd_net="GND",
        reference_point=("Top", 1.5, 3.5),
        n_points=33,
        dx_mm=0.1,
        max_ac_cells=budget,
        aggressors=[module.NoiseAggressorSpec("a", "a", "custom", "Bot", 14.5, 3.5)],
        victims=[module.NoiseVictimSpec("b", "b", "custom", "Top", 12.5, 3.5)],
        decaps=[module.DecapElement("C1", "VCC", "GND", "Bot", 13.5, 3.5, 1e-7, 0.6e-9, 0.01)],
    )


def load_old(path):
    def load(name):
        spec = importlib.util.spec_from_file_location("old_" + name, path / (name + ".py"))
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module

    old = load("gnd_return")
    old.AdmittancePattern = load("field_operator").AdmittancePattern
    return old


def distribution(samples):
    return dict(median_ms=float(np.median(samples)), p95_ms=float(np.quantile(samples, 0.95)))


def verify(board, cfg, result):
    original = gnd._assemble_and_solve_frequency
    errors = []
    direct_times = []

    def checked(*args, **kwargs):
        trial = original(*args, **kwargs)
        start = perf_counter()
        exact = original(*args, **dict(kwargs, sweep=None))
        direct_times.append(perf_counter() - start)
        errors.append(
            [np.max(np.abs(x - y), initial=0) for x, y in zip(trial[:6], exact[:6], strict=True)]
        )
        return trial

    with patch.object(gnd, "_assemble_and_solve_frequency", checked):
        repeated = gnd.solve_gnd_return_noise_scan(board, cfg)
    assert repeated.frequencies_hz == result.frequencies_hz
    worst = np.max(errors, axis=0)
    if max(worst) > 1e-6:
        raise RuntimeError(f"Full-field comparison failed {worst}")
    return dict(
        voltage_v=float(max(worst[:2])),
        current_a=float(max(worst[2:])),
        direct_assembly_and_solve_ms=1e3 * sum(direct_times),
    )


def run(repeats, baseline, check):
    board = coupon()
    cfg = config(gnd, 30000)
    cases = {"fine_krylov": (gnd, cfg)}
    if baseline:
        old = load_old(baseline / "src/eprjphys/solvers")
        cases["legacy_3600"] = (old, config(old, 3600))
    else:
        cases["coarse_direct"] = (
            gnd,
            replace(cfg, max_ac_cells=3600, sweep_solver="direct", max_refinement_points=0),
        )
    out = dict(numpy=np.__version__, scipy=scipy.__version__, repeats=repeats)
    times = {key: [] for key in cases}
    for i in range(repeats + 1):
        for key in reversed(cases) if i % 2 else cases:
            module, scan = cases[key]
            start = perf_counter()
            item = module.solve_gnd_return_noise_scan(board, scan)
            elapsed = 1e3 * (perf_counter() - start)
            if i:
                times[key].append(elapsed)
            out[key] = dict(
                cells=item.active_gnd_cells + item.active_cavity_cells,
                points=len(item.frequencies_hz),
                max_kcl=item.summary["max_kcl_residual_a"],
                leakage=item.summary["max_leakage_a_per_amp"],
            )
            if key == "fine_krylov":
                fine = item
                for name in (
                    "anchor_frequencies_hz",
                    "direct_fallback_hz",
                    "refinement_points",
                    "krylov_rank",
                    "reduced_points",
                ):
                    out[key][name] = item.summary[name]
    for key, samples in times.items():
        out[key].update(distribution(samples))
    if check:
        comparison = verify(board, cfg, fine)
        out["fine_direct_assembly_and_solve_ms"] = comparison.pop("direct_assembly_and_solve_ms")
        out["max_abs_error_all_points_vs_fine_direct"] = comparison
    # A three-cell hole plus a short, narrow trace in a separate slot.
    p = board.polygons[0]
    holes = (
        ((7, 3), (7.3, 3), (7.3, 3.1), (7, 3.1), (7, 3)),
        ((6, 4), (8, 4), (8, 4.5), (6, 4.5), (6, 4)),
    )
    trace = TraceSegment("GND", "Top", (5.95, 4.25), (8.05, 4.25), 0.045)
    board = replace(board, polygons=[replace(p, holes_mm=holes), board.polygons[1]], traces=[trace])
    grid = BoardDiscretization(board, cfg.dx_mm)
    dc = DcViaStudy(bind(board, grid), "GND")
    ac = ReturnStudy(board, 17e6, cfg, discretization=grid)
    out["preview_cells"] = {"dc": dc._model.n_unknown, "ac": len(ac._response.base)}
    assert all(c.residual < 1e-8 for c in (dc.preview(), ac.preview()))
    for name, study in (("dc", dc), ("ac_17MHz", ac)):
        for kind in ("width", "fill", "width_with_new_nodes"):
            samples = []
            for value in np.linspace(0.6, 1, 31):
                if kind == "fill":
                    edits = dict(
                        copper_cells=[
                            CopperCellEdit("Top", 7.05 + i * 0.1, 3.05, value) for i in range(3)
                        ]
                    )
                else:
                    width = value * 0.09 if kind == "width" else 0.215 + value * 0.03
                    edits = dict(trace_widths_mm={trace: width})
                start = perf_counter()
                change = study.preview(**edits)
                samples.append(1e3 * (perf_counter() - start))
                assert change.residual < 1e-8
            out[name + "_" + kind] = dict(cold_ms=samples[0], **distribution(samples[1:]))
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--verify", action="store_true")
    options = parser.parse_args()
    run(options.repeats, options.baseline, options.verify)
