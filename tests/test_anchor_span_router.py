"""Unit tests for generalized Anchor-Node & Trunk/Branch Span Constrained Router."""

from __future__ import annotations

import math

import pytest

from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    KeepoutRegion,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.patching.anchor_router import (
    AnchorNode,
    AnchorRouteConfig,
    SpanConstraint,
    SpanSpec,
    anchor_route_config_from_dict,
    plan_anchor_routes,
)
from eprjphys.patching.gate import invalidated_models_for_patch
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.solvers.diff_geometry_rules import (
    SI_DIFF_ASYMMETRIC_FANOUT,
    SI_ESD_BYPASS_TRACE,
    SI_TRACE_RIGHT_OR_ACUTE_ANGLE,
    evaluate_diff_geometry_rules,
)


def _make_4layer_board(
    *,
    components: list[Component] | None = None,
    pads: list[Pad] | None = None,
    traces: list[TraceSegment] | None = None,
    vias: list[Via] | None = None,
    polygons: list[CopperPolygon] | None = None,
    keepouts: list[KeepoutRegion] | None = None,
    nets: dict[str, NetInfo] | None = None,
    width_mm: float = 60.0,
    height_mm: float = 40.0,
) -> BoardGeometry:
    outline = BoardOutline(
        exterior_mm=(
            (0.0, 0.0),
            (width_mm, 0.0),
            (width_mm, height_mm),
            (0.0, height_mm),
            (0.0, 0.0),
        )
    )
    stackup = [
        StackupLayer(index=0, name="TopLayer", kind="copper", thickness_m=0.035e-3),
        StackupLayer(
            index=1, name="Dielectric1", kind="dielectric", thickness_m=0.20e-3, permittivity=4.2
        ),
        StackupLayer(index=2, name="InnerLayer1", kind="copper", thickness_m=0.035e-3),
        StackupLayer(
            index=3, name="Core", kind="dielectric", thickness_m=1.06e-3, permittivity=4.4
        ),
        StackupLayer(index=4, name="InnerLayer2", kind="copper", thickness_m=0.035e-3),
        StackupLayer(
            index=5, name="Dielectric2", kind="dielectric", thickness_m=0.20e-3, permittivity=4.2
        ),
        StackupLayer(index=6, name="BottomLayer", kind="copper", thickness_m=0.035e-3),
    ]
    return BoardGeometry(
        name="test_anchor_board",
        outline=outline,
        stackup=stackup,
        design_rules=BoardDesignRules(min_trace_width_mm=0.127, min_clearance_mm=0.127),
        components=components or [],
        pads=pads or [],
        traces=traces or [],
        vias=vias or [],
        polygons=polygons or [],
        keepouts=keepouts or [],
        nets=nets or {"GND": NetInfo(name="GND", is_ground=True)},
    )


def test_route_anchor_span_model_lossless_and_virtual_apply() -> None:
    """ROUTE_ANCHOR_SPAN serializes losslessly, locks traces, replaces spans, clears GND pour."""
    gnd_pour = CopperPolygon(
        net="GND",
        layer="TopLayer",
        exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 30.0), (0.0, 30.0), (0.0, 0.0)),
    )
    old_seg = TraceSegment(
        net="USB_DP",
        layer="TopLayer",
        start_mm=(5.0, 10.0),
        end_mm=(15.0, 10.0),
        width_mm=0.20,
    )
    unrelated_seg = TraceSegment(
        net="LED_CTRL",
        layer="TopLayer",
        start_mm=(5.0, 25.0),
        end_mm=(15.0, 25.0),
        width_mm=0.20,
    )
    board = _make_4layer_board(traces=[old_seg, unrelated_seg], polygons=[gnd_pour])

    patch = AdditivePatch(
        patch_id="p_anchor_1",
        kind=PatchKind.ROUTE_ANCHOR_SPAN,
        net="USB_DP",
        layer="TopLayer",
        params={
            "span_id": "trunk_usb",
            "role": "trunk",
            "lock": True,
            "replace_existing_span": True,
            "old_segments_mm": [[5.0, 10.0, 15.0, 10.0]],
            "tracks_mm": [
                {
                    "net": "USB_DP",
                    "layer": "TopLayer",
                    "width_mm": 0.25,
                    "lines_mm": [[5.0, 10.0, 12.0, 10.0]],
                    "arcs_mm": [[12.0, 10.0, 13.0, 11.0, 90.0]],
                }
            ],
            "vias_mm": [
                {
                    "net": "USB_DP",
                    "x_mm": 13.0,
                    "y_mm": 11.0,
                    "drill_mm": 0.3,
                    "pad_mm": 0.6,
                    "start_layer": "TopLayer",
                    "end_layer": "BottomLayer",
                }
            ],
        },
    )
    compact = patch.to_compact_dict()
    assert compact["kind"] == "route_anchor_span"
    assert compact["params"]["lock"] is True
    assert compact["params"]["replace_existing_span"] is True
    assert compact["params"]["tracks_mm"][0]["arcs_mm"] == [[12.0, 10.0, 13.0, 11.0, 90.0]]
    assert "si_impedance" in invalidated_models_for_patch(patch)
    assert "via_check" in invalidated_models_for_patch(patch)

    patched, summary = apply_patches_to_geometry(board, [patch])
    assert summary.applied_patch_ids == ("p_anchor_1",)
    assert summary.skipped_patches == ()
    assert summary.added_vias == 1
    # Unrelated segment preserved; old_seg replaced with locked line + discretized arc
    assert any(t.net == "LED_CTRL" for t in patched.traces)
    usb_segs = [t for t in patched.traces if t.net == "USB_DP"]
    assert len(usb_segs) >= 2
    assert all(t.editable is False for t in usb_segs)
    assert not any(
        math.dist(t.start_mm, (5.0, 10.0)) < 1e-3 and math.dist(t.end_mm, (15.0, 10.0)) < 1e-3
        for t in usb_segs
    )
    assert len(patched.vias) == 1
    # GND pour was cleared around the new trace
    assert patched.polygons != board.polygons


