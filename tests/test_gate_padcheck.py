"""Deterministic tests for the ``padcheck`` gate (solvers/padcheck_2d.py)."""

from __future__ import annotations

import json

import pytest

from eprjphys.core.gate_findings import EXIT_BLOCKING, EXIT_OK, exit_code
from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    Component,
    CopperPolygon,
    FootprintGraphic,
    Pad,
    TraceSegment,
    Via,
)
from eprjphys.solvers.padcheck_2d import DEFAULT_PADCHECK_RULES, run_padcheck
from helpers.board_builders import make_board, rect, rotated_rect
from helpers.gate_assertions import finding_code_set, findings_for_code


def _board(**kw) -> BoardGeometry:
    return make_board(name="padcheck_unit", **kw)


def _comp(refdes: str, layer: str = "Top Layer", graphics=()) -> Component:
    return Component(refdes, refdes.lower(), layer, 0.0, 0.0, footprint_graphics=tuple(graphics))


def test_thresholds_match_reference() -> None:
    assert DEFAULT_PADCHECK_RULES["short_error_mm"] == pytest.approx(0.15)
    assert DEFAULT_PADCHECK_RULES["short_warn_mm"] == pytest.approx(0.20)
    assert DEFAULT_PADCHECK_RULES["same_net_gap_warn_mm"] == pytest.approx(0.10)
    assert DEFAULT_PADCHECK_RULES["hole_hole_error_mm"] == pytest.approx(0.30)
    assert DEFAULT_PADCHECK_RULES["hole_pad_error_mm"] == pytest.approx(0.20)
    assert DEFAULT_PADCHECK_RULES["track_clear_error_mm"] == pytest.approx(0.1524)
    assert DEFAULT_PADCHECK_RULES["intra_error_mm"] == pytest.approx(0.0762)
    assert DEFAULT_PADCHECK_RULES["intra_warn_mm"] == pytest.approx(0.127)


def test_empty_board_passes() -> None:
    rep = run_padcheck(_board())
    assert rep["schema"] == "eprjphys-gate-padcheck/1"
    assert rep["gate"] == "padcheck"
    assert rep["ok"] is True
    assert rep["verdict"] == "pass"
    assert rep["findings"] == []
    assert exit_code(rep) == EXIT_OK
    json.dumps(rep)


def test_clean_routed_board_passes_and_is_json_serializable() -> None:
    board = _board(
        pads=[
            Pad("R1", "1", "VCC", "Top Layer", 10.0, 15.0, 1.0, 1.0),
            Pad("R1", "2", "SIG", "Top Layer", 12.0, 15.0, 1.0, 1.0),
            Pad("R2", "1", "SIG", "Top Layer", 16.0, 15.0, 1.0, 1.0),
            Pad("R2", "2", "GND", "Top Layer", 18.0, 15.0, 1.0, 1.0),
        ],
        traces=[TraceSegment("SIG", "Top Layer", (12.0, 15.0), (16.0, 15.0), 0.25)],
    )
    rep = run_padcheck(board)
    assert rep["schema"] == "eprjphys-gate-padcheck/1"
    assert rep["ok"] is True
    assert rep["verdict"] == "pass"
    assert rep["findings"] == []
    assert exit_code(rep) == EXIT_OK
    json.dumps(rep)


