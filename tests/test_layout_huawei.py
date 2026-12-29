"""End-to-end deterministic regressions for the 12 Huawei PCB layout review rules."""

from __future__ import annotations

import json
import math
from dataclasses import replace

import pytest

from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    NetClassSpec,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.layout_limits import (
    DEFAULT_LAYOUT_LIMITS,
    LAYOUT_LIMITS,
    resolve_layout_limits,
    serialize_layout_limits_catalog,
    use_layout_limits,
)
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.pipeline import run_layout_audit
from eprjphys.report.rule_catalog import RULES, get_rule
from eprjphys.solvers.layout_pitfalls import audit_layout

TOP, IN1, IN2, BOT = "F.Cu", "In1.Cu", "In2.Cu", "B.Cu"

DEFAULT_ON_HUAWEI_CODES = (
    "LAY_ACUTE_ANGLE",
    "LAY_VIA_IN_PAD",
    "LAY_COPPER_EDGE_CLEARANCE",
    "LAY_TOMBSTONE_ASYMMETRY",
    "LAY_MOUNTING_HOLE_KEEPOUT",
)

DEFAULT_OFF_HUAWEI_CODES = (
    "LAY_COMPONENT_EDGE_CLEARANCE",
    "LAY_3W_CROSSTALK_SPACING",
    "LAY_20H_PLANE_PULLBACK",
    "LAY_HS_PLANE_SPLIT_CROSSING",
    "LAY_RETURN_VIA_DISTANCE",
    "LAY_HS_STUB_LENGTH",
    "LAY_DIFF_INTRA_SKEW",
)


