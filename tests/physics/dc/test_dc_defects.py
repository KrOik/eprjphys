"""DC relief-moat cut-cell, loop IR conservation, ROI zoom, and cached-model numerical defects."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
from shapely.affinity import rotate, translate
from shapely.geometry import box
from shapely.ops import unary_union

from eprjphys.core.intent import (
    DevicePowerIntent,
    PowerIntent,
    PowerRailIntent,
    dump_power_intent,
    load_power_intent,
)
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.pipeline import run_integrity
from eprjphys.solvers import (
    CachedDCIRModel,
    solve_coupled_electro_thermal_from_board,
    solve_dc_ir_from_board,
    solve_loop_ir_from_board,
    solve_roi_refined_ir,
    trace_ir_drop_and_power,
)
from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.dc_ir_core import (
    LayerCopperSpec,
    TerminalSpec,
    ViaSpec,
    solve_dc_ir_25d,
)
from eprjphys.solvers.field_whatif import DcViaStudy
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.pdn_ac import _get_ac_discretization
from eprjphys.solvers.power_tree import solve_power_tree, tree_entries

pytestmark = pytest.mark.numerical


# ===========================================================================
# Source: test_cut_cell_dc_ir.py
# ===========================================================================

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


# ===========================================================================
# Source: test_solver_phase3.py
# ===========================================================================


def _make_4layer_power_gnd_board(*, choke_gnd: bool = False) -> BoardGeometry:
    """Build a 4-layer board with VDD_3V3 + GND return, 1 source (U1), 2 sinks (U2, U3)."""
    if choke_gnd:
        # Split GND plane bridged by a single narrow 1.0 mm trace + single choked GND via at U2/U3.
        gnd_polys = [
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=((0.0, 0.0), (18.0, 0.0), (18.0, 20.0), (0.0, 20.0)),
            ),
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=((22.0, 0.0), (40.0, 0.0), (40.0, 20.0), (22.0, 20.0)),
            ),
        ]
        gnd_traces = [
            TraceSegment("GND", "Inner1_GND", (18.0, 10.0), (22.0, 10.0), width_mm=0.8),
            TraceSegment("GND", "TopLayer", (4.0, 6.0), (8.0, 6.0), width_mm=2.0),
            TraceSegment("GND", "TopLayer", (26.0, 6.0), (36.0, 6.0), width_mm=2.0),
        ]
        gnd_vias = [
            Via("GND", 7.5, 6.0, 0.3, 0.6, "TopLayer", "Inner1_GND"),
            # Only ONE narrow 0.25 mm GND return via for both loads!
            Via("GND", 26.5, 6.0, 0.25, 0.55, "TopLayer", "Inner1_GND"),
        ]
    else:
        gnd_polys = [
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)),
            ),
        ]
        gnd_traces = [
            TraceSegment("GND", "TopLayer", (4.0, 6.0), (8.0, 6.0), width_mm=2.5),
            TraceSegment("GND", "TopLayer", (24.0, 6.0), (36.0, 6.0), width_mm=2.5),
        ]
        gnd_vias = [
            Via("GND", 7.5, 5.5, 0.3, 0.6, "TopLayer", "Inner1_GND"),
            Via("GND", 7.5, 6.5, 0.3, 0.6, "TopLayer", "Inner1_GND"),
            Via("GND", 25.0, 5.5, 0.3, 0.6, "TopLayer", "Inner1_GND"),
            Via("GND", 25.0, 6.5, 0.3, 0.6, "TopLayer", "Inner1_GND"),
            Via("GND", 35.0, 5.5, 0.3, 0.6, "TopLayer", "Inner1_GND"),
            Via("GND", 35.0, 6.5, 0.3, 0.6, "TopLayer", "Inner1_GND"),
        ]

    # Add 24 foreign signal vias to exercise antipad carving & geometry caching.
    foreign_vias = [
        Via(
            net=f"SIG_{i}",
            x_mm=10.0 + (i % 6) * 3.0,
            y_mm=3.0 + (i // 6) * 4.0,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="TopLayer",
            end_layer="BottomLayer",
        )
        for i in range(24)
    ]

    return BoardGeometry(
        name="phase3_4layer_board",
        stackup=[
            StackupLayer("TopLayer", 1, "copper", oz_to_m(1.0)),
            StackupLayer("PP1", 2, "dielectric", mm_to_m(0.2), "FR4"),
            StackupLayer("Inner1_GND", 3, "copper", oz_to_m(1.0)),
            StackupLayer("Core", 4, "dielectric", mm_to_m(1.0), "FR4"),
            StackupLayer("Inner2_PWR", 5, "copper", oz_to_m(1.0)),
            StackupLayer("PP2", 6, "dielectric", mm_to_m(0.2), "FR4"),
            StackupLayer("BottomLayer", 7, "copper", oz_to_m(1.0)),
        ],
        polygons=[
            CopperPolygon(
                net="VDD_3V3",
                layer="Inner2_PWR",
                exterior_mm=((2.0, 2.0), (38.0, 2.0), (38.0, 18.0), (2.0, 18.0)),
            ),
            *gnd_polys,
        ],
        traces=[
            TraceSegment("VDD_3V3", "TopLayer", (4.0, 14.0), (8.0, 14.0), width_mm=2.5),
            TraceSegment("VDD_3V3", "TopLayer", (24.0, 14.0), (36.0, 14.0), width_mm=2.5),
            *gnd_traces,
        ],
        vias=[
            Via("VDD_3V3", 7.5, 13.5, 0.3, 0.6, "TopLayer", "Inner2_PWR"),
            Via("VDD_3V3", 7.5, 14.5, 0.3, 0.6, "TopLayer", "Inner2_PWR"),
            Via("VDD_3V3", 25.0, 13.5, 0.3, 0.6, "TopLayer", "Inner2_PWR"),
            Via("VDD_3V3", 25.0, 14.5, 0.3, 0.6, "TopLayer", "Inner2_PWR"),
            Via("VDD_3V3", 35.0, 13.5, 0.3, 0.6, "TopLayer", "Inner2_PWR"),
            Via("VDD_3V3", 35.0, 14.5, 0.3, 0.6, "TopLayer", "Inner2_PWR"),
            *gnd_vias,
            *foreign_vias,
        ],
        pads=[
            # Source U1 (VRM)
            Pad("U1", "1", "VDD_3V3", "TopLayer", 4.0, 14.0, 2.0, 2.0),
            Pad("U1", "2", "GND", "TopLayer", 4.0, 6.0, 2.0, 2.0),
            # Sink U2 (multi-pad MCU closer to VRM)
            Pad("U2", "1", "VDD_3V3", "TopLayer", 24.5, 13.5, 1.2, 1.2),
            Pad("U2", "2", "VDD_3V3", "TopLayer", 26.5, 13.5, 1.2, 1.2),
            Pad("U2", "3", "VDD_3V3", "TopLayer", 24.5, 14.5, 1.2, 1.2),
            Pad("U2", "4", "VDD_3V3", "TopLayer", 26.5, 14.5, 1.2, 1.2),
            Pad("U2", "5", "GND", "TopLayer", 25.5, 6.0, 2.0, 2.0),
            # Sink U3 (single-pad load farther from VRM)
            Pad("U3", "1", "VDD_3V3", "TopLayer", 36.0, 14.0, 1.5, 1.5),
            Pad("U3", "2", "GND", "TopLayer", 36.0, 6.0, 1.5, 1.5),
        ],
        components=[
            Component("U1", "c1", "TopLayer", 4.0, 10.0),
            Component("U2", "c2", "TopLayer", 25.5, 10.0),
            Component("U3", "c3", "TopLayer", 36.0, 10.0),
            Component("Q1", "c4", "BottomLayer", 15.0, 10.0),
        ],
    )


def test_intent_phase3_schema_roundtrip_and_aliases(tmp_path: Path) -> None:
    intent = PowerIntent(
        ambient_temp_c=30.0,
        ground_nets=["PGND", "GND"],
        rails=[
            PowerRailIntent(
                net="VDD_3V3",
                nominal_voltage_v=3.3,
                max_current_a=3.5,
                source_refs=["U1"],
                load_refs=["U2", "U3"],
                sink_currents={"U2": 2.5, "U3": 1.0},
                sink_weights={"U2": 2.5, "U3": 1.0},
                return_gnd_net="GND",
                confirmed=True,
            )
        ],
        devices=[
            DevicePowerIntent(
                refdes="U2",
                dissipation_w=1.8,
                theta_ja_c_per_w=35.0,
                layer="TopLayer",
                footprint_size_mm=(4.0, 4.0),
                confirmed=True,
            ),
            DevicePowerIntent(refdes="Q1", dissipation_w=0.6, confirmed=True),
        ],
    )

    assert intent.get_rail("VDD_3V3") is not None
    assert intent.get_rail("MISSING") is None
    assert intent.primary_ground_net() == "GND"
    assert intent.device_powers_dict() == {"U2": 1.8, "Q1": 0.6}

    yaml_path = tmp_path / "phase3-intent.yaml"
    dump_power_intent(intent, yaml_path)
    reloaded = load_power_intent(yaml_path)

    rail = reloaded.get_rail("VDD_3V3")
    assert rail is not None
    assert rail.sink_currents == {"U2": 2.5, "U3": 1.0}
    assert rail.sink_weights == {"U2": 2.5, "U3": 1.0}
    assert rail.return_gnd_net == "GND"
    assert len(reloaded.devices) == 2
    u2_dev = next(d for d in reloaded.devices if d.refdes == "U2")
    assert u2_dev.dissipation_w == 1.8
    assert u2_dev.layer == "TopLayer"
    assert u2_dev.footprint_size_mm == (4.0, 4.0)

    # Alias tolerance for legacy/external YAML files.
    alias_yaml = tmp_path / "alias-intent.yaml"
    alias_yaml.write_text(
        "\n".join(
            [
                "schema_version: '0.1'",
                "rails:",
                "  - net: VDD_3V3",
                "    source_refs: [U1]",
                "    sink_refs: [U2, U3]",
                "    load_currents: {U2: 2.0, U3: 0.5}",
                "    load_weights: {U2: 4.0, U3: 1.0}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    loaded_alias = load_power_intent(alias_yaml)
    ar = loaded_alias.get_rail("VDD_3V3")
    assert ar is not None
    assert ar.load_refs == ["U2", "U3"]
    assert ar.sink_currents == {"U2": 2.0, "U3": 0.5}
    assert ar.sink_weights == {"U2": 4.0, "U3": 1.0}


def test_per_component_and_per_pin_sink_currents_and_weights() -> None:
    board = _make_4layer_power_gnd_board(choke_gnd=False)

    # Baseline equal-split across 5 pads (U2 has 4 pads -> 2.8 A, U3 has 1 pad -> 0.7 A).
    res_equal = solve_dc_ir_from_board(
        board,
        "VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        total_current_a=3.5,
        dx_mm=0.5,
        dy_mm=0.5,
    )
    assert math.isclose(res_equal.total_current_a, 3.5, rel_tol=1e-8)
    assert math.isclose(res_equal.source_current_a, 3.5, rel_tol=1e-7)

    # Heavy load on far single-pad U3 (3.0 A) vs light load on near 4-pad U2 (0.5 A).
    res_far_heavy = solve_dc_ir_from_board(
        board,
        "VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        sink_currents={"U2": 0.5, "U3": 3.0},
        dx_mm=0.5,
        dy_mm=0.5,
    )
    assert math.isclose(res_far_heavy.total_current_a, 3.5, rel_tol=1e-8)
    assert math.isclose(res_far_heavy.source_current_a, 3.5, rel_tol=1e-7)
    # Shifting 3.0 A to far single-pad U3 increases U3 & max drop while lowering near U2 drop!
    assert res_far_heavy.component_ir_drops_mv["U3"] > res_equal.component_ir_drops_mv["U3"] * 1.1
    assert res_far_heavy.component_ir_drops_mv["U2"] < res_equal.component_ir_drops_mv["U2"]
    assert res_far_heavy.max_ir_drop_v > res_equal.max_ir_drop_v * 1.1

    # Pin-level current override ("U2.1": 2.0 A, remaining U2 pads share 0.5 A, U3 gets 1.0 A).
    res_pin = solve_dc_ir_from_board(
        board,
        "VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        sink_currents={"U2.1": 2.0, "U2": 0.5, "U3": 1.0},
        dx_mm=0.5,
        dy_mm=0.5,
    )
    assert math.isclose(res_pin.total_current_a, 3.5, rel_tol=1e-8)
    assert math.isclose(res_pin.source_current_a, 3.5, rel_tol=1e-7)
    assert "U2.1" in res_pin.sink_voltages_v
    assert "U3.1" in res_pin.sink_voltages_v

    # Relative sink_weights {U2: 1, U3: 6} at 3.5 A matches explicit {U2: 0.5, U3: 3.0}.
    res_weighted = solve_dc_ir_from_board(
        board,
        "VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        total_current_a=3.5,
        sink_weights={"U2": 1.0, "U3": 6.0},
        dx_mm=0.5,
        dy_mm=0.5,
    )
    assert math.isclose(res_weighted.max_ir_drop_v, res_far_heavy.max_ir_drop_v, rel_tol=1e-9)
    assert math.isclose(
        res_weighted.component_ir_drops_mv["U3"],
        res_far_heavy.component_ir_drops_mv["U3"],
        rel_tol=1e-9,
    )

    with pytest.raises(ValueError, match="non-negative"):
        solve_dc_ir_from_board(
            board,
            "VDD_3V3",
            source_refs=["U1"],
            sink_refs=["U2"],
            sink_currents={"U2": -1.0},
        )


def test_cached_dc_ir_and_coupled_electro_thermal_equivalence_and_speedup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = _make_4layer_power_gnd_board(choke_gnd=False)

    # 1. Exact numerical equivalence of CachedDCIRModel across uniform & 3D spatial temp fields.
    model = CachedDCIRModel.from_board(
        board,
        "VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        total_current_a=3.0,
        dx_mm=0.5,
        dy_mm=0.5,
    )
    res_ref_25 = solve_dc_ir_from_board(
        board,
        "VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        total_current_a=3.0,
        dx_mm=0.5,
        dy_mm=0.5,
        temp_c=25.0,
    )
    res_cac_25 = model.solve_with_temperature(25.0)
    assert np.allclose(
        res_cac_25.voltage_v[res_cac_25.active_mask],
        res_ref_25.voltage_v[res_ref_25.active_mask],
        rtol=1e-10,
        atol=1e-11,
    )
    assert math.isclose(res_cac_25.joule_power_w, res_ref_25.joule_power_w, rel_tol=1e-10)

    # Non-uniform 3D temperature gradient field (25 C -> 95 C across board).
    nl, ny, nx = res_ref_25.voltage_v.shape
    grad_x = np.linspace(25.0, 95.0, nx, dtype=np.float64)[None, None, :]
    t_3d = np.broadcast_to(grad_x, (nl, ny, nx)).copy()
    res_ref_3d = solve_dc_ir_from_board(
        board,
        "VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        total_current_a=3.0,
        dx_mm=0.5,
        dy_mm=0.5,
        temp_c=t_3d,
    )
    res_cac_3d = model.solve_with_temperature(t_3d)
    assert np.allclose(
        res_cac_3d.voltage_v[res_cac_3d.active_mask],
        res_ref_3d.voltage_v[res_ref_3d.active_mask],
        rtol=1e-8,
        atol=1e-9,
    )
    assert math.isclose(res_cac_3d.max_ir_drop_v, res_ref_3d.max_ir_drop_v, rel_tol=1e-8)
    assert math.isclose(res_cac_3d.joule_power_w, res_ref_3d.joule_power_w, rel_tol=1e-8)
    assert math.isclose(
        res_cac_3d.peak_current_density_a_per_mm2,
        res_ref_3d.peak_current_density_a_per_mm2,
        rel_tol=1e-8,
    )

    # 2. Reuse check: 8 temperature sweeps cached vs uncached (0 model rebuilds vs 8).
    from eprjphys.solvers import dc_ir_core

    build_calls = 0
    orig_from_board = dc_ir_core.CachedDCIRModel.from_board

    @classmethod  # type: ignore[misc]
    def _counted_from_board(cls, *args, **kwargs):
        nonlocal build_calls
        build_calls += 1
        return orig_from_board.__func__(cls, *args, **kwargs)

    monkeypatch.setattr(dc_ir_core.CachedDCIRModel, "from_board", _counted_from_board)

    uncached_builds_before = build_calls
    for step in range(8):
        solve_dc_ir_from_board(
            board,
            "VDD_3V3",
            source_refs=["U1"],
            sink_refs=["U2", "U3"],
            v_source=3.3,
            total_current_a=3.0,
            dx_mm=0.5,
            dy_mm=0.5,
            temp_c=25.0 + step * 8.0,
        )
    uncached_dc_builds = build_calls - uncached_builds_before

    cached_builds_before = build_calls
    for step in range(8):
        model.solve_with_temperature(25.0 + step * 8.0)
    cached_dc_builds = build_calls - cached_builds_before
    assert uncached_dc_builds == 8
    assert cached_dc_builds == 0, (
        f"Expected CachedDCIRModel sweep to avoid rebuilding models, got {cached_dc_builds}"
    )

    # 3. Coupled electro-thermal cached vs uncached numerical equivalence & solver reuse.
    uncached_et_builds_before = build_calls
    et_unc = solve_coupled_electro_thermal_from_board(
        board,
        "VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        total_current_a=3.5,
        device_powers={"U2": 1.2},
        dx_mm=1.0,
        dy_mm=1.0,
        tol_c=1e-3,
        use_cache=False,
    )
    uncached_et_builds = build_calls - uncached_et_builds_before

    cached_et_builds_before = build_calls
    et_cac = solve_coupled_electro_thermal_from_board(
        board,
        "VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        total_current_a=3.5,
        device_powers={"U2": 1.2},
        dx_mm=1.0,
        dy_mm=1.0,
        tol_c=1e-3,
        use_cache=True,
    )
    cached_et_builds = build_calls - cached_et_builds_before

    assert et_cac.converged is True
    assert et_cac.iterations == et_unc.iterations
    assert math.isclose(et_cac.peak_temp_c, et_unc.peak_temp_c, abs_tol=1e-6)
    # Cached factorization solves to a ~1e-11 residual vs ~1e-15 for a fresh spsolve, which
    # leaves a ~1e-8 relative gap after 8 fixed-point iterations.
    assert math.isclose(
        et_cac.final_ir_result.max_ir_drop_v,
        et_unc.final_ir_result.max_ir_drop_v,
        rel_tol=1e-7,
    )
    assert uncached_et_builds >= et_unc.iterations
    assert cached_et_builds == 1


def test_loop_ir_drop_conservation_and_gnd_split_via_overload() -> None:
    board_good = _make_4layer_power_gnd_board(choke_gnd=False)
    board_choked = _make_4layer_power_gnd_board(choke_gnd=True)

    loop_good = solve_loop_ir_from_board(
        board_good,
        "VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        sink_currents={"U2": 2.0, "U3": 1.0},
        dx_mm=0.5,
        dy_mm=0.5,
    )
    loop_choked = solve_loop_ir_from_board(
        board_choked,
        "VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        sink_currents={"U2": 2.0, "U3": 1.0},
        dx_mm=0.5,
        dy_mm=0.5,
    )

    assert loop_good.gnd_net == "GND"
    assert math.isclose(loop_good.total_current_a, 3.0, rel_tol=1e-8)
    assert loop_good.gnd_bounce_mv > 0.0
    assert loop_good.loop_drop_mv > loop_good.power_drop_mv
    assert np.all(loop_good.gnd_bounce_map_v[loop_good.gnd_result.active_mask] >= -1e-9)

    # Energy & resistance conservation across power + GND loop.
    assert math.isclose(
        loop_good.total_loop_joule_power_w,
        loop_good.power_result.joule_power_w + loop_good.gnd_result.joule_power_w,
        rel_tol=1e-10,
    )
    assert math.isclose(
        loop_good.loop_effective_resistance_ohm,
        loop_good.power_result.effective_resistance_ohm
        + loop_good.gnd_result.effective_resistance_ohm,
        rel_tol=1e-10,
    )

    # Per-component effective supply voltage identity: V_eff = V_nom - V_drop_pwr - V_rise_gnd.
    assert len(loop_good.component_drops) == 2
    for comp in loop_good.component_drops:
        assert comp.gnd_return_matched is True
        assert math.isclose(
            comp.loop_drop_mv, comp.power_drop_mv + comp.gnd_bounce_mv, abs_tol=1e-9
        )
        assert math.isclose(
            comp.effective_supply_v,
            3.3 - comp.loop_drop_mv * 1.0e-3,
            abs_tol=1e-9,
        )

    # Split GND plane + single 0.25 mm GND via sharply raises GND bounce & flags overload.
    assert loop_choked.gnd_bounce_mv > loop_good.gnd_bounce_mv * 2.0
    assert loop_choked.loop_drop_mv > loop_good.loop_drop_mv
    assert loop_choked.worst_effective_supply_v < loop_good.worst_effective_supply_v
    assert loop_choked.gnd_via_check.overloaded_count >= 1
    assert len(loop_choked.gnd_hotspots) >= 1
    summary = loop_choked.to_summary_dict()
    assert summary["gnd_overloaded_vias"] >= 1
    assert summary["loop_drop_mv"] > summary["power_drop_mv"]


def test_loop_shared_grid_preserves_operating_point_and_load_drops() -> None:
    from eprjphys.solvers.operator_cache import CachedDiscretization

    board = _make_4layer_power_gnd_board(choke_gnd=False)
    grid = CachedDiscretization(board, 0.5, 500_000)
    args = dict(
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        sink_currents={"U2": 2.0, "U3": 1.0},
    )
    direct = solve_loop_ir_from_board(board, "VDD_3V3", **args)
    shared = solve_loop_ir_from_board(
        board, "VDD_3V3", discretization=grid, auto_coarsen=True, **args
    )
    assert shared.loop_drop_mv == pytest.approx(direct.loop_drop_mv)
    hot = solve_dc_ir_from_board(board, "VDD_3V3", temp_c=75.0, **args)
    loop = solve_loop_ir_from_board(
        board, "VDD_3V3", discretization=grid, auto_coarsen=True, _power_result=hot, **args
    )
    assert loop.power_result is hot
    assert loop.loop_drop_mv > shared.loop_drop_mv
    assert loop.loop_drop_mv == max(c.loop_drop_mv for c in loop.component_drops)
    assert sum(c.current_a * c.loop_drop_mv / 1000 for c in loop.component_drops) == pytest.approx(
        loop.total_loop_joule_power_w
    )


@pytest.mark.parametrize("refine", [False, True])
def test_coupled_ground_heat_and_per_load_work(refine) -> None:
    from eprjphys.solvers import CoupledRoiConfig

    board = _make_4layer_power_gnd_board()
    args = dict(
        source_refs=["U1"],
        sink_refs=["U2", "U3"],
        v_source=3.3,
        sink_currents={"U2": 2.0, "U3": 1.0},
        dx_mm=1.0,
        dy_mm=1.0,
    )
    result = solve_coupled_electro_thermal_from_board(
        board,
        "VDD_3V3",
        **args,
        include_loop_gnd=True,
        coupled_roi=CoupledRoiConfig(max_rois=1, factor=2) if refine else None,
    )
    ir, ground, th = result.final_ir_result, result.ground_ir_result, result.thermal_result
    assert result.converged and result.return_net == "GND"
    assert ground.total_current_a == pytest.approx(3.0)
    assert result.ground_joule_power_w == ground.joule_power_w > 0
    assert result.trace[-1].ground_joule_power_w > result.trace[0].ground_joule_power_w
    assert result.joule_power_w == pytest.approx(ir.joule_power_w + ground.joule_power_w)
    assert th.total_power_w == pytest.approx(result.joule_power_w)
    assert th.heat_balance_error_w < 1e-7
    np.testing.assert_allclose(
        th.power_map_w, ir.joule_power_map_w + ground.joule_power_map_w, atol=1e-11
    )
    if refine:
        for dc in (ir, ground):
            assert np.all(dc.node_joule_power_w >= 0)
            assert 0 < dc.node_joule_power_w.sum() <= dc.joule_power_w + 1e-12
    loop = solve_loop_ir_from_board(
        board,
        "VDD_3V3",
        **args,
        _power_result=ir,
        _ground_result=ground,
    )
    assert loop.thermal_feedback and loop.gnd_result is ground
    work = sum(c.current_a * c.loop_drop_mv / 1000 for c in loop.component_drops)
    assert work == pytest.approx(th.total_power_w, abs=1e-9)


def test_coupled_ground_rejects_missing_and_double_counted_return() -> None:
    args = dict(
        board=_make_4layer_power_gnd_board(),
        net="VDD_3V3",
        source_refs=["U1"],
        sink_refs=["U2"],
        total_current_a=1.0,
        include_loop_gnd=True,
    )
    with pytest.raises(ValueError, match="NO_SUCH_GND"):
        solve_coupled_electro_thermal_from_board(**args, gnd_net="NO_SUCH_GND")
    with pytest.raises(ValueError, match="extra rail"):
        solve_coupled_electro_thermal_from_board(**args, extra_rail_currents_a={"GND": 1.0})


def test_loop_ir_auto_detects_pgnd_and_2pin_fallback() -> None:
    board = BoardGeometry(
        name="pgnd_2pin_fallback",
        stackup=[
            StackupLayer("TopLayer", 1, "copper", oz_to_m(1.0)),
            StackupLayer("Core", 2, "dielectric", mm_to_m(1.2), "FR4"),
            StackupLayer("BottomLayer", 3, "copper", oz_to_m(1.0)),
        ],
        polygons=[
            CopperPolygon("5V", "TopLayer", ((0.0, 0.0), (20.0, 0.0), (20.0, 6.0), (0.0, 6.0))),
            CopperPolygon(
                "PGND", "BottomLayer", ((0.0, 0.0), (20.0, 0.0), (20.0, 6.0), (0.0, 6.0))
            ),
        ],
        vias=[
            Via("PGND", 2.0, 3.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
            Via("PGND", 18.0, 3.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
        ],
        pads=[
            Pad("J1", "1", "5V", "TopLayer", 2.0, 3.0, 1.5, 1.5),
            Pad("J1", "2", "PGND", "TopLayer", 2.0, 3.0, 1.5, 1.5),
            # 2-pin resistor R1 has NO PGND pad of its own; C1 nearby has PGND pad.
            Pad("R1", "1", "5V", "TopLayer", 18.0, 3.0, 1.5, 1.5),
            Pad("C1", "2", "PGND", "TopLayer", 18.0, 3.0, 1.5, 1.5),
        ],
    )
    loop_res = solve_loop_ir_from_board(
        board,
        "5V",
        source_refs=["J1"],
        sink_refs=["R1"],
        v_source=5.0,
        total_current_a=2.0,
        dx_mm=0.5,
        dy_mm=0.5,
    )
    assert loop_res.gnd_net == "PGND"
    assert loop_res.loop_drop_mv > loop_res.power_drop_mv
    assert loop_res.component_drops[0].gnd_return_matched is False
    assert any("C1.2" in note for note in loop_res.notes)


def test_roi_zoom_analytical_narrow_neck_accuracy_and_uniform_plane() -> None:
    # 1. Analytical narrow-neck benchmark: two wide pours bridged by 0.2 mm x 10 mm fine trace.
    board_neck = BoardGeometry(
        name="analytical_narrow_neck",
        stackup=[StackupLayer("TopLayer", 1, "copper", oz_to_m(1.0))],
        polygons=[
            CopperPolygon("VDD", "TopLayer", ((0.0, 0.0), (10.0, 0.0), (10.0, 8.0), (0.0, 8.0))),
            CopperPolygon("VDD", "TopLayer", ((20.0, 0.0), (30.0, 0.0), (30.0, 8.0), (20.0, 8.0))),
        ],
        traces=[TraceSegment("VDD", "TopLayer", (10.0, 4.0), (20.0, 4.0), width_mm=0.2)],
        pads=[
            Pad("U1", "1", "VDD", "TopLayer", 1.0, 4.0, 2.0, 6.0),
            Pad("U2", "1", "VDD", "TopLayer", 29.0, 4.0, 2.0, 6.0),
        ],
    )
    exact_neck = trace_ir_drop_and_power(mm_to_m(10.0), mm_to_m(0.2), oz_to_m(1.0), 1.0, 25.0)

    roi_res = solve_roi_refined_ir(
        board_neck,
        "VDD",
        source_refs=["U1"],
        sink_refs=["U2"],
        v_source=3.3,
        total_current_a=1.0,
        dx_coarse_mm=0.5,
        dy_coarse_mm=0.5,
        dx_fine_mm=0.05,
    )
    fine_ref = solve_dc_ir_from_board(
        board_neck,
        "VDD",
        source_refs=["U1"],
        sink_refs=["U2"],
        v_source=3.3,
        total_current_a=1.0,
        dx_mm=0.05,
        dy_mm=0.05,
        max_grid_cells=500_000,
    )

    assert len(roi_res.rois) >= 1
    fine_drop_mv = fine_ref.max_ir_drop_v * 1.0e3
    # The 0.5 mm coarse grid rasterizes the 0.2 mm trace as a full cell, but sub-cell width
    # scaling keeps its conductance true to the copper width: no 2.5x underestimation.
    assert exact_neck.voltage_drop_v * 1.0e3 < roi_res.coarse_max_ir_drop_mv
    assert math.isclose(roi_res.coarse_max_ir_drop_mv, fine_drop_mv, rel_tol=0.15)
    assert math.isclose(
        roi_res.coarse_peak_j_a_per_mm2, fine_ref.peak_current_density_a_per_mm2, rel_tol=0.15
    )
    # ROI zoom-in recovers both peak_J and total IR-drop within ~5% of full fine-grid ground truth!
    assert math.isclose(roi_res.refined_max_ir_drop_mv, fine_drop_mv, rel_tol=0.05)
    assert math.isclose(
        roi_res.refined_peak_j_a_per_mm2, fine_ref.peak_current_density_a_per_mm2, rel_tol=0.05
    )
    assert abs(roi_res.total_delta_v_correction_mv) < 0.15 * fine_drop_mv

    # Also verify opt-in refine_hotspots=True integration on solve_dc_ir_from_board & coupled solve.
    ir_with_roi = solve_dc_ir_from_board(
        board_neck,
        "VDD",
        source_refs=["U1"],
        sink_refs=["U2"],
        v_source=3.3,
        total_current_a=1.0,
        dx_mm=0.5,
        dy_mm=0.5,
        refine_hotspots=True,
        roi_dx_mm=0.05,
    )
    assert ir_with_roi.roi_refinement is not None
    assert math.isclose(
        ir_with_roi.roi_refinement.refined_max_ir_drop_mv,
        roi_res.refined_max_ir_drop_mv,
        rel_tol=1e-6,
    )

    coupled_with_roi = solve_coupled_electro_thermal_from_board(
        board_neck,
        "VDD",
        source_refs=["U1"],
        sink_refs=["U2"],
        v_source=3.3,
        total_current_a=1.0,
        dx_mm=0.5,
        dy_mm=0.5,
        refine_hotspots=True,
        roi_dx_mm=0.05,
    )
    assert coupled_with_roi.converged is True
    assert coupled_with_roi.final_ir_result.roi_refinement is not None
    assert (
        coupled_with_roi.final_ir_result.roi_refinement.refined_max_ir_drop_mv
        > roi_res.refined_max_ir_drop_mv
    )

    # 2. Uniform wide trace: ROI zoom must introduce zero artificial drop bias.
    board_wide = BoardGeometry(
        name="uniform_wide_strip",
        stackup=[StackupLayer("TopLayer", 1, "copper", oz_to_m(1.0))],
        polygons=[
            CopperPolygon("VDD", "TopLayer", ((0.0, 0.0), (24.0, 0.0), (24.0, 4.0), (0.0, 4.0)))
        ],
        pads=[
            Pad("U1", "1", "VDD", "TopLayer", 0.5, 2.0, 1.0, 4.0),
            Pad("U2", "1", "VDD", "TopLayer", 23.5, 2.0, 1.0, 4.0),
        ],
    )
    roi_wide = solve_roi_refined_ir(
        board_wide,
        "VDD",
        source_refs=["U1"],
        sink_refs=["U2"],
        v_source=3.3,
        total_current_a=2.0,
        dx_coarse_mm=0.5,
        dy_coarse_mm=0.5,
        dx_fine_mm=0.1,
        rois=[(8.0, 0.0, 16.0, 4.0)],
    )
    assert len(roi_wide.rois) == 1
    assert abs(roi_wide.rois[0].delta_v_correction_mv) < 0.25

    # Also test pure dirichlet BC mode cleanly.
    roi_dir = solve_roi_refined_ir(
        board_wide,
        "VDD",
        source_refs=["U1"],
        sink_refs=["U2"],
        v_source=3.3,
        total_current_a=2.0,
        dx_coarse_mm=0.5,
        dy_coarse_mm=0.5,
        dx_fine_mm=0.1,
        rois=[(8.0, 0.0, 16.0, 4.0)],
        bc_mode="dirichlet",
    )
    assert len(roi_dir.rois) == 1
    assert roi_dir.rois[0].bc_mode == "dirichlet"
    assert abs(roi_dir.rois[0].delta_v_correction_mv) < 0.25
