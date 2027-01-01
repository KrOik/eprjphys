"""Case-independent geometry and fixed-pad resistance probes on small physical fixtures."""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import replace

import pytest

from eprjphys.adapters import load_board
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    KeepoutRegion,
    Pad,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.units import CU_ALPHA_20C, CU_RHO_20C
from eprjphys.demo import demo_board_path
from eprjphys.solvers.board_neighborhood import board_neighborhood
from eprjphys.solvers.pad_resistance import pad_resistance
from eprjphys.solvers.placement_scene import NeighborhoodIndex

TOP = "Top Layer"
BOTTOM = "Bottom Layer"


def pair(a, b):
    return {"from_pad": a, "to_pad": b}


def rectangle(x, y, w, h):
    return ((x, y), (x + w, y), (x + w, y + h), (x, y + h))


def scene():
    board = BoardGeometry(
        "coupon",
        stackup=[
            StackupLayer(TOP, 0, "copper", 35e-6),
            StackupLayer("FR4", 1, "dielectric", 1.5e-3),
            StackupLayer(BOTTOM, 2, "copper", 35e-6),
        ],
        traces=[TraceSegment("VDD", TOP, (2, 2), (2, 6), 0.25)],
        vias=[Via("GND", 6, 2, 0.2, 0.5, TOP, BOTTOM)],
        polygons=[CopperPolygon("GND", BOTTOM, rectangle(1, 1, 6, 6))],
        pours=[PourRegion("empty", "GND", TOP, rectangle(0, 0, 8, 8))],
        keepouts=[KeepoutRegion(TOP, rectangle(5, 1, 2, 2), prohibit_types=("COMPONENT",))],
        outline=BoardOutline(rectangle(0, 0, 8, 8), (rectangle(3, 3, 2, 2),)),
    )
    for ref, x, y, net in [
        ("A1", 2, 2, "VDD"),
        ("B1", 6, 2, "GND"),
        ("C1", 2, 6, "VDD"),
        ("D1", 6, 6, ""),
        ("X1", 2, 2, "GND"),
    ]:
        layer = BOTTOM if ref == "X1" else TOP
        board.components.append(Component(ref, ref, layer, x, y))
        board.pads.append(Pad(ref, "1", net, layer, x, y, 0.6, 0.6))
    return board


def test_saved_proximity_with_hidden_contacts_moves_and_no_double_count():
    board = scene()
    # The original pad index in the imported board is a stable pointer even after exclusions.
    board.pads.insert(0, Pad("Z", "1", "VDD", TOP, 6, 2, 0, 0, is_placeholder=True))
    board.traces.append(TraceSegment("VDD", TOP, (2, 2), (1, 1), 0.2))
    original = deepcopy(board)
    index = NeighborhoodIndex(board)
    result = board_neighborhood(
        index,
        refs=["B1"],
        moves=[{"refdes": "A1", "dx_mm": 4}],
        pairs=[pair("A1.1", "C1.1")],
        limit=1,
        clearance_mm=0.1,
    )
    assert board == original
    saved = result["baseline"]["components"][1]
    assert saved["refdes"] == "A1" and saved["neighbors"]["count"] == 0
    assert saved["copper_flags"]["count"] == 0  # bottom copper and unfilled pour ignored
    assert saved["same_net_contacts"]["omitted"] == 1
    assert len(result["delta"]["lost_contacts"]) == 2
    assert result["summary"]["preview"]["hull_overlaps"] == 1
    after = result["preview"]["components"][1]
    assert after["neighbors"]["items"][0]["overlap_mm2"] == pytest.approx(0.36)
    assert after["copper_flags"]["count"] == 2  # ground pad and via
    assert after["copper_flags"]["items"][0]["index"] == 2
    assert after["keepout_intersections"]["items"][0]["prohibit_types"] == ["COMPONENT"]
    assert after["xy_mm"] == [6, 2]
    assert result["preview"]["pairs"][0]["distance_mm"] == pytest.approx(math.sqrt(32))
    assert result["delta"]["projected_gap_mm"] == pytest.approx(
        [math.sqrt(2) * 3.4 - 3.4], abs=1e-6
    )
    moved = board_neighborhood(index, moves=[{"refdes": "A1", "dx_mm": 2, "dy_mm": 2}])
    assert moved["summary"]["preview"]["overhangs"] == 1  # internal cutout
    assert moved["baseline"]["components"][0]["xy_mm"] == [2, 2]
    assert board == original


def test_saved_local_observations_reuse_complete_contacts_across_moves(monkeypatch):
    from eprjphys.solvers.placement_scene import LocalScene

    board = scene()
    board.traces.append(TraceSegment("VDD", TOP, (2, 2), (1, 1), 0.2))
    index = NeighborhoodIndex(board)
    saved = []
    inspect = LocalScene.inspect

    def track(self, ref):
        if not self.moves:
            saved.append(ref)
        return inspect(self, ref)

    monkeypatch.setattr(LocalScene, "inspect", track)
    options = dict(limit=1, clearance_mm=0.1, radius_mm=2)
    first = board_neighborhood(index, refs=["A1"], **options)
    part = first["baseline"]["components"][0]
    assert part["same_net_contacts"]["omitted"] == 1
    part["pads"][0]["xy_mm"][0] = -999
    for dx in (1, 2, 3):
        out = board_neighborhood(index, moves=[dict(refdes="A1", dx_mm=dx)], **options)
        assert out["baseline"]["components"][0]["pads"][0]["xy_mm"] == [2, 2]
        assert len(out["delta"]["lost_contacts"]) == 2
        assert out["preview"]["components"][0]["xy_mm"] == [2 + dx, 2]
    assert saved == ["A1"]
    for field, value in (("limit", 2), ("radius_mm", 4), ("clearance_mm", 0.3)):
        options[field] = value
        view = board_neighborhood(index, refs=["A1"], **options)
        assert view["baseline"]["components"][0]["pads"][0]["xy_mm"] == [2, 2]
    assert saved == ["A1"] * 4


