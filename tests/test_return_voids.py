"""Synthetic return-plane fixtures. No customer board or schematic is required."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
import shapely as sh

from eprjphys.adapters.jlc_eprj3 import _classify_net
from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.net_classification import board_high_speed_nets, is_high_speed_net
from eprjphys.pipeline import compute_geometry_hash
from eprjphys.solvers.plugin_contract import board_geometry_from_dict, board_geometry_to_dict
from eprjphys.solvers.return_geometry import ReturnPathIssueKind, scan_return_geometry


def _ring(poly):
    return tuple(poly.exterior.coords)[:-1]


def _board():
    return BoardGeometry(
        name="escapes",
        stackup=[StackupLayer(n, i, "copper", 35e-6) for i, n in enumerate(("T", "G", "V", "B"))],
        nets={"USB_N": NetInfo("USB_N"), "GND": NetInfo("GND", is_ground=True)},
        traces=[TraceSegment("USB_N", "T", (2, 5), (8, 5), 0.12)],
        vias=[Via("USB_N", 2, 5, 0.25, 0.5, "T", "B")],
        polygons=[
            CopperPolygon(
                "GND", "G", _ring(sh.box(0, 0, 10, 10)), (_ring(sh.box(1.6, 4.6, 2.4, 5.4)),)
            )
        ],
    )


def _gaps(board, **kwargs):
    report = scan_return_geometry(board, transition_metric="euclidean", **kwargs)
    return [c for c in report.crossings if c.kind != ReturnPathIssueKind.LAYER_TRANSITION]


def test_pin_functions_outrank_imported_names_and_survive_worker_roundtrip():
    board = _board()
    pins = {
        "USB_CLK_AUX": "RENUMN",  # A misleading name is inferred fast on import.
        "USB_RENUMN": "USB_RENUMN",
        "N004": "USB_OTG_FS_DM",
        "N005": "D+",
        "USB_N": "PA11/USB_DM",
        "GPIO3": "PA11/USB_DM",
    }
    board.nets = {n: _classify_net(n, set(pins)) for n in pins}
    functions = {str(i): label for i, label in enumerate(pins.values())}
    board.components = [Component("U1", "IC", "T", 2, 1, pin_functions=functions)]
    board.pads = [Pad("U1", str(i), n, "T", i, 1, 0.3, 0.3) for i, n in enumerate(pins)]
    board.design_rules = BoardDesignRules(hole_clearance_mm=0.23)
    assert board.nets["USB_CLK_AUX"].is_high_speed
    expected = {"N004", "N005", "USB_N"}
    assert board_high_speed_nets(board, set(pins)) == expected
    assert set(scan_return_geometry(board).scanned_nets) == expected
    copy = board_geometry_from_dict(json.loads(json.dumps(board_geometry_to_dict(board))))
    assert board_high_speed_nets(copy, set(pins)) == expected
    assert copy.design_rules == board.design_rules
    assert compute_geometry_hash(copy) == compute_geometry_hash(board)
    copy.components[0].pin_functions["0"] = "USB_DP"
    assert is_high_speed_net("USB_CLK_AUX", copy)
    assert compute_geometry_hash(copy) != compute_geometry_hash(board)
    assert compute_geometry_hash(replace(board, design_rules=None)) != compute_geometry_hash(board)
    board.nets["USB_CLK_AUX"] = NetInfo("USB_CLK_AUX", is_high_speed=True)
    assert is_high_speed_net("USB_CLK_AUX", board)
    assert scan_return_geometry(board, ["USB_RENUMN"]).scanned_nets == ["USB_RENUMN"]


def test_usb_identity_alone_is_not_a_lane():
    for name in (
        "USB_ID",
        "USB_CC1",
        "USB_PWR",
        "USB_SUSPEND_N",
        "USB_MODE",
        "PA1/USB_RENUMN",
        "USB_DP_PULLUP",
        "USB_DM_DISCONNECT",
    ):
        assert not is_high_speed_net(name)
    for name in ("USB3_SSTX1N", "USB_OTG_FS_DP", "USB1DM", "USB_N", "USB_P", "USB_CLK"):
        assert is_high_speed_net(name)


@pytest.mark.parametrize("indexed", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_escape_and_short_slot_survive_changes_in_segmentation(indexed, reverse):
    board = _board()
    trace = board.traces[0]
    # Two sub-threshold stubs at the via, then recovery precisely at an EDA joint.
    xs = [2, 2.025, 2.04, 2.402, 2.46, 3, 3.04, 3.08, 8]
    board.traces = [
        replace(trace, start_mm=(a, 5), end_mm=(b, 5)) for a, b in zip(xs[:-1], xs[1:], strict=True)
    ]
    if reverse:
        board.traces = [
            replace(t, start_mm=t.end_mm, end_mm=t.start_mm) for t in board.traces[::-1]
        ]
    if indexed:
        board.traces.extend(
            replace(trace, start_mm=(1, i / 30 + 1), end_mm=(9, i / 30 + 1)) for i in range(64)
        )
    assert not _gaps(board)
    assert scan_return_geometry(board).screened_via_escapes == 1
    # A second opening, entirely outside the escape and close enough to merge.
    plane = board.polygons[0]
    board.polygons = [replace(plane, holes_mm=(*plane.holes_mm, _ring(sh.box(3, 4.9, 3.08, 5.1))))]
    (gap,) = _gaps(board, min_gap_mm=0.15)
    assert gap.kind == "split_crossing" and not gap.antipad_vias
    assert gap.length_mm == pytest.approx(0.20)
    assert not _gaps(board, min_gap_mm=0.21)


@pytest.mark.parametrize(
    "change",
    [
        {"net": "GND"},
        {"net": ""},
        {"is_tht_pad": True},
        {"drill_mm": 0.0},
        {"pad_mm": 0.95},
        {"start_layer": "V", "end_layer": "B"},
        {"end_layer": "missing"},
        {"x_mm": 2.45},  # close to the midpoint but outside the actual cutout
    ],
)
def test_no_aperture_attribution_without_compatible_barrel(change):
    board = _board()
    board.vias = [replace(board.vias[0], **change)]
    (gap,) = _gaps(board)
    assert gap.kind == "split_crossing"
    assert not gap.antipad_vias


def test_foreign_aperture_and_separate_layer_transition_are_retained():
    board = _board()
    own = scan_return_geometry(board, transition_metric="euclidean")
    assert own.screened_via_escapes == 1 and own.layer_transitions
    board.vias = [replace(board.vias[0], net="IO")]
    (gap,) = _gaps(board)
    assert gap.kind == "antipad_void"
    (barrel,) = gap.antipad_vias
    assert (barrel.net, barrel.ref_layer, barrel.x_mm, barrel.y_mm) == ("IO", "G", 2, 5)
    # A branch off the escape prevents automatic exemption even with a matching barrel.
    board.vias = _board().vias
    board.traces.append(TraceSegment("USB_N", "T", (2, 5), (2, 8), 0.12))
    assert _gaps(board)


def test_via_in_long_slot_is_not_an_antipad_even_if_crossed_on_short_axis():
    board = _board()
    board.polygons[0] = replace(board.polygons[0], holes_mm=(_ring(sh.box(1.6, 2, 2.4, 9)),))
    (gap,) = _gaps(board)
    assert gap.kind == "split_crossing" and gap.length_mm == pytest.approx(0.46)


def test_real_power_plane_absence_retains_the_entire_run_between_vias():
    board = _board()
    board.traces = [TraceSegment("USB_P", "B", (2, 5), (6.572, 5), 0.16)]
    board.vias = [Via("USB_P", x, 5, 0.25, 0.5, "T", "B") for x in (2, 6.572)]
    board.polygons.append(
        CopperPolygon("VCC", "V", _ring(sh.box(0, 0, 10, 10)), (_ring(sh.box(1.6, 4.6, 7, 5.4)),))
    )
    (gap,) = _gaps(board)
    assert gap.kind == "split_crossing" and gap.ref_layer == "V"
    assert gap.length_mm == pytest.approx(4.572)
    board.polygons.append(CopperPolygon("+5V", "V", _ring(sh.box(3, 4, 5, 6))))
    assert len(_gaps(board, merge_radius_mm=0)) == 2


def test_shared_opening_requires_local_arc_support_and_flags_crossing_a_neighbor():
    board = _board()
    # Two overlapping antipads produce just one interior ring.
    opening = sh.union_all([sh.Point(x, 5).buffer(0.4) for x in (2, 2.65)])
    board.polygons[0] = replace(board.polygons[0], holes_mm=(_ring(opening),))
    board.vias.append(replace(board.vias[0], net="IO", x_mm=2.65))
    (gap,) = _gaps(board)
    assert gap.kind == "antipad_void"
    assert {v.net for v in gap.antipad_vias} == {"IO", "USB_N"}
    board.vias.pop()
    (gap,) = _gaps(board)
    assert gap.kind == "split_crossing" and not gap.antipad_vias


def test_strict_stripline_missing_one_plane_cannot_pass():
    board = _board()
    board.traces[0] = replace(board.traces[0], layer="V", start_mm=(3, 5))
    assert not _gaps(board)
    (gap,) = _gaps(board, require_all_stripline_refs=True)
    assert gap.kind == "split_crossing" and gap.length_mm == pytest.approx(5.0)
    assert gap.ref_layer == "B"


def test_distinct_void_near_verified_via_and_refilled_opening():
    board = _board()
    plane = board.polygons[0]
    board.polygons[0] = replace(
        plane, holes_mm=(*plane.holes_mm, _ring(sh.box(2.53, 4.97, 2.56, 5.03)))
    )
    (gap,) = _gaps(board)
    assert gap.kind == "split_crossing"
    assert gap.length_mm == pytest.approx(0.15)
    board.polygons.append(CopperPolygon("GND", "G", _ring(sh.box(1.8, 4.8, 2.2, 5.2))))
    remaining = _gaps(board, merge_radius_mm=0)
    assert len(remaining) == 2
    assert all(c.kind == "split_crossing" for c in remaining)


@pytest.mark.integration
def test_evidence_survives_worker_and_audit_cache_roundtrip():
    from eprjphys.server.http_bridge import (
        _reconstruct_return_path_crossings,
        _restore_crossing,
    )
    from eprjphys.solvers.plugin_contract import serialize_solver_result

    board = _board()
    board.vias[0] = replace(board.vias[0], net="IO")
    board.traces = [
        TraceSegment("USB_N", "T", (2, 5), (2.3, 5), 0.12),
        TraceSegment("USB_N", "T", (2.3, 5), (8, 5), 0.12),
    ]
    (gap,) = _gaps(board)
    raw = json.loads(json.dumps(serialize_solver_result(gap)))
    for item in (_restore_crossing(raw), _reconstruct_return_path_crossings([raw])[0]):
        assert item.antipad_vias == gap.antipad_vias
        assert len(item.antipad_vias) == 1
        assert item.merged_count == 2
        assert item.length_mm == pytest.approx(0.46)
