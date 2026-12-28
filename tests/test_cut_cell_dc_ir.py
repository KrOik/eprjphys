"""Cut-cell 2.5D DC: sub-cell moats, rotated copper and downstream solver compatibility."""

from __future__ import annotations

import math

import numpy as np
import pytest
from shapely.affinity import rotate, translate
from shapely.geometry import box
from shapely.ops import unary_union

from eprjphys.core.intent import PowerIntent, PowerRailIntent
from eprjphys.core.ir import BoardGeometry, Component, CopperPolygon, Pad, StackupLayer
from eprjphys.pipeline import run_integrity
from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.dc_ir_core import (
    CachedDCIRModel,
    LayerCopperSpec,
    TerminalSpec,
    ViaSpec,
    solve_dc_ir_25d,
)
from eprjphys.solvers.field_whatif import DcViaStudy
from eprjphys.solvers.mesh_25d import BoardDiscretization, CopperMesh
from eprjphys.solvers.pdn_ac import _get_ac_discretization
from eprjphys.solvers.power_tree import solve_power_tree, tree_entries
from eprjphys.solvers.thermal_25d import solve_coupled_electro_thermal_from_board

T_CU = 35e-6
OFFSET = (0.0371, 0.0219)


def _relief_pour(*, moat: float = 0.12, pad: float = 1.0, spoke: float = 0.25, half: float = 4.0):
    """Square pour, centred pad, ring moat and four spokes (shifted off the lattice)."""
    pour = box(-half, -half, half, half)
    hole = box(-pad / 2 - moat, -pad / 2 - moat, pad / 2 + moat, pad / 2 + moat)
    spokes = [
        box(-spoke / 2, -pad / 2 - 2 * moat, spoke / 2, pad / 2 + 2 * moat),
        box(-pad / 2 - 2 * moat, -spoke / 2, pad / 2 + 2 * moat, spoke / 2),
    ]
    copper = unary_union([pour.difference(hole), box(-pad / 2, -pad / 2, pad / 2, pad / 2)])
    if spoke > 0.0:
        copper = unary_union([copper, *spokes]).intersection(pour)
    return translate(copper, *OFFSET)


def _relief_resistance(dx: float, *, use_cut_cells: bool = True, spoke: float = 0.25):
    geom = _relief_pour(spoke=spoke)
    src = translate(box(-4.0, -4.0, 4.0, 4.0).difference(box(-3.5, -3.5, 3.5, 3.5)), *OFFSET)
    snk = translate(box(-0.5, -0.5, 0.5, 0.5), *OFFSET)
    res = solve_dc_ir_25d(
        [LayerCopperSpec("Top", T_CU, polygons=[geom])],
        [TerminalSpec("SRC", "Top", src, voltage_v=1.0)],
        [TerminalSpec("PAD", "Top", snk, current_a=1.0)],
        dx_mm=dx,
        dy_mm=dx,
        use_cut_cells=use_cut_cells,
    )
    return (1.0 - res.sink_voltages_v["PAD"]) / 1.0, res


def test_sub_cell_thermal_relief_moat_is_not_shorted():
    r_ref, ref = _relief_resistance(0.04)
    assert ref.balance is not None and ref.balance.passed
    for dx in (0.5, 0.15):
        r_cut, res = _relief_resistance(dx)
        assert res.balance is not None and res.balance.passed, res.balance
        assert abs(r_cut / r_ref - 1.0) < 0.06, (dx, r_cut, r_ref)
        assert res.voltage_v.shape == res.copper_mask.shape == res.active_mask.shape
        assert res.joule_power_map_w.shape == res.copper_mask.shape
        assert np.all(res.joule_power_map_w >= -1e-15)
        assert math.isclose(res.joule_power_map_w.sum(), res.joule_power_w, rel_tol=1e-9)
    # The legacy raster fuses the 0.12 mm moat at 0.5 mm and loses the spoke resistance.
    r_legacy, _ = _relief_resistance(0.5, use_cut_cells=False)
    assert r_legacy < 0.75 * r_ref


def test_split_cells_keep_pad_and_pour_apart():
    # Without spokes the pad is an island even though it shares cells with the pour
    # across the 0.12 mm moat (pad=0.7 mm puts the moat squarely inside 0.5 mm cells).
    src = translate(box(-4.0, -4.0, -3.5, 4.0), *OFFSET)
    pad = translate(box(-0.35, -0.35, 0.35, 0.35), *OFFSET)
    layers = [LayerCopperSpec("Top", T_CU, polygons=[_relief_pour(pad=0.7, spoke=0.0)])]
    with pytest.raises(ValueError, match="disconnected"):
        solve_dc_ir_25d(
            layers,
            [TerminalSpec("SRC", "Top", src, voltage_v=1.0)],
            [TerminalSpec("PAD", "Top", pad, current_a=1.0)],
            dx_mm=0.5,
            dy_mm=0.5,
        )
    mesh = CopperMesh.from_specs(layers, dx_mm=0.5, dy_mm=0.5, use_cut_cells=True)
    assert mesh.split_cells
    assert mesh.n_comp == 2
    for pieces in mesh.split_cells.values():
        assert len({int(mesh.labels[node]) for node, _, _ in pieces}) == 2
    pad_nodes, weights = mesh.resolve_terminal_nodes(0, pad)
    assert len({int(mesh.labels[n]) for n in pad_nodes}) == 1
    assert math.isclose(float(weights.sum()), 1.0)