def test_rotations_use_original_shared_anchor_then_translate_and_transform_pad_outline():
    b = scene()
    b.pads[0] = replace(b.pads[0], x_mm=2.4, width_mm=0.2, height_mm=0.6)
    about = dict(about="C1", rotate_deg=90, dx_mm=0.5, dy_mm=-1)
    out = board_neighborhood(
        b,
        moves=[dict(refdes=r, **about) for r in ("A1", "C1")],
        pairs=[pair("A1.1", "C1.1")],
    )
    part, anchor = out["preview"]["components"]
    assert anchor["xy_mm"] == [2.5, 5]
    assert part["xy_mm"] == [6.5, 5] and part["angle_deg"] == 90
    assert part["pads"][0]["xy_mm"] == [6.5, 5.4]
    assert part["pads"][0]["bounds_mm"] == pytest.approx([6.2, 5.3, 6.8, 5.5])
    assert out["delta"]["distance_mm"] == [0.0]
    assert out["conditions"]["frozen_copper"] and out["conditions"]["native_drc"] == "not_run"
    negative = board_neighborhood(b, moves=[dict(refdes="A1", rotate_deg=-90)])
    assert negative["preview"]["components"][0]["angle_deg"] == 270
    assert negative["preview"]["components"][0]["pads"][0]["xy_mm"] == [2, 1.6]


def test_crossings_exclude_shared_endpoints_and_zero_length_segments():
    pairs = [pair("A1.1", "D1.1"), pair("B1.1", "C1.1"), pair("A1.1", "B1.1"), pair("A1.1", "X1.1")]
    out = board_neighborhood(scene(), pairs=pairs, include_routes=True)
    assert out["baseline"]["crossing_pair_indices"] == [[0, 1]]
    assert out["baseline"]["pairs"][0]["copper_path"]["status"] == "not_same_assigned_net"
    assert out["summary"]["baseline"]["hull_overlaps"] is None


def test_unassigned_and_hole_obstacles_do_not_become_same_net_copper():
    b = scene()
    b.pads.extend(
        [
            Pad("H1", "1", "VDD", "Multi-Layer", 2, 2, 0, 0, 0.2, False),
            Pad("E1", "2", "", TOP, 6, 6, 0.4, 0.4),
        ]
    )
    a, d = board_neighborhood(b, refs=["A1", "D1"])["baseline"]["components"]
    assert a["copper_flags"]["items"][0]["reason"] == "hole_intersection"
    assert d["copper_flags"]["items"][0]["other_pad"] == "E1.2"
    assert not d["same_net_contacts"]["count"]
    with pytest.raises(ValueError, match="conductive"):
        pad_resistance(b, pairs=[pair("A1.1", "H1.1")])


def test_duplicate_placeholder_or_invalid_move_fails_closed():
    b = scene()
    b.pads += [b.pads[0], Pad("Y1", "1", "VDD", TOP, 0, 0, 0.4, 0.4, is_placeholder=True)]
    with pytest.raises(ValueError, match="Ambiguous pad"):
        board_neighborhood(b, pairs=[pair("A1.1", "C1.1")])
    with pytest.raises(ValueError, match="physical land"):
        pad_resistance(b, pairs=[pair("Y1.1", "C1.1")])
    for options in [
        dict(limit=True),
        dict(moves=[dict(refdes="B1", dx_mm=math.inf)]),
        dict(moves=[dict(refdes="C1", flip=True)]),
        dict(moves=[dict(refdes="D1")] * 2),
        dict(refs=["absent"]),
        dict(radius_mm=-0.1),
        dict(include_routes=True),
        dict(pairs=[pair("C1.1", "C1.1")]),
        dict(moves=[dict(refdes="C1", about="missing")]),
    ]:
        with pytest.raises(ValueError):
            board_neighborhood(b, **options)
    b.components.append(b.components[1])
    with pytest.raises(ValueError, match="Ambiguous component"):
        board_neighborhood(b, refs=["B1"])


def _demo_cap_and_mcu_pad_pairs(board):
    from _demo_board_helpers import component_pads, find_decoupling_capacitors, find_mcu_component

    mcu = find_mcu_component(board)
    mcu_pads = component_pads(mcu.refdes, board)
    cap = find_decoupling_capacitors(board, rail_net="3V3")[0]
    cap_pads = component_pads(cap.refdes, board)
    pairs = []
    for cp in cap_pads:
        target = next((mp for mp in mcu_pads if mp.net == cp.net), None)
        assert target is not None, f"No {mcu.refdes} pad on net {cp.net!r} matching {cap.refdes}.{cp.pin}"
        pairs.append((f"{cp.refdes}.{cp.pin}", f"{target.refdes}.{target.pin}"))
    return cap.refdes, pairs