def test_usb2_flow_through_esd_split_and_symmetric_fanout() -> None:
    """USB 2.0 across flow-through ESD splits upstream/downstream pads without internal bridging."""
    comps = [
        Component(
            component_id="c_j1",
            refdes="J1",
            value="USB-C",
            footprint="TYPE-C",
            layer="TopLayer",
            x_mm=6.0,
            y_mm=20.0,
        ),
        Component(
            component_id="c_d1",
            refdes="D1",
            value="USBLC6-2SC6",
            footprint="SOT-23-6",
            layer="TopLayer",
            x_mm=18.0,
            y_mm=20.0,
        ),
        Component(
            component_id="c_u1",
            refdes="U1",
            value="MCU",
            footprint="QFN-48",
            layer="TopLayer",
            x_mm=48.0,
            y_mm=20.0,
        ),
    ]
    pads = [
        # J1 USB connector pads (vertical pair, 1.0 mm pitch)
        Pad(
            refdes="J1",
            pin="A6",
            net="USB_DP",
            x_mm=6.0,
            y_mm=20.5,
            width_mm=0.4,
            height_mm=0.8,
            layer="TopLayer",
        ),
        Pad(
            refdes="J1",
            pin="A7",
            net="USB_DM",
            x_mm=6.0,
            y_mm=19.5,
            width_mm=0.4,
            height_mm=0.8,
            layer="TopLayer",
        ),
        # D1 flow-through ESD (upstream pins 1/3 on left, downstream pins 6/4 on right)
        Pad(
            refdes="D1",
            pin="1",
            net="USB_DP",
            x_mm=16.8,
            y_mm=20.6,
            width_mm=0.4,
            height_mm=0.5,
            layer="TopLayer",
        ),
        Pad(
            refdes="D1",
            pin="3",
            net="USB_DM",
            x_mm=16.8,
            y_mm=19.4,
            width_mm=0.4,
            height_mm=0.5,
            layer="TopLayer",
        ),
        Pad(
            refdes="D1",
            pin="2",
            net="GND",
            x_mm=16.8,
            y_mm=20.0,
            width_mm=0.4,
            height_mm=0.5,
            layer="TopLayer",
        ),
        Pad(
            refdes="D1",
            pin="6",
            net="USB_DP",
            x_mm=19.2,
            y_mm=20.6,
            width_mm=0.4,
            height_mm=0.5,
            layer="TopLayer",
        ),
        Pad(
            refdes="D1",
            pin="4",
            net="USB_DM",
            x_mm=19.2,
            y_mm=19.4,
            width_mm=0.4,
            height_mm=0.5,
            layer="TopLayer",
        ),
        Pad(
            refdes="D1",
            pin="5",
            net="VBUS",
            x_mm=19.2,
            y_mm=20.0,
            width_mm=0.4,
            height_mm=0.5,
            layer="TopLayer",
        ),
        # U1 MCU pads (vertical pair, 0.8 mm pitch)
        Pad(
            refdes="U1",
            pin="10",
            net="USB_DP",
            x_mm=48.0,
            y_mm=20.4,
            width_mm=0.35,
            height_mm=0.7,
            layer="TopLayer",
        ),
        Pad(
            refdes="U1",
            pin="11",
            net="USB_DM",
            x_mm=48.0,
            y_mm=19.6,
            width_mm=0.35,
            height_mm=0.7,
            layer="TopLayer",
        ),
    ]
    board = _make_4layer_board(components=comps, pads=pads)

    cfg = AnchorRouteConfig(
        pair="USB_D",
        nets=("USB_DP", "USB_DM"),
        match_scope="path_cumulative",
        style="arc",
        anchors=(AnchorNode("A_TRUNK", x_mm=34.0, y_mm=22.0, layer="TopLayer", kind="portal"),),
        spans=(
            SpanSpec(
                span_id="esd_in",
                role="fanout",
                start_endpoint="J1",
                end_endpoint="D1",
                constraints=SpanConstraint(
                    target_impedance_ohm=90.0,
                    corner_style="arc",
                    tune_allowed=False,
                    lock=True,
                ),
            ),
            SpanSpec(
                span_id="main_trunk",
                role="trunk",
                start_endpoint="D1",
                end_endpoint="U1",
                via_anchors=("A_TRUNK",),
                constraints=SpanConstraint(
                    target_impedance_ohm=90.0,
                    corner_style="arc",
                    tune_allowed=True,
                    lock=True,
                ),
            ),
        ),
    )

    plan = plan_anchor_routes(board, cfg)
    assert plan.status == "planned"
    assert len(plan.spans) == 2
    assert all(s.status == "routed" for s in plan.spans)
    assert "D1" in plan.spans[0].esd_split_refdes
    assert "D1" in plan.spans[1].esd_split_refdes
    assert len(plan.esd_pin_pairs) == 2

    # Check impedance was solved near 90 Ohm
    for s in plan.spans:
        assert s.target_impedance_ohm == 90.0
        assert s.computed_impedance_ohm is not None
        assert 75.0 <= s.computed_impedance_ohm <= 105.0

    # Verify zero gateway_ops leakage anywhere in compact dict
    compact = plan.to_compact_dict()
    assert "gateway_ops" not in str(compact)

    # Apply patches and verify zero ESD bypass, zero asymmetric fanout, zero acute/90-deg bends
    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()
    report = evaluate_diff_geometry_rules(patched, nets=["USB_DP", "USB_DM"])
    blocking_ids = {f.rule_id for f in report.findings if f.blocking}
    assert SI_ESD_BYPASS_TRACE not in blocking_ids
    assert SI_DIFF_ASYMMETRIC_FANOUT not in blocking_ids
    assert SI_TRACE_RIGHT_OR_ACUTE_ANGLE not in blocking_ids


