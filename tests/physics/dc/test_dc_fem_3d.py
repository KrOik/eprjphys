"""Verification tests for the local 3D volumetric DC FEM ROI submodel."""

from __future__ import annotations

import builtins
import math

import numpy as np
import pytest
from shapely.geometry import box

from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    Pad,
    StackupLayer,
    Via,
)
from eprjphys.core.units import oz_to_m
from eprjphys.solvers import (
    DcFem3DResult,
    Roi3DConfig,
    RoiBox,
    TerminalSpec,
    copper_resistivity,
    solve_dc_fem_3d,
    solve_dc_fem_3d_roi,
    solve_dc_ir_from_board,
    solve_roi_refined_ir,
)
from eprjphys.solvers.benchmark_reference import (
    run_skfem_3d_filled_via_calibration,
    run_skfem_3d_thick_copper_calibration,
)
from eprjphys.solvers.mesh_geometry import LayerCopperSpec, ViaSpec

pytestmark = pytest.mark.numerical


def _assert_balance_1e10(res: DcFem3DResult) -> None:
    bal = res.balance
    assert bal.passed is True
    i_scale = max(res.total_current_a, 1.0e-12)
    p_scale = max(abs(res.joule_power_w), 1.0e-18)
    assert bal.max_node_imbalance_a / i_scale < 1.0e-10
    assert bal.port_imbalance_a / i_scale < 1.0e-10
    assert bal.work_error_w / p_scale < 1.0e-10
    assert bal.power_map_error_w / p_scale < 1.0e-10


_THICK_COPPER_CASES = (
    ("4oz", "r_4oz_mohm", oz_to_m(4.0), 0.1950),
    ("10oz", "r_10oz_mohm", oz_to_m(10.0), 0.0827),
    ("1.0mm", "r_1mm_mohm", 1.0e-3, 0.0364),
)
_FILLED_VIA_OZ_CASES = (2.0, 4.0, 6.0)


@pytest.fixture(scope="module")
def thick_copper_3d_results() -> dict[str, tuple[DcFem3DResult, DcFem3DResult]]:
    """Solve each thick-copper (4oz, 10oz, 1.0mm) medium and fine 3D FEM mesh once per module."""
    pytest.importorskip("skfem")
    results: dict[str, tuple[DcFem3DResult, DcFem3DResult]] = {}
    for label, _metric_name, thickness_m, ref_mohm in _THICK_COPPER_CASES:
        layer = LayerCopperSpec(
            name="Top",
            thickness_m=thickness_m,
            polygons=[box(0.0, 0.0, 4.0, 2.0)],
            z_mm=0.5 * thickness_m * 1.0e3,
        )
        v_src = 3.3
        v_snk = v_src - ref_mohm * 1.0e-3 * 10.0
        src = TerminalSpec("SRC", "Top", box(0.0, 0.0, 0.5, 2.0), voltage_v=v_src)
        snk = TerminalSpec("SNK", "Top", box(3.5, 0.0, 4.0, 2.0), voltage_v=v_snk)

        res_med = solve_dc_fem_3d(
            [layer],
            [],
            [src],
            [snk],
            bounds_mm=(0.0, 0.0, 4.0, 2.0),
            temp_c=25.0,
            config=Roi3DConfig(dx_mm=0.0625, dy_mm=0.25, nz_copper=8),
        )
        res_fine = solve_dc_fem_3d(
            [layer],
            [],
            [src],
            [snk],
            bounds_mm=(0.0, 0.0, 4.0, 2.0),
            temp_c=25.0,
            config=Roi3DConfig(dx_mm=0.05, dy_mm=0.2, nz_copper=10),
        )
        results[label] = (res_med, res_fine)
    return results


