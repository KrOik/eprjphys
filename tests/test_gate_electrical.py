"""Deterministic tests for the ``electrical`` gate (ERC, netcheck, layout lint, audit bundle)."""

from __future__ import annotations

import ast
import json
from pathlib import Path

from eprjphys.core.gate_findings import EXIT_BLOCKING, EXIT_NOT_RUNNABLE, EXIT_OK, exit_code
from eprjphys.core.ir import BoardGeometry, Pad
from eprjphys.core.schematic_ir import (
    SchematicLayoutSnapshot,
    SheetFrameBox,
    SheetLabelBox,
    SheetPinTip,
    SheetSymbolBox,
    SheetTextBox,
    SheetWireSegment,
)
from eprjphys.solvers.electrical_audit import (
    AUDIT_BUNDLE_SCHEMA,
    LINT_RULES,
    build_netlist_audit_bundle,
    run_electrical_audit,
    run_erc,
    run_layout_lint,
    run_netcheck,
)
from helpers.gate_assertions import finding_codes

PAGE = "P1"


def _codes(findings) -> list[str]:
    return sorted(finding_codes(findings))


def _pad(ref: str, pin: str, net: str) -> Pad:
    return Pad(ref, pin, net, "TopLayer", 0.0, 0.0, 1.0, 1.0)


def _board(pads: list[Pad]) -> BoardGeometry:
    return BoardGeometry(name="b", pads=pads)


def _clean_snapshot() -> SchematicLayoutSnapshot:
    """R1 between VCC (flagged) and GND (flagged); wires end on pin tips and flags."""
    return SchematicLayoutSnapshot(
        name="demo",
        pages=[PAGE],
        symbols=[
            SheetSymbolBox("R1", PAGE, 100.0, 100.0, (90.0, 80.0, 110.0, 120.0), value="10k"),
            SheetSymbolBox(
                "VCC", PAGE, 100.0, 40.0, (95.0, 35.0, 105.0, 45.0), is_power_flag=True, value="VCC"
            ),
            SheetSymbolBox(
                "GND",
                PAGE,
                100.0,
                160.0,
                (95.0, 155.0, 105.0, 165.0),
                is_power_flag=True,
                value="GND",
            ),
        ],
        pins=[
            SheetPinTip("R1", "1", 100.0, 70.0, net="VCC", page_name=PAGE),
            SheetPinTip("R1", "2", 100.0, 130.0, net="GND", page_name=PAGE),
        ],
        wires=[
            SheetWireSegment(PAGE, (100.0, 40.0), (100.0, 70.0), net="VCC"),
            SheetWireSegment(PAGE, (100.0, 130.0), (100.0, 160.0), net="GND"),
        ],
        labels=[
            SheetLabelBox(
                PAGE, "VCC", 100.0, 40.0, (95.0, 35.0, 105.0, 45.0), kind="power", net="VCC"
            ),
            SheetLabelBox(
                PAGE, "GND", 100.0, 160.0, (95.0, 155.0, 105.0, 165.0), kind="power", net="GND"
            ),
        ],
        frames=[SheetFrameBox(PAGE, (0.0, 0.0, 1170.0, 825.0), kind="frame")],
    )


def _clean_board() -> BoardGeometry:
    return _board([_pad("R1", "1", "VCC"), _pad("R1", "2", "GND")])


# ---------------------------------------------------------------------------
# Gate report contract
# ---------------------------------------------------------------------------