def test_same_net_overlap_only_across_components() -> None:
    board = _board(
        pads=[
            Pad("C1", "2", "GND", "Top Layer", 10.0, 10.0, 1.0, 1.0),
            Pad("C2", "1", "GND", "Top Layer", 10.8, 10.0, 1.0, 1.0),
        ]
    )
    rep = run_padcheck(board)
    hits = findings_for_code(rep, "SAME_NET_OVERLAP")
    assert len(hits) == 1
    assert hits[0]["refdes"] == ["C1", "C2"]
    assert hits[0]["metrics"]["overlap_area_mm2"] == pytest.approx(0.2, abs=1e-3)
    assert exit_code(rep) == EXIT_BLOCKING

    # Same component same pin split pad is ignored (neither SAME_NET_OVERLAP nor INTRA).
    split_pad_board = _board(
        pads=[
            Pad("U1", "1", "GND", "Top Layer", 10.0, 10.0, 1.0, 1.0),
            Pad("U1", "1", "GND", "Top Layer", 10.5, 10.0, 1.0, 1.0),
        ]
    )
    split_codes = finding_code_set(run_padcheck(split_pad_board))
    assert "SAME_NET_OVERLAP" not in split_codes
    assert "INTRA" not in split_codes

    # Different components, same net gap = 0.05 mm (< 0.10 mm) -> SAME_NET_GAP warn, strict error.
    gap_board = _board(
        pads=[
            Pad("R1", "1", "GND", "Top Layer", 10.0, 10.0, 1.0, 1.0),
            Pad("R2", "1", "GND", "Top Layer", 11.05, 10.0, 1.0, 1.0),
        ]
    )
    rep_gap = run_padcheck(gap_board)
    assert "SAME_NET_GAP" in finding_code_set(rep_gap, "warning")
    assert rep_gap["ok"] is True
    assert rep_gap["verdict"] == "conditional"
    rep_strict = run_padcheck(gap_board, strict=True)
    assert "SAME_NET_GAP" in finding_code_set(rep_strict, "error")
    assert rep_strict["ok"] is False


def test_rotated_polygon_pads_short_error() -> None:
    poly_a = CopperPolygon("NET_A", "Top Layer", rotated_rect(10.0, 10.0, 2.0, 1.0, 45.0))
    poly_b = CopperPolygon("NET_B", "Top Layer", rotated_rect(11.5, 10.0, 2.0, 1.0, 45.0))
    board = _board(
        pads=[
            Pad("R1", "1", "NET_A", "Top Layer", 10.0, 10.0, 2.0, 1.0, copper_polygons=(poly_a,)),
            Pad("R2", "1", "NET_B", "Top Layer", 11.5, 10.0, 2.0, 1.0, copper_polygons=(poly_b,)),
        ]
    )
    assert "SHORT" in finding_code_set(run_padcheck(board), "error")


def test_pad_via_hole_pad_and_hole_hole_errors() -> None:
    board = _board(
        pads=[Pad("R1", "1", "VCC", "Top Layer", 10.0, 10.0, 1.0, 1.0)],
        vias=[
            Via(
                "GND",
                10.8,
                10.0,
                drill_mm=0.30,
                pad_mm=0.55,
                start_layer="Top Layer",
                end_layer="Bottom Layer",
            ),
            Via(
                "GND",
                11.2,
                10.0,
                drill_mm=0.30,
                pad_mm=0.55,
                start_layer="Top Layer",
                end_layer="Bottom Layer",
            ),
        ],
    )
    codes = finding_code_set(run_padcheck(board), "error")
    assert {"PAD_VIA", "HOLE_PAD", "HOLE_HOLE"} <= codes


def test_unnamed_nets_are_not_treated_as_same_net() -> None:
    board = _board(
        pads=[
            Pad("R1", "1", "", "Top Layer", 10.0, 10.0, 1.0, 1.0),
            Pad("R2", "1", "", "Top Layer", 10.8, 10.0, 1.0, 1.0),
        ]
    )
    codes = finding_code_set(run_padcheck(board), "error")
    assert "SHORT" in codes
    assert "SAME_NET_OVERLAP" not in codes


def test_fine_pitch_footprint_does_not_raise_mask_findings() -> None:
    # 0.2 mm gap inside one IC: no INTRA, no MASK_MERGE/MASK_DAM (footprint-owned).
    board = _board(
        pads=[
            Pad("U1", str(i), f"N{i}", "Top Layer", 10.0 + 0.5 * i, 10.0, 0.3, 1.0)
            for i in range(4)
        ]
    )
    rep = run_padcheck(board)
    assert rep["findings"] == []


