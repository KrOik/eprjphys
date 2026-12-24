"""Tests for physics-based SI & differential geometry rules (5 rules + keepout extractor)."""

from __future__ import annotations

import math

import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    KeepoutRegion,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.report.rule_catalog import get_rule
from eprjphys.solvers.diff_geometry_rules import (
    DIFF_GEOMETRY_RULE_IDS,
    SI_DIFF_ASYMMETRIC_FANOUT,
    SI_DIFF_GAP_UNIFORMITY,
    SI_DIFF_WIDTH_UNIFORMITY,
    SI_ESD_BYPASS_TRACE,
    SI_HS_PATH_XTALK,
    SI_MEANDER_GEOMETRY,
    SI_PAD_BLOAT_WITHOUT_TAPER,
    SI_PWR_THIN_FEED,
    SI_RETURN_GROUND_CROWDING,
    SI_SAME_NET_REDUNDANT_LOOP,
    SI_TRACE_RIGHT_OR_ACUTE_ANGLE,
    SI_XTAL_BODY_KEEPOUT,
    SI_XTAL_PROXIMITY,
    EsdPinPair,
    detect_flow_through_esd_pairs,
    evaluate_diff_geometry_rules,
    extract_si_keepout_zones,
    filter_waived_esd_drc_violations,
    trunk_nominal_width_mm,
)


def _four_layer_stackup() -> tuple[StackupLayer, ...]:
    return (
        StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6),
        StackupLayer(
            name="Prepreg1", index=1, kind="dielectric", thickness_m=0.20e-3, permittivity=4.2
        ),
        StackupLayer(name="Inner1", index=2, kind="copper", thickness_m=35e-6),
        StackupLayer(
            name="Core", index=3, kind="dielectric", thickness_m=1.06e-3, permittivity=4.2
        ),
        StackupLayer(name="Inner2", index=4, kind="copper", thickness_m=35e-6),
        StackupLayer(
            name="Prepreg2", index=5, kind="dielectric", thickness_m=0.20e-3, permittivity=4.2
        ),
        StackupLayer(name="BottomLayer", index=6, kind="copper", thickness_m=35e-6),
    )


def _make_board(
    *,
    traces: list[TraceSegment] | None = None,
    pads: list[Pad] | None = None,
    vias: list[Via] | None = None,
    components: list[Component] | None = None,
) -> BoardGeometry:
    gnd_poly = CopperPolygon(
        net="GND",
        layer="Inner1",
        exterior_mm=((0.0, 0.0), (60.0, 0.0), (60.0, 40.0), (0.0, 40.0)),
    )
    return BoardGeometry(
        name="diff_geo_test",
        stackup=list(_four_layer_stackup()),
        traces=list(traces or ()),
        pads=list(pads or ()),
        vias=list(vias or ()),
        components=list(components or ()),
        polygons=[gnd_poly],
    )


# ---------------------------------------------------------------------------
# Rule 1: SI_DIFF_WIDTH_UNIFORMITY
# ---------------------------------------------------------------------------
def test_diff_width_uniformity_flags_widening_and_exempts_pad_fanout() -> None:
    # Nominal trunk width 0.20 mm, gap 0.15 mm (center spacing 0.35 mm).
    # Pad at (2, 10) has short 0.12 mm neckdown within 1.5 mm -> MUST be exempted.
    # Trunk segment (12, 10) -> (18, 10) widened to 0.32 mm -> MUST be flagged with ΔZ_diff & |Γ|.
    pads = [
        Pad(
            refdes="U1",
            pin="1",
            net="USB_DP",
            layer="TopLayer",
            x_mm=2.0,
            y_mm=10.0,
            width_mm=0.3,
            height_mm=0.3,
        ),
        Pad(
            refdes="U1",
            pin="2",
            net="USB_DM",
            layer="TopLayer",
            x_mm=2.0,
            y_mm=10.35,
            width_mm=0.3,
            height_mm=0.3,
        ),
    ]
    traces = [
        # Exempted fanout neckdown (wholly within 1.5 mm of pad at x=2.0)
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(2.0, 10.0), end_mm=(3.0, 10.0), width_mm=0.12
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(2.0, 10.35),
            end_mm=(3.0, 10.35),
            width_mm=0.12,
        ),
        # Uniform trunk
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(3.0, 10.0), end_mm=(12.0, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(3.0, 10.35),
            end_mm=(25.0, 10.35),
            width_mm=0.20,
        ),
        # Unnecessary widening on USB_DP trunk (0.32 mm vs 0.20 mm)
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(12.0, 10.0),
            end_mm=(18.0, 10.0),
            width_mm=0.32,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(18.0, 10.0),
            end_mm=(25.0, 10.0),
            width_mm=0.20,
        ),
    ]
    board = _make_board(traces=traces, pads=pads)

    assert trunk_nominal_width_mm(board, "USB_DP", "TopLayer") == pytest.approx(0.20, abs=1e-4)

    report = evaluate_diff_geometry_rules(board, rules=[SI_DIFF_WIDTH_UNIFORMITY])
    assert len(report.findings) == 1
    f = report.findings[0]
    assert f.rule_id == SI_DIFF_WIDTH_UNIFORMITY
    assert f.severity == "warning"
    assert f.blocking is False
    assert f.net == "USB_DP"
    assert f.layer == "TopLayer"
    assert f.measured == pytest.approx(0.32, abs=1e-4)
    assert f.limit == pytest.approx(0.20, abs=1e-4)
    assert f.at_mm == pytest.approx((15.0, 10.0), abs=1e-3)
    assert f.details["delta_z_diff_ohm"] < 0.0  # Wider trace lowers Z_diff
    assert f.details["gamma"] > 0.02


def test_diff_width_uniformity_clean_trunk_passes() -> None:
    traces = [
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(5.0, 10.0), end_mm=(25.0, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(5.0, 10.35),
            end_mm=(25.0, 10.35),
            width_mm=0.20,
        ),
    ]
    report = evaluate_diff_geometry_rules(
        _make_board(traces=traces), rules=[SI_DIFF_WIDTH_UNIFORMITY]
    )
    assert report.findings == ()


# ---------------------------------------------------------------------------
# Rule 2: SI_DIFF_GAP_UNIFORMITY
# ---------------------------------------------------------------------------
def test_diff_gap_uniformity_flags_belly_split() -> None:
    # Nominal gap = 0.15 mm (y=10.0 vs y=10.35, width=0.20 -> edge gap = 0.15 mm).
    # Middle section x=[14..20] widens USB_DP down to y=9.2 (edge gap = 0.95 mm > 0.225 mm).
    traces = [
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(4.0, 10.0), end_mm=(13.2, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(13.2, 10.0), end_mm=(14.0, 9.2), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(14.0, 9.2), end_mm=(20.0, 9.2), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(20.0, 9.2), end_mm=(20.8, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(20.8, 10.0),
            end_mm=(32.0, 10.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(4.0, 10.35),
            end_mm=(32.0, 10.35),
            width_mm=0.20,
        ),
    ]
    report = evaluate_diff_geometry_rules(
        _make_board(traces=traces), rules=[SI_DIFF_GAP_UNIFORMITY]
    )
    assert len(report.findings) == 1
    f = report.findings[0]
    assert f.rule_id == SI_DIFF_GAP_UNIFORMITY
    assert f.measured > 0.8
    assert f.details["span_mm"] > 5.0
    assert f.details["delta_z_diff_ohm"] > 0.0  # Wider gap raises Z_diff toward 2*Z0


def test_diff_gap_uniformity_excludes_fanout_and_arc_phase_bump() -> None:
    pads = [
        Pad(
            refdes="U1",
            pin="1",
            net="USB_DP",
            layer="TopLayer",
            x_mm=2.0,
            y_mm=9.0,
            width_mm=0.3,
            height_mm=0.3,
        ),
        Pad(
            refdes="U1",
            pin="2",
            net="USB_DM",
            layer="TopLayer",
            x_mm=2.0,
            y_mm=11.0,
            width_mm=0.3,
            height_mm=0.3,
        ),
    ]
    traces = [
        # Fanout within 1.5 mm of pads
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(2.0, 9.0), end_mm=(3.0, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DM", layer="TopLayer", start_mm=(2.0, 11.0), end_mm=(3.0, 10.35), width_mm=0.20
        ),
        # Tightly coupled trunk
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(3.0, 10.0), end_mm=(12.0, 10.0), width_mm=0.20
        ),
        # Valid arc phase bump (editable=False)
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(12.0, 10.0),
            end_mm=(13.0, 9.4),
            width_mm=0.20,
            editable=False,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(13.0, 9.4),
            end_mm=(14.0, 10.0),
            width_mm=0.20,
            editable=False,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(14.0, 10.0),
            end_mm=(28.0, 10.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(3.0, 10.35),
            end_mm=(28.0, 10.35),
            width_mm=0.20,
        ),
    ]
    report = evaluate_diff_geometry_rules(
        _make_board(traces=traces, pads=pads), rules=[SI_DIFF_GAP_UNIFORMITY]
    )
    assert report.findings == ()


# ---------------------------------------------------------------------------
# Rule 3: SI_MEANDER_GEOMETRY
# ---------------------------------------------------------------------------
def test_meander_geometry_flags_90deg_acute_and_tight_self_coupling() -> None:
    # h_diel = 0.20 mm, W = 0.20 mm -> min self-coupling gap = max(3*0.2, 3*0.2) = 0.60 mm.
    # Build a 90-deg square meander with arm pitch = 0.40 mm (edge gap = 0.20 mm < 0.60 mm)
    # plus an acute foldback corner.
    traces = [
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(5.0, 10.0), end_mm=(10.0, 10.0), width_mm=0.20
        ),
        # 90-deg corner at (10, 10)
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.0, 10.0),
            end_mm=(10.0, 13.0),
            width_mm=0.20,
        ),
        # 90-deg corner at (10, 13), narrow top bar 0.40 mm -> arm edge gap = 0.20 mm < 0.60 mm
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.0, 13.0),
            end_mm=(10.4, 13.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.4, 13.0),
            end_mm=(10.4, 10.0),
            width_mm=0.20,
        ),
        # Acute corner at (10.4, 10.0) going back up-right at 135 deg deflection
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.4, 10.0),
            end_mm=(12.4, 12.0),
            width_mm=0.20,
        ),
        # Partner net far enough to form a pair
        TraceSegment(
            net="USB_DM", layer="TopLayer", start_mm=(5.0, 9.65), end_mm=(15.0, 9.65), width_mm=0.20
        ),
    ]
    report = evaluate_diff_geometry_rules(_make_board(traces=traces), rules=[SI_MEANDER_GEOMETRY])
    subrules = {f.details.get("subrule") for f in report.findings}
    assert "corner_geometry" in subrules
    assert "self_coupling_spacing" in subrules
    issues = {
        f.details.get("issue")
        for f in report.findings
        if f.details.get("subrule") == "corner_geometry"
    }
    assert "未倒角 90° 直角" in issues
    assert "锐角折弯" in issues


