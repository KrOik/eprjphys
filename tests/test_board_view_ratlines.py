"""Unit and real-board integration tests for ratline counts in ``build_pcb_scene``."""

from __future__ import annotations

from pathlib import Path

import pytest

from eprjphys.adapters import load_board
from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    NetInfo,
    Pad,
    TraceSegment,
    Via,
)
from eprjphys.demo import demo_board_path
from eprjphys.report.board_view import build_pcb_scene
from helpers.board_builders import four_layer_stackup, two_layer_stackup

_REPO_ROOT = Path(__file__).resolve().parent.parent
_DAPLINK_ROUTED = (
    _REPO_ROOT
    / ".local"
    / "deeppcb-tasks-100"
    / "015_ch32v305_daplink"
    / "answer-key"
    / "015_ch32v305_daplink.epro2"
)
_DAPLINK_UNROUTED = (
    _REPO_ROOT
    / ".local"
    / "deeppcb-tasks-100"
    / "015_ch32v305_daplink"
    / "starting-board"
    / "015_ch32v305_daplink.epro2"
)


def _two_layer_stackup():
    return two_layer_stackup(dielectric_thickness_m=1.53e-3, include_layer_ids=True)


def _four_layer_stackup():
    return four_layer_stackup()


@pytest.mark.unit
def test_synthetic_routed_vs_partially_unrouted_two_layer_board() -> None:
    """Verify exact pad, total ratline, and unconnected ratline counts on a 2-layer board."""
    pads = [
        # VCC: 3 pads -> 2 MST ratlines; P1-P2 routed via Top->Via->Bottom, P3 unrouted -> 1 left
        Pad("U1", "1", "VCC", "Top Layer", 2.0, 4.0, 1.0, 1.0),
        Pad("C1", "1", "VCC", "Bottom Layer", 10.0, 4.0, 1.0, 1.0),
        Pad("U2", "1", "VCC", "Top Layer", 20.0, 4.0, 1.0, 1.0),
        # GND: 3 pads -> 2 MST ratlines; P1 & P2 in GND pour, P3 inside antipad hole -> 1 left
        Pad("U1", "2", "GND", "Top Layer", 2.0, 10.0, 1.0, 1.0),
        Pad("C1", "2", "GND", "Top Layer", 10.0, 10.0, 1.0, 1.0),
        Pad("U2", "2", "GND", "Top Layer", 20.0, 10.0, 0.8, 0.8),
        # SIG: 2 pads -> 1 MST ratline; completely routed on Top Layer -> 0 unconnected
        Pad("U1", "3", "SIG", "Top Layer", 2.0, 16.0, 1.0, 1.0),
        Pad("U2", "3", "SIG", "Top Layer", 12.0, 16.0, 1.0, 1.0),
        # SINGLE: 1-pad net -> 0 ratlines
        Pad("TP1", "1", "SINGLE_NET", "Top Layer", 25.0, 16.0, 1.0, 1.0),
        # NC / unassigned pads -> ignored in ratline count
        Pad("SW1", "2", "", "Top Layer", 28.0, 4.0, 1.0, 1.0),
        Pad("SW1", "3", "No Net", "Top Layer", 28.0, 8.0, 1.0, 1.0),
    ]
    traces = [
        # VCC Top trace from (2,4) to via at (6,4), then Bottom trace from (6,4) to (10,4)
        TraceSegment("VCC", "Top Layer", (2.0, 4.0), (6.0, 4.0), 0.3),
        TraceSegment("VCC", "Bottom Layer", (6.0, 4.0), (10.0, 4.0), 0.3),
        # SIG routed directly on Top Layer
        TraceSegment("SIG", "Top Layer", (2.0, 16.0), (12.0, 16.0), 0.25),
    ]
    vias = [
        Via(
            "VCC",
            6.0,
            4.0,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="Top Layer",
            end_layer="Bottom Layer",
        ),
    ]
    polygons = [
        # GND pour [0,8]..[24,12] with antipad cutout [18.5,8.5]..[21.5,11.5] isolating U2.2
        CopperPolygon(
            net="GND",
            layer="Top Layer",
            exterior_mm=((0.0, 8.0), (24.0, 8.0), (24.0, 12.0), (0.0, 12.0), (0.0, 8.0)),
            holes_mm=(((18.5, 8.5), (21.5, 8.5), (21.5, 11.5), (18.5, 11.5), (18.5, 8.5)),),
        )
    ]
    board = BoardGeometry(
        name="synthetic_ratlines",
        stackup=_two_layer_stackup(),
        nets={n: NetInfo(n) for n in ("VCC", "GND", "SIG", "SINGLE_NET")},
        pads=pads,
        traces=traces,
        vias=vias,
        polygons=polygons,
    )

    scene = build_pcb_scene(board)
    counts = scene["counts"]
    assert counts["pads"] == 11
    # VCC (3-1=2) + GND (3-1=2) + SIG (2-1=1) = 5 total ratlines
    assert counts["ratlines_total"] == 5
    # VCC has 1 unrouted pad (U2.1) + GND has 1 isolated pad inside pour hole (U2.2) = 2 unconnected
    assert counts["ratlines_unconnected"] == 2
    assert 0 <= counts["ratlines_unconnected"] <= counts["ratlines_total"]

    # Finish routing VCC (U2.1) and add thermal spoke bridging U2.2 across the GND antipad
    board.traces.append(TraceSegment("VCC", "Top Layer", (6.0, 4.0), (20.0, 4.0), 0.3))
    board.traces.append(TraceSegment("GND", "Top Layer", (17.5, 10.0), (20.0, 10.0), 0.4))
    routed_scene = build_pcb_scene(board)
    assert routed_scene["counts"]["ratlines_total"] == 5
    assert routed_scene["counts"]["ratlines_unconnected"] == 0


