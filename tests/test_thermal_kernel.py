"""Working-point thermal operator, staged solve and grid refinement regressions."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import numpy as np
import pytest
import shapely
from scipy.sparse.linalg import spsolve

from eprjphys.core.ir import ThermalEdgeClamp
from eprjphys.pipeline import compute_geometry_hash
from eprjphys.server import thermal_study as study
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
)
from eprjphys.solvers.thermal_linear import GridFactor
from eprjphys.solvers.thermal_runtime import ThermalCache, prolong_temperature
from test_thermal_2r_integration import _make_board_with_ic_footprints


@pytest.fixture(autouse=True)
def clear_cache():
    study.clear_thermal_study_cache()
    yield
    study.clear_thermal_study_cache()


def test_symmetric_copper_sheet_spreading_matches_discrete_cosine_mode():
    # Insulated edges and equal heating on both faces eliminate vertical flux.
    # The constant and first cosine modes have known discrete conductances.
    nx, ny = 36, 12
    dx, dy = 1.0, 0.5
    copper, spacing, h = 35e-6, 1.6e-3, 8.0
    model = CachedThermalModel.from_specs(
        [
            ThermalLayerSpec("T", copper, 1.0, z_mm=0),
            ThermalLayerSpec("B", copper, 1.0, z_mm=spacing * 1000),
        ],
        np.arange(nx) * dx,
        np.arange(ny) * dy,
        dx,
        dy,
        materials=ThermalMaterialProps(
            include_radiation=False, h_conv_top_w_per_m2k=h, h_conv_bottom_w_per_m2k=h
        ),
    )
    mode = np.cos(np.pi * (np.arange(nx) + 0.5) / nx)
    power = np.broadcast_to(1e-4 * (1 + 0.8 * mode), (2, ny, nx))
    result = model.solve_with_joule(power)
    film = h * dx * dy * 1e-6
    sheet = 385 * copper + 0.8 * (spacing - copper) / 2
    lateral = 4 * sheet * dy / dx * np.sin(np.pi / (2 * nx)) ** 2
    expected = 1e-4 / film + 8e-5 * mode / (film + lateral)
    np.testing.assert_allclose(
        result.temp_rise_c, np.broadcast_to(expected, power.shape), atol=1e-7
    )
    assert result.ambient_heat_w == pytest.approx(power.sum(), abs=1e-9)


def _model(solver="auto", clamps=()):
    axis = np.arange(16, dtype=float)
    sources = [
        HeatSourceSpec("U", "T", (5.0, 7.0, 2.0, 2.0), 0.02, theta_jb_c_per_w=5.0),
        HeatSourceSpec("R", "T", (11.0, 8.0, 3.0, 2.0), 0.01),
        HeatSourceSpec("R2", "T", (11.0, 8.0, 3.0, 2.0), 0.005),
        HeatSourceSpec("C", "T", (0.0, 5.0, 0.5, 0.5), 0.001),
    ]
    return CachedThermalModel.from_specs(
        [ThermalLayerSpec("T", 35e-6, 0.7)],
        axis,
        axis,
        1.0,
        1.0,
        heat_sources=sources,
        solver=solver,
        amg_threshold=0,
        materials=ThermalMaterialProps(edge_clamps=clamps),
    )


@pytest.mark.parametrize("solver", ["auto", "pyamg"])
@pytest.mark.parametrize("clamped", [True, False])
def test_multi_rhs_reciprocity_and_clamps(monkeypatch, solver, clamped):
    clamps = (ThermalEdgeClamp((0, 0), (0, 15), 0.2, 26.0),) if clamped else ()
    model = _model(solver, clamps)
    model.solve_with_joule(rad_max_iter=30)
    a = model._last_converged_matrix
    q = model.heat_injection[model._last_converged_free, :].toarray()
    expected = q.T @ spsolve(a, q)
    monkeypatch.setattr(model, "_solve_spd", lambda *a, **k: pytest.fail("scalar RHS"))
    self_rth = model.compute_device_self_rth_c_per_w()
    np.testing.assert_allclose(model.thermal_resistance_matrix, expected, atol=2.0e-5)
    np.testing.assert_allclose(
        list(self_rth.values()), np.maximum(expected.diagonal(), 1.0e-6), atol=2.0e-5
    )
    np.testing.assert_allclose(
        model.thermal_resistance_matrix, model.thermal_resistance_matrix.T, atol=2.0e-5
    )
    assert self_rth["R"] == pytest.approx(self_rth["R2"])
    if clamped:
        assert np.all(model.thermal_resistance_matrix[-1] == 0)
    else:
        lu = GridFactor(model, a)
        np.testing.assert_allclose(a @ lu.solve(q), q, atol=1.0e-11)


def _payload(p=0.2):
    return dict(
        dx_mm=1.0,
        devices=[dict(refdes="U1", dissipation_w=p), dict(refdes="Q1", dissipation_w=0.08)],
    )


def test_staged_completion_and_power_sweep(monkeypatch):
    board = _make_board_with_ic_footprints()
    geom = compute_geometry_hash(board)
    grid = BoardDiscretization(board, 1.0)
    builds, fields = [], []
    build = CachedThermalModel.from_specs
    solve = CachedThermalModel.solve_with_joule

    def counted(*args, **kwargs):
        builds.append(build(*args, **kwargs))
        return builds[-1]

    def steady(m, *args, **kwargs):
        fields.append(kwargs.get("_initial_delta_t_full"))
        return solve(m, *args, **kwargs)

    def run(data, **kwargs):
        return study.cached_thermal_trial(board, data, lambda _: grid, geometry_hash=geom, **kwargs)

    monkeypatch.setattr(CachedThermalModel, "from_specs", staticmethod(counted))
    monkeypatch.setattr(CachedThermalModel, "solve_with_joule", steady)
    first = run(_payload(), stage="temperature")
    assert first["stage"] == "temperature" and first["fields"]
    assert first["thermal_resistance_matrix"] is None
    assert first["devices"][0]["theta_ja_self_c_per_w"] is None
    assert first["devices"][0]["cross_heating_rise_c"] is None
    assert first["resistance_pending"] and not first["thermal_resistance_included"]
    assert run(_payload(), include_thermal_resistance=False) == first
    model = builds[0]
    q, lu = model.heat_injection, model._lu_factor
    assert model._port_solutions is None
    full = run(_payload() | {"stage": "resistance", "include_thermal_resistance": True})
    assert full["thermal_stage"] == "full" and not full["resistance_pending"]
    assert run(_payload() | {"include_thermal_resistance": False}) == full
    assert full["fields"] == first["fields"] and full["thermal_resistance_included"]
    assert full["devices"][0]["theta_ja_self_c_per_w"] > 0
    matrix = full["thermal_resistance_matrix"]
    power = {row["refdes"]: row["power_w"] for row in full["devices"]}
    cross = np.array(matrix["c_per_w"]) * [power[r] for r in matrix["refdes"]]
    np.fill_diagonal(cross, 0.0)
    np.testing.assert_allclose(cross, matrix["cross_heating_c"])
    assert len(fields) == len(builds) == 1
    full["thermal_resistance_matrix"]["c_per_w"][0][0] = -1
    full["fields"][0]["temp_c"][0] = -1
    hit = run(_payload())
    assert hit["fields"] == first["fields"]
    assert hit["thermal_resistance_matrix"]["c_per_w"][0][0] > 0
    changed = run(_payload(0.27))
    assert len(builds) == 1 and len(fields) == 2 and fields[1] is not None
    assert model.heat_injection is q and model._lu_factor is lu
    assert changed["peak_temp_c"] > hit["peak_temp_c"]
    assert changed["thermal_resistance_matrix"] != hit["thermal_resistance_matrix"]
    cold = run(_payload(0.27), force_refresh=True)
    np.testing.assert_allclose(
        cold["thermal_resistance_matrix"]["c_per_w"],
        changed["thermal_resistance_matrix"]["c_per_w"],
        atol=0.001,
    )
    assert changed["peak_temp_c"] == pytest.approx(cold["peak_temp_c"], abs=0.001)
    for update in (
        dict(ambient_temp_c=35.0),
        dict(radiation=False),
        dict(vias=False),
        dict(copper=False),
        dict(convection="vertical"),
    ):
        run(_payload() | update)
    assert len(builds) == 7
    with pytest.raises(ValueError, match="stage"):
        run(_payload(), stage="unknown")


def test_lru_byte_cap_and_exception_cleanup():
    cache = ThermalCache(capacity=1, max_bytes=16 * 1024**2)
    with cache.lease("a", _model) as a:
        a.model.solve_with_joule()
    assert cache.bytes >= a.model._lu_factor.nnz * 16
    with cache.lease("a", _model) as hit:
        assert hit is a
    with cache.lease("b", _model):
        pass
    with pytest.raises(RuntimeError), cache.lease("a", _model) as new:
        assert new is not a
        raise RuntimeError("interrupted")
    cache.clear()
    cache.max_bytes = 10
    with cache.lease("a", _model):
        pass
    assert cache.bytes == 0 and not cache._busy


def test_concurrent_same_mesh_does_not_mix_powers():
    board = _make_board_with_ic_footprints()
    grid = BoardDiscretization(board, 1.0)
    powers = [0.12, 0.33, 0.17, 0.25]

    def trial(power):
        return study.thermal_trial(board, _payload(power), lambda _: grid)

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(trial, powers))
    for result, power in zip(results, powers, strict=True):
        assert result["device_power_w"] == pytest.approx(0.08 + power)
        assert result["heat_balance_error_w"] < 1.0e-7
    assert np.array_equal(np.argsort(powers), np.argsort([r["peak_temp_c"] for r in results]))


def test_projection_uses_cell_centres_and_all_layers():
    model = _model()
    coarse = model.solve_with_joule()
    y, x = np.mgrid[0:16, 0:16]
    coarse = replace(coarse, temperature_c=(25.0 + x + 2 * y)[None, :, :])
    axis = np.arange(0.25, 15, 0.5)
    fine = CachedThermalModel.from_specs([ThermalLayerSpec("T", 35e-6)], axis, axis, 0.5, 0.5)
    np.testing.assert_allclose(
        prolong_temperature(coarse, fine)[0], 25.0 + axis[None, :] + 2 * axis[:, None]
    )


def test_thermal_clip_preserves_split_islands_and_face_conductance(monkeypatch):
    from eprjphys.solvers.mesh_25d import _foil_graph, _polygon_cell_areas

    axis = np.arange(64) + 0.5
    rect = shapely.box
    foil = shapely.union_all(
        [
            rect(0.25, 0.25, 49.1, 63.6).difference(rect(3.1, 4.2, 49.0, 41.7)),
            rect(9.1, 14.15, 31.8, 14.29),
            rect(10.3, 14.42, 36.2, 14.97),
            shapely.Point(30.0, 35.0)
            .buffer(4.5)
            .difference(shapely.Point(30.0, 35.0).buffer(1.25)),
        ]
    )
    area = _polygon_cell_areas(foil, axis, axis, 1.0, 1.0)
    fast = _foil_graph(foil, area, axis, axis, 1.0, 1.0)
    monkeypatch.setattr(shapely.lib, "clip_by_rect", None)
    exact = _foil_graph(foil, area, axis, axis, 1.0, 1.0)
    assert len(fast.secondary_cells) > 10
    for name in ("u", "v", "secondary_cells"):
        np.testing.assert_array_equal(getattr(exact, name), getattr(fast, name))
    for name in ("substrate_factor", "width_over_pitch"):
        np.testing.assert_allclose(getattr(exact, name), getattr(fast, name), atol=1.0e-11)


def test_preview_defers_refinement_and_fine_operators_do_not_persist(monkeypatch):
    board = _make_board_with_ic_footprints()
    payload = _payload() | {"mesh_check": True, "mesh_tolerance_c": 5.0}
    pitches = []
    warms = []
    solve = CachedThermalModel.solve_with_joule

    def grid(pitch):
        pitches.append(pitch)
        return BoardDiscretization(board, pitch)

    def record(model, *args, **kwargs):
        if kwargs.get("_refinement"):
            warms.append(kwargs["_initial_delta_t_full"])
        return solve(model, *args, **kwargs)

    monkeypatch.setattr(CachedThermalModel, "solve_with_joule", record)
    preview = study.thermal_trial(board, payload, grid, stage="temperature")
    assert preview["mesh_pending"] and pitches == [1.0]
    full = study.thermal_trial(board, payload, grid, stage="resistance")
    assert not full["mesh_pending"] and full["fields"] == preview["fields"]
    assert len(warms) >= 2 and all(np.any(warm) for warm in warms)
    assert len(study._OPERATORS._idle) == 1


def test_operator_invalidates_on_copper_stackup_pitch_and_contact(monkeypatch):
    board = _make_board_with_ic_footprints()
    builds = []
    build = study._build_trial_model

    def record(*args):
        builds.append(build(*args))
        return builds[-1]

    def run(data):
        return study.thermal_trial(
            board, data, lambda pitch: BoardDiscretization(board, pitch), stage="temperature"
        )

    monkeypatch.setattr(study, "_build_trial_model", record)
    run(_payload())
    run(_payload(0.3))
    assert len(builds) == 1
    board.polygons.pop()
    run(_payload())
    board.stackup[1] = replace(board.stackup[1], thickness_m=0.001)
    run(_payload())
    run(_payload() | {"dx_mm": 0.75})
    other = _payload()
    other["devices"][0]["theta_jb_c_per_w"] = 13.0
    other["devices"][0]["theta_jc_c_per_w"] = 10.0
    run(other)
    assert len(builds) == 5
