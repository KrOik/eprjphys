"""Unit tests for offline power converter catalog, voltage decoding, load switches, and priors."""

from __future__ import annotations

import pytest

from eprjphys.core.intent import draft_power_intent_from_board
from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer, TraceSegment
from eprjphys.core.pinout import PinRecord, ProjectPinNetlist
from eprjphys.core.power_components import (
    _CHIPS,
    converter_defaults,
    identify_converter,
    is_power_switch_part,
    output_voltage,
    parse_fixed_ldo_voltage,
    parse_isolated_module_voltages,
    voltage,
)
from eprjphys.core.power_draft import _load, _source, infer_power
from eprjphys.core.topology_parts import Part, fuse_parts


def _make_part(
    ref: str,
    value: str,
    pins: list[tuple[str, str]],
    *,
    kind: str = "power_converter",
    model: str = "",
    device: dict | None = None,
) -> Part:
    return Part(
        ref=ref,
        kind=kind,
        value=value,
        model=model or value,
        footprint="SOT-23-5",
        symbol=value,
        placement=None,
        pins=tuple(
            PinRecord(
                designator=ref,
                pin_number=str(i),
                pin_name=name,
                net=net,
                electrical_type="passive",
            )
            for i, (name, net) in enumerate(pins, 1)
        ),
        device=device or {},
    )


@pytest.mark.parametrize(
    ("chip", "expected_vfb", "expected_fsw", "expected_topo"),
    [
        ("TPS82130", 0.8, 2.0e6, "buck"),
        ("MP8759", 0.6, 700e3, "buck"),
        ("SC8701", 1.22, None, "buck_boost"),
        ("RY8310", 0.8, 1.4e6, "buck"),
        ("SY8088", 0.6, 1.5e6, "buck"),
        ("SY8089", 0.6, 1.0e6, "buck"),
        ("TPS54302", 0.596, 400e3, "buck"),
        ("TPS563201", 0.768, 580e3, "buck"),
        ("XL4015", 1.25, 180e3, "buck"),
        ("ETA3410", 0.6, 3.0e6, "buck"),
        ("JW5068", 0.6, 500e3, "buck"),
        ("SGM61230", 0.603, 410e3, "buck"),
        ("ME3116", 0.8, 550e3, "buck"),
        ("SM8103", 0.6, 500e3, "buck"),
        ("TMI3112H", 0.6, 2.3e6, "buck"),
        ("TLV62569", 0.6, 1.5e6, "buck"),
    ],
)
def test_chip_catalog_specs(chip, expected_vfb, expected_fsw, expected_topo):
    assert _CHIPS[chip] == (expected_vfb, expected_fsw, expected_topo)
    part = _make_part("U1", f"{chip}A", [("VIN", "12V"), ("GND", "GND")])
    _, freq = converter_defaults(part)
    assert freq == (expected_fsw or 500e3)


@pytest.mark.parametrize(
    ("desc", "expected_v"),
    [
        ("TP5108E23E-18", 1.8),
        ("TP5108E23E-28", 2.8),
        ("TPRT9013-12GB", 1.2),
        ("RT9013-33GB", 3.3),
        ("ME6211C33", 3.3),
        ("ME6211C28M5G-N", 2.8),
        ("ME6212C18M5G", 1.8),
        ("LP5907QMFX-3.3", 3.3),
        ("LP5907QMFX-3.3Q1", 3.3),
        ("XC6210B332MR", 3.3),
        ("SGM2019-3.3YN5G/TR", 3.3),
        ("SGM2036-1.8YN5G", 1.8),
        ("TLV75712PDBVR", 1.2),
        ("TLV75718PDBVR", 1.8),
        ("TLV75728PDBVR", 2.8),
        ("HE9073A33", 3.3),
        ("BL9198-33BAPRN", 3.3),
        ("AMS1117-3.3", 3.3),
        ("LM7805", 5.0),
    ],
)
def test_parse_fixed_ldo_voltage(desc, expected_v):
    assert parse_fixed_ldo_voltage(desc) == pytest.approx(expected_v)


@pytest.mark.parametrize(
    ("desc", "expected"),
    [
        ("B0505S-1WR3", (5.0, 5.0)),
        ("F0505S-1WR3", (5.0, 5.0)),
        ("F2403S-1WR3", (24.0, 3.3)),
        ("B1205S-2W", (12.0, 5.0)),
        ("B2412S", (24.0, 12.0)),
        ("AMS1117-3.3", None),
    ],
)
def test_parse_isolated_module_voltages(desc, expected):
    assert parse_isolated_module_voltages(desc) == expected


