"""Deterministic tests for ``solvers.declarative_assertions`` (R001-R104, I001-I008)."""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from eprjphys.core.gate_findings import exit_code, gate_schema
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    NetInfo,
    Pad,
    TraceSegment,
)
from eprjphys.core.units import MIL_TO_MM
from eprjphys.solvers.declarative_assertions import (
    SCOPE_NOTE,
    normalize_design_json,
    run_assertions,
    run_declarative_assertions,
)
from helpers.board_builders import rect
from helpers.gate_assertions import finding_codes

MIL = MIL_TO_MM


def _comp(ref: str, x: float, y: float, angle: float = 0.0, value: str = "") -> Component:
    return Component(ref, f"c_{ref}", "TopLayer", x, y, angle_deg=angle, value=value)


def _board() -> BoardGeometry:
    components = [
        _comp("J1", 2.0, 15.0),
        _comp("U1", 20.0, 15.0),
        _comp("C1", 23.0, 15.0, value="100nF"),
        _comp("R1", 10.0, 5.0, value="30k"),
        _comp("R2", 15.0, 5.0, value="10k"),
        _comp("R3", 20.0, 5.0, value="4k7"),
        _comp("D1", 30.0, 10.0, value="SMAJ5.0A"),
        _comp("D2", 35.0, 10.0, value="LED"),
    ]
    pads = [
        Pad("J1", "1", "VBUS", "TopLayer", 1.5, 14.0, 1.0, 1.0),
        Pad("J1", "2", "GND", "TopLayer", 1.5, 16.0, 1.0, 1.0),
        Pad("J1", "3", "USB_DP", "TopLayer", 2.5, 14.5, 0.5, 0.5),
        Pad("J1", "4", "USB_DM", "TopLayer", 2.5, 15.5, 0.5, 0.5),
        Pad("U1", "1", "3V3", "TopLayer", 19.0, 15.0, 0.8, 0.8),
        Pad("U1", "2", "GND", "TopLayer", 20.0, 14.0, 0.8, 0.8),
        Pad("U1", "3", "USB_DP", "TopLayer", 19.0, 14.5, 0.5, 0.5),
        Pad("U1", "4", "USB_DM", "TopLayer", 19.0, 15.5, 0.5, 0.5),
        Pad("U1", "5", "3V3", "TopLayer", 21.0, 15.0, 1.0, 1.0),
        Pad("C1", "1", "3V3", "TopLayer", 23.0, 15.0, 2.0, 0.6),
        Pad("C1", "2", "GND", "TopLayer", 24.5, 15.0, 0.8, 0.6),
        Pad("R1", "1", "3V3", "TopLayer", 9.5, 5.0, 0.8, 0.8),
        Pad("R1", "2", "FB", "TopLayer", 10.5, 5.0, 0.8, 0.8),
        Pad("R2", "1", "FB", "TopLayer", 14.5, 5.0, 0.8, 0.8),
        Pad("R2", "2", "GND", "TopLayer", 15.5, 5.0, 0.8, 0.8),
        Pad("R3", "1", "3V3", "TopLayer", 19.5, 5.0, 0.8, 0.8),
        Pad("R3", "2", "EN", "TopLayer", 20.5, 5.0, 0.8, 0.8),
        Pad("D1", "1", "GND", "TopLayer", 29.5, 10.0, 0.8, 0.8),
        Pad("D1", "2", "VBUS", "TopLayer", 30.5, 10.0, 0.8, 0.8),
        Pad("D2", "1", "GND", "TopLayer", 34.5, 10.0, 0.8, 0.8),
        Pad("D2", "2", "3V3", "TopLayer", 35.5, 10.0, 0.8, 0.8),
    ]
    traces = [
        TraceSegment("USB_DP", "TopLayer", (2.5, 14.5), (19.0, 14.5), 0.2),
        TraceSegment("USB_DM", "TopLayer", (2.5, 15.5), (19.0, 15.5), 0.2),
        TraceSegment("CLK", "TopLayer", (0.0, 20.0), (10.0, 20.0), 0.15),
        TraceSegment("DATA0", "TopLayer", (0.0, 21.0), (10.1, 21.0), 0.15),
        TraceSegment("DATA1", "TopLayer", (0.0, 22.0), (11.0, 22.0), 0.15),
    ]
    nets = {
        n: NetInfo(n, is_ground=n == "GND")
        for n in ("GND", "3V3", "VBUS", "FB", "EN", "USB_DP", "USB_DM", "CLK", "DATA0",
                  "DATA1", "UNROUTED_NET")
    }
    return BoardGeometry(
        name="assert_board",
        nets=nets,
        traces=traces,
        pads=pads,
        components=components,
        outline=BoardOutline(rect(0.0, 0.0, 50.0, 30.0, closed=False)),
    )


