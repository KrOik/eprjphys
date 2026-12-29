"""Tests for S4 (`S4:constraints`) geometry precision and self-explanatory Chinese diagnostics."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    FootprintGraphic,
    KeepoutRegion,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.vcs.ci_runner import (
    _describe_keepout_zh,
    _is_edge_exempt_connector,
    _keepout_prohibits,
    _make_finding,
    evaluate_constraints,
    run_ci_pipeline,
)
from eprjphys.vcs.manifest import (
    BoardSizeMaxConfig,
    ConstraintsConfig,
    MinTraceWidthConfig,
    default_manifest,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
MINI_2LAYER = REPO_ROOT / "tests" / "fixtures" / "public" / "mini_2layer.epro2"


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))


def _base_board() -> BoardGeometry:
    return BoardGeometry(
        name="s4_ux_board",
        source_eda="jlc-eprj3",
        stackup=[
            StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6),
            StackupLayer(name="Dielectric1", index=1, kind="dielectric", thickness_m=1.5e-3),
            StackupLayer(name="BottomLayer", index=2, kind="copper", thickness_m=35e-6),
        ],
        outline=BoardOutline(exterior_mm=_rect(0.0, 0.0, 50.0, 40.0)),
    )


def test_jlc_copper_only_keepout_ignores_traces_vias_pads_and_flags_poured_polygon() -> None:
    """JLC prohibitType=['COPPER'] means 禁止铺铜区 — never false-flag traces, vias, or pads."""
    board = _base_board()
    copper_only_ko = KeepoutRegion(
        layer="TopLayer",
        exterior_mm=_rect(10.0, 10.0, 20.0, 20.0),
        reason="prohibit:copper",
        prohibit_types=("COPPER",),
    )
    assert _keepout_prohibits(copper_only_ko, "pour") is True
    assert _keepout_prohibits(copper_only_ko, "trace") is False
    assert _keepout_prohibits(copper_only_ko, "via") is False
    assert _keepout_prohibits(copper_only_ko, "pad") is False
    assert _describe_keepout_zh(copper_only_ko) == "顶层禁止铺铜区"

    board.keepouts = [copper_only_ko]
    board.traces = [
        TraceSegment(
            net="SIG_SPI",
            layer="TopLayer",
            start_mm=(8.0, 15.0),
            end_mm=(22.0, 15.0),
            width_mm=0.254,
        )
    ]
    board.vias = [
        Via(
            net="GND",
            x_mm=15.0,
            y_mm=15.0,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="TopLayer",
            end_layer="BottomLayer",
        )
    ]
    board.pads = [
        Pad(
            refdes="L1",
            pin="1",
            net="SW",
            layer="TopLayer",
            x_mm=12.0,
            y_mm=12.0,
            width_mm=1.2,
            height_mm=1.2,
        )
    ]

    cfg = ConstraintsConfig(forbidden_keepout_overlap=True)
    # Without poured CopperPolygon in the keepout, zero findings must be emitted.
    assert evaluate_constraints(board, cfg) == []

    # BottomLayer pour does not match TopLayer keepout -> still zero findings.
    board.polygons = [
        CopperPolygon(net="GND", layer="BottomLayer", exterior_mm=_rect(12.0, 12.0, 18.0, 18.0))
    ]
    assert evaluate_constraints(board, cfg) == []

    # TopLayer pour overlapping keepout by 2x3 = 6.0 mm² -> caught accurately!
    board.polygons.append(
        CopperPolygon(net="GND", layer="TopLayer", exterior_mm=_rect(12.0, 12.0, 14.0, 15.0))
    )
    findings = evaluate_constraints(board, cfg)
    assert len(findings) == 1
    f = findings[0]
    assert f["rule_id"] == "CONSTRAINT_KEEPOUT_OVERLAP"
    assert f["unit"] == "mm²"
    assert f["limit_op"] == "zero"
    assert f["is_default_rule"] is True
    assert f["subject_zh"] == "GND 顶层铺铜"
    assert f["target_zh"] == "顶层禁止铺铜区（L1 附近 · (15.0, 15.0) mm）"
    assert f["headline"] == (
        "进入禁止区域：GND 顶层铺铜 侵入 顶层禁止铺铜区（L1 附近 · (15.0, 15.0) mm）"
    )
    assert f["object_kind"] == "pour"
    assert f["object_kind_zh"] == "铺铜"
    assert f["nearby_refdes"] == ["L1"]
    assert f["keepout_bbox_mm"] == [10.0, 10.0, 20.0, 20.0]
    assert f["overlap_bbox_mm"] == [12.0, 12.0, 14.0, 15.0]
    assert f["blocking_text"] == "严重"
    assert f["measured"] == 6.0
    assert f["measured_text"] == "重叠面积 6.00 mm²，要求 0 mm²（禁止重叠）"
    assert f["rule_source_zh"] == "S4 默认基础规则：禁止受限图元侵入对应禁布区"
    assert "prohibit:copper" not in f["headline"]
    assert "prohibit:copper" not in (f["target_zh"] or "")


def test_kicad_plural_keepout_types_flag_each_respective_primitive() -> None:
    """KiCad ('TRACKS', 'VIAS', 'COPPERPOUR') flags traces, vias, and pours, not SMD pads."""
    board = _base_board()
    ko = KeepoutRegion(
        layer="F.Cu",
        exterior_mm=_rect(10.0, 10.0, 20.0, 20.0),
        reason="keepout:rf_zone",
        prohibit_types=("TRACKS", "VIAS", "COPPERPOUR"),
    )
    assert _keepout_prohibits(ko, "trace") is True
    assert _keepout_prohibits(ko, "via") is True
    assert _keepout_prohibits(ko, "pour") is True
    assert _keepout_prohibits(ko, "pad") is False
    assert _describe_keepout_zh(ko) == "顶层禁布区（禁铺铜/禁布线/禁过孔）"

    board.keepouts = [ko]
    board.traces = [
        TraceSegment(
            net="RF_OUT",
            layer="F.Cu",
            start_mm=(9.0, 15.0),
            end_mm=(11.0, 15.0),
            width_mm=0.2,
        )
    ]
    board.vias = [
        Via(
            net="GND",
            x_mm=15.0,
            y_mm=15.0,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="F.Cu",
            end_layer="B.Cu",
        )
    ]
    board.polygons = [
        CopperPolygon(net="GND", layer="F.Cu", exterior_mm=_rect(18.0, 18.0, 21.0, 21.0))
    ]
    # SMD pad (drill_mm=0) is allowed because FOOTPRINTS/PADS are not prohibited.
    board.pads = [
        Pad(
            refdes="C1",
            pin="1",
            net="RF_OUT",
            layer="F.Cu",
            x_mm=13.0,
            y_mm=13.0,
            width_mm=0.8,
            height_mm=0.8,
            drill_mm=0.0,
        )
    ]

    findings = evaluate_constraints(board, ConstraintsConfig(forbidden_keepout_overlap=True))
    assert len(findings) == 3
    subjects = {f["subject_zh"] for f in findings}
    assert subjects == {
        "RF_OUT 顶层走线（宽 0.2 mm）",
        "GND 过孔（Ø0.3/0.6 mm）",
        "GND 顶层铺铜",
    }
    for f in findings:
        assert f["target_zh"] == (
            "顶层禁布区（禁铺铜/禁布线/禁过孔 · rf_zone · C1 附近 · (15.0, 15.0) mm）"
        )
        assert f["unit"] == "mm²"
        assert f["limit_op"] == "zero"
        assert f["is_default_rule"] is True
        assert f["keepout_bbox_mm"] == [10.0, 10.0, 20.0, 20.0]
        assert len(f["overlap_bbox_mm"]) == 4

    # Footprints-only keepout catches pads only.
    fp_ko = KeepoutRegion(
        layer="MultiLayer",
        exterior_mm=_rect(10.0, 10.0, 20.0, 20.0),
        reason="keepout:height",
        prohibit_types=("FOOTPRINTS",),
    )
    assert _describe_keepout_zh(fp_ko) == "全层禁止器件区"
    board.keepouts = [fp_ko]
    fp_findings = evaluate_constraints(board, ConstraintsConfig(forbidden_keepout_overlap=True))
    assert len(fp_findings) == 1
    assert fp_findings[0]["subject_zh"] == "焊盘 C1.1（RF_OUT）"
    assert fp_findings[0]["headline"] == (
        "进入禁止区域：焊盘 C1.1（RF_OUT） 侵入 "
        "全层禁止器件区（height · C1 附近 · (15.0, 15.0) mm）"
    )
    assert fp_findings[0]["object_kind"] == "pad"


def test_edge_clearance_exempts_board_edge_connectors_and_checks_copper_polygons() -> None:
    """Overhanging/edge USB & J1 connectors are exempted; comp centers ignored; pours checked."""
    board = _base_board()
    board.components = [
        # Overhanging USB-C connector at left board edge x=0
        Component(
            refdes="USB1",
            component_id="cmp_usb1",
            layer="TopLayer",
            x_mm=1.2,
            y_mm=20.0,
            footprint="USB-C-SMD-16P",
            part_class="connector",
            footprint_graphics=(
                FootprintGraphic(
                    layer="ComponentShapeLayer",
                    paths_mm=(_rect(-1.5, 15.5, 5.0, 24.5),),
                    width_mm=0.1,
                    filled=True,
                ),
            ),
        ),
        # Board-edge pin header J1 near bottom edge y=0
        Component(
            refdes="J1",
            component_id="cmp_j1",
            layer="TopLayer",
            x_mm=25.0,
            y_mm=1.2,
            footprint="HDR-2.54-1x4",
        ),
        # Overhanging connector registered with U-prefix refdes + overhanging body + USB pins
        Component(
            refdes="U9",
            component_id="cmp_u9",
            layer="TopLayer",
            x_mm=48.5,
            y_mm=30.0,
            footprint="TYPEC_CUSTOM",
            footprint_graphics=(
                FootprintGraphic(
                    layer="Document",
                    paths_mm=(_rect(46.0, 26.0, 51.2, 34.0),),
                    width_mm=0.1,
                ),
            ),
        ),
        # Ordinary resistor R3 near right edge -> its pad MUST be flagged; its center alone must NOT
        Component(
            refdes="R3",
            component_id="cmp_r3",
            layer="TopLayer",
            x_mm=49.7,
            y_mm=10.0,
            footprint="R_0603",
        ),
        # ESD diode near edge -> MUST NOT be falsely matched by 'sd' token!
        Component(
            refdes="D1",
            component_id="cmp_d1",
            layer="TopLayer",
            x_mm=49.7,
            y_mm=15.0,
            footprint="ESD_0402",
        ),
        # Component center near top edge with pads far inside -> NO false positive from comp center!
        Component(
            refdes="C5",
            component_id="cmp_c5",
            layer="TopLayer",
            x_mm=20.0,
            y_mm=39.9,
            footprint="C_0603",
        ),
    ]
    board.pads = [
        # Exempted USB1 shell & signal pads overhanging/hugging left edge
        Pad("USB1", "S1", "GND", "TopLayer", 0.0, 16.0, 1.2, 1.8, drill_mm=0.6),
        Pad("USB1", "A4", "VBUS", "TopLayer", 0.8, 20.0, 0.3, 0.8),
        # Exempted J1 header pad 0.2 mm from bottom edge
        Pad("J1", "1", "VCC", "TopLayer", 25.0, 0.6, 0.8, 0.8, drill_mm=0.5),
        # Exempted U9 overhanging interface pad
        Pad("U9", "A1", "VBUS", "TopLayer", 49.9, 30.0, 0.4, 0.8),
        # Ordinary resistor R3 pad 0.10 mm from right edge (x=49.7, w=0.4 -> max_x=49.9 -> 0.1 mm)
        Pad("R3", "1", "VCC", "TopLayer", 49.7, 10.0, 0.4, 0.4),
        # ESD diode D1 pad 0.10 mm from right edge -> must ALSO be caught
        Pad("D1", "1", "USB_DP", "TopLayer", 49.7, 15.0, 0.4, 0.4),
        # C5 pad safely inside at (20, 35)
        Pad("C5", "1", "GND", "TopLayer", 20.0, 35.0, 0.8, 0.8),
    ]
    board.traces = [
        # Trace 0.10 mm from top edge (y=39.8, width=0.2 -> clearance 0.10 mm < 0.30 mm)
        TraceSegment("GND", "TopLayer", (10.0, 39.8), (15.0, 39.8), 0.2),
    ]
    board.vias = [
        # Via 0.05 mm from bottom edge (y=0.35, pad=0.6 -> clearance 0.05 mm < 0.30 mm)
        Via("GND", 10.0, 0.35, 0.3, 0.6, "TopLayer", "BottomLayer"),
    ]
    board.polygons = [
        # Poured copper polygon 0.15 mm from bottom edge (< 0.30 mm)
        CopperPolygon("GND", "TopLayer", _rect(30.0, 0.15, 40.0, 5.0)),
    ]

    cfg = ConstraintsConfig(edge_clearance_mm=0.3, forbidden_keepout_overlap=False)
    findings = evaluate_constraints(board, cfg)

    subjects = [f["subject_zh"] for f in findings]
    assert set(subjects) == {
        "焊盘 R3.1（VCC）",
        "焊盘 D1.1（USB_DP）",
        "GND 顶层走线",
        "GND 过孔",
        "GND 顶层铺铜",
    }
    # Exempted connectors must never appear
    exempt_refs = {f["refdes"] for f in findings if f["refdes"]}
    assert "USB1" not in exempt_refs
    assert "J1" not in exempt_refs
    assert "U9" not in exempt_refs
    assert "C5" not in exempt_refs

    for f in findings:
        assert f["rule_id"] == "CONSTRAINT_EDGE_CLEARANCE"
        assert f["unit"] == "mm"
        assert f["limit_op"] == "min"
        assert f["is_default_rule"] is False
        assert f["headline"] == f"离板边太近：{f['subject_zh']}"
        assert "要求 ≥ 0.3 mm" in f["measured_text"]
        assert "压边连接器焊盘已自动豁免" in (f["rule_source_zh"] or "")


def test_is_edge_exempt_connector_helper_three_arg_and_interior_connector() -> None:
    """Direct check on _is_edge_exempt_connector 3-arg call and interior header non-exemption."""
    from shapely.geometry import Polygon

    outline = Polygon(_rect(0.0, 0.0, 50.0, 40.0))
    interior_hdr = Component(
        refdes="J5",
        component_id="j5",
        layer="TopLayer",
        x_mm=25.0,
        y_mm=20.0,
        footprint="PinHeader_1x02",
    )
    interior_pads = [Pad("J5", "1", "GND", "TopLayer", 25.0, 20.0, 1.0, 1.0)]
    assert _is_edge_exempt_connector(interior_hdr, interior_pads, outline) is False

    edge_sw = Component(
        refdes="SW1",
        component_id="sw1",
        layer="TopLayer",
        x_mm=0.8,
        y_mm=20.0,
        footprint="SW_Tactile",
    )
    edge_pads = [Pad("SW1", "1", "KEY_IN", "TopLayer", 0.5, 20.0, 0.8, 0.8)]
    assert _is_edge_exempt_connector(edge_sw, edge_pads, outline) is True


def test_polarity_units_small_overlap_and_rule_sources_across_all_s4_rules() -> None:
    """Verify exact units, ≥/≤/=0 polarity, small overlap text, and by_net vs global trace rules."""
    board = _base_board()  # 50 x 40 mm
    board.traces = [
        # Hits by_net rule for VCC (0.25 < 0.50)
        TraceSegment("VCC", "TopLayer", (5.0, 10.0), (10.0, 10.0), 0.25),
        # Hits global default rule for SIG (0.12 < 0.20)
        TraceSegment("SIG", "BottomLayer", (5.0, 12.0), (10.0, 12.0), 0.12),
    ]
    board.vias = [
        Via("VCC", 5.0, 10.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
    ]
    # Small overlap (< 0.01 mm²): 0.05 x 0.05 = 0.0025 mm²
    board.keepouts = [
        KeepoutRegion(
            layer="TopLayer",
            exterior_mm=_rect(20.0, 20.0, 25.0, 25.0),
            reason="prohibit:copper,track",
            prohibit_types=("COPPER", "TRACK"),
        )
    ]
    board.polygons = [
        CopperPolygon("GND", "TopLayer", _rect(24.95, 24.95, 26.0, 26.0)),
    ]

    cfg = ConstraintsConfig(
        board_size_max_mm=BoardSizeMaxConfig(width=45.0, height=35.0),
        min_trace_width_mm=MinTraceWidthConfig(default=0.20, by_net={"VCC": 0.50}),
        min_via_count_per_net={"VCC": 4},
        forbidden_keepout_overlap=True,
    )
    findings = evaluate_constraints(board, cfg)
    by_rule: dict[str, list[dict[str, Any]]] = {}
    for f in findings:
        by_rule.setdefault(f["rule_id"], []).append(f)

    # 1) Board size width & height -> max (≤) in mm
    fw = by_rule["CONSTRAINT_BOARD_SIZE_WIDTH"][0]
    assert fw["unit"] == "mm"
    assert fw["limit_op"] == "max"
    assert fw["measured_text"] == "提取值 50 mm，上限 ≤ 45 mm"
    assert "上限 ≤ 45 mm" in (fw["rule_source_zh"] or "")
    assert fw["is_default_rule"] is False

    fh = by_rule["CONSTRAINT_BOARD_SIZE_HEIGHT"][0]
    assert fh["unit"] == "mm"
    assert fh["limit_op"] == "max"
    assert fh["measured_text"] == "提取值 40 mm，上限 ≤ 35 mm"

    # 2) Min trace width -> min (≥) in mm, distinguishing by_net vs global default
    tw_by_net = {f["net"]: f for f in by_rule["CONSTRAINT_MIN_TRACE_WIDTH"]}
    assert tw_by_net["VCC"]["unit"] == "mm"
    assert tw_by_net["VCC"]["limit_op"] == "min"
    assert tw_by_net["VCC"]["headline"] == "走线过细：VCC 顶层走线"
    assert tw_by_net["VCC"]["measured_text"] == "提取值 0.25 mm，要求 ≥ 0.5 mm"
    assert (
        tw_by_net["VCC"]["rule_source_zh"]
        == "S4 项目规则：网络 VCC 专属最小线宽（要求 ≥ 0.5 mm）"
    )

    assert tw_by_net["SIG"]["headline"] == "走线过细：SIG 底层走线"
    assert tw_by_net["SIG"]["measured_text"] == "提取值 0.12 mm，要求 ≥ 0.2 mm"
    assert tw_by_net["SIG"]["rule_source_zh"] == "S4 项目规则：全局最小线宽（要求 ≥ 0.2 mm）"

    # 3) Min via count -> min (≥) in 个 (integer formatting)
    fv = by_rule["CONSTRAINT_MIN_VIA_COUNT"][0]
    assert fv["unit"] == "个"
    assert fv["limit_op"] == "min"
    assert fv["subject_zh"] == "网络 VCC"
    assert fv["headline"] == "过孔数量不足：网络 VCC"
    assert fv["measured_text"] == "提取值 1 个，要求 ≥ 4 个"
    assert fv["rule_source_zh"] == "S4 项目规则：网络 VCC 最少过孔数（要求 ≥ 4 个）"

    # 4) Small keepout overlap (< 0.01 mm²) -> never misleading "提取值 0 mm²，允许 0 mm²"
    fko = by_rule["CONSTRAINT_KEEPOUT_OVERLAP"][0]
    assert fko["unit"] == "mm²"
    assert fko["limit_op"] == "zero"
    assert fko["target_zh"] == "顶层禁布区（禁铺铜/禁布线 · (22.5, 22.5) mm）"
    assert fko["measured_text"] == "重叠面积 < 0.01 mm²（提取值 0.0025 mm²，要求 0 mm² 无重叠）"
    assert "prohibit:" not in fko["headline"]

    # 5) Boundary graze (measured == 0.0 with limit_op == "zero") + backward-compat non-S4 finding
    fgraze = _make_finding(
        rule_id="CONSTRAINT_KEEPOUT_OVERLAP",
        severity="error",
        message="graze",
        measured=0.0,
        limit=0.0,
        limit_op="zero",
        is_default_rule=True,
    )
    assert fgraze["unit"] == "mm²"
    assert fgraze["measured_text"] == "边界擦边接触（重叠面积 < 0.01 mm²，要求 0 mm² 无重叠）"

    flegacy = _make_finding(
        rule_id="GATE_MAX_IR_DROP_MV",
        severity="error",
        message="ir drop",
        net="VDD",
        measured=42.5,
        limit=30.0,
    )
    assert flegacy["limit_op"] is None
    assert flegacy["is_default_rule"] is False
    assert flegacy["measured_text"] == "仿真值 42.5 mV，允许 30 mV"


def test_ci_pipeline_s4_stage_metrics_and_padcheck_default_rule_tags(monkeypatch: Any) -> None:
    """S4 stage sets default_base_rules_active and tags PADCHECK_* findings as default rules."""
    import eprjphys.solvers.padcheck_2d as padcheck_mod

    monkeypatch.setattr(
        padcheck_mod,
        "run_padcheck",
        lambda board: {
            "findings": [
                {
                    "code": "SHORT",
                    "severity": "error",
                    "net": "VCC",
                    "refs": ["R1", "R2"],
                    "layer": "TopLayer",
                    "location_mm": [10.0, 12.0],
                    "message": "Pads R1.1 and R2.1 clearance < 0.15 mm",
                }
            ]
        },
    )
    manifest = default_manifest(board_path=MINI_2LAYER.name)
    manifest.gates.enable_padcheck = True
    report = run_ci_pipeline(MINI_2LAYER, manifest=manifest, target="physics-full")
    stages = {s["name"]: s for s in report["stages"]}
    assert stages["constraints"]["metrics"]["default_base_rules_active"] is True

    pc_findings = [f for f in report["findings"] if f["rule_id"] == "PADCHECK_SHORT"]
    assert len(pc_findings) == 1
    assert pc_findings[0]["is_default_rule"] is True
    assert (
        pc_findings[0]["rule_source_zh"]
        == "S4 默认基础规则：焊盘与阻焊真多边形检查（可在 签核判定线中开关）"
    )
