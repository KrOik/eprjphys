"""Schematic/PCB identity must be proved, even when network labels look similar."""

from __future__ import annotations

import base64
import hashlib
import json
import zipfile

import pytest

from eprjphys.adapters.jlc_eprj3 import load_jlc_board, lookup_loaded_board_id
from eprjphys.adapters.jlc_schematic import (
    extract_project_pinout,
    extract_schematic_layout_snapshot,
    extract_schematic_snapshot_from_host_payload,
)
from eprjphys.core.ir import BoardGeometry, Pad
from eprjphys.core.schematic_ir import SchematicLayoutSnapshot, SheetPinTip
from eprjphys.solvers.electrical_audit import run_erc, run_netcheck
from eprjphys.vcs.ci_runner import run_ci_pipeline


def _row(kind, uid="", **body):
    return json.dumps(dict(type=kind, id=uid)) + "||" + json.dumps(body) + "|\n"


def _doc(kind, uid):
    return _row("DOCHEAD", docType=kind, uuid=uid)


def _archive(tmp_path, rows):
    path = tmp_path / "identity.epro2"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("identity.epru", "".join(rows))
    return path


def _pin(ref, net, page="A", number="1"):
    return SheetPinTip(ref, number, 0, 0, net=net, page_name=page)


def _pad(ref, net, number="1", **fields):
    return Pad(ref, number, net, "Top", 0, 0, 1, 1, **fields)


@pytest.mark.parametrize("name", ["$19N5188", "$R1_1", "$U1_A2"])
def test_multi_sheet_auto_rename_uses_all_endpoints_and_physical_unit_numbers(name):
    net = "NET_AUTO_R1_1"
    sch = SchematicLayoutSnapshot(pins=[_pin("R1", net), _pin("U1B", net, "B", "A2")])
    pcb = BoardGeometry(
        "test",
        pads=[
            _pad("R1", name),
            _pad("U1", name, "A2"),
            _pad("U1", name, "A2"),  # repeated land assignment
            _pad("U1", name, "v12", is_footprint_via=True, drill_mm=0.3),
            _pad("M1", "", drill_mm=3.2, plated=False),
        ],
    )
    result = run_netcheck(sch, pcb)
    assert result.findings == []
    assert result.stats["auto_rename_pin_count"] == 2
    assert result.stats["auto_rename_net_count"] == 1
    assert result.stats["non_pin_count"] == 2
    assert not any(f.code == "E006" for f in run_erc(sch, pcb_board=pcb).findings)


@pytest.mark.parametrize(
    ("schematic", "pcb"),
    [
        ("NET_AUTO_R1_1", {"R1": "$1N1", "R2": "$1N2"}),  # split
        ("NET_AUTO_R1_1", {"R1": "$1N1", "R2": "$1N1", "R3": "$1N1"}),  # merge
        ("NET_AUTO_R1_1", {"R1": "$1N1"}),  # missing endpoint
        ("NET_AUTO_R1_1", {"R1": "$R3_1", "R2": "$R3_1"}),  # unrelated anchor
        ("NET_AUTO_R1_1", {"R1": "VCC", "R2": "VCC"}),  # named supply
        ("NET_AUTO_R9_1", {"R1": "$1N1", "R2": "$1N1"}),  # bad schematic anchor
        ("SIG", {"R1": "$1N1", "R2": "$1N1"}),
        ("SIG", {"R1": "sig", "R2": "sig"}),  # no native registration or copper
        ("GND", {"R1": "AGND", "R2": "AGND"}),
    ],
)
def test_unverified_names_still_block_s6_and_erc(schematic, pcb):
    sch = {"R1": {"1": schematic}, "R2": {"1": schematic}}
    board = {r: {"1": n} for r, n in pcb.items()}
    result = run_netcheck(sch, pcb_netlist=board)
    assert not result.stats["match"] and result.stats["auto_rename_pin_count"] == 0
    assert any(f.code == "NET_MISMATCH" for f in result.findings)
    assert any(f.code == "E006" for f in run_erc(sch, pcb_netlist=board).findings)