_codes = finding_codes


def _items(report: dict[str, Any]) -> list[str]:
    return [s["item"] for s in report["skipped"]]


# ---------------------------------------------------------------------------
# normalize_design_json
# ---------------------------------------------------------------------------


def test_normalize_official_design_json_converts_mil_and_merges_expect_pairs() -> None:
    design = {
        "powers": {"3V3": "up", "GND": "down"},
        "parts": [{"id": "D1", "pins": {"1": "GND"}, "polarity": {"1": "+", "2": "-"}}],
        "expect": {"pairs": [["USB_DP", "USB_DM"]], "decoupling": True},
        "pcb": {
            "mode": "routed",
            "rules": {"clearance": 6},
            "review": {
                "rows": [{"name": "r", "refs": ["R1", "R2"], "axis": "x", "toleranceMil": 10}],
                "fixed": {"J1": [100, 200, 90]},
                "services": [{"from": "C1", "to": "U1.5", "maxDistanceMil": 50}],
                "edges": [{"ref": "J1", "edge": "left", "maxInsetMil": 40}],
                "lengthGroups": [{"name": "g", "nets": ["CLK", "DATA0"], "toleranceMil": 5}],
                "pairMaxSkewMil": 4,
            },
        },
    }
    review, intent, rules = normalize_design_json(design)
    assert review is not None and intent is not None
    assert rules == {"clearance": 6}
    assert review["rows"][0]["tolerance_mm"] == pytest.approx(10 * MIL)
    fx = review["fixed"][0]
    assert (fx["ref"], fx["x_mm"], fx["y_mm"], fx["angle_deg"]) == (
        "J1", pytest.approx(100 * MIL), pytest.approx(200 * MIL), 90.0
    )
    assert fx["tolerance_mm"] is None  # the reference has no fixed tolerance key
    assert review["services"][0]["max_distance_mm"] == pytest.approx(50 * MIL)
    assert review["edges"][0]["max_inset_mm"] == pytest.approx(40 * MIL)
    assert review["length_groups"][0]["tolerance_mm"] == pytest.approx(5 * MIL)
    assert review["pair_max_skew_mm"] == pytest.approx(4 * MIL)
    assert review["pairs"] == [["USB_DP", "USB_DM"]]
    assert review["mode"] == "routed"
    assert intent["powers"] == {"3V3": "up", "GND": "down"}
    assert intent["decoupling"] == {"all_up": True, "nets": []}
    assert intent["parts"][0]["polarity"] == {"1": "+", "2": "-"}