def test_voltage_field_rejects_adjustable_ranges():
    adj_part = _make_part(
        "U5",
        "MP8759GD-Z",
        [("VIN", "VDD_12V"), ("GND", "GND")],
        device={"output_voltage": "600mV~5.5V"},
    )
    assert voltage(adj_part, "output_voltage") is None

    adj_mod = _make_part(
        "U3",
        "TPS82130SILR",
        [("VIN", "+12V"), ("GND", "GND")],
        device={"output_voltage": "0.9V~6V"},
    )
    assert voltage(adj_mod, "output_voltage") is None

    fixed = _make_part(
        "U4",
        "LP5907QMFX-3.3Q1",
        [("VIN", "5V"), ("GND", "GND")],
        device={"output_voltage": "3.3V"},
    )
    assert voltage(fixed, "output_voltage") == pytest.approx(3.3)


def test_tps82130_integrated_buck_module_and_ams1117_tab_pins():
    # TPS82130 has an integrated inductor (no external SW pin) and adjustable output range field.
    u3 = _make_part(
        "U3",
        "TPS82130SILR",
        [("VIN", "+12V"), ("VOUT", "+1.8V"), ("FB", "FB_1V8"), ("GND", "GND")],
        device={"output_voltage": "0.9V~6V"},
    )
    r_top = _make_part("R1", "12k5", [("1", "+1.8V"), ("2", "FB_1V8")], kind="resistor")
    r_bot = _make_part("R2", "10k", [("1", "FB_1V8"), ("2", "GND")], kind="resistor")
    attached = {
        "+12V": [u3],
        "+1.8V": [u3, r_top],
        "FB_1V8": [u3, r_top, r_bot],
        "GND": [u3, r_bot],
    }
    stage = identify_converter(u3, attached, {"GND"})
    assert stage is not None
    assert stage.kind == "buck"
    vout, conf, note = output_voltage(u3, stage, attached)
    assert vout == pytest.approx(1.8)
    assert conf == "high"
    assert "TPS82130" in note

    # AMS1117-3.3 with ADJ(GND) and VOUT(TAB) pin names.
    u9 = _make_part(
        "U9",
        "AMS1117-3.3",
        [("ADJ(GND)", "GND"), ("VOUT(TAB)", "V3.3"), ("VIN", "5V")],
    )
    stage9 = identify_converter(u9, {"GND": [u9], "V3.3": [u9], "5V": [u9]}, {"GND"})
    assert stage9 is not None
    assert stage9.kind == "ldo"
    assert stage9.src == "5V" and stage9.dst == "V3.3"
    v9, conf9, _ = output_voltage(u9, stage9, {"GND": [u9], "V3.3": [u9], "5V": [u9]})
    assert v9 == pytest.approx(3.3)
    assert conf9 == "medium"


@pytest.mark.parametrize(
    "part_name",
    ["MT9700-N", "SY6280AAC", "LPW5209AB5F", "TPS2553DBVR", "SGM2551A", "SGM2590D", "LM66100DCKR"],
)
def test_power_switch_identified_not_ldo(part_name):
    sw = _make_part(
        "U10",
        part_name,
        [("VIN", "VCC5V0_SYS"), ("VOUT", "USB_VBUS0"), ("GND", "GND"), ("EN", "EN_USB")],
    )
    assert is_power_switch_part(sw)
    attached = {"VCC5V0_SYS": [sw], "USB_VBUS0": [sw], "GND": [sw], "EN_USB": [sw]}
    stage = identify_converter(sw, attached, {"GND"})
    assert stage is not None
    assert stage.kind == "power_switch"
    assert stage.src == "VCC5V0_SYS" and stage.dst == "USB_VBUS0"


def test_isolated_module_f2403s_voltage_derivation():
    iso = _make_part(
        "U3",
        "F2403S-1WR3",
        [("+VIN", "24V_IN"), ("-VIN", "GND"), ("+VO", "ISO_RAIL"), ("-VO", "GND_ISO")],
    )
    attached = {"24V_IN": [iso], "GND": [iso], "ISO_RAIL": [iso], "GND_ISO": [iso]}
    stage = identify_converter(iso, attached, {"GND", "GND_ISO"})
    assert stage is not None
    assert stage.kind == "isolated"
    vout, conf, why = output_voltage(iso, stage, attached)
    assert vout == pytest.approx(3.3)
    assert conf == "medium"
    assert "24V -> 3.3V" in why