def test_meander_geometry_clean_45deg_and_arc_pass() -> None:
    # Clean 45-deg bump with arm center spacing = 1.2 mm (edge gap = 1.0 mm >= 0.60 mm)
    traces = [
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(5.0, 10.0), end_mm=(10.0, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.0, 10.0),
            end_mm=(10.5, 10.5),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.5, 10.5),
            end_mm=(10.5, 12.5),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.5, 12.5),
            end_mm=(11.0, 13.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(11.0, 13.0),
            end_mm=(12.2, 13.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(12.2, 13.0),
            end_mm=(12.7, 12.5),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(12.7, 12.5),
            end_mm=(12.7, 10.5),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(12.7, 10.5),
            end_mm=(13.2, 10.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(13.2, 10.0),
            end_mm=(20.0, 10.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM", layer="TopLayer", start_mm=(5.0, 9.65), end_mm=(20.0, 9.65), width_mm=0.20
        ),
    ]
    report = evaluate_diff_geometry_rules(_make_board(traces=traces), rules=[SI_MEANDER_GEOMETRY])
    assert report.findings == ()


# ---------------------------------------------------------------------------
# Rule 4: SI_XTAL_PROXIMITY (severity="error", blocking=True)
# ---------------------------------------------------------------------------
def test_xtal_proximity_blocks_hs_and_analog_within_1_5mm() -> None:
    comps = [
        Component(
            refdes="Y1",
            component_id="c1",
            layer="TopLayer",
            x_mm=20.0,
            y_mm=20.0,
            footprint="SMD3225_4P",
            value="25MHz",
        ),
        Component(
            refdes="Y2",
            component_id="c2",
            layer="TopLayer",
            x_mm=45.0,
            y_mm=20.0,
            footprint="SMD3225_4P",
            value="32.768kHz",
            dnp=True,  # DNP crystal must be skipped
        ),
    ]
    pads = [
        Pad(
            refdes="Y1",
            pin="1",
            net="XTAL_IN",
            layer="TopLayer",
            x_mm=19.0,
            y_mm=19.2,
            width_mm=0.8,
            height_mm=0.8,
        ),
        Pad(
            refdes="Y1",
            pin="3",
            net="XTAL_OUT",
            layer="TopLayer",
            x_mm=21.0,
            y_mm=20.8,
            width_mm=0.8,
            height_mm=0.8,
        ),
        # Sensitive analog pin 0.8 mm from Y1 body -> must flag
        Pad(
            refdes="U2",
            pin="4",
            net="ADC_IN0",
            layer="TopLayer",
            x_mm=20.0,
            y_mm=22.0,
            width_mm=0.4,
            height_mm=0.4,
        ),
    ]
    traces = [
        # High-speed USB_DP passing 0.5 mm below Y1 body (body min y = 18.8)
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(15.0, 18.2),
            end_mm=(25.0, 18.2),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(15.0, 17.85),
            end_mm=(25.0, 17.85),
            width_mm=0.20,
        ),
        # Safe trace 3.0 mm away from Y1 and near DNP Y2 -> must NOT flag
        TraceSegment(
            net="SPI_CLK",
            layer="TopLayer",
            start_mm=(40.0, 19.5),
            end_mm=(50.0, 19.5),
            width_mm=0.20,
        ),
    ]
    board = _make_board(traces=traces, pads=pads, components=comps)
    report = evaluate_diff_geometry_rules(board, rules=[SI_XTAL_PROXIMITY])

    assert report.passed is False
    assert report.blocking_count >= 2
    assert report.error_count == report.blocking_count
    assert "Y1" in report.xtal_components
    assert "Y2" not in report.xtal_components

    by_net = {f.net: f for f in report.findings}
    assert "USB_DP" in by_net
    assert "ADC_IN0" in by_net
    assert "SPI_CLK" not in by_net
    for f in (by_net["USB_DP"], by_net["ADC_IN0"]):
        assert f.severity == "error"
        assert f.blocking is True
        assert f.refdes == "Y1"
        assert f.measured is not None and f.measured < 1.5
        assert f.at_mm is not None


def test_xtal_proximity_passes_when_outside_keepout() -> None:
    comps = [
        Component(
            refdes="X1", component_id="c1", layer="TopLayer", x_mm=20.0, y_mm=20.0, footprint="HC49"
        ),
    ]
    pads = [
        Pad(
            refdes="X1",
            pin="1",
            net="HSE_IN",
            layer="TopLayer",
            x_mm=19.5,
            y_mm=20.0,
            width_mm=0.6,
            height_mm=0.6,
        ),
        Pad(
            refdes="X1",
            pin="2",
            net="HSE_OUT",
            layer="TopLayer",
            x_mm=20.5,
            y_mm=20.0,
            width_mm=0.6,
            height_mm=0.6,
        ),
    ]
    traces = [
        # 5 mm away from X1
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.0, 14.0),
            end_mm=(30.0, 14.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(10.0, 13.65),
            end_mm=(30.0, 13.65),
            width_mm=0.20,
        ),
    ]
    report = evaluate_diff_geometry_rules(
        _make_board(traces=traces, pads=pads, components=comps), rules=[SI_XTAL_PROXIMITY]
    )
    assert report.passed is True
    assert report.findings == ()


# ---------------------------------------------------------------------------
# Rule 5: SI_HS_PATH_XTALK (severity="error", blocking=True)
# ---------------------------------------------------------------------------
def test_hs_path_xtalk_blocks_close_diff_pairs_and_allows_well_separated() -> None:
    # Pair 1: USB_DP (y=10.0), USB_DM (y=10.35), W=0.20, S_diff=0.15 -> req_gap = 0.60 mm.
    # Pair 2: HDMI_D0P (y=10.75), HDMI_D0N (y=11.10) -> gap = 0.20 mm < 0.60 mm over 15 mm!
    close_traces = [
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(5.0, 10.0), end_mm=(20.0, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(5.0, 10.35),
            end_mm=(20.0, 10.35),
            width_mm=0.20,
        ),
        TraceSegment(
            net="HDMI_D0P",
            layer="TopLayer",
            start_mm=(5.0, 10.75),
            end_mm=(20.0, 10.75),
            width_mm=0.20,
        ),
        TraceSegment(
            net="HDMI_D0N",
            layer="TopLayer",
            start_mm=(5.0, 11.10),
            end_mm=(20.0, 11.10),
            width_mm=0.20,
        ),
    ]
    report = evaluate_diff_geometry_rules(
        _make_board(traces=close_traces), rules=[SI_HS_PATH_XTALK]
    )
    assert report.passed is False
    assert report.blocking_count >= 1
    assert all(f.severity == "error" and f.blocking for f in report.findings)
    # Intra-pair mates must NEVER be flagged against each other
    for f in report.findings:
        assert set(f.nets) != {"USB_DP", "USB_DM"}
        assert set(f.nets) != {"HDMI_D0P", "HDMI_D0N"}

    # Move HDMI pair to y=13.0 (edge gap = 2.45 mm >> 0.60 mm) -> must pass!
    far_traces = [
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(5.0, 10.0), end_mm=(20.0, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(5.0, 10.35),
            end_mm=(20.0, 10.35),
            width_mm=0.20,
        ),
        TraceSegment(
            net="HDMI_D0P",
            layer="TopLayer",
            start_mm=(5.0, 13.0),
            end_mm=(20.0, 13.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="HDMI_D0N",
            layer="TopLayer",
            start_mm=(5.0, 13.35),
            end_mm=(20.0, 13.35),
            width_mm=0.20,
        ),
    ]
    report_ok = evaluate_diff_geometry_rules(
        _make_board(traces=far_traces), rules=[SI_HS_PATH_XTALK]
    )
    assert report_ok.passed is True
    assert report_ok.findings == ()


def test_hs_path_xtalk_catches_pin_fanout_proximity() -> None:
    # Short HS trace passing right next to a foreign HS pad (gap ~0.10 mm)
    pads = [
        Pad(
            refdes="U1",
            pin="10",
            net="HDMI_D0P",
            layer="TopLayer",
            x_mm=10.0,
            y_mm=10.4,
            width_mm=0.4,
            height_mm=0.4,
        ),
    ]
    traces = [
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(9.5, 10.0), end_mm=(10.5, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DM", layer="TopLayer", start_mm=(9.5, 9.65), end_mm=(10.5, 9.65), width_mm=0.20
        ),
    ]
    report = evaluate_diff_geometry_rules(
        _make_board(traces=traces, pads=pads), rules=[SI_HS_PATH_XTALK]
    )
    assert report.passed is False
    assert any(f.details.get("trigger") == "pin_fanout_proximity" for f in report.findings)


# ---------------------------------------------------------------------------
# Keepout zone extractor & catalog/review integration
# ---------------------------------------------------------------------------
def test_extract_si_keepout_zones_respects_exclude_nets() -> None:
    comps = [
        Component(
            refdes="Y1",
            component_id="c1",
            layer="TopLayer",
            x_mm=20.0,
            y_mm=20.0,
            footprint="SMD3225",
        ),
    ]
    traces = [
        TraceSegment(
            net="XTAL_IN",
            layer="TopLayer",
            start_mm=(20.0, 20.0),
            end_mm=(23.0, 20.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(5.0, 10.0), end_mm=(20.0, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(5.0, 10.35),
            end_mm=(20.0, 10.35),
            width_mm=0.20,
        ),
        TraceSegment(
            net="HDMI_D0P",
            layer="TopLayer",
            start_mm=(5.0, 15.0),
            end_mm=(20.0, 15.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="HDMI_D0N",
            layer="TopLayer",
            start_mm=(5.0, 15.35),
            end_mm=(20.0, 15.35),
            width_mm=0.20,
        ),
    ]
    board = _make_board(traces=traces, components=comps)
    zones = extract_si_keepout_zones(
        board, exclude_nets=("USB_DP", "USB_DM"), xtal_clearance_mm=1.5
    )

    kinds = {z.kind for z in zones}
    assert "xtal_keepout" in kinds
    assert "hs_path_keepout" in kinds
    source_nets = {z.source_net for z in zones if z.source_net}
    assert "USB_DP" not in source_nets
    assert "USB_DM" not in source_nets
    assert "HDMI_D0P" in source_nets
    assert any(z.source_ref == "Y1" and z.layer is None and z.clearance_mm == 1.5 for z in zones)
    for z in zones:
        assert len(z.polygon_mm) >= 4
        assert math.isfinite(z.radius_mm) and z.radius_mm > 0.0


def test_all_five_rules_registered_in_catalog() -> None:
    for code in DIFF_GEOMETRY_RULE_IDS:
        rule = get_rule(code)
        assert rule is not None, f"Missing RuleInfo for {code}"
        assert rule.group == "信号"
        assert rule.name and rule.why and rule.fix_hint


def test_design_review_includes_diff_geometry_metrics_and_findings() -> None:
    from eprjphys.solvers.design_review import review_board

    comps = [
        Component(
            refdes="Y1",
            component_id="c1",
            layer="TopLayer",
            x_mm=20.0,
            y_mm=20.0,
            footprint="SMD3225",
        ),
    ]
    traces = [
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(15.0, 19.2),
            end_mm=(25.0, 19.2),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(15.0, 18.85),
            end_mm=(25.0, 18.85),
            width_mm=0.20,
        ),
    ]
    board = _make_board(traces=traces, components=comps)
    res = review_board(board, {}, {})
    assert "diff_geometry" in res
    assert res["metrics"]["diff_geometry_blocking"] >= 1
    assert res["metrics"]["xtal_proximity_errors"] >= 1
    assert res["metrics"]["xtal_body_keepout_errors"] >= 1
    assert res["diff_geometry"]["passed"] is False


# ---------------------------------------------------------------------------
# Refined SI_DIFF_GAP_UNIFORMITY: single-leg phase bump vs belly/bloated split
# ---------------------------------------------------------------------------
def test_diff_gap_exempts_clean_single_sided_45deg_and_partner_arc_bumps() -> None:
    # 1) Clean single-sided 45-deg trombone bump on USB_DP (span = 3.2 mm <= 4.5 mm), uniform width
    trombone_traces = [
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(4.0, 10.0), end_mm=(10.0, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.0, 10.0),
            end_mm=(10.5, 10.5),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.5, 10.5),
            end_mm=(10.5, 11.8),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.5, 11.8),
            end_mm=(11.0, 12.3),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(11.0, 12.3),
            end_mm=(12.2, 12.3),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(12.2, 12.3),
            end_mm=(12.7, 11.8),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(12.7, 11.8),
            end_mm=(12.7, 10.5),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(12.7, 10.5),
            end_mm=(13.2, 10.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(13.2, 10.0),
            end_mm=(24.0, 10.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM", layer="TopLayer", start_mm=(4.0, 9.65), end_mm=(24.0, 9.65), width_mm=0.20
        ),
    ]
    rep_45 = evaluate_diff_geometry_rules(
        _make_board(traces=trombone_traces), rules=[SI_DIFF_GAP_UNIFORMITY]
    )
    assert rep_45.findings == ()

    # 2) Clean single-sided arc bump on PARTNER leg (USB_DM, editable=False) while USB_DP straight
    partner_arc_traces = [
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(4.0, 10.0), end_mm=(24.0, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DM", layer="TopLayer", start_mm=(4.0, 9.65), end_mm=(11.0, 9.65), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(11.0, 9.65),
            end_mm=(12.0, 8.95),
            width_mm=0.20,
            editable=False,
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(12.0, 8.95),
            end_mm=(13.0, 9.65),
            width_mm=0.20,
            editable=False,
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(13.0, 9.65),
            end_mm=(24.0, 9.65),
            width_mm=0.20,
        ),
    ]
    rep_partner = evaluate_diff_geometry_rules(
        _make_board(traces=partner_arc_traces), rules=[SI_DIFF_GAP_UNIFORMITY]
    )
    assert rep_partner.findings == ()


def test_diff_gap_still_catches_two_sided_symmetric_belly_and_bloated_bulge() -> None:
    # 1) Short two-sided symmetric "belly" split (span = 3.0 mm <= 4.5 mm, BOTH legs bow apart!)
    two_sided_belly = [
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(4.0, 10.35),
            end_mm=(10.0, 10.35),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.0, 10.35),
            end_mm=(10.5, 10.85),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.5, 10.85),
            end_mm=(12.5, 10.85),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(12.5, 10.85),
            end_mm=(13.0, 10.35),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(13.0, 10.35),
            end_mm=(22.0, 10.35),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM", layer="TopLayer", start_mm=(4.0, 10.0), end_mm=(10.0, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(10.0, 10.0),
            end_mm=(10.5, 9.50),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(10.5, 9.50),
            end_mm=(12.5, 9.50),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(12.5, 9.50),
            end_mm=(13.0, 10.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(13.0, 10.0),
            end_mm=(22.0, 10.0),
            width_mm=0.20,
        ),
    ]
    rep_belly = evaluate_diff_geometry_rules(
        _make_board(traces=two_sided_belly), rules=[SI_DIFF_GAP_UNIFORMITY]
    )
    assert len(rep_belly.findings) == 1

    # 2) Single-sided short bump with bloated trace width (0.36 mm vs 0.20 mm nominal) -> MUST flag!
    bloated_bump = [
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(4.0, 10.35),
            end_mm=(10.0, 10.35),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.0, 10.35),
            end_mm=(10.6, 10.95),
            width_mm=0.36,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.6, 10.95),
            end_mm=(12.4, 10.95),
            width_mm=0.36,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(12.4, 10.95),
            end_mm=(13.0, 10.35),
            width_mm=0.36,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(13.0, 10.35),
            end_mm=(22.0, 10.35),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM", layer="TopLayer", start_mm=(4.0, 10.0), end_mm=(22.0, 10.0), width_mm=0.20
        ),
    ]
    rep_bloated = evaluate_diff_geometry_rules(
        _make_board(traces=bloated_bump), rules=[SI_DIFF_GAP_UNIFORMITY]
    )
    assert len(rep_bloated.findings) == 1