def test_normalize_yaml_snake_case_constraints_block() -> None:
    manifest_like = {
        "constraints": {
            "placement_review": {
                "fixed": [{"ref": "J1", "pose": [2.0, 15.0, 0.0], "tolerance_mm": 0.05}],
                "length_groups": [{"name": "g", "nets": ["CLK", "DATA0"], "tolerance_mm": 0.2}],
                "pair_max_skew_mm": 0.1,
            },
            "design_intent": {
                "ground_nets": ["GND"],
                "polarity": [{"ref": "D2", "plus_pin": "1"}],
                "value_range": [{"ref": "R3", "min": "4k5", "max": "5k1"}],
                "divider": {"rt": "R1", "rb": "R2", "vref_v": 0.8, "vout_v": 3.2},
            },
            "dfm_rules": {"trackWidth": 6},
        }
    }
    review, intent, rules = normalize_design_json(manifest_like)
    assert review is not None and intent is not None
    assert review["fixed"][0]["x_mm"] == pytest.approx(2.0)
    assert review["fixed"][0]["tolerance_mm"] == pytest.approx(0.05)
    assert review["length_groups"][0]["tolerance_mm"] == pytest.approx(0.2)
    assert review["pair_max_skew_mm"] == pytest.approx(0.1)
    assert intent["powers"] == {"GND": "down"}
    assert intent["parts"] == [{"ref": "D2", "polarity": {"1": "+"}}]
    assert intent["dividers"][0]["top"] == "R1"
    assert intent["dividers"][0]["vref"] == pytest.approx(0.8)
    assert rules == {"trackWidth": 6}
    assert normalize_design_json({}) == (None, None, {})
    assert normalize_design_json(None) == (None, None, {})


# ---------------------------------------------------------------------------
# Iron rule, report contract
# ---------------------------------------------------------------------------


def test_entries_without_tolerance_are_skipped_never_passed() -> None:
    design = {
        "pcb": {
            "review": {
                "rows": [{"name": "row", "refs": ["R1", "R2", "R3"], "axis": "x"}],
                "fixed": [{"ref": "J1", "poseMil": [10, 10, 0]}],
                "services": [{"from": "C1", "to": "U1.5"}],
                "edges": [{"ref": "J1", "edge": "left"}],
                "lengthGroups": [{"name": "bus", "nets": ["CLK", "DATA0"]}],
            }
        },
        "expect": {"pairs": [["USB_DP", "USB_DM"]]},
    }
    review, intent, _ = normalize_design_json(design)
    rep = run_assertions(_board(), review=review, intent=intent)
    assert rep["schema"] == gate_schema("assertions")
    assert rep["runnable"] is True
    assert rep["verdict"] == "conditional"
    assert set(_items(rep)) >= {
        "R001 row row",
        "R002 fixed J1",
        "R003 service C1->U1.5",
        "R004 edge J1@left",
        "R102 length group bus",
        "R104 pair USB_DP/USB_DM",
    }
    assert not [c for c in _codes(rep) if c.startswith("R")]
    assert "NOT_VERIFIED" in next(
        s["reason"] for s in rep["skipped"] if s["item"].startswith("R104")
    )
    assert "eprjphys signal impedance" in rep["scope"]
    assert rep["scope"] == SCOPE_NOTE
    assert rep["summary"]["skipped"] == len(rep["skipped"])


def test_no_declaration_is_not_runnable() -> None:
    rep = run_assertions(_board(), review=None, intent=None)
    assert rep["runnable"] is False
    assert exit_code(rep) == 2


def test_clean_declarations_pass() -> None:
    review = {
        "rows": [
            {"name": "rr", "refs": ["R1", "R2", "R3"], "axis": "x", "toleranceMil": 2,
             "pitchMil": 5.0 / MIL},
        ],
        "fixed": [{"ref": "J1", "pose_mm": [2.0, 15.0, 0.0], "tolerance_mm": 0.01,
                   "angle_tolerance_deg": 0.5}],
        "services": [{"from": "C1", "to": "U1.5", "max_distance_mm": 0.6}],
        "edges": [{"ref": "J1", "edge": "left", "max_inset_mm": 1.1}],
        "length_groups": [{"name": "g", "nets": ["CLK", "DATA0"], "tolerance_mm": 0.2}],
        "pair_max_skew_mm": 0.05,
        "pairs": [["USB_DP", "USB_DM"]],
    }
    rep = run_assertions(_board(), review=review, intent=None)
    assert rep["findings"] == []
    assert rep["skipped"] == []
    assert rep["verdict"] == "pass"
    assert rep["summary"]["checked"] >= 7
    assert exit_code(rep) == 0


# ---------------------------------------------------------------------------
# R001-R006, R101-R104
# ---------------------------------------------------------------------------