@pytest.fixture(scope="module")
def filled_via_3d_results() -> dict[float, tuple[DcFem3DResult, DcFem3DResult]]:
    """Solve each filled-via (2, 4, 6 oz) standard and converged 3D FEM mesh once per module."""
    pytest.importorskip("skfem")
    sigma_cu_20 = 1.0 / copper_resistivity(20.0)
    h_diel_mm = 0.8
    results: dict[float, tuple[DcFem3DResult, DcFem3DResult]] = {}
    for oz in _FILLED_VIA_OZ_CASES:
        t_m = oz_to_m(oz)
        t_mm = t_m * 1.0e3
        l_top = LayerCopperSpec("Top", t_m, polygons=[box(0.0, 0.0, 1.2, 0.6)], z_mm=0.5 * t_mm)
        l_bot = LayerCopperSpec(
            "Bot", t_m, polygons=[box(0.8, 0.0, 2.0, 0.6)], z_mm=t_mm + h_diel_mm + 0.5 * t_mm
        )
        via = ViaSpec(
            x_mm=1.0,
            y_mm=0.3,
            drill_mm=0.40,
            start_layer="Top",
            end_layer="Bot",
            pad_mm=0.6,
            plating_m=25.0e-6,
            fill_sigma_s_per_m=sigma_cu_20,
        )
        src = TerminalSpec("SRC", "Top", box(0.0, 0.0, 0.2, 0.6), voltage_v=3.3)
        snk = TerminalSpec("SNK", "Bot", box(1.8, 0.0, 2.0, 0.6), current_a=5.0)

        res_std = solve_dc_fem_3d(
            [l_top, l_bot],
            [via],
            [src],
            [snk],
            bounds_mm=(0.0, 0.0, 2.0, 0.6),
            temp_c=25.0,
            config=Roi3DConfig(dx_mm=0.04, dy_mm=0.04, nz_copper=4, nz_via=6),
        )
        res_ref = solve_dc_fem_3d(
            [l_top, l_bot],
            [via],
            [src],
            [snk],
            bounds_mm=(0.0, 0.0, 2.0, 0.6),
            temp_c=25.0,
            config=Roi3DConfig(dx_mm=0.025, dy_mm=0.025, nz_copper=5, nz_via=8),
        )
        results[oz] = (res_std, res_ref)
    return results


@pytest.mark.parametrize(
    ("label", "thickness_m", "ref_mohm"),
    [
        ("4oz", oz_to_m(4.0), 0.1950),
        ("10oz", oz_to_m(10.0), 0.0827),
        ("1.0mm", 1.0e-3, 0.0364),
    ],
)
def test_3d_thick_copper_top_pad_benchmark_and_convergence(
    label: str,
    thickness_m: float,
    ref_mohm: float,
    thick_copper_3d_results: dict[str, tuple[DcFem3DResult, DcFem3DResult]],
) -> None:
    """4.0 x 2.0 mm top-pad copper bar (10 A, 25 C) matches 3D reference within 1% and converges within 0.5%."""
    pytest.importorskip("skfem")
    assert thickness_m > 0.0
    res_med, res_fine = thick_copper_3d_results[label]

    r_med_mohm = res_med.effective_resistance_ohm * 1.0e3
    r_fine_mohm = res_fine.effective_resistance_ohm * 1.0e3

    rel_err_pct = abs(r_fine_mohm - ref_mohm) / ref_mohm * 100.0
    conv_pct = abs(r_fine_mohm - r_med_mohm) / r_fine_mohm * 100.0

    assert rel_err_pct < 1.0, f"{label}: R={r_fine_mohm:.4f} vs ref={ref_mohm:.4f} ({rel_err_pct:.2f}%)"
    assert conv_pct < 0.5, f"{label}: mesh refinement delta {conv_pct:.2f}% >= 0.5%"
    assert res_fine.vertical_voltage_drop_v > 0.0
    assert res_fine.peak_current_density_3d_a_per_mm2 > 0.0
    _assert_balance_1e10(res_med)
    _assert_balance_1e10(res_fine)


