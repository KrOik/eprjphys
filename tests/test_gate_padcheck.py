"""Deterministic tests for the ``padcheck`` gate (solvers/padcheck_2d.py)."""

from __future__ import annotations

import json

import pytest

from eprjphys.core.gate_findings import EXIT_BLOCKING, EXIT_OK, exit_code
from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    Component,
    FootprintGraphic,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.solvers.padcheck_2d import DEFAULT_PADCHECK_RULES, run_padcheck


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))


def _board(**kw) -> BoardGeometry:
    return BoardGeometry(
        name="padcheck_unit",
        stackup=[
            StackupLayer("Top Layer", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 1.5e-3),
            StackupLayer("Bottom Layer", 2, "copper", 35e-6),
        ],
        outline=BoardOutline(_rect(0.0, 0.0, 40.0, 30.0), kw.pop("cutouts", ())),
        **kw,
    )


def _codes(rep: dict, severity: str | None = None) -> set[str]:
    return {f["code"] for f in rep["findings"] if severity is None or f["severity"] == severity}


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
    assert rep["gate"] == "padcheck"
    assert rep["verdict"] == "pass"
    assert exit_code(rep) == EXIT_OK


def test_same_net_overlap_only_across_components() -> None:
    board = _board(
        pads=[
            Pad("C1", "2", "GND", "Top Layer", 10.0, 10.0, 1.0, 1.0),
            Pad("C2", "1", "GND", "Top Layer", 10.8, 10.0, 1.0, 1.0),
        ]
    )
    rep = run_padcheck(board)
    hits = [f for f in rep["findings"] if f["code"] == "SAME_NET_OVERLAP"]
    assert len(hits) == 1
    assert hits[0]["refdes"] == ["C1", "C2"]
    assert hits[0]["metrics"]["overlap_area_mm2"] == pytest.approx(0.2, abs=1e-3)
    assert exit_code(rep) == EXIT_BLOCKING


def test_unnamed_nets_are_not_treated_as_same_net() -> None:
    board = _board(
        pads=[
            Pad("R1", "1", "", "Top Layer", 10.0, 10.0, 1.0, 1.0),
            Pad("R2", "1", "", "Top Layer", 10.8, 10.0, 1.0, 1.0),
        ]
    )
    codes = _codes(run_padcheck(board), "error")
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
    assert not _codes(run_padcheck(_board(pads=list(pads))))
    rules = BoardDesignRules(solder_mask_expansion_mm=0.13)
    rep = run_padcheck(_board(pads=list(pads), design_rules=rules))
    assert "MASK_MERGE" in _codes(rep, "error")


def test_body_from_layer48_graphic_and_courtyard_ignored() -> None:
    body = FootprintGraphic("Layer 48 Component Body", (_rect(10, 10, 14, 14),), 0.1, True)
    courtyard = FootprintGraphic("Courtyard", (_rect(20, 10, 24, 14),), 0.1, True)
    board = _board(
        components=[_comp("U1", graphics=[body]), _comp("U2", graphics=[courtyard])],
        pads=[
            Pad("R1", "1", "A", "Top Layer", 12.0, 12.0, 0.6, 0.6),
            Pad("R2", "1", "B", "Top Layer", 22.0, 12.0, 0.6, 0.6),
        ],
    )
    rep = run_padcheck(board)
    body_hits = [f for f in rep["findings"] if f["code"] == "BODY"]
    assert [f["refdes"] for f in body_hits] == [["R1", "U1"]]
    assert rep["summary"]["bodies_checked"] == 1


def test_explicit_body_outlines_and_side_filtering() -> None:
    board = _board(
        components=[_comp("U1"), _comp("U9", layer="Bottom Layer")],
        pads=[Pad("R1", "1", "A", "Top Layer", 12.0, 12.0, 0.6, 0.6)],
        vias=[
            Via("GND", 13.0, 13.0, 0.3, 0.6, "Top Layer", "Bottom Layer"),  # tented default
            Via(
                "GND",
                11.0,
                13.0,
                0.3,
                0.6,
                "Top Layer",
                "Bottom Layer",
                solder_mask_expansion_mm=0.05,
            ),
        ],
    )
    outlines = {"U1": [_rect(10, 10, 14, 14)], "U9": [_rect(10, 10, 14, 14)]}
    rep = run_padcheck(board, body_outlines=outlines)
    body_hits = [f for f in rep["findings"] if f["code"] == "BODY"]
    kinds = sorted((f["layer"], f["metrics"]["target_kind"]) for f in body_hits)
    # Top pad only under the top body; the through untented via is exposed on both sides.
    assert kinds == [
        ("Bottom Layer", "untented_via"),
        ("Top Layer", "pad"),
        ("Top Layer", "untented_via"),
    ]


def test_cutout_and_edge_thresholds() -> None:
    board = _board(
        cutouts=(_rect(20, 10, 25, 15),),
        pads=[
            Pad("R1", "1", "A", "Top Layer", 19.25, 12.5, 1.0, 1.0),  # 0.25 mm -> clean
            Pad("R2", "1", "B", "Top Layer", 25.65, 12.5, 1.0, 1.0),  # 0.15 mm -> warn
            Pad("R3", "1", "C", "Top Layer", 39.0, 29.8, 1.0, 1.0),  # outside -> error
        ],
    )
    rep = run_padcheck(board)
    cut = [f for f in rep["findings"] if f["code"] == "CUTOUT"]
    assert [(f["severity"], f["refdes"]) for f in cut] == [("warning", ["R2"])]
    edge = [f for f in rep["findings"] if f["code"] == "EDGE"]
    assert [(f["severity"], f["refdes"]) for f in edge] == [("error", ["R3"])]


def test_track_clear_same_net_ignored_and_rule_override() -> None:
    board = _board(
        traces=[
            TraceSegment("A", "Top Layer", (5.0, 5.0), (15.0, 5.0), 0.2),
            TraceSegment("A", "Top Layer", (5.0, 5.25), (15.0, 5.25), 0.2),
            TraceSegment("B", "Top Layer", (5.0, 5.6), (15.0, 5.6), 0.2),  # 0.15 mm gap to A
            TraceSegment("C", "Bottom Layer", (5.0, 5.0), (15.0, 5.0), 0.2),
        ]
    )
    rep = run_padcheck(board)
    hits = [f for f in rep["findings"] if f["code"] == "TRACK_CLEAR"]
    assert len(hits) == 1 and hits[0]["severity"] == "error"
    assert hits[0]["nets"] == ["A", "B"]
    relaxed = run_padcheck(board, rules={"track_clear_error_mm": 0.1, "track_clear_warn_mm": 0.12})
    assert "TRACK_CLEAR" not in _codes(relaxed)


def test_strict_promotes_and_output_is_deterministic() -> None:
    board = _board(
        pads=[
            Pad("R1", "1", "A", "Top Layer", 10.0, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
            Pad("R2", "1", "B", "Top Layer", 11.18, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
        ]
    )
    loose = run_padcheck(board)
    assert loose["verdict"] == "conditional"
    assert _codes(loose, "warning") == {"SHORT"}
    strict = run_padcheck(board, strict=True)
    assert strict["verdict"] == "fail"
    assert all(f.get("strict_promoted") for f in strict["findings"])
    assert json.dumps(run_padcheck(board), sort_keys=True) == json.dumps(loose, sort_keys=True)