def test_review_failures_cover_every_r_code() -> None:
    board = _board()
    board.components[2] = _comp("C1", 23.0, 15.0, angle=90.0, value="100nF")
    board.components[5] = _comp("R3", 22.0, 6.5, value="4k7")
    board.pads[15] = replace(board.pads[15], x_mm=21.5, y_mm=6.5)
    board.pads[16] = replace(board.pads[16], x_mm=22.5, y_mm=6.5)
    board.traces.append(TraceSegment("USB_DP", "TopLayer", (19.0, 14.5), (21.0, 14.5), 0.2))
    review = {
        "rows": [
            {"name": "rr", "refs": ["R1", "R2", "R3"], "axis": "x", "tolerance_mm": 0.2,
             "pitch_mm": 5.0},
            {"name": "ghost", "refs": ["R1", "NOPE"], "axis": "x", "tolerance_mm": 0.2},
        ],
        "fixed": [{"ref": "J1", "x_mm": 5.0, "y_mm": 15.0, "tolerance_mm": 0.1}],
        "services": [
            {"from": "C1", "to": "U1.5", "max_distance_mm": 0.8},
            {"from": "C1", "to": "U1.99", "max_distance_mm": 1.0},
        ],
        "edges": [{"ref": "J1", "edge": "right", "max_inset_mm": 2.0}],
        "length_groups": [
            {"name": "bus", "nets": ["CLK", "DATA1"], "tolerance_mm": 0.2},
            {"name": "unrouted", "nets": ["CLK", "UNROUTED_NET"], "tolerance_mm": 0.2},
        ],
        "pair_max_skew_mm": 0.2,
        "pairs": [["USB_DP", "USB_DM"], ["USB_DP", "UNROUTED_NET"]],
    }
    rep = run_assertions(board, review=review, intent=None)
    codes = set(_codes(rep))
    for code in ("R001", "R002", "R003", "R004", "R005", "R006", "R101", "R102", "R103",
                 "R104"):
        assert code in codes, (code, sorted(codes))
    by_code = {f["code"]: f for f in rep["findings"]}
    # C1 rotated 90 deg: pad 1 is 0.6 mm wide, left edge 22.7 vs U1.5 right edge 21.5.
    assert by_code["R003"]["metrics"]["distance_mm"] == pytest.approx(1.2, abs=1e-3)
    # R102 flags the shorter net against the longest (target) net.
    assert by_code["R102"]["nets"] == ["CLK"]
    assert by_code["R102"]["metrics"]["add_mm"] == pytest.approx(1.0)
    assert by_code["R103"]["severity"] == "warning"
    assert by_code["R104"]["metrics"]["skew_mm"] == pytest.approx(2.0)
    assert by_code["R101"]["nets"] == ["USB_DP", "UNROUTED_NET"]
    assert rep["verdict"] == "fail"
    assert exit_code(rep) == 1


def test_service_ref_dot_pad_syntax_and_whole_part() -> None:
    review = {
        "services": [
            {"from": "R1.2", "to": "R2.1", "max_distance_mm": 3.1},  # 4.0 - 0.8 = 3.2
            {"from": "R1", "to": "R2", "max_distance_mm": 3.3},
        ]
    }
    rep = run_assertions(_board(), review=review, intent=None)
    assert _codes(rep) == ["R003"]
    assert rep["findings"][0]["metrics"]["distance_mm"] == pytest.approx(3.2)


def test_fixed_official_pose_is_mil_and_angle_compared_mod_360() -> None:
    design = {
        "pcb": {
            "review": {
                "fixed": {"J1": [2.0 / MIL, 15.0 / MIL, 360.0]},
                "fixedToleranceMil": 1,
                "fixedAngleToleranceDeg": 0.1,
            }
        }
    }
    review, _, _ = normalize_design_json(design)
    rep = run_assertions(_board(), review=review, intent=None)
    assert rep["findings"] == [] and rep["skipped"] == []
    assert rep["verdict"] == "pass"


