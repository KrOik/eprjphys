"""Cross-gate regressions for JLC geometry and spacing rules."""

import json

import pytest

from eprjphys.adapters.jlc_eprj3 import _parse_board_design_rules, load_jlc_board
from eprjphys.core.ir import BoardDesignRules, BoardGeometry, BoardOutline, Pad, TraceSegment, Via
from eprjphys.solvers.copper_dfm import run_copper_dfm
from eprjphys.solvers.padcheck_2d import run_padcheck


def _board(**kwargs):
    outline = BoardOutline(((0, 0), (20, 0), (20, 20), (0, 20), (0, 0)))
    return BoardGeometry(name="spacing", outline=outline, **kwargs)


def _hits(report, code):
    return [item for item in report["findings"] if item["code"] == code]


@pytest.mark.parametrize("gap", [0.1389, 0.1396, 0.1448])
def test_safe_matrix_track_gap_and_explicit_overrides(gap):
    matrix = [[4.0157]] + [[5.9843] * i for i in range(2, 8)] + [[10] * 8, [12] * 9]
    rules = _parse_board_design_rules(
        {
            '["RULE","SAFE","default"]': {
                "ruleState": "DEFAULT",
                "ruleContext": {"safeSpacing": [{"isOpen": True, "content": matrix}]},
            }
        }
    )
    assert rules.min_clearance_mm == pytest.approx(5.9843 * 0.0254)
    assert rules.track_to_track_mm == pytest.approx(4.0157 * 0.0254)
    board = _board(
        design_rules=rules,
        traces=[
            TraceSegment("A", "Top Layer", (2, 5), (9, 5), 0.1),
            TraceSegment("B", "Top Layer", (2, 5.1 + gap), (9, 5.1 + gap), 0.1),
        ],
    )
    assert not _hits(run_padcheck(board), "TRACK_CLEAR")
    assert not _hits(run_copper_dfm(board), "D001")
    pc = run_padcheck(board, rules={"track_clear_error_mm": 0.1524})
    assert _hits(pc, "TRACK_CLEAR")[0]["severity"] == "error"
    assert _hits(run_copper_dfm(board, rules={"clearance": 6}), "D001")
    board.traces[1] = TraceSegment("B", "Top Layer", (2, 5.19), (9, 5.19), 0.1)
    assert _hits(run_padcheck(board), "TRACK_CLEAR")
    assert _hits(run_copper_dfm(board), "D001")


def test_proxy_does_not_turn_oblong_pad_into_large_round_via():
    board = _board(
        pads=[
            Pad("J1", "1", "A", "Multi-Layer", 5, 5, 3, 1, 0.5),
            Pad("C1", "1", "B", "Top Layer", 5, 6.8, 0.6, 0.6),
        ],
        vias=[Via("A", 5, 5, 0.5, 3, "Top Layer", "Bottom Layer", is_tht_pad=True)],
    )
    pc = run_padcheck(board)
    assert pc["summary"]["holes_checked"] == 1
    assert not _hits(pc, "PAD_VIA")
    dfm = run_copper_dfm(board)
    assert not _hits(dfm, "D001")
    assert not _hits(dfm, "D008")
    board.vias.append(Via("A", 5, 5, 0.5, 3, "Top Layer", "Bottom Layer"))
    assert _hits(run_padcheck(board), "PAD_VIA")
    assert _hits(run_copper_dfm(board), "D001")


@pytest.mark.parametrize("gap", [0.0015, 0.0182, 0.14])
def test_real_via_uses_copper_gap_not_track_pair_rule(gap):
    board = _board(
        design_rules=BoardDesignRules(min_clearance_mm=0.15, track_to_track_mm=0.10),
        pads=[Pad("C14", "1", "GND", "Top Layer", 3, 5, 1, 1)],
        vias=[Via("SIG", 3.8 + gap, 5, 0.3, 0.6, "Top Layer", "Bottom Layer")],
    )
    assert _hits(run_padcheck(board), "PAD_VIA")
    assert _hits(run_copper_dfm(board), "D001")


def test_default_load_does_not_superimpose_pcb_documents(tmp_path):
    path = tmp_path / "two.epru"
    lines = []
    for net in ("A", "B"):
        for head, body in [
            ({"type": "DOCHEAD"}, {"docType": "PCB", "uuid": net}),
            (
                {"type": "LINE", "id": net},
                {
                    "layerId": 1,
                    "netName": net,
                    "width": 6,
                    "startX": 0,
                    "startY": 0,
                    "endX": 10,
                    "endY": 0,
                },
            ),
        ]:
            lines.append(json.dumps(head, separators=(",", ":")) + "||" + json.dumps(body) + "|")
    path.write_text("\n".join(lines), encoding="utf8")
    first = load_jlc_board(path)
    assert [t.net for t in first.traces] == ["A"]
    assert any("first of 2" in w for w in first.parse_warnings)
    assert [t.net for t in load_jlc_board(path, pcb_ordinal=2).traces] == ["B"]