def test_power_switch_and_external_source_end_to_end():
    """USB -> MT9700 power switch -> USB_VBUS -> ESP32; generic wafer header ignored."""
    board = BoardGeometry("pwr_sw", stackup=[StackupLayer("Top", 0, "copper", 35e-6)])
    rows = {"+5V": 0, "USB_VBUS": 1, "SIG_W": 2, "GND": 3}

    def add(ref, x, value, contacts, **attrs):
        pins = {str(i): name for i, (_, name) in enumerate(contacts, 1)}
        board.components.append(
            Component(ref, ref, "Top", x, 1, value=value, attributes=attrs, pin_functions=pins)
        )
        for i, (net, _) in enumerate(contacts, 1):
            board.pads.append(Pad(ref, str(i), net, "Top", x, rows[net], 0.45, 0.45))

    add("USB1", 1, "Type-C", [("+5V", "VBUS"), ("GND", "GND")])
    add("U1", 3, "MT9700-N", [("+5V", "VIN"), ("USB_VBUS", "VOUT"), ("GND", "GND")])
    add("U2", 5, "ESP32-S3", [("USB_VBUS", "VDD"), ("GND", "GND")])
    # Generic 2-pin header on a non-power net should NOT be promoted to an external source.
    add("J2", 7, "WAFER-GH1.25-2P", [("SIG_W", "1"), ("GND", "2")])
    for net, y in rows.items():
        board.traces.append(TraceSegment(net, "Top", (0, y), (10, y), 0.4))

    fused = fuse_parts(ProjectPinNetlist(project_name="pwr_sw", source_kind="test"), board)
    draft = infer_power(board, fused)
    # External source has explicit kind="source"; J2 is excluded.
    assert [(r["refdes"], r["kind"], r["output_net"]) for r in draft.regulators] == [
        ("USB1", "source", "+5V")
    ]
    # MT9700 is modeled as a pass-through series_link with Vout = Vin = 5.0V.
    assert [lnk["refdes"] for lnk in draft.series_links] == ["U1"]
    assert draft.series_links[0]["resistance_ohm"] == pytest.approx(0.08)
    rails = {r["net"]: r["nominal_voltage_v"] for r in draft.rails}
    assert rails["+5V"] == pytest.approx(5.0)
    assert rails["USB_VBUS"] == pytest.approx(5.0)
    # ESP32 load uses Wi-Fi/BLE RF prior (0.12 A), folded upstream through U1 onto +5V.
    assert draft.loads[0]["current_a"] == pytest.approx(0.12)
    assert draft.analysis["inference"]["load_flow_a"]["+5V"]["U1"] == pytest.approx(0.12)
    # Full intent schema validation passes cleanly.
    intent = draft_power_intent_from_board(board)
    assert intent.regulators[0].kind == "source"
    assert intent.series_links[0].refdes == "U1"


@pytest.mark.parametrize(
    ("value", "net", "kind", "expected_a", "expected_conf", "expected_tag"),
    [
        ("RK3588", "VDD_CPU_BIG0", "mcu_soc", 0.5, "low", "SoC/AP core prior"),
        ("XC7Z030", "VCCAUX_1V8", "mcu_soc", 0.35, "low", "SoC/FPGA logic prior"),
        ("MT53E1G32D2FW-LPDDR4", "VDD2_DDR", "transceiver_ic", 0.25, "low", "DDR memory prior"),
        ("ESP32-S3-WROOM", "3V3", "mcu_soc", 0.12, "low", "Wi-Fi/BLE RF prior"),
        ("CH592F", "3V3", "mcu_soc", 0.12, "low", "Wi-Fi/BLE RF prior"),
        ("RTL8211F", "3V3_PHY", "transceiver_ic", 0.135, "high", "RTL8211F"),
        ("ES8388", "AUD_3V3", "transceiver_ic", 0.06, "low", "audio codec/amp prior"),
        ("STM32F407VGT6", "3V3", "mcu_soc", 0.059, "high", "STM32F407"),
        ("CH340C", "3V3", "transceiver_ic", 0.012, "high", "CH340"),
        ("W25Q128JV", "3V3", "transceiver_ic", 0.015, "high", "W25Q"),
        ("INA226AIDGSR", "3V3", "transceiver_ic", 0.005, "low", "logic/analog/sensor prior"),
        ("GS8558-SR", "3V3", "transceiver_ic", 0.005, "low", "logic/analog/sensor prior"),
    ],
)
def test_refined_load_current_priors(
    value, net, kind, expected_a, expected_conf, expected_tag
):
    part = _make_part("U1", value, [("VDD", net), ("GND", "GND")], kind=kind)
    row, conf, note = _load(part, net, "GND", 1)
    assert row["current_a"] == pytest.approx(expected_a)
    assert conf == expected_conf
    assert expected_tag in note
    if expected_conf == "low":
        assert "power-intent.yaml" in note


def test_generic_header_without_power_attrs_not_promoted():
    header = _make_part(
        "U5",
        "WAFER-GH1.25-5PWB",
        [("1", "W"), ("2", "GND")],
        kind="connector",
    )
    assert _source(header, "W", entry=True) is None