def test_usb3_and_pcie_multi_pair_with_via_pair_and_crossover_detection() -> None:
    """Multi-pair USB 3.0 (90 Ohm) + PCIe (85 Ohm) with via_pair swap and crossover detection."""
    comps = [
        Component(
            component_id="c_u1",
            refdes="U1",
            value="SOC",
            footprint="BGA",
            layer="TopLayer",
            x_mm=8.0,
            y_mm=20.0,
        ),
        Component(
            component_id="c_j1",
            refdes="J1",
            value="CONN",
            footprint="CONN",
            layer="TopLayer",
            x_mm=50.0,
            y_mm=20.0,
        ),
    ]
    pads = [
        # USB 3.0 TX pair (same polarity order)
        Pad(
            refdes="U1",
            pin="A1",
            net="USB3_TXP",
            x_mm=8.0,
            y_mm=28.5,
            width_mm=0.4,
            height_mm=0.4,
            layer="TopLayer",
        ),
        Pad(
            refdes="U1",
            pin="A2",
            net="USB3_TXN",
            x_mm=8.0,
            y_mm=27.5,
            width_mm=0.4,
            height_mm=0.4,
            layer="TopLayer",
        ),
        Pad(
            refdes="J1",
            pin="1",
            net="USB3_TXP",
            x_mm=50.0,
            y_mm=28.5,
            width_mm=0.4,
            height_mm=0.4,
            layer="BottomLayer",
        ),
        Pad(
            refdes="J1",
            pin="2",
            net="USB3_TXN",
            x_mm=50.0,
            y_mm=27.5,
            width_mm=0.4,
            height_mm=0.4,
            layer="BottomLayer",
        ),
        # PCIe RX pair (swapped polarity at J1 -> should flag polarity_crossover=True)
        Pad(
            refdes="U1",
            pin="B1",
            net="PCIE_RXP",
            x_mm=8.0,
            y_mm=12.5,
            width_mm=0.4,
            height_mm=0.4,
            layer="TopLayer",
        ),
        Pad(
            refdes="U1",
            pin="B2",
            net="PCIE_RXN",
            x_mm=8.0,
            y_mm=11.5,
            width_mm=0.4,
            height_mm=0.4,
            layer="TopLayer",
        ),
        Pad(
            refdes="J1",
            pin="3",
            net="PCIE_RXN",
            x_mm=50.0,
            y_mm=12.5,
            width_mm=0.4,
            height_mm=0.4,
            layer="TopLayer",
        ),
        Pad(
            refdes="J1",
            pin="4",
            net="PCIE_RXP",
            x_mm=50.0,
            y_mm=11.5,
            width_mm=0.4,
            height_mm=0.4,
            layer="TopLayer",
        ),
    ]
    board = _make_4layer_board(components=comps, pads=pads)

    cfg = AnchorRouteConfig(
        anchors=(
            AnchorNode(
                "V_USB3",
                x_mm=30.0,
                y_mm=28.0,
                layer="TopLayer",
                kind="via_pair",
                via_to_layer="BottomLayer",
            ),
        ),
        spans=(
            SpanSpec(
                span_id="usb3_tx",
                role="trunk",
                start_endpoint="U1",
                end_endpoint="J1",
                via_anchors=("V_USB3",),
                nets=("USB3_TXP", "USB3_TXN"),
                constraints=SpanConstraint(profile="usb32gen1", corner_style="arc"),
            ),
            SpanSpec(
                span_id="pcie_rx",
                role="trunk",
                start_endpoint="U1",
                end_endpoint="J1",
                nets=("PCIE_RXP", "PCIE_RXN"),
                constraints=SpanConstraint(profile="pcie3", corner_style="45deg"),
            ),
        ),
    )
    plan = plan_anchor_routes(board, cfg)
    # A crossover remains visible for diagnosis but cannot be applied.
    assert plan.status == "blocked"
    assert not plan.patches and not plan.rule_check_passed
    assert plan.search and plan.search["stop_reason"] == "polarity_conflict"
    usb3_rep = next(s for s in plan.spans if s.span_id == "usb3_tx")
    pcie_rep = next(s for s in plan.spans if s.span_id == "pcie_rx")
    assert usb3_rep.target_impedance_ohm == 90.0
    assert usb3_rep.vias_added == 2
    assert usb3_rep.polarity_crossover is False
    assert pcie_rep.target_impedance_ohm == 85.0
    assert pcie_rep.polarity_crossover is True
    assert any("crossover" in w.lower() for w in pcie_rep.warnings)


def test_single_ended_swd_ddr_trunk_and_multi_branch_topology() -> None:
    """Single-ended multi-bit bus (SWD/DDR) supports trunk + multi-branch junction topology."""
    comps = [
        Component(
            component_id="c_u1",
            refdes="U1",
            value="MCU",
            footprint="LQFP",
            layer="TopLayer",
            x_mm=8.0,
            y_mm=20.0,
        ),
        Component(
            component_id="c_u2",
            refdes="U2",
            value="DEV1",
            footprint="QFN",
            layer="TopLayer",
            x_mm=48.0,
            y_mm=30.0,
        ),
        Component(
            component_id="c_u3",
            refdes="U3",
            value="DEV2",
            footprint="QFN",
            layer="TopLayer",
            x_mm=48.0,
            y_mm=10.0,
        ),
    ]
    pads = [
        Pad(
            refdes="U1",
            pin="1",
            net="DDR_DQ0",
            x_mm=8.0,
            y_mm=20.8,
            width_mm=0.4,
            height_mm=0.4,
            layer="TopLayer",
        ),
        Pad(
            refdes="U1",
            pin="2",
            net="DDR_DQ1",
            x_mm=8.0,
            y_mm=19.2,
            width_mm=0.4,
            height_mm=0.4,
            layer="TopLayer",
        ),
        Pad(
            refdes="U2",
            pin="1",
            net="DDR_DQ0",
            x_mm=48.0,
            y_mm=30.8,
            width_mm=0.4,
            height_mm=0.4,
            layer="TopLayer",
        ),
        Pad(
            refdes="U2",
            pin="2",
            net="DDR_DQ1",
            x_mm=48.0,
            y_mm=29.2,
            width_mm=0.4,
            height_mm=0.4,
            layer="TopLayer",
        ),
        Pad(
            refdes="U3",
            pin="1",
            net="DDR_DQ0",
            x_mm=48.0,
            y_mm=10.8,
            width_mm=0.4,
            height_mm=0.4,
            layer="TopLayer",
        ),
        Pad(
            refdes="U3",
            pin="2",
            net="DDR_DQ1",
            x_mm=48.0,
            y_mm=9.2,
            width_mm=0.4,
            height_mm=0.4,
            layer="TopLayer",
        ),
    ]
    board = _make_4layer_board(components=comps, pads=pads)

    raw_dict = {
        "nets": ["DDR_DQ0", "DDR_DQ1"],
        "match_scope": "per_span",
        "style": "45deg",
        "anchors": [
            {
                "node_id": "JUNC_1",
                "x_mm": 28.0,
                "y_mm": 20.0,
                "layer": "TopLayer",
                "kind": "junction",
            },
        ],
        "spans": [
            {
                "span_id": "ddr_trunk",
                "role": "trunk",
                "start_endpoint": "U1",
                "end_endpoint": "JUNC_1",
                "constraints": {
                    "target_impedance_ohm": 50.0,
                    "corner_style": "45deg",
                    "tune_allowed": True,
                },
            },
            {
                "span_id": "ddr_br_a",
                "role": "branch",
                "start_endpoint": "JUNC_1",
                "end_endpoint": "U2",
                "constraints": {
                    "target_impedance_ohm": 50.0,
                    "corner_style": "45deg",
                    "tune_allowed": True,
                },
            },
            {
                "span_id": "ddr_br_b",
                "role": "branch",
                "start_endpoint": "JUNC_1",
                "end_endpoint": "U3",
                "constraints": {
                    "target_impedance_ohm": 50.0,
                    "corner_style": "45deg",
                    "tune_allowed": True,
                },
            },
        ],
    }
    cfg = anchor_route_config_from_dict(raw_dict)
    plan = plan_anchor_routes(board, cfg)
    assert plan.status == "planned"
    assert plan.match_scope == "per_span"
    assert len(plan.spans) == 3
    for s in plan.spans:
        assert s.status == "routed"
        assert set(s.length_mm_by_net.keys()) == {"DDR_DQ0", "DDR_DQ1"}
        assert all(v > 10.0 for v in s.length_mm_by_net.values())