def test_clean_design_passes_with_full_score() -> None:
    design = {
        "name": "demo",
        "parts": [{"id": "R1", "symbol": "R", "pins": {"1": "VCC", "2": "GND"}}],
        "powers": {"VCC": "up", "GND": "down"},
    }
    rep = run_electrical_audit(_clean_snapshot(), _clean_board(), design=design)
    assert rep["schema"] == "eprjphys-gate-electrical/1"
    assert rep["gate"] == "electrical"
    assert rep["verdict"] == "pass", rep["findings"]
    assert rep["ok"] is True and rep["runnable"] is True
    assert rep["summary"]["score"] == 100
    assert rep["netcheck"]["match"] is True
    assert rep["bundle"]["schema"] == AUDIT_BUNDLE_SCHEMA
    assert rep["bundle"]["mechanical"]["ok"] is True
    assert exit_code(rep, min_score=90) == EXIT_OK
    # helpers for older call sites
    assert rep.passed and rep.error_count == 0 and rep.audit_bundle is rep["bundle"]
    assert rep.to_dict()["audit_bundle"]["schema"] == AUDIT_BUNDLE_SCHEMA


def test_not_runnable_without_schematic() -> None:
    rep = run_electrical_audit(None, _clean_board())
    assert rep["runnable"] is False
    assert exit_code(rep) == EXIT_NOT_RUNNABLE


def test_report_is_deterministic_and_json_serialisable() -> None:
    a = run_electrical_audit(_clean_snapshot(), _clean_board())
    b = run_electrical_audit(_clean_snapshot(), _clean_board())
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


# ---------------------------------------------------------------------------
# ERC
# ---------------------------------------------------------------------------


def test_erc_e001_e002_e007_w001_w002_w003() -> None:
    netlist = {
        "U1": {
            "1": "VCC",
            "2": "GND",
            "3": "",
            "4": "LONELY",
            "5": "N$1",
            "6": "N$1",
            "7": "X",
            "8": "X",
        },
        "R1": {"1": "N$1", "2": "SIG"},
        "R2": {"1": "SIG", "2": "GND"},
        "R3": {"1": "LOOP", "2": "LOOP"},
    }
    design = {"parts": [{"id": "R3", "symbol": "R", "pins": {"1": "LOOP", "2": "LOOP"}}]}
    erc = run_erc(netlist, design=design)
    codes = {f.code for f in erc.findings}
    for code in ("E001", "E002", "E007", "W001", "W002", "W003"):
        assert code in codes, (code, _codes(erc.findings))
    e001 = next(f for f in erc.findings if f.code == "E001")
    assert e001.refdes == ("U1",) and e001.metrics["pin"] == "3"
    e002 = [f for f in erc.findings if f.code == "E002"]
    # VCC reaches one pin without a power flag; the reference rule does not exempt rails
    assert sorted(f.nets for f in e002) == [("LONELY",), ("VCC",)]
    # W003 skipped for U1 (>= 6 pins) and only fired for R3
    assert [f.refdes for f in erc.findings if f.code == "W003"] == [("R3",)]
    assert erc.passed is False


def test_erc_nc_pin_and_cross_sheet_net_are_exempt() -> None:
    snap = SchematicLayoutSnapshot(
        pages=["A", "B"],
        pins=[
            SheetPinTip("U1", "1", 0, 0, net="BUS", page_name="A"),
            SheetPinTip("U2", "1", 0, 0, net="BUS", page_name="B"),
            SheetPinTip("U1", "2", 0, 0, no_connect=True, page_name="A"),
            SheetPinTip("U1", "3", 0, 0, net="NC", page_name="A"),
        ],
    )
    erc = run_erc(snap)
    assert "E001" not in _codes(erc.findings)
    assert "E002" not in _codes(erc.findings)