def test_placed_only_mode_skips_pairs_and_warns_length_groups() -> None:
    design = {
        "pcb": {
            "mode": "placed-only",
            "review": {
                "lengthGroups": [{"name": "g", "nets": ["CLK", "DATA0"], "toleranceMil": 5}],
                "pairMaxSkewMil": 5,
            },
        },
        "expect": {"pairs": [["USB_DP", "USB_DM"]]},
    }
    review, intent, _ = normalize_design_json(design)
    rep = run_assertions(_board(), review=review, intent=intent)
    assert "R101 pair USB_DP/USB_DM" in _items(rep)
    assert "R103" in _codes(rep)
    assert "I006" not in _codes(rep)  # placed-only suppresses the pair routing note


def test_review_without_board_is_skipped() -> None:
    rep = run_assertions(None, review={"rows": []}, intent=None)
    assert _items(rep) == ["review"]
    assert rep["verdict"] == "conditional"


# ---------------------------------------------------------------------------
# I001-I008
# ---------------------------------------------------------------------------


def _official_intent_design() -> dict[str, Any]:
    gpio_pins = [f"{i}:PA{i}" for i in range(1, 9)]
    return {
        "powers": {"3V3": "up", "VBUS": "up", "GND": "down"},
        "parts": [
            {"id": "D1", "polarity": {"1": "+", "2": "-"}, "role": "shunt"},
            {"id": "D2", "polarity": {"1": "+", "2": "-"}},
            {"id": "U7", "value": "STM32G0", "symbol": {"pins": gpio_pins}},
            {"id": "U8", "value": "STM32G0", "symbol": {"pins": gpio_pins},
             "pinoutSource": "datasheet rev 3, table 12"},
            {"id": "U9", "value": "STM32G0", "symbol": {"pins": gpio_pins}, "ic": "lib"},
            {
                "id": "U1",
                "roles": {"VDD": "3V3", "GND": "GND", "VCORE": "GND"},
                "pinRoles": {"VDD": "1", "GND": "2", "VCORE": ["1"]},
                "requiredRoles": ["VDD", "GND", "EN"],
            },
        ],
        "expect": {
            "decoupling": True,
            "pairs": [["USB_DP", "USB_DM"], ["USB_DP", "MISSING_N"]],
            "valueRange": [
                {"ref": "R3", "min": "4k5", "max": "5k1"},
                {"ref": "R3", "min": "10k", "max": "20k"},
                {"ref": "NOPE", "min": "1k"},
            ],
            "divider": [
                {"input": "3V3", "output": "FB", "top": "R1", "bottom": "R2",
                 "ratio": 0.25, "vref": 0.8, "vout": 3.2},
                {"input": "3V3", "output": "FB", "top": "R1", "bottom": "R2",
                 "vref": 0.8, "vout": 5.0},
                {"input": "3V3", "output": "FB", "top": "R1", "bottom": "R2", "vref": 0.8},
                {"input": "3V3", "output": "FB", "top": "R2", "bottom": "R1"},
            ],
        },
    }


