"""Reproducible two-plane coupon. Run after installing the package in editable mode."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path
from time import perf_counter

import numpy as np

from eprjphys.core.ir import BoardGeometry, CopperPolygon, NetInfo, StackupLayer, Via
from eprjphys.solvers import (
    BoardDiscretization,
    CachedDCIRModel,
    DcViaStudy,
    ReturnStudy,
    TerminalSpec,
    ViaSpec,
    compare_field_reference,
)
from eprjphys.solvers.benchmark_reference import load_reference_cases_json
from eprjphys.solvers.gnd_return import (
    DecapElement,
    GndReturnScanConfig,
    NoiseAggressorSpec,
    NoiseVictimSpec,
)


def coupon() -> BoardGeometry:
    boundary = ((0, 0), (16, 0), (16, 8), (0, 8), (0, 0))
    return BoardGeometry(
        name="barrel_coupon",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 0.8e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=[CopperPolygon("GND", layer, boundary) for layer in ("Top", "Bot")],
        vias=[Via("GND", 3.5, 2.5, 0.3, 0.6, "Top", "Bot")],
    )


def bind(board: BoardGeometry, grid: BoardDiscretization) -> CachedDCIRModel:
    return CachedDCIRModel.from_board(
        board,
        "GND",
        [TerminalSpec("ref", "Top", (1.5, 3.5), voltage_v=3.3)],
        [TerminalSpec("load", "Bot", (14.5, 3.5), current_a=1.0)],
        discretization=grid,
    )


def distribution(label: str, samples: list[float]) -> None:
    median, p95 = np.quantile(samples, [0.5, 0.95]) * 1e3
    print(f"{label} n={len(samples)} median_ms={median:.3f} p95_ms={p95:.3f}")


def run_dc(board: BoardGeometry, h: float, reference: Path | None) -> None:
    start = perf_counter()
    grid = BoardDiscretization(board, h)
    model = bind(board, grid)
    study = DcViaStudy(model, "GND")
    print(f"h={h} mm unknowns={model.n_unknown} cold_ms={(perf_counter() - start) * 1e3:.3f}")
    if reference is not None:
        cases = load_reference_cases_json(reference)
        if not cases or any(
            case.case_id != "barrel_coupon" or case.domain != "dc_ir" for case in cases
        ):
            raise ValueError("Expected dc_ir references for case barrel_coupon.")
        baseline = model.solve_with_temperature()
        if not baseline.balance or not baseline.balance.passed:
            raise RuntimeError("Baseline conservation check failed.")
        for case in cases:
            comparison = compare_field_reference(case, dc=baseline)
            print(f"reference={case.solver_source} passed={comparison.passed}")
            for metric in comparison.metrics:
                print(f"  {metric.name} status={metric.status} abs_error={metric.abs_err}")
            if not comparison.passed:
                raise RuntimeError("DC reference tolerance or coverage failure.")

    times, rebuild_times, errors = [], [], []
    for step in range(20):
        vias = [
            ViaSpec(x, 2 + step * h, 0.3, "Top", "Bot", pad_mm=0.6, net="GND")
            for x in (7, 10, 12, 14)
        ]
        changed = replace(
            board,
            vias=board.vias + [Via("GND", v.x_mm, v.y_mm, 0.3, 0.6, "Top", "Bot") for v in vias],
        )
        start = perf_counter()
        trial = study.preview(vias)
        middle = perf_counter()
        full = bind(changed, BoardDiscretization(changed, h)).solve_with_temperature()
        times.append(middle - start)
        rebuild_times.append(perf_counter() - middle)
        errors.append(abs(trial.updated_drop_mv - full.max_ir_drop_v * 1e3))
        np.testing.assert_allclose(trial.updated_loss_w, full.joule_power_w, rtol=1e-7)
    distribution("move four vias", times)
    distribution("full DC", rebuild_times)
    print(f"max_drop_discrepancy_mv={max(errors):.4g}")
    if not np.isfinite(errors).all() or max(errors) > 1e-6:
        raise RuntimeError("Incremental drop differs from rebuilt model.")


def run_ac(board: BoardGeometry) -> None:
    grid = BoardDiscretization(board, 0.2)
    grid.copper("GND")
    cfg = GndReturnScanConfig(
        gnd_net="GND",
        reference_point=("Top", 1.5, 3.5),
        max_ac_cells=64000,
        aggressors=[NoiseAggressorSpec("a", "a", "custom", "Bot", 14.5, 3.5, associated_net="CLK")],
        victims=[NoiseVictimSpec("b", "b", "custom", "Top", 12.5, 3.5)],
        decaps=[DecapElement("C1", "VCC", "GND", "Bot", 13.5, 3.5, 1e-7, 0.6e-9, 0.01)],
    )
    start = perf_counter()
    ac = ReturnStudy(board, 17e6, cfg, discretization=grid)
    print(f"AC setup on shared mesh ms={(perf_counter() - start) * 1e3:.3f}")
    times = []
    for nf in range(22, 52):
        start = perf_counter()
        trial = ac.preview(capacitance_f={"C1": nf * 1e-9})
        times.append(perf_counter() - start)
        if nf == 22:
            print(f"100 to 22 nF signed loop reduction mOhm={trial.saved_loop_mohm[0]:.4f}")
    distribution("17 MHz cap change", times)

    # Full-band 33-point sweep preview reusing AdmittancePattern + per-frequency LU
    sweep_cfg = replace(cfg, dx_mm=0.5, n_points=33, include_dc=True)
    sweep_grid = BoardDiscretization(board, 0.5)
    t_sw = perf_counter()
    ac_sweep = ReturnStudy.for_sweep(board, sweep_cfg, discretization=sweep_grid)
    print(
        f"AC full-band sweep ({len(ac_sweep.frequencies_hz)} pts, dx=0.5 mm) setup ms="
        f"{(perf_counter() - t_sw) * 1e3:.3f}"
    )
    sweep_times = []
    for nf in (10, 22, 47, 68, 100, 220, 470, 1000):
        t0 = perf_counter()
        sw = ac_sweep.preview_sweep(capacitance_f={"C1": nf * 1e-9})
        sweep_times.append(perf_counter() - t0)
        if sw.max_residual > 1e-8:
            raise RuntimeError(f"Full-band sweep residual too large: {sw.max_residual}")
    distribution(f"full-band ({len(ac_sweep.frequencies_hz)} pts) cap change", sweep_times)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reference-json", type=Path, help="External DC targets for the unmodified 0.2 mm coupon."
    )
    args = parser.parse_args()
    sample = coupon()
    run_dc(sample, 0.2, args.reference_json)
    run_dc(sample, 0.125, None)
    run_ac(sample)