# ---------------------------------------------------------------------------
# SI_XTAL_BODY_KEEPOUT (2-layer and 4-layer crystal body dual-layer keepout)
# ---------------------------------------------------------------------------
def test_xtal_body_keepout_blocks_internal_via_copper_pour_and_missing_keepout() -> None:
    two_layer_stackup = [
        StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6),
        StackupLayer(name="Core", index=1, kind="dielectric", thickness_m=1.5e-3, permittivity=4.2),
        StackupLayer(name="BottomLayer", index=2, kind="copper", thickness_m=35e-6),
    ]
    comps = [
        Component(
            refdes="X1",
            component_id="x1",
            layer="TopLayer",
            x_mm=20.0,
            y_mm=20.0,
            footprint="SMD3225_4P",
        ),
    ]
    pads = [
        Pad(
            refdes="X1",
            pin="1",
            net="HSE_IN",
            layer="TopLayer",
            x_mm=18.9,
            y_mm=19.2,
            width_mm=0.9,
            height_mm=0.8,
        ),
        Pad(
            refdes="X1",
            pin="2",
            net="GND",
            layer="TopLayer",
            x_mm=21.1,
            y_mm=19.2,
            width_mm=0.9,
            height_mm=0.8,
        ),
        Pad(
            refdes="X1",
            pin="3",
            net="HSE_OUT",
            layer="TopLayer",
            x_mm=21.1,
            y_mm=20.8,
            width_mm=0.9,
            height_mm=0.8,
        ),
        Pad(
            refdes="X1",
            pin="4",
            net="GND",
            layer="TopLayer",
            x_mm=18.9,
            y_mm=20.8,
            width_mm=0.9,
            height_mm=0.8,
        ),
    ]
    # Bad: internal via at (20, 20), uncut BottomLayer GND pour underneath, no KeepoutRegions
    bad_board = BoardGeometry(
        name="xtal_bad",
        stackup=two_layer_stackup,
        components=comps,
        pads=pads,
        vias=[
            Via(
                net="GND",
                x_mm=20.0,
                y_mm=20.0,
                drill_mm=0.3,
                pad_mm=0.6,
                start_layer="TopLayer",
                end_layer="BottomLayer",
            )
        ],
        polygons=[
            CopperPolygon(
                net="GND",
                layer="BottomLayer",
                exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 40.0), (0.0, 40.0)),
            )
        ],
    )
    rep_bad = evaluate_diff_geometry_rules(bad_board, rules=[SI_XTAL_BODY_KEEPOUT])
    assert rep_bad.passed is False
    assert len(rep_bad.findings) == 1
    f = rep_bad.findings[0]
    assert f.rule_id == SI_XTAL_BODY_KEEPOUT
    assert f.severity == "error" and f.blocking is True
    assert f.refdes == "X1"
    assert set(f.details["reasons"]) == {
        "internal_via",
        "copper_under_crystal",
        "missing_keepout_region",
    }
    assert f.details["bbox_mm"] == pytest.approx([18.45, 18.8, 21.55, 21.2], abs=1e-3)
    assert f.details["internal_vias_mm"] == [[20.0, 20.0]]
    assert set(f.details["missing_keepout_layers"]) == {"TopLayer", "BottomLayer"}

    # Clean: remove internal via, cut hole in BottomLayer GND pour, add Top/Bottom pour keepouts
    ko_ring = ((18.3, 18.6), (21.7, 18.6), (21.7, 21.4), (18.3, 21.4), (18.3, 18.6))
    clean_board = BoardGeometry(
        name="xtal_clean",
        stackup=two_layer_stackup,
        components=comps,
        pads=pads,
        vias=[],
        polygons=[
            CopperPolygon(
                net="GND",
                layer="BottomLayer",
                exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 40.0), (0.0, 40.0)),
                holes_mm=(ko_ring,),
            )
        ],
        keepouts=[
            KeepoutRegion(layer="TopLayer", exterior_mm=ko_ring, prohibit_types=("pour", "via")),
            KeepoutRegion(layer="BottomLayer", exterior_mm=ko_ring, prohibit_types=("pour", "via")),
        ],
    )
    rep_clean = evaluate_diff_geometry_rules(clean_board, rules=[SI_XTAL_BODY_KEEPOUT])
    assert rep_clean.passed is True
    assert rep_clean.findings == ()