def test_intent_rules_i001_to_i008_official_design() -> None:
    _, intent, _ = normalize_design_json(_official_intent_design())
    rep = run_assertions(_board(), review=None, intent=intent)
    findings = rep["findings"]

    def of(code: str) -> list[dict[str, Any]]:
        return [f for f in findings if f["code"] == code]

    # I001: D2 reversed, D1 exempt as shunt.
    assert [f["refdes"] for f in of("I001")] == [["D2"]]
    # I002: VBUS has no C* part to GND; 3V3 has C1.
    assert [f["nets"] for f in of("I002")] == [["VBUS"]]
    # I003 missing leg, I006 note for the balanced pair (warning, as in the reference).
    assert [f["nets"] for f in of("I003")] == [["USB_DP", "MISSING_N"]]
    assert [f["severity"] for f in of("I006")] == ["warning"]
    # I004: 4k7 parses to 4700; the out-of-range and unknown-ref entries are errors.
    i004 = of("I004")
    assert len(i004) == 2
    assert any(f.get("metrics", {}).get("value") == 4700.0 for f in i004)
    # I005: second divider vout 3.2 V vs 5 V, fourth divider wired upside down. The third
    # divider takes 3.3 V from "3V3": 3.2 V is within the default 5 %.
    i005 = of("I005")
    assert len(i005) == 2
    assert any(f.get("metrics", {}).get("vout_v") == pytest.approx(3.2) for f in i005)
    assert any("wired wrong" in f["message"] for f in i005)
    # I007: only U7 (GPIO pins, MPN value, no pinoutSource, no ic).
    assert [f["refdes"] for f in of("I007")] == [["U7"]]
    # I008: missing EN role, VDD/VCORE conflict on pin 1, VCORE mismatch against the board.
    i008_msgs = " | ".join(f["message"] for f in of("I008"))
    assert "required role EN" in i008_msgs
    assert "role VDD binds 3V3 but role VCORE binds GND" in i008_msgs
    assert rep["verdict"] == "fail"
    assert rep["summary"]["ground_source"] == "declared"


def test_divider_ratio_uses_default_tol_and_reports_source() -> None:
    intent = {
        "powers": {"GND": "down"},
        "divider": [{"input": "3V3", "output": "FB", "top": "R1", "bottom": "R2",
                     "ratio": 0.5}],
    }
    rep = run_assertions(_board(), review=None, intent=intent)
    (f,) = rep["findings"]
    assert f["code"] == "I005"
    assert f["metrics"]["tolerance_source"] == "default"
    assert f["metrics"]["ratio"] == pytest.approx(0.25)


def test_yaml_design_intent_and_netlist_override() -> None:
    intent = {
        "ground_nets": ["GND"],
        "polarity": [{"ref": "D1", "plus_pin": "1", "role": "shunt"}],
        "decoupling": [{"net": "3V3", "min_caps": 1}],
        "value_range": [{"ref": "R3", "min": "4k7", "max": "4k7"}],
        "divider": [{"rt": "R1", "rb": "R2", "vref_v": 0.8, "vout_v": 3.2,
                     "tolerance_pct": 1.0}],
    }
    rep = run_assertions(_board(), review=None, intent=intent)
    assert rep["findings"] == []
    assert rep["verdict"] == "conditional"  # pcb.review absent -> recorded as skipped
    # A schematic netlist overrides the board pads for D1 -> now '+' on GND without shunt.
    rep2 = run_assertions(
        _board(),
        review=None,
        intent={"ground_nets": ["GND"], "polarity": [{"ref": "D2", "plus_pin": "2"}]},
        netlist={"D2": {"1": "3V3", "2": "GND"}},
    )
    assert _codes(rep2) == ["I001"]
    assert rep2["summary"]["netlist_source"] == "board+netlist"


def test_intent_from_design_pins_without_board() -> None:
    design = {
        "powers": {"VCC": "up", "GND": "down"},
        "parts": [
            {"id": "C1", "pins": {"1": "VCC", "2": "GND"}},
            {"id": "LED1", "pins": ["1:GND", "2:VCC"], "polarity": {"1": "+", "2": "-"}},
        ],
        "expect": {"decoupling": True},
    }
    _, intent, _ = normalize_design_json(design)
    rep = run_assertions(None, review=None, intent=intent)
    assert _codes(rep) == ["I001"]
    assert rep["summary"]["netlist_source"] == "design"


def test_strict_promotes_warnings() -> None:
    intent = {"powers": {"GND": "down"}, "pairs": [["USB_DP", "USB_DM"]]}
    loose = run_assertions(_board(), review=None, intent=intent)
    strict = run_assertions(_board(), review=None, intent=intent, strict=True)
    assert loose["verdict"] == "conditional" and exit_code(loose) == 0
    assert strict["verdict"] == "fail" and exit_code(strict) == 1
    assert strict["findings"][0]["strict_promoted"] is True