@pytest.mark.parametrize("oz", [2.0, 4.0, 6.0])
def test_3d_solid_copper_filled_via_transition_benchmark(
    oz: float,
    filled_via_3d_results: dict[float, tuple[DcFem3DResult, DcFem3DResult]],
) -> None:
    """0.40 mm solid copper-filled via transition matches converged 3D reference within 1% and >2.5x crowding."""
    pytest.importorskip("skfem")
    res_std, res_ref = filled_via_3d_results[oz]

    rel_err_pct = (
        abs(res_std.effective_resistance_ohm - res_ref.effective_resistance_ohm)
        / res_ref.effective_resistance_ohm
        * 100.0
    )
    assert rel_err_pct < 1.0, f"{oz}oz filled via error {rel_err_pct:.2f}% >= 1.0%"

    # 1D barrel average current density over 0.40 x 0.40 mm solid filled via cross-section.
    j_1d_barrel = 5.0 / (0.40 * 0.40)
    crowding_ratio = res_ref.via_peak_current_density_3d_a_per_mm2 / j_1d_barrel
    assert crowding_ratio > 2.5, f"{oz}oz via corner crowding {crowding_ratio:.2f}x <= 2.5x"

    _assert_balance_1e10(res_std)
    _assert_balance_1e10(res_ref)


def test_3d_plated_hollow_via_vs_conductive_fill() -> None:
    """Adding conductive fill_sigma_s_per_m strictly lowers 3D via resistance vs hollow plated barrel."""
    pytest.importorskip("skfem")
    t_m = oz_to_m(2.0)
    t_mm = t_m * 1.0e3
    h_diel_mm = 0.8
    l_top = LayerCopperSpec("Top", t_m, polygons=[box(0.0, 0.0, 1.4, 0.8)], z_mm=0.5 * t_mm)
    l_bot = LayerCopperSpec(
        "Bot", t_m, polygons=[box(0.6, 0.0, 2.0, 0.8)], z_mm=t_mm + h_diel_mm + 0.5 * t_mm
    )
    src = TerminalSpec("SRC", "Top", box(0.0, 0.0, 0.2, 0.8), voltage_v=3.3)
    snk = TerminalSpec("SNK", "Bot", box(1.8, 0.0, 2.0, 0.8), current_a=2.0)
    cfg = Roi3DConfig(dx_mm=0.04, dy_mm=0.04, nz_copper=3, nz_via=4)

    via_hollow = ViaSpec(
        x_mm=1.0, y_mm=0.4, drill_mm=0.40, start_layer="Top", end_layer="Bot", pad_mm=0.7, plating_m=20.0e-6
    )
    via_filled = ViaSpec(
        x_mm=1.0,
        y_mm=0.4,
        drill_mm=0.40,
        start_layer="Top",
        end_layer="Bot",
        pad_mm=0.7,
        plating_m=20.0e-6,
        fill_sigma_s_per_m=1.0 / copper_resistivity(20.0),
    )

    res_hollow = solve_dc_fem_3d(
        [l_top, l_bot], [via_hollow], [src], [snk], bounds_mm=(0.0, 0.0, 2.0, 0.8), config=cfg
    )
    res_filled = solve_dc_fem_3d(
        [l_top, l_bot], [via_filled], [src], [snk], bounds_mm=(0.0, 0.0, 2.0, 0.8), config=cfg
    )

    assert res_filled.effective_resistance_ohm < res_hollow.effective_resistance_ohm
    _assert_balance_1e10(res_hollow)
    _assert_balance_1e10(res_filled)


