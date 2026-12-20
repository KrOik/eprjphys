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