def test_obstacle_avoidance_and_gnd_via_relocation() -> None:
    """Router detours around keepouts via octilinear A* and relocates blocking GND vias."""
    blocking_keepout = KeepoutRegion(
        layer="TopLayer",
        exterior_mm=((22.0, 18.0), (26.0, 18.0), (26.0, 22.0), (22.0, 22.0), (22.0, 18.0)),
        reason="fixed_block",
    )
    blocking_gnd_via = Via(
        net="GND",
        x_mm=14.0,
        y_mm=20.0,
        drill_mm=0.3,
        pad_mm=0.6,
        start_layer="TopLayer",
        end_layer="BottomLayer",
    )
    board = _make_4layer_board(keepouts=[blocking_keepout], vias=[blocking_gnd_via])

    cfg = AnchorRouteConfig(
        nets=("SWDIO",),
        relocate_gnd_vias=True,
        anchors=(
            AnchorNode("A0", x_mm=6.0, y_mm=20.0, layer="TopLayer"),
            AnchorNode("A1", x_mm=18.0, y_mm=20.0, layer="TopLayer"),
            AnchorNode("A2", x_mm=34.0, y_mm=20.0, layer="TopLayer"),
        ),
        spans=(
            SpanSpec(
                span_id="swd_leg1",
                role="trunk",
                start_endpoint="A0",
                end_endpoint="A1",
                constraints=SpanConstraint(width_mm=0.2, corner_style="45deg", tune_allowed=False),
            ),
            SpanSpec(
                span_id="swd_leg2",
                role="trunk",
                start_endpoint="A1",
                end_endpoint="A2",
                constraints=SpanConstraint(width_mm=0.2, corner_style="45deg", tune_allowed=False),
            ),
        ),
    )
    plan = plan_anchor_routes(board, cfg)
    assert plan.status == "planned"
    # Verify standalone GND stitching via was relocated via MOVE_STITCHING_VIA
    reloc_patches = [p for p in plan.patches if p.kind == PatchKind.MOVE_STITCHING_VIA]
    assert len(reloc_patches) == 1
    assert reloc_patches[0].params["action"] == "move"
    assert reloc_patches[0].params["from_mm"] == [14.0, 20.0]

    # Verify leg 2 detoured around the keepout (y != 20.0 on some segment)
    leg2_patch = next(
        p
        for p in plan.patches
        if p.kind == PatchKind.ROUTE_ANCHOR_SPAN and p.params.get("span_id") == "swd_leg2"
    )
    ys = [pt for seg in leg2_patch.params["tracks_mm"][0]["lines_mm"] for pt in (seg[1], seg[3])]
    assert any(abs(y - 20.0) > 1.5 for y in ys)


def test_pinched_corridor_emits_bottleneck_gradient() -> None:
    """When a corridor is pinched below required envelope, router emits BottleneckGradient."""
    # Wall spanning full board height with only a 0.35 mm slit at y=20.0 (too narrow for diff pair!)
    top_wall = KeepoutRegion(
        layer="TopLayer",
        exterior_mm=((24.0, 20.175), (28.0, 20.175), (28.0, 40.0), (24.0, 40.0), (24.0, 20.175)),
        reason="wall_top",
    )
    bot_wall = KeepoutRegion(
        layer="TopLayer",
        exterior_mm=((24.0, 0.0), (28.0, 0.0), (28.0, 19.825), (24.0, 19.825), (24.0, 0.0)),
        reason="wall_bot",
    )
    board = _make_4layer_board(keepouts=[top_wall, bot_wall])

    cfg = AnchorRouteConfig(
        nets=("USB_DP", "USB_DM"),
        pair="USB_D",
        anchors=(
            AnchorNode("S", x_mm=10.0, y_mm=20.0, layer="TopLayer"),
            AnchorNode("E", x_mm=40.0, y_mm=20.0, layer="TopLayer"),
        ),
        spans=(
            SpanSpec(
                span_id="pinched_trunk",
                role="trunk",
                start_endpoint="S",
                end_endpoint="E",
                constraints=SpanConstraint(width_mm=0.25, gap_mm=0.20, clearance_mm=0.15),
            ),
        ),
    )
    plan = plan_anchor_routes(board, cfg)
    assert plan.status == "blocked"
    assert len(plan.bottleneck_gradients) == 1
    grad = plan.bottleneck_gradients[0]
    assert grad.span_id == "pinched_trunk"
    assert grad.throat_width_mm < grad.required_envelope_mm
    assert len(grad.blocking_features) >= 1
    assert math.hypot(*grad.suggested_anchor_shift_mm) > 0.1
    # Compact dict serializes cleanly
    compact = plan.to_compact_dict()
    assert len(compact["bottleneck_gradients"]) == 1
    assert compact["bottleneck_gradients"][0]["span_id"] == "pinched_trunk"


