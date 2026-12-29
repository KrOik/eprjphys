"""Physical thermal copper coverage, independent of DC graph discretization."""

import numpy as np
import pytest
import shapely

from eprjphys.core.ir import BoardGeometry, CopperPolygon, Pad, PourRegion, TraceSegment
from eprjphys.solvers.thermal_25d import compute_board_thermal_copper_fill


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