# ---------------------------------------------------------------------------
# SI_ESD_BYPASS_TRACE + detect_flow_through_esd_pairs + CI DRC waiver
# ---------------------------------------------------------------------------
def _make_usblc6_board(*, bridge_pins: bool, route_mcu_branch: bool = True) -> BoardGeometry:
    """Build a board with USB connector J1, SOT-23-6 USBLC6-2 (D2), and MCU U1."""
    comps = [
        # Type-C connector J1 has two A6/B6 pads sharing USB1_P (must NOT be misclassified as ESD!)
        Component(
            refdes="J1",
            component_id="j1",
            layer="TopLayer",
            x_mm=4.0,
            y_mm=10.0,
            footprint="USB-C-16P",
        ),
        Component(
            refdes="D2",
            component_id="d2",
            layer="TopLayer",
            x_mm=12.0,
            y_mm=10.0,
            footprint="SOT-23-6",
            value="USBLC6-2SC6",
        ),
        Component(
            refdes="U1",
            component_id="u1",
            layer="TopLayer",
            x_mm=24.0,
            y_mm=10.0,
            footprint="QFN-32",
            value="MCU",
        ),
    ]
    pads = [
        # Connector J1 A6 & B6 shorted on PCB (legitimate connector pin strapping!)
        Pad(
            refdes="J1",
            pin="A6",
            net="USB1_P",
            layer="TopLayer",
            x_mm=4.0,
            y_mm=9.5,
            width_mm=0.3,
            height_mm=0.8,
        ),
        Pad(
            refdes="J1",
            pin="B6",
            net="USB1_P",
            layer="TopLayer",
            x_mm=4.0,
            y_mm=8.8,
            width_mm=0.3,
            height_mm=0.8,
        ),
        Pad(
            refdes="J1",
            pin="A7",
            net="USB1_N",
            layer="TopLayer",
            x_mm=4.0,
            y_mm=10.5,
            width_mm=0.3,
            height_mm=0.8,
        ),
        # D2 (USBLC6-2): Pin 6 & Pin 1 = USB1_P, Pin 4 & Pin 3 = USB1_N, Pin 2 = GND, Pin 5 = VBUS
        Pad(
            refdes="D2",
            pin="6",
            net="USB1_P",
            layer="TopLayer",
            x_mm=11.0,
            y_mm=9.5,
            width_mm=0.5,
            height_mm=0.4,
        ),
        Pad(
            refdes="D2",
            pin="5",
            net="VBUS",
            layer="TopLayer",
            x_mm=11.0,
            y_mm=10.0,
            width_mm=0.5,
            height_mm=0.4,
        ),
        Pad(
            refdes="D2",
            pin="4",
            net="USB1_N",
            layer="TopLayer",
            x_mm=11.0,
            y_mm=10.5,
            width_mm=0.5,
            height_mm=0.4,
        ),
        Pad(
            refdes="D2",
            pin="1",
            net="USB1_P",
            layer="TopLayer",
            x_mm=13.0,
            y_mm=9.5,
            width_mm=0.5,
            height_mm=0.4,
        ),
        Pad(
            refdes="D2",
            pin="2",
            net="GND",
            layer="TopLayer",
            x_mm=13.0,
            y_mm=10.0,
            width_mm=0.5,
            height_mm=0.4,
        ),
        Pad(
            refdes="D2",
            pin="3",
            net="USB1_N",
            layer="TopLayer",
            x_mm=13.0,
            y_mm=10.5,
            width_mm=0.5,
            height_mm=0.4,
        ),
        # MCU U1
        Pad(
            refdes="U1",
            pin="10",
            net="USB1_P",
            layer="TopLayer",
            x_mm=24.0,
            y_mm=9.5,
            width_mm=0.3,
            height_mm=0.3,
        ),
        Pad(
            refdes="U1",
            pin="11",
            net="USB1_N",
            layer="TopLayer",
            x_mm=24.0,
            y_mm=10.5,
            width_mm=0.3,
            height_mm=0.3,
        ),
    ]
    traces = [
        # Legitimate J1 A6-B6 strap
        TraceSegment(
            net="USB1_P", layer="TopLayer", start_mm=(4.0, 8.8), end_mm=(4.0, 9.5), width_mm=0.20
        ),
        # Connector -> ESD input pins (D2.6 & D2.4)
        TraceSegment(
            net="USB1_P", layer="TopLayer", start_mm=(4.0, 9.5), end_mm=(11.0, 9.5), width_mm=0.20
        ),
        TraceSegment(
            net="USB1_N", layer="TopLayer", start_mm=(4.0, 10.5), end_mm=(11.0, 10.5), width_mm=0.20
        ),
    ]
    if route_mcu_branch:
        # ESD output pins (D2.1 & D2.3) -> MCU
        traces.extend(
            [
                TraceSegment(
                    net="USB1_P",
                    layer="TopLayer",
                    start_mm=(13.0, 9.5),
                    end_mm=(24.0, 9.5),
                    width_mm=0.20,
                ),
                TraceSegment(
                    net="USB1_N",
                    layer="TopLayer",
                    start_mm=(13.0, 10.5),
                    end_mm=(24.0, 10.5),
                    width_mm=0.20,
                ),
            ]
        )
    if bridge_pins:
        # ILLEGAL PCB copper bypass straight across D2 body!
        traces.append(
            TraceSegment(
                net="USB1_P",
                layer="TopLayer",
                start_mm=(11.0, 9.5),
                end_mm=(13.0, 9.5),
                width_mm=0.20,
            )
        )
    return _make_board(traces=traces, pads=pads, components=comps)


def test_detect_flow_through_esd_pairs_and_bypass_trace_blocking() -> None:
    bridged_board = _make_usblc6_board(bridge_pins=True)
    pairs = detect_flow_through_esd_pairs(bridged_board)
    assert len(pairs) == 2
    assert all(isinstance(p, EsdPinPair) and p.refdes == "D2" for p in pairs)
    by_net = {p.net: p for p in pairs}
    assert (by_net["USB1_P"].pin_a, by_net["USB1_P"].pin_b) == ("1", "6")
    assert (by_net["USB1_N"].pin_a, by_net["USB1_N"].pin_b) == ("3", "4")

    rep_bad = evaluate_diff_geometry_rules(bridged_board, rules=[SI_ESD_BYPASS_TRACE])
    assert rep_bad.passed is False
    assert len(rep_bad.findings) == 1
    f = rep_bad.findings[0]
    assert f.rule_id == SI_ESD_BYPASS_TRACE
    assert f.severity == "error" and f.blocking is True
    assert f.refdes == "D2" and f.net == "USB1_P"
    assert f.details["bridging_segments_mm"] == [[11.0, 9.5, 13.0, 9.5, 0.2]]

    clean_board = _make_usblc6_board(bridge_pins=False)
    rep_clean = evaluate_diff_geometry_rules(clean_board, rules=[SI_ESD_BYPASS_TRACE])
    assert rep_clean.passed is True
    assert rep_clean.findings == ()


def test_filter_waived_esd_drc_violations_and_ci_runner_integration(tmp_path) -> None:
    from eprjphys.vcs.ci_runner import run_ci_pipeline
    from eprjphys.vcs.manifest import default_manifest

    clean_board = _make_usblc6_board(bridge_pins=False, route_mcu_branch=True)
    # 1) Expected unrouted ratlines across D2 (USB1_P & USB1_N) -> WAIVED!
    drc_ratlines_only = {
        "ok": False,
        "incomplete": False,
        "errors": 2,
        "count": 2,
        "violations": [
            {
                "rule": "Connection Error",
                "message": "Incomplete net USB1_P between D2-1 and D2-6",
                "net": "USB1_P",
                "x_mm": 12.0,
                "y_mm": 9.5,
            },
            {
                "rule": "Unrouted",
                "message": "Unrouted ratline",
                "net": "USB1_N",
                "x_mm": 12.0,
                "y_mm": 10.5,
            },
        ],
    }
    filtered = filter_waived_esd_drc_violations(clean_board, drc_ratlines_only)
    assert filtered["ok"] is True
    assert filtered["errors"] == 0
    assert filtered["violations"] == []
    assert filtered["waived_count"] == 2

    # 2) Safe Spacing / Short error at exact same D2 coordinate -> MUST NEVER BE WAIVED!
    drc_with_spacing = {
        "ok": False,
        "incomplete": False,
        "errors": 2,
        "count": 2,
        "violations": [
            {
                "rule": "Connection Error",
                "message": "Unrouted USB1_P",
                "net": "USB1_P",
                "x_mm": 12.0,
                "y_mm": 9.5,
            },
            {
                "rule": "Safe Spacing",
                "message": "Track to Pad clearance 0.05mm < 0.15mm",
                "net": "USB1_P",
                "x_mm": 12.0,
                "y_mm": 9.5,
            },
        ],
    }
    filtered_sp = filter_waived_esd_drc_violations(clean_board, drc_with_spacing)
    assert filtered_sp["errors"] == 1
    assert len(filtered_sp["violations"]) == 1
    assert filtered_sp["violations"][0]["rule"] == "Safe Spacing"
    assert filtered_sp["waived_count"] == 1

    # 3) Actually unrouted MCU branch (D2.1 not routed to U1.10) -> MUST NOT falsely waive!
    unrouted_mcu_board = _make_usblc6_board(bridge_pins=False, route_mcu_branch=False)
    filtered_unrouted = filter_waived_esd_drc_violations(unrouted_mcu_board, drc_ratlines_only)
    assert filtered_unrouted["waived_count"] == 0
    assert len(filtered_unrouted["violations"]) == 2

    # 4) End-to-end CI runner native_drc stage verification with host_drc
    dummy_board_file = tmp_path / "esd_test.kicad_pcb"
    dummy_board_file.write_bytes(b"esd-ci-test-payload")
    import hashlib

    sha = hashlib.sha256(dummy_board_file.read_bytes()).hexdigest()
    manifest = default_manifest(board_path=dummy_board_file.name)
    manifest.targets["pr-fast"].stages = ["integrity", "native_drc"]

    ci_ok = run_ci_pipeline(
        dummy_board_file,
        manifest=manifest,
        target="pr-fast",
        host_drc=drc_ratlines_only,
        _inspected_board=(sha, clean_board),
    )
    assert ci_ok["exit_code"] == 0
    assert ci_ok["status"] == "pass"
    assert len(ci_ok["waived_findings"]) == 2
    assert ci_ok["metrics"]["native_drc_errors"] == 0
    assert ci_ok["metrics"]["native_drc_waived_esd_open_links"] == 2

    ci_fail = run_ci_pipeline(
        dummy_board_file,
        manifest=manifest,
        target="pr-fast",
        host_drc=drc_with_spacing,
        _inspected_board=(sha, clean_board),
    )
    assert ci_fail["exit_code"] == 1
    assert ci_fail["status"] == "fail"
    assert len(ci_fail["waived_findings"]) == 1