def test_3d_temperature_and_tcr_scaling() -> None:
    """3D element conductivity honors spatially varying temp_c and per-layer tcr_per_c."""
    pytest.importorskip("skfem")
    t_m = oz_to_m(4.0)
    custom_tcr = 0.0045
    layer = LayerCopperSpec(
        name="Top",
        thickness_m=t_m,
        polygons=[box(0.0, 0.0, 4.0, 2.0)],
        z_mm=0.5 * t_m * 1.0e3,
        tcr_per_c=custom_tcr,
    )
    src = TerminalSpec("SRC", "Top", box(0.0, 0.0, 0.5, 2.0), voltage_v=1.0)
    snk = TerminalSpec("SNK", "Top", box(3.5, 0.0, 4.0, 2.0), current_a=5.0)
    cfg = Roi3DConfig(dx_mm=0.2, dy_mm=0.25, nz_copper=4)

    r_20 = solve_dc_fem_3d([layer], [], [src], [snk], temp_c=20.0, config=cfg)
    r_100 = solve_dc_fem_3d([layer], [], [src], [snk], temp_c=100.0, config=cfg)

    expected_ratio = 1.0 + custom_tcr * (100.0 - 20.0)
    assert r_100.effective_resistance_ohm / r_20.effective_resistance_ohm == pytest.approx(
        expected_ratio, rel=1.0e-10
    )

    # Spatially varying temperature field (gradient from 20 C to 100 C along x).
    temp_grad = np.linspace(20.0, 100.0, 8)[None, None, :].repeat(4, axis=1)
    r_grad = solve_dc_fem_3d([layer], [], [src], [snk], temp_c=temp_grad, config=cfg)
    assert r_20.effective_resistance_ohm < r_grad.effective_resistance_ohm < r_100.effective_resistance_ohm
    _assert_balance_1e10(r_grad)


def _make_two_layer_via_board(oz: float = 4.0) -> BoardGeometry:
    t_m = oz_to_m(oz)
    board = BoardGeometry(
        "via_3d_board",
        stackup=[
            StackupLayer("Top", 0, "copper", t_m),
            StackupLayer("Core", 1, "dielectric", 0.8e-3),
            StackupLayer("Bot", 2, "copper", t_m),
        ],
    )
    board.polygons.append(
        CopperPolygon("PWR", "Top", ((0.0, 0.0), (5.0, 0.0), (5.0, 2.0), (0.0, 2.0)))
    )
    board.polygons.append(
        CopperPolygon("PWR", "Bot", ((3.0, 0.0), (8.0, 0.0), (8.0, 2.0), (3.0, 2.0)))
    )
    board.pads.append(Pad("J1", "1", "PWR", "Top", 0.5, 1.0, 0.8, 1.6))
    board.pads.append(Pad("U1", "1", "PWR", "Bot", 7.5, 1.0, 0.8, 1.6))
    board.vias.append(
        Via(
            net="PWR",
            x_mm=4.0,
            y_mm=1.0,
            drill_mm=0.4,
            pad_mm=0.8,
            start_layer="Top",
            end_layer="Bot",
            plating_m=25.0e-6,
            fill_sigma_s_per_m=1.0 / copper_resistivity(20.0),
        )
    )
    return board


@pytest.mark.parametrize("bc_mode", ["flux_matched", "dirichlet"])
def test_coupled_roi_3d_via_submodel_and_board_entry_point(bc_mode: str) -> None:
    """solve_roi_refined_ir and solve_dc_ir_from_board couple 3D FEM submodels cleanly."""
    pytest.importorskip("skfem")
    board = _make_two_layer_via_board(oz=4.0)
    roi_box = RoiBox(3.0, 0.25, 5.0, 1.75, reason="via_cluster")
    cfg = Roi3DConfig(dx_mm=0.1, dy_mm=0.1, nz_copper=3, nz_via=4, max_dofs_3d=25_000)

    res_board = solve_dc_ir_from_board(
        board,
        "PWR",
        source_refs=("J1",),
        sink_refs=("U1",),
        v_source=5.0,
        total_current_a=8.0,
        dx_mm=0.25,
        dy_mm=0.25,
        roi_bc_mode=bc_mode,  # type: ignore[arg-type]
        refine_3d_rois=True,
        roi_3d_config=cfg,
        rois=[roi_box],
    )

    assert res_board.roi_refinement is not None
    assert len(res_board.roi_refinement.rois) == 1
    sub = res_board.roi_refinement.rois[0]
    assert sub.fem_3d_result is not None
    fem = sub.fem_3d_result
    assert fem.n_dofs <= cfg.max_dofs_3d
    assert fem.peak_current_density_3d_a_per_mm2 > 0.0
    assert fem.via_peak_current_density_3d_a_per_mm2 > 0.0
    assert fem.vertical_voltage_drop_v > 0.0
    assert fem.joule_power_w > 0.0
    _assert_balance_1e10(fem)

    summary = res_board.roi_refinement.to_summary_dict()
    assert summary["fem_3d_roi_count"] == 1
    assert summary["fem_3d_balance_passed"] is True
    assert "fem_3d" in summary["rois"][0]