def test_erc_e003_and_e008_need_design() -> None:
    netlist = {
        "U1": {"1": "OUT", "2": "GND"},
        "U2": {"1": "OUT", "2": "GND"},
        "R1": {"1": "EXTRA", "2": "GND"},
    }
    design = {
        "parts": [
            {
                "id": "U1",
                "symbol": {"pins": ["1:Y:O", "2:GND:W"]},
                "pins": {"1": "OUT", "2": "GND"},
            },
            {
                "id": "U2",
                "symbol": {"pins": ["1:Y:O", "2:GND:W"]},
                "pins": {"1": "OUT", "2": "GND"},
            },
            {"id": "R1", "symbol": "R", "pins": {"1": "WANT", "2": "GND"}},
        ]
    }
    plain = run_erc(netlist)
    assert not {"E003", "E008"} & set(_codes(plain.findings))
    erc = run_erc(netlist, design=design)
    e003 = sorted(f.message for f in erc.findings if f.code == "E003")
    assert any("'WANT' is missing" in m for m in e003)
    assert any("'EXTRA' is not in the design" in m for m in e003)
    e008 = [f for f in erc.findings if f.code == "E008"]
    assert len(e008) == 1 and e008[0].refdes == ("U1", "U2")


def test_erc_e004_duplicate_designator_but_not_multi_unit() -> None:
    dup = SchematicLayoutSnapshot(
        pages=[PAGE],
        symbols=[
            SheetSymbolBox("R5", PAGE, 0, 0, (0, 0, 10, 10)),
            SheetSymbolBox("R5", PAGE, 50, 0, (50, 0, 60, 10)),
        ],
        pins=[
            SheetPinTip("R5", "1", 0, 0, net="A", page_name=PAGE),
            SheetPinTip("R5", "1", 50, 0, net="A", page_name=PAGE),
        ],
    )
    assert "E004" in _codes(run_erc(dup).findings)
    units = SchematicLayoutSnapshot(
        pages=[PAGE],
        symbols=[
            SheetSymbolBox("U3", PAGE, 0, 0, (0, 0, 10, 10)),
            SheetSymbolBox("U3", PAGE, 50, 0, (50, 0, 60, 10)),
        ],
        pins=[
            SheetPinTip("U3", "1", 0, 0, net="A", page_name=PAGE),
            SheetPinTip("U3", "2", 50, 0, net="A", page_name=PAGE),
        ],
    )
    assert "E004" not in _codes(run_erc(units).findings)


def test_erc_e005_e006_against_pcb() -> None:
    netlist = {"R1": {"1": "A", "2": "B"}, "R2": {"1": "A", "2": "B"}, "R9": {"1": "A", "2": "B"}}
    board = _board(
        [_pad("R1", "1", "A"), _pad("R1", "2", "C"), _pad("R2", "1", "A"), _pad("R2", "2", "")]
    )
    erc = run_erc(netlist, pcb_board=board)
    e006 = sorted(f.metrics["pin"] for f in erc.findings if f.code == "E006")
    assert e006 == ["R1.2", "R2.2"]
    assert [f.refdes for f in erc.findings if f.code == "E005"] == [("R9",)]
    assert not {"E005", "E006"} & set(
        _codes(run_erc(netlist, pcb_board=board, check_pcb=False).findings)
    )


# ---------------------------------------------------------------------------
# Netcheck
# ---------------------------------------------------------------------------


def test_netcheck_all_codes() -> None:
    netlist = {
        "R1": {"1": "A", "2": "B"},  # R1.2 mismatch
        "R2": {"1": "A", "2": "B"},  # R2.2 pad without net -> PAD_NET
        "R3": {"1": "A", "2": "B", "3": "B"},  # R3.3: footprint exists, pad missing -> PAD_NET
        "R4": {"1": "A"},  # no footprint at all -> NO_PAD + NO_FOOTPRINT
        "U1": {"1": "", "2": "A"},  # floating pin
    }
    pcb = {
        "R1": {"1": "A", "2": "C"},
        "R2": {"1": "A", "2": ""},
        "R3": {"1": "A", "2": "B", "4": "B"},  # pad 4 extra
        "U1": {"1": "", "2": "A"},  # U1.1 pad without net -> PAD_NO_NET
        "X1": {"1": "A"},  # no symbol
    }
    nc = run_netcheck(netlist, pcb_netlist=pcb)
    codes = set(_codes(nc.findings))
    assert codes == {
        "PAD_NET",
        "NET_MISMATCH",
        "NO_PAD",
        "EXTRA_PAD",
        "NO_FOOTPRINT",
        "NO_SYMBOL",
        "PAD_NO_NET",
        "PIN_FLOATING",
    }
    by = {f.code: f for f in nc.findings}
    assert by["NET_MISMATCH"].metrics["pin"] == "R1.2"
    assert by["NET_MISMATCH"].nets == ("B", "C")
    assert by["NO_PAD"].metrics["pin"] == "R4.1"
    pad_net = sorted(f.metrics["pin"] for f in nc.findings if f.code == "PAD_NET")
    assert pad_net == ["R2.2", "R3.3"]
    extra = sorted(f.metrics["pin"] for f in nc.findings if f.code == "EXTRA_PAD")
    assert extra == ["R3.4", "X1.1"]
    assert by["PAD_NO_NET"].metrics["count"] == 2  # R2.2 and U1.1
    assert all(f.severity == "error" for f in nc.findings)
    assert nc.stats["match"] is False