def test_report_is_deterministic() -> None:
    design = _official_intent_design()
    design["pcb"] = {"review": {"pairMaxSkewMil": 1}}
    review, intent, _ = normalize_design_json(design)
    a = run_assertions(_board(), review=review, intent=intent)
    b = run_assertions(_board(), review=review, intent=intent)
    assert a == b


# ---------------------------------------------------------------------------
# Compatibility wrapper and layering
# ---------------------------------------------------------------------------


def test_run_declarative_assertions_wrapper_merges_design_and_yaml() -> None:
    res = run_declarative_assertions(
        _board(),
        design={"pcb": {"review": {"pairMaxSkewMil": 1}}, "expect": {"pairs": [["USB_DP",
                                                                               "USB_DM"]]}},
        placement_review={"length_groups": [{"name": "g", "nets": ["CLK", "DATA1"],
                                             "tolerance_mm": 0.5}]},
        design_intent={"ground_nets": ["GND"]},
    )
    out = res.to_dict()
    assert out["schema"] == gate_schema("assertions")
    assert "R102" in {f.code for f in res.findings}
    assert res.passed is False
    assert out["passed"] is False
    assert res.summary["checked"] >= 2


def test_solver_never_imports_adapters() -> None:
    path = (
        Path(__file__).resolve().parents[1]
        / "src" / "eprjphys" / "solvers" / "declarative_assertions.py"
    )
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert "adapters" not in node.module
        elif isinstance(node, ast.Import):
            assert all("adapters" not in a.name for a in node.names)


# ---------------------------------------------------------------------------
# Fail-closed regression tests (I001, I008, non-runnable)
# ---------------------------------------------------------------------------


def test_roles_missing_part_and_floating_pin_emit_i008_fail_closed() -> None:
    board = _board()
    board.pads.append(Pad("U1", "6", "", "TopLayer", 21.5, 15.0, 0.8, 0.8))
    design = {
        "parts": [
            {
                "id": "U_MISSING",
                "roles": {"VDD": "3V3", "GND": "GND"},
                "pinRoles": {"VDD": "1", "GND": "2"},
            },
            {
                "id": "U1",
                "roles": {"VDD": "3V3", "RST": "3V3", "NC_PIN": "GND"},
                "pinRoles": {"VDD": "1", "RST": "6", "NC_PIN": "99"},
            },
        ]
    }
    res_a = run_declarative_assertions(board, design=design)
    res_b = run_declarative_assertions(board, design=design)
    assert res_a.report == res_b.report
    assert res_a.report["ok"] is False
    assert res_a.passed is False
    assert res_a.to_dict()["passed"] is False

    i008 = [f for f in res_a.report["findings"] if f["code"] == "I008"]
    missing_part_findings = [f for f in i008 if f["refdes"] == ["U_MISSING"]]
    assert len(missing_part_findings) == 1
    assert "not found in the netlist" in missing_part_findings[0]["message"]

    u1_findings = [f for f in i008 if f["refdes"] == ["U1"]]
    assert len(u1_findings) == 2
    assert all("unconnected" in f["message"] for f in u1_findings)
    assert any("pin 6" in f["message"] for f in u1_findings)
    assert any("pin 99" in f["message"] for f in u1_findings)


