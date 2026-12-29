"""Thermal component area, copper spreading area, pad contacts, and derating defect regressions."""

from __future__ import annotations

import json
from dataclasses import asdict

import numpy as np
import pytest
import shapely

from eprjphys.core.component_catalog import match_component_spec
from eprjphys.core.intent import DevicePowerIntent, PowerIntent
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    Pad,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.thermal_packages import resolve_component_thermal_spec
from eprjphys.core.thermal_ratings import _footprint_compatible, rating_for
from eprjphys.server.thermal_study import _trial_heat_sources, thermal_trial
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.pdn_multirail import device_intents_to_heat_sources
from eprjphys.solvers.plugin_contract import _coerce_heat_sources
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    compute_board_outline_and_edge,
    compute_board_thermal_copper_fill,
    extract_board_thermal_vias,
    extract_device_heat_sources_from_board,
    solve_thermal_25d,
)

pytestmark = pytest.mark.numerical


# ===========================================================================
# Source: test_thermal_component_area.py
# ===========================================================================


def _board():
    return BoardGeometry(
        name="bottom heater",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("core", 1, "dielectric", 1e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        outline=BoardOutline(((0.25, 0), (8, 0), (8, 6), (0.25, 6))),
        components=[Component("U1", "ic", "Bottom Layer", 1, 3, footprint_name="LQFP-48")],
    )


def test_uniform_block_on_bottom_no_pads_clips_only_once():
    board = _board()
    dev = DevicePowerIntent("U1", 0.06, footprint_size_mm=(3, 2))
    sources, kinds, areas = _trial_heat_sources(board, [dev], {"U1": {}}, {"U1": {}})
    assert kinds == {"U1": "component_area"}
    assert areas["U1"] == pytest.approx(4.5)
    assert sources[0].layer == "Bot"
    assert sources[0].theta_jb_c_per_w is sources[0].theta_jc_c_per_w is None
    x, y = np.arange(8) + 0.5, np.arange(6) + 0.5
    frac, edge = compute_board_outline_and_edge(board, x, y, 1, 1)
    model = CachedThermalModel.from_specs(
        [ThermalLayerSpec("Top", 35e-6, 0), ThermalLayerSpec("Bot", 35e-6, 0)],
        x,
        y,
        1,
        1,
        heat_sources=sources,
        board_area_fraction=frac,
        edge_perimeter_m=edge,
    )
    # First column is already clipped by x = 0.25 mm. Masking twice would
    # change its 0.75 share to 0.5625 and violate uniform flux density.
    expected = np.zeros((2, 6, 8))
    expected[1, 2:4, :3] = np.array([0.75, 1, 0.5]) * 0.06 / 4.5
    np.testing.assert_allclose(model.device_power_map_w, expected, atol=1e-12)
    result = model.solve_with_joule()
    assert result.device_results[0].junction_temp_c is None
    assert result.temperature_c[1].max() > result.temperature_c[0].max() > 25
    assert result.ambient_heat_w == pytest.approx(0.06, abs=1e-10)
    assert result.edge_heat_w > 0
    with pytest.raises(ValueError, match="焊盘接触"):
        _trial_heat_sources(board, [dev], {"U1": {"pad_heat_only": True}}, {"U1": {}})


@pytest.mark.parametrize("also_via", [True, False])
def test_footprint_via_is_not_a_solder_filled_lead(also_via):
    board = _board()
    slot = ((4, 1.8), (6, 1.8), (6, 2.2), (4, 2.2))
    board.pads = [
        Pad("U1", "via", "G", "Multi", 2, 2, 0.6, 0.6, 0.3, is_footprint_via=True),
        Pad("J1", "1", "P", "Multi", 5, 2, 2.5, 1.0, 0.4, drill_outline_mm=slot),
        Pad("M1", "", "", "Multi", 2, 5, 0, 0, 1, plated=False, is_footprint_via=True),
    ]
    if also_via:
        board.vias = [
            Via("G", 2, 2, 0.3, 0.6, "Top", "Bot", is_tht_pad=True),
            Via("P", 5, 2, 0.4, 2.5, "Top", "Bot", is_tht_pad=True),
        ]
    via, terminal = extract_board_thermal_vias(board)
    assert via.fill_k_w_per_mk == 0
    assert via.plating_m > 0
    assert terminal.fill_k_w_per_mk == 55
    assert terminal.drill_outline_mm == slot


@pytest.mark.parametrize("pitch", [1, 0.5, 0.25])
def test_unplated_hole_and_rim_conserve_material_and_outline(pitch):
    board = _board()
    hole = ((3, 2), (4, 2), (4, 3), (3, 3))
    board.pads.append(
        Pad(
            "M1",
            "",
            "",
            "Multi",
            3.5,
            2.5,
            0,
            0,
            drill_mm=1,
            plated=False,
            drill_outline_mm=hole,
            is_footprint_via=True,
        )
    )
    x = np.arange(pitch / 2, 8, pitch)
    y = np.arange(pitch / 2, 6, pitch)
    for already_in_outline in (False, True):
        if already_in_outline:
            board.outline = BoardOutline(board.outline.exterior_mm, (hole,))
        frac, rim = compute_board_outline_and_edge(board, x, y, pitch, pitch)
        assert frac.sum() * pitch**2 == pytest.approx(7.75 * 6 - 1)
        assert rim.sum() * 1000 == pytest.approx(2 * (7.75 + 6) + 4)
        assert not rim[frac == 0].any()
        assert rim[(y >= 1) & (y < 4), :][:, (x >= 2) & (x < 5)].sum() == pytest.approx(0.004)


@pytest.mark.parametrize("emissivity", [0, 0.85])
def test_isothermal_plate_matches_exact_radiation_and_convection(emissivity):
    """Uniform equal power on both faces gives a known analytic equilibrium."""
    ambient, rise, h = 35, 20, 8
    area = 20e-6
    conv = h * area * rise
    rad = emissivity * 5.670374419e-8 * area * ((328.15**4) - (308.15**4))
    layers = [ThermalLayerSpec(name, 35e-6, 1.0) for name in ("T", "B")]
    sources = [
        HeatSourceSpec(layer.name, layer.name, (2.5, 2, 5, 4), conv + rad) for layer in layers
    ]
    model = CachedThermalModel.from_specs(
        layers,
        np.arange(5) + 0.5,
        np.arange(4) + 0.5,
        1,
        1,
        heat_sources=sources,
        ambient_temp_c=ambient,
        materials=ThermalMaterialProps(
            h_conv_top_w_per_m2k=h,
            h_conv_bottom_w_per_m2k=h,
            emissivity=emissivity,
            include_radiation=bool(emissivity),
        ),
    )
    result = model.solve_with_joule(rad_tol_c=1e-8, rad_max_iter=30)
    assert result.boundary_converged
    np.testing.assert_allclose(result.temperature_c, ambient + rise, atol=1e-6)
    assert result.face_convection_heat_w == pytest.approx(2 * conv)
    assert result.face_radiation_heat_w == pytest.approx(2 * rad)
    assert result.heat_balance_error_w < 1e-10


def test_template_does_not_enable_junction_or_heatsink():
    board = _board()
    dev = dict(
        refdes="U1",
        dissipation_w=0.05,
        package_family="LQFP-48",
        footprint_size_mm=[2, 2],
        theta_jb_c_per_w=26,
        theta_jc_c_per_w=15,
        thermal_model_source="theta_jb, theta_jc_top: package template LQFP-48",
        use_package_model=True,
        power_source="assumed_scenario",
        power_basis="fixture",
    )
    grid = BoardDiscretization(board, 0.5)

    def run(d):
        return thermal_trial(board, dict(devices=[d], ambient_temp_c=35), lambda _: grid)

    result = run(dev)
    row = result["devices"][0]
    assert row["temperature_kind"] == "board_only" and row["heat_source_kind"] == "component_area"
    assert row["junction_temp_c"] is row["margin_c"] is row["junction_rise_c"] is None
    assert row["user_manual_fields"] == []
    assert row["power_source"] == "assumed_scenario" and row["power_basis"] == "fixture"
    assert row["board_rise_c"] == pytest.approx(row["board_temp_c"] - 35)
    assert result["peak_rise_c"] == pytest.approx(result["peak_temp_c"] - 35)
    assert result["heat_balance_ok"]
    assert any("缺少可靠" in r for r in row["review_reasons"])
    with pytest.raises(ValueError, match="θJB"):
        run(dict(dev, heatsink_rth_c_per_w=20))
    manual = run(dict(dev, thermal_model_source="measured"))["devices"][0]
    assert manual["temperature_kind"] == "junction_2r"
    assert manual["junction_temp_c"] > manual["board_temp_c"]


def test_unselected_estimates_do_not_become_heat_sources():
    board = _board()
    intent = PowerIntent(
        devices=[
            DevicePowerIntent(
                "U1", 0.5, power_source="assumed_scenario", estimated_dissipation_w=0.5
            )
        ]
    )
    assert extract_device_heat_sources_from_board(board, intent=intent) == []
    sources = extract_device_heat_sources_from_board(
        board, intent=intent, device_powers={"U1": 0.1}
    )
    assert sources[0].power_w == pytest.approx(0.1)


def test_placement_rotates_block_without_spreading_over_empty_corners():
    board = _board()
    board.components = [Component("U1", "ic", "Bot", 4, 3, angle_deg=45)]
    # Two small lands on a diagonal, plus a distant footprint via.
    board.pads = [
        Pad("U1", "1", "P", "Bot", 3, 2, 1, 1),
        Pad("U1", "2", "G", "Bot", 5, 4, 1, 1),
        Pad("U1", "v", "G", "Bot", 7, 5, 0.6, 0.6, is_footprint_via=True),
    ]
    sources, _, areas = _trial_heat_sources(
        board, [DevicePowerIntent("U1", 0.1)], {"U1": {}}, {"U1": {}}
    )
    assert sources[0].layer == "Bot"
    assert areas["U1"] == pytest.approx(6.0)  # 3√2 by √2


def test_catalog_2r_requires_two_verified_legs_and_a_request():
    dev = DevicePowerIntent("U1", 0.1, footprint_size_mm=(2, 2))
    meta = dict(
        theta_jb=22,
        theta_jc=8,
        theta_jb_source="datasheet_catalog",
        theta_jc_source="datasheet_catalog",
        role="ic",
    )
    board = _board()

    def selected(enabled):
        sources, _, _ = _trial_heat_sources(
            board, [dev], {"U1": dict(use_package_model=enabled)}, {"U1": meta}
        )
        return sources[0]

    assert selected(False).theta_jb_c_per_w is None
    verified = selected(True)
    assert (verified.theta_jb_c_per_w, verified.theta_jc_c_per_w) == (22, 8)
    meta["theta_jc_source"] = "package_template"
    assert selected(True).theta_jb_c_per_w is None


def test_memory_preflight_includes_grid_and_actionable_remedy(monkeypatch):
    from types import SimpleNamespace

    from eprjphys.server import thermal_study

    monkeypatch.setattr(
        thermal_study.psutil, "virtual_memory", lambda: SimpleNamespace(available=512 * 1024**2)
    )
    with pytest.raises(ValueError, match=r"502392.*节点.*MiB.*512 MiB.*步长"):
        thermal_study._check_thermal_workspace(502392, 0.5, True)
    thermal_study._check_thermal_workspace(127000, 1, True)


def test_fast_foil_subdivision_preserves_the_exact_face_graph():
    import shapely

    from eprjphys.solvers.mesh_25d import _foil_graph, _polygon_cell_areas

    # The same physical traces and drilled plane occupy the lower 32 rows.
    # Empty padding switches the larger grid to the accelerated clipper.
    plane = shapely.box(1.1, 3.1, 68.2, 30.8)
    cut = shapely.box(2.1, 8.2, 67.2, 8.63)
    traces = [shapely.box(2.2, 8.29, 67.1, 8.48), shapely.box(1.9, 1.8, 66.1, 1.93)]
    drills = shapely.buffer(shapely.points([(i + 0.5, 22) for i in range(3, 65, 3)]), 0.44)
    copper = shapely.union_all(
        [
            plane.difference(cut).difference(shapely.union_all(drills)),
            *traces,
        ]
    )

    def graph(rows):
        x = np.arange(70) + 0.5
        y = np.arange(rows) + 0.5
        area = _polygon_cell_areas(copper, x, y, 1, 1)
        foil = _foil_graph(copper, area, x, y, 1, 1)
        u = np.where(foil.u < area.size, foil.u, 5000 + foil.u - area.size)
        v = np.where(foil.v < area.size, foil.v, 5000 + foil.v - area.size)
        return foil, dict(zip(zip(u, v, strict=True), foil.width_over_pitch, strict=True))

    exact, exact_edges = graph(35)
    fast, fast_edges = graph(70)
    assert len(exact.secondary_cells) > 50
    np.testing.assert_array_equal(fast.secondary_cells, exact.secondary_cells)
    np.testing.assert_allclose(fast.substrate_factor, exact.substrate_factor, atol=1e-10)
    assert fast_edges == pytest.approx(exact_edges, abs=1e-10)


# ===========================================================================
# Source: test_thermal_copper_area.py
# ===========================================================================


def _rect(*bounds):
    return tuple(shapely.box(*bounds).exterior.coords)


def test_batch_bores_keep_clearances_split_lands_and_overlapping_drills():
    from eprjphys.solvers.mesh_25d import _union_and_cut_drills

    lands = [shapely.box(3 * i, 0, 3 * i + 2, 2) for i in range(20)]
    lands[0] = lands[0].difference(shapely.box(0.2, 0.2, 1.8, 1.8))
    drills = [shapely.Point(3 * i + 1, 1).buffer(0.25) for i in range(20)]
    drills[1] = shapely.box(3.8, -1, 4.2, 3)
    drills[2] = shapely.box(5.9, -0.1, 8.1, 2.1)
    drills.append(shapely.Point(10.2, 1).buffer(0.3))
    actual = _union_and_cut_drills(lands, drills)
    expected = shapely.union_all(lands).difference(shapely.union_all(drills))
    assert actual.is_valid
    assert actual.symmetric_difference(expected).area < 1e-10


@pytest.mark.parametrize("pitch", [0.5, 0.25, 0.125])
def test_offset_pad_and_clearance_keep_physical_area_and_location(pitch):
    hole = _rect(24, 3, 26, 5)
    outer = _rect(0, 0, 40, 15)
    board = BoardGeometry(
        "offset",
        polygons=[
            CopperPolygon("GND", "plane", outer, (hole,)),
            CopperPolygon("V", "island", hole),
        ],
        pours=[PourRegion("raw", "GND", "plane", outer)],
        pads=[Pad("U1", "1", "V", "pad", 25, 4, 2, 2)],
    )
    x = np.arange(pitch / 2, 40, pitch)
    y = np.arange(pitch / 2, 15, pitch)
    plane, island, pad = compute_board_thermal_copper_fill(
        board, ("plane", "island", "pad"), x, y, pitch, pitch
    )
    expected = (abs(x - 25) < 1) & (abs(y[:, None] - 4) < 1)
    for shape in (1 - plane, island, pad):
        np.testing.assert_allclose(shape, expected, atol=1e-12)
        assert shape.sum() * pitch**2 == pytest.approx(4)


@pytest.mark.parametrize("width", [0.015, 0.08, 0.2])
def test_subcell_trace_and_perforated_pad_match_cell_intersections(width):
    trace = TraceSegment("P", "L", (-2.1, -1.1), (3.11, 2.03), width)
    outer = _rect(-1, -1, 1, 1)
    hole = _rect(-0.31, -0.4, 0.39, 0.4)
    pad = Pad(
        "U1",
        "1",
        "P",
        "L",
        0,
        0,
        2,
        2,
        copper_polygons=(CopperPolygon("P", "L", outer, (hole,)),),
    )
    board = BoardGeometry("fine", traces=[trace, trace], pads=[pad])
    dx, dy = 0.43, 0.27
    x = np.arange(-1.65, 3.5, dx)
    y = np.arange(-1.6, 2.5, dy)
    actual = compute_board_thermal_copper_fill(board, ("L",), x, y, dx, dy)[0]
    path = shapely.LineString([trace.start_mm, trace.end_mm]).buffer(width / 2, quad_segs=16)
    copper = shapely.Polygon(outer, [hole]).union(path)
    xx, yy = np.meshgrid(x, y)
    cells = shapely.box(xx - dx / 2, yy - dy / 2, xx + dx / 2, yy + dy / 2)
    expected = shapely.area(shapely.intersection(copper, cells)) / (dx * dy)
    np.testing.assert_allclose(actual, expected, atol=1e-12)


def test_slot_cuts_through_overlapping_multilayer_copper():
    slot = _rect(0.35, 0.1, 0.65, 0.9)
    board = BoardGeometry(
        "slot",
        polygons=[CopperPolygon("GND", "top", _rect(0, 0, 1, 1))],
        pads=[Pad("J1", "1", "GND", "multi", 0.5, 0.5, 1, 1, 0.3, drill_outline_mm=slot)],
    )
    axis = np.array([0.5])
    fill = compute_board_thermal_copper_fill(board, ("top", "bottom"), axis, axis, 1, 1)
    np.testing.assert_allclose(fill, 1 - 0.3 * 0.8)


def _board_model(board, x, y, dx=1.0, dy=1.0, **kwargs):
    from eprjphys.solvers.thermal_25d import CachedThermalModel, ThermalLayerSpec

    fill = compute_board_thermal_copper_fill(board, ("L",), x, y, dx, dy)
    return CachedThermalModel.from_specs(
        [ThermalLayerSpec("L", 35e-6, fill[0], k_cu_w_per_mk=400, k_diel_xy_w_per_mk=0.5)],
        x,
        y,
        dx,
        dy,
        **kwargs,
    )


@pytest.mark.parametrize("width", [0.01, 0.1, 0.49])
def test_continuous_foil_flux_uses_true_width(width):
    x = np.arange(0.25, 3.0, 0.5)
    y = np.array([0.5])
    board = BoardGeometry("wire", traces=[TraceSegment("P", "L", (0, 0.35), (3, 0.35), width)])
    model = _board_model(board, x, y, dx=0.5)
    expected = (0.5 * (0.0016 + 35e-6) + width * 35e-6 * (400 - 0.5)) / 0.5
    for i in range(len(x) - 1):
        face = (model.off_rows == i) & (model.off_cols == i + 1)
        assert -model.off_vals[face].sum() == pytest.approx(expected)


@pytest.mark.parametrize("gap", [1.0, 1.35, 1.8])
def test_clearance_never_bridged_by_same_cell_averaging(gap):
    board = BoardGeometry(
        "moat",
        polygons=[
            CopperPolygon("A", "L", _rect(0, 0, gap - 0.01, 1)),
            CopperPolygon("B", "L", _rect(gap + 0.01, 0, 3, 1)),
        ],
    )
    model = _board_model(board, np.array([0.5, 1.5, 2.5]), np.array([0.5]))
    # No chain of copper branches links opposite ends, even with both nets
    # in the middle cell. The FR4 path is retained and the matrix is reciprocal.
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    strong = -model.off_vals > 0.01
    graph = coo_matrix(
        (np.ones(strong.sum()), (model.off_rows[strong], model.off_cols[strong])),
        shape=(model.n_total, model.n_total),
    )
    _, labels = connected_components(graph)
    assert labels[0] != labels[2]
    assert model.n_total == (3 if gap == 1 else 4)
    power = np.array([[[1.0, 0.0, 0.0]]])
    result = model.solve_with_joule(joule_power_map_w=power)
    assert result.temperature_c[0, 0, 0] > result.temperature_c[0, 0, 2] > 25
    assert abs(result.heat_balance_error_w) < 1e-8


def test_junction_route_to_smaller_land_in_split_cell():
    from eprjphys.solvers.thermal_25d import HeatSourceSpec

    pad = shapely.box(1.7, 0.2, 2.9, 0.8)
    board = BoardGeometry(
        "pad",
        polygons=[
            CopperPolygon("GND", "L", _rect(0, 0, 1.65, 1)),
            CopperPolygon("P", "L", tuple(pad.exterior.coords)),
        ],
    )
    contact = shapely.box(1.75, 0.3, 1.95, 0.7)
    source = HeatSourceSpec("U", "L", contact, 0.01, theta_jb_c_per_w=10)
    model = _board_model(board, np.array([0.5, 1.5, 2.5]), np.array([0.5]), heat_sources=[source])
    spec = model.junction_specs[0]
    assert spec.contact_nodes[spec.g_cells > 0].tolist() == [4]
    assert spec.g_cells.sum() == pytest.approx(0.1)
    result = model.solve_with_joule()
    assert abs(result.heat_balance_error_w) < 1e-8


def test_diagonal_trace_continues_across_grid_corners_and_cache_reuse():
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    from eprjphys.solvers.thermal_25d import CachedThermalModel, ThermalLayerSpec

    axis = np.arange(0.25, 4, 0.5)
    board = BoardGeometry(
        "corner", traces=[TraceSegment("P", "L", (0.25, 0.25), (3.75, 3.75), 0.04)]
    )
    fill = compute_board_thermal_copper_fill(board, ("L",), axis, axis, 0.5, 0.5)
    layer = ThermalLayerSpec("L", 35e-6, fill[0])
    CachedThermalModel.from_specs([layer], axis, axis, 0.5, 0.5)
    graph = fill[0].copper_geometry.graph
    adjacency = coo_matrix((graph.width_over_pitch, (graph.u, graph.v)), shape=(axis.size**2,) * 2)
    _, labels = connected_components(adjacency, directed=False)
    assert labels[0] == labels[-1]
    CachedThermalModel.from_specs([layer], axis, axis, 0.5, 0.5)
    assert fill[0].copper_geometry.graph is graph
    with pytest.raises(ValueError, match="lattices"):
        CachedThermalModel.from_specs([layer], axis + 1, axis, 0.5, 0.5)


@pytest.mark.parametrize("mixed", [False, True])
def test_surface_pad_flux_and_self_resistance_use_secondary_nodes(mixed):
    from scipy.sparse.linalg import spsolve

    from eprjphys.solvers.thermal_25d import HeatSourceSpec

    # The primary plane and two disconnected pad islands all occupy cell 1.
    board = BoardGeometry(
        "pad heat",
        polygons=[
            CopperPolygon("GND", "L", _rect(0, 0, 1.5, 1)),
            CopperPolygon("P", "L", _rect(1.6, 0, 2.9, 0.4)),
            CopperPolygon("Q", "L", _rect(1.6, 0.65, 1.9, 0.95)),
        ],
    )
    contact = shapely.union_all(
        [
            shapely.box(1.65, 0.1, 1.85, 0.3),
            shapely.box(1.65, 0.7, 1.85, 0.8),
        ]
    )
    sources = [HeatSourceSpec("U", "L", (1.5, 0.5, 1, 1), 0.003, contact_wkb_hex=contact.wkb_hex)]
    if mixed:
        sources.append(HeatSourceSpec("R", "L", (0.5, 0.5, 1, 1), 0.002))
    model = _board_model(board, np.array([0.5, 1.5, 2.5]), np.array([0.5]), heat_sources=sources)
    joule = np.array([[[0.0, 0.001, 0.0]]])
    result = model.solve_with_joule(joule)
    unit = np.array([0, 0, 0, 2 / 3, 1 / 3])
    rhs = 0.003 * unit
    rhs[1] = 0.001
    if mixed:
        rhs[0] = 0.002
    matrix = model._last_converged_matrix
    expected = 25 + unit @ spsolve(matrix, rhs)
    assert result.peak_temp_c == pytest.approx(25 + np.max(spsolve(matrix, rhs)))
    assert result.peak_temp_c == pytest.approx(result.peak_map_c.max())
    assert result.peak_temp_c >= expected
    device = next(d for d in result.device_results if d.refdes == "U")
    assert device.board_temp_c == pytest.approx(expected)
    assert device.heat_to_board_w == pytest.approx(0.003)
    assert result.power_map_w[0, 0, 1] == pytest.approx(0.004)
    assert result.total_power_w == pytest.approx(rhs.sum())
    assert result.ambient_heat_w == pytest.approx(rhs.sum())
    assert result.heat_balance_error_w < 1e-9
    self_rth = model.compute_device_self_rth_c_per_w()
    assert self_rth["U"] == pytest.approx(unit @ spsolve(matrix, unit), rel=1e-5)


def test_barrel_wall_arc_lengths_preserve_total_conductance_and_skip_center():
    from eprjphys.solvers.thermal_25d import (
        CachedThermalModel,
        ThermalLayerSpec,
        ThermalMaterialProps,
        ThermalViaSpec,
    )
    from eprjphys.solvers.via_check import via_barrel_area_m2

    axis = np.arange(-0.875, 1, 0.25)
    layers = [ThermalLayerSpec("A", 35e-6, 1, 0), ThermalLayerSpec("B", 35e-6, 1, 1)]
    via = ThermalViaSpec(0, 0, 1, "A", "B", plating_m=20e-6, fill_k_w_per_mk=55, count=2)
    mats = ThermalMaterialProps(k_cu_w_per_mk=400)

    def vertical(vias):
        model = CachedThermalModel.from_specs(
            layers, axis, axis, 0.25, 0.25, thermal_vias=vias, materials=mats
        )
        mask = (model.off_cols - model.off_rows) == axis.size**2
        return -model.off_vals[mask].reshape((axis.size, axis.size))

    added = vertical([via]) - vertical([])
    expected = 2 * (400 * via_barrel_area_m2(1e-3, 20e-6) + 55 * np.pi * (0.48e-3) ** 2) / 1e-3
    assert added.sum() == pytest.approx(expected)
    # x > r/2 spans exactly 120 degrees.
    assert added[:, axis > 0.25].sum() == pytest.approx(expected / 3)
    assert not added[3:5, 3:5].any()
    assert not added[:, axis > 0.5].any()


def test_slot_on_grid_edges_uses_exterior_land_and_full_wall_length():
    from eprjphys.core.ir import StackupLayer
    from eprjphys.solvers.thermal_25d import _via_wall_samples, extract_board_thermal_vias

    slot = _rect(1, 1, 4, 2)
    board = BoardGeometry(
        "slot",
        stackup=[StackupLayer(name, i, "copper", 35e-6) for i, name in enumerate(("A", "B"))],
        pads=[Pad("J", "1", "P", "multi", 2.5, 1.5, 4, 2, 1, drill_outline_mm=slot)],
    )
    (via,) = extract_board_thermal_vias(board)
    rows, cols, _, lengths = _via_wall_samples(via, np.arange(6.0), np.arange(4.0))
    actual = np.zeros((3, 5))
    np.add.at(actual, (rows, cols), lengths)
    np.testing.assert_allclose(actual, [[0, 1, 1, 1, 0], [1, 0, 0, 0, 1], [0, 1, 1, 1, 0]])


def test_via_barrel_contacts_secondary_annulus_in_a_split_cell():
    from eprjphys.core.ir import Via
    from eprjphys.solvers.thermal_25d import CachedThermalModel, ThermalLayerSpec
    from eprjphys.solvers.via_check import via_barrel_area_m2

    via = Via("P", 0.8, 0.5, 0.1, 0.3, "A", "B")
    names = ("A", "B")
    board = BoardGeometry(
        "ring",
        polygons=[CopperPolygon("GND", name, _rect(0, 0, 0.6, 1)) for name in names],
        vias=[via],
    )
    axis = np.array([0.5])
    fill = compute_board_thermal_copper_fill(board, names, axis, axis, 1, 1)
    layers = [ThermalLayerSpec(name, 35e-6, fill[i], i) for i, name in enumerate(names)]
    model = CachedThermalModel.from_specs(layers, axis, axis, 1, 1, thermal_vias=[via])
    mask = (model.off_rows == 2) & (model.off_cols == 3)
    expected = model.materials.k_cu_w_per_mk * via_barrel_area_m2(0.1e-3, via.plating_m) / 1e-3
    assert -model.off_vals[mask].sum() == pytest.approx(expected)


# ===========================================================================
# Source: test_thermal_pad_contacts.py
# ===========================================================================


@pytest.mark.parametrize("theta", [None, 42.0])
def test_only_mounting_face_lands_receive_heat(theta):
    triangle = CopperPolygon("A", "Top", ((1, 1), (2, 1), (1, 2)))
    board = BoardGeometry(
        name="lands",
        stackup=[StackupLayer(n, i, "copper", 35e-6) for i, n in enumerate(("Top", "Bot"))],
        pads=[
            Pad("U1", "1", "A", "Top", 1.5, 1.5, 2, 2, copper_polygons=(triangle,)),
            Pad("U1", "2", "B", "Top", 4.5, 1.5, 1, 1),
            Pad("U1", "3", "C", "Top", 3.5, 1.5, 1, 1, is_placeholder=True),
            Pad("U1", "4", "D", "Bot", 2.5, 1.5, 1, 1),
        ],
    )
    device = DevicePowerIntent(refdes="U1", dissipation_w=0.001, theta_jb_c_per_w=theta)
    (source,) = extract_device_heat_sources_from_board(board, intent=PowerIntent(devices=[device]))
    (other,) = device_intents_to_heat_sources(board, [device])
    assert other.contact_wkb_hex == source.contact_wkb_hex
    (restored,) = _coerce_heat_sources(json.loads(json.dumps([asdict(source)])))
    assert restored == source
    assert shapely.from_wkb(restored.contact_wkb_hex).area == pytest.approx(1.5)
    result = solve_thermal_25d(
        [ThermalLayerSpec(n, 35e-6, 1.0) for n in ("Top", "Bot")],
        np.arange(6) + 0.5,
        np.arange(4) + 0.5,
        1,
        1,
        heat_sources=[restored],
    )
    assert np.argwhere(result.power_map_w != 0).tolist() == [[0, 1, 1], [0, 1, 4]]
    assert result.power_map_w.sum() == pytest.approx(0.001)
    if theta is None:
        assert result.power_map_w[0, 1, 1] == pytest.approx(0.001 / 3)


def test_epad_uses_actual_polygon_and_cutouts():
    ep = CopperPolygon(
        "GND",
        "Top",
        ((1, 1), (4, 1), (4, 4), (1, 4)),
        holes_mm=(((2, 2), (3, 2), (3, 3), (2, 3)),),
    )
    pads = [Pad("U1", str(i), "A", "Top", i, 0.5, 0.3, 0.3) for i in range(1, 5)]
    pads.append(Pad("U1", "EP", "GND", "Top", 2.5, 2.5, 3, 3, copper_polygons=(ep,)))
    board = BoardGeometry(name="ep", stackup=[StackupLayer("Top", 0, "copper", 35e-6)], pads=pads)
    device = DevicePowerIntent(refdes="U1", dissipation_w=0.001, package_family="QFN-4x4-EP")
    (source,) = extract_device_heat_sources_from_board(board, intent=PowerIntent(devices=[device]))
    land = shapely.from_wkb(source.contact_wkb_hex)
    # EPAD (8.0 mm^2 with center cutout) + 4 peripheral electrical leads (4 * 0.09 = 0.36 mm^2)
    assert land.area == pytest.approx(8.36)
    assert not land.contains(shapely.Point(2.5, 2.5))
    assert land.contains(shapely.Point(1, 0.5))


def test_hot_board_feeds_bare_package_without_clipping():
    source = HeatSourceSpec(
        "U1",
        "Top",
        (5, 5, 10, 10),
        0.0001,
        theta_jb_c_per_w=20,
        theta_jc_c_per_w=5,
        body_area_mm2=100,
    )
    result = solve_thermal_25d(
        [ThermalLayerSpec("Top", 35e-6, 1.0)],
        np.arange(10) + 0.5,
        np.arange(10) + 0.5,
        1,
        1,
        heat_sources=[source],
        materials=ThermalMaterialProps(
            h_conv_top_w_per_m2k=10,
            h_conv_bottom_w_per_m2k=10,
            include_radiation=False,
            use_temp_dependent_convection=False,
        ),
        joule_power_map_w=np.full((1, 10, 10), 0.0005),
        initial_temp_c=np.full((1, 10, 10), 40.0),
    )
    (dev,) = result.device_results
    assert dev.heat_to_board_w < 0
    assert dev.heat_to_top_w == pytest.approx((dev.junction_temp_c - 25) / 1005)
    assert dev.heat_to_board_w + dev.heat_to_top_w == pytest.approx(source.power_w)


# ===========================================================================
# Source: test_thermal_ratings.py
# ===========================================================================


def test_me6211_absolute_ratings_and_template_design_limit():
    c = Component(
        "U1",
        "1",
        "Top",
        0,
        0,
        attributes={"Manufacturer Part": "ME6211C33M5G-N"},
        footprint_name="SOT-23-5_L3.0-W1.7-P0.95-LS2.8-BR",
    )
    rating = rating_for(c)
    assert rating["pd_max_w"] == 0.6
    assert rating["iout_max_a"] == 0.5
    assert rating["iout_abs_max_a"] == 0.6
    assert rating["tj_abs_max_c"] == 150
    assert rating["tj_operating_max_c"] is None
    assert rating["rating_url"].endswith("#page=6")
    spec = match_component_spec(component=c)
    assert "tj_max_c" not in spec.thermal
    resolved = resolve_component_thermal_spec(c.footprint_name, spec_match=spec, component=c)
    assert resolved.theta_ja_c_per_w == 210
    assert resolved.theta_ja_provenance["source"] == "datasheet_catalog"
    # V1 + V6: theta_JA-only & abs_max-only part must NOT fabricate 2R or operating Tj_max
    assert resolved.thermal_model_status == "theta_ja_only_no_2r"
    assert resolved.pad_heat_only is True
    assert resolved.theta_jb_c_per_w is None
    assert resolved.theta_jc_top_c_per_w is None
    assert resolved.tj_max_c is None
    assert resolved.abs_max_c == 150.0
    assert resolved.temp_limit_status == "abs_max_only"


def test_stm32_suffix_6_temperature_grade():
    c = Component("U1", "1", "Top", 0, 0, value="stm32f103c8t6", footprint_name="LQFP48")
    rating = rating_for(c)
    assert rating["tj_operating_max_c"] == 105
    assert rating["tj_abs_max_c"] == 150
    assert rating["pd_max_w"] is None
    resolved = resolve_component_thermal_spec(c.footprint_name, component=c)
    assert resolved.theta_ja_c_per_w == 55
    assert resolved.tj_max_c == 105
    assert resolved.tj_max_provenance["source"] == "datasheet_catalog"


@pytest.mark.parametrize(
    "value, footprint",
    [
        ("ME6211C33", "SOT23-5"),
        ("ME6211C33M5G-N", "SOT-89-3"),
        ("ME6211C33M5G-N", "SOT-23-50"),
        ("ME6211C33M5G-N", ""),
        ("STM32F103C8T7", "LQFP48"),
        ("STM32F103C8T6", "LQFP64"),
    ],
)
def test_no_implicit_rating_from_family_or_footprint(value, footprint):
    c = Component("U1", "1", "Top", 0, 0, value=value, footprint_name=footprint)
    assert set(rating_for(c).values()) == {None}


@pytest.mark.parametrize(
    "canonical_pkg, footprint, expected",
    [
        ("SOT-89", "SOT-23-5", False),
        ("SOT-89", "SOT-223-3", False),
        ("SOT-89", "SOT-89-3", True),
        ("SOT-223", "SOT-89-3", False),
        ("SOT-223", "SOT-223-4", True),
        ("QFN-32", "QFN-48_L7x7", False),
        ("QFN-32", "QFN-32_L5.0-W5.0", True),
        ("DFN-8", "DFN-10_3x3", False),
        ("DFN-8", "DFN-8_3x3", True),
        ("SOIC-8", "SOIC-16", False),
        ("SOIC-8", "SOIC-8_3.9x4.9mm", True),
        ("TSSOP-14", "TSSOP-20", False),
        ("MSOP-8", "MSOP-10", False),
        ("TO-252", "TO-220", False),
        ("TO-252", "TO-252-2", True),
    ],
)
def test_footprint_compatible_checks_all_package_families(canonical_pkg, footprint, expected):
    assert _footprint_compatible(canonical_pkg, footprint) is expected
