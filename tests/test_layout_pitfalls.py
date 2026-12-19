"""Geometry + part-role regressions. Coordinates are in mm; no external designs."""

from __future__ import annotations

import json
import math
from dataclasses import replace

import pytest
import shapely as sh

from eprjphys.core.intent import PowerIntent, PowerRailIntent
from eprjphys.core.ir import (
    AssemblyVariantSpec,
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    FootprintGraphic,
    NetClassSpec,
    NetInfo,
    Pad,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.layout_limits import LAYOUT_LIMITS
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.pipeline import run_layout_audit
from eprjphys.report.rule_catalog import get_rule
from eprjphys.server.board_studies import study_payload
from eprjphys.solvers.layout_copper import CopperAtlas, layout_pads
from eprjphys.solvers.layout_returns import loop_area

TOP, BOT = "F.Cu", "B.Cu"


@pytest.fixture(autouse=True)
def _offline(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    yield
    reset_default_tracker()


def _board(*layers):
    return BoardGeometry(
        "test",
        stackup=[StackupLayer(n, i, "copper", 35e-6) for i, n in enumerate(layers or (TOP, BOT))],
    )


def _part(board, ref, value, pins, *, layer=TOP, footprint="", dnp=False):
    """Create numbered pads and their symbol function mapping together."""
    functions = {}
    for i, (net, function, x, y, *size) in enumerate(pins, start=1):
        width, height = size or (0.4, 0.4)
        functions[str(i)] = function
        board.pads.append(Pad(ref, str(i), net, layer, x, y, width, height))
    board.components.append(
        Component(
            ref,
            ref,
            layer,
            sum(p[2] for p in pins) / len(pins),
            sum(p[3] for p in pins) / len(pins),
            value=value,
            footprint=footprint,
            pin_functions=functions,
            dnp=dnp,
        )
    )


def _trace(board, net, a, b, w=0.2, layer=TOP):
    board.traces.append(TraceSegment(net, layer, a, b, w))


def _box(x1, y1, x2, y2):
    return ((x1, y1), (x2, y1), (x2, y2), (x1, y2))


def _fill(board, net, rect, *voids, layer=TOP):
    board.polygons.append(CopperPolygon(net, layer, _box(*rect), tuple(_box(*v) for v in voids)))


def _issues(board, code="", intent=None):
    result = run_layout_audit(board, intent)
    json.dumps(result, allow_nan=False)
    assert result["omitted"] == 0
    assert len({row["id"] for row in result["findings"]}) == result["finding_count"]
    for row in result["findings"]:
        rule = get_rule(row["rule_code"])
        assert rule and rule.limit_text == row["limit_text"] and row["limit"] == rule.warn_limit
        assert row["limit_text"] in row["measured_text"] and row["unit"] in row["measured_text"]
        assert row["why"] in row["explanation"] and row["net"] in row["headline"]
        assert row["layer_display"] in row["headline"] and "mm" in row["headline"]
        assert "嘉立创 EDA" in row["fix_steps"][0]
        assert not row["fix_native"] and not row["fix_patch_ids"]
        assert row["refdes"] in row["headline"]
        assert LAYOUT_LIMITS[row["rule_code"]].tripped(row["measured"])
    return [r for r in result["findings"] if r["rule_code"].startswith("LAY_" + code)]


def _port(tap=(2, 0), *, foot=None, model="PESD5V", slow_return=False):
    board = _board()
    _part(board, "J1", "USB-C", [("DATA", "DP", 0, 0), ("GND", "GND", 0, -1)])
    _part(board, "U1", "Interface", [("DATA", "DP", 10, 0), ("GND", "GND", 10, -1)])
    x, y = tap
    _part(board, "D1", model, [("DATA", "K", x, y), ("GND", "A", x, -2)])
    _trace(board, "DATA", (0, 0), (10, 0))
    if y or x > 10:
        _trace(board, "DATA", foot or (min(10, x), 0), tap)
    _trace(board, "GND", (0, -1), (10, -1))
    if slow_return:
        _trace(board, "GND", (x, -2), (x, -9))
        _trace(board, "GND", (x, -9), (10, -9))
        _trace(board, "GND", (10, -9), (10, -1))
    else:
        _trace(board, "GND", (x, -2), (min(10, x), -1))
    return board


def test_inline_protection_is_not_a_stub():
    result = run_layout_audit(_port())
    assert not result["finding_count"]
    assert result["checked"]["LAY_PROTECTION_STUB"] == 1
    assert result["checked"]["LAY_PROTECTION_RETURN"] == 1
    assert not _issues(_port((2, 0.6)), "PROTECTION")


@pytest.mark.parametrize("value", ["PESD5V", "RCLAMP0524", "EMI FILTER", "瞬态抑制二极管"])
def test_t_junction_in_middle_of_one_trace(value):
    (row,) = _issues(_port((3, 4), model=value), "PROTECTION")
    assert row["rule_code"] == "LAY_PROTECTION_STUB"
    # The two inner corners are 0.1 mm off the centreline; the geodesic
    # cuts diagonally between each land centre and its respective corner.
    exact = math.hypot(3.9, 0.1) + (math.hypot(2.9, 0.1) + math.hypot(6.9, 0.1) - 10) / 2
    assert row["measured"] == pytest.approx(exact, abs=1e-6)
    assert row["evidence"]["branch_mm"] == pytest.approx(3, abs=0.15)
    assert row["evidence"]["connector"] == "J1" and row["evidence"]["protected"] == "U1"


def test_protection_after_ic_and_detoured_ground_have_distinct_diagnostics():
    (order,) = _issues(_port((10, 4)), "PROTECTION")
    assert order["rule_code"] == "LAY_PROTECTION_ORDER"
    assert order["evidence"]["entry_mm"] > order["evidence"]["chip_mm"]
    (ret,) = _issues(_port(slow_return=True), "PROTECTION")
    assert ret["rule_code"] == "LAY_PROTECTION_RETURN"
    assert ret["evidence"]["guard_return_mm"] > ret["evidence"]["chip_return_mm"] + 10


def test_generic_diode_or_unfitted_clamp_is_not_a_protection_device():
    assert not _issues(_port((3, 5), model="1N4148"))
    assert not _issues(_port((3, 5), model="NOESD"))
    board = _port((3, 5))
    board.components[-1] = replace(board.components[-1], dnp=True)
    assert not _issues(board)


def test_series_filter_channel_and_wrong_winding():
    board = _port((3, 4))
    board.pads[2] = replace(board.pads[2], net="TO_IC")
    _part(
        board,
        "CMC1",
        "common mode choke",
        [("DATA", "", 8, 0), ("OTHER", "", 8, 1), ("PAIR", "", 9, 1), ("TO_IC", "", 9, 0)],
    )
    board.traces[0] = replace(board.traces[0], end_mm=(8, 0))
    _trace(board, "TO_IC", (9, 0), (10, 0))
    (stub,) = _issues(board, "PROTECTION")
    assert stub["rule_code"] == "LAY_PROTECTION_STUB"
    assert stub["evidence"]["chip_mm"] == pytest.approx(10)
    assert stub["evidence"]["chip_pin"] == "1"
    far = board.traces.pop()
    unresolved = run_layout_audit(board)
    assert not unresolved["finding_count"] and unresolved["skipped"]["filter_unrouted"] == 1
    board.traces.append(far)
    board.pads[2] = replace(board.pads[2], net="PAIR")
    assert not _issues(board, "PROTECTION")


def _decoupled(*, x=2, cap="100nF", slot=None):
    b = _board()
    _part(b, "U1", "MCU", [("3V3", "VDD", 0, 0), ("GND", "VSS", 0, 1)])
    if cap is not None:
        _part(b, "C1", cap, [("3V3", "", x, 0), ("GND", "", x, 1)])
    _trace(b, "3V3", (0, 0), (x, 0))
    if slot:
        _fill(b, "GND", (-1, 0.5, x + 1, 9), slot)
    else:
        _trace(b, "GND", (0, 1), (x, 1))
    return b


def test_short_loop_and_return_slot_geodesic():
    clean = run_layout_audit(_decoupled())
    assert not clean["finding_count"]
    (loop,) = clean["decoupling_loops"]
    assert loop["length_mm"] == 6 and loop["area_mm2"] == 2
    board = _decoupled(slot=(0.9, 0.5, 1.1, 8))
    (row,) = _issues(board, "DECOUPLING")
    assert row["rule_code"] == "LAY_DECOUPLING_LENGTH"
    ev = row["evidence"]
    assert ev["power_mm"] == 2
    assert ev["return_mm"] == pytest.approx(2 * math.hypot(7, 0.9) + 0.2, abs=1e-6)
    assert ev["area_mm2"] == pytest.approx(9.7)
    assert ev["capacitor"] == "C1" and not ev["sparse"]


def test_missing_versus_unrouted_and_unknown_capacitance():
    (missing,) = _issues(_decoupled(cap=None))
    assert missing["rule_code"] == "LAY_DECOUPLING_MISSING" and missing["measured"] == 0
    assert _issues(_decoupled(cap="100uF"))[0]["rule_code"] == "LAY_DECOUPLING_MISSING"
    unknown = run_layout_audit(_decoupled(cap="???"))
    assert not unknown["finding_count"] and unknown["skipped"]["unresolved_capacitance"] == 1
    torn = _decoupled(slot=(0.9, 0.5, 1.1, 9))
    (row,) = _issues(torn, "DECOUPLING")
    assert row["rule_code"] == "LAY_DECOUPLING_OPEN"
    torn.polygons.clear()
    assert run_layout_audit(torn)["skipped"]["unresolved_return_copper"] == 1


def test_unknown_nearby_cap_or_strapped_input_does_not_trigger_false_advice():
    b = _decoupled(x=8)
    _part(b, "C2", "?", [("3V3", "", 1, 0), ("GND", "", 1, 1)])
    unresolved = run_layout_audit(b)
    assert not unresolved["finding_count"] and unresolved["skipped"]["unresolved_capacitance"]
    b = _decoupled()
    b.pads.append(Pad("U1", "3", "GND", TOP, 0.5, 0, 0.4, 0.4))
    b.components[0].pin_functions["3"] = "BOOT"
    assert run_layout_audit(b)["decoupling_loops"][0]["ground_pin"] == "2"


def test_nearest_by_closed_route_not_component_distance():
    board = _decoupled(slot=(0.9, 0.5, 1.1, 8))
    _part(board, "C2", "0.1uF", [("3V3", "", -3, 0), ("GND", "", -3, 1)])
    _trace(board, "3V3", (0, 0), (-3, 0))
    _trace(board, "GND", (0, 1), (-3, 1))
    result = run_layout_audit(board)
    assert not result["finding_count"]
    assert result["decoupling_loops"][0]["capacitor"] == "C2"
    assert result["decoupling_loops"][0]["length_mm"] == 8


def test_loop_area_and_per_pin_selection():
    board = _board()
    _part(
        board,
        "U1",
        "MCU",
        [
            ("3V3", "VDD", 0, 0),
            ("GND", "VSS", 0, 2.5),
            ("3V3", "EN", -2, 0),
            ("GND", "VSS", 0, 4),
        ],
    )
    _part(board, "C1", "100nF", [("3V3", "", 2.5, 0), ("GND", "", 2.5, 2.5)])
    _trace(board, "3V3", (-2, 0), (2.5, 0))
    _trace(board, "GND", (0, 2.5), (2.5, 2.5))
    (row,) = _issues(board)
    assert row["rule_code"] == "LAY_DECOUPLING_AREA"
    assert row["measured"] == 6.25 and row["evidence"]["length_mm"] == 10
    assert row["pin"] == "1" and row["evidence"]["ground_pin"] == "2"
    assert loop_area([(0, 0, 0), (2, 0, 2), (2, 1, 2), (0, 1, 0), (0, 0, 0)]) == pytest.approx(
        2**1.5
    )
    assert loop_area([(0, 0, 0), (2, 2, 0), (0, 2, 0), (2, 0, 0), (0, 0, 0)]) == 2


def test_ground_domain_and_fitted_variant():
    b = _decoupled()
    b.variants = [AssemblyVariantSpec("light", dnp_refs=("C1",))]
    result = study_payload(b, PowerIntent(), "readiness", {"variant": "light"}, "cli")
    assert result["layout_audit"]["counts"] == {"LAY_DECOUPLING_MISSING": 1}
    assert "layout_audit" not in study_payload(
        b, PowerIntent(), "readiness", {"category": "channel"}, "cli"
    )
    b.pads.append(Pad("U1", "3", "AGND", TOP, 0, -2, 0.4, 0.4))
    intent = PowerIntent(rails=[PowerRailIntent("3V3", return_gnd_net="AGND")])
    (issue,) = _issues(b, intent=intent)
    assert issue["evidence"]["ground_net"] == "AGND"


def test_blind_vias_stack_z_and_same_xy_do_not_short():
    b = _board(TOP, "Inner1", BOT)
    a = Pad("U1", "1", "N", TOP, 0, 0, 0.5, 0.5)
    c = replace(a, refdes="U2", layer=BOT, x_mm=2)
    b.pads = [a, c]
    _trace(b, "N", (0, 0), (2, 0), layer=BOT)
    b.vias.append(Via("N", 0, 0, 0.2, 0.4, TOP, "Inner1"))
    assert CopperAtlas(b, b.pads).route(a, c) is None
    b.vias.append(Via("N", 0, 0, 0.2, 0.4, "Inner1", BOT))
    path = CopperAtlas(b, b.pads).route(a, c)
    assert path.length == pytest.approx(3.6) and path.hops == 2
    b.vias[0] = replace(b.vias[0], plating_m=0)
    assert CopperAtlas(b, b.pads).route(a, c) is None


def test_milled_slot_point_contact_and_requested_pours_are_not_shortcuts():
    b = _board()
    a = Pad("U1", "1", "R", TOP, 0, 0, 0.2, 0.2)
    c = replace(a, refdes="U2", x_mm=4)
    b.pads = [a, c]
    _fill(b, "R", (-1, -1, 5, 5))
    b.outline = BoardOutline(_box(-2, -2, 6, 6), (_box(1, -1.5, 3, 4),))
    assert CopperAtlas(b, b.pads).route(a, c).length == pytest.approx(2 * math.sqrt(17) + 2)
    b.polygons.clear()
    b.pours = [PourRegion("z", "R", TOP, _box(-1, -1, 5, 5))]
    assert CopperAtlas(b, b.pads).route(a, c) is None
    b.outline = None
    _fill(b, "R", (-1, -1, 2, 0.5))
    _fill(b, "R", (2, 0.5, 5, 3))
    b.pads[1] = replace(c, y_mm=1)
    assert CopperAtlas(b, b.pads).route(a, b.pads[1]) is None
    b.pads.append(replace(a, pin="2", net="S"))
    assert a not in layout_pads(b)


def _buck(*, x=1.5, under=False, sw=False, fb_function="FB"):
    b = _board()
    _part(
        b,
        "U1",
        "MP1584",
        [
            ("VIN", "VIN", 0, -2),
            ("GND", "GND", 0, -3),
            ("S", "SW", 0, 3),
            ("N004", fb_function, 0, 0),
        ],
    )
    _part(b, "L1", "2.2uH", [("S", "", 1, 3), ("3V3", "", 3, 3)])
    _part(b, "R1", "10k", [("N004", "", x, 0), ("3V3", "", x, -1)])
    _part(b, "R2", "4.7k", [("N004", "", x + 0.5, 0), ("GND", "", x + 0.5, -1)])
    _trace(b, "S", (0, 3), (1, 3), 0.4)
    if under:
        # Layer transition immediately at the pin, then pass under L1.
        b.vias.extend(
            [Via("N004", 0, 0, 0.2, 0.4, TOP, BOT), Via("N004", x, 0, 0.2, 0.4, TOP, BOT)]
        )
        _trace(b, "N004", (0, 0), (2, 3), layer=BOT)
        _trace(b, "N004", (2, 3), (x, 0), layer=BOT)
        _trace(b, "N004", (x, 0), (x + 0.5, 0))
    else:
        _trace(b, "N004", (0, 0), (x + 0.5, 0))
    if sw:
        _fill(b, "S", (0.8, 0.4, 1.2, 3.2), layer=BOT)
    return b


def test_two_divider_arms_and_full_projected_feedback_copper():
    assert not _issues(_buck(), "FEEDBACK")
    (long,) = _issues(_buck(x=6), "FEEDBACK")
    assert long["rule_code"] == "LAY_FEEDBACK_LENGTH" and long["measured"] == 6.5
    through, length = _issues(_buck(x=4, under=True), "FEEDBACK")
    assert through["rule_code"] == "LAY_FEEDBACK_CLEARANCE" and through["measured"] == 0
    assert through["evidence"]["adjacent"] == "L1" and through["layer"] == BOT
    assert through["evidence"]["separation_z_mm"] == 1.6
    assert length["measured"] > 2 * math.sqrt(13)
    (adjacent,) = _issues(_buck(sw=True), "FEEDBACK")
    assert adjacent["evidence"]["adjacent"] == "S"
    # SW plane corner (1.2,0.4) to R1 pad corner (1.3,0.2), not centreline.
    assert adjacent["measured"] == pytest.approx(math.hypot(0.1, 0.2))
    assert not _issues(_buck(x=6, sw=True, fb_function="GPIO"), "FEEDBACK")
    isolated = _buck(x=6, sw=True)
    isolated.traces[-1] = replace(isolated.traces[-1], end_mm=(6, 0))
    assert run_layout_audit(isolated)["skipped"]["feedback_unrouted"] == 1
    b = _buck(x=6, sw=True)
    b.components[-1] = replace(b.components[-1], dnp=True)
    assert not _issues(b, "FEEDBACK")


def _shunt(*, share=True, label="10mΩ", minus="IN-"):
    b = _board()
    _part(b, "R5", label, [("SRC", "", 0, 0, 1, 1), ("DST", "", 2, 0, 1, 1)])
    _part(b, "U2", "INA180", [("SRC", "IN+", -3, 3), ("DST", minus, 2, 3)])
    _part(b, "J1", "Jack", [("SRC", "", -6, 0), ("GND", "", -6, -1)])
    _part(b, "J2", "Jack", [("DST", "", 6, 0), ("GND", "", 6, -1)])
    _trace(b, "SRC", (0, 0), (-6, 0), 0.6)
    _trace(b, "DST", (2, 0), (6, 0), 0.6)
    _trace(b, "DST", (2, 0), (2, 3), 0.14)
    if share:
        _trace(b, "SRC", (-3, 0), (-3, 3), 0.14)
    else:
        _trace(b, "SRC", (0, 0), (0, 3), 0.14)
        _trace(b, "SRC", (0, 3), (-3, 3), 0.14)
    return b


def test_shared_external_shunt_trace_vs_independent_sense_pair():
    (row,) = _issues(_shunt(), "SHUNT")
    assert row["refdes"] == "R5" and row["pin"] == "1"
    assert row["evidence"]["main_ref"] == "J1"
    assert row["evidence"]["resistance_ohm"] == pytest.approx(0.01)
    assert 2 < row["measured"] < 2.6
    assert not _issues(_shunt(share=False), "SHUNT")
    assert not _issues(_shunt(label="2k2"), "SHUNT")
    assert not _issues(_shunt(label="0R"), "SHUNT")
    assert not _issues(_shunt(minus="IO1"), "SHUNT")


def _thermal(label="EPAD", footprint="QFN-16"):
    b = _board(TOP, "In1", BOT)
    _part(
        b,
        "U3",
        "driver",
        [
            ("GND", label, 0, 0, 2, 2),
            ("A", "A", -2, 0),
            ("B", "B", 2, 0),
            ("C", "C", 0, 2),
            ("D", "D", 0, -2),
        ],
        footprint=footprint,
    )
    return b


def test_exposed_pad_needs_via_contact_to_heat_spreading_plane():
    b = _thermal()
    b.pads.append(Pad("U3", "6", "GND", TOP, 0, -3, 0.4, 0.4))
    b.components[0].pin_functions["6"] = "GND"
    (row,) = _issues(b, "THERMAL")
    assert row["measured"] == 0 and row["evidence"]["drilled"] == 0
    b.vias.append(Via("GND", 0, 0, 0.2, 0.45, TOP, "In1"))
    _fill(b, "GND", (-4, -4, 4, 4), layer=BOT)
    _fill(b, "GND", (-4, -4, 4, 4), (-0.5, -0.5, 0.5, 0.5), layer="In1")
    (row,) = _issues(b, "THERMAL")
    assert row["measured"] == 0 and row["evidence"]["drilled"] == 1
    b.vias[0] = replace(b.vias[0], end_layer=BOT)
    assert not _issues(b, "THERMAL")
    b.vias[0] = replace(b.vias[0], net="AGND")
    assert _issues(b, "THERMAL")[0]["evidence"]["drilled"] == 0
    b.vias[0] = replace(b.vias[0], net="GND", x_mm=1.3)
    assert _issues(b, "THERMAL")[0]["measured"] == 0
    assert _issues(_thermal("GND"), "THERMAL")
    assert not _issues(_thermal("GND", "SOIC-8"), "THERMAL")


def _bridge(width=0.12, alt=False, net="GND"):
    b = _board()
    _fill(b, net, (0, 0, 4, 4))
    _fill(b, net, (6, 0, 10, 4))
    _fill(b, net, (3, 2 - width / 2, 7, 2 + width / 2))
    if alt:
        _trace(b, net, (3, 1), (7, 1), 0.4)
    return b


def test_neck_cut_width_location_parallel_and_rotated_cases():
    b = _bridge()
    (neck,) = _issues(b)
    assert neck["rule_code"] == "LAY_POUR_NECK"
    assert (neck["x_mm"], neck["y_mm"]) == pytest.approx((5, 2))
    assert neck["measured"] == pytest.approx(0.12)
    assert min(neck["evidence"]["bank_areas_mm2"]) >= 16
    assert not _issues(_bridge(alt=True))
    assert not _issues(_bridge(width=0.3))
    assert not _issues(_bridge(net="LED"))
    from shapely.affinity import rotate

    for i, p in enumerate(b.polygons):
        g = rotate(sh.Polygon(p.exterior_mm), 31, origin=(0, 0))
        b.polygons[i] = replace(p, exterior_mm=tuple(g.exterior.coords))
    (rotated,) = _issues(b)
    assert rotated["measured"] == pytest.approx(0.12, abs=1e-6)


@pytest.mark.parametrize("width", [0.18, 0.28, 0.299, 0.3, 0.31])
def test_tapered_waist_cannot_hide_when_growing_eroded_banks_back(width):
    b = _bridge()
    b.polygons[-1] = replace(
        b.polygons[-1],
        exterior_mm=((3, 1), (5, 2 - width / 2), (7, 1), (7, 3), (5, 2 + width / 2), (3, 3)),
    )
    findings = _issues(b)
    if width < 0.3:
        (row,) = findings
        assert row["measured"] == pytest.approx(width)
        assert (row["x_mm"], row["y_mm"]) == pytest.approx((5, 2))
    else:
        assert not findings


def _spokes(width=0.08):
    b = _board()
    _part(b, "J1", "connector", [("3V3", "", 0, 0, 1, 1), ("A", "", 5, 0)])
    _fill(b, "3V3", (-4, -4, 4, 4), (-0.9, -0.9, 0.9, 0.9))
    _trace(b, "3V3", (-1, 0), (1, 0), width)
    _trace(b, "3V3", (0, -1), (0, 1), width)
    return b


def test_spoke_width_sum_excludes_solid_and_non_power_pads():
    (row,) = _issues(_spokes())
    assert row["rule_code"] == "LAY_PAD_SPOKES"
    assert row["evidence"]["spoke_count"] == 4
    assert row["measured"] == pytest.approx(0.32)
    assert not _issues(_spokes(0.2))
    b = _spokes()
    b.polygons[0] = replace(b.polygons[0], holes_mm=())
    assert not _issues(b)
    b = _spokes()
    b.traces = [replace(t, start_mm=(-0.83, 0), end_mm=(0.83, 0)) for t in b.traces[:1]]
    assert not _issues(b)
    b = _spokes()
    b.pads = [replace(p, refdes="R1") for p in b.pads]
    assert not _issues(b)


def _sensitive(*, y=0, layer="In1", ref="Y1", value="8MHz", net="PULSE"):
    b = _board(TOP, "In1", "In2", BOT)
    _part(b, ref, value, [("XIN", "", -1, 0), ("XOUT", "", 1, 0)])
    _part(b, "U2", "MCU", [(net, "PWM2", -3, y), ("GND", "", -3, -2)])
    _trace(b, net, (-3, y), (3, y), 0.2, layer)
    return b


@pytest.mark.parametrize("ref,value", [("Y1", "8MHz"), ("U3", "ADR4525"), ("U3", "电压基准")])
def test_sensitive_keepout_uses_projection_and_only_adjacent_layer(ref, value):
    (row,) = _issues(_sensitive(ref=ref, value=value), "SENSITIVE")
    assert row["refdes"] == ref and row["layer"] == "In1"
    assert row["evidence"]["crossing"] and row["measured"] == 0
    assert not _issues(_sensitive(layer="In2"), "SENSITIVE")
    assert not _issues(_sensitive(y=0.8), "SENSITIVE")
    (near,) = _issues(_sensitive(y=0.65, layer=TOP), "SENSITIVE")
    assert not near["evidence"]["crossing"] and near["measured"] == pytest.approx(0.35)


def test_body_outline_extends_past_pads_but_not_opposite_side_markings():
    b = _sensitive(y=1.25)
    outline = FootprintGraphic(TOP, (_box(-1.5, -1.4, 1.5, 1.4),), 0.1)
    b.components[0] = replace(b.components[0], footprint_graphics=(outline,))
    assert _issues(b, "SENSITIVE")[0]["evidence"]["crossing"]
    b.components[0] = replace(b.components[0], footprint_graphics=(replace(outline, layer=BOT),))
    assert not _issues(b, "SENSITIVE")


def test_noisy_role_needs_evidence_not_an_incidental_substring():
    b = _sensitive(net="NOTPWM_TEST")
    b.components[-1] = replace(b.components[-1], pin_functions={"1": "GPIO"})
    assert not _issues(b, "SENSITIVE")
    b.net_classes = [NetClassSpec("lane", target_z0_ohm=50, nets=("NOTPWM_TEST",))]
    assert _issues(b, "SENSITIVE")
    b.net_classes.clear()
    b.nets["NOTPWM_TEST"] = NetInfo("NOTPWM_TEST", is_high_speed=True)
    assert _issues(b, "SENSITIVE")
    b.components[0] = replace(b.components[0], pin_functions={"1": "OUT", "2": "OE"})
    assert not _issues(b, "SENSITIVE")


def test_incomplete_polygon_is_unverified_not_a_shortcut():
    b = _decoupled()
    b.polygons.append(CopperPolygon("GND", TOP, _box(0, 0, 3, 3), (((1, 1), (1, 2)),)))
    result = run_layout_audit(b)
    assert result["status"] == "partial" and result["skipped"] == {"invalid_copper": 1}
    assert not result["findings"] and not result["decoupling_loops"]


def test_multidrop_interfaces_have_distinct_findings_per_chip():
    b = _port((3, 4))
    _part(b, "U2", "Interface", [("DATA", "DP", 8, 0), ("GND", "GND", 8, -1)])
    rows = _issues(b, "PROTECTION")
    assert {r["evidence"]["protected"] for r in rows} == {"U1", "U2"}


def test_deterministic_order_and_top_n_never_hide_counts():
    b = _buck(x=6, sw=True)
    result = run_layout_audit(b)
    assert result["finding_count"] >= 2
    b.pads.reverse()
    b.components.reverse()
    b.traces.reverse()
    assert run_layout_audit(b) == result
    brief = run_layout_audit(b, top_n=1)
    assert brief["counts"] == result["counts"]
    assert len(brief["findings"]) == 1 and brief["omitted"] == result["finding_count"] - 1


def test_battery_b_minus_direct_gnd_short_warning():
    """Battery connector tying B- directly to system GND while protection IC exists triggers."""
    b = _board()
    _part(b, "BAT1", "LiPo_2P", [("VBAT", "P+", 0, 0), ("GND", "P-", 0, 2)])
    _part(b, "U1", "DW01A", [("VBAT", "VDD", 5, 0), ("B-", "GND", 5, 2)])
    _trace(b, "VBAT", (0, 0), (5, 0))
    _trace(b, "GND", (0, 2), (2, 2))
    res = run_layout_audit(b)
    hits = [f for f in res["findings"] if f["rule_code"] == "BATTERY_B_MINUS_DIRECT_GND_SHORT"]
    assert len(hits) == 1
    assert hits[0]["refdes"] == "BAT1"
    assert "保护" in hits[0]["explanation"]

    # Negative case: BAT1 uses isolated B- net instead of system GND, and no 0-ohm short exists.
    b_ok = _board()
    _part(b_ok, "BAT1", "LiPo_2P", [("VBAT", "P+", 0, 0), ("B-", "P-", 0, 2)])
    _part(b_ok, "U1", "DW01A", [("VBAT", "VDD", 5, 0), ("B-", "GND", 5, 2)])
    res_ok = run_layout_audit(b_ok)
    assert not any(
        f["rule_code"] == "BATTERY_B_MINUS_DIRECT_GND_SHORT" for f in res_ok["findings"]
    )

    # Case (b): Explicit 0-ohm jumper shorting B- to GND also triggers.
    _part(b_ok, "R0", "0R", [("B-", "", 3, 2), ("GND", "", 4, 2)])
    res_short = run_layout_audit(b_ok)
    assert any(
        f["rule_code"] == "BATTERY_B_MINUS_DIRECT_GND_SHORT" and f["refdes"] == "R0"
        for f in res_short["findings"]
    )


def test_external_port_missing_esd_and_protected_port():
    """Unprotected USB/UART port lines trigger; adding ESD/TVS or series R clears the warning."""
    b = _board()
    _part(
        b,
        "USB1",
        "USB-C",
        [("USB_DP", "DP", 0, 0), ("USB_DM", "DM", 0, 1), ("GND", "GND", 0, 2)],
    )
    _part(
        b,
        "U1",
        "STM32",
        [("USB_DP", "DP", 10, 0), ("USB_DM", "DM", 10, 1), ("GND", "GND", 10, 2)],
    )
    res = run_layout_audit(b)
    hits = [f for f in res["findings"] if f["rule_code"] == "EXTERNAL_PORT_MISSING_ESD_PROTECTION"]
    assert len(hits) == 1
    assert hits[0]["refdes"] == "USB1"
    assert set(hits[0]["evidence"]["unprotected_nets"]) == {"USB_DP", "USB_DM"}

    # Adding a TVS array on both lines clears the missing-ESD warning.
    _part(
        b,
        "D1",
        "USBLC6-2SC6",
        [("USB_DP", "IO1", 2, 0), ("USB_DM", "IO2", 2, 1), ("GND", "GND", 2, 2)],
    )
    res_ok = run_layout_audit(b)
    assert not any(
        f["rule_code"] == "EXTERNAL_PORT_MISSING_ESD_PROTECTION" for f in res_ok["findings"]
    )


def test_external_header_unprotected_power_and_fused_header():
    """External header directly exposing +5V/VBAT triggers; adding a PTC fuse clears it."""
    b = _board()
    _part(b, "J2", "Header_1x4", [("+5V", "VCC", 0, 0), ("GND", "GND", 0, 2)])
    _part(b, "U1", "LDO", [("+5V", "IN", 8, 0), ("GND", "GND", 8, 2)])
    res = run_layout_audit(b)
    hits = [f for f in res["findings"] if f["rule_code"] == "EXTERNAL_HEADER_UNPROTECTED_POWER"]
    assert len(hits) == 1
    assert hits[0]["refdes"] == "J2"
    assert hits[0]["evidence"]["unprotected_rails"] == ["+5V"]

    # Adding a PTC fuse on +5V clears the warning.
    _part(b, "F1", "PTC_500mA", [("+5V", "1", 3, 0), ("VBUS_IN", "2", 5, 0)])
    res_ok = run_layout_audit(b)
    assert not any(
        f["rule_code"] == "EXTERNAL_HEADER_UNPROTECTED_POWER" for f in res_ok["findings"]
    )


def _crystal_board(*, layer=TOP):
    b = _board(TOP, "In1", "In2", BOT)
    _part(
        b,
        "Y1",
        "8MHz",
        [
            ("XIN", "1", -1.2, -0.8),
            ("GND", "2", 1.2, -0.8),
            ("XOUT", "3", 1.2, 0.8),
            ("GND", "4", -1.2, 0.8),
        ],
        layer=layer,
    )
    return b


def test_crystal_internal_via_triggers_and_outside_via_is_clean():
    b = _crystal_board()
    b.vias.append(Via("GND", 0.0, 0.0, 0.3, 0.6, TOP, BOT))
    res = run_layout_audit(b)
    hits = [f for f in res["findings"] if f["rule_code"] == "LAY_CRYSTAL_VIA"]
    assert len(hits) == 1
    assert hits[0]["refdes"] == "Y1"
    assert hits[0]["measured"] == 1
    assert hits[0]["evidence"]["via_count"] == 1

    # Moving the via outside the crystal hull clears the violation.
    b.vias = [Via("GND", 3.0, 0.0, 0.3, 0.6, TOP, BOT)]
    res_ok = run_layout_audit(b)
    assert res_ok["checked"]["LAY_CRYSTAL_VIA"] == 1
    assert not any(f["rule_code"] == "LAY_CRYSTAL_VIA" for f in res_ok["findings"])


def test_crystal_next_layer_void_triggers_and_cutout_passes():
    b = _crystal_board(layer=TOP)
    b.polygons.append(CopperPolygon("GND", "In1", _box(-5, -5, 5, 5)))
    res = run_layout_audit(b)
    hits = [f for f in res["findings"] if f["rule_code"] == "LAY_CRYSTAL_NEXT_LAYER_VOID"]
    assert len(hits) == 1
    assert hits[0]["refdes"] == "Y1"
    assert hits[0]["layer"] == "In1"
    assert hits[0]["measured"] > 1.0

    # Voiding In1 under Y1 while keeping In2 solid clears the violation.
    b.polygons = [
        CopperPolygon("GND", "In1", _box(-5, -5, 5, 5), holes_mm=(_box(-2.5, -2.0, 2.5, 2.0),)),
        CopperPolygon("GND", "In2", _box(-5, -5, 5, 5)),
    ]
    res_ok = run_layout_audit(b)
    assert res_ok["checked"]["LAY_CRYSTAL_NEXT_LAYER_VOID"] == 1
    assert not any(f["rule_code"] == "LAY_CRYSTAL_NEXT_LAYER_VOID" for f in res_ok["findings"])

    # Bottom-side crystal checks its adjacent inner layer (In2).
    b_bot = _crystal_board(layer=BOT)
    b_bot.polygons.append(CopperPolygon("GND", "In2", _box(-5, -5, 5, 5)))
    res_bot = run_layout_audit(b_bot)
    bot_hits = [f for f in res_bot["findings"] if f["rule_code"] == "LAY_CRYSTAL_NEXT_LAYER_VOID"]
    assert len(bot_hits) == 1
    assert bot_hits[0]["layer"] == "In2"


def test_crystal_internal_thin_pour_triggers_and_wide_or_void_passes():
    b = _crystal_board(layer=TOP)
    # Thin 0.15 mm copper pour strip running through the middle of the crystal.
    b.polygons.append(CopperPolygon("GND", TOP, _box(-0.075, -0.8, 0.075, 0.8)))
    res = run_layout_audit(b)
    hits = [f for f in res["findings"] if f["rule_code"] == "LAY_CRYSTAL_THIN_POUR"]
    assert len(hits) == 1
    assert hits[0]["refdes"] == "Y1"
    assert hits[0]["layer"] == TOP
    assert hits[0]["measured"] == pytest.approx(0.15, abs=0.02)

    # Wide pour (1.0 mm) or no pour inside crystal does not trigger thin-pour warning.
    b.polygons = [CopperPolygon("GND", TOP, _box(-0.5, -0.5, 0.5, 0.5))]
    res_wide = run_layout_audit(b)
    assert not any(f["rule_code"] == "LAY_CRYSTAL_THIN_POUR" for f in res_wide["findings"])

    b.polygons = []
    res_empty = run_layout_audit(b)
    assert res_empty["checked"]["LAY_CRYSTAL_THIN_POUR"] == 1
    assert not any(f["rule_code"] == "LAY_CRYSTAL_THIN_POUR" for f in res_empty["findings"])


def test_crystal_checks_surface_in_s3_physics_signoff():
    from eprjphys.core.intent import PowerIntent
    from eprjphys.vcs.ci_runner import _layout_checks

    b = _crystal_board(layer=TOP)
    b.vias.append(Via("GND", 0.0, 0.0, 0.3, 0.6, TOP, BOT))
    b.polygons.append(CopperPolygon("GND", "In1", _box(-5, -5, 5, 5)))
    b.polygons.append(CopperPolygon("GND", TOP, _box(-0.075, -0.8, 0.075, 0.8)))
    rows, counts = _layout_checks(b, PowerIntent(), "S3:physics")
    crystal_rows = {
        r["rule_id"]: r for r in rows if str(r.get("rule_id", "")).startswith("LAY_CRYSTAL_")
    }
    assert set(crystal_rows) == {
        "LAY_CRYSTAL_VIA",
        "LAY_CRYSTAL_NEXT_LAYER_VOID",
        "LAY_CRYSTAL_THIN_POUR",
    }
    assert all(r["stage"] == "S3:physics" for r in crystal_rows.values())
    assert counts["layout_findings_count"] >= 3