# ---------------------------------------------------------------------------
# SI_PWR_THIN_FEED: thin power feed between holes vs short fine-pitch neckdown
# ---------------------------------------------------------------------------
def test_pwr_thin_feed_warns_on_thin_thread_between_holes_and_exempts_smd_neckdown() -> None:
    pads = [
        # Two through-hole connector signal pins that VPORT squeezes between!
        Pad(
            refdes="J1",
            pin="2",
            net="UART_TX",
            layer="TopLayer",
            x_mm=10.0,
            y_mm=9.4,
            width_mm=1.0,
            height_mm=1.0,
            drill_mm=0.6,
        ),
        Pad(
            refdes="J1",
            pin="3",
            net="UART_RX",
            layer="TopLayer",
            x_mm=10.0,
            y_mm=10.6,
            width_mm=1.0,
            height_mm=1.0,
            drill_mm=0.6,
        ),
        # Fine-pitch QFN power pad (0.25 x 0.70 mm, narrow dim < 0.45 mm)
        Pad(
            refdes="U1",
            pin="8",
            net="VDD_3V3",
            layer="TopLayer",
            x_mm=20.0,
            y_mm=20.0,
            width_mm=0.25,
            height_mm=0.70,
        ),
    ]
    traces = [
        # Bad: 0.18 mm VPORT thread running 4.0 mm squeezing right between J1.2 and J1.3!
        TraceSegment(
            net="VPORT", layer="TopLayer", start_mm=(8.0, 10.0), end_mm=(12.0, 10.0), width_mm=0.18
        ),
        # Exempt: two short 0.8 mm (< 1.2 mm) neckdowns of 0.20 mm beside small QFN pad U1.8
        TraceSegment(
            net="VDD_3V3",
            layer="TopLayer",
            start_mm=(19.2, 20.0),
            end_mm=(20.0, 20.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="VDD_3V3",
            layer="TopLayer",
            start_mm=(20.0, 20.0),
            end_mm=(20.8, 20.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="VDD_3V3",
            layer="TopLayer",
            start_mm=(20.8, 20.0),
            end_mm=(25.0, 20.0),
            width_mm=0.45,
        ),
    ]
    rep = evaluate_diff_geometry_rules(
        _make_board(traces=traces, pads=pads), rules=[SI_PWR_THIN_FEED]
    )
    assert len(rep.findings) == 1
    f = rep.findings[0]
    assert f.rule_id == SI_PWR_THIN_FEED
    assert f.severity == "warning" and f.blocking is False
    assert f.net == "VPORT"
    assert f.details["squeezing_between_pads"] is True
    assert f.details["squeezing_through_hole"] is True


def test_pwr_thin_feed_exempts_submerged_teardrop_pour_fan_segments() -> None:
    from eprjphys.patching.meander_planner import plan_pad_teardrop_pour
    from eprjphys.patching.virtual_apply import apply_patches_to_geometry

    pad = Pad(
        refdes="U2",
        pin="1",
        net="VBUS",
        layer="TopLayer",
        x_mm=5.0,
        y_mm=5.0,
        width_mm=0.30,
        height_mm=0.30,
    )
    via = Via(
        net="VBUS",
        x_mm=5.0,
        y_mm=7.0,
        drill_mm=0.30,
        pad_mm=0.60,
        start_layer="TopLayer",
        end_layer="BottomLayer",
    )
    board = _make_board(pads=[pad], vias=[via])

    patch = plan_pad_teardrop_pour(board, "VBUS", "TopLayer", (5.0, 7.0), pad)
    assert patch is not None
    patched_board, _ = apply_patches_to_geometry(board, [patch])

    # Submerged fan TraceSegments (< 0.30 mm) inside VBUS teardrop must NOT trigger SI_PWR_THIN_FEED
    rep = evaluate_diff_geometry_rules(patched_board)
    assert not any(f.rule_id == SI_PWR_THIN_FEED for f in rep.findings)
    assert rep.findings == ()


# ---------------------------------------------------------------------------
# Addendum Rules (#20 & #25): Right/Acute Angle, Redundant Loop, Pad Bloat,
# Return-Ground Crowding, and Differential Asymmetric Fanout
# ---------------------------------------------------------------------------
def test_trace_right_or_acute_angle_blocks_90deg_and_passes_45deg_miter() -> None:
    traces = [
        # Bad: 90-degree right-angle corner on VPORT at (10, 10) -> blocking error
        TraceSegment(
            net="VPORT", layer="TopLayer", start_mm=(5.0, 10.0), end_mm=(10.0, 10.0), width_mm=0.40
        ),
        TraceSegment(
            net="VPORT", layer="TopLayer", start_mm=(10.0, 10.0), end_mm=(10.0, 15.0), width_mm=0.40
        ),
        # Warning: 110-degree interior bend on SIG1 at (20, 10) (deflection 70 deg)
        TraceSegment(
            net="SIG1", layer="TopLayer", start_mm=(15.0, 10.0), end_mm=(20.0, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="SIG1",
            layer="TopLayer",
            start_mm=(20.0, 10.0),
            end_mm=(
                20.0 + 3.0 * math.cos(math.radians(70.0)),
                10.0 + 3.0 * math.sin(math.radians(70.0)),
            ),
            width_mm=0.20,
        ),
        # Clean: 45-degree miter (135 deg interior) on SIG_CLEAN
        TraceSegment(
            net="SIG_CLEAN",
            layer="TopLayer",
            start_mm=(5.0, 20.0),
            end_mm=(10.0, 20.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="SIG_CLEAN",
            layer="TopLayer",
            start_mm=(10.0, 20.0),
            end_mm=(12.0, 22.0),
            width_mm=0.20,
        ),
    ]
    rep = evaluate_diff_geometry_rules(
        _make_board(traces=traces), rules=[SI_TRACE_RIGHT_OR_ACUTE_ANGLE]
    )
    by_net = {f.net: f for f in rep.findings}
    assert "SIG_CLEAN" not in by_net
    assert by_net["VPORT"].severity == "error" and by_net["VPORT"].blocking is True
    assert by_net["VPORT"].measured == pytest.approx(90.0, abs=0.1)
    assert by_net["SIG1"].severity == "warning" and by_net["SIG1"].blocking is False
    assert by_net["SIG1"].measured == pytest.approx(110.0, abs=0.1)


def test_same_net_redundant_loop_and_t_stub_detection() -> None:
    traces = [
        # USB_DP has a redundant parallel loop between x=10 and x=14 -> blocking error on diff net!
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(4.0, 10.0), end_mm=(10.0, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.0, 10.0),
            end_mm=(14.0, 10.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.0, 10.0),
            end_mm=(10.5, 10.5),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(10.5, 10.5),
            end_mm=(13.5, 10.5),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(13.5, 10.5),
            end_mm=(14.0, 10.0),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(14.0, 10.0),
            end_mm=(20.0, 10.0),
            width_mm=0.20,
        ),
        # USB_DM has a dangling 1.5 mm open T-stub at x=12 -> blocking error on diff net!
        TraceSegment(
            net="USB_DM", layer="TopLayer", start_mm=(4.0, 9.5), end_mm=(20.0, 9.5), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DM", layer="TopLayer", start_mm=(12.0, 9.5), end_mm=(12.0, 8.0), width_mm=0.20
        ),
    ]
    rep = evaluate_diff_geometry_rules(
        _make_board(traces=traces), rules=[SI_SAME_NET_REDUNDANT_LOOP]
    )
    assert rep.passed is False
    subrules = {(f.net, f.details["subrule"]) for f in rep.findings}
    assert ("USB_DP", "same_net_cycle") in subrules
    assert ("USB_DM", "dangling_t_stub") in subrules
    assert all(f.severity == "error" and f.blocking is True for f in rep.findings)


def test_pad_bloat_without_taper_flags_overhanging_fat_trace_and_exempts_pour_taper() -> None:
    pads = [
        Pad(
            refdes="U1",
            pin="1",
            net="VCC_5V",
            layer="TopLayer",
            x_mm=10.0,
            y_mm=10.0,
            width_mm=0.30,
            height_mm=0.70,
        ),
        Pad(
            refdes="U1",
            pin="2",
            net="VDD_3V3",
            layer="TopLayer",
            x_mm=20.0,
            y_mm=10.0,
            width_mm=0.30,
            height_mm=0.70,
        ),
    ]
    traces = [
        # Bad: 0.60 mm trace (> 1.25 * 0.30) landing straight on 0.30 mm SMD pad without taper
        TraceSegment(
            net="VCC_5V",
            layer="TopLayer",
            start_mm=(10.0, 10.0),
            end_mm=(10.0, 14.0),
            width_mm=0.60,
        ),
        # Clean: wrapped in a tapered teardrop CopperPolygon on TopLayer
        TraceSegment(
            net="VDD_3V3",
            layer="TopLayer",
            start_mm=(20.0, 10.0),
            end_mm=(20.0, 14.0),
            width_mm=0.60,
        ),
    ]
    board = _make_board(traces=traces, pads=pads)
    board = BoardGeometry(
        name="bloat_test",
        stackup=board.stackup,
        traces=board.traces,
        pads=board.pads,
        polygons=[
            *board.polygons,
            CopperPolygon(
                net="VDD_3V3",
                layer="TopLayer",
                exterior_mm=((19.8, 9.6), (20.2, 9.6), (20.4, 12.0), (19.6, 12.0)),
            ),
        ],
    )
    rep = evaluate_diff_geometry_rules(board, rules=[SI_PAD_BLOAT_WITHOUT_TAPER])
    assert len(rep.findings) == 1
    assert rep.findings[0].net == "VCC_5V"
    assert rep.findings[0].refdes == "U1"
    assert rep.findings[0].details["overhang_mm"] > 0.10


def test_return_ground_crowding_flags_hugging_foreign_pad_and_exempts_own_component() -> None:
    pads = [
        # Own component U1 has adjacent non-USB pin at 0.25 mm -> MUST be exempted!
        Pad(
            refdes="U1",
            pin="1",
            net="USB_DP",
            layer="TopLayer",
            x_mm=4.0,
            y_mm=10.0,
            width_mm=0.25,
            height_mm=0.5,
        ),
        Pad(
            refdes="U1",
            pin="2",
            net="USB_DM",
            layer="TopLayer",
            x_mm=4.0,
            y_mm=10.35,
            width_mm=0.25,
            height_mm=0.5,
        ),
        Pad(
            refdes="U1",
            pin="3",
            net="GPIO1",
            layer="TopLayer",
            x_mm=4.0,
            y_mm=9.65,
            width_mm=0.25,
            height_mm=0.5,
        ),
        # Foreign resistor R9 hugging USB_DP trunk at clearance = 0.15 mm < 0.45 mm -> FLAG!
        Pad(
            refdes="R9",
            pin="1",
            net="LED_NET",
            layer="TopLayer",
            x_mm=12.0,
            y_mm=9.50,
            width_mm=0.5,
            height_mm=0.5,
        ),
    ]
    traces = [
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(4.0, 10.0), end_mm=(20.0, 10.0), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(4.0, 10.35),
            end_mm=(20.0, 10.35),
            width_mm=0.20,
        ),
    ]
    rep = evaluate_diff_geometry_rules(
        _make_board(traces=traces, pads=pads), rules=[SI_RETURN_GROUND_CROWDING]
    )
    assert len(rep.findings) == 1
    f = rep.findings[0]
    assert f.rule_id == SI_RETURN_GROUND_CROWDING
    assert f.refdes == "R9"
    assert f.net == "USB_DP"
    assert f.measured < 0.45


def test_diff_asymmetric_fanout_flags_one_sided_diagonal_and_passes_symmetric_gather() -> None:
    # 1) Clean symmetric center-exit + two-sided 45-deg gathering (0.50 mm each side)
    sym_pads = [
        Pad(
            refdes="J1",
            pin="1",
            net="USB_DP",
            layer="TopLayer",
            x_mm=2.0,
            y_mm=9.50,
            width_mm=0.35,
            height_mm=0.35,
        ),
        Pad(
            refdes="J1",
            pin="2",
            net="USB_DM",
            layer="TopLayer",
            x_mm=2.0,
            y_mm=10.85,
            width_mm=0.35,
            height_mm=0.35,
        ),
    ]
    sym_traces = [
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(2.0, 9.50), end_mm=(2.5, 9.50), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(2.5, 9.50), end_mm=(3.0, 10.00), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DP",
            layer="TopLayer",
            start_mm=(3.0, 10.00),
            end_mm=(18.0, 10.00),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(2.0, 10.85),
            end_mm=(2.5, 10.85),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(2.5, 10.85),
            end_mm=(3.0, 10.35),
            width_mm=0.20,
        ),
        TraceSegment(
            net="USB_DM",
            layer="TopLayer",
            start_mm=(3.0, 10.35),
            end_mm=(18.0, 10.35),
            width_mm=0.20,
        ),
    ]
    rep_sym = evaluate_diff_geometry_rules(
        _make_board(traces=sym_traces, pads=sym_pads), rules=[SI_DIFF_ASYMMETRIC_FANOUT]
    )
    assert rep_sym.findings == ()

    # 2) Bad: USB_DP goes straight along y=9.50 while USB_DM diagonally pulls across 1.0 mm alone!
    asym_traces = [
        TraceSegment(
            net="USB_DP", layer="TopLayer", start_mm=(2.0, 9.50), end_mm=(18.0, 9.50), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DM", layer="TopLayer", start_mm=(2.0, 10.85), end_mm=(3.0, 9.85), width_mm=0.20
        ),
        TraceSegment(
            net="USB_DM", layer="TopLayer", start_mm=(3.0, 9.85), end_mm=(18.0, 9.85), width_mm=0.20
        ),
    ]
    rep_asym = evaluate_diff_geometry_rules(
        _make_board(traces=asym_traces, pads=sym_pads), rules=[SI_DIFF_ASYMMETRIC_FANOUT]
    )
    assert len(rep_asym.findings) == 1
    f = rep_asym.findings[0]
    assert f.rule_id == SI_DIFF_ASYMMETRIC_FANOUT
    assert f.refdes == "J1"
    assert f.details["one_sided_gather"] is True


# ---------------------------------------------------------------------------
# Arc Meander Tightening & Small-Radius KiCad (arc ...) Compatibility
# ---------------------------------------------------------------------------
def _kicad_arc_sexpr(
    cx: float,
    cy_up: float,
    radius: float,
    start_deg_up: float,
    end_deg_up: float,
    *,
    width: float = 0.15,
    layer: str = "F.Cu",
    net: str = "LANE_P",
) -> str:
    """Emit a KiCad ``(arc ...)`` from canonical Y-up geometry (flips Y for KiCad Y-down)."""
    mid_deg = 0.5 * (start_deg_up + end_deg_up)

    def _pt(deg: float) -> tuple[float, float]:
        rad = math.radians(deg)
        return (cx + radius * math.cos(rad), -(cy_up + radius * math.sin(rad)))

    sx, sy = _pt(start_deg_up)
    mx, my = _pt(mid_deg)
    ex, ey = _pt(end_deg_up)
    return (
        f"(arc (start {sx:.10f} {sy:.10f}) (mid {mx:.10f} {my:.10f}) "
        f'(end {ex:.10f} {ey:.10f}) (width {width:.6f}) (layer "{layer}") (net "{net}"))'
    )


def _kicad_seg_sexpr(
    x0: float,
    y0_up: float,
    x1: float,
    y1_up: float,
    *,
    width: float = 0.15,
    layer: str = "F.Cu",
    net: str = "LANE_P",
) -> str:
    return (
        f"(segment (start {x0:.10f} {-y0_up:.10f}) (end {x1:.10f} {-y1_up:.10f}) "
        f'(width {width:.6f}) (layer "{layer}") (net "{net}"))'
    )


def _tangent_arc_meander_sexprs(
    *,
    x_start: float,
    y_base_up: float,
    radius: float,
    arm_h: float,
    waves: int,
    direction: int = 1,
    width: float = 0.15,
    net: str = "LANE_P",
) -> tuple[list[str], float]:
    """Build ``waves`` exact C1-tangent 90-180-90 circular arc waves in KiCad S-exprs."""
    items: list[str] = []
    x = x_start
    d = float(direction)
    for _ in range(waves):
        if d > 0:
            # Entry 90 deg arc: (x, y) -> (x+R, y+R), center (x, y+R), -90 -> 0 deg
            items.append(
                _kicad_arc_sexpr(x, y_base_up + radius, radius, -90.0, 0.0, width=width, net=net)
            )
            if arm_h > 1e-6:
                items.append(
                    _kicad_seg_sexpr(
                        x + radius,
                        y_base_up + radius,
                        x + radius,
                        y_base_up + radius + arm_h,
                        width=width,
                        net=net,
                    )
                )
            # Crest 180 deg arc: (x+R, y+R+h) -> (x+3R, y+R+h), center (x+2R, y+R+h), 180 -> 0 deg
            items.append(
                _kicad_arc_sexpr(
                    x + 2.0 * radius,
                    y_base_up + radius + arm_h,
                    radius,
                    180.0,
                    0.0,
                    width=width,
                    net=net,
                )
            )
            if arm_h > 1e-6:
                items.append(
                    _kicad_seg_sexpr(
                        x + 3.0 * radius,
                        y_base_up + radius + arm_h,
                        x + 3.0 * radius,
                        y_base_up + radius,
                        width=width,
                        net=net,
                    )
                )
            # Exit 90 deg arc: (x+3R, y+R) -> (x+4R, y), center (x+4R, y+R), 180 -> 270 deg
            items.append(
                _kicad_arc_sexpr(
                    x + 4.0 * radius, y_base_up + radius, radius, 180.0, 270.0, width=width, net=net
                )
            )
        else:
            # Downward mirror: center (x, y-R), 90 -> 0 deg
            items.append(
                _kicad_arc_sexpr(x, y_base_up - radius, radius, 90.0, 0.0, width=width, net=net)
            )
            if arm_h > 1e-6:
                items.append(
                    _kicad_seg_sexpr(
                        x + radius,
                        y_base_up - radius,
                        x + radius,
                        y_base_up - radius - arm_h,
                        width=width,
                        net=net,
                    )
                )
            items.append(
                _kicad_arc_sexpr(
                    x + 2.0 * radius,
                    y_base_up - radius - arm_h,
                    radius,
                    180.0,
                    360.0,
                    width=width,
                    net=net,
                )
            )
            if arm_h > 1e-6:
                items.append(
                    _kicad_seg_sexpr(
                        x + 3.0 * radius,
                        y_base_up - radius - arm_h,
                        x + 3.0 * radius,
                        y_base_up - radius,
                        width=width,
                        net=net,
                    )
                )
            items.append(
                _kicad_arc_sexpr(
                    x + 4.0 * radius, y_base_up - radius, radius, 180.0, 90.0, width=width, net=net
                )
            )
        x += 4.0 * radius
    return items, x


def test_require_arc_meander_blocks_45deg_trapezoid_sawtooth_and_90deg_square() -> None:
    # 1) 45-deg trapezoid trombone (passes under default require_arc_meander=False,
    #    blocks under require_arc_meander=True with subrule="non_arc_meander")
    trapezoid = [
        TraceSegment("LANE_P", "TopLayer", (4.0, 10.0), (10.0, 10.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (10.0, 10.0), (10.5, 10.5), 0.20),
        TraceSegment("LANE_P", "TopLayer", (10.5, 10.5), (10.5, 12.2), 0.20),
        TraceSegment("LANE_P", "TopLayer", (10.5, 12.2), (11.0, 12.7), 0.20),
        TraceSegment("LANE_P", "TopLayer", (11.0, 12.7), (12.2, 12.7), 0.20),
        TraceSegment("LANE_P", "TopLayer", (12.2, 12.7), (12.7, 12.2), 0.20),
        TraceSegment("LANE_P", "TopLayer", (12.7, 12.2), (12.7, 10.5), 0.20),
        TraceSegment("LANE_P", "TopLayer", (12.7, 10.5), (13.2, 10.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (13.2, 10.0), (22.0, 10.0), 0.20),
        TraceSegment("LANE_N", "TopLayer", (4.0, 9.65), (22.0, 9.65), 0.20),
    ]
    b_trap = _make_board(traces=trapezoid)
    assert evaluate_diff_geometry_rules(b_trap, rules=[SI_MEANDER_GEOMETRY]).findings == ()
    rep_trap = evaluate_diff_geometry_rules(
        b_trap, rules=[SI_MEANDER_GEOMETRY], require_arc_meander=True
    )
    assert rep_trap.passed is False
    non_arc = [f for f in rep_trap.findings if f.details.get("subrule") == "non_arc_meander"]
    assert non_arc and all(f.severity == "error" and f.blocking is True for f in non_arc)

    # 2) 45-deg sawtooth \/\/\/ on diff pair leg
    sawtooth = [
        TraceSegment("LANE_P", "TopLayer", (4.0, 10.0), (10.0, 10.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (10.0, 10.0), (10.6, 10.6), 0.20),
        TraceSegment("LANE_P", "TopLayer", (10.6, 10.6), (11.2, 10.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (11.2, 10.0), (11.8, 10.6), 0.20),
        TraceSegment("LANE_P", "TopLayer", (11.8, 10.6), (12.4, 10.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (12.4, 10.0), (22.0, 10.0), 0.20),
        TraceSegment("LANE_N", "TopLayer", (4.0, 9.65), (22.0, 9.65), 0.20),
    ]
    rep_saw = evaluate_diff_geometry_rules(
        _make_board(traces=sawtooth), rules=[SI_MEANDER_GEOMETRY], require_arc_meander=True
    )
    assert rep_saw.passed is False
    saw_hits = [f for f in rep_saw.findings if f.details.get("subrule") == "non_arc_meander"]
    assert saw_hits and any("sawtooth_wave" in f.details.get("patterns", []) for f in saw_hits)

    # 3) 90-deg square meander
    square = [
        TraceSegment("LANE_P", "TopLayer", (4.0, 10.0), (10.0, 10.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (10.0, 10.0), (10.0, 11.8), 0.20),
        TraceSegment("LANE_P", "TopLayer", (10.0, 11.8), (11.4, 11.8), 0.20),
        TraceSegment("LANE_P", "TopLayer", (11.4, 11.8), (11.4, 10.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (11.4, 10.0), (22.0, 10.0), 0.20),
        TraceSegment("LANE_N", "TopLayer", (4.0, 9.65), (22.0, 9.65), 0.20),
    ]
    rep_sq = evaluate_diff_geometry_rules(
        _make_board(traces=square), rules=[SI_MEANDER_GEOMETRY], require_arc_meander=True
    )
    assert rep_sq.passed is False
    assert any(
        f.details.get("subrule") == "non_arc_meander" and f.blocking for f in rep_sq.findings
    )

    # 4) Single-sided 45-deg flat-top polyline bump (no antiparallel arms, partner straight)
    flat_bump = [
        TraceSegment("LANE_P", "TopLayer", (4.0, 10.0), (10.0, 10.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (10.0, 10.0), (10.6, 10.6), 0.20),
        TraceSegment("LANE_P", "TopLayer", (10.6, 10.6), (12.0, 10.6), 0.20),
        TraceSegment("LANE_P", "TopLayer", (12.0, 10.6), (12.6, 10.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (12.6, 10.0), (22.0, 10.0), 0.20),
        TraceSegment("LANE_N", "TopLayer", (4.0, 9.65), (22.0, 9.65), 0.20),
    ]
    rep_bump = evaluate_diff_geometry_rules(
        _make_board(traces=flat_bump), rules=[SI_MEANDER_GEOMETRY], require_arc_meander=True
    )
    assert rep_bump.passed is False
    bump_hits = [f for f in rep_bump.findings if f.details.get("subrule") == "non_arc_meander"]
    assert bump_hits and any(
        "single_sided_polyline_bump" in f.details.get("patterns", []) for f in bump_hits
    )


def test_require_arc_meander_zero_false_positives_on_45deg_l_bend_shift_and_fanout() -> None:
    # 1) Normal 45-deg L-bend on coupled differential pair
    l_bend = [
        TraceSegment("LANE_P", "TopLayer", (4.0, 10.0), (12.0, 10.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (12.0, 10.0), (13.0, 11.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (13.0, 11.0), (13.0, 20.0), 0.20),
        TraceSegment("LANE_N", "TopLayer", (4.0, 9.65), (12.15, 9.65), 0.20),
        TraceSegment("LANE_N", "TopLayer", (12.15, 9.65), (13.35, 10.85), 0.20),
        TraceSegment("LANE_N", "TopLayer", (13.35, 10.85), (13.35, 20.0), 0.20),
    ]
    rep_l = evaluate_diff_geometry_rules(
        _make_board(traces=l_bend),
        rules=[SI_MEANDER_GEOMETRY, SI_TRACE_RIGHT_OR_ACUTE_ANGLE],
        require_arc_meander=True,
    )
    assert rep_l.findings == ()

    # 2) Ordinary 45-deg lane shift AND monotonic double shift (staircase, not sawtooth)
    double_shift = [
        TraceSegment("LANE_P", "TopLayer", (4.0, 10.0), (10.0, 10.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (10.0, 10.0), (11.0, 11.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (11.0, 11.0), (18.0, 11.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (18.0, 11.0), (19.0, 12.0), 0.20),
        TraceSegment("LANE_P", "TopLayer", (19.0, 12.0), (26.0, 12.0), 0.20),
        TraceSegment("LANE_N", "TopLayer", (4.0, 9.65), (10.15, 9.65), 0.20),
        TraceSegment("LANE_N", "TopLayer", (10.15, 9.65), (11.15, 10.65), 0.20),
        TraceSegment("LANE_N", "TopLayer", (11.15, 10.65), (18.15, 10.65), 0.20),
        TraceSegment("LANE_N", "TopLayer", (18.15, 10.65), (19.15, 11.65), 0.20),
        TraceSegment("LANE_N", "TopLayer", (19.15, 11.65), (26.0, 11.65), 0.20),
    ]
    rep_shift = evaluate_diff_geometry_rules(
        _make_board(traces=double_shift),
        rules=[SI_MEANDER_GEOMETRY, SI_TRACE_RIGHT_OR_ACUTE_ANGLE],
        require_arc_meander=True,
    )
    assert rep_shift.findings == ()

    # 3) Symmetric 45-deg two-sided pad fanout at both ends of a differential pair
    pads = [
        Pad("U1", "1", "LANE_P", "TopLayer", 2.0, 9.50, 0.35, 0.35),
        Pad("U1", "2", "LANE_N", "TopLayer", 2.0, 10.85, 0.35, 0.35),
        Pad("U2", "1", "LANE_P", "TopLayer", 22.0, 9.50, 0.35, 0.35),
        Pad("U2", "2", "LANE_N", "TopLayer", 22.0, 10.85, 0.35, 0.35),
    ]
    fanout = [
        TraceSegment("LANE_P", "TopLayer", (2.0, 9.50), (2.5, 9.50), 0.20),
        TraceSegment("LANE_P", "TopLayer", (2.5, 9.50), (3.0, 10.00), 0.20),
        TraceSegment("LANE_P", "TopLayer", (3.0, 10.00), (21.0, 10.00), 0.20),
        TraceSegment("LANE_P", "TopLayer", (21.0, 10.00), (21.5, 9.50), 0.20),
        TraceSegment("LANE_P", "TopLayer", (21.5, 9.50), (22.0, 9.50), 0.20),
        TraceSegment("LANE_N", "TopLayer", (2.0, 10.85), (2.5, 10.85), 0.20),
        TraceSegment("LANE_N", "TopLayer", (2.5, 10.85), (3.0, 10.35), 0.20),
        TraceSegment("LANE_N", "TopLayer", (3.0, 10.35), (21.0, 10.35), 0.20),
        TraceSegment("LANE_N", "TopLayer", (21.0, 10.35), (21.5, 10.85), 0.20),
        TraceSegment("LANE_N", "TopLayer", (21.5, 10.85), (22.0, 10.85), 0.20),
    ]
    rep_fan = evaluate_diff_geometry_rules(
        _make_board(traces=fanout, pads=pads),
        rules=[
            SI_MEANDER_GEOMETRY,
            SI_DIFF_ASYMMETRIC_FANOUT,
            SI_DIFF_GAP_UNIFORMITY,
            SI_DIFF_WIDTH_UNIFORMITY,
            SI_TRACE_RIGHT_OR_ACUTE_ANGLE,
        ],
        require_arc_meander=True,
        meander_spacing_ratio=3.5,
    )
    assert rep_fan.findings == ()


@pytest.mark.parametrize(
    ("arm_h", "meander_leg"), [(0.0, "LANE_P"), (0.5, "LANE_P"), (0.0, "LANE_N")]
)
def test_kicad_real_tangent_arc_multiwave_meander_passes_rules(
    tmp_path, arm_h: float, meander_leg: str
) -> None:
    from eprjphys.adapters import load_kicad_board

    # 6-wave tangent circular arc meander with R=0.36 mm (4*R*6 = 8.64 mm > 4.5 mm!),
    # W=0.15 mm, h_diel=0.15 mm, gap=2*R - W = 0.57 mm >= 3.5 * 0.15 = 0.525 mm.
    w = 0.15
    y_p, y_n = 10.0, 9.70  # edge gap = 0.15 mm
    x0, x_m_start, x_end = 2.0, 8.0, 26.0
    if meander_leg == "LANE_P":
        meander_items, x_m_end = _tangent_arc_meander_sexprs(
            x_start=x_m_start,
            y_base_up=y_p,
            radius=0.36,
            arm_h=arm_h,
            waves=6,
            direction=1,
            width=w,
            net="LANE_P",
        )
        route_items = [
            _kicad_seg_sexpr(x0, y_p, x_m_start, y_p, width=w, net="LANE_P"),
            *meander_items,
            _kicad_seg_sexpr(x_m_end, y_p, x_end, y_p, width=w, net="LANE_P"),
            _kicad_seg_sexpr(x0, y_n, x_end, y_n, width=w, net="LANE_N"),
        ]
    else:
        meander_items, x_m_end = _tangent_arc_meander_sexprs(
            x_start=x_m_start,
            y_base_up=y_n,
            radius=0.36,
            arm_h=arm_h,
            waves=6,
            direction=-1,
            width=w,
            net="LANE_N",
        )
        route_items = [
            _kicad_seg_sexpr(x0, y_p, x_end, y_p, width=w, net="LANE_P"),
            _kicad_seg_sexpr(x0, y_n, x_m_start, y_n, width=w, net="LANE_N"),
            *meander_items,
            _kicad_seg_sexpr(x_m_end, y_n, x_end, y_n, width=w, net="LANE_N"),
        ]
    assert x_m_end - x_m_start > 8.0

    pcb_text = f"""(kicad_pcb (version 20260101) (generator "pcbnew") (generator_version "10.0")
      (general (thickness 1.6))
      (layers
        (0 "F.Cu" signal) (1 "In1.Cu" power) (2 "In2.Cu" power) (31 "B.Cu" signal)
        (44 "Edge.Cuts" user))
      (setup (stackup
        (layer "F.Cu" (type "copper") (thickness 0.035))
        (layer "dielectric 1" (type "prepreg") (thickness 0.15) (epsilon_r 4.2))
        (layer "In1.Cu" (type "copper") (thickness 0.0175))
        (layer "dielectric 2" (type "core") (thickness 1.165) (epsilon_r 4.4))
        (layer "In2.Cu" (type "copper") (thickness 0.0175))
        (layer "dielectric 3" (type "prepreg") (thickness 0.15) (epsilon_r 4.2))
        (layer "B.Cu" (type "copper") (thickness 0.035))))
      (net 0 "") (net 1 "LANE_P") (net 2 "LANE_N") (net 3 "GND")
      (footprint "Pkg:TX" (layer "F.Cu") (at {x0} {-0.5 * (y_p + y_n)})
        (property "Reference" "U1") (property "Value" "TX")
        (pad "1" smd rect (at 0 {-0.15}) (size 0.25 0.25) (layers "F.Cu") (net 1 "LANE_P"))
        (pad "2" smd rect (at 0 {0.15}) (size 0.25 0.25) (layers "F.Cu") (net 2 "LANE_N")))
      (footprint "Pkg:RX" (layer "F.Cu") (at {x_end} {-0.5 * (y_p + y_n)})
        (property "Reference" "U2") (property "Value" "RX")
        (pad "1" smd rect (at 0 {-0.15}) (size 0.25 0.25) (layers "F.Cu") (net 1 "LANE_P"))
        (pad "2" smd rect (at 0 {0.15}) (size 0.25 0.25) (layers "F.Cu") (net 2 "LANE_N")))
      {"".join(route_items)}
      (zone (net 3) (net_name "GND") (layer "In1.Cu")
        (polygon (pts (xy 0 -20) (xy 30 -20) (xy 30 0) (xy 0 0)))
        (filled_polygon (layer "In1.Cu")
          (pts (xy 0.5 -19.5) (xy 29.5 -19.5) (xy 29.5 -0.5) (xy 0.5 -0.5))))
      (gr_rect (start 0 -20) (end 30 0) (layer "Edge.Cuts") (width 0.1)))"""
    pcb_path = tmp_path / f"arc_multi_{arm_h}_{meander_leg}.kicad_pcb"
    pcb_path.write_text(pcb_text, encoding="utf-8")
    board = load_kicad_board(pcb_path)
    assert any(t.is_arc for t in board.traces_on_net(meander_leg))

    rep = evaluate_diff_geometry_rules(
        board,
        rules=[
            SI_MEANDER_GEOMETRY,
            SI_DIFF_GAP_UNIFORMITY,
            SI_DIFF_WIDTH_UNIFORMITY,
            SI_TRACE_RIGHT_OR_ACUTE_ANGLE,
            SI_SAME_NET_REDUNDANT_LOOP,
        ],
        require_arc_meander=True,
        meander_spacing_ratio=3.5,
    )
    assert rep.passed is True
    assert rep.findings == ()


def test_small_radius_kicad_arc_self_coupling_crowding_loop_and_fanout(tmp_path) -> None:
    from eprjphys.adapters import load_kicad_board

    # Small radius R=0.20 mm KiCad (arc ...) produces ~0.035 mm chords (< 0.05/0.08/0.15 mm).
    # Verify:
    # 1) Pure-arc (arm_h=0) self-coupling gap = 0.25 mm < 3.5*0.15 = 0.525 mm -> CAUGHT!
    # 2) Arc crest hugging foreign pad R9.1 at gap ~0.125 mm < 0.45 mm -> CAUGHT!
    # 3) Asymmetric small-arc pad exit on U1 (LANE_N curves, LANE_P straight) -> CAUGHT!
    # 4) Redundant same-net parallel loop built with R=0.20 mm arcs -> CAUGHT!
    w = 0.15
    tight_wave, x_after = _tangent_arc_meander_sexprs(
        x_start=10.0,
        y_base_up=10.0,
        radius=0.20,
        arm_h=0.0,
        waves=1,
        direction=1,
        width=w,
        net="LANE_P",
    )
    # Foreign resistor R9 pad placed just above crest (peak at x=10.40, y=10.40;
    # pad bottom edge at y=10.60 -> clearance = 10.60 - 10.475 = 0.125 mm).
    # Asymmetric fanout at U1 (pitch 1.30 mm): LANE_P straight from (2.0, 10.0),
    # LANE_N exits immediately via R=0.20 mm arc curving up to y=9.70.
    fanout_arc_1 = _kicad_arc_sexpr(2.0, 8.90, 0.20, -90.0, 0.0, width=w, net="LANE_N")
    fanout_vert = _kicad_seg_sexpr(2.20, 8.90, 2.20, 9.50, width=w, net="LANE_N")
    fanout_arc_2 = _kicad_arc_sexpr(2.40, 9.50, 0.20, 180.0, 90.0, width=w, net="LANE_N")
    # Small-radius redundant loop on LANE_P between x=15.0 and x=15.4 via 180-deg arc.
    loop_arc = _kicad_arc_sexpr(15.20, 10.0, 0.20, 180.0, 0.0, width=w, net="LANE_P")

    pcb_text = f"""(kicad_pcb (version 20260101) (generator "pcbnew") (generator_version "10.0")
      (general (thickness 1.6))
      (layers
        (0 "F.Cu" signal) (1 "In1.Cu" power) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
      (setup (stackup
        (layer "F.Cu" (type "copper") (thickness 0.035))
        (layer "dielectric 1" (type "prepreg") (thickness 0.15) (epsilon_r 4.2))
        (layer "In1.Cu" (type "copper") (thickness 0.0175))
        (layer "dielectric 2" (type "core") (thickness 1.35) (epsilon_r 4.4))
        (layer "B.Cu" (type "copper") (thickness 0.035))))
      (net 0 "") (net 1 "LANE_P") (net 2 "LANE_N") (net 3 "GND") (net 4 "LED_SIG")
      (footprint "Pkg:TX" (layer "F.Cu") (at 2.0 -9.35)
        (property "Reference" "U1") (property "Value" "TX")
        (pad "1" smd rect (at 0 -0.65) (size 0.30 0.30) (layers "F.Cu") (net 1 "LANE_P"))
        (pad "2" smd rect (at 0 0.65) (size 0.30 0.30) (layers "F.Cu") (net 2 "LANE_N")))
      (footprint "Pkg:R" (layer "F.Cu") (at 10.40 -10.85)
        (property "Reference" "R9") (property "Value" "10k")
        (pad "1" smd rect (at 0 0) (size 0.50 0.50) (layers "F.Cu") (net 4 "LED_SIG")))
      {_kicad_seg_sexpr(2.0, 10.0, 10.0, 10.0, width=w, net="LANE_P")}
      {"".join(tight_wave)}
      {_kicad_seg_sexpr(x_after, 10.0, 15.0, 10.0, width=w, net="LANE_P")}
      {_kicad_seg_sexpr(15.0, 10.0, 15.4, 10.0, width=w, net="LANE_P")}
      {loop_arc}
      {_kicad_seg_sexpr(15.4, 10.0, 22.0, 10.0, width=w, net="LANE_P")}
      {fanout_arc_1}
      {fanout_vert}
      {fanout_arc_2}
      {_kicad_seg_sexpr(2.40, 9.70, 22.0, 9.70, width=w, net="LANE_N")}
      (zone (net 3) (net_name "GND") (layer "In1.Cu")
        (polygon (pts (xy 0 -20) (xy 26 -20) (xy 26 0) (xy 0 0)))
        (filled_polygon (layer "In1.Cu")
          (pts (xy 0.5 -19.5) (xy 25.5 -19.5) (xy 25.5 -0.5) (xy 0.5 -0.5))))
      (gr_rect (start 0 -20) (end 26 0) (layer "Edge.Cuts") (width 0.1)))"""
    pcb_path = tmp_path / "small_radius_arc.kicad_pcb"
    pcb_path.write_text(pcb_text, encoding="utf-8")
    board = load_kicad_board(pcb_path)
    # Confirm small-radius arc chords really are < 0.05 mm
    arc_chords = [
        math.dist(t.start_mm, t.end_mm) for t in board.traces if t.is_arc and t.net == "LANE_P"
    ]
    assert arc_chords and min(arc_chords) < 0.05

    rep = evaluate_diff_geometry_rules(
        board,
        rules=[
            SI_MEANDER_GEOMETRY,
            SI_RETURN_GROUND_CROWDING,
            SI_SAME_NET_REDUNDANT_LOOP,
            SI_DIFF_ASYMMETRIC_FANOUT,
        ],
        require_arc_meander=True,
        meander_spacing_ratio=3.5,
    )
    # 1) Tight pure-arc self-coupling caught
    sc = [
        f
        for f in rep.findings
        if f.rule_id == SI_MEANDER_GEOMETRY and f.details.get("subrule") == "self_coupling_spacing"
    ]
    assert sc and sc[0].details.get("arc_meander") is True
    assert sc[0].measured == pytest.approx(0.25, abs=0.03)
    # 2) Small-radius arc crowding foreign pad R9 caught
    crowd = [f for f in rep.findings if f.rule_id == SI_RETURN_GROUND_CROWDING]
    assert crowd and crowd[0].refdes == "R9" and (crowd[0].measured or 1.0) < 0.45
    # 3) Same-net loop with small-radius arc caught
    loops = [f for f in rep.findings if f.rule_id == SI_SAME_NET_REDUNDANT_LOOP]
    assert loops and any(f.details.get("subrule") == "same_net_cycle" for f in loops)
    # 4) Asymmetric small-arc pad exit caught (not skipped by <= 0.08 mm first chord!)
    fan = [f for f in rep.findings if f.rule_id == SI_DIFF_ASYMMETRIC_FANOUT]
    assert fan and fan[0].refdes == "U1" and fan[0].details.get("one_sided_gather") is True


@pytest.mark.parametrize("arm_h", [0.0, 0.06876, 0.35])
def test_exact_3_5w_arc_uturn_zero_false_positive_and_tight_blocked(
    tmp_path, arm_h: float
) -> None:
    """Exact 3.5*W straight-arm + 90-deg arc U-turn passes; tighter U-turn still blocks."""
    from eprjphys.adapters import load_kicad_board

    w = 0.12
    h_diel = 0.10

    def _build_uturn_board(radius: float, tag: str) -> BoardGeometry:
        y_p, y_n = 10.0, 9.76  # 0.12 mm edge gap
        x0, xm, x_end = 2.0, 14.46, 25.0
        # Build one bump on LANE_N going downward (-1) using four 90-deg tangent arcs
        # + optional vertical straight arms (exact geometry emitted by meander_planner).
        r = radius
        items = [
            _kicad_seg_sexpr(x0, y_p, x_end, y_p, width=w, net="LANE_P"),
            _kicad_seg_sexpr(x0, y_n, xm, y_n, width=w, net="LANE_N"),
            # Entry 90-deg arc: (xm, y_n) -> (xm + r, y_n - r), center (xm, y_n - r), 90 -> 0 deg
            _kicad_arc_sexpr(xm, y_n - r, r, 90.0, 0.0, width=w, net="LANE_N"),
        ]
        if arm_h > 1e-6:
            items.append(
                _kicad_seg_sexpr(xm + r, y_n - r, xm + r, y_n - r - arm_h, width=w, net="LANE_N")
            )
        # Bottom U-turn split into two 90-deg arcs centered at (xm + 2r, y_n - r - arm_h)
        cy_u = y_n - r - arm_h
        items.append(_kicad_arc_sexpr(xm + 2.0 * r, cy_u, r, 180.0, 270.0, width=w, net="LANE_N"))
        items.append(_kicad_arc_sexpr(xm + 2.0 * r, cy_u, r, 270.0, 360.0, width=w, net="LANE_N"))
        if arm_h > 1e-6:
            items.append(
                _kicad_seg_sexpr(xm + 3.0 * r, cy_u, xm + 3.0 * r, y_n - r, width=w, net="LANE_N")
            )
        # Exit 90-deg arc: (xm + 3r, y_n - r) -> (xm + 4r, y_n), center (xm + 4r, y_n - r)
        items.append(
            _kicad_arc_sexpr(xm + 4.0 * r, y_n - r, r, 180.0, 90.0, width=w, net="LANE_N")
        )
        items.append(_kicad_seg_sexpr(xm + 4.0 * r, y_n, x_end, y_n, width=w, net="LANE_N"))

        pcb_text = f"""(kicad_pcb (version 20260101) (generator "pcbnew") (generator_version "10.0")
          (general (thickness 1.6))
          (layers
            (0 "F.Cu" signal) (1 "In1.Cu" power) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
          (setup (stackup
            (layer "F.Cu" (type "copper") (thickness 0.035))
            (layer "dielectric 1" (type "prepreg") (thickness {h_diel}) (epsilon_r 4.2))
            (layer "In1.Cu" (type "copper") (thickness 0.0175))
            (layer "dielectric 2" (type "core") (thickness 1.40) (epsilon_r 4.4))
            (layer "B.Cu" (type "copper") (thickness 0.035))))
          (net 0 "") (net 1 "LANE_P") (net 2 "LANE_N") (net 3 "GND")
          (footprint "Pkg:TX" (layer "F.Cu") (at {x0} {-0.5 * (y_p + y_n)})
            (property "Reference" "U1") (property "Value" "TX")
            (pad "1" smd rect (at 0 -0.12) (size 0.18 0.12) (layers "F.Cu") (net 1 "LANE_P"))
            (pad "2" smd rect (at 0 0.12) (size 0.18 0.12) (layers "F.Cu") (net 2 "LANE_N")))
          (footprint "Pkg:RX" (layer "F.Cu") (at {x_end} {-0.5 * (y_p + y_n)})
            (property "Reference" "U2") (property "Value" "RX")
            (pad "1" smd rect (at 0 -0.12) (size 0.18 0.12) (layers "F.Cu") (net 1 "LANE_P"))
            (pad "2" smd rect (at 0 0.12) (size 0.18 0.12) (layers "F.Cu") (net 2 "LANE_N")))
          {"".join(items)}
          (zone (net 3) (net_name "GND") (layer "In1.Cu")
            (polygon (pts (xy 0 -20) (xy 30 -20) (xy 30 0) (xy 0 0)))
            (filled_polygon (layer "In1.Cu")
              (pts (xy 0.5 -19.5) (xy 29.5 -19.5) (xy 29.5 -0.5) (xy 0.5 -0.5))))
          (gr_rect (start 0 -20) (end 30 0) (layer "Edge.Cuts") (width 0.1)))"""
        pcb_path = tmp_path / f"uturn_{tag}_{arm_h:.5f}.kicad_pcb"
        pcb_path.write_text(pcb_text, encoding="utf-8")
        return load_kicad_board(pcb_path)

    # 1) Exact 3.5*W: R=0.270 mm, W=0.120 mm -> 2*R - W = 0.420 mm == 3.5*W -> 0 false positives!
    board_ok = _build_uturn_board(0.270, "exact_3_5w")
    rep_ok = evaluate_diff_geometry_rules(
        board_ok,
        rules=[SI_MEANDER_GEOMETRY, SI_TRACE_RIGHT_OR_ACUTE_ANGLE],
        require_arc_meander=True,
        meander_spacing_ratio=3.5,
    )
    assert rep_ok.passed is True
    assert rep_ok.findings == ()

    # 2) Tight 3.0*W: R=0.240 mm, W=0.120 mm -> 2*R - W = 0.360 mm < 0.420 mm -> strictly caught!
    board_tight = _build_uturn_board(0.240, "tight_3_0w")
    rep_tight = evaluate_diff_geometry_rules(
        board_tight,
        rules=[SI_MEANDER_GEOMETRY],
        require_arc_meander=True,
        meander_spacing_ratio=3.5,
    )
    sc_tight = [
        f
        for f in rep_tight.findings
        if f.rule_id == SI_MEANDER_GEOMETRY and f.details.get("subrule") == "self_coupling_spacing"
    ]
    assert sc_tight
    assert min(f.measured for f in sc_tight if f.measured is not None) == pytest.approx(
        0.36, abs=0.005
    )
    assert sc_tight[0].limit == pytest.approx(0.42, abs=1e-6)

    # 3) Barely tight: R=0.268 mm -> 2*R - W = 0.416 mm < 0.420 mm -> still caught!
    board_barely = _build_uturn_board(0.268, "barely_tight")
    rep_barely = evaluate_diff_geometry_rules(
        board_barely,
        rules=[SI_MEANDER_GEOMETRY],
        require_arc_meander=True,
        meander_spacing_ratio=3.5,
    )
    sc_barely = [
        f
        for f in rep_barely.findings
        if f.rule_id == SI_MEANDER_GEOMETRY and f.details.get("subrule") == "self_coupling_spacing"
    ]
    assert sc_barely
    assert min(f.measured for f in sc_barely if f.measured is not None) == pytest.approx(
        0.416, abs=0.002
    )