def test_host_pin_numbers_and_conflicting_cross_page_records_are_preserved():
    snapshot, _ = extract_schematic_snapshot_from_host_payload(
        {
            "components": [
                {
                    "props": {"Designator": "U1.1", "Page": "First"},
                    "pinInfoMap": {
                        "e810": {"pinNumber": "A1", "net": "GND"},
                        "e820": {"number": 0, "net": "EP"},
                        "3": "NC",
                    },
                },
                {
                    "props": {"Designator": "U1.2", "Page": "Second"},
                    "pins": [{"number": "A1", "net": "VDD"}],
                },
            ],
        }
    )
    assert {p.pin_number for p in snapshot.pins} == {"A1", "0", "3"}
    result = run_netcheck(snapshot, pcb_netlist={"U1": {"A1": "VDD", "0": "EP", "3": ""}})
    assert [f.code for f in result.findings] == ["NET_MISMATCH"]
    assert result.findings[0].metrics["pin"] == "U1.A1"
    assert "GND" in result.findings[0].message and "VDD" in result.findings[0].message
    text = "PROTEL NETLIST 2.0\n(\nVDD\nU1-A1\n)\n(\nGND\nU1-A1\n)\n"
    protel, _ = extract_schematic_snapshot_from_host_payload({"netlist_text": text})
    assert run_netcheck(protel, pcb_netlist={"U1": {"A1": "GND"}}).error_count == 1


def test_nc_on_another_unit_does_not_hide_a_live_terminal():
    sch = SchematicLayoutSnapshot(
        pins=[
            _pin("U1A", "VDD", number="A1"),
            SheetPinTip("U1B", "A1", 0, 0, page_name="B", no_connect=True),
        ]
    )
    result = run_netcheck(sch, pcb_netlist={"U1": {"A1": "VDD"}})
    assert [f.code for f in result.findings] == ["NET_MISMATCH"]
    assert "conflicting" in result.findings[0].message


def test_alias_chain_crosses_pages_only_for_explicit_shorts():
    rows = [
        _doc("SYMBOL", "short"),
        _row("META", "m", title="Short-Symbol", docType=22),
        _row("PIN", "a", number="1", x=0),
        _row("PIN", "b", number="2", x=20),
        _doc("SYMBOL", "test"),
        _row("PIN", "p", number="1"),
    ]
    for i, (left, right) in enumerate((("A", "B"), ("B", "C"))):
        rows += [
            _doc("SCH_PAGE", f"bridge{i}"),
            _row("META", "m", schematic="s", title=f"bridge{i}"),
            _row("COMPONENT", "sw", symbol="short"),
            _row("WIRE", "l", dots=[-10, 0, 0, 0], net=left),
            _row("WIRE", "r", dots=[20, 0, 30, 0], net=right),
        ]
    for i, label in enumerate(("A", "B", "C")):
        rows += [
            _doc("SCH_PAGE", f"part{i}"),
            _row("META", "m", schematic="s", title=f"part{i}"),
            _row("COMPONENT", "p", symbol="test", designator=f"T{i}"),
            _row("NET_LABEL", "label", text=label, x=0, y=0),
        ]
    raw = "".join(rows).encode()
    layout = extract_schematic_layout_snapshot(raw)
    assert layout.net_aliases == {"B": "A", "C": "A"}
    assert {p.net for p in layout.pins} == {"A"}
    assert {p.net for p in extract_project_pinout(raw).iter_pins()} == {"A"}
    assert {label.text for label in layout.labels} == {"A", "B", "C"}
    assert {label.net for label in layout.labels} == {"A"}
    pcb = {f"T{i}": {"1": "C"} for i in range(3)}
    assert run_netcheck(layout, pcb_netlist=pcb).passed
    pcb["T2"]["1"] = "A"
    assert run_netcheck(layout, pcb_netlist=pcb).error_count == 2  # split on PCB