def _usb_config(**kwargs):
    return AnchorRouteConfig(
        pair="USB_D",
        nets=("USB_DP", "USB_DM"),
        spans=(
            SpanSpec(
                "trunk",
                start_endpoint=(10.0, 20.0),
                end_endpoint=(18.0, 20.0),
                constraints=SpanConstraint(tune_allowed=False),
            ),
        ),
        **kwargs,
    )


def _slot_board(opening):
    return _make_4layer_board(
        keepouts=[
            KeepoutRegion(
                layer="TopLayer",
                exterior_mm=((12, y), (16, y), (16, z), (12, z), (12, y)),
                reason="slot",
            )
            for y, z in [(20 + opening / 2, 40), (20 - opening / 2, 0)]
        ]
    )


def test_internal_section_search_recovers_narrow_corridor_deterministically():
    board = _slot_board(0.60)
    first = plan_anchor_routes(board, _usb_config(search_budget=1))
    assert first.status == "blocked" and not first.patches
    assert first.search["stop_reason"] == "budget_exhausted"
    assert first.search["recommendations"][0]["obstacles"][0] == "keepout:slot"
    assert first.search["recommendations"][0]["additional_width_mm"] > 0
    assert abs(first.spans[0].computed_impedance_ohm - 90) < 0.05
    cfg = _usb_config()
    result = plan_anchor_routes(board, cfg)
    assert result.status == "planned" and result.rule_check_passed
    assert result.search["attempts"] == 2
    assert result.search["rejections"] == {"CORRIDOR": 1}
    span = result.spans[0]
    assert 2 * span.width_mm + span.gap_mm <= 0.60
    assert abs(span.computed_impedance_ohm - 90) <= 9
    assert plan_anchor_routes(board, cfg).to_compact_dict() == result.to_compact_dict()
    assert not board.traces and cfg.spans[0].constraints.width_mm is None


def test_explicit_width_gap_and_impedance_are_not_relaxed():
    from dataclasses import replace

    cfg = _usb_config()
    for width, rule in ((0.19, "PAIR_IMPEDANCE"), (0.10, "PAIR_FAB_LIMIT")):
        spec = replace(
            cfg.spans[0],
            constraints=SpanConstraint(
                width_mm=width, gap_mm=0.16, target_impedance_ohm=90, tune_allowed=False
            ),
        )
        plan = plan_anchor_routes(_make_4layer_board(), replace(cfg, spans=(spec,)))
        assert plan.status == "blocked" and not plan.patches
        assert plan.search["attempts"] == 1
        assert rule in plan.search["rejections"]
        assert plan.spans[0].width_mm == width
        assert plan.search["next_action"] == "change_inputs_before_retry"


def test_type_c_pin_selection_resolves_by_net_and_diagnoses_invalid_pin():
    from dataclasses import replace

    board = _make_4layer_board(
        pads=[
            Pad(ref, pin, net, "TopLayer", x, y, 0.28, 0.28)
            for ref, x, pins, base in [
                ("U1", 10.0, ("1", "2"), 20.0),
                ("USBC1", 20.0, ("B6", "B7"), 20.0),
                ("USBC1", 20.0, ("A6", "A7"), 23.0),
            ]
            for pin, net, y in [(pins[0], "USB_DP", base + 0.4), (pins[1], "USB_DM", base - 0.4)]
        ]
    )
    cfg = _usb_config()
    spec = replace(cfg.spans[0], start_endpoint="U1", end_endpoint="USBC1.B7,USBC1.B6")
    plan = plan_anchor_routes(board, replace(cfg, spans=(spec,)))
    assert plan.status == "planned", plan.to_compact_dict()
    pos = plan.patches[0].params["tracks_mm"][0]
    assert pos["net"] == "USB_DP" and pos["lines_mm"][-1][2:] == [20.0, 20.4]
    assert plan.patches[0].params["diff_pair"]["neg_net"] == "USB_DM"
    per_net = {row["net"]: row for row in plan.search["pad_coverage"]["nets"]}
    assert per_net["USB_DP"]["groups"] == [["U1.1", "USBC1.B6"], ["USBC1.A6"]]
    assert per_net["USB_DM"]["groups"] == [["U1.2", "USBC1.B7"], ["USBC1.A7"]]
    assert all(r["status"] == "split" for r in per_net.values())
    assert not board.traces
    one_face = replace(board, pads=board.pads[:4])
    direct = plan_anchor_routes(one_face, replace(cfg, spans=(spec,)))
    assert all(r["status"] == "connected" for r in direct.search["pad_coverage"]["nets"])
    for bad in ("USBC1.B6,USBC1.B9", "USBC1.B6,USBC1.A6", "USBC1.B6,U1.2"):
        plan = plan_anchor_routes(board, replace(cfg, spans=(replace(spec, end_endpoint=bad),)))
        assert plan.status == "blocked" and not plan.patches
        assert "pad_coverage" not in plan.search
        assert plan.search["stop_reason"] == "invalid_endpoint_or_anchor"
        assert plan.search["attempts"] == 1 and "USBC1.B7" in plan.blocked_reason


def test_final_preview_rejects_fanout_short_outside_centerline():
    from dataclasses import replace

    board = _make_4layer_board(
        pads=[
            Pad("U1", "1", "USB_DP", "TopLayer", 10.0, 20.4, 0.3, 0.3),
            Pad("U1", "2", "USB_DM", "TopLayer", 10.0, 19.6, 0.3, 0.3),
            Pad("D1", "3", "GND", "TopLayer", 10.32, 20.4, 0.2, 0.2),
        ]
    )
    cfg = _usb_config(search_budget=2)
    plan = plan_anchor_routes(
        board, replace(cfg, spans=(replace(cfg.spans[0], start_endpoint="U1"),))
    )
    assert plan.status == "blocked" and not plan.patches
    assert "PAIR_CLEARANCE" in plan.search["rejections"]
    assert any("GND" in f["nets"] for f in plan.rule_check_findings)
    assert not board.traces


