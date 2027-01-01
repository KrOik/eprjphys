"""Independent heat balance, narrow copper, isolated foil and package regressions."""

import re
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest
import shapely
from shapely.affinity import rotate

from eprjphys.core.ir import BoardGeometry, Component, CopperPolygon, StackupLayer
from eprjphys.core.thermal_ratings import evidence_for, load_thermal_evidence_db
from eprjphys.solvers import thermal_25d
from eprjphys.solvers.dc_ir_25d import CachedDCIRModel, LayerCopperSpec, TerminalSpec
from eprjphys.solvers.mesh_geometry import _narrow_trace_cover
from eprjphys.solvers.path_heating import local_heating
from eprjphys.solvers.roi_zoom import solve_roi_refined_ir
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    ThermalLayerSpec,
    ThermalMaterialProps,
    compute_board_thermal_copper_fill,
)


def plate(ambient=25.0, **kwargs):
    mat = ThermalMaterialProps(
        h_conv_top_w_per_m2k=4.0, h_conv_bottom_w_per_m2k=4.0, emissivity=0.9, **kwargs
    )
    return CachedThermalModel.from_specs(
        [ThermalLayerSpec(name, 35e-6, 1.0) for name in ("T", "B")],
        [0.5, 1.5],
        [0.5, 1.5],
        1.0,
        1.0,
        materials=mat,
        ambient_temp_c=ambient,
    )


@pytest.mark.parametrize("target", [200.0, 580.0, 1000.0])
def test_hot_plate_true_fourth_power_and_truncated_balance(target):
    model = plate()

    def watts(t):
        return 1e-6 * (4 * (t - 25.0) + 0.9 * 5.670374419e-8 * ((t + 273.15) ** 4 - 298.15**4))

    power = np.full((2, 2, 2), watts(target))
    r = model.solve_with_joule(power, rad_tol_c=1e-8, rad_max_iter=15)
    assert r.boundary_converged
    np.testing.assert_allclose(r.temperature_c, target, atol=1e-7, rtol=0.0)
    early = model.solve_with_joule(power, rad_max_iter=1, rad_tol_c=1e-12)
    assert not early.boundary_converged
    loss = watts(early.temperature_c).sum()
    assert early.ambient_heat_w == pytest.approx(loss, rel=1e-11)
    assert early.heat_balance_error_w == pytest.approx(abs(loss - power.sum()), rel=1e-10)


def test_material_preserves_entered_h_and_static_bottom():
    assert ThermalMaterialProps(airflow_m_per_s=0).h_conv_bottom_w_per_m2k == 8.0
    both = ThermalMaterialProps(
        airflow_m_per_s=1.5, h_conv_top_w_per_m2k=17.0, h_conv_bottom_w_per_m2k=6.0
    )
    assert (both.h_conv_top_w_per_m2k, both.h_conv_bottom_w_per_m2k) == (17.0, 6.0)
    auto = ThermalMaterialProps(airflow_m_per_s=2.0, airflow_side="top")
    assert auto.h_conv_top_w_per_m2k == pytest.approx(17.6)
    assert auto.h_conv_bottom_w_per_m2k == 8.0


@pytest.mark.parametrize("vertical", [False, True])
def test_rectangular_cell_line_resistance(vertical):
    dx, dy, width = 0.4, 0.8, 0.15
    x, y = (np.arange(10) + 0.5) * dx, (np.arange(10) + 0.5) * dy
    a, b = ((x[2], y[1]), (x[2], y[8])) if vertical else ((x[1], y[2]), (x[8], y[2]))
    values = _narrow_trace_cover(np.array([[*a, *b, width]]), np.ones((10, 10), bool), x, y, dx, dy)
    fill = values[4, 2] if vertical else values[2, 4]
    pitch, span = (dy, dx) if vertical else (dx, dy)
    # R_square * pitch/(fill * transverse width) == R_square * pitch/trace width.
    assert pitch / (fill * span) == pytest.approx(pitch / width)


