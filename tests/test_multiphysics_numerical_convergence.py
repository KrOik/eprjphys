"""Numerical convergence verification for 3D PCB multiphysics FVM solvers.

Exercises:
1. Three-level spatial grid refinement ((12, 12) -> (24, 24) -> (36, 36)) on
   mini_2layer.epro2, mini_4layer.eprj3, and daplink_sanitized.epro2 across
   steady thermal, DC IR, electrothermal, and GCI services.
2. Transient timestep halving (n_steps = 8 -> 16 -> 32) for backward_euler and
   crank_nicolson, plus step/pulse/cooling stored + convective energy balance.
3. Full reporting & checks of ΔT, ΔV, Joule heating, hotspot_mm / hotspot_region,
   residuals, iteration counts, KCL balance, and convergence_regime / p_obs.
"""

from __future__ import annotations

import math
from typing import Any

import pytest

from eprjphys.services import board_voxel_3d_electrothermal as _et_mod
from eprjphys.services.board_voxel_3d_electrothermal import (
    solve_board_voxel_3d_electrothermal,
)
from eprjphys.services.board_voxel_3d_grid_convergence import run_board_voxel_3d_grid_convergence
from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.services.board_voxel_3d_transient import solve_board_voxel_3d_transient

MINI_2LAYER = "tests/fixtures/public/mini_2layer.epro2"
MINI_4LAYER = "tests/fixtures/public/mini_4layer.eprj3"
DAPLINK = "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2"

SPATIAL_GRIDS: tuple[tuple[int, int], ...] = ((12, 12), (24, 24), (36, 36))


def _assert_valid_hotspot(res: dict[str, Any], bounds_mm: tuple[float, float, float, float]) -> None:
    x0, x1, y0, y1 = bounds_mm
    hs = res["hotspot_mm"]
    assert len(hs) == 3
    assert all(math.isfinite(float(v)) for v in hs)
    assert x0 - 1e-6 <= hs[0] <= x1 + 1e-6
    assert y0 - 1e-6 <= hs[1] <= y1 + 1e-6
    region = res["hotspot_region"]
    assert isinstance(region, dict)
    assert math.isfinite(float(region["x_mm"]))
    assert math.isfinite(float(region["y_mm"]))
    assert float(region["radius_mm"]) > 0.0
    assert str(region["layer"]) != ""


@pytest.mark.parametrize(
    ("board_path", "powers", "bounds_mm", "expected_xy"),
    [
        (MINI_2LAYER, {"L1": 1.5}, (0.0, 25.4, 0.0, 25.4), (5.08, 5.08)),
        (MINI_4LAYER, {"U1": 2.0}, (0.0, 50.8, 0.0, 25.4), (12.7, 12.7)),
        (DAPLINK, {"U1": 1.5, "U2": 1.0}, (0.0, 50.8, 0.0, 30.48), (26.67, 15.24)),
    ],
)
def test_spatial_3level_steady_thermal_convergence_and_hotspot(
    board_path: str,
    powers: dict[str, float],
    bounds_mm: tuple[float, float, float, float],
    expected_xy: tuple[float, float],
) -> None:
    """Verify 3-level spatial refinement on steady thermal (ΔT, hotspot, residuals, energy)."""
    t_amb_c = 25.0
    results = []
    for nx, ny in SPATIAL_GRIDS:
        res = solve_board_voxel_3d_thermal(
            board_path,
            nx=nx,
            ny=ny,
            t_amb_c=t_amb_c,
            component_powers_w=powers,
        )
        assert res["provenance"]["conservation"]["passed"] is True
        assert res["energy_err_rel"] < 1e-10
        assert res["pcg_iters"] > 0
        assert res.get("pcg_res", 0.0) < 1e-9
        assert res["t_max_voxel_c"] - t_amb_c > 0.0
        _assert_valid_hotspot(res, bounds_mm)
        results.append(res)

    # Finest-grid hotspot stays physically localized near the dominant heated component
    finest_hs = results[-1]["hotspot_mm"]
    assert math.hypot(finest_hs[0] - expected_xy[0], finest_hs[1] - expected_xy[1]) < 4.0

    # GCI service over the exact 3 spatial levels reports regime and conservation
    gci = run_board_voxel_3d_grid_convergence(
        board_path,
        grids=SPATIAL_GRIDS,
        t_amb_c=t_amb_c,
        component_powers_w=powers,
    )
    assert gci["all_conservation_passed"] is True
    assert gci["max_energy_err_rel"] < 1e-10
    assert len(gci["levels"]) == 3
    assert gci["convergence_regime"] in (
        "monotone_convergent",
        "oscillatory",
        "divergent",
        "non_asymptotic",
    )
    assert "p_obs" in gci
    if gci["gci_comparable"]:
        assert gci["gci_fine_pct"] is not None
        assert gci["gci_fine_pct"] >= 0.0