def test_stagnation_stops_rule_failure_without_publishing_patches(monkeypatch):
    from types import SimpleNamespace

    from eprjphys.patching import anchor_router
    from eprjphys.solvers.diff_geometry_rules import DiffGeometryFinding

    f = DiffGeometryFinding(
        rule_id="SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        severity="error",
        blocking=True,
        message="persistent",
        net="USB_DP",
    )
    monkeypatch.setattr(
        anchor_router,
        "evaluate_diff_geometry_rules",
        lambda *a, **kw: SimpleNamespace(findings=[f]),
    )
    result = plan_anchor_routes(_make_4layer_board(), _usb_config(search_budget=24))
    assert result.search["stop_reason"] == "no_improvement"
    assert result.search["attempts"] == 5
    assert result.status == "blocked" and not result.rule_check_passed
    assert "patches" not in result.to_compact_dict()


def test_two_ports_are_not_length_matched_to_each_other():
    cfg = AnchorRouteConfig(
        spans=tuple(
            SpanSpec(
                name,
                pair=name,
                nets=(name + "_P", name + "_N"),
                start_endpoint=(5.0, y),
                end_endpoint=(x, y),
            )
            for name, y, x in [("USB1", 10.0, 12.0), ("USB2", 25.0, 37.0)]
        )
    )
    result = plan_anchor_routes(_make_4layer_board(), cfg)
    assert result.status == "planned", result.to_compact_dict()
    assert len(result.patches) == 2
    assert len(result.meander_plan["pairs"]) == 2
    assert all(p["status"] == "already_matched" for p in result.meander_plan["pairs"])


def test_anchors_and_orchestrate_share_search_contract():
    import pytest
    from pydantic import ValidationError

    from eprjphys.mcp.schemas.remedy import RemedyAnchorsRequest
    from eprjphys.mcp.schemas.workbench import WorkbenchOrchestrateRequest

    payload = dict(
        search_budget=3,
        impedance_tolerance_pct=5,
        spans=[
            dict(
                span_id="usb",
                start_endpoint="U",
                end_endpoint="USBC1.B6,USBC1.B7",
                constraints=dict(coplanar_gap_mm=0.45),
            )
        ],
    )
    for model in (RemedyAnchorsRequest, WorkbenchOrchestrateRequest):
        parsed = anchor_route_config_from_dict(model(**payload).model_dump(exclude_none=True))
        assert parsed.search_budget == 3 and parsed.impedance_tolerance_pct == 5
        assert parsed.spans[0].constraints.coplanar_gap_mm == 0.45
        for field, value in (
            ("search_budget", 25),
            ("search_budget", 0),
            ("impedance_tolerance_pct", 100),
        ):
            with pytest.raises(ValidationError):
                model(**{**payload, field: value})


def test_rule_feedback_routes_around_reported_location(monkeypatch):
    from types import SimpleNamespace

    from shapely.geometry import LineString, Point

    from eprjphys.patching import anchor_router
    from eprjphys.solvers.diff_geometry_rules import DiffGeometryFinding

    obstacle = Point(14.0, 20.0)

    def check(board, nets, pairs):
        assert any((p, n) == ("USB_DP", "USB_DM") for _, p, n in pairs)
        nearby = any(
            LineString([t.start_mm, t.end_mm]).distance(obstacle) < 0.45 for t in board.traces
        )
        f = DiffGeometryFinding(
            rule_id="SI_HS_PATH_XTALK",
            severity="error",
            blocking=True,
            net="USB_DP",
            message="near",
            limit=0.5,
            measured=0.1,
            unit="mm",
            at_mm=(14.0, 20.0),
        )
        return SimpleNamespace(findings=[f] if nearby else [])

    monkeypatch.setattr(anchor_router, "evaluate_diff_geometry_rules", check)
    result = plan_anchor_routes(_make_4layer_board(), _usb_config())
    assert result.status == "planned" and 2 <= result.search["attempts"] <= 3, result.search
    assert result.search["history"][1]["avoid"]
    assert result.search["rejections"]["SI_HS_PATH_XTALK"] == 1


def test_partial_and_invalid_layer_previews_cannot_emit_patches():
    from dataclasses import replace

    cfg = _usb_config()
    partial = replace(
        cfg, spans=(*cfg.spans, replace(cfg.spans[0], span_id="branch", end_endpoint="MISSING"))
    )
    p = plan_anchor_routes(_make_4layer_board(), partial)
    assert p.status == "blocked" and not p.patches
    assert p.search["attempts"] == 1
    invalid = replace(
        cfg,
        anchors=(AnchorNode("S", 10.0, 20.0, "no_such_layer"),),
        spans=(replace(cfg.spans[0], start_endpoint="S"),),
    )
    p = plan_anchor_routes(_make_4layer_board(), invalid)
    assert p.status == "blocked" and not p.patches
    assert "PAIR_PATCH_SKIPPED" in p.search["rejections"]


def test_cpwg_target_and_cancellation():
    import threading
    from dataclasses import replace

    import pytest

    from eprjphys.solvers.worker_runner import SolverWorkerError, current_cancel

    cfg = _usb_config()
    spec = replace(
        cfg.spans[0], constraints=SpanConstraint(coplanar_gap_mm=0.45, tune_allowed=False)
    )
    p = plan_anchor_routes(_make_4layer_board(), replace(cfg, spans=(spec,)))
    assert p.status == "planned"
    assert abs(p.spans[0].computed_impedance_ohm - 90) < 0.05
    signal = threading.Event()
    signal.set()
    token = current_cancel.set(signal)
    try:
        with pytest.raises(SolverWorkerError, match="Cancelled"):
            plan_anchor_routes(_make_4layer_board(), cfg)
    finally:
        current_cancel.reset(token)


