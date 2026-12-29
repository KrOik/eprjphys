"""Unit tests for offline topology part-role, category, JS block sync, and layout pitfall rules."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from eprjphys.core.pinout import PinRecord
from eprjphys.core.topology_parts import (
    Part,
    _role,
    designator_prefix,
    device_category,
    is_mechanical_part,
)
from eprjphys.solvers.layout_pitfalls import _ESD_PART_RE, _POWER_PROTECT_RE

ROOT = Path(__file__).resolve().parents[1]


def _pins(ref: str, count: int, names: tuple[str, ...] = ()) -> tuple[PinRecord, ...]:
    return tuple(
        PinRecord(
            ref,
            str(i + 1),
            net=f"N{i + 1}",
            pin_name=names[i] if i < len(names) else f"P{i + 1}",
        )
        for i in range(count)
    )


def _part(
    ref: str,
    pin_count: int,
    model: str = "",
    footprint: str = "",
    *,
    symbol: str = "",
    value: str = "",
    pin_names: tuple[str, ...] = (),
    device: dict[str, str] | None = None,
) -> Part:
    pins = _pins(ref, pin_count, pin_names)
    desc = f"{symbol} {value} {model} {footprint}".upper()
    kind = _role(ref, pins, desc)
    return Part(
        ref=ref,
        kind=kind,
        pins=pins,
        symbol=symbol or model,
        value=value or model,
        footprint=footprint,
        placement=None,
        model=model,
        device=device or {},
    )


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("C?", "C"),
        ("R?", "R"),
        ("X?", "X"),
        ("BL12", "BL"),
        ("NTC1", "NTC"),
        ("CARD1", "CARD"),
        ("IPSLCD1", "IPSLCD"),
        ("BUZZER4", "BUZZER"),
    ],
)
def test_designator_prefix_normalizes_unnumbered_refs(ref: str, expected: str) -> None:
    assert designator_prefix(ref) == expected


@pytest.mark.parametrize(
    ("ref", "pins", "model", "footprint", "expected_kind"),
    [
        ("C?", 2, "FCC0402B104K500AT", "C0402", "capacitor"),
        ("R?", 2, "FRC0402F1002TS", "R0402", "resistor"),
        ("X?", 4, "TXM40M0004252HBCEO00T", "", "clock_source"),
        ("BL1", 2, "BLM18AG601SN1D", "L0603", "inductor_bead"),
        ("NTC1", 2, "NCP18XH103F03RB", "R0603_S", "resistor"),
        ("RT1", 2, "MF52-103", "R0603", "resistor"),
        ("CX1", 2, "0201CG120J500NT", "C0201_2", "capacitor"),
        ("FH1", 2, "01550900M", "FUSE-SMD_L9.8-W5.0", "fuse"),
        ("E1", 2, "0402ESDA-05N", "D0402-BI", "diode_esd"),
        ("E2", 2, "GENERIC_PART", "SOT-23", "passive_hub"),
    ],
)
def test_unnumbered_and_expanded_passives(
    ref: str, pins: int, model: str, footprint: str, expected_kind: str
) -> None:
    part = _part(ref, pins, model, footprint)
    assert part.kind == expected_kind


@pytest.mark.parametrize(
    ("ref", "pins", "model", "footprint"),
    [
        ("U36", 4, "铜柱M3*5+6", ""),
        ("U1", 2, "散热器 38*38mm", "38*38mm 散热器"),
        ("PAD", 4, "", ""),
        ("FID1", 2, "FIDUCIAL", "FID-1MM"),
        ("MH1", 2, "MOUNT_HOLE_M3", "HOLE-3.2MM"),
        ("U99", 4, "STANDOFF_M3*6", "MOUNTING_HOLE"),
    ],
)
def test_mechanical_parts_never_become_transceiver_ic(
    ref: str, pins: int, model: str, footprint: str
) -> None:
    part = _part(ref, pins, model, footprint)
    assert part.kind == "mechanical"
    assert is_mechanical_part(ref, f"{model} {footprint}".upper())


@pytest.mark.parametrize(
    ("ref", "pins", "model", "footprint", "expected_kind"),
    [
        ("U8", 2, "FTC252012SR24MBCA", "IND-SMD_L2.5-W2.0", "inductor_bead"),
        ("U56", 2, "BLM18KG101TN1D", "L0603", "inductor_bead"),
        ("U113", 2, "HG1H107M0808PC", "CAP-TH_BD8.0-P3.50", "capacitor"),
        ("SFP1", 4, "XL-1615UBUGC", "LED-SMD_4P-L1.6-W1.5", "active_discrete"),
        ("U16", 4, "WS2812B-V5", "LED-SMD_4P-L5.0-W5.0", "active_discrete"),
        ("NC1", 2, "0402WGF1002TCE", "R0402", "resistor"),
        ("U119", 5, "WS-001", "SW-SMD_WS-001", "active_discrete"),
        ("MIC1", 4, "ZTS6216", "MIC-SMD_4P-L2.8-W1.9", "active_discrete"),
        ("CARD1", 13, "TF PUSH", "TF-SMD_TF-PUSH", "connector"),
        # 3-terminal feedthrough EMI filter capacitor (e.g. Murata NFM31KC104R1H3L) with >4 pads.
        ("U4", 7, "NFM31KC104R1H3L", "R0402", "capacitor"),
        # Multi-pin IC with bogus R0402 footprint must NOT be downgraded to resistor.
        ("U2", 33, "TPS82130SILR", "R0402", "power_converter"),
    ],
)
def test_footprint_feature_guard_before_four_pin_ic_fallback(
    ref: str, pins: int, model: str, footprint: str, expected_kind: str
) -> None:
    part = _part(ref, pins, model, footprint)
    assert part.kind == expected_kind


@pytest.mark.parametrize(
    ("ref", "pins", "model", "footprint", "expected_kind", "expected_cat"),
    [
        ("CARD1", 13, "TF PUSH", "TF-SMD_TF-PUSH", "connector", "TF 卡座"),
        ("AUDIO1", 7, "PJ-393", "AUDIO-SMD_PJ-393", "connector", "音频接口"),
        ("JK4", 3, "DC-005-A200", "DC-IN-TH_DC-005-A200", "connector", "电源接口"),
        ("RF1", 4, "KH-BNC75-3511", "", "connector", "射频接口"),
        ("RF2", 3, "BWIPX-1-001E", "IPEX-SMD_BWIPX-1-001E", "connector", "射频接口"),
        ("CN9", 8, "WAFER-GH1.25-6PWB", "", "connector", "接插件"),
        ("IPSLCD1", 13, "插接式_TFT_1.14", "", "connector", "显示屏接口"),
        ("OLED1", 4, "HS96L03W2C03", "0.96OLED_4P", "connector", "显示屏接口"),
        ("ANT1", 2, "ANT3216LL00R2400A", "", "connector", "天线"),
        ("M2", 6, "FDC3612", "SOT-23-6", "active_discrete", "MOSFET"),
        ("Q5", 5, "AGM6014A", "TDSON-8", "active_discrete", "MOSFET"),
        ("Q1", 3, "MMBT3904", "SOT-23-3", "active_discrete", "三极管"),
        ("MIC1", 4, "ZTS6216", "MIC-SMD_4P", "active_discrete", "麦克风"),
        ("BUZZER4", 3, "MLT-5020", "BUZ-SMD", "active_discrete", "蜂鸣器"),
    ],
)
def test_connectors_and_discretes_roles_and_categories(
    ref: str,
    pins: int,
    model: str,
    footprint: str,
    expected_kind: str,
    expected_cat: str,
) -> None:
    part = _part(ref, pins, model, footprint)
    assert part.kind == expected_kind
    cat, src = device_category(part)
    assert cat == expected_cat
    assert src != "role"


@pytest.mark.parametrize(
    ("model", "pins", "expected_cat"),
    [
        ("MT9700-N", 5, "限流开关"),
        ("SY6280AAC", 5, "限流开关"),
        ("LPW5209AB5F", 5, "限流开关"),
        ("TPS2553DBVR", 6, "限流开关"),
        ("SGM2554A", 5, "限流开关"),
        ("TP5108E23E-18", 5, "LDO 稳压器"),
        ("TPRT9013-12GB", 5, "LDO 稳压器"),
        ("LP5907QMFX-3.3Q1", 5, "LDO 稳压器"),
        ("XC6210B332MR", 5, "LDO 稳压器"),
        ("TPS82130SILR", 8, "降压转换器"),
        ("MP8759GD", 12, "降压转换器"),
        ("SC8701QDER", 32, "升降压转换器"),
        ("F0505S-1WR3", 4, "隔离电源"),
        ("F2403S-1WR3", 4, "隔离电源"),
        ("INA226AIDGSR", 10, "电流检测"),
        ("INA219AIDCNR", 8, "电流检测"),
        ("74LVC1G125GW", 5, "逻辑门 / 缓冲器"),
        ("SN74AVC4T245RSVR", 16, "电平转换"),
        ("FUSB302BMPX", 14, "USB PD 控制器"),
        ("CH224K", 10, "USB PD 控制器"),
        ("ES8388", 28, "音频编解码"),
        ("WM8978", 32, "音频编解码"),
        ("HT6872", 8, "音频功放"),
        ("NS4150B", 8, "音频功放"),
        ("PAM8403", 16, "音频功放"),
        ("EG3112", 8, "半桥驱动"),
        ("IR2104S", 8, "半桥驱动"),
        ("GS8558-SR", 8, "运算放大器"),
        ("AGM6014A", 5, "MOSFET"),
        ("SHT40-AD1B-R2", 4, "传感器"),
        ("MPU6050", 24, "传感器"),
        ("BMP280", 8, "传感器"),
    ],
)
def test_expanded_ic_function_categories(model: str, pins: int, expected_cat: str) -> None:
    part = _part("U1", pins, model)
    cat, src = device_category(part)
    assert cat == expected_cat
    assert src != "role"


@pytest.mark.parametrize(
    "text",
    ["0402ESDA-05N", "ESD5Z3.3T1G", "ESD9B5.0ST5G", "SRV05-4", "SM712-02HTG", "PSUR1610DNV07"],
)
def test_layout_pitfalls_esd_regex(text: str) -> None:
    assert _ESD_PART_RE.search(text) is not None


@pytest.mark.parametrize(
    "text",
    ["LPW5209AB5F", "MT9700-N", "SY6280AAC", "SGM2554A", "SGM2590D", "LM66200DRLR", "AGM6014A"],
)
def test_layout_pitfalls_power_protect_regex(text: str) -> None:
    assert _POWER_PROTECT_RE.search(text) is not None


@pytest.mark.node
def test_topology_blocks_js_category_mapping() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for JS topology_blocks checks")
    js_path = ROOT / "jlc-extension/iframe/src/js/topology_blocks.js"
    checks = r"""