def test_netcheck_multi_unit_folds_to_base_and_nc_exempt() -> None:
    netlist = {"U1A": {"1": "IN", "2": "NC"}, "U1B": {"3": "IN"}, "R1": {"1": "IN", "2": "IN"}}
    design = {
        "parts": [
            {
                "id": "U1",
                "units": [
                    {"id": "A", "pins": {"1": "IN", "2": "NC"}},
                    {"id": "B", "pins": {"3": "IN"}},
                ],
            },
            {"id": "R1", "symbol": "R", "pins": {"1": "IN", "2": "IN"}, "bridge": "ok"},
        ]
    }
    # NC pin carried as unnamed net on the PCB side is not PAD_NO_NET
    netlist["U1A"] = {"1": "IN"}
    pcb = {"U1": {"1": "IN", "2": "", "3": "IN"}, "R1": {"1": "IN", "2": "IN"}}
    nc = run_netcheck(netlist, pcb_netlist=pcb, design=design)
    assert nc.findings == [], [f.to_dict() for f in nc.findings]
    # suffix stripping works even without design
    nc2 = run_netcheck(
        {"U1A": {"1": "IN"}, "U1B": {"3": "IN"}}, pcb_netlist={"U1": {"1": "IN", "3": "IN"}}
    )
    assert nc2.findings == []


def test_netcheck_uses_board_pads_and_ignores_unassigned_names() -> None:
    board = _board([_pad("R1", "1", "VCC"), _pad("R1", "1", "VCC"), _pad("R1", "2", "No Net")])
    nc = run_netcheck({"R1": {"1": "VCC", "2": "GND"}}, board)
    assert _codes(nc.findings) == ["PAD_NET", "PAD_NO_NET"]


# ---------------------------------------------------------------------------
# Layout lint
# ---------------------------------------------------------------------------


def test_lint_clean_scores_100() -> None:
    lint = run_layout_lint(_clean_snapshot())
    assert lint.findings == [] and lint.score == 100