def test_demo_opposite_faces_use_actual_saved_copper_only():
    b = load_board(demo_board_path())
    cap_ref, pad_pairs = _demo_cap_and_mcu_pad_pairs(b)
    out = board_neighborhood(
        b,
        moves=[dict(refdes=cap_ref, rotate_deg=90)],
        pairs=[pair(a, b_pad) for a, b_pad in pad_pairs],
        include_routes=True,
    )
    assert out["baseline"]["components"][0]["neighbors"]["items"]
    assert out["summary"]["preview"].get("overlap_pairs", []) == out["preview"]["overlap_pairs"]
    for p in out["baseline"]["pairs"]:
        assert p["copper_path"]["status"] == "found"
        assert p["copper_path"]["length_mm"] >= p["distance_mm"]
    assert all(p["copper_path"] == {"status": "not_rerouted"} for p in out["preview"]["pairs"])


def test_saved_routes_follow_fixed_endpoints_across_trials(monkeypatch):
    from eprjphys.solvers import placement_geometry

    routes = []
    route = placement_geometry._route

    def traced(*args):
        routes.append(1)
        return route(*args)

    monkeypatch.setattr(placement_geometry, "_route", traced)
    board = load_board(demo_board_path())
    cap_ref, pad_pairs = _demo_cap_and_mcu_pad_pairs(board)
    index = NeighborhoodIndex(board)
    opts = dict(pairs=[pair(*pad_pairs[0])], include_routes=True)
    first = board_neighborhood(index, **opts)
    first["baseline"]["pairs"][0]["copper_path"]["points_mm"].clear()
    for dx in [0.1, 0.2]:
        data = board_neighborhood(index, moves=[dict(refdes=cap_ref, dx_mm=dx)], **opts)
        assert data["baseline"]["pairs"][0]["copper_path"]["points_mm"]
        assert data["preview"]["pairs"][0]["copper_path"]["status"] == "not_rerouted"
    assert len(routes) == 1
    opts.update(pairs=[pair(*pad_pairs[1])])
    board_neighborhood(index, **opts)
    assert len(routes) == 2


def test_coincident_plane_templates_must_retain_both_ends_of_a_barrel():
    import shapely as sh

    from eprjphys.solvers.layout_copper import _Network

    # The network reuses the exact same geometry object for matching planes.
    net = _Network.__new__(_Network)
    net.xyz = [(x, 0.5, z) for z, xs in ((0, (1, 2, 3)), (1, (3, 4, 5))) for x in xs]
    net.level = ["inner1"] * 3 + ["inner2"] * 3
    net.island = [sh.box(0, 0, 6, 1)] * 6
    net._pull_idx = {}
    path = list(range(6))
    assert net._shorten_sparse_path(path) == (0, 2, 3, 5)
    assert net._shorten_sparse_path(path[::-1]) == (5, 3, 2, 0)


def test_sparse_copper_graph_preserves_curves_and_cannot_attach_across_an_antipad():
    import numpy as np
    import shapely as sh

    from eprjphys.solvers.layout_copper import (
        _compute_island_blocks,
        _mesh_edges_arrays,
        _orient_ccw_prepared,
    )

    # A topology-preserving chord across a round void still crosses the void.
    void = sh.Point(3, 2).buffer(0.8, quad_segs=40)
    copper = _orient_ccw_prepared(sh.box(0, 0, 6, 4).difference(void))
    coords, sparse, blocks = _compute_island_blocks(copper, [(1, 2), (5, 2)])
    assert sparse and blocks
    for u, v, _ in blocks:
        lines = sh.linestrings(np.stack([coords[u], coords[v]], axis=1))
        assert sh.covers(copper.buffer(1e-8), lines).all()

    # A terminal 10 microns inside the void must not be snapped to a nearby triangle.
    points = np.vstack(([[3.79, 2.0]], sh.get_coordinates(copper)))
    u, v = _mesh_edges_arrays(copper, points, 1)
    assert len(u) and 0 not in u and 0 not in v