def test_device_global_label_and_local_override_take_priority_over_library_title():
    rows = [
        _doc("SYMBOL", "flag"),
        _row("META", "m", title="Ground-GND", docType=18),
        _row("PIN", "p", number="1"),
        _doc("SYMBOL", "test"),
        _row("PIN", "p", number="1"),
        _doc("SCH_PAGE", "p"),
        _row("COMPONENT", "mark1", symbol="flag", device="d"),
        _row("COMPONENT", "mark2", symbol="flag", device="d", x=100),
        _row("ATTR", "a", parentId="mark2", key="Global Net Name", value="AGND"),
        _row("COMPONENT", "one", symbol="test", designator="T1"),
        _row("COMPONENT", "two", symbol="test", designator="T2", x=100),
        _doc("DEVICE", "d"),
        _row("META", "m", attributes={"Global Net Name": "GND", "Symbol": "flag"}),
    ]
    layout = extract_schematic_layout_snapshot("".join(rows).encode())
    assert layout.netlist() == {"T1": {"1": "GND"}, "T2": {"1": "AGND"}}


def test_shared_symbol_origin_precedes_rotation_and_mirror_for_each_part():
    raw = "".join(
        [
            _doc("SYMBOL", "chip"),
            _row("PART", "chip.1", BBOX=[-30, -550, -10, -570]),
            _row("PART", "chip.2", BBOX=[-30, -550, -10, -570]),
            _row("PIN", "one", partId="chip.1", number="A1", x=0, y=570),
            _row("PIN", "two", partId="chip.2", number="B2", x=0, y=570),
            _row("CANVAS", "canvas", originX=-20, originY=560),
            _doc("SCH_PAGE", "first"),
            _row("COMPONENT", "a", partId="chip.1", designator="U1", x=100, y=200),
            _row("WIRE", "w", dots=[120, 210, 130, 210], net="A"),
            _doc("SCH_PAGE", "second"),
            _row(
                "COMPONENT",
                "b",
                partId="chip.2",
                designator="U1",
                x=100,
                y=200,
                rotation=90,
                isMirror=True,
            ),
            _row("WIRE", "w", dots=[90, 180, 80, 180], net="B"),
        ]
    ).encode()
    layout = extract_schematic_layout_snapshot(raw)
    assert layout.netlist() == {"U1": {"A1": "A", "B2": "B"}}
    assert {p.net for p in extract_project_pinout(raw).iter_pins()} == {"A", "B"}
    assert layout.symbols[1].bbox_sheet == pytest.approx((90, 180, 110, 210))


@pytest.mark.parametrize("split", [False, True])
def test_ci_reports_proof_and_rejects_split_pcb_automatic_net(tmp_path, split):
    rows = [
        _doc("SYMBOL", "part"),
        _row("PIN", "p", number="1"),
        _doc("SCH_PAGE", "sheet"),
        _row("COMPONENT", "a", symbol="part", designator="R1", x=10),
        _row("COMPONENT", "b", symbol="part", designator="R2", x=40),
        _row("WIRE", "w", dots=[10, 0, 40, 0]),
        _doc("PCB", "board"),
        _row("COMPONENT", "R1", x=0, y=0),
        _row("COMPONENT", "R2", x=10, y=0),
        _row("PAD_NET", '["PAD_NET","R1","1","p"]', padNet="$1N1"),
        _row("PAD_NET", '["PAD_NET","R2","1","p"]', padNet="$1N2" if split else "$1N1"),
    ]
    out = run_ci_pipeline(_archive(tmp_path, rows), target="pr-fast")
    stage = next(s for s in out["stages"] if s["id"] == "S6:netcheck")
    assert stage["status"] == ("fail" if split else "pass")
    assert stage["metrics"]["schematic_pins_count"] == 2
    assert stage["metrics"]["electrical_netcheck_errors"] == (2 if split else 0)
    if split:
        assert "auto_rename_net_count" not in stage["metrics"]
        assert [f["rule_id"] for f in out["findings"]] == ["NET_MISMATCH"] * 2
    else:
        assert stage["metrics"]["auto_rename_net_count"] == 1
        assert stage["metrics"]["auto_rename_pin_count"] == 2
        assert "完整端点集合一致" in stage["note"]