def test_thin_diagonal_path_matches_strip_voltage_and_joule_heat():
    w, length, contact = 0.15, 4.0, 0.2
    strip, a, b = (
        rotate(g, 45, origin=(0, 0))
        for g in (
            shapely.box(0, 0, length, w),
            shapely.box(0, 0, contact, w),
            shapely.box(length - contact, 0, length, w),
        )
    )
    result = local_heating(strip, a, b, demand_a=1.5, copper_um=35, rise_c=30)
    expected_r = (length - 2 * contact) / w * result["resistivity_ohm_m"] / 35e-6
    fine = result["meshes"][-1]
    assert fine["resistance_mohm"] / 1000 == pytest.approx(expected_r, rel=0.06)
    assert fine["loss_mw"] / 1000 == pytest.approx(1.5**2 * expected_r, rel=0.06)
    expected_dt = (1.5 * expected_r) ** 2 / (
        8 * result["resistivity_ohm_m"] * result["conductivity_w_mk"]
    )
    assert fine["equal_pad_rise_c"] == pytest.approx(expected_dt, rel=0.12)


def test_parallel_roi_voltage_envelope_not_series():
    # Two separated strips on one rail share a nominal source voltage but
    # each carries its own 0.5 A. Refine one window per branch, not in series.
    ys = (0.0, 3.0)
    board = BoardGeometry(
        "parallel",
        stackup=[StackupLayer("T", 0, "copper", 35e-6)],
        polygons=[
            CopperPolygon("V", "T", tuple(shapely.box(0, y, 10, y + 1).exterior.coords)) for y in ys
        ],
    )
    sources = [
        TerminalSpec(f"S{i}", "T", shapely.box(0, y, 1, y + 1), voltage_v=1.0)
        for i, y in enumerate(ys)
    ]
    sinks = [
        TerminalSpec(f"K{i}", "T", shapely.box(9, y, 10, y + 1), current_a=0.5)
        for i, y in enumerate(ys)
    ]
    r = solve_roi_refined_ir(
        board,
        "V",
        sources=sources,
        sinks=sinks,
        temp_c=20.0,
        dx_coarse_mm=0.5,
        dy_coarse_mm=0.5,
        dx_fine_mm=0.125,
        dy_fine_mm=0.125,
        rois=[(-1, -1, 11, 1.25), (-1, 2.75, 11, 5.0)],
    )
    assert len(r.rois) == 2
    one, two = r.rois
    assert abs(one.delta_v_correction_mv) > 0.01
    assert one.fine_roi_drop_mv == pytest.approx(two.fine_roi_drop_mv, abs=1e-8)
    assert r.refined_max_ir_drop_mv == pytest.approx(one.fine_roi_drop_mv, abs=1e-8)
    assert r.total_delta_v_correction_mv == pytest.approx(one.delta_v_correction_mv, abs=1e-8)


def test_dimension_family_evidence_not_confused_with_pin_count():
    rows = [
        v
        for v in load_thermal_evidence_db().values()
        if (v.get("canonical_package") or "").startswith(("QFN-", "DFN-"))
        and re.match(r"^(?:Q|D)FN-\d+(?:\.\d+)?x", v["canonical_package"])
    ]
    assert len(rows) >= 27
    for r in rows:
        comp = Component(
            "U1", "u1", "T", 0.0, 0.0, value=r["mpn"], footprint=r["canonical_package"]
        )
        assert evidence_for(comp)["mpn"] == r["mpn"]
        assert evidence_for(replace(comp, footprint="SOT-23")) is None