def test_lint_all_rules_and_score() -> None:
    snap = SchematicLayoutSnapshot(
        pages=[PAGE],
        symbols=[
            # U1/U2 overlap (L001); U2 off grid (L008); U3 outside frame (L007)
            SheetSymbolBox("U1", PAGE, 100, 100, (80, 80, 140, 140)),
            SheetSymbolBox("U2", PAGE, 125, 125, (120, 120, 180, 180)),
            SheetSymbolBox("U3", PAGE, 1200, 100, (1180, 80, 1220, 120)),
        ],
        pins=[SheetPinTip("U1", "1", 80, 100, net="A", page_name=PAGE)],
        wires=[
            SheetWireSegment(PAGE, (20, 110), (200, 110), net="A"),  # crosses U1 (L004)
            SheetWireSegment(PAGE, (300, 300), (340, 340), net="B"),  # diagonal (L003) + L010 x2
        ],
        labels=[SheetLabelBox(PAGE, "LBL", 110, 110, (110, 105, 130, 115), net="LBL")],  # L009
        texts=[SheetTextBox(PAGE, "note", (90, 95, 120, 105))],  # L006
        frames=[
            SheetFrameBox(PAGE, (0, 0, 1170, 825), kind="frame"),
            SheetFrameBox(PAGE, (50, 50, 200, 200), kind="block"),  # L002 for U3
            SheetFrameBox(PAGE, (150, 150, 400, 400), kind="block"),  # L005 overlap
        ],
    )
    lint = run_layout_lint(snap)
    codes = set(_codes(lint.findings))
    assert codes == set(LINT_RULES), sorted(codes)
    expected = max(0, 100 - sum(LINT_RULES[f.code][1] for f in lint.findings))
    assert lint.score == expected
    sev = {f.code: f.severity for f in lint.findings}
    assert sev["L001"] == "error" and sev["L010"] == "warning"


def test_lint_wire_t_junction_and_label_end_do_not_dangle() -> None:
    snap = SchematicLayoutSnapshot(
        pages=[PAGE],
        wires=[
            SheetWireSegment(PAGE, (0, 0), (100, 0)),
            SheetWireSegment(PAGE, (50, 0), (50, 50)),  # T onto the first wire
        ],
        labels=[
            SheetLabelBox(PAGE, "A", 0, 0, (0, -5, 10, 5)),
            SheetLabelBox(PAGE, "A", 100, 0, (100, -5, 110, 5)),
            SheetLabelBox(PAGE, "A", 50, 50, (50, 45, 60, 55)),
        ],
    )
    assert run_layout_lint(snap).findings == []


def test_gate_min_score_and_strict() -> None:
    snap = _clean_snapshot()
    snap.symbols.append(SheetSymbolBox("R2", PAGE, 503, 500, (495, 480, 510, 520)))  # L008
    snap.pins.extend(
        [
            SheetPinTip("R2", "1", 503, 480, net="VCC", page_name=PAGE),
            SheetPinTip("R2", "2", 503, 520, net="GND", page_name=PAGE),
        ]
    )
    board = _board([*_clean_board().pads, _pad("R2", "1", "VCC"), _pad("R2", "2", "GND")])
    rep = run_electrical_audit(snap, board, min_score=100)
    assert rep["summary"]["score"] == 99
    assert rep["verdict"] == "conditional"
    assert exit_code(rep) == EXIT_OK
    assert exit_code(rep, min_score=100) == EXIT_BLOCKING
    strict = run_electrical_audit(snap, board, strict=True)
    assert strict["verdict"] == "fail"
    assert all(f["severity"] == "error" for f in strict["findings"])
    assert any(f.get("strict_promoted") for f in strict["findings"])


def test_gate_does_not_double_report_pcb_mismatch() -> None:
    board = _board([_pad("R1", "1", "VCC"), _pad("R1", "2", "VCC")])
    rep = run_electrical_audit(_clean_snapshot(), board, include_bundle=False)
    codes = [f["code"] for f in rep["findings"]]
    assert "NET_MISMATCH" in codes and "E006" not in codes
    assert "bundle" not in rep


# ---------------------------------------------------------------------------
# Audit bundle
# ---------------------------------------------------------------------------