def test_matching_title_and_pin_count_do_not_mix_board_revisions(tmp_path):
    rows = [_doc("SYMBOL", "test"), _row("PIN", "p", number="1")]
    for label in ("A", "B"):
        rows += [
            _doc("SCH", f"s{label}"),
            _row("META", "m", board=label),
            _doc("SCH_PAGE", f"page{label}"),
            _row("META", "m", schematic=f"s{label}", title="P1"),
            _row("COMPONENT", "p", symbol="test", designator="T1"),
            _row("WIRE", "w", dots=[0, 0, 30, 0], net=label),
            _doc("PCB", f"pcb{label}"),
            _row("META", "m", board=label, title="board"),
            _row("COMPONENT", "T1", x=0, y=0),
            _row("PAD_NET", '["PAD_NET","T1","1","p"]', padNet=label),
        ]
    path = _archive(tmp_path, rows)
    boards = [load_jlc_board(path, pcb_ordinal=i) for i in (1, 2)]
    assert [lookup_loaded_board_id(path, b) for b in boards] == ["A", "B"]
    assert extract_schematic_layout_snapshot(path).netlist() == {"T1": {"1": "A"}}
    for owner, board in zip(("A", "B"), boards, strict=True):
        layout = extract_schematic_layout_snapshot(path, schematic_board=owner)
        assert layout.pages == ["P1"]
        assert layout.netlist() == {"T1": {"1": owner}}
        assert run_netcheck(layout, board).passed
    # S0 can reuse a board selected by ordinal in the inspector. Comparing it
    # with the archive's default sheet would fail for the second revision.
    raw = path.read_bytes()
    inspected = hashlib.sha256(raw).hexdigest(), boards[1]
    for host in (None, {"archive_base64": base64.b64encode(raw).decode()}):
        report = run_ci_pipeline(path, host_schematic=host, _inspected_board=inspected)
        stage = next(s for s in report["stages"] if s["id"] == "S6:netcheck")
        assert stage["status"] == "pass"
        assert stage["metrics"]["schematic_pins_count"] == 1


@pytest.mark.parametrize("old_first", [True, False])
def test_current_footprint_id_beats_retired_number_fallback_in_either_order(tmp_path, old_first):
    old = _row("PAD_NET", '["PAD_NET","c","1","old"]', padNet="STALE")
    new = _row("PAD_NET", '["PAD_NET","c","1","current"]', padNet="LIVE")
    rows = [
        _doc("FOOTPRINT", "fp"),
        _row("PAD", "current", num="1", centerX=20, centerY=10),
        _row("PAD", "second", num="2", centerX=-20, centerY=10),
        _doc("PCB", "board"),
        _row("COMPONENT", "c", attrs={"Footprint": "fp", "Designator": "C1"}),
        *([old, new] if old_first else [new, old]),
        _row("PAD_NET", '["PAD_NET","c","2","old2"]', padNet="GND"),
    ]
    board = load_jlc_board(_archive(tmp_path, rows))
    assert {(p.pin, p.net) for p in board.pads} == {("1", "LIVE"), ("2", "GND")}
    assert len(board.pads) == 2 and board.superseded_pad_net_count == 1
    assert "STALE" not in board.nets
    assert run_netcheck({"C1": {"1": "LIVE", "2": "GND"}}, board).passed