def test_secondary_net_gets_its_own_heat_and_temperature():
    # Thin and thick straight copper islands occupy the very same raster cells.
    top = "T"
    regions = [shapely.box(0.0, 0.05, 4.0, 0.60), shapely.box(0.0, 0.76, 4.0, 0.90)]
    board = BoardGeometry(
        "strips",
        stackup=[StackupLayer(top, 0, "copper", 35e-6)],
        polygons=[
            CopperPolygon(n, top, tuple(g.exterior.coords))
            for n, g in zip(("P", "S"), regions, strict=True)
        ],
    )
    x = np.arange(4) + 0.5
    fill = compute_board_thermal_copper_fill(board, (top,), x, np.array([0.5]), 1.0, 1.0)
    model = CachedThermalModel.from_specs(
        [ThermalLayerSpec(top, 35e-6, fill[0])],
        x,
        [0.5],
        1.0,
        1.0,
        materials=ThermalMaterialProps(include_radiation=False),
    )
    rail = CachedDCIRModel.from_specs(
        [LayerCopperSpec(top, 35e-6, polygons=(regions[1],))],
        [TerminalSpec("plus", top, shapely.box(0.0, 0.76, 0.8, 0.90), voltage_v=1.0)],
        [TerminalSpec("minus", top, shapely.box(3.2, 0.76, 4.0, 0.90), current_a=0.3)],
        dx_mm=1.0,
        dy_mm=1.0,
        bounds_mm=(0, 0, 4, 1),
    )
    binding = model.bind_rail_fragments(rail)
    assert len(binding.src) == 4
    primary_c = np.full((1, 1, 4), 25.)
    trace_c = binding.trace_temperature(primary_c, np.full(len(model.sec_all_nodes), 100.))
    assert np.all(trace_c == 100.) and np.all(primary_c == 25.)
    cold = rail.solve_with_temperature(temp_c=25.0)
    watts = binding.losses(rail, cold, 25.0)
    assert watts.sum() == pytest.approx(cold.joule_power_w)
    hot = binding.at_temperature(np.full(len(model.sec_all_nodes), 100.0))
    assert hot.solve_with_temperature(
        25.0
    ).effective_resistance_ohm / cold.effective_resistance_ohm == pytest.approx(
        (1 + 0.00393 * 80) / (1 + 0.00393 * 5), rel=0.002
    )
    res = model.solve_with_joule(cold.joule_power_map_w, _fragment_w=watts)
    assert res.peak_temp_c > res.temperature_c.max()
    assert res.ambient_heat_w == pytest.approx(cold.joule_power_w)


def test_feedback_rejects_secondary_only_hotspot(monkeypatch):
    from test_thermal_feedback import trial

    from eprjphys.orchestration import thermal_feedback as fb

    board, dc, grid, model, amb = trial.__wrapped__()
    original = model.solve_with_joule
    monkeypatch.setattr(
        model, "solve_with_joule", lambda **kw: replace(original(**kw), peak_temp_c=251.0)
    )
    _, result, iterations, ok = fb.solve_feedback(board, dc, grid, model, amb)
    assert result.temperature_c.max() < 250.0 and not ok and iterations == 1


def test_refactor_does_not_accept_a_finite_wrong_lu(monkeypatch):
    from scipy.sparse import eye

    model = plate()
    mat = eye(2, format="csr")
    model._lu_factor = object()
    model._lu_shape = mat.shape
    model._lu_precond = None

    def zeros(b):
        return np.zeros_like(b)

    monkeypatch.setattr(thermal_25d, "_scipy_cg", lambda *a, **k: (zeros(a[1]), 1))
    monkeypatch.setattr(thermal_25d, "_scipy_splu", lambda *a, **k: SimpleNamespace(solve=zeros))
    fallback = []

    def direct(a, b, **kwargs):
        fallback.append(True)
        return np.array(b), "fallback", 0.0

    monkeypatch.setattr(model._spd_solver, "solve", direct)
    result, _, _ = model._solve_spd(mat, np.ones(2))
    assert fallback and np.array_equal(result, [1.0, 1.0])


def test_uncertified_boundary_cannot_certify_coupled_result(monkeypatch):
    src = TerminalSpec("s", "T", shapely.box(0, 0, 1, 1), voltage_v=1.0)
    snk = TerminalSpec("k", "T", shapely.box(3, 0, 4, 1), current_a=0.01)
    orig = CachedThermalModel.solve_with_joule

    def uncertified(self, *a, **kw):
        return replace(orig(self, *a, **kw), boundary_converged=False)

    monkeypatch.setattr(CachedThermalModel, "solve_with_joule", uncertified)
    r = thermal_25d.solve_coupled_electro_thermal_25d(
        [LayerCopperSpec("T", 35e-6, polygons=(shapely.box(0, 0, 4, 1),))],
        [src],
        [snk],
        dx_mm=1.0,
        dy_mm=1.0,
        max_iter=2,
        tol_c=100.0,
    )
    assert not r.converged and not r.thermal_runaway_risk