def _strip_slope(angle_deg: float, dx: float = 0.5, width: float = 0.25, length: float = 40.0):
    """Sheet squares per mm from the potential gradient along a rotated narrow strip."""
    pad = 4.0
    copper = unary_union(
        [
            box(0.0, -width / 2, length, width / 2),
            box(-pad, -pad / 2, 0.0, pad / 2),
            box(length, -pad / 2, length + pad, pad / 2),
        ]
    )
    src = box(-pad / 2 - 1.0, -1.0, -pad / 2 + 1.0, 1.0)
    snk = box(length + pad / 2 - 1.0, -1.0, length + pad / 2 + 1.0, 1.0)

    def place(g):
        return translate(rotate(g, angle_deg, origin=(0.0, 0.0)), *OFFSET)

    model = CachedDCIRModel.from_specs(
        [LayerCopperSpec("Top", T_CU, polygons=[place(copper)])],
        [TerminalSpec("SRC", "Top", place(src), voltage_v=1.0)],
        [TerminalSpec("SNK", "Top", place(snk), current_a=1.0)],
        dx_mm=dx,
        dy_mm=dx,
    )
    res = model.solve_with_temperature(25.0)
    assert res.balance is not None and res.balance.passed
    theta = math.radians(angle_deg)
    axis = np.array([math.cos(theta), math.sin(theta)])
    s, v, w = [], [], []
    for (_, _, _), pieces in model.mesh.cut_cells.items():
        for node, poly, area in pieces:
            pos = np.asarray(poly.centroid.coords[0]) - OFFSET
            along = float(pos @ axis)
            if 5.0 < along < length - 5.0 and abs(float(pos @ [-axis[1], axis[0]])) < width:
                s.append(along)
                v.append(res.node_voltage_v[node])
                w.append(area)
    slope = np.polyfit(np.asarray(s), np.asarray(v), 1, w=np.sqrt(w))[0]
    r_sheet = copper_resistivity(25.0) / T_CU
    return -slope / r_sheet


def test_rotated_narrow_strip_matches_sheet_squares():
    width = 0.25
    squares = {ang: _strip_slope(ang, width=width) for ang in (0, 15, 30, 45, 60)}
    expected = 1.0 / width
    for ang, value in squares.items():
        assert abs(value / expected - 1.0) < 0.02, (ang, value, expected)
    values = np.array(list(squares.values()))
    assert (values.max() - values.min()) / values.mean() < 0.02, squares


def _relief_board() -> BoardGeometry:
    """+3V3 pour with a thermal relief around the load pad, GND pour on the bottom."""
    board = BoardGeometry(
        "relief_coupon",
        stackup=[
            StackupLayer("Top", 0, "copper", T_CU),
            StackupLayer("Core", 1, "dielectric", 0.2e-3, permittivity=4.4),
            StackupLayer("Bottom", 2, "copper", T_CU),
        ],
        components=[
            Component("U1", "LDO_3V3", "SOT-23", "Top", 1.0, 0.0),
            Component("C1", "10uF", "C0805", "Top", 6.0, 0.0),
            Component("U2", "MCU", "QFN-32", "Top", 10.0, 0.0),
        ],
    )
    moat, pad = 0.12, 0.8

    def relief(cx: float, cy: float, base):
        hole = box(
            cx - pad / 2 - moat, cy - pad / 2 - moat, cx + pad / 2 + moat, cy + pad / 2 + moat
        )
        spokes = unary_union(
            [
                box(cx - 0.125, cy - pad, cx + 0.125, cy + pad),
                box(cx - pad, cy - 0.125, cx + pad, cy + 0.125),
            ]
        )
        return unary_union(
            [
                base.difference(hole),
                spokes,
                box(cx - pad / 2, cy - pad / 2, cx + pad / 2, cy + pad / 2),
            ]
        )

    top = relief(9.8, 0.13, box(0.0, -2.0, 12.0, 2.0))
    bottom = relief(9.8, 0.13, box(0.0, -2.0, 12.0, 2.0))
    for net, layer, geom in (("+3V3", "Top", top), ("GND", "Bottom", bottom)):
        board.polygons.append(
            CopperPolygon(
                net=net,
                layer=layer,
                exterior_mm=tuple(geom.exterior.coords),
                holes_mm=tuple(tuple(r.coords) for r in geom.interiors),
            )
        )
    for ref, x, y, size in (("U1", 1.0, 0.13, 0.8), ("C1", 6.0, 0.13, 0.6), ("U2", 9.8, 0.13, 0.8)):
        board.pads.append(Pad(ref, "1", "+3V3", "Top", x, y, size, size))
        board.pads.append(Pad(ref, "2", "GND", "Bottom", x, y, size, size))
    return board