def test_mask_merge_uses_board_rule_expansion() -> None:
    pads = [
        Pad("R1", "1", "A", "Top Layer", 10.0, 10.0, 1.0, 1.0),
        Pad("R2", "1", "B", "Top Layer", 11.25, 10.0, 1.0, 1.0),
    ]
    # Default 2 mil each side: dam = 0.25 - 0.1016 > 0.10 -> clean.
    assert not finding_code_set(run_padcheck(_board(pads=list(pads))))
    rules = BoardDesignRules(solder_mask_expansion_mm=0.13)
    rep = run_padcheck(_board(pads=list(pads), design_rules=rules))
    assert "MASK_MERGE" in finding_code_set(rep, "error")

    # Copper gap 0.22 mm, mask expansion 0.08 mm each -> dam = 0.06 mm (< 0.10 mm) -> MASK_DAM warn.
    dam_board = _board(
        pads=[
            Pad("R1", "1", "A", "Top Layer", 10.0, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.08),
            Pad("R2", "1", "B", "Top Layer", 11.22, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.08),
        ]
    )
    rep_dam = run_padcheck(dam_board)
    assert "MASK_DAM" in finding_code_set(rep_dam, "warning")
    assert "MASK_MERGE" not in finding_code_set(rep_dam)

    # Tented via next to pad does not trigger MASK_MERGE; untented via does.
    via_board = _board(
        pads=[
            Pad("R1", "1", "A", "Top Layer", 10.0, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.05)
        ],
        vias=[
            Via(
                "B",
                10.95,
                10.0,
                drill_mm=0.30,
                pad_mm=0.60,
                start_layer="Top Layer",
                end_layer="Bottom Layer",
                solder_mask_expansion_mm=-0.5,
            )
        ],
    )
    assert "MASK_MERGE" not in finding_code_set(run_padcheck(via_board))
    via_board.vias = [
        Via(
            "B",
            10.95,
            10.0,
            drill_mm=0.30,
            pad_mm=0.60,
            start_layer="Top Layer",
            end_layer="Bottom Layer",
            solder_mask_expansion_mm=0.15,
        )
    ]
    assert "MASK_MERGE" in finding_code_set(run_padcheck(via_board), "error")


def test_body_from_layer48_graphic_and_courtyard_ignored() -> None:
    body = FootprintGraphic("Layer 48 Component Body", (rect(10, 10, 14, 14),), 0.1, True)
    courtyard = FootprintGraphic("Courtyard", (rect(20, 10, 24, 14),), 0.1, True)
    board = _board(
        components=[_comp("U1", graphics=[body]), _comp("U2", graphics=[courtyard])],
        pads=[
            Pad("U1", "1", "VCC", "Top Layer", 10.8, 10.8, 0.6, 0.6),  # own pad -> OK
            Pad("R1", "1", "A", "Top Layer", 12.0, 12.0, 0.6, 0.6),  # other pad -> BODY error
            Pad("R2", "1", "B", "Top Layer", 22.0, 12.0, 0.6, 0.6),  # courtyard -> OK
        ],
        vias=[
            Via(
                "GND",
                11.2,
                13.0,
                0.3,
                0.6,
                "Top Layer",
                "Bottom Layer",
                solder_mask_expansion_mm=-0.5,
            ),
            Via(
                "GND",
                13.0,
                11.2,
                0.3,
                0.6,
                "Top Layer",
                "Bottom Layer",
                solder_mask_expansion_mm=0.05,
            ),
        ],
    )
    rep = run_padcheck(board)
    body_hits = findings_for_code(rep, "BODY")
    assert len(body_hits) == 2
    assert all(f["severity"] == "error" for f in body_hits)
    assert {f["metrics"]["target_kind"] for f in body_hits} == {"pad", "untented_via"}
    assert rep["summary"]["bodies_checked"] == 1


def test_explicit_body_outlines_and_side_filtering() -> None:
    board = _board(
        components=[_comp("U1"), _comp("U9", layer="Bottom Layer")],
        pads=[Pad("R1", "1", "A", "Top Layer", 12.0, 12.0, 0.6, 0.6)],
        vias=[
            Via("GND", 13.0, 13.0, 0.3, 0.6, "Top Layer", "Bottom Layer"),  # tented default
            Via(
                "GND", 11.0, 13.0, 0.3, 0.6, "Top Layer", "Bottom Layer",
                solder_mask_expansion_mm=0.05,
            ),
        ],
    )
    outlines = {"U1": [rect(10, 10, 14, 14)], "U9": [rect(10, 10, 14, 14)]}
    rep = run_padcheck(board, body_outlines=outlines)
    body_hits = findings_for_code(rep, "BODY")
    kinds = sorted((f["layer"], f["metrics"]["target_kind"]) for f in body_hits)
    # Top pad only under the top body; the through untented via is exposed on both sides.
    assert kinds == [
        ("Bottom Layer", "untented_via"),
        ("Top Layer", "pad"),
        ("Top Layer", "untented_via"),
    ]