def test_default_25d_backward_compatibility_unchanged() -> None:
    """Default 2.5D solve_dc_ir_from_board and solve_roi_refined_ir are unaffected when 3D mode is off."""
    pytest.importorskip("skfem")
    board = _make_two_layer_via_board(oz=4.0)
    res_plain = solve_dc_ir_from_board(
        board,
        "PWR",
        source_refs=("J1",),
        sink_refs=("U1",),
        v_source=5.0,
        total_current_a=4.0,
        dx_mm=0.25,
        dy_mm=0.25,
    )
    assert res_plain.roi_refinement is None

    roi_25d = solve_roi_refined_ir(
        board,
        "PWR",
        coarse_result=res_plain,
        source_refs=("J1",),
        sink_refs=("U1",),
        v_source=5.0,
        total_current_a=4.0,
        rois=[RoiBox(3.0, 0.25, 5.0, 1.75)],
    )
    assert len(roi_25d.rois) == 1
    assert roi_25d.rois[0].fem_3d_result is None
    assert "fem_3d" not in roi_25d.rois[0].to_summary_dict()
    assert "fem_3d_roi_count" not in roi_25d.to_summary_dict()


def test_max_dofs_3d_budget_enforcement() -> None:
    """max_dofs_3d caps DOF count via auto-coarsening and raises under strict_dof_limit."""
    pytest.importorskip("skfem")
    layer = LayerCopperSpec(name="Top", thickness_m=oz_to_m(4.0), polygons=[box(0.0, 0.0, 10.0, 10.0)], z_mm=0.07)
    src = TerminalSpec("SRC", "Top", box(0.0, 0.0, 1.0, 10.0), voltage_v=3.3)
    snk = TerminalSpec("SNK", "Top", box(9.0, 0.0, 10.0, 10.0), current_a=5.0)

    # Auto-coarsening respects max_dofs_3d=600.
    res = solve_dc_fem_3d(
        [layer],
        [],
        [src],
        [snk],
        config=Roi3DConfig(dx_mm=0.1, dy_mm=0.1, nz_copper=3, max_dofs_3d=600),
    )
    assert res.n_dofs <= 600
    _assert_balance_1e10(res)

    # Strict budget raises ValueError immediately.
    with pytest.raises(ValueError, match="max_dofs_3d"):
        solve_dc_fem_3d(
            [layer],
            [],
            [src],
            [snk],
            config=Roi3DConfig(dx_mm=0.1, dy_mm=0.1, nz_copper=3, max_dofs_3d=600, strict_dof_limit=True),
        )


