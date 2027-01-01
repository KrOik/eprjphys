"""Tests for Stage 2B Power Tree & PI Secondary Panel backend smart auto-fill."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

import pytest

from eprjphys.core.intent import (
    draft_power_intent_from_board,
    dumps_power_intent_yaml,
    load_power_intent,
    power_intent_from_dict,
)
from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer, TraceSegment
from eprjphys.core.pinout import PinRecord
from eprjphys.core.power_components import (
    ground_nets,
    identify_converter,
    is_power_switch_part,
    output_voltage,
    parse_fixed_ldo_voltage,
    series_model,
    series_model_with_provenance,
)
from eprjphys.core.power_draft import infer_power
from eprjphys.core.topology_parts import Part
from eprjphys.solvers.integrity import analyze, autofill_preview
from eprjphys.solvers.pdn_ic_target import evaluate_pdn_targets
from eprjphys.solvers.switcher_noise import (
    Switcher,
    classify_victim_receiver,
    estimate_catch_diode_qrr_nc,
    spectrum,
    suggest_victim_receivers,
)


def _part(
    ref: str,
    kind: str,
    value: str,
    pins: list[tuple[str, str, str]],
    *,
    model: str = "",
    footprint: str = "",
    device: dict | None = None,
) -> Part:
    return Part(
        ref=ref,
        kind=kind,
        value=value,
        model=model or value,
        footprint=footprint,
        symbol=value,
        device=dict(device or {}),
        pins=tuple(
            PinRecord(designator=ref, pin_number=num, pin_name=name, net=net)
            for num, name, net in pins
        ),
        placement=None,
    )


def _attach(parts: dict[str, Part]) -> dict[str, list[Part]]:
    attached: dict[str, list[Part]] = defaultdict(list)
    for part in parts.values():
        for net in {p.net for p in part.pins if p.net}:
            attached[net].append(part)
    return attached


def test_converter_classification_guards_and_new_families():
    # Anti-misclassification guards: G4812S (PoE magnetics) & MP1907 (gate driver) are excluded.
    g4812 = _part(
        "T1",
        "power_converter",
        "G4812S",
        [("1", "IN", "VIN"), ("2", "OUT", "VOUT"), ("3", "GND", "GND")],
    )
    mp1907 = _part(
        "U10",
        "power_converter",
        "MP1907GQ-Z",
        [("1", "VIN", "12V"), ("2", "SW", "PH1"), ("3", "GND", "GND")],
    )
    parts = {"T1": g4812, "U10": mp1907}
    gnds = {"GND"}
    assert identify_converter(g4812, _attach(parts), gnds) is None
    assert identify_converter(mp1907, _attach(parts), gnds) is None

    # MP20051, HE9073, 662K (XC6206), CJ7912, LM337 are LDOs (not bucks or MOSFETs).
    mp20051 = _part(
        "U1",
        "power_converter",
        "MP20051DQ-LF-Z",
        [("1", "IN", "+5V"), ("2", "OUT", "+3.3V"), ("3", "GND", "GND")],
    )
    xc6206 = _part(
        "Q1",
        "active_discrete",
        "662K",
        [("1", "GND", "GND"), ("2", "VOUT", "3V3"), ("3", "VIN", "5V")],
    )
    cj7912 = _part(
        "U2",
        "power_converter",
        "CJ7912",
        [("1", "GND", "GND"), ("2", "VIN", "-15V"), ("3", "OUT", "-12V")],
    )
    lm337 = _part(
        "U3",
        "power_converter",
        "LM337IMPX/NOPB",
        [("1", "ADJ", "FB_NEG"), ("2", "IN", "-6V5"), ("3", "OUT", "-5V")],
    )
    r_top = _part("R1", "resistor", "120", [("1", "1", "-5V"), ("2", "2", "FB_NEG")])
    r_bot = _part("R2", "resistor", "360", [("1", "1", "FB_NEG"), ("2", "2", "GND")])
    ldo_parts = {p.ref: p for p in (mp20051, xc6206, cj7912, lm337, r_top, r_bot)}
    att = _attach(ldo_parts)
    assert identify_converter(mp20051, att, gnds).kind == "ldo"
    assert identify_converter(xc6206, att, gnds).kind == "ldo"
    st_7912 = identify_converter(cj7912, att, gnds)
    assert st_7912 is not None and st_7912.kind == "ldo"
    assert output_voltage(cj7912, st_7912, att)[0] == pytest.approx(-12.0)
    st_337 = identify_converter(lm337, att, gnds)
    assert st_337 is not None and st_337.kind == "ldo" and st_337.ground_out == "GND"
    v_337, conf_337, _ = output_voltage(lm337, st_337, att)
    assert v_337 == pytest.approx(-5.0, abs=0.05) and conf_337 == "high"
    assert parse_fixed_ldo_voltage("CJ7912") == pytest.approx(-12.0)
    assert parse_fixed_ldo_voltage("78M05") == pytest.approx(5.0)
    assert parse_fixed_ldo_voltage("TPS76350DBVR") == pytest.approx(5.0)

    # Power switches / ideal diodes recognized cleanly.
    for mpn in (
        "CH217K",
        "CH213K",
        "SY6288AAAC",
        "TPS2069CDBVR",
        "AP2151WG-7",
        "LM74700QDBVRQ1",
        "DS9801BS6",
    ):
        sw = _part(
            "U5",
            "transceiver_ic",
            mpn,
            [("1", "IN", "5V"), ("2", "OUT", "VBUS_OUT"), ("3", "GND", "GND")],
        )
        assert is_power_switch_part(sw), f"{mpn} should be recognized as power_switch"
        st = identify_converter(sw, _attach({"U5": sw}), gnds)
        assert st is not None and st.kind == "power_switch"

    # Integrated buck module MPM3632 needs no external inductor.
    mpm = _part(
        "U18",
        "power_converter",
        "MPM3632SGPQ-Z",
        [("2", "VIN", "+12V"), ("5", "VOUT", "+5V"), ("3", "PGND", "GND")],
    )
    st_mpm = identify_converter(mpm, _attach({"U18": mpm}), gnds)
    assert st_mpm is not None and st_mpm.kind == "buck" and st_mpm.switch == ""


def test_auto_named_sw_net_and_inverting_buck_boost():
    # Auto-named SW net ($1N999) between XL1509 (pin named OUTPUT) and L1 should be detected.
    xl = _part(
        "U1",
        "transceiver_ic",
        "XL1509-5.0E1",
        [("1", "VIN", "+12V"), ("2", "OUTPUT", "$1N999"), ("3", "FB", "5V"), ("5", "GND", "GND")],
    )
    l1 = _part("L1", "inductor_bead", "33uH", [("1", "1", "$1N999"), ("2", "2", "5V")])
    d1 = _part("D1", "diode_esd", "SS34", [("1", "A", "GND"), ("2", "K", "$1N999")])
    parts = {"U1": xl, "L1": l1, "D1": d1}
    st = identify_converter(xl, _attach(parts), {"GND"})
    assert st is not None and st.kind == "buck" and st.switch == "$1N999" and st.coil == "L1"
    assert output_voltage(xl, st, _attach(parts))[0] == pytest.approx(5.0)

    # Inverting buck-boost TPS5430: IC GND pin sits on -15V while inductor returns to board GND.
    inv = _part(
        "U2",
        "transceiver_ic",
        "TPS5430DDAR",
        [
            ("7", "VIN", "VIN"),
            ("8", "PH", "$1N1580"),
            ("4", "VSENSE", "$1N1589"),
            ("6", "GND", "-15V"),
        ],
    )
    l2 = _part("L2", "inductor_bead", "22uH", [("1", "1", "$1N1580"), ("2", "2", "GND")])
    r_gnd = _part("R1", "resistor", "113k", [("1", "1", "GND"), ("2", "2", "$1N1589")])
    r_out = _part("R2", "resistor", "10k", [("1", "1", "-15V"), ("2", "2", "$1N1589")])
    inv_parts = {"U2": inv, "L2": l2, "R1": r_gnd, "R2": r_out}
    gnds = ground_nets(inv_parts, None)
    assert "GND" in gnds and "-15V" not in gnds
    st_inv = identify_converter(inv, _attach(inv_parts), gnds)
    assert st_inv is not None and st_inv.kind == "buck_boost" and st_inv.dst == "-15V"
    v_inv, conf_inv, _ = output_voltage(inv, st_inv, _attach(inv_parts))
    assert v_inv == pytest.approx(-15.02, abs=0.1) and conf_inv == "high"


def test_series_model_uses_ferrite_inductor_and_catalog():
    # Known catalog ferrite bead BLM18PG121SN1D (120 ohm @ 100MHz, DCR=50 mOhm or catalog value)
    fb = _part(
        "FB1",
        "inductor_bead",
        "BLM18PG121SN1D",
        [("1", "1", "5V"), ("2", "2", "5V_FILT")],
        model="BLM18PG121SN1D",
    )
    kind, ohm, esl, prov = series_model_with_provenance(fb)
    assert kind == "bead"
    assert ohm > 0 and esl > 0
    assert prov["esl_h"]["source"] in {"datasheet_catalog", "board_attribute"}
    assert series_model(fb) == (kind, ohm, esl)

    # Known catalog power inductor SWPA4018S4R7MT -> real DCR + L
    ind = _part(
        "L5",
        "inductor_bead",
        "4.7uH",
        [("1", "1", "5V"), ("2", "2", "5V_A")],
        model="SWPA4018S4R7MT",
    )
    kind_i, ohm_i, esl_i, prov_i = series_model_with_provenance(ind)
    assert kind_i == "bead"
    assert esl_i == pytest.approx(4.7e-6)
    assert prov_i["esl_h"]["source"] in {"datasheet_catalog", "board_attribute"}


def _build_calibrated_board() -> BoardGeometry:
    """Synthetic 2-layer board with JLC UUID footprints, buck, LDO, MCU load, and victims."""
    board = BoardGeometry(
        "calibrated_test",
        stackup=[
            StackupLayer("TopLayer", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 1.5e-3, permittivity=4.4),
            StackupLayer("BottomLayer", 2, "copper", 35e-6),
        ],
    )
    y_map = {
        "VIN": 2.0,
        "$1N100": 4.0,
        "5V": 6.0,
        "FB1": 7.0,
        "3V3": 9.0,
        "GND": 12.0,
        "ADC_IN0": 5.0,
        "I2C_SDA": 5.5,
        "USB_DP": 4.5,
        "GPIO_1V8_NET": 4.8,
        "1V8": 10.5,
    }

    def add_comp(ref, x, value, fp_uuid, fp_name, contacts, **attrs):
        pins = {str(i): name for i, (_, name) in enumerate(contacts, 1)}
        board.components.append(
            Component(
                refdes=ref,
                component_id=ref,
                footprint=fp_uuid,
                footprint_name=fp_name,
                layer="TopLayer",
                x_mm=x,
                y_mm=6.0,
                value=value,
                attributes=attrs,
                pin_functions=pins,
            )
        )
        for i, (net, _) in enumerate(contacts, 1):
            board.pads.append(Pad(ref, str(i), net, "TopLayer", x, y_map[net], 0.5, 0.5))

    # J1 DC jack (XT60 -> assumed 12V)
    add_comp("J1", 1.0, "XT60", "a" * 32, "CONN-TH_XT60", [("VIN", "VIN"), ("GND", "GND")])
    # Input MLCC
    add_comp(
        "C1",
        2.0,
        "10uF",
        "b" * 32,
        "C0805",
        [("VIN", ""), ("GND", "")],
        Model="CL21A106KAYNNNE",
    )
    # U1 TPS5430 async buck (12V->5V) with auto-named SW net $1N100 & JLC 32-char UUID footprint.
    add_comp(
        "U1",
        4.0,
        "TPS5430DDAR",
        "0123456789abcdef0123456789abcdef",
        "SOIC-8-EP_L4.9-W3.9-P1.27",
        [("VIN", "VIN"), ("$1N100", "PH"), ("FB1", "VSENSE"), ("GND", "GND")],
        Model="TPS5430DDAR",
    )
    add_comp("D1", 5.0, "SS34", "c" * 32, "SMA", [("GND", "A"), ("$1N100", "K")])
    add_comp("L1", 6.0, "10uH", "d" * 32, "IND-SMD_L6.5-W6.5", [("$1N100", ""), ("5V", "")])
    add_comp("R1", 7.0, "30.9k", "e" * 32, "R0603", [("5V", ""), ("FB1", "")])
    add_comp("R2", 7.5, "10k", "f" * 32, "R0603", [("FB1", ""), ("GND", "")])
    # Bulk electrolytic cap on 5V
    add_comp(
        "C2",
        8.0,
        "100uF",
        "1" * 32,
        "CAP-TH_BD6.3-P2.50-D0.6-FD",
        [("5V", ""), ("GND", "")],
        **{"Rated Voltage": "25V"},
    )
    # U2 AMS1117-3.3 LDO (5V -> 3V3) with JLC 32-char UUID footprint!
    add_comp(
        "U2",
        10.0,
        "AMS1117-3.3",
        "fedcba9876543210fedcba9876543210",
        "SOT-223-3_L6.5-W3.5",
        [("5V", "VIN"), ("3V3", "VOUT"), ("GND", "GND")],
        Model="AMS1117-3.3",
    )
    add_comp(
        "C3",
        11.0,
        "10uF",
        "2" * 32,
        "C0603",
        [("3V3", ""), ("GND", "")],
        Model="CL10A106KP8NNNC",
    )
    # U3 STM32G431CBU6 MCU load on 3V3 (in datasheet_catalog!)
    add_comp(
        "U3",
        13.0,
        "STM32G431CBU6",
        "3" * 32,
        "UFQFPN-48_L7.0-W7.0-P0.50",
        [
            ("3V3", "VDD"),
            ("GND", "VSS"),
            ("ADC_IN0", "PA0"),
            ("I2C_SDA", "PB7"),
            ("USB_DP", "PA12"),
        ],
        Model="STM32G431CBU6",
    )
    # U4 1.8V IC attached to GPIO_1V8_NET so vdd_v inference resolves 1.8V instead of 3.3V!
    add_comp(
        "U4",
        15.0,
        "SensorIC",
        "4" * 32,
        "QFN-16_L3.0-W3.0",
        [("1V8", "VDDIO"), ("GND", "GND"), ("GPIO_1V8_NET", "IO0")],
    )

    for net, y in y_map.items():
        board.traces.append(TraceSegment(net, "TopLayer", (0.5, y), (16.0, y), 0.35))
    return board


def test_end_to_end_power_autofill_thermal_uuid_and_integrity_preview():
    board = _build_calibrated_board()
    intent = draft_power_intent_from_board(board)

    # 1. Zero confirmed=True on any auto-inferred item
    assert not any(r.confirmed for r in intent.rails)
    assert not any(r.confirmed for r in intent.regulators)
    assert not any(ld.confirmed for ld in intent.loads)
    assert not any(d.confirmed for d in intent.devices)

    # 2. Regulators populated with datasheet-verified fields & provenance
    regs_by_ref = {r.refdes: r for r in intent.regulators}
    assert {"J1", "U1", "U2"} <= set(regs_by_ref)
    u1 = regs_by_ref["U1"]
    assert u1.kind == "switcher"
    assert u1.voltage_v == pytest.approx(5.0, abs=0.05)
    assert u1.input_range_v == [5.5, 36.0]
    assert u1.iout_max_a == pytest.approx(3.0)
    assert u1.quiescent_current_a == pytest.approx(0.003)
    assert u1.loop_bandwidth_hz == pytest.approx(50e3)  # 500 kHz / 10
    assert u1.field_provenance["input_range_v"]["source"] == "datasheet_catalog"
    assert "SLVS632" in u1.field_provenance["input_range_v"]["basis"]
    assert u1.field_provenance["loop_bandwidth_hz"]["source"] == "power_tree_derived"

    u2 = regs_by_ref["U2"]
    assert u2.kind == "ldo"
    assert u2.voltage_v == pytest.approx(3.3)
    assert u2.dropout_v == pytest.approx(1.2)
    assert u2.input_range_v == [4.75, 15.0]
    assert u2.dc_accuracy_pct_or_v == "1.5%"
    assert u2.loop_bandwidth_hz == pytest.approx(30e3)
    assert u2.field_provenance["dropout_v"]["source"] == "datasheet_catalog"
    assert u2.field_provenance["dc_accuracy_pct_or_v"]["source"] == "datasheet_catalog"

    # 3. Load STM32G431 auto-filled from datasheet_catalog
    load_u3 = next(ld for ld in intent.loads if ld.refdes == "U3")
    assert load_u3.current_a > 0
    lp = intent.analysis["inference"]["load_provenance"]["U3.3V3"]
    assert lp["current_a"]["source"] == "datasheet_catalog"
    assert "STM32G431" in lp["current_a"]["basis"]
    assert "step_a" in lp and "slew_a_per_us" in lp

    # 4. Switcher auto-filled with auto-named SW net $1N100, L1=10uH, catch diode SS34 Qrr=3nC
    switchers = intent.analysis.get("switchers") or []
    assert len(switchers) == 1
    sw = switchers[0]
    assert sw["net"] == "$1N100"
    assert sw["frequency_hz"] == pytest.approx(500e3)
    assert sw["inductance_h"] == pytest.approx(10e-6)
    assert sw["qrr_nc"] == pytest.approx(3.0)
    assert sw["field_provenance"]["frequency_hz"]["source"] == "datasheet_catalog"
    assert sw["field_provenance"]["qrr_nc"]["source"] == "power_tree_derived"

    # 5. Bulk electrolytic cap C2 modeled as AL_ELEC without MLCC bias collapse
    c2_model = intent.models["capacitors"]["C2"]
    assert c2_model["dielectric"] == "AL_ELEC"
    assert "bias_curve" not in c2_model

    # 6. Rail suggested_current_a, supply_limit_a, calibrated max_ir_drop_mv, and provenance
    rail_3v3 = intent.get_rail("3V3")
    assert rail_3v3 is not None
    assert rail_3v3.supply_limit_a == pytest.approx(1.0)
    assert rail_3v3.suggested_current_a is not None and rail_3v3.suggested_current_a > 0
    assert rail_3v3.max_ir_drop_mv != 50.0 and rail_3v3.has_drop_budget
    assert "max_ir_drop_mv" in rail_3v3.field_provenance
    assert rail_3v3.field_provenance["max_ir_drop_mv"]["source"] in {
        "datasheet_catalog",
        "power_tree_derived",
    }
    rail_5v = intent.get_rail("5V")
    assert rail_5v is not None and rail_5v.max_ir_drop_mv == pytest.approx(125.0, abs=0.5)
    assert rail_5v.field_provenance["max_ir_drop_mv"]["source"] == "power_tree_derived"
    rail_1v8 = intent.get_rail("1V8")
    assert rail_1v8 is not None and rail_1v8.max_ir_drop_mv == pytest.approx(36.0)
    assert "suggested_current_a" in intent.analysis["inference"]
    assert "supply_limit_a" in intent.analysis["inference"]
    assert "voltage_provenance" in intent.analysis["inference"]
    assert "current_provenance" in intent.analysis["inference"]

    # 7. Bug #2 fix: JLC 32-char hex UUID footprints resolve thermal specs + datasheet layering.
    devs = {d.refdes: d for d in intent.devices}
    assert "U1" in devs and "U2" in devs and "U3" in devs
    assert devs["U2"].theta_ja_c_per_w == pytest.approx(90.0)  # AMS1117 datasheet override
    assert devs["U2"].thermal_source == "datasheet_catalog"
    assert devs["U2"].estimated_dissipation_w is not None and devs["U2"].estimated_dissipation_w > 0
    assert devs["U2"].power_source == "power_tree_derived"
    assert devs["U2"].power_basis and "ldo_loss" in devs["U2"].power_basis

    # 8. Compact YAML serialization & reload round-trip preserves new fields cleanly
    yaml_text = dumps_power_intent_yaml(intent)
    reloaded = power_intent_from_dict(__import__("yaml").safe_load(yaml_text))
    assert reloaded.get_rail("3V3").supply_limit_a == pytest.approx(1.0)
    assert next(r for r in reloaded.regulators if r.refdes == "U2").dropout_v == pytest.approx(1.2)
    u2_reloaded = next(d for d in reloaded.devices if d.refdes == "U2")
    assert u2_reloaded.estimated_dissipation_w == pytest.approx(
        devs["U2"].estimated_dissipation_w, rel=1e-3
    )

    # 9. Integrity autofill_preview & analyze expose autofill_provenance + victim_candidates safely
    preview = autofill_preview(board, intent)
    af = preview["autofill_provenance"]
    assert af["dc_accuracy_pct_or_v"]["value"] == "1.5%"
    assert af["loop_bandwidth_hz"]["value"] == pytest.approx(30e3)
    assert af["ripple_mv"]["value"] > 0
    assert af["total_tolerance"]["value"] > 0
    vics = {v["net"]: v for v in preview["victim_candidates"]}
    assert "ADC_IN0" in vics and vics["ADC_IN0"]["family"] == "analog"
    assert "I2C_SDA" in vics and vics["I2C_SDA"]["family"] == "open_drain"
    assert "USB_DP" in vics and vics["USB_DP"]["family"] == "lvds"

    # Check 1.8V victim rail Vdd inference (NOT hardcoded 3.3V!)
    rx_1v8 = classify_victim_receiver(board, "GPIO_1V8_NET")
    assert rx_1v8["vdd_v"] == pytest.approx(1.8)
    assert rx_1v8["high_margin_mv"] == pytest.approx(360.0)
    assert rx_1v8["source"] == "power_tree_derived"

    # 10. Integrity crosstalk solve runs cleanly and keeps signoff INCOMPLETE on unconfirmed draft
    xt = analyze(board, "crosstalk", intent=intent, config={"harmonics": 8})
    assert xt["status"] == "INCOMPLETE"
    assert "autofill_provenance" in xt and "victim_candidates" in xt
    assert xt["noise"]["sources"][0]["victims"]

    # 11. PDN IC target uses datasheet vtol_pct & step with provenance
    pdn = evaluate_pdn_targets(board, intent, points=25)
    ic_u3 = next(ic for ic in pdn["ics"] if ic["refdes"] == "U3")
    step_src = ic_u3["target_provenance"]["step_a"]["source"]
    assert step_src in {"power_tree_derived", "datasheet_catalog"}
    assert ic_u3["target_provenance"]["ripple_pct"]["value"] > 0


def test_switcher_noise_buck_boost_spectrum_and_catch_diode_qrr():
    src = Switcher(
        net="SW1",
        topology="buck_boost",
        vin_v=12.0,
        vout_v=12.0,
        current_a=1.0,
        frequency_hz=400e3,
        inductance_h=10e-6,
    )
    f, v, hot, coil, info = spectrum(src, 16)
    assert len(f) == 16 and float(abs(v[0])) > 0 and float(abs(coil[0])) > 0
    assert info["ring_hz"] > 0

    board = _build_calibrated_board()
    qrr = estimate_catch_diode_qrr_nc(board, "$1N100")
    assert qrr is not None and qrr[0] == pytest.approx(3.0)
    assert qrr[1]["source"] == "power_tree_derived"

    # Suggest victims works both with and without explicit switch nets
    vics = suggest_victim_receivers(board, ["$1N100"])
    assert len(vics) >= 3
    req_keys = {
        "net",
        "family",
        "vdd_v",
        "high_margin_mv",
        "low_margin_mv",
        "source",
        "confidence",
        "basis",
    }
    assert all(req_keys <= set(v) for v in vics)


def test_mechanical_power_switch_and_barrel_vs_terminal_disambiguation():
    # 1. Mechanical slide switch (SW2) bridging USB VBUS -> 5V -> ME6211 LDO -> 3V3
    usb = _part("USB1", "connector", "TYPE-C", [("1", "VBUS", "VBUS"), ("2", "GND", "GND")])
    sw = _part(
        "SW2",
        "active_discrete",
        "MK-12C02-G020",
        [("1", "1", "VBUS"), ("2", "2", "5V"), ("3", "3", "GND")],
    )
    ldo = _part(
        "U1",
        "power_converter",
        "ME6211C33M5G-N",
        [("1", "IN", "5V"), ("2", "GND", "GND"), ("5", "OUT", "3V3")],
    )
    mcu = _part("U2", "mcu_soc", "STM32G431", [("1", "VDD", "3V3"), ("2", "VSS", "GND")])
    draft = infer_power(None, {p.ref: p for p in (usb, sw, ldo, mcu)})
    assert any(s["refdes"] == "SW2" and s["output_net"] == "5V" for s in draft.series_links)
    assert any(r["refdes"] == "U1" and r["output_net"] == "3V3" for r in draft.regulators)

    # 2. Barrel jack DC1 (score=0) disambiguates cleanly over screw terminal P1 WJ500 (score=1)
    dc = _part("DC1", "connector", "DC-JACK", [("1", "VIN", "+12V"), ("2", "GND", "GND")])
    term = _part("P1", "connector", "WJ500V-5.08-2P", [("1", "1", "+12V"), ("2", "2", "GND")])
    reg = _part(
        "U3",
        "power_converter",
        "78M05",
        [("1", "IN", "+12V"), ("2", "GND", "GND"), ("3", "OUT", "+5V")],
    )
    draft2 = infer_power(None, {p.ref: p for p in (dc, term, reg)})
    assert any(r["refdes"] == "DC1" and r["kind"] == "source" for r in draft2.regulators)
    assert any(
        r["refdes"] == "U3" and r["voltage_v"] == pytest.approx(5.0)
        for r in draft2.regulators
    )


@pytest.mark.unit
def test_synthetic_boards_power_autofill_smoke(synthetic_autofill_boards: list[Path]):
    from eprjphys.adapters.jlc_schematic import extract_project_pinout
    from eprjphys.adapters.pcb_documents import load_document, pcb_documents
    from helpers.corpus_invariants import assert_power_autofill_board

    checked = 0
    total_regs = 0
    total_switches = 0
    total_thermal = 0
    for p in synthetic_autofill_boards:
        docs = pcb_documents(p)
        board = load_document(p, docs[0])
        pinout = extract_project_pinout(p, board=board, include_pcb_parity=False)
        regs, switches, thermal = assert_power_autofill_board(board, pinout)
        total_regs += regs
        total_switches += switches
        total_thermal += thermal
        checked += 1

    assert checked >= 5
    assert total_regs >= 15
    assert total_switches >= 4
    assert total_thermal >= 15


@pytest.mark.private_corpus
def test_real_boards_smoke_from_calibration_sample():
    sample_path = Path(".local/calibration-study/sample_40.json")  # layout: allow-local-path
    if not sample_path.exists():
        pytest.skip("Local 40-board calibration corpus not present")

    from eprjphys.adapters.jlc_schematic import extract_project_pinout
    from eprjphys.adapters.pcb_documents import load_document, pcb_documents
    from helpers.corpus_invariants import assert_power_autofill_board

    sample = json.loads(sample_path.read_text(encoding="utf-8"))
    target_ids = {
        "034_ch334h_at32_usb_hub",
        "044_tps5430_5rail_power",
        "050_12v_boost_buck_display",
        "051_mg6145_ldo_buck",
        "053_xl1509_sx1308_buck_boost",
        "028_mps_g431_joint_foc",
    }
    checked = 0
    total_regs = 0
    total_switches = 0
    total_thermal = 0
    for row in sample["calibration_set"]:
        if row["id"] not in target_ids:
            continue
        p = Path(row["answer_key"])
        if not p.exists():
            continue
        docs = pcb_documents(p)
        target_n = int(row.get("pcb_components") or 0)
        best_pair = None
        for cand_doc in docs:
            cand_board = load_document(p, cand_doc)
            dist = abs(len(cand_board.components) - target_n) if target_n else -len(cand_board.components)
            if best_pair is None or dist < best_pair[0]:
                best_pair = (dist, cand_doc, cand_board)
        _, doc, board = best_pair
        pinout = extract_project_pinout(
            p, board=board, include_pcb_parity=False, schematic_board=doc.board_id or None
        )
        if not any(pin.pin_name for comp in pinout.components for pin in comp.pins):
            pinout = extract_project_pinout(
                p, board=board, include_pcb_parity=False, schematic_board=None
            )
        regs, switches, thermal = assert_power_autofill_board(board, pinout)
        total_regs += regs
        total_switches += switches
        total_thermal += thermal
        checked += 1

    if checked == 0:
        pytest.skip("Target calibration .epro2 archives not present locally")
    assert checked >= 5
    # Baseline resolved very few converters & 0 thermal devices across these 6 boards.
    assert total_regs >= 15
    assert total_switches >= 4
    assert total_thermal >= 15


def test_discrete_led_rail_autofills_supply_and_load_params_with_manual_and_reset_support(tmp_path):
    """Q1,U1 -> LED1..LED4 on +3V3: zero blank defaults, compatible with manual edits & reset."""
    from eprjphys.pipeline import inspect_rail_roles, save_intent

    board = BoardGeometry("+3v3_leds", stackup=[StackupLayer("Top", 0, "copper", 35e-6)])
    board.components.extend(
        [
            Component("Q1", "AO3401", "Top", 1.0, 1.0, value="AO3401", footprint_name="SOT-23"),
            Component("U1", "REG_3V3", "Top", 3.0, 1.0, value="LDO_3V3", footprint_name="SOT-223"),
            *(
                Component(
                    f"LED{k}",
                    "LED-0603",
                    "Top",
                    5.0 + k,
                    1.0,
                    value="LED_GREEN",
                    footprint_name="LED-0603",
                )
                for k in range(1, 5)
            ),
        ]
    )
    for idx, ref in enumerate(["Q1", "U1", "LED1", "LED2", "LED3", "LED4"]):
        board.pads.append(Pad(ref, "1", "+3V3", "Top", 1.0 + idx * 2.0, 1.0, 0.6, 0.6))
        board.pads.append(Pad(ref, "2", "GND", "Top", 1.0 + idx * 2.0, 3.0, 0.6, 0.6))
    board.traces.append(TraceSegment("+3V3", "Top", (1.0, 1.0), (11.0, 1.0), 0.5))
    board.traces.append(TraceSegment("GND", "Top", (1.0, 3.0), (11.0, 3.0), 0.5))

    intent = draft_power_intent_from_board(board)
    roles = inspect_rail_roles(board, net="+3V3", intent=intent)
    assert roles["estimated_supply_limit_a"] is not None and roles["estimated_supply_limit_a"] > 0
    comps_by_ref = {c["refdes"]: c for c in roles["components"]}
    for src_ref in ("Q1", "U1"):
        assert comps_by_ref[src_ref]["role"] == "source"
        assert comps_by_ref[src_ref]["source_label_zh"]
        assert comps_by_ref[src_ref]["source_rating_a"] > 0
    for k in range(1, 5):
        led = comps_by_ref[f"LED{k}"]
        assert led["role"] == "sink"
        assert led["estimated_current_a"] == pytest.approx(0.005)
        assert led["estimated_limit_a"] == pytest.approx(0.02)
        assert led["estimated_weight"] == pytest.approx(1.0)

    # Manual user override coexists cleanly with auto-estimated sibling loads
    intent_yaml = tmp_path / "power-intent.yaml"
    save_intent(
        {
            "schema_version": "0.2",
            "ground_nets": ["GND"],
            "rails": [
                {
                    "net": "+3V3",
                    "nominal_voltage_v": 3.3,
                    "supply_limit_a": 0.8,
                    "source_refs": ["Q1", "U1"],
                    "load_refs": ["LED1", "LED2", "LED3", "LED4"],
                    "sink_currents": {"LED1": 0.015},
                    "load_limits_a": {"LED1": 0.03},
                    "sink_weights": {"LED1": 3.0},
                    "confirmed": True,
                }
            ],
        },
        intent_yaml,
        board=board,
    )
    saved = load_power_intent(intent_yaml)
    saved_roles = inspect_rail_roles(board, net="+3V3", intent=saved)
    assert saved_roles["supply_limit_a"] == pytest.approx(0.8)
    saved_by_ref = {c["refdes"]: c for c in saved_roles["components"]}
    assert saved_by_ref["LED1"]["current_a"] == pytest.approx(0.015)
    assert saved_by_ref["LED1"]["limit_a"] == pytest.approx(0.03)
    assert saved_by_ref["LED1"]["weight"] == pytest.approx(3.0)
    # Unedited sibling LED2 still carries non-empty auto-estimated defaults
    assert saved_by_ref["LED2"]["current_a"] is None
    assert saved_by_ref["LED2"]["estimated_current_a"] == pytest.approx(0.005)
    assert saved_by_ref["LED2"]["estimated_limit_a"] == pytest.approx(0.02)