def test_audit_bundle_shape_and_mechanical_diff() -> None:
    netlist = {
        "R1": {"1": "VCC", "2": "OUT"},
        "R2": {"1": "OUT", "2": "GND"},
        "U1": {"1": "", "2": "OUT", "3": "VCC"},
    }
    design = {
        "name": "div",
        "powers": {"VCC": "up"},
        "parts": [
            {"id": "R1", "symbol": "R", "value": "10k", "pins": {"1": "VCC", "2": "OUT"}},
            {"id": "R2", "symbol": "R", "value": "10k", "pins": {"1": "OUT", "2": "GND"}},
            {"id": "U1", "ic": "LM358", "pins": {"1": "NC", "2": "OUT", "3": "VCC", "4": "GND"}},
        ],
    }
    pcb = {
        "R1": {"1": "VCC", "2": "OUT"},
        "R2": {"1": "OUT", "2": "GND"},
        "U1": {"1": "", "2": "OUT", "3": "VCC", "4": "GND"},
    }
    bundle = build_netlist_audit_bundle(netlist, design=design, pcb_netlist=pcb)
    assert bundle["schema"] == "eprj3-netlist-audit/1"
    assert set(bundle) >= {"spec", "built", "mechanical", "rubric", "verdictSchema"}
    assert bundle["spec"]["parts"][2]["symbol"] == "LM358"
    mech = bundle["mechanical"]
    assert mech["specAvailable"] is True
    # U1.4 is in the spec but absent from built -> missing pin + GND diff
    assert mech["missingPins"] == [{"pin": "U1.4", "net": "GND"}]
    assert [n["name"] for n in mech["diff"]["nets"]] == ["GND"]
    assert mech["ok"] is False
    # NC pin reported as unconnected is not an unexpected floating pin
    assert bundle["built"]["unconnected"] == [{"pin": "U1.1", "name": "", "where": "netlist"}]
    suspicion_codes = {s["code"] for s in mech["suspicions"]}
    assert "POWER_FLAG_MISSING" in suspicion_codes
    assert bundle["mechanical"]["netcheck"]["issues"][0]["code"] == "EXTRA_PAD"
    # context-free: no coordinates or paths
    text = json.dumps(bundle)
    assert "x_sheet" not in text and "at_mm" not in text
    assert "NET_DIFF" in bundle["verdictSchema"]["shape"]["findings"][0]["code"]


def test_audit_bundle_detects_pin_on_two_nets_and_shorted_part() -> None:
    snap = SchematicLayoutSnapshot(
        pages=["A", "B"],
        pins=[
            SheetPinTip("R1", "1", 0, 0, net="X", page_name="A"),
            SheetPinTip("R1", "1", 0, 0, net="Y", page_name="B"),
            SheetPinTip("C1", "1", 0, 0, net="Z", page_name="A"),
            SheetPinTip("C1", "2", 0, 0, net="Z", page_name="A"),
        ],
    )
    design = {"parts": [{"id": "C1", "symbol": "C", "pins": {"1": "Z", "2": "Z"}}]}
    bundle = build_netlist_audit_bundle(snap, design=design)
    assert bundle["mechanical"]["pinTwice"]["built"] == [{"pin": "R1.1", "nets": ["X", "Y"]}]
    assert any(s["code"] == "SHORT" for s in bundle["mechanical"]["suspicions"])
    assert bundle["mechanical"]["netcheck"]["match"] is False


def test_audit_bundle_without_design() -> None:
    bundle = build_netlist_audit_bundle(_clean_snapshot(), _clean_board())
    assert bundle["spec"] is None
    assert bundle["mechanical"]["diff"] is None
    assert bundle["mechanical"]["ok"] is True
    assert bundle["built"]["nets"][0] == {
        "name": "GND",
        "pins": ["R1.2"],
        "flags": 1,
        "sheets": [PAGE],
    }


# ---------------------------------------------------------------------------
# Architecture
# ---------------------------------------------------------------------------


def test_solver_imports_core_only() -> None:
    src = Path(__file__).resolve().parents[1] / "src/eprjphys/solvers/electrical_audit.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
        elif isinstance(node, ast.Import):
            mods.update(a.name for a in node.names)
    for mod in mods:
        assert not mod.startswith("eprjphys.") or mod.startswith("eprjphys.core"), mod
    assert not {"trimesh", "PIL", "cv2", "FreeCAD"} & {m.split(".")[0] for m in mods}