def test_missing_skfem_raises_clear_import_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing scikit-fem raises an ImportError with pip install guidance."""
    real_import = builtins.__import__

    def _blocked_import(name: str, *args, **kwargs):
        if name == "skfem" or name.startswith("skfem."):
            raise ImportError("No module named 'skfem'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _blocked_import)
    layer = LayerCopperSpec(name="Top", thickness_m=oz_to_m(2.0), polygons=[box(0.0, 0.0, 2.0, 1.0)], z_mm=0.035)
    src = TerminalSpec("SRC", "Top", box(0.0, 0.0, 0.5, 1.0), voltage_v=1.0)
    snk = TerminalSpec("SNK", "Top", box(1.5, 0.0, 2.0, 1.0), current_a=1.0)
    with pytest.raises(ImportError, match=r"eprjphys\[fem\]"):
        solve_dc_fem_3d([layer], [], [src], [snk])


def test_benchmark_reference_3d_calibrations(
    thick_copper_3d_results: dict[str, tuple[DcFem3DResult, DcFem3DResult]],
    filled_via_3d_results: dict[float, tuple[DcFem3DResult, DcFem3DResult]],
) -> None:
    """Both 3D calibration benchmarks in benchmark_reference.py pass within 1.0% tolerance."""
    pytest.importorskip("skfem")
    assert callable(solve_dc_fem_3d_roi)
    thick_precomputed = {
        metric_name: thick_copper_3d_results[label][1]
        for label, metric_name, _thickness_m, _ref_mohm in _THICK_COPPER_CASES
    }
    thick_cu = run_skfem_3d_thick_copper_calibration(precomputed_results=thick_precomputed)
    assert thick_cu.passed, f"Thick copper calibration failed: {thick_cu}"

    filled_via = run_skfem_3d_filled_via_calibration(precomputed_results=filled_via_3d_results)
    assert filled_via.passed, f"Filled via calibration failed: {filled_via}"


def test_3d_plated_via_current_density_mesh_independence() -> None:
    """Single plated through-hole via reports mesh-independent true copper barrel |J| across dxy=0.15..0.80 mm."""
    pytest.importorskip("skfem")
    t_m = oz_to_m(1.0)
    t_mm = t_m * 1.0e3
    h_diel_mm = 1.6 - 2.0 * t_mm
    drill_mm = 0.30
    plating_m = 25.0e-6
    current_a = 2.0

    r_o = 0.5 * drill_mm
    r_i = r_o - plating_m * 1.0e3
    a_cu_mm2 = math.pi * (r_o**2 - r_i**2)
    j_analytical = current_a / a_cu_mm2  # ~92.60 A/mm^2

    l_top = LayerCopperSpec("Top", t_m, polygons=[box(0.0, 0.0, 4.0, 4.0)], z_mm=0.5 * t_mm)
    l_bot = LayerCopperSpec(
        "Bot", t_m, polygons=[box(0.0, 0.0, 4.0, 4.0)], z_mm=t_mm + h_diel_mm + 0.5 * t_mm
    )
    via = ViaSpec(
        x_mm=2.0,
        y_mm=2.0,
        drill_mm=drill_mm,
        start_layer="Top",
        end_layer="Bot",
        pad_mm=0.6,
        plating_m=plating_m,
    )
    src = TerminalSpec("SRC", "Top", box(0.0, 0.0, 4.0, 4.0), voltage_v=1.0)
    snk = TerminalSpec("SNK", "Bot", box(0.0, 0.0, 4.0, 4.0), current_a=current_a)

    results = {}
    for dxy in (0.15, 0.25, 0.40, 0.80):
        res = solve_dc_fem_3d(
            [l_top, l_bot],
            [via],
            [src],
            [snk],
            bounds_mm=(0.0, 0.0, 4.0, 4.0),
            temp_c=25.0,
            config=Roi3DConfig(dx_mm=dxy, dy_mm=dxy, nz_copper=2, nz_via=4),
        )
        _assert_balance_1e10(res)
        results[dxy] = res

        j_via = res.via_peak_current_density_3d_a_per_mm2
        rel_err = abs(j_via - j_analytical) / j_analytical
        assert rel_err < 0.20, (
            f"dxy={dxy} mm: via_peak_j={j_via:.3f} A/mm^2 deviates from analytical "
            f"{j_analytical:.3f} A/mm^2 by {rel_err * 100.0:.2f}%"
        )
        assert float(np.max(res.element_j_mag_a_per_mm2)) >= 0.95 * j_analytical

    # Coarse single-cell barrel (dxy=0.80 mm) has pure 1D axial gradient -> matches analytical J_cu within 1%.
    assert results[0.80].via_peak_current_density_3d_a_per_mm2 == pytest.approx(j_analytical, rel=0.01)

    # Effective resistance and Joule power remain consistent across mesh refinement.
    r_values = [r.effective_resistance_ohm for r in results.values()]
    p_values = [r.joule_power_w for r in results.values()]
    assert (max(r_values) - min(r_values)) / min(r_values) < 0.06
    assert (max(p_values) - min(p_values)) / min(p_values) < 0.06


def test_3d_conductive_fill_via_current_density_and_balance() -> None:
    """Conductive-fill plated via computes barrel |J| with sigma_cu and fill-only via falls back to sigma_fill."""
    pytest.importorskip("skfem")
    t_m = oz_to_m(1.0)
    t_mm = t_m * 1.0e3
    h_diel_mm = 1.6 - 2.0 * t_mm
    drill_mm = 0.30
    plating_m = 25.0e-6
    current_a = 2.0

    r_o = 0.5 * drill_mm
    r_i = r_o - plating_m * 1.0e3
    a_cu_mm2 = math.pi * (r_o**2 - r_i**2)
    a_fill_mm2 = math.pi * (r_i**2)

    sigma_cu_20 = 1.0 / copper_resistivity(20.0)
    sigma_cu_25 = 1.0 / copper_resistivity(25.0)
    sigma_fill_20 = 0.25 * sigma_cu_20
    sigma_fill_25 = 0.25 * sigma_cu_25

    g_cu = sigma_cu_25 * a_cu_mm2
    g_fill = sigma_fill_25 * a_fill_mm2
    j_cu_analytical = (current_a * g_cu / (g_cu + g_fill)) / a_cu_mm2

    l_top = LayerCopperSpec("Top", t_m, polygons=[box(0.0, 0.0, 4.0, 4.0)], z_mm=0.5 * t_mm)
    l_bot = LayerCopperSpec(
        "Bot", t_m, polygons=[box(0.0, 0.0, 4.0, 4.0)], z_mm=t_mm + h_diel_mm + 0.5 * t_mm
    )
    src = TerminalSpec("SRC", "Top", box(0.0, 0.0, 4.0, 4.0), voltage_v=1.0)
    snk = TerminalSpec("SNK", "Bot", box(0.0, 0.0, 4.0, 4.0), current_a=current_a)

    via_parallel = ViaSpec(
        x_mm=2.0,
        y_mm=2.0,
        drill_mm=drill_mm,
        start_layer="Top",
        end_layer="Bot",
        pad_mm=0.6,
        plating_m=plating_m,
        fill_sigma_s_per_m=sigma_fill_20,
    )
    res_coarse = solve_dc_fem_3d(
        [l_top, l_bot],
        [via_parallel],
        [src],
        [snk],
        bounds_mm=(0.0, 0.0, 4.0, 4.0),
        temp_c=25.0,
        config=Roi3DConfig(dx_mm=0.80, dy_mm=0.80, nz_copper=2, nz_via=4),
    )
    res_med = solve_dc_fem_3d(
        [l_top, l_bot],
        [via_parallel],
        [src],
        [snk],
        bounds_mm=(0.0, 0.0, 4.0, 4.0),
        temp_c=25.0,
        config=Roi3DConfig(dx_mm=0.25, dy_mm=0.25, nz_copper=2, nz_via=4),
    )
    _assert_balance_1e10(res_coarse)
    _assert_balance_1e10(res_med)
    assert res_coarse.via_peak_current_density_3d_a_per_mm2 == pytest.approx(j_cu_analytical, rel=0.01)
    assert 0.95 * j_cu_analytical <= res_med.via_peak_current_density_3d_a_per_mm2 <= 1.30 * j_cu_analytical

    # Fill-only via (plating_m=0): elem_f_cu == 0, elem_f_fill > 0 -> falls back to sigma_fill.
    via_fill_only = ViaSpec(
        x_mm=2.0,
        y_mm=2.0,
        drill_mm=drill_mm,
        start_layer="Top",
        end_layer="Bot",
        pad_mm=0.6,
        plating_m=0.0,
        fill_sigma_s_per_m=sigma_fill_20,
    )
    res_fill_only = solve_dc_fem_3d(
        [l_top, l_bot],
        [via_fill_only],
        [src],
        [snk],
        bounds_mm=(0.0, 0.0, 4.0, 4.0),
        temp_c=25.0,
        config=Roi3DConfig(dx_mm=0.80, dy_mm=0.80, nz_copper=2, nz_via=4),
    )
    _assert_balance_1e10(res_fill_only)
    j_fill_only_analytical = current_a / (math.pi * r_o**2)
    assert res_fill_only.via_peak_current_density_3d_a_per_mm2 == pytest.approx(
        j_fill_only_analytical, rel=0.01
    )