def test_distinct_physical_pad_ids_with_same_number_keep_their_conflicting_nets(tmp_path):
    rows = [
        _doc("FOOTPRINT", "fp"),
        _row("PAD", "a", num="1", centerX=20, centerY=10),
        _row("PAD", "b", num="1", centerX=-20, centerY=10),
        _doc("PCB", "board"),
        _row("COMPONENT", "u", attrs={"Footprint": "fp", "Designator": "U1"}),
        _row("PAD_NET", '["PAD_NET","u","1","a"]', padNet="A"),
        _row("PAD_NET", '["PAD_NET","u","1","b"]', padNet="B"),
    ]
    board = load_jlc_board(_archive(tmp_path, rows))
    assert len(board.pads) == 2 and not board.superseded_pad_net_count
    for label in ("A", "B", "A / B"):
        result = run_netcheck({"U1": {"1": label}}, board)
        assert [f.code for f in result.findings] == ["NET_MISMATCH"]
        assert "conflicting" in result.findings[0].message


def test_deleted_current_pad_assignment_cannot_supersede_a_live_fallback(tmp_path):
    current = '["PAD_NET","c","1","current"]'
    rows = [
        _doc("FOOTPRINT", "fp"),
        _row("PAD", "current", num="1", centerX=20, centerY=10),
        _doc("PCB", "board"),
        _row("COMPONENT", "c", attrs={"Footprint": "fp", "Designator": "C1"}),
        _row("PAD_NET", '["PAD_NET","c","1","old"]', padNet="LIVE"),
        _row("PAD_NET", current, padNet="DELETED"),
        json.dumps({"type": "PAD_NET", "id": current}) + "|||\n",
    ]
    board = load_jlc_board(_archive(tmp_path, rows))
    assert [(p.pin, p.net) for p in board.pads] == [("1", "LIVE")]
    assert board.superseded_pad_net_count == 0


@pytest.mark.parametrize("veto", ["", "both_registered", "own_copper", "wrong_side", "partial"])
def test_board_alias_requires_unique_native_net_and_same_layer_copper_at_every_pad(tmp_path, veto):
    rows = [
        _doc("FOOTPRINT", "fp"),
        _row("PAD", "a", layerId=1, num="1", centerX=0, centerY=0),
        _row("PAD", "b", layerId=1, num="2", centerX=100, centerY=0),
        _doc("PCB", "board"),
        _row("NET", '["NET","PWR_X"]', netType="power"),
        _row("COMPONENT", "u", attrs={"Footprint": "fp", "Designator": "U1"}),
        _row("PAD_NET", '["PAD_NET","u","1","a"]', padNet="PWR_x"),
        _row("PAD_NET", '["PAD_NET","u","2","b"]', padNet="PWR_x"),
        _row(
            "LINE",
            "route",
            layerId=2 if veto == "wrong_side" else 1,
            startX=0,
            startY=0,
            endX=50 if veto == "partial" else 100,
            endY=0,
            width=8,
            netName="PWR_X",
        ),
    ]
    if veto == "both_registered":
        rows.append(_row("NET", '["NET","PWR_x"]', netType="power"))
    if veto == "own_copper":
        rows.append(
            _row(
                "LINE",
                "other",
                layerId=1,
                startX=0,
                startY=100,
                endX=100,
                endY=100,
                width=8,
                netName="PWR_x",
            )
        )
    board = load_jlc_board(_archive(tmp_path, rows))
    assert board.net_aliases == ({} if veto else {"PWR_x": "PWR_X"})
    assert {p.net for p in board.pads} == ({"PWR_x"} if veto else {"PWR_X"})
    assert all(q.net == p.net for p in board.pads for q in p.copper_polygons)
    assert run_netcheck({"U1": {"1": "PWR_X", "2": "PWR_X"}}, board).passed == (not veto)
    if not veto:
        assert run_netcheck({"U1": {"1": "PWR_x", "2": "PWR_x"}}, board).passed
        board.pads.append(_pad("R1", "PWR_X"))
        result = run_netcheck({"U1": {"1": "PWR_x", "2": "PWR_x"}}, board)
        assert [f.code for f in result.findings].count("NET_MISMATCH") == 2