def test_dense_land_index_matches_exhaustive_distances_and_contacts(monkeypatch):
    from eprjphys.solvers.placement_scene import LocalScene

    board = scene()
    for i in range(2, 50):
        x, y = 0.75 * (i % 7 + 1), 0.75 * (i // 7 + 1)
        board.pads.append(Pad("A1", str(i), "VDD" if i % 2 else "GND", TOP, x, y, 0.4, 0.5))
    index = NeighborhoodIndex(board)
    opts = dict(
        moves=[dict(refdes="A1", rotate_deg=-37, dx_mm=0.2, dy_mm=0.5)],
        clearance_mm=0.3,
        limit=4,
    )
    indexed = board_neighborhood(index, **opts)
    monkeypatch.setattr(LocalScene, "_candidates", lambda self, lands: lambda shape: lands)
    assert indexed == board_neighborhood(index, **opts)


def strip():
    return BoardGeometry(
        "uniform conductor",
        stackup=[StackupLayer(TOP, 0, "copper", 35e-6)],
        pads=[Pad("J1", "1", "PWR", TOP, 0.5, 1, 1, 2), Pad("U1", "8", "PWR", TOP, 9.5, 1, 1, 2)],
        polygons=[CopperPolygon("PWR", TOP, rectangle(0, 0, 10, 2))],
    )


PAIRS = [pair("J1.1", "U1.8")]


def test_circular_probe_uses_passive_log_spreading_on_both_ends_and_separates_cache():
    board = strip()
    readings = {}

    def reuse(key, compute):
        if key not in readings:
            readings[key] = compute()
        return deepcopy(readings[key])

    def measure(radius):
        out = pad_resistance(
            board,
            pairs=PAIRS,
            dx_mm=0.2,
            check_dx_mm=0.1,
            temp_c=20,
            port_radius_mm=radius,
            _reuse_port=reuse,
        )
        if radius is not None:
            assert out["conditions"]["port_radius_mm"] == radius
        return out["baseline"]["results"][0]

    full = measure(None)
    small, large = measure(0.05), measure(0.1)
    assert len(readings) == 6
    assert small == measure(0.05)
    assert "contact_calibration" not in full
    assert full["resistance_mohm"] < large["resistance_mohm"] < small["resistance_mohm"]
    # Two radial contacts with a 2:1 radius change on an intact sheet.
    delta = 1e3 * CU_RHO_20C / 35e-6 * math.log(2.0) / math.pi
    for a, b in [(small, large), (small["mesh_check"], large["mesh_check"])]:
        assert a["balance"]["passed"] and b["balance"]["passed"]
        assert a["contact_calibration"]["port_contacts"] == 2
        assert a["contact_calibration"]["native_fallbacks"] == 0
        assert a["resistance_mohm"] - b["resistance_mohm"] == pytest.approx(delta, abs=0.002)
    # The projection would extend outside the conductor. Do not silently use the full pad.
    assert measure(0.6)["status"] == "unresolved"
    with pytest.raises(ValueError, match="port_radius_mm"):
        measure(0.0)


def test_dc_strip_matches_distributed_sink_and_reports_pitch_sensitivity():
    board = strip()
    saved = deepcopy(board)
    out = pad_resistance(board, pairs=PAIRS, current_a=0.2, dx_mm=0.2, check_dx_mm=0.1, temp_c=20)
    assert out["summary"]["mesh_check"]["compared"] == 1 and board == saved
    row = out["baseline"]["results"][0]
    fine = row["mesh_check"]
    # 8 mm gap plus a 1 mm uniformly distributed sink. Integral of (I/I0)^2 adds 1/3 mm.
    expected = 1e3 * CU_RHO_20C / 35e-6 * (8 + 1 / 3) / 2
    assert fine["resistance_mohm"] == pytest.approx(expected, rel=0.01)
    assert abs(fine["resistance_mohm"] - expected) < abs(row["resistance_mohm"] - expected)
    assert fine["change_pct"] == pytest.approx(
        100 * (fine["resistance_mohm"] / row["resistance_mohm"] - 1)
    )
    assert row["balance"]["passed"] and fine["balance"]["passed"]
    assert row["source_current_a"] == pytest.approx(0.2)
    assert row["dissipation_w"] == pytest.approx(0.2 * row["sink_drops_mv"]["U1.8"] / 1e3)
    hot = pad_resistance(board, pairs=PAIRS, current_a=0.4, dx_mm=0.2, temp_c=60)["baseline"][
        "results"
    ][0]
    assert hot["resistance_mohm"] == pytest.approx(row["resistance_mohm"] * (1 + 40 * CU_ALPHA_20C))


def test_fixed_current_loads_mesh_reuse_and_per_sink_drop(monkeypatch):
    from eprjphys.solvers.mesh_25d import CopperMesh

    board = strip()
    board.pads.append(Pad("U1", "9", "PWR", TOP, 5, 1, 1, 2))
    pairs = [*PAIRS, pair("J1.1", "U1.9")]
    call = CopperMesh.from_specs
    count = 0

    def build(*args, **kwargs):
        nonlocal count
        count += 1
        return call(*args, **kwargs)

    monkeypatch.setattr(CopperMesh, "from_specs", build)
    out = pad_resistance(board, pairs=pairs, dx_mm=0.1)
    far, near = out["baseline"]["results"]
    assert count == 1 and far["resistance_mohm"] > near["resistance_mohm"]
    assert near == pad_resistance(board, pairs=pairs[1:], dx_mm=0.1)["baseline"]["results"][0]
    loads = [{"pad": "U1.8", "current_a": 0.2}, {"pad": "U1.9", "current_a": 0.3}]
    together = pad_resistance(board, sources=["J1.1"], sinks=loads, dx_mm=0.1)
    row = together["baseline"]["results"][0]
    assert row["source_current_a"] == pytest.approx(0.5)
    assert row["sink_drops_mv"]["U1.8"] > row["sink_drops_mv"]["U1.9"]
    assert row["dissipation_w"] == pytest.approx(
        sum(row["sink_drops_mv"][s["pad"]] * s["current_a"] / 1000 for s in loads)
    )
    assert row["resistance_mohm"] == pytest.approx(1000 * row["dissipation_w"] / 0.5**2)


def test_reused_mesh_matches_direct_dc_kernel_on_subcell_trace():
    from eprjphys.solvers.dc_ir_25d import CachedDCIRModel, TerminalSpec
    from eprjphys.solvers.padcheck_2d import pad_copper_polygon

    # A 0.25 mm trace on a 0.3 mm grid distinguishes the kernel's cut-cell defaults
    # from the whole-cell defaults of the lower-level mesh constructor.
    board = scene()
    direct = CachedDCIRModel.from_board(
        board,
        "VDD",
        sources=[TerminalSpec("A1.1", TOP, pad_copper_polygon(board.pads[0]), voltage_v=0.0)],
        sinks=[TerminalSpec("C1.1", TOP, pad_copper_polygon(board.pads[2]), current_a=0.01)],
        dx_mm=0.3,
        dy_mm=0.3,
        # Independently solve the whole board on its origin-aligned lattice.
        bounds_mm=(0.0, 0.0, 8.0, 8.0),
    ).solve_with_temperature(temp_c=25.0)
    out = pad_resistance(board, pairs=[pair("A1.1", "C1.1")], dx_mm=0.3)
    row = out["baseline"]["results"][0]
    assert row["resistance_mohm"] == pytest.approx(direct.effective_resistance_ohm * 1e3)
    assert row["dissipation_w"] == pytest.approx(direct.joule_power_w)


@pytest.mark.parametrize("x,y", [(-1.07, 0), (-1.18, -0.63), (0.11, -2.001)])
def test_isolated_same_net_copper_does_not_shift_the_fixed_port_lattice(x, y):
    board = strip()
    after = deepcopy(board)
    after.polygons.append(CopperPolygon("PWR", TOP, rectangle(x, y, 0.4, 0.4)))
    reading = pad_resistance(board, after=after, pairs=PAIRS, dx_mm=0.2, check_dx_mm=0.1)
    assert reading["conditions"]["grid_origin_mm"] == [0.0, 0.0]
    baseline = reading["baseline"]["results"][0]
    changed = reading["after"]["results"][0]
    assert changed["grid_cells"] > baseline["grid_cells"]
    assert changed["grid_lower_mm"] != baseline["grid_lower_mm"]
    for row, pitch in ((changed, 0.2), (changed["mesh_check"], 0.1)):
        for origin in row["grid_lower_mm"]:
            assert origin / pitch == pytest.approx(round(origin / pitch), abs=1e-12)
    delta = reading["delta"][0]
    for change in (delta, delta["mesh_check"]):
        assert change["resistance_mohm"] == 0.0
        assert change["sink_drops_mv"]["U1.8"] == 0.0
    assert not delta["mesh_check"]["resistance_sign_reversed"]
    assert "grid_shift_exceeds_delta" not in reading["summary"]["mesh_check"]


@pytest.mark.parametrize("origin", ([0], [0, 0, 0], [True, 3], [0, float("inf")], (3, -1e7), 4))
def test_grid_origin_requires_two_finite_coordinates(origin):
    with pytest.raises(ValueError, match="grid_origin_mm"):
        pad_resistance(strip(), pairs=PAIRS, grid_origin_mm=origin)


@pytest.mark.parametrize("thickness_um, sensitive", [(35.00035, True), (70, False)])
def test_grid_shift_can_exceed_revision_effect_even_if_both_pitches_agree(thickness_um, sensitive):
    board, after = strip(), strip()
    after.stackup[0] = StackupLayer(TOP, 0, "copper", thickness_um * 1e-6)
    reading = pad_resistance(board, after=after, pairs=PAIRS, dx_mm=0.2, check_dx_mm=0.1)
    change = reading["delta"][0]
    fine = change["mesh_check"]
    assert change["resistance_mohm"] < 0 and fine["resistance_mohm"] < 0
    assert not fine["resistance_sign_reversed"]
    assert fine.get("resistance_grid_shift_exceeds_delta", False) is sensitive
    summary = reading["summary"]["mesh_check"]
    if sensitive:
        assert fine["sink_grid_shift_exceeds_delta_indices"] == [0]
        assert summary["grid_shift_exceeds_delta"] == dict(resistances=1, sink_drops=1)
    else:
        assert "sink_grid_shift_exceeds_delta_indices" not in fine
        assert "grid_shift_exceeds_delta" not in summary


def test_legacy_copper_comparison_distinguishes_grid_shift_from_crop_change():
    from eprjphys.core.evidence import prediction_vs_actual

    def compare(expected, after):
        old = dict(dx_mm=0.2, dy_mm=0.1, grid_lower_mm=[1.1, -0.16])
        return prediction_vs_actual(
            dict(max_drop_mv=-0.4, trial_conditions=dict(old, grid_lower_mm=expected)),
            dict(board_changed=True),
            net="PWR",
            actual_mv=-0.2,
            baseline_mv=2.5,
            conditions=old,
            after_conditions=dict(old, grid_lower_mm=after),
        )

    ok = compare([0.9, -0.26], [-0.3, 0.14])
    assert ok["comparison_warnings"] == [] and ok["achievement_pct"] == 50
    shifted = compare([1.0, -0.26], [-0.3, 0.11])
    assert shifted["comparison_warnings"] == [
        "different_grid_origin",
        "changed_between_revisions_grid_origin",
    ]
    assert shifted["achievement_pct"] is None
    with pytest.raises(ValueError, match="grid_lower_mm"):
        compare([0, "bad"], [1.1, -0.16])


def test_precomputed_measurements_use_the_same_grid_origin():
    from eprjphys.solvers.pad_resistance import compare_resistance

    first = pad_resistance(strip(), pairs=PAIRS, dx_mm=0.2)
    second = pad_resistance(strip(), pairs=PAIRS, dx_mm=0.2, grid_origin_mm=[0.03, -0.04])
    with pytest.raises(ValueError, match="conditions"):
        compare_resistance(first, second)


def test_grid_budget_retains_common_vertex_at_the_final_pitch():
    from eprjphys.solvers.mesh_25d import _fit_grid

    bounds = (-0.27, -0.59, 4.82, 2.13)
    origin = (1.11, -0.07)
    x, y, nx, ny, dx, dy = _fit_grid(bounds, 0.1, 0.2, 2, 300, True, origin)
    assert dx > 0.1 and dy == 2 * dx and nx * ny * 2 <= 300
    for low, start, axis, pitch, size, high in zip(
        bounds[:2], (x, y), origin, (dx, dy), (nx, ny), bounds[2:], strict=True
    ):
        assert start <= low < start + pitch
        assert start + (size - 1) * pitch < high <= start + size * pitch
        assert (start - axis) / pitch == pytest.approx(round((start - axis) / pitch))
    # Each layer crosses both axes. Even an infinitely coarse grid needs four cells.
    with pytest.raises(ValueError, match="At least 8 cells"):
        _fit_grid(bounds, 0.1, 0.2, 2, 7, True, origin)


def test_lower_equivalent_resistance_does_not_hide_increased_sink_drop():
    from eprjphys.solvers.pad_resistance import compare_resistance

    board = strip()
    board.pads.append(Pad("U1", "9", "PWR", TOP, 5, 1, 1, 2))
    # Keep the non-sorted request order even if the returned voltage map is reordered.
    sinks = [dict(pad="U1.9", current_a=0.01), dict(pad="U1.8", current_a=0.01)]
    baseline = pad_resistance(board, sources=["J1.1"], sinks=sinks, dx_mm=0.2, check_dx_mm=0.1)
    changed = deepcopy(baseline)
    row = changed["baseline"]["results"][0]
    for pitch, shift in [(row, 0.001), (row["mesh_check"], -0.001)]:
        pitch["resistance_mohm"] *= 0.95
        pitch["sink_drops_mv"]["U1.8"] -= 0.003
        pitch["sink_drops_mv"]["U1.9"] += shift
    base = baseline["baseline"]["results"][0]
    base["sink_drops_mv"] = dict(reversed(list(base["sink_drops_mv"].items())))
    out = compare_resistance(baseline, changed)
    assert out["summary"]["sink_deltas"] == {"higher": 1, "lower": 1, "unchanged": 0}
    assert out["summary"]["mesh_check"]["sink_sign_reversals"] == 1
    check = out["delta"][0]["mesh_check"]
    assert check["reversed_sink_indices"] == [0] and not check["resistance_sign_reversed"]


def test_simultaneous_loads_keep_per_pin_evidence_within_the_response_budget():
    import json

    from eprjphys.mcp.compact_views import compact_probe
    from eprjphys.solvers.pad_resistance import compare_resistance

    board = strip()
    board.pads.pop()
    board.pads.extend(
        Pad("U1", str(i + 1), "PWR", TOP, 1.5 + i % 8, 0.25 + 0.5 * (i // 8), 0.3, 0.3)
        for i in range(32)
    )
    loads = [dict(pad=f"U1.{i + 1}", current_a=0.01) for i in range(32)]
    settings = dict(sources=["J1.1"], sinks=loads, dx_mm=0.1, check_dx_mm=0.05)
    saved = pad_resistance(board, **settings)
    board.stackup[0] = StackupLayer(TOP, 0, "copper", 34e-6)
    changed = pad_resistance(board, **settings)
    single = compact_probe(saved)
    row = single["baseline"]["results"][0]
    assert row["sinks"] == loads
    assert list(row["sink_drops_mv"]) == [s["pad"] for s in loads]

    comparison = compare_resistance(saved, changed)
    short = compact_probe(comparison)
    assert short["detail"] == "changes" and short["details_omitted"]
    assert short["ports"][0]["sinks"] == loads
    assert short["delta"] == compact_probe(comparison, changes_only=True)["delta"]
    assert len(short["delta"][0]["sink_drops_mv"]) == 32
    assert short["summary"]["sink_deltas"]["higher"] == 32
    for result in (single, short):
        assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) <= 4096


def test_mesh_refinement_batches_by_net_and_pitch_but_keeps_caller_order(monkeypatch):
    import eprjphys.solvers.pad_resistance as solver

    board = strip()
    board.pads.extend(
        [
            Pad("U1", "9", "PWR", TOP, 5, 1, 1, 2),
            Pad("J1", "2", "GND", TOP, 0.5, 4, 1, 2),
            Pad("U1", "1", "GND", TOP, 9.5, 4, 1, 2),
        ]
    )
    board.polygons.append(CopperPolygon("GND", TOP, rectangle(0, 3, 10, 2)))
    pairs = [*PAIRS, pair("J1.2", "U1.1"), pair("J1.1", "U1.9")]
    opts = dict(dx_mm=0.2, check_dx_mm=0.1)
    expected = [pad_resistance(board, pairs=[p], **opts)["baseline"]["results"][0] for p in pairs]
    observed = []
    original = solver._solve

    def log(case, layers, temp, mesh):
        observed.append((case.net, mesh.dx_mm, id(mesh)))
        return original(case, layers, temp, mesh)

    monkeypatch.setattr(solver, "_solve", log)
    data = pad_resistance(board, pairs=pairs, **opts)
    assert data["summary"]["mesh_check"]["compared"] == 3
    assert data["baseline"]["results"] == expected
    assert [v[:2] for v in observed] == [
        ("PWR", 0.2),
        ("PWR", 0.2),
        ("PWR", 0.1),
        ("PWR", 0.1),
        ("GND", 0.2),
        ("GND", 0.1),
    ]
    assert observed[0] == observed[1] and observed[2] == observed[3]
    worst = max(range(3), key=lambda i: abs(expected[i]["mesh_check"]["change_pct"]))
    assert data["summary"]["mesh_check"]["largest_change"] == dict(
        phase="baseline",
        index=worst,
        change_pct=pytest.approx(expected[worst]["mesh_check"]["change_pct"]),
    )


def test_grid_budget_exact_retry_and_disconnected_first_pair_share_one_mesh(monkeypatch):
    from eprjphys.solvers.mesh_25d import CopperMesh

    board = strip()
    board.pads.append(Pad("U1", "9", "PWR", TOP, 15, 1, 1, 2))
    pairs = [pair("J1.1", "U1.9"), *PAIRS]
    grids = []
    build = CopperMesh.from_specs

    def record(*args, **kwargs):
        grids.append(kwargs["max_grid_cells"])
        return build(*args, **kwargs)

    monkeypatch.setattr(CopperMesh, "from_specs", record)
    low = pad_resistance(board, pairs=pairs, dx_mm=0.2, max_grid_cells=100)
    a, b = low["baseline"]["results"]
    needed = a["required_grid_cells"]
    assert needed == b["required_grid_cells"] > 100
    assert low["summary"]["unresolved"] == 2
    retry = pad_resistance(board, pairs=pairs, dx_mm=0.2, max_grid_cells=needed)
    a, b = retry["baseline"]["results"]
    assert "disconnected" in a["reason"] and b["status"] == "solved"
    assert a["grid_cells"] == b["grid_cells"] == needed
    assert grids == [100, needed]
    for invalid in (0, 2_000_001, 20.5, True):
        with pytest.raises(ValueError, match="max_grid_cells"):
            pad_resistance(board, pairs=pairs, max_grid_cells=invalid)


@pytest.mark.parametrize("dx_mm", [1.0, 0.27, 0.2, 0.13, 0.05])
def test_subcell_cut_separates_identically_named_conductors(dx_mm):
    # Put the cut inside a grid cell, away from every tested pitch boundary.
    x = 5.12346
    board = strip()
    for gap in (0.2, 0.05, 0.03, 0.01, 0.001, 0.0001, 0.00001, 0):
        board.polygons = [
            CopperPolygon("PWR", TOP, rectangle(0, 0, x, 2)),
            CopperPolygon("PWR", TOP, rectangle(x + gap, 0, 10 - x - gap, 2)),
        ]
        row = pad_resistance(board, pairs=PAIRS, dx_mm=dx_mm)["baseline"]["results"][0]
        if gap:
            assert row["status"] == "unresolved" and "disconnected" in row["reason"]
            assert "resistance_mohm" not in row and "sink_drops_mv" not in row
        else:
            assert row["status"] == "solved" and row["balance"]["passed"]


@pytest.mark.parametrize("placeholder", [False, True])
def test_nonconductive_pad_does_not_bridge_disconnected_islands(placeholder):
    from eprjphys.solvers.mesh_25d import build_board_layer_specs

    board = strip()
    board.polygons = [CopperPolygon("PWR", TOP, rectangle(x, 0, 4, 2)) for x in (0, 6)]
    obstacle = Pad(
        "H1",
        "1",
        "PWR",
        TOP,
        5,
        1,
        3,
        3,
        drill_mm=0 if placeholder else 3,
        plated=placeholder,
        is_placeholder=placeholder,
    )
    board.pads.append(obstacle)
    copper, _ = build_board_layer_specs(board, "PWR")
    assert (5, 1, 3, 3) not in [p for p in copper[0].polygons if isinstance(p, tuple)]
    result = pad_resistance(board, pairs=PAIRS, dx_mm=0.2)
    assert result["baseline"]["excluded_pad_records"] == 1
    row = result["baseline"]["results"][0]
    assert row["excluded_net_pads"] == result["summary"]["cases_with_excluded_net_pads"] == 1
    assert row["status"] == "unresolved" and "resistance_mohm" not in row
    if not placeholder:
        from eprjphys.solvers.board_index import BoardIndex

        index = NeighborhoodIndex(board)
        assert obstacle in index.lands
        row = BoardIndex(index).query(view="pads", refs=["H1"])["rows"][0]
        assert row[0] == "H1.1" and row[-1] == "nonconductive"
        geometry = board_neighborhood(index, pairs=[pair("J1.1", "H1.1")], include_routes=True)
        path = geometry["baseline"]["pairs"][0]["copper_path"]
        assert path["status"] == "nonconductive_endpoint"
        with pytest.raises(ValueError, match="conductive terminal"):
            pad_resistance(board, pairs=[pair("J1.1", "H1.1")])


def test_board_cache_distinguishes_placeholder_slot_and_real_copper():
    from eprjphys.pipeline import compute_board_revision_fingerprint, compute_geometry_hash

    board = strip()
    pad = board.pads[0]
    hole = replace(pad, drill_mm=0.2, plated=False)
    states = [
        pad,
        replace(pad, is_placeholder=True),
        hole,
        replace(hole, drill_outline_mm=rectangle(0, 0, 0.6, 0.2)),
    ]
    variants = [replace(board, pads=[p, board.pads[1]]) for p in states]
    for fingerprint in (compute_board_revision_fingerprint, compute_geometry_hash):
        assert len({fingerprint(v) for v in variants}) == len(variants)
        for v in variants:
            assert fingerprint(v) == fingerprint(replace(v, pads=v.pads[::-1]))


def test_mesh_delta_detects_opposite_changes_and_unresolved_checks():
    from eprjphys.solvers.pad_resistance import compare_resistance

    before = pad_resistance(strip(), pairs=PAIRS, dx_mm=0.2, check_dx_mm=0.1)
    other = deepcopy(before)
    # Synthetic comparison to exercise sign handling independently from the mesh builder.
    row = other["baseline"]["results"][0]
    row["resistance_mohm"] -= 0.025
    row["mesh_check"]["resistance_mohm"] += 0.05
    row["mesh_check"]["change_pct"] = -25.0
    out = compare_resistance(before, other)
    assert out["delta"][0]["resistance_mohm"] == pytest.approx(-0.025)
    assert out["delta"][0]["mesh_check"]["resistance_mohm"] == pytest.approx(0.05)
    assert out["delta"][0]["mesh_check"]["resistance_sign_reversed"]
    assert out["summary"]["mesh_check"]["resistance_sign_reversals"] == 1
    assert out["summary"]["mesh_check"]["largest_change"] == dict(
        phase="after", index=0, change_pct=-25.0
    )
    row["mesh_check"] = dict(status="unresolved", reason="mesh limit")
    out = compare_resistance(before, other)
    assert out["delta"][0]["mesh_check"] is None
    assert out["summary"]["mesh_check"]["paired_deltas"] == 0
    assert out["summary"]["mesh_check"]["unresolved"] == 1


def test_reporting_tolerance_excludes_roundoff_without_erasing_raw_measurements():
    from eprjphys.solvers.pad_resistance import compare_resistance

    before = pad_resistance(strip(), pairs=PAIRS, dx_mm=0.2, check_dx_mm=0.1)
    other = deepcopy(before)
    base = before["baseline"]["results"][0]
    row = other["baseline"]["results"][0]
    row["resistance_mohm"] *= 1 - 1e-13
    row["sink_drops_mv"]["U1.8"] *= 1 + 1e-13
    row["mesh_check"]["resistance_mohm"] *= 1 + 1e-13
    out = compare_resistance(before, other)
    assert out["after"]["results"][0]["resistance_mohm"] != base["resistance_mohm"]
    assert out["delta"][0]["resistance_mohm"] == 0
    assert out["delta"][0]["sink_drops_mv"]["U1.8"] == 0
    assert out["delta"][0]["mesh_check"]["resistance_mohm"] == 0
    assert not out["delta"][0]["mesh_check"]["resistance_sign_reversed"]
    row["resistance_mohm"] *= 1 - 1e-8
    row["mesh_check"]["resistance_mohm"] *= 1 + 1e-8
    assert compare_resistance(before, other)["delta"][0]["mesh_check"]["resistance_sign_reversed"]


def test_saved_revisions_skip_disconnected_ports_and_bad_grids():
    b = strip()
    identical = pad_resistance(b, after=deepcopy(b), pairs=PAIRS, dx_mm=0.2)
    assert identical["delta"][0]["resistance_mohm"] == pytest.approx(0)
    thick = replace(b, stackup=[replace(b.stackup[0], thickness_m=70e-6)])
    out = pad_resistance(b, after=thick, pairs=PAIRS, dx_mm=0.2)
    r = out["baseline"]["results"][0]["resistance_mohm"]
    assert out["delta"][0]["resistance_mohm"] == pytest.approx(-r / 2)
    out = pad_resistance(
        b, after=replace(b, polygons=[]), pairs=PAIRS, dx_mm=0.2, check_dx_mm=0.001
    )
    assert out["delta"] == [None]
    assert out["summary"]["unresolved"] == 1
    assert out["summary"]["mesh_check"]["unresolved"] == 2
    assert "largest_change" not in out["summary"]["mesh_check"]
    assert "resistance_mohm" not in out["after"]["results"][0]
    assert "disconnected" in out["after"]["results"][0]["reason"]
    assert "Grid size" in out["baseline"]["results"][0]["mesh_check"]["reason"]


def test_bad_fixed_ports_never_substitute_other_pins():
    b = strip()
    for cfg in [
        dict(pairs=PAIRS, sources=["J1.1"]),
        dict(sources=["J1.1"]),
        dict(pairs=PAIRS, current_a=0),
        dict(pairs=PAIRS, check_dx_mm=0.2),
        dict(sources=["J1.1"], sinks=[dict(pad="J1.1", current_a=1)]),
        dict(pairs=[pair("J1.1", "U1.9")]),
        dict(pairs=PAIRS, temp_c=math.nan),
    ]:
        with pytest.raises(ValueError):
            pad_resistance(b, **cfg)
    with pytest.raises(ValueError, match="changed nets"):
        pad_resistance(
            b, pairs=PAIRS, after=replace(b, pads=[replace(p, net="GND") for p in b.pads])
        )
    with pytest.raises(ValueError, match="expected"):
        pad_resistance(scene(), pairs=[pair("A1.1", "B1.1")])
