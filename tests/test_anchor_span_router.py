"""Unit tests for generalized Anchor-Node & Trunk/Branch Span Constrained Router."""

from __future__ import annotations

import math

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
    assert plan.status == "planned"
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