@pytest.mark.unit
def test_blind_via_span_and_tht_pad_bridging() -> None:
    """Blind vias only bridge spanned layers, whereas plated THT pads bridge all layers."""
    board = BoardGeometry(
        name="four_layer_span",
        stackup=_four_layer_stackup(),
        pads=[
            # NET_BLIND: blind via (Top..Inner1) does not reach Bottom trace -> unconnected
            Pad("U1", "1", "NET_BLIND", "Top Layer", 2.0, 2.0, 0.8, 0.8),
            Pad("U2", "1", "NET_BLIND", "Bottom Layer", 8.0, 2.0, 0.8, 0.8),
            # NET_THT: Bottom trace reaches plated THT pad on Multi-Layer -> connected
            Pad("J1", "1", "NET_THT", "Multi-Layer", 2.0, 6.0, 1.4, 1.4, drill_mm=0.8, plated=True),
            Pad("U3", "1", "NET_THT", "Bottom Layer", 8.0, 6.0, 0.8, 0.8),
        ],
        traces=[
            TraceSegment("NET_BLIND", "Top Layer", (2.0, 2.0), (5.0, 2.0), 0.25),
            TraceSegment("NET_BLIND", "Bottom Layer", (5.0, 2.0), (8.0, 2.0), 0.25),
            TraceSegment("NET_THT", "Bottom Layer", (2.0, 6.0), (8.0, 6.0), 0.25),
        ],
        vias=[
            Via(
                "NET_BLIND",
                5.0,
                2.0,
                drill_mm=0.2,
                pad_mm=0.45,
                start_layer="Top Layer",
                end_layer="Inner1",
            ),
        ],
    )
    counts = build_pcb_scene(board)["counts"]
    assert counts["ratlines_total"] == 2
    assert counts["ratlines_unconnected"] == 1


@pytest.mark.unit
def test_builtin_demo_board_scene_ratlines() -> None:
    """Official packaged demo board is 100% routed.

    Scene-build latency is measured in scripts/benchmark_pcb_queries.py (scene subcommand).
    """
    from _demo_board_helpers import board_pad_count

    board = load_board(demo_board_path())
    scene = build_pcb_scene(board)
    counts = scene["counts"]
    assert counts["pads"] == board_pad_count(board)
    assert counts["ratlines_total"] > 0
    assert counts["ratlines_unconnected"] == 0


@pytest.mark.unit
def test_synthetic_routed_and_unrouted_epro2_ratlines(
    synthetic_routed_unrouted_pair: tuple[Path, Path],
) -> None:
    """Verify routed vs unrouted synthetic .epro2 board pair ratline counts in default CI."""
    from helpers.corpus_invariants import assert_routed_unrouted_ratline_pair

    routed_path, unrouted_path = synthetic_routed_unrouted_pair
    assert_routed_unrouted_ratline_pair(routed_path, unrouted_path)


@pytest.mark.private_corpus
@pytest.mark.skipif(
    not _DAPLINK_ROUTED.exists(), reason="Local CH32V305 DAP-Link fixture not present"
)
def test_real_ch32v305_daplink_routed_and_unrouted_fixtures() -> None:
    """Verify CH32V305 DAP-Link pad & ratline metrics (130 pads, 87 ratlines, 0 unconnected)."""
    from helpers.corpus_invariants import assert_routed_unrouted_ratline_pair

    assert_routed_unrouted_ratline_pair(
        _DAPLINK_ROUTED,
        _DAPLINK_UNROUTED,
        expected_pads=130,
        expected_ratlines=87,
    )