def test_two_layer_usb_rejects_thin_route_and_solves_unfixed_geometry():
    from dataclasses import replace

    board = _make_4layer_board()
    board.stackup = [
        replace(board.stackup[0], name="Top Layer"),
        replace(board.stackup[1], thickness_m=0.00153),
        replace(board.stackup[-1], name="Bottom Layer"),
    ]
    cfg = _usb_config()
    for width, gap in ((0.19, 0.16), (None, None)):
        c = SpanConstraint(
            width_mm=width,
            gap_mm=gap,
            target_impedance_ohm=90,
            coplanar_gap_mm=0.45,
            tune_allowed=False,
        )
        request = replace(cfg, spans=(replace(cfg.spans[0], constraints=c),))
        plan = plan_anchor_routes(board, request)
        assert plan.search["attempts"] == 1
        if width:
            assert plan.status == "blocked" and not plan.patches
            assert plan.spans[0].computed_impedance_ohm > 99
        else:
            assert plan.status == "planned" and plan.rule_check_passed
            assert abs(plan.spans[0].computed_impedance_ohm - 90) < 0.05


def test_locked_width_solves_free_spacing_for_tight_tolerance():
    from dataclasses import replace

    cfg = _usb_config(impedance_tolerance_pct=0.1)
    spec = replace(cfg.spans[0], constraints=SpanConstraint(width_mm=0.28, tune_allowed=False))
    plan = plan_anchor_routes(_make_4layer_board(), replace(cfg, spans=(spec,)))
    assert plan.status == "planned" and plan.search["attempts"] == 2
    assert plan.spans[0].width_mm == 0.28
    assert abs(plan.spans[0].computed_impedance_ohm - 90) < 0.09


def test_layer_mismatch_requires_explicit_transition():
    cfg = AnchorRouteConfig(
        pair="USB",
        nets=("USB_P", "USB_N"),
        anchors=(
            AnchorNode("s", 10.0, 20.0, "TopLayer"),
            AnchorNode("e", 22.0, 20.0, "BottomLayer"),
        ),
    )
    plan = plan_anchor_routes(_make_4layer_board(), cfg)
    assert plan.status == "blocked" and "via_pair" in plan.blocked_reason
    assert plan.search["attempts"] == 1 and not plan.patches


def test_pair_tracks_land_at_actual_via_centers_on_both_layers():
    from dataclasses import replace

    cfg = _usb_config()
    via = AnchorNode("V", 14.0, 20.0, "TopLayer", kind="via_pair", via_to_layer="BottomLayer")
    span = replace(cfg.spans[0], via_anchors=("V",))
    cfg = replace(cfg, spans=(span,), anchors=(via,))
    plan = plan_anchor_routes(_make_4layer_board(), cfg)
    assert plan.status == "planned", plan.to_compact_dict()
    patch = plan.patches[0].params
    assert len(patch["vias_mm"]) == 2
    for item in patch["vias_mm"]:
        center = [item["x_mm"], item["y_mm"]]
        top, bottom = [t for t in patch["tracks_mm"] if t["net"] == item["net"]]
        assert top["lines_mm"][-1][2:] == center
        assert bottom["lines_mm"][0][:2] == center
        length = sum(
            math.dist(segment[:2], segment[2:])
            for track in (top, bottom)
            for segment in track["lines_mm"]
        )
        assert abs(plan.spans[0].length_mm_by_net[item["net"]] - length) < 0.0002
    short = replace(cfg, anchors=(replace(via, x_mm=10.05),), search_budget=1)
    blocked = plan_anchor_routes(_make_4layer_board(), short)
    assert blocked.status == "blocked" and not blocked.patches


def test_reject_even_a_tiny_connector_backtrack():
    from eprjphys.patching.anchor_search import _validate_copper

    board = _make_4layer_board()
    cfg = _usb_config()
    plan = plan_anchor_routes(board, cfg)
    assert plan.status == "planned"
    track = plan.patches[0].params["tracks_mm"][0]
    x, y, x2, y2 = track["lines_mm"][-1]
    assert x2 > x and y == y2
    track["lines_mm"].append([x2, y2, x2 + 0.01, y2])
    assert not _validate_copper(board, cfg, plan)
    track["lines_mm"][-1][-2] = x2 - 0.01
    findings = _validate_copper(board, cfg, plan)
    assert any(f["rule_id"] == "PAIR_BACKTRACK" and f["at_mm"] == [x2, y2] for f in findings)


@pytest.mark.integration
def test_one_route_preview_selects_one_writer(tmp_path, monkeypatch):
    from conftest import McpSyncTestClient
    from eprjphys.services import route_dispatch

    board = _make_4layer_board()
    path = tmp_path / "test.epro2"
    path.write_bytes(b"test snapshot")
    monkeypatch.setattr(route_dispatch, "route_source", lambda *a, **kw: (board, "pcb-A"))
    payload = dict(
        board_path=str(path),
        target_document_uuid="pcb-A",
        pair="USB_D",
        nets=["USB_DP", "USB_DM"],
        anchors=[
            dict(node_id=node, x_mm=x, y_mm=20, layer="TopLayer")
            for node, x in [("A", 10), ("B", 18)]
        ],
        spans=[dict(span_id="trunk", start_endpoint="A", end_endpoint="B")],
    )
    client = McpSyncTestClient()

    def plan(**opts):
        return client.call_dict("eprjphys_patch_plan_route", {**payload, **opts})

    gateway = plan(writer="gateway")
    assert gateway.get("status") == "planned", gateway
    execution = gateway["execution"]
    assert execution["state"] == "ready_for_gateway"
    assert execution["reserved_nets"] == ["USB_DM", "USB_DP"]
    assert not gateway["patch_refs"] and not gateway.get("patches")
    assert not execution["committed"] and not execution["automatic_fallback"]
    action, = execution["actions"]
    assert action["action"] == "route_tracks" and action["pcbUuid"] == "pcb-A"
    assert {t["net"] for t in action["tracks"]} == {"USB_DP", "USB_DM"}
    implicit = plan(writer="gateway", spans=[])
    assert implicit["execution"]["actions"] == execution["actions"]
    panel = plan()
    assert panel["execution"]["state"] == "ready_for_panel"
    assert "actions" not in panel["execution"] and panel["patch_refs"]
    assert "_route_batch" not in panel["patches"][0]
    assert panel["spans"][0]["lock"] and not gateway["spans"][0]["lock"]
    assert gateway["spans"][0]["width_mm"] == panel["spans"][0]["width_mm"]
    for opts in (
        dict(spans=[{**payload["spans"][0], "constraints": {"lock": True}}]),
        dict(spans=[{**payload["spans"][0], "start_endpoint": "missing"}]),
        dict(run_freerouting=True),
        dict(target_document_uuid="pcb-B"),
    ):
        result = plan(writer="gateway", **opts)
        assert result["status"] == "blocked"
        assert result["execution"]["state"] == "blocked"
        assert not result["patch_refs"] and not result.get("patches")
        assert "actions" not in result["execution"]


