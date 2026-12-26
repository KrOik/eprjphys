"""JLC parity must keep raw labels and compare complete physical endpoint sets."""

from __future__ import annotations

import json
import zipfile

import pytest

from eprjphys.adapters.jlc_schematic import classify_pcb_net_mismatches, extract_project_pinout
from eprjphys.core.pinout import PinRecord


def _pins(refs: str, name: str) -> list[PinRecord]:
    return [PinRecord(ref, "1", net=name) for ref in refs.split()]


@pytest.mark.parametrize("pcb_name", ["$R1_1", "$1N902"])
def test_auto_rename_preserves_raw_differences_and_independent_review_sample(pcb_name):
    refs = " ".join(f"R{i}" for i in range(1, 55))
    result = classify_pcb_net_mismatches(
        _pins(refs, "NET_AUTO_R1_1") + _pins("U1", "GND"),
        _pins(refs, pcb_name) + _pins("U1", "GNDX"),
    )
    assert result["net_mismatch_count"] == 55
    assert len(result["net_mismatches"]) == 50
    assert result["auto_rename_pin_count"] == 54
    assert result["auto_rename_net_count"] == 1
    assert result["review_pin_count"] == 1
    assert result["review_pins"] == [
        {"designator": "U1", "pin": "1", "schematic_net": "GND", "pcb_net": "GNDX"}
    ]


@pytest.mark.parametrize(
    ("sheet", "pcb"),
    [
        (_pins("R1 R2 R3", "NET_AUTO_R1_1"), _pins("R1 R2", "$1N2")),
        (_pins("R1 R2", "NET_AUTO_R1_1"), _pins("R1 R2 R3", "$1N2")),
        (_pins("R1 R2", "NET_AUTO_R1_1"), _pins("R1 R2 R1", "$1N2")),
        (_pins("R1 R2", "NET_AUTO_R1_1"), _pins("R1", "$1N2") + _pins("R2", "$1N3")),
        (_pins("R1 R2", "NET_AUTO_R1_1"), _pins("R1 R2", "$R3_1")),
        (_pins("R1 R2", "NET_AUTO_R1_1"), _pins("R1 R2", "VCC")),
        (_pins("R1 R2", "SIGNAL"), _pins("R1 R2", "$1N2")),
    ],
)
def test_partial_or_ambiguous_groups_are_not_auto_renames(sheet, pcb):
    result = classify_pcb_net_mismatches(sheet, pcb)
    assert result["auto_rename_pin_count"] == result["auto_rename_net_count"] == 0
    assert result["review_pin_count"] == result["net_mismatch_count"] == 2


def test_cli_mcp_single_pcb_filters_same_named_sheet_without_loading_board_early(
    tmp_path, monkeypatch, capsys
):
    from conftest import McpSyncTestClient, parse_call_tool_dict
    from eprjphys.cli.main import main
    from eprjphys.core.ir import BoardGeometry, Component, Pad
    from eprjphys.mcp import project_cache

    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "client.key"))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    path = tmp_path / "variant.epro2"
    rows = []

    def append(kind, rid, **body):
        head = json.dumps({"type": kind, "id": rid, "ticket": len(rows) + 1})
        rows.append(f"{head}||{json.dumps(body)}|")

    append("DOCHEAD", "", docType="SYMBOL", uuid="s")
    append("PIN", "pin", number="1", x=0, y=0)
    for variant in ("old", "current"):
        append("DOCHEAD", "", docType="SCH", uuid=variant)
        append("META", "m", board=f"board-{variant}")
        append("DOCHEAD", "", docType="SCH_PAGE", uuid=f"p-{variant}")
        append("META", "m", schematic=variant, title="P1")
        append("COMPONENT", "c", symbol="s", designator="R1")
        append("WIRE", "w", dots=[0, 0, 30, 0], net=variant)
    append("DOCHEAD", "", docType="PCB", uuid="pcb")
    append("META", "m", board="board-current", title="pcb")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("test.epru", "\n".join(rows) + "\n")
    direct = extract_project_pinout(path, include_pcb_parity=False)
    assert [pin.net for pin in direct.iter_pins()] == ["current"]

    board = BoardGeometry("pcb", components=[Component("R1", "R", "Top", 0, 0)])
    board.pads.append(Pad("R1", "1", "other", "Top", 0, 0, 1, 1))
    loads = []
    monkeypatch.setattr(project_cache, "load_board", lambda path: loads.append(path) or board)
    project = project_cache.read_project(path)
    assert [pin.net for pin in project.pinout(False).netlist.iter_pins()] == ["current"]
    assert not loads
    assert main(["board", "pinout", str(path), "--view", "pages"]) == 0
    cli = json.loads(capsys.readouterr().out)
    reply = McpSyncTestClient(profile="pcb-probes").call_tool(
        "eprjphys_board_pinout", {"board_path": str(path), "view": "pages"}
    )
    assert not reply.is_error
    mcp = parse_call_tool_dict(reply)
    assert cli["project_digest"] == mcp["project_digest"]
    parity = cli["project_digest"]["pcb_parity"]
    assert parity["review_pin_count"] == parity["net_mismatch_count"] == 1
    assert parity["auto_rename_pin_count"] == parity["auto_rename_net_count"] == 0
    assert len(loads) == 1