def test_cutout_and_edge_thresholds() -> None:
    board = _board(
        cutouts=(rect(20, 10, 25, 15),),
        pads=[
            Pad("R1", "1", "A", "Top Layer", 19.25, 12.5, 1.0, 1.0),  # 0.25 mm -> clean
            Pad("R2", "1", "B", "Top Layer", 25.65, 12.5, 1.0, 1.0),  # 0.15 mm -> warn
            Pad("R4", "1", "D", "Top Layer", 22.5, 12.5, 1.0, 1.0),  # inside cutout -> error
            Pad("R3", "1", "C", "Top Layer", 39.0, 29.8, 1.0, 1.0),  # outside -> error
            Pad("J1", "1", "E", "Multi-Layer", 10.0, 0.55, 1.4, 1.4, drill_mm=1.0),  # HOLE_EDGE
        ],
    )
    rep = run_padcheck(board)
    cut = findings_for_code(rep, "CUTOUT")
    assert sorted((f["severity"], tuple(f["refdes"])) for f in cut) == [
        ("error", ("R4",)),
        ("warning", ("R2",)),
    ]
    edge = findings_for_code(rep, "EDGE")
    assert sorted((f["severity"], tuple(f["refdes"])) for f in edge) == [
        ("error", ("J1",)),
        ("error", ("R3",)),
    ]
    assert "HOLE_EDGE" in finding_code_set(rep, "error")


def test_track_clear_same_net_ignored_and_rule_override() -> None:
    board = _board(
        traces=[
            TraceSegment("A", "Top Layer", (5.0, 5.0), (15.0, 5.0), 0.2),
            TraceSegment("A", "Top Layer", (5.0, 5.25), (15.0, 5.25), 0.2),
            TraceSegment("B", "Top Layer", (5.0, 5.6), (15.0, 5.6), 0.2),  # 0.15 mm gap -> error
            TraceSegment("D", "Top Layer", (5.0, 5.98), (15.0, 5.98), 0.2),  # 0.18 mm gap -> warn
            TraceSegment("C", "Bottom Layer", (5.0, 5.0), (15.0, 5.0), 0.2),
        ],
        pads=[
            # Intra-component pads: gap 0.05 mm -> INTRA error; gap 0.10 mm -> INTRA warn.
            Pad("U1", "1", "P1", "Top Layer", 25.0, 15.0, 0.4, 0.8),
            Pad("U1", "2", "P2", "Top Layer", 25.45, 15.0, 0.4, 0.8),
            Pad("U1", "3", "P3", "Top Layer", 25.95, 15.0, 0.4, 0.8),
        ],
    )
    rep = run_padcheck(board)
    hits = findings_for_code(rep, "TRACK_CLEAR")
    assert sorted((f["severity"], tuple(f["nets"])) for f in hits) == [
        ("error", ("A", "B")),
        ("warning", ("B", "D")),
    ]
    assert "INTRA" in finding_code_set(rep, "error")
    assert "INTRA" in finding_code_set(rep, "warning")
    relaxed = run_padcheck(board, rules={"track_clear_error_mm": 0.1, "track_clear_warn_mm": 0.12})
    assert "TRACK_CLEAR" not in finding_code_set(relaxed)


def test_strict_promotes_and_output_is_deterministic() -> None:
    board = _board(
        pads=[
            Pad("R1", "1", "A", "Top Layer", 10.0, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
            Pad("R2", "1", "B", "Top Layer", 11.18, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
        ]
    )
    loose = run_padcheck(board)
    assert loose["verdict"] == "conditional"
    assert finding_code_set(loose, "warning") == {"SHORT"}
    strict = run_padcheck(board, strict=True)
    assert strict["verdict"] == "fail"
    assert all(f.get("strict_promoted") for f in strict["findings"])
    assert json.dumps(run_padcheck(board), sort_keys=True) == json.dumps(loose, sort_keys=True)