@pytest.fixture(autouse=True)
def _offline(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    yield
    reset_default_tracker()


def _box(x1: float, y1: float, x2: float, y2: float):
    return ((x1, y1), (x2, y1), (x2, y2), (x1, y2))


def _board(*layers: str, outline_rect=(0.0, 0.0, 50.0, 50.0)) -> BoardGeometry:
    layer_names = layers or (TOP, BOT)
    stackup: list[StackupLayer] = []
    idx = 0
    for i, name in enumerate(layer_names):
        stackup.append(StackupLayer(name, idx, "copper", 35e-6))
        idx += 1
        if i < len(layer_names) - 1:
            stackup.append(
                StackupLayer(f"Diel{i + 1}", idx, "dielectric", 0.2e-3, permittivity=4.4)
            )
            idx += 1
    return BoardGeometry(
        "huawei-test",
        stackup=stackup,
        outline=BoardOutline(_box(*outline_rect)) if outline_rect is not None else None,
    )


def _part(
    board: BoardGeometry,
    ref: str,
    value: str,
    pins: list[tuple],
    *,
    layer: str = TOP,
    footprint: str = "",
    dnp: bool = False,
) -> None:
    functions: dict[str, str] = {}
    for i, pin_spec in enumerate(pins, start=1):
        net, func, x, y, *rest = pin_spec
        w = rest[0] if len(rest) >= 1 else 0.4
        h = rest[1] if len(rest) >= 2 else 0.4
        drill = rest[2] if len(rest) >= 3 else 0.0
        plated = rest[3] if len(rest) >= 4 else True
        functions[str(i)] = func
        board.pads.append(Pad(ref, str(i), net, layer, x, y, w, h, drill_mm=drill, plated=plated))
    board.components.append(
        Component(
            ref,
            ref,
            layer,
            sum(p[2] for p in pins) / len(pins),
            sum(p[3] for p in pins) / len(pins),
            value=value,
            footprint=footprint,
            pin_functions=functions,
            dnp=dnp,
        )
    )


def _trace(
    board: BoardGeometry,
    net: str,
    a: tuple[float, float],
    b: tuple[float, float],
    w: float = 0.2,
    layer: str = TOP,
    *,
    editable: bool = True,
) -> None:
    board.traces.append(TraceSegment(net, layer, a, b, w, editable=editable))


def _fill(
    board: BoardGeometry,
    net: str,
    rect: tuple[float, float, float, float],
    *voids: tuple[float, float, float, float],
    layer: str = TOP,
) -> None:
    board.polygons.append(CopperPolygon(net, layer, _box(*rect), tuple(_box(*v) for v in voids)))


def _run_and_validate(
    board: BoardGeometry,
    code: str,
    *,
    overrides: dict | None = None,
    check_default_limit: bool = True,
) -> list[dict]:
    """Run audit end-to-end (with optional layout_limits overrides) and assert all invariants."""
    resolved = resolve_layout_limits(overrides) if overrides is not None else None
    with use_layout_limits(resolved):
        result = run_layout_audit(board)
        json.dumps(result, allow_nan=False)
        assert result["omitted"] == 0
        assert len({row["id"] for row in result["findings"]}) == result["finding_count"]
        hits = [r for r in result["findings"] if r["rule_code"] == code]
        for row in hits:
            rule = get_rule(row["rule_code"])
            assert rule is not None
            if check_default_limit:
                assert rule.limit_text == row["limit_text"]
                assert row["limit"] == pytest.approx(rule.warn_limit)
            assert row["headline"]
            assert row["measured_text"]
            assert row["limit_text"]
            assert row["limit_text"] in row["measured_text"]
            assert row["unit"] in row["measured_text"]
            assert row["why"] and row["why"] in row["explanation"]
            assert row["fix_steps"] and "嘉立创 EDA" in row["fix_steps"][0]
            assert not row["fix_native"] and not row["fix_patch_ids"]
            assert LAYOUT_LIMITS[row["rule_code"]].tripped(row["measured"])
        # Also verify audit_layout() directly honors the same overrides.
        raw_audit = audit_layout(board, layout_limit_overrides=overrides)
        raw_hits = [f for f in raw_audit.findings if f.rule_code == code]
        assert len(raw_hits) == len(hits)
        return hits


# ---------------------------------------------------------------------------
# Catalog contract test
# ---------------------------------------------------------------------------


def test_catalog_contract_32_rules_25_on_7_off():
    catalog = serialize_layout_limits_catalog()
    assert len(catalog) == 32
    assert {item["id"] for item in catalog} == set(DEFAULT_LAYOUT_LIMITS.keys())

    default_on = [item for item in catalog if item["default_enabled"] is True]
    default_off = [item for item in catalog if item["default_enabled"] is False]
    assert len(default_on) == 25
    assert len(default_off) == 7
    assert {item["id"] for item in default_off} == set(DEFAULT_OFF_HUAWEI_CODES)
    assert set(DEFAULT_ON_HUAWEI_CODES).issubset({item["id"] for item in default_on})

    required_keys = {
        "id",
        "default_value",
        "default_enabled",
        "value",
        "enabled",
        "unit",
        "minimum",
        "title_zh",
        "category_zh",
    }
    for item in catalog:
        assert required_keys.issubset(item.keys())
        assert item["enabled"] is item["default_enabled"]
        assert item["value"] == item["default_value"]
        assert item["title_zh"]
        assert item["category_zh"]


def test_user_facing_rule_copy_hides_ipc_gb_and_huawei_citations():
    forbidden = ("华为", "Huawei", "IPC-", "IPC ", "国标", "GB/T", "GJB", "SJ/T", "依据《")
    for code, rule in RULES.items():
        for field_name in ("name", "subject", "why", "fix_hint"):
            text = getattr(rule, field_name, "") or ""
            for token in forbidden:
                assert token not in text, (
                    f"Rule {code}.{field_name} leaked standard citation {token!r}: {text!r}"
                )


# ---------------------------------------------------------------------------
# 1. LAY_ACUTE_ANGLE (Default ON, min 90 deg)
# ---------------------------------------------------------------------------


def _board_acute_angle(*, angle_deg: float = 45.0, editable: bool = True) -> BoardGeometry:
    b = _board()
    rad = math.radians(angle_deg)
    _trace(b, "SIG_A", (10.0, 10.0), (20.0, 10.0), 0.25, editable=editable)
    _trace(
        b,
        "SIG_A",
        (10.0, 10.0),
        (10.0 + 10.0 * math.cos(rad), 10.0 + 10.0 * math.sin(rad)),
        0.25,
        editable=editable,
    )
    return b


def test_lay_acute_angle_positive_negative_and_exclusions():
    # Positive: 45 deg acute corner
    hits = _run_and_validate(_board_acute_angle(angle_deg=45.0), "LAY_ACUTE_ANGLE")
    assert len(hits) == 1
    assert hits[0]["measured"] == pytest.approx(45.0, abs=0.05)
    assert hits[0]["net"] == "SIG_A"

    # Negative: 90 deg and 135 deg corners are clean
    assert not _run_and_validate(_board_acute_angle(angle_deg=90.0), "LAY_ACUTE_ANGLE")
    assert not _run_and_validate(_board_acute_angle(angle_deg=135.0), "LAY_ACUTE_ANGLE")

    # Exclusion: editable=False (arc approximation) is ignored
    assert not _run_and_validate(
        _board_acute_angle(angle_deg=30.0, editable=False), "LAY_ACUTE_ANGLE"
    )

    # Default ON -> disabled via False
    assert not _run_and_validate(
        _board_acute_angle(angle_deg=45.0),
        "LAY_ACUTE_ANGLE",
        overrides={"LAY_ACUTE_ANGLE": False},
    )


# ---------------------------------------------------------------------------
# 2. LAY_VIA_IN_PAD (Default ON, min 0.20 mm)
# ---------------------------------------------------------------------------


def _board_via_in_pad(
    *,
    via_x: float = 10.0,
    sme: float | None = None,
    fill_k: float = 0.0,
    thermal_pad: bool = False,
    board_via_sme: float | None = None,
) -> BoardGeometry:
    b = _board()
    if board_via_sme is not None:
        b.design_rules = BoardDesignRules(via_solder_mask_expansion_mm=board_via_sme)
    if thermal_pad:
        _part(
            b,
            "U1",
            "DRV8833",
            [
                ("GND", "EPAD", 10.0, 10.0, 3.0, 3.0),
                ("A", "A", 7.0, 10.0),
                ("B", "B", 13.0, 10.0),
                ("C", "C", 10.0, 7.0),
                ("D", "D", 10.0, 13.0),
            ],
            footprint="QFN-16",
        )
    else:
        _part(
            b,
            "R1",
            "10k",
            [("SIG1", "1", 10.0, 10.0, 1.0, 1.0), ("GND", "2", 14.0, 10.0, 1.0, 1.0)],
        )
    b.vias.append(
        Via(
            "SIG1" if not thermal_pad else "GND",
            via_x,
            10.0,
            0.3,
            0.6,
            TOP,
            BOT,
            solder_mask_expansion_mm=sme,
            fill_k_w_per_mk=fill_k,
        )
    )
    return b


def test_lay_via_in_pad_positive_negative_and_exclusions():
    # Positive: via centered directly on SMD pad -> distance 0.0 mm
    hits = _run_and_validate(_board_via_in_pad(via_x=10.0), "LAY_VIA_IN_PAD")
    assert len(hits) == 1
    assert hits[0]["measured"] == pytest.approx(0.0, abs=1e-4)
    assert hits[0]["evidence"]["inside_pad"] is True

    # Positive: via edge 0.10 mm from pad edge (pad right 10.5, via r=0.3 -> center 10.9)
    hits_near = _run_and_validate(_board_via_in_pad(via_x=10.9), "LAY_VIA_IN_PAD")
    assert len(hits_near) == 1
    assert hits_near[0]["measured"] == pytest.approx(0.10, abs=0.01)

    # Negative: via edge 0.30 mm from pad edge (center at 11.1) -> clean
    assert not _run_and_validate(_board_via_in_pad(via_x=11.1), "LAY_VIA_IN_PAD")

    # Exclusions: tented via (per-via or board-level), resin-filled via, IC thermal pad
    assert not _run_and_validate(_board_via_in_pad(via_x=10.0, sme=-0.1), "LAY_VIA_IN_PAD")
    assert not _run_and_validate(
        _board_via_in_pad(via_x=10.0, board_via_sme=-0.05), "LAY_VIA_IN_PAD"
    )
    assert not _run_and_validate(_board_via_in_pad(via_x=10.0, fill_k=1.2), "LAY_VIA_IN_PAD")
    assert not _run_and_validate(_board_via_in_pad(via_x=10.0, thermal_pad=True), "LAY_VIA_IN_PAD")

    # Default ON -> disabled via False
    assert not _run_and_validate(
        _board_via_in_pad(via_x=10.0),
        "LAY_VIA_IN_PAD",
        overrides={"LAY_VIA_IN_PAD": False},
    )


# ---------------------------------------------------------------------------
# 3. LAY_COPPER_EDGE_CLEARANCE (Default ON, min 0.50 mm)
# ---------------------------------------------------------------------------


def _board_copper_edge(*, edge_gap_mm: float = 0.20, edge_connector: bool = False) -> BoardGeometry:
    b = _board(outline_rect=(0.0, 0.0, 40.0, 40.0))
    if edge_connector:
        # Connector pad right near board edge with direct fanout trace
        _part(b, "USB1", "USB-C", [("SIG_E", "DP", 0.3, 10.0, 0.4, 0.4)])
        _trace(b, "SIG_E", (0.3, 10.0), (5.0, 10.0), 0.2)
    else:
        # Trace parallel to bottom edge y=0; width=0.2 -> centerline at edge_gap_mm + 0.1
        y = edge_gap_mm + 0.1
        _trace(b, "SIG_E", (10.0, y), (30.0, y), 0.2)
    return b


def test_lay_copper_edge_clearance_positive_negative_and_exclusions():
    # Positive: trace edge 0.20 mm from board outline
    hits = _run_and_validate(_board_copper_edge(edge_gap_mm=0.20), "LAY_COPPER_EDGE_CLEARANCE")
    assert len(hits) == 1
    assert hits[0]["measured"] == pytest.approx(0.20, abs=1e-3)
    assert hits[0]["evidence"]["feature"] == "trace"

    # Negative: trace edge 0.60 mm from board outline
    assert not _run_and_validate(_board_copper_edge(edge_gap_mm=0.60), "LAY_COPPER_EDGE_CLEARANCE")

    # Exclusion: edge connector pad & fanout
    assert not _run_and_validate(
        _board_copper_edge(edge_connector=True), "LAY_COPPER_EDGE_CLEARANCE"
    )

    # Default ON -> disabled via False
    assert not _run_and_validate(
        _board_copper_edge(edge_gap_mm=0.20),
        "LAY_COPPER_EDGE_CLEARANCE",
        overrides={"LAY_COPPER_EDGE_CLEARANCE": False},
    )


# ---------------------------------------------------------------------------
# 4. LAY_TOMBSTONE_ASYMMETRY (Default ON, max 2.5 倍)
# ---------------------------------------------------------------------------


def _board_tombstone(
    *, asymmetric: bool = True, footprint: str = "R_0402", dnp: bool = False
) -> BoardGeometry:
    b = _board()
    _part(
        b,
        "R1",
        "10k",
        [("SIG1", "1", 10.0, 10.0, 0.5, 0.5), ("GND", "2", 11.2, 10.0, 0.5, 0.5)],
        footprint=footprint,
        dnp=dnp,
    )
    # Pad 1 connected by a narrow 0.15 mm trace
    _trace(b, "SIG1", (5.0, 10.0), (10.0, 10.0), 0.15)
    if asymmetric:
        # Pad 2 embedded directly in a large solid GND pour
        _fill(b, "GND", (10.8, 6.0, 20.0, 14.0))
    else:
        # Pad 2 connected by a matching 0.15 mm trace
        _trace(b, "GND", (11.2, 10.0), (16.2, 10.0), 0.15)
    return b


def test_lay_tombstone_asymmetry_positive_negative_and_exclusions():
    # Positive: 0402 with narrow trace on pad 1 and solid copper flood on pad 2
    hits = _run_and_validate(_board_tombstone(asymmetric=True), "LAY_TOMBSTONE_ASYMMETRY")
    assert len(hits) == 1
    assert hits[0]["refdes"] == "R1"
    assert hits[0]["measured"] > 2.5
    assert hits[0]["evidence"]["package"] == "0402"
    w1 = hits[0]["evidence"]["pad1_width_mm"]
    w2 = hits[0]["evidence"]["pad2_width_mm"]
    assert hits[0]["measured"] == pytest.approx(max(w1, w2) / max(min(w1, w2), 0.10), rel=0.02)

    # Negative: symmetric 0402 pads
    assert not _run_and_validate(_board_tombstone(asymmetric=False), "LAY_TOMBSTONE_ASYMMETRY")

    # Exclusions: 1206 large package, DNP component
    assert not _run_and_validate(
        _board_tombstone(asymmetric=True, footprint="R_1206"), "LAY_TOMBSTONE_ASYMMETRY"
    )
    assert not _run_and_validate(
        _board_tombstone(asymmetric=True, dnp=True), "LAY_TOMBSTONE_ASYMMETRY"
    )

    # Default ON -> disabled via False
    assert not _run_and_validate(
        _board_tombstone(asymmetric=True),
        "LAY_TOMBSTONE_ASYMMETRY",
        overrides={"LAY_TOMBSTONE_ASYMMETRY": False},
    )


# ---------------------------------------------------------------------------
# 5. LAY_MOUNTING_HOLE_KEEPOUT (Default ON, min 1.50 mm)
# ---------------------------------------------------------------------------


def _board_mounting_hole(*, comp_x: float = 12.6, drill_mm: float = 3.0) -> BoardGeometry:
    b = _board()
    # Mounting hole at (10, 10) with radius drill_mm / 2
    _part(
        b,
        "MH1",
        "M3",
        [("GND", "1", 10.0, 10.0, drill_mm + 1.0, drill_mm + 1.0, drill_mm, False)],
    )
    # Small component centered at comp_x with pads at comp_x and comp_x + 1.0
    # (width 0.4 -> left edge = comp_x - 0.2)
    _part(
        b,
        "R5",
        "10k",
        [("NET1", "1", comp_x, 10.0, 0.4, 0.4), ("NET2", "2", comp_x + 1.0, 10.0, 0.4, 0.4)],
    )
    return b


def test_lay_mounting_hole_keepout_positive_negative_and_exclusions():
    # Positive: hole r=1.5, comp left = 12.6 - 0.2 = 12.4 -> clearance 0.90 mm (< 1.50 mm)
    hits = _run_and_validate(
        _board_mounting_hole(comp_x=12.6, drill_mm=3.0), "LAY_MOUNTING_HOLE_KEEPOUT"
    )
    assert len(hits) == 1
    assert hits[0]["measured"] == pytest.approx(0.90, abs=0.05)
    assert hits[0]["evidence"]["hole_ref"] == "MH1"
    assert hits[0]["evidence"]["component_ref"] == "R5"

    # Negative: clearance >= 1.50 mm (left edge at 13.5 -> clearance 2.0 mm)
    assert not _run_and_validate(
        _board_mounting_hole(comp_x=13.7, drill_mm=3.0), "LAY_MOUNTING_HOLE_KEEPOUT"
    )

    # Exclusion: small hole < 2.0 mm drill
    assert not _run_and_validate(
        _board_mounting_hole(comp_x=11.5, drill_mm=1.2), "LAY_MOUNTING_HOLE_KEEPOUT"
    )

    # Default ON -> disabled via False
    assert not _run_and_validate(
        _board_mounting_hole(comp_x=12.6, drill_mm=3.0),
        "LAY_MOUNTING_HOLE_KEEPOUT",
        overrides={"LAY_MOUNTING_HOLE_KEEPOUT": False},
    )


# ---------------------------------------------------------------------------
# 6. LAY_COMPONENT_EDGE_CLEARANCE (Default OFF, min 3.00 mm)
# ---------------------------------------------------------------------------


def _board_component_edge(
    *, y: float = 1.5, ref: str = "U2", value: str = "OPAMP"
) -> BoardGeometry:
    b = _board(outline_rect=(0.0, 0.0, 50.0, 50.0))
    # Component with 0.4x0.4 pads at (20, y) and (22, y) -> hull bottom edge = y - 0.2
    _part(
        b,
        ref,
        value,
        [("SIG1", "1", 20.0, y, 0.4, 0.4), ("SIG2", "2", 22.0, y, 0.4, 0.4)],
    )
    return b


def test_lay_component_edge_clearance_positive_negative_and_switches():
    bad = _board_component_edge(y=1.5)  # edge distance = 1.30 mm (< 3.00 mm)
    # Default OFF -> silent by default
    assert not _run_and_validate(bad, "LAY_COMPONENT_EDGE_CLEARANCE")

    # Enabled via True
    hits = _run_and_validate(
        bad, "LAY_COMPONENT_EDGE_CLEARANCE", overrides={"LAY_COMPONENT_EDGE_CLEARANCE": True}
    )
    assert len(hits) == 1
    assert hits[0]["measured"] == pytest.approx(1.30, abs=0.02)
    assert hits[0]["evidence"]["component_ref"] == "U2"

    # Enabled via {"enabled": True} and custom numeric override
    assert (
        len(
            _run_and_validate(
                bad,
                "LAY_COMPONENT_EDGE_CLEARANCE",
                overrides={"LAY_COMPONENT_EDGE_CLEARANCE": {"enabled": True}},
            )
        )
        == 1
    )
    assert (
        len(
            _run_and_validate(
                _board_component_edge(y=4.0),
                "LAY_COMPONENT_EDGE_CLEARANCE",
                overrides={"LAY_COMPONENT_EDGE_CLEARANCE": 5.0},
                check_default_limit=False,
            )
        )
        == 1
    )

    # Negative: compliant >= 3.00 mm (hull bottom = 3.8 mm)
    assert not _run_and_validate(
        _board_component_edge(y=4.0),
        "LAY_COMPONENT_EDGE_CLEARANCE",
        overrides={"LAY_COMPONENT_EDGE_CLEARANCE": True},
    )

    # Exclusion: edge connector USB1
    assert not _run_and_validate(
        _board_component_edge(y=1.0, ref="USB1", value="USB-C"),
        "LAY_COMPONENT_EDGE_CLEARANCE",
        overrides={"LAY_COMPONENT_EDGE_CLEARANCE": True},
    )


# ---------------------------------------------------------------------------
# 7. LAY_3W_CROSSTALK_SPACING (Default OFF, min 2.0 倍线宽)
# ---------------------------------------------------------------------------


def _board_3w(
    *,
    net1: str = "SYS_CLK",
    net2: str = "DATA0",
    edge_gap_mm: float = 0.20,
    width: float = 0.20,
) -> BoardGeometry:
    b = _board()
    b.nets[net1] = NetInfo(net1, is_high_speed=True)
    b.nets[net2] = NetInfo(net2, is_high_speed="USB" in net2)
    center_sep = edge_gap_mm + width
    _trace(b, net1, (5.0, 20.0), (25.0, 20.0), width)
    _trace(b, net2, (5.0, 20.0 + center_sep), (25.0, 20.0 + center_sep), width)
    return b


def test_lay_3w_crosstalk_spacing_positive_negative_and_switches():
    # edge_gap = 0.20, width = 0.20 -> ratio = 1.0W (< 2.0W)
    bad = _board_3w(edge_gap_mm=0.20, width=0.20)
    assert not _run_and_validate(bad, "LAY_3W_CROSSTALK_SPACING")

    hits = _run_and_validate(
        bad, "LAY_3W_CROSSTALK_SPACING", overrides={"LAY_3W_CROSSTALK_SPACING": True}
    )
    assert len(hits) == 1
    assert hits[0]["measured"] == pytest.approx(1.0, abs=0.02)
    assert hits[0]["net"] == "SYS_CLK"
    assert hits[0]["evidence"]["neighbor_net"] == "DATA0"

    # {"enabled": True} and custom numeric override
    assert (
        len(
            _run_and_validate(
                bad,
                "LAY_3W_CROSSTALK_SPACING",
                overrides={"LAY_3W_CROSSTALK_SPACING": {"enabled": True}},
            )
        )
        == 1
    )
    assert (
        len(
            _run_and_validate(
                _board_3w(edge_gap_mm=0.45, width=0.20),
                "LAY_3W_CROSSTALK_SPACING",
                overrides={"LAY_3W_CROSSTALK_SPACING": 3.0},
                check_default_limit=False,
            )
        )
        == 1
    )

    # Negative: >= 2W edge gap (0.45 / 0.20 = 2.25W)
    assert not _run_and_validate(
        _board_3w(edge_gap_mm=0.45, width=0.20),
        "LAY_3W_CROSSTALK_SPACING",
        overrides={"LAY_3W_CROSSTALK_SPACING": True},
    )

    # Exclusion: same differential pair P/N
    assert not _run_and_validate(
        _board_3w(net1="USB_DP", net2="USB_DM", edge_gap_mm=0.15, width=0.20),
        "LAY_3W_CROSSTALK_SPACING",
        overrides={"LAY_3W_CROSSTALK_SPACING": True},
    )


# ---------------------------------------------------------------------------
# 8. LAY_20H_PLANE_PULLBACK (Default OFF, min 20.0 H)
# ---------------------------------------------------------------------------


def _board_20h(*, pullback_mm: float = 0.5, layers_4: bool = True) -> BoardGeometry:
    b = _board(TOP, IN1, IN2, BOT) if layers_4 else _board(TOP, BOT)
    b.nets["GND"] = NetInfo("GND", is_ground=True)
    b.nets["3V3"] = NetInfo("3V3", is_power=True)
    if layers_4:
        # Dielectric between IN1 and IN2 is 0.20 mm -> 20H = 4.0 mm
        _fill(b, "GND", (2.0, 2.0, 48.0, 48.0), layer=IN1)
        _fill(
            b,
            "3V3",
            (2.0 + pullback_mm, 2.0 + pullback_mm, 48.0 - pullback_mm, 48.0 - pullback_mm),
            layer=IN2,
        )
    else:
        _fill(b, "GND", (2.0, 2.0, 48.0, 48.0), layer=BOT)
        _fill(b, "3V3", (2.5, 2.5, 47.5, 47.5), layer=TOP)
    return b


def test_lay_20h_plane_pullback_positive_negative_and_switches():
    # pullback = 1.0 mm, H = 0.20 mm -> 5.0H (< 20H)
    bad = _board_20h(pullback_mm=1.0, layers_4=True)
    assert not _run_and_validate(bad, "LAY_20H_PLANE_PULLBACK")

    hits = _run_and_validate(
        bad, "LAY_20H_PLANE_PULLBACK", overrides={"LAY_20H_PLANE_PULLBACK": True}
    )
    assert len(hits) == 1
    assert hits[0]["measured"] == pytest.approx(5.0, abs=0.05)
    assert hits[0]["net"] == "3V3"
    assert hits[0]["evidence"]["pullback_mm"] == pytest.approx(1.0, abs=0.01)

    # {"enabled": True} and custom numeric override
    assert (
        len(
            _run_and_validate(
                bad,
                "LAY_20H_PLANE_PULLBACK",
                overrides={"LAY_20H_PLANE_PULLBACK": {"enabled": True}},
            )
        )
        == 1
    )
    assert (
        len(
            _run_and_validate(
                _board_20h(pullback_mm=4.5, layers_4=True),
                "LAY_20H_PLANE_PULLBACK",
                overrides={"LAY_20H_PLANE_PULLBACK": 25.0},
                check_default_limit=False,
            )
        )
        == 1
    )

    # Negative: >= 20H (pullback = 4.5 mm -> 22.5H)
    assert not _run_and_validate(
        _board_20h(pullback_mm=4.5, layers_4=True),
        "LAY_20H_PLANE_PULLBACK",
        overrides={"LAY_20H_PLANE_PULLBACK": True},
    )

    # Exclusion: 2-layer board
    assert not _run_and_validate(
        _board_20h(pullback_mm=0.2, layers_4=False),
        "LAY_20H_PLANE_PULLBACK",
        overrides={"LAY_20H_PLANE_PULLBACK": True},
    )


# ---------------------------------------------------------------------------
# 9. LAY_HS_PLANE_SPLIT_CROSSING (Default OFF, max 0.50 mm)
# ---------------------------------------------------------------------------


def _board_split_crossing(*, split_gap_mm: float = 2.0) -> BoardGeometry:
    b = _board(TOP, IN1, IN2, BOT)
    b.nets["GND"] = NetInfo("GND", is_ground=True)
    b.nets["SYS_CLK"] = NetInfo("SYS_CLK", is_high_speed=True)
    if split_gap_mm > 0.0:
        half = split_gap_mm / 2.0
        _fill(b, "GND", (2.0, 2.0, 20.0 - half, 48.0), layer=IN1)
        _fill(b, "GND", (20.0 + half, 2.0, 48.0, 48.0), layer=IN1)
    else:
        _fill(b, "GND", (2.0, 2.0, 48.0, 48.0), layer=IN1)
    _trace(b, "SYS_CLK", (10.0, 20.0), (30.0, 20.0), 0.2, layer=TOP)
    return b


def test_lay_hs_plane_split_crossing_positive_negative_and_switches():
    bad = _board_split_crossing(split_gap_mm=2.0)
    assert not _run_and_validate(bad, "LAY_HS_PLANE_SPLIT_CROSSING")

    hits = _run_and_validate(
        bad, "LAY_HS_PLANE_SPLIT_CROSSING", overrides={"LAY_HS_PLANE_SPLIT_CROSSING": True}
    )
    assert len(hits) == 1
    assert hits[0]["measured"] == pytest.approx(2.0, abs=0.05)
    assert hits[0]["net"] == "SYS_CLK"

    # {"enabled": True} and custom numeric override
    assert (
        len(
            _run_and_validate(
                bad,
                "LAY_HS_PLANE_SPLIT_CROSSING",
                overrides={"LAY_HS_PLANE_SPLIT_CROSSING": {"enabled": True}},
            )
        )
        == 1
    )
    assert (
        len(
            _run_and_validate(
                _board_split_crossing(split_gap_mm=0.40),
                "LAY_HS_PLANE_SPLIT_CROSSING",
                overrides={"LAY_HS_PLANE_SPLIT_CROSSING": 0.20},
                check_default_limit=False,
            )
        )
        == 1
    )

    # Negative: solid reference plane
    assert not _run_and_validate(
        _board_split_crossing(split_gap_mm=0.0),
        "LAY_HS_PLANE_SPLIT_CROSSING",
        overrides={"LAY_HS_PLANE_SPLIT_CROSSING": True},
    )


def test_plane_split_keeps_a_slot_next_to_a_via_across_short_facets():
    code = "LAY_HS_PLANE_SPLIT_CROSSING"
    b = _board_split_crossing(split_gap_mm=0.8)
    b.vias.append(Via("IO", 20, 20, 0.2, 0.45, TOP, BOT))
    b.traces.clear()
    xs = (10.0, 19.8, 20.2, 30.0)
    for a, z in zip(xs[:-1], xs[1:], strict=True):
        _trace(b, "SYS_CLK", (a, 20), (z, 20), layer=TOP)
    (hit,) = _run_and_validate(b, code, overrides={code: True})
    assert hit["measured"] == pytest.approx(0.8)


def test_plane_split_exempts_only_the_verified_escape():
    code = "LAY_HS_PLANE_SPLIT_CROSSING"
    b = _board_split_crossing(split_gap_mm=0)
    b.polygons.clear()
    _fill(b, "GND", (2, 2, 48, 48), (9.65, 19.65, 10.35, 20.35), layer=IN1)
    b.vias.append(Via("SYS_CLK", 10, 20, 0.2, 0.5, TOP, BOT))
    options = dict(overrides={code: 0.2}, check_default_limit=False)
    assert not _run_and_validate(b, code, **options)
    b.vias[0] = replace(b.vias[0], net="IO")
    (hit,) = _run_and_validate(b, code, **options)
    assert hit["measured"] == pytest.approx(0.35)


# ---------------------------------------------------------------------------
# 10. LAY_RETURN_VIA_DISTANCE (Default OFF, max 2.54 mm)
# ---------------------------------------------------------------------------


def _board_return_via(*, gnd_via_dx: float | None = 5.0) -> BoardGeometry:
    b = _board(TOP, IN1, IN2, BOT)
    b.nets["GND"] = NetInfo("GND", is_ground=True)
    b.nets["SPI_CLK"] = NetInfo("SPI_CLK", is_high_speed=True)
    b.vias.append(Via("SPI_CLK", 20.0, 20.0, 0.2, 0.45, TOP, BOT))
    if gnd_via_dx is not None:
        b.vias.append(Via("GND", 20.0 + gnd_via_dx, 20.0, 0.2, 0.45, TOP, BOT))
    return b


def test_lay_return_via_distance_positive_negative_and_switches():
    bad = _board_return_via(gnd_via_dx=5.0)
    assert not _run_and_validate(bad, "LAY_RETURN_VIA_DISTANCE")

    hits = _run_and_validate(
        bad, "LAY_RETURN_VIA_DISTANCE", overrides={"LAY_RETURN_VIA_DISTANCE": True}
    )
    assert len(hits) == 1
    assert hits[0]["measured"] == pytest.approx(5.0, abs=1e-3)
    assert hits[0]["evidence"]["missing_gnd_via"] is False

    # Positive: missing GND via entirely
    hits_missing = _run_and_validate(
        _board_return_via(gnd_via_dx=None),
        "LAY_RETURN_VIA_DISTANCE",
        overrides={"LAY_RETURN_VIA_DISTANCE": True},
    )
    assert len(hits_missing) == 1
    assert hits_missing[0]["evidence"]["missing_gnd_via"] is True
    assert hits_missing[0]["measured"] > 2.54

    # {"enabled": True} and custom numeric override
    assert (
        len(
            _run_and_validate(
                bad,
                "LAY_RETURN_VIA_DISTANCE",
                overrides={"LAY_RETURN_VIA_DISTANCE": {"enabled": True}},
            )
        )
        == 1
    )
    assert (
        len(
            _run_and_validate(
                _board_return_via(gnd_via_dx=1.5),
                "LAY_RETURN_VIA_DISTANCE",
                overrides={"LAY_RETURN_VIA_DISTANCE": 1.0},
                check_default_limit=False,
            )
        )
        == 1
    )

    # Negative: nearby GND return via (1.0 mm <= 2.54 mm)
    assert not _run_and_validate(
        _board_return_via(gnd_via_dx=1.0),
        "LAY_RETURN_VIA_DISTANCE",
        overrides={"LAY_RETURN_VIA_DISTANCE": True},
    )


# ---------------------------------------------------------------------------
# 11. LAY_HS_STUB_LENGTH (Default OFF, max 2.00 mm)
# ---------------------------------------------------------------------------


def _board_hs_stub(
    *,
    stub_len_mm: float = 4.0,
    terminate_with_ic: bool = False,
    terminate_with_tp: bool = False,
) -> BoardGeometry:
    b = _board()
    b.nets["SYS_CLK"] = NetInfo("SYS_CLK", is_high_speed=True)
    _part(b, "U1", "MCU", [("SYS_CLK", "CLK", 10.0, 20.0), ("GND", "GND", 10.0, 22.0)])
    _part(b, "U2", "FPGA", [("SYS_CLK", "CLK", 30.0, 20.0), ("GND", "GND", 30.0, 22.0)])
    # Main trunk from (10,20) to (30,20) with T-branch at (20,20)
    _trace(b, "SYS_CLK", (10.0, 20.0), (30.0, 20.0), 0.2)
    _trace(b, "SYS_CLK", (20.0, 20.0), (20.0, 20.0 + stub_len_mm), 0.2)
    if terminate_with_ic:
        _part(
            b,
            "U3",
            "ADC",
            [
                ("SYS_CLK", "CLK", 20.0, 20.0 + stub_len_mm),
                ("GND", "GND", 22.0, 20.0 + stub_len_mm),
            ],
        )
    elif terminate_with_tp:
        _part(b, "TP1", "TestPoint", [("SYS_CLK", "1", 20.0, 20.0 + stub_len_mm)])
    return b


def test_lay_hs_stub_length_positive_negative_and_switches():
    bad = _board_hs_stub(stub_len_mm=4.0)
    assert not _run_and_validate(bad, "LAY_HS_STUB_LENGTH")

    hits = _run_and_validate(bad, "LAY_HS_STUB_LENGTH", overrides={"LAY_HS_STUB_LENGTH": True})
    assert len(hits) == 1
    assert hits[0]["measured"] == pytest.approx(4.0, abs=0.02)
    assert hits[0]["evidence"]["is_testpoint"] is False

    # Testpoint stub also triggers and marks is_testpoint=True
    tp_hits = _run_and_validate(
        _board_hs_stub(stub_len_mm=3.5, terminate_with_tp=True),
        "LAY_HS_STUB_LENGTH",
        overrides={"LAY_HS_STUB_LENGTH": True},
    )
    assert len(tp_hits) == 1
    assert tp_hits[0]["measured"] == pytest.approx(3.5, abs=0.02)
    assert tp_hits[0]["evidence"]["is_testpoint"] is True

    # {"enabled": True} and custom numeric override
    assert (
        len(
            _run_and_validate(
                bad,
                "LAY_HS_STUB_LENGTH",
                overrides={"LAY_HS_STUB_LENGTH": {"enabled": True}},
            )
        )
        == 1
    )
    assert (
        len(
            _run_and_validate(
                _board_hs_stub(stub_len_mm=1.2),
                "LAY_HS_STUB_LENGTH",
                overrides={"LAY_HS_STUB_LENGTH": 1.0},
                check_default_limit=False,
            )
        )
        == 1
    )

    # Negative: short stub (1.0 mm <= 2.00 mm) & branch terminated at a real IC pin
    assert not _run_and_validate(
        _board_hs_stub(stub_len_mm=1.0),
        "LAY_HS_STUB_LENGTH",
        overrides={"LAY_HS_STUB_LENGTH": True},
    )
    assert not _run_and_validate(
        _board_hs_stub(stub_len_mm=4.0, terminate_with_ic=True),
        "LAY_HS_STUB_LENGTH",
        overrides={"LAY_HS_STUB_LENGTH": True},
    )


# ---------------------------------------------------------------------------
# 12. LAY_DIFF_INTRA_SKEW (Default OFF, max 0.13 mm)
# ---------------------------------------------------------------------------


def _board_diff_skew(*, skew_mm: float = 0.80, explicit_net_class: bool = False) -> BoardGeometry:
    b = _board()
    pos_net, neg_net = (
        ("ETH_TX_P", "ETH_TX_N") if not explicit_net_class else ("LANE_A_P", "LANE_A_N")
    )
    b.nets[pos_net] = NetInfo(pos_net)
    b.nets[neg_net] = NetInfo(neg_net)
    if explicit_net_class:
        b.net_classes.append(
            NetClassSpec("diff100", target_zdiff_ohm=100.0, nets=(pos_net, neg_net))
        )
    _trace(b, pos_net, (5.0, 20.0), (25.0 + skew_mm, 20.0), 0.2)
    _trace(b, neg_net, (5.0, 20.4), (25.0, 20.4), 0.2)
    return b


def test_lay_diff_intra_skew_positive_negative_and_switches():
    bad = _board_diff_skew(skew_mm=0.80)
    assert not _run_and_validate(bad, "LAY_DIFF_INTRA_SKEW")

    hits = _run_and_validate(bad, "LAY_DIFF_INTRA_SKEW", overrides={"LAY_DIFF_INTRA_SKEW": True})
    assert len(hits) == 1
    assert hits[0]["measured"] == pytest.approx(0.80, abs=1e-3)
    assert hits[0]["evidence"]["pos_net"] == "ETH_TX_P"
    assert hits[0]["evidence"]["neg_net"] == "ETH_TX_N"

    # {"enabled": True} and custom numeric override
    assert (
        len(
            _run_and_validate(
                bad,
                "LAY_DIFF_INTRA_SKEW",
                overrides={"LAY_DIFF_INTRA_SKEW": {"enabled": True}},
            )
        )
        == 1
    )
    assert (
        len(
            _run_and_validate(
                _board_diff_skew(skew_mm=0.10),
                "LAY_DIFF_INTRA_SKEW",
                overrides={"LAY_DIFF_INTRA_SKEW": 0.05},
                check_default_limit=False,
            )
        )
        == 1
    )

    # Negative: matched pair (0.05 mm <= 0.13 mm)
    assert not _run_and_validate(
        _board_diff_skew(skew_mm=0.05),
        "LAY_DIFF_INTRA_SKEW",
        overrides={"LAY_DIFF_INTRA_SKEW": True},
    )

    # Explicit differential net class also detected
    hits_nc = _run_and_validate(
        _board_diff_skew(skew_mm=0.50, explicit_net_class=True),
        "LAY_DIFF_INTRA_SKEW",
        overrides={"LAY_DIFF_INTRA_SKEW": True},
    )
    assert len(hits_nc) == 1
    assert hits_nc[0]["measured"] == pytest.approx(0.50, abs=1e-3)