const assert = require('node:assert/strict');
assert.equal(topologyType({kind: 'power_switch', category_zh: '限流开关'}), 'supply');
assert.equal(topologyType({kind: 'transceiver_ic', category_zh: '负载开关'}), 'supply');
assert.equal(topologyType({kind: 'transceiver_ic', category_zh: '隔离电源'}), 'supply');
assert.equal(topologyType({kind: 'transceiver_ic', category_zh: 'USB PD 控制器'}), 'link');
assert.equal(topologyType({kind: 'transceiver_ic', category_zh: '音频编解码'}), 'link');
assert.equal(topologyType({kind: 'transceiver_ic', category_zh: '音频功放'}), 'discrete');
assert.equal(topologyType({kind: 'transceiver_ic', category_zh: '半桥驱动'}), 'discrete');
assert.equal(topologyType({kind: 'transceiver_ic', category_zh: '传感器'}), 'discrete');
assert.equal(topologyType({kind: 'transceiver_ic', category_zh: 'eMMC 存储器'}), 'storage');
assert.equal(topologyType({kind: 'transceiver_ic', category_zh: '实时时钟'}), 'clock');
"""
    subprocess.run(
        [node, "-"],
        input=js_path.read_text(encoding="utf-8") + "\n" + checks,
        encoding="utf-8",
        check=True,
    )