def test_downstream_solvers_on_split_cells():
    board = _relief_board()
    cut_grid = BoardDiscretization(board, 0.5, use_cut_cells=True)
    assert cut_grid.copper("+3V3").split_cells and cut_grid.copper("GND").split_cells

    # Coupled electro-thermal and the cached board model run on cut cells by default.
    coupled = solve_coupled_electro_thermal_from_board(
        board,
        net="+3V3",
        source_refs=["U1"],
        sink_refs=["U2"],
        v_source=3.3,
        total_current_a=1.0,
        dx_mm=0.5,
        dy_mm=0.5,
    )
    assert coupled.final_ir_result.balance is not None
    assert coupled.final_ir_result.balance.passed
    assert np.isfinite(coupled.peak_temp_c)

    # Local via preview on a two-layer relief coupon with stitching vias.
    geom = _relief_pour()
    vias = [
        ViaSpec(x + OFFSET[0], 3.0 + OFFSET[1], 0.3, "Top", "Bottom", pad_mm=0.6) for x in (-3, 3)
    ]
    model = CachedDCIRModel.from_specs(
        [
            LayerCopperSpec("Top", T_CU, polygons=[geom], z_mm=0.0),
            LayerCopperSpec(
                "Bottom", T_CU, polygons=[translate(box(-4, -4, 4, 4), *OFFSET)], z_mm=1.5
            ),
        ],
        [TerminalSpec("SRC", "Top", translate(box(-4.0, -4.0, -3.9, 4.0), *OFFSET), voltage_v=1.0)],
        [TerminalSpec("PAD", "Top", translate(box(-0.3, -0.3, 0.3, 0.3), *OFFSET), current_a=1.0)],
        vias,
        dx_mm=0.5,
        dy_mm=0.5,
    )
    study = DcViaStudy(model, "")
    preview = study.preview(
        [ViaSpec(-2.0 + OFFSET[0], OFFSET[1], 0.3, "Top", "Bottom", pad_mm=0.6)]
    )
    assert preview.residual < 1e-8
    assert preview.updated_drop_mv <= preview.baseline_drop_mv + 1e-9

    intent = PowerIntent(
        ground_nets=["GND"],
        rails=[
            PowerRailIntent(
                net="+3V3",
                nominal_voltage_v=3.3,
                max_current_a=1.0,
                source_refs=["U1"],
                load_refs=["U2"],
                confirmed=True,
            )
        ],
    )
    regs, loads = tree_entries(board, intent)
    tree = PowerIntent(ground_nets=["GND"], regulators=regs, loads=loads)
    dc, fields, _ = solve_power_tree(board, tree, grid=cut_grid)
    assert all(row["status"] != "DISCONNECTED" for row in dc["loads"])
    for result in fields.values():
        assert result.balance is not None and result.balance.passed
        assert result.node_voltage_v is not None

    # Exercise the production bias and AC grid selection, including AC coarsening.
    coarse = _get_ac_discretization(board, cut_grid, 0.75)
    assert coarse.copper("GND").has_cut_cells
    res = run_integrity(board, "zprofile", intent=intent, config={"points_per_decade": 10})
    assert res["ok"] is True, res
    z = np.asarray(res["profiles"][0]["z_ohm"], dtype=float)
    assert z.size and np.all(np.isfinite(z)) and np.all(z > 0.0)


@pytest.mark.parametrize("net,side", [("+3V3", "supply"), ("GND", "return")])
def test_impedance_preserves_sub_cell_break_in_copper(net, side):
    board = _relief_board()
    # A real 80 µm gap across the sheet must remain open on a 500 µm lattice.
    sheet = next(p for p in board.polygons if p.net == net)
    board.polygons.remove(sheet)
    for left, right in ((0.0, 3.08), (3.16, 12.0)):
        board.polygons.append(
            CopperPolygon(net, sheet.layer, tuple(box(left, -2, right, 2).exterior.coords))
        )
    intent = PowerIntent(
        ground_nets=["GND"],
        rails=[
            PowerRailIntent(
                net="+3V3",
                nominal_voltage_v=3.3,
                max_current_a=0.1,
                source_refs=["U1"],
                load_refs=["U2"],
            )
        ],
    )
    result = run_integrity(board, "zprofile", intent=intent, config={"dx_mm": 0.5})
    assert result["status"] == "DISCONNECTED"
    assert not result["profiles"]
    assert result["dc"]["loads"][0]["path"] == side