def test_existing_route_blocks_second_additive_writer():
    board = _make_4layer_board()
    cfg = _usb_config()
    plan = plan_anchor_routes(board, cfg)
    applied, _ = apply_patches_to_geometry(board, plan.patches)
    duplicate = plan_anchor_routes(applied, cfg)
    assert duplicate.status == "blocked" and not duplicate.patches
    assert duplicate.search["attempts"] == 1
    assert duplicate.search["stop_reason"] == "existing_route_conflict"


def test_anchor_router_uses_shared_gnd_via_predicate():
    from eprjphys.patching import anchor_router, gnd_via_relocation

    assert not hasattr(anchor_router, "_is_standalone_gnd_via")
    assert anchor_router.is_standalone_gnd_via is gnd_via_relocation.is_standalone_gnd_via


def test_anchor_gnd_via_relocation_rejects_tht_pad_via():
    from shapely.geometry import LineString

    from eprjphys.patching import anchor_router
    from eprjphys.patching.gnd_via_relocation import is_standalone_gnd_via

    tht_via = Via(
        net="GND",
        x_mm=15.0,
        y_mm=20.0,
        drill_mm=0.8,
        pad_mm=1.4,
        start_layer="TopLayer",
        end_layer="BottomLayer",
        is_tht_pad=True,
    )
    board = _make_4layer_board()
    board.vias.append(tht_via)
    assert is_standalone_gnd_via(board, tht_via) is False

    patches = anchor_router._try_relocate_blocking_gnd_vias(
        board,
        "TopLayer",
        LineString([(10.0, 20.0), (20.0, 20.0)]),
        env_half_mm=0.4,
        clearance_mm=0.15,
        patch_counter=[0],
    )
    assert patches == []


def test_anchor_gnd_via_relocation_ignores_placeholder_pad():
    from shapely.geometry import LineString

    from eprjphys.patching import anchor_router
    from eprjphys.patching.gnd_via_relocation import is_standalone_gnd_via

    stitch_via = Via(
        net="GND",
        x_mm=15.0,
        y_mm=20.0,
        drill_mm=0.3,
        pad_mm=0.6,
        start_layer="TopLayer",
        end_layer="BottomLayer",
    )
    placeholder_pad = Pad(
        refdes="J_MOUNT",
        pin="1",
        net="GND",
        layer="TopLayer",
        x_mm=15.1,
        y_mm=20.1,
        width_mm=1.2,
        height_mm=1.2,
        is_placeholder=True,
    )
    board = _make_4layer_board()
    board.pads.append(placeholder_pad)
    board.vias.append(stitch_via)
    assert is_standalone_gnd_via(board, stitch_via) is True

    patches = anchor_router._try_relocate_blocking_gnd_vias(
        board,
        "TopLayer",
        LineString([(10.0, 20.0), (20.0, 20.0)]),
        env_half_mm=0.4,
        clearance_mm=0.15,
        patch_counter=[0],
    )
    assert len(patches) == 1
    assert patches[0].kind == PatchKind.MOVE_STITCHING_VIA
    assert patches[0].params["action"] == "move"


def test_anchor_gnd_via_relocation_rejects_exact_noncircular_pad_proximity():
    from shapely.geometry import LineString

    from eprjphys.patching import anchor_router
    from eprjphys.patching.gnd_via_relocation import is_standalone_gnd_via

    # Center-to-center distance is 1.4 mm (>= 0.85 mm), while the elongated rectangular pad
    # extends +/- 1.2 mm in X so the exact pad edge is only 0.20 mm (< 0.35 mm) from the via.
    stitch_via = Via(
        net="GND",
        x_mm=15.0,
        y_mm=20.0,
        drill_mm=0.3,
        pad_mm=0.6,
        start_layer="TopLayer",
        end_layer="BottomLayer",
    )
    rect_pad = Pad(
        refdes="SH1",
        pin="1",
        net="GND",
        layer="TopLayer",
        x_mm=16.4,
        y_mm=20.0,
        width_mm=2.4,
        height_mm=0.4,
    )
    board = _make_4layer_board()
    board.pads.append(rect_pad)
    board.vias.append(stitch_via)
    assert is_standalone_gnd_via(board, stitch_via) is False

    patches = anchor_router._try_relocate_blocking_gnd_vias(
        board,
        "TopLayer",
        LineString([(10.0, 20.0), (20.0, 20.0)]),
        env_half_mm=0.4,
        clearance_mm=0.15,
        patch_counter=[0],
    )
    assert patches == []


def test_anchor_gnd_via_relocation_rejects_mid_segment_gnd_trace():
    from shapely.geometry import LineString

    from eprjphys.patching import anchor_router
    from eprjphys.patching.gnd_via_relocation import is_standalone_gnd_via

    stitch_via = Via(
        net="GND",
        x_mm=15.0,
        y_mm=20.0,
        drill_mm=0.3,
        pad_mm=0.6,
        start_layer="TopLayer",
        end_layer="BottomLayer",
    )
    gnd_trace = TraceSegment(
        net="GND",
        layer="TopLayer",
        start_mm=(15.0, 10.0),
        end_mm=(15.0, 30.0),
        width_mm=0.25,
    )
    board = _make_4layer_board()
    board.traces.append(gnd_trace)
    board.vias.append(stitch_via)
    assert is_standalone_gnd_via(board, stitch_via) is False

    patches = anchor_router._try_relocate_blocking_gnd_vias(
        board,
        "TopLayer",
        LineString([(10.0, 20.0), (20.0, 20.0)]),
        env_half_mm=0.4,
        clearance_mm=0.15,
        patch_counter=[0],
    )
    assert patches == []