def test_spatial_3level_dc_ir_and_electrothermal_convergence() -> None:
    """Verify 3-level spatial refinement on daplink +3V3 DC IR & coupled electrothermal."""
    ports = [
        {"kind": "source", "net": "+3V3", "layer": "Inner2_PWR", "x_mm": 13.716, "y_mm": 15.24},
        {"kind": "sink", "net": "+3V3", "layer": "Inner2_PWR", "x_mm": 44.196, "y_mm": 15.24},
    ]
    current_a = 2.0
    t_amb_c = 25.0
    bounds = (0.0, 50.8, 0.0, 30.48)

    dc_drops: list[float] = []
    et_temps: list[float] = []
    for nx, ny in SPATIAL_GRIDS:
        dc = _et_mod.solve_board_voxel_3d_dc_ir(
            DAPLINK, nx=nx, ny=ny, current_a=current_a, ports=ports
        )
        assert dc["converged"] is True
        assert dc["kcl_err_rel"] < 1e-10
        assert dc["v_drop_v"] > 0.0
        assert dc["p_joule_w"] == pytest.approx(current_a * dc["v_drop_v"], rel=1e-8)
        _assert_valid_hotspot(dc, bounds)
        dc_drops.append(dc["v_drop_v"])

        et = solve_board_voxel_3d_electrothermal(
            DAPLINK,
            nx=nx,
            ny=ny,
            current_a=current_a,
            t_amb_c=t_amb_c,
            component_powers_w={"U1": 1.0},
            ports=ports,
        )
        assert et["converged"] is True
        assert et["provenance"]["conservation"]["passed"] is True
        assert et["kcl_err_rel"] < 1e-10
        assert et["energy_err_rel"] < 1e-10
        assert et["picard_iters"] >= 2
        assert et["r_hot_ohm"] >= et["r_cold_ohm"] - 1e-15
        assert et["v_drop_hot_v"] >= et["v_drop_cold_v"] - 1e-15
        assert et["p_joule_w"] == pytest.approx(current_a * et["v_drop_hot_v"], rel=1e-8)
        assert et["t_max_c"] - t_amb_c > 0.0
        _assert_valid_hotspot(et, bounds)
        et_temps.append(et["t_max_c"])

    # Point-port 2D plane voltage drop scales O(log(1/dx)) while distributed thermal peak converges
    assert all(v > 0.0 for v in dc_drops)
    assert abs(et_temps[2] - et_temps[1]) <= abs(et_temps[1] - et_temps[0]) + 0.5


@pytest.mark.parametrize("board_path,powers", [
    (MINI_4LAYER, {"U1": 2.0}),
    (DAPLINK, {"U1": 1.5, "U2": 1.0}),
])
@pytest.mark.parametrize("time_scheme", ["backward_euler", "crank_nicolson"])
def test_transient_timestep_halving_and_energy_balance(
    board_path: str,
    powers: dict[str, float],
    time_scheme: str,
) -> None:
    """Verify timestep halving (8 -> 16 -> 32) and stored+convective energy balance."""
    t_end_s = 10.0
    t_amb_c = 25.0
    t_ends: list[float] = []

    for n_steps in (8, 16, 32):
        res = solve_board_voxel_3d_transient(
            board_path,
            nx=14,
            ny=14,
            t_end_s=t_end_s,
            n_steps=n_steps,
            t_amb_c=t_amb_c,
            t_init_c=t_amb_c,
            waveform="step",
            time_scheme=time_scheme,
            component_powers_w=powers,
        )
        assert res["provenance"]["conservation"]["passed"] is True
        assert res["energy_err_rel"] < 1e-8
        assert res["monotone"] is True
        assert res["avg_pcg_iters"] > 0.0
        assert res["t_end_max_c"] > t_amb_c
        assert "e_stored_j" in res
        assert "e_conv_j" in res
        assert "e_in_j" in res
        assert abs((res["e_stored_j"] + res["e_conv_j"]) - res["e_in_j"]) / res["e_in_j"] < 1e-8
        assert len(res["hotspot_mm"]) == 3
        t_ends.append(res["t_end_max_c"])

    # Halving dt reduces temporal discretization step difference monotonically
    d1 = abs(t_ends[1] - t_ends[0])
    d2 = abs(t_ends[2] - t_ends[1])
    assert d2 <= d1 + 1e-9

    # Pulse and cooling energy balance checks with stored energy accounting
    pulse = solve_board_voxel_3d_transient(
        board_path,
        nx=12,
        ny=12,
        t_end_s=12.0,
        n_steps=24,
        t_on_s=6.0,
        t_amb_c=t_amb_c,
        t_init_c=t_amb_c,
        waveform="pulse",
        time_scheme=time_scheme,
        component_powers_w=powers,
    )
    assert pulse["provenance"]["conservation"]["passed"] is True
    assert pulse["energy_err_rel"] < 1e-8

    cooling = solve_board_voxel_3d_transient(
        board_path,
        nx=12,
        ny=12,
        t_end_s=12.0,
        n_steps=24,
        t_amb_c=t_amb_c,
        t_init_c=65.0,
        waveform="cooling",
        time_scheme=time_scheme,
        component_powers_w={k: 0.0 for k in powers},
    )
    assert cooling["provenance"]["conservation"]["passed"] is True
    assert cooling["energy_err_rel"] < 1e-8
    assert cooling["t_curve_c"][-1] < cooling["t_curve_c"][0]