def test_polarity_minus_on_declared_and_inferred_positive_rails_and_dedup() -> None:
    # 1) '-' on declared 'up' positive rail with '+' on non-ground net.
    design_declared = {
        "powers": {"3V3": "up", "GND": "down"},
        "parts": [
            {"id": "C_REV", "pins": {"1": "SIG_NODE", "2": "3V3"}, "polarity": {"1": "+", "2": "-"}},
            {"id": "D_SHUNT", "pins": {"1": "GND", "2": "3V3"}, "polarity": {"1": "+", "2": "-"},
             "role": "shunt"},
        ],
    }
    res_decl = run_declarative_assertions(None, design=design_declared)
    assert res_decl.passed is False
    assert res_decl.report["ok"] is False
    i001_decl = [f for f in res_decl.report["findings"] if f["code"] == "I001"]
    assert len(i001_decl) == 1
    assert i001_decl[0]["refdes"] == ["C_REV"]
    assert i001_decl[0]["nets"] == ["3V3"]

    # 2) '-' on inferred positive rail (no 'powers' declared) — both naming rule and NetInfo.is_power.
    board = _board()
    board.nets["CUSTOM_POS_RAIL"] = NetInfo("CUSTOM_POS_RAIL", is_power=True)
    board.pads.extend([
        Pad("C2", "1", "SIG_A", "TopLayer", 10.0, 10.0, 0.8, 0.8),
        Pad("C2", "2", "3V3", "TopLayer", 11.0, 10.0, 0.8, 0.8),
        Pad("C3", "1", "SIG_B", "TopLayer", 12.0, 10.0, 0.8, 0.8),
        Pad("C3", "2", "CUSTOM_POS_RAIL", "TopLayer", 13.0, 10.0, 0.8, 0.8),
    ])
    design_inferred = {
        "parts": [
            {"id": "C2", "polarity": {"1": "+", "2": "-"}},
            {"id": "C3", "polarity": {"1": "+", "2": "-"}},
            # D2 has both pin 1 ('+') on GND and pin 2 ('-') on 3V3 -> single deduplicated I001.
            {"id": "D2", "polarity": {"1": "+", "2": "-"}},
        ]
    }
    res_inf = run_declarative_assertions(board, design=design_inferred)
    assert res_inf.passed is False
    i001_inf = [f for f in res_inf.report["findings"] if f["code"] == "I001"]
    assert [f["refdes"] for f in i001_inf] == [["C2"], ["C3"], ["D2"]]
    d2_finding = next(f for f in i001_inf if f["refdes"] == ["D2"])
    assert "GND" in d2_finding["nets"] and "3V3" in d2_finding["nets"]


def test_polarity_inferred_positive_rails_excludes_negative_ground_and_control_signals() -> None:
    board = _board()
    safe_minus_nets = (
        "-5V",
        "-12V",
        "VEE",
        "AVEE",
        "VSS",
        "AVSS",
        "N12V",
        "NEG_5V",
        "BAT-",
        "GND",
        "AGND",
        "3V3_EN",
        "5V_PGOOD",
        "VDD_FB",
        "VBUS_DET",
        "5V_SW",
    )
    parts: list[dict[str, Any]] = []
    for idx, net in enumerate(safe_minus_nets, start=1):
        ref = f"C{idx + 10}"
        board.nets[net] = NetInfo(net, is_power=(net == "VEE"), is_ground=(net in {"GND", "AGND"}))
        board.pads.extend([
            Pad(ref, "1", "SIG_POS", "TopLayer", 1.0 * idx, 1.0, 0.8, 0.8),
            Pad(ref, "2", net, "TopLayer", 1.0 * idx, 2.0, 0.8, 0.8),
        ])
        parts.append({"id": ref, "polarity": {"1": "+", "2": "-"}})

    res = run_declarative_assertions(board, design={"parts": parts})
    assert [f for f in res.report["findings"] if f["code"] == "I001"] == []
    assert res.passed is True


def test_not_runnable_declarative_assertions_result_is_fail_closed() -> None:
    res = run_declarative_assertions(board=None, design={})
    assert res.report["runnable"] is False
    assert res.report["ok"] is False
    assert res.passed is False
    out = res.to_dict()
    assert out["runnable"] is False
    assert out["ok"] is False
    assert out["passed"] is False
    assert exit_code(out) == 2


def test_rule_catalog_i001_and_i008_reflect_fail_closed_semantics() -> None:
    from eprjphys.report.rule_catalog import get_rule

    i001 = get_rule("I001")
    assert i001 is not None
    assert "正极" in i001.limit_text and "负极" in i001.limit_text
    assert "正电源" in i001.limit_text or "正电源" in i001.why

    i008 = get_rule("I008")
    assert i008 is not None
    assert "缺失" in i008.name and "悬空" in i008.name
    assert "网表" in i008.why and "悬空" in i008.why
