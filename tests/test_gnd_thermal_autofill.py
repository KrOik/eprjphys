"""Stage 2B tests for GND Return, Thermal, Topology, Interface, Readiness & SI Auto-Fill."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eprjphys.core.intent import PowerIntent
from eprjphys.core.interface_profiles import (
    match_interface_profile,
    match_interface_profile_for_component,
)
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
)
from eprjphys.core.passive_fields import PACKAGE_CAP_RL
from eprjphys.core.pinout import ComponentPinout, PinRecord, ProjectPinNetlist
from eprjphys.core.readiness import evaluate_board_readiness
from eprjphys.core.topology_parts import Part, _role, device_category
from eprjphys.core.units import oz_to_m
from eprjphys.server.thermal_study import thermal_catalog
from eprjphys.solvers.gnd_return import (
    auto_identify_gnd_noise_setup,
    parse_capacitance_farads,
    parse_gnd_scan_config,
)
from eprjphys.solvers.si_crosstalk import scan_crosstalk

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_40_PATH = REPO_ROOT / ".local" / "calibration-study" / "sample_40.json"


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))


def _base_4layer_stackup() -> list[StackupLayer]:
    return [
        StackupLayer("TopLayer", 0, "copper", oz_to_m(1.0)),
        StackupLayer("PP1", 1, "dielectric", 0.2e-3, "FR4", permittivity=4.4, loss_tangent=0.02),
        StackupLayer("Inner1_GND", 2, "copper", oz_to_m(0.5)),
        StackupLayer("Core", 3, "dielectric", 1.0e-3, "FR4", permittivity=4.4, loss_tangent=0.02),
        StackupLayer("Inner2_PWR", 4, "copper", oz_to_m(0.5)),
        StackupLayer("PP2", 5, "dielectric", 0.2e-3, "FR4", permittivity=4.4, loss_tangent=0.02),
        StackupLayer("BottomLayer", 6, "copper", oz_to_m(1.0)),
    ]


# ---------------------------------------------------------------------------
# 1. GND Return: Datasheet Switchers, Motor/Gate/Class-D/Clock, HS-IO, Loads, Victims, Decaps
# ---------------------------------------------------------------------------


def test_gnd_return_switcher_datasheet_fsw_duty_and_autonamed_sw_node() -> None:
    """Buck (SY8089A1) & Boost (MT3608) derive f_sw/D from catalog + rails without SW net."""
    board = BoardGeometry(
        name="switcher_autofill",
        stackup=_base_4layer_stackup(),
        nets={
            "GND": NetInfo("GND", is_ground=True),
            "+5V": NetInfo("+5V", is_power=True),
            "+3V3": NetInfo("+3V3", is_power=True),
            "+12V": NetInfo("+12V", is_power=True),
            "$1N9001": NetInfo("$1N9001"),  # auto-named buck SW node!
            "SW_BOOST": NetInfo("SW_BOOST"),
        },
        polygons=[
            CopperPolygon("GND", "Inner1_GND", _rect(0.0, 0.0, 50.0, 30.0)),
            CopperPolygon("+3V3", "Inner2_PWR", _rect(0.0, 0.0, 50.0, 30.0)),
        ],
        pads=[
            Pad("J1", "1", "+5V", "TopLayer", 3.0, 15.0, 1.2, 1.2),
            Pad("J1", "2", "GND", "TopLayer", 3.0, 12.0, 1.2, 1.2),
            # U1: SY8089A1 buck (1500 kHz, 2A max) on +5V -> $1N9001 -> L1 -> +3V3
            Pad("U1", "1", "+5V", "TopLayer", 12.0, 16.0, 0.8, 0.8),
            Pad("U1", "2", "GND", "TopLayer", 12.0, 14.0, 0.8, 0.8),
            Pad("U1", "3", "$1N9001", "TopLayer", 13.5, 15.0, 0.8, 0.8),
            Pad("L1", "1", "$1N9001", "TopLayer", 15.5, 15.0, 1.2, 1.2),
            Pad("L1", "2", "+3V3", "TopLayer", 18.0, 15.0, 1.2, 1.2),
            # U2: MT3608 boost (1200 kHz) on +5V -> L2 -> SW_BOOST -> +12V
            Pad("U2", "1", "SW_BOOST", "TopLayer", 26.0, 15.0, 0.8, 0.8),
            Pad("U2", "2", "GND", "TopLayer", 26.0, 13.0, 0.8, 0.8),
            Pad("U2", "5", "+5V", "TopLayer", 25.0, 16.0, 0.8, 0.8),
            Pad("U2", "6", "+12V", "TopLayer", 27.5, 16.0, 0.8, 0.8),
            Pad("L2", "1", "+5V", "TopLayer", 24.0, 15.0, 1.2, 1.2),
            Pad("L2", "2", "SW_BOOST", "TopLayer", 25.2, 15.0, 1.2, 1.2),
            # U3: AMS1117-3.3 LDO (must NOT become a switcher)
            Pad("U3", "1", "GND", "TopLayer", 36.0, 14.0, 1.0, 1.0),
            Pad("U3", "2", "+3V3", "TopLayer", 36.0, 15.5, 1.0, 1.0),
            Pad("U3", "3", "+5V", "TopLayer", 36.0, 17.0, 1.0, 1.0),
        ],
        components=[
            Component("J1", "c_j1", "TopLayer", 3.0, 13.5, value="DC_IN"),
            Component(
                "U1", "c_u1", "TopLayer", 12.5, 15.0, value="SY8089A1", footprint_name="SOT-23-5"
            ),
            Component("L1", "c_l1", "TopLayer", 16.8, 15.0, value="2.2uH"),
            Component(
                "U2", "c_u2", "TopLayer", 26.0, 15.0, value="MT3608", footprint_name="SOT-23-6"
            ),
            Component("L2", "c_l2", "TopLayer", 24.6, 15.0, value="22uH"),
            Component(
                "U3", "c_u3", "TopLayer", 36.0, 15.5, value="AMS1117-3.3", footprint_name="SOT-223"
            ),
        ],
        outline=BoardOutline(_rect(0.0, 0.0, 50.0, 30.0)),
    )

    ident = auto_identify_gnd_noise_setup(board)
    payload = ident.to_dict()
    by_ref = {a.refdes: a for a in ident.aggressors}

    # U1: SY8089A1 detected even though SW net is auto-named $1N9001
    assert "U1" in by_ref
    u1 = by_ref["U1"]
    assert u1.kind == "switching_power"
    assert u1.associated_net == "$1N9001"
    assert u1.fundamental_hz == pytest.approx(1.5e6, rel=1e-3)
    assert u1.duty_cycle == pytest.approx(3.3 / 5.0, abs=0.01)
    assert u1.waveform_source == "datasheet_catalog"
    assert u1.waveform_assumed is False
    meta_u1 = payload["aggressor_meta"][u1.port_id]
    assert meta_u1["part_family"] == "SY8089A1"
    assert meta_u1["datasheet_ref"]
    assert "1500" in meta_u1["waveform_basis"] or "1.5" in meta_u1["waveform_basis"]

    # U2: MT3608 boost duty cycle D = 1 - 5/12 = 0.583, f_sw = 1.2 MHz
    assert "U2" in by_ref
    u2 = by_ref["U2"]
    assert u2.kind == "switching_power"
    assert u2.fundamental_hz == pytest.approx(1.2e6, rel=1e-3)
    assert u2.duty_cycle == pytest.approx(1.0 - 5.0 / 12.0, abs=0.01)
    assert u2.waveform_source == "datasheet_catalog"
    assert u2.waveform_assumed is False

    # U3: AMS1117 LDO is NOT a switching aggressor
    assert "U3" not in by_ref


def test_gnd_return_motor_gate_hs_io_load_and_precision_victims() -> None:
    """Detect motor/gate drivers, HS-IO interface profiles, loads, and precision victims."""
    board = BoardGeometry(
        name="mixed_signal_motor_eth",
        stackup=_base_4layer_stackup(),
        nets={
            "GND": NetInfo("GND", is_ground=True),
            "+24V": NetInfo("+24V", is_power=True),
            "+12V": NetInfo("+12V", is_power=True),
            "+5V": NetInfo("+5V", is_power=True),
            "+3V3": NetInfo("+3V3", is_power=True),
            "PHASE_U": NetInfo("PHASE_U"),
            "GATE_HO": NetInfo("GATE_HO"),
            "USB_DP": NetInfo("USB_DP"),
            "USB_DM": NetInfo("USB_DM"),
            "N_ADC_1": NetInfo("N_ADC_1"),  # intentionally generic net name!
            "N_VREF_1": NetInfo("N_VREF_1"),
            "N_RF_1": NetInfo("N_RF_1"),
            "N_AUD_1": NetInfo("N_AUD_1"),
            "N_CSA_1": NetInfo("N_CSA_1"),
            "XTAL_1": NetInfo("XTAL_1"),
        },
        polygons=[
            CopperPolygon("GND", "Inner1_GND", _rect(0.0, 0.0, 70.0, 40.0)),
            CopperPolygon("+3V3", "Inner2_PWR", _rect(0.0, 0.0, 70.0, 40.0)),
        ],
        pads=[
            Pad("J1", "1", "+24V", "TopLayer", 3.0, 20.0, 1.5, 1.5),
            Pad("J1", "2", "GND", "TopLayer", 3.0, 16.0, 1.5, 1.5),
            # Motor driver FD6288 (1.8 A, 12 ns)
            Pad("U1", "1", "+12V", "TopLayer", 12.0, 25.0, 0.8, 0.8),
            Pad("U1", "2", "PHASE_U", "TopLayer", 13.5, 25.0, 0.8, 0.8),
            Pad("U1", "3", "GND", "TopLayer", 12.0, 23.0, 0.8, 0.8),
            # Half-bridge gate driver MP1907 (2.5 A, 12 ns)
            Pad("U2", "1", "+12V", "TopLayer", 22.0, 25.0, 0.8, 0.8),
            Pad("U2", "2", "GATE_HO", "TopLayer", 23.5, 25.0, 0.8, 0.8),
            Pad("U2", "3", "GND", "TopLayer", 22.0, 23.0, 0.8, 0.8),
            # USB HS bridge SL2.1A on USB_DP/USB_DM
            Pad("U3", "1", "+5V", "TopLayer", 32.0, 25.0, 0.6, 0.6),
            Pad("U3", "2", "USB_DP", "TopLayer", 33.0, 25.0, 0.6, 0.6),
            Pad("U3", "3", "USB_DM", "TopLayer", 33.0, 24.0, 0.6, 0.6),
            Pad("U3", "4", "GND", "TopLayer", 32.0, 23.0, 0.6, 0.6),
            # Transient load MCU ESP32-C3 (step_di_a=0.25 A)
            Pad("U4", "1", "+3V3", "TopLayer", 42.0, 25.0, 0.6, 0.6),
            Pad("U4", "2", "GND", "TopLayer", 42.0, 23.0, 0.6, 0.6),
            # Precision victims with generic net names!
            Pad("U5", "1", "+5V", "TopLayer", 52.0, 32.0, 0.6, 0.6),
            Pad("U5", "2", "N_ADC_1", "TopLayer", 53.0, 32.0, 0.6, 0.6),
            Pad("U5", "3", "GND", "TopLayer", 52.0, 30.0, 0.6, 0.6),
            Pad("U6", "1", "+5V", "TopLayer", 52.0, 22.0, 0.6, 0.6),
            Pad("U6", "2", "N_VREF_1", "TopLayer", 53.0, 22.0, 0.6, 0.6),
            Pad("U6", "3", "GND", "TopLayer", 52.0, 20.0, 0.6, 0.6),
            Pad("U7", "1", "+5V", "TopLayer", 60.0, 32.0, 0.6, 0.6),
            Pad("U7", "2", "N_RF_1", "TopLayer", 61.0, 32.0, 0.6, 0.6),
            Pad("U7", "3", "GND", "TopLayer", 60.0, 30.0, 0.6, 0.6),
            Pad("U8", "1", "+5V", "TopLayer", 60.0, 22.0, 0.6, 0.6),
            Pad("U8", "2", "N_AUD_1", "TopLayer", 61.0, 22.0, 0.6, 0.6),
            Pad("U8", "3", "GND", "TopLayer", 60.0, 20.0, 0.6, 0.6),
            Pad("U9", "1", "+3V3", "TopLayer", 60.0, 12.0, 0.6, 0.6),
            Pad("U9", "2", "N_CSA_1", "TopLayer", 61.0, 12.0, 0.6, 0.6),
            Pad("U9", "3", "GND", "TopLayer", 60.0, 10.0, 0.6, 0.6),
            # Passive quartz crystal Y1 (victim, NOT active clock aggressor)
            Pad("Y1", "1", "XTAL_1", "TopLayer", 46.0, 12.0, 0.8, 0.8),
            Pad("Y1", "2", "GND", "TopLayer", 48.0, 12.0, 0.8, 0.8),
        ],
        components=[
            Component("J1", "c_j1", "TopLayer", 3.0, 18.0, value="PWR_IN"),
            Component("U1", "c_u1", "TopLayer", 12.5, 24.0, value="FD6288Q"),
            Component("U2", "c_u2", "TopLayer", 22.5, 24.0, value="MP1907A"),
            Component("U3", "c_u3", "TopLayer", 32.5, 24.0, value="SL2.1A"),
            Component("U4", "c_u4", "TopLayer", 42.0, 24.0, value="ESP32-C3"),
            Component("U5", "c_u5", "TopLayer", 52.5, 31.0, value="ADS8329"),
            Component("U6", "c_u6", "TopLayer", 52.5, 21.0, value="REF3025"),
            Component("U7", "c_u7", "TopLayer", 60.5, 31.0, value="AD8317"),
            Component("U8", "c_u8", "TopLayer", 60.5, 21.0, value="CS4398"),
            Component("U9", "c_u9", "TopLayer", 60.5, 11.0, value="INA199A1"),
            Component("Y1", "c_y1", "TopLayer", 47.0, 12.0, value="X3225 25MHz"),
        ],
        outline=BoardOutline(_rect(0.0, 0.0, 70.0, 40.0)),
    )

    ident = auto_identify_gnd_noise_setup(board, max_aggressors=10, max_victims=10)
    payload = ident.to_dict()
    agg_by_ref = {a.refdes: a for a in ident.aggressors}
    vic_by_ref = {v.refdes: v for v in ident.victims}

    # Motor driver FD6288
    assert "U1" in agg_by_ref
    assert agg_by_ref["U1"].current_peak_a == pytest.approx(1.8, rel=1e-3)
    assert agg_by_ref["U1"].rise_time_ns == pytest.approx(12.0, rel=1e-3)
    assert agg_by_ref["U1"].waveform_source == "datasheet_catalog"
    assert agg_by_ref["U1"].waveform_assumed is False
    assert payload["aggressor_meta"][agg_by_ref["U1"].port_id]["aggressor_class"] == "motor_driver"

    # Gate driver MP1907
    assert "U2" in agg_by_ref
    assert agg_by_ref["U2"].current_peak_a == pytest.approx(2.5, rel=1e-3)
    assert agg_by_ref["U2"].rise_time_ns == pytest.approx(12.0, rel=1e-3)
    assert agg_by_ref["U2"].waveform_source == "datasheet_catalog"
    assert payload["aggressor_meta"][agg_by_ref["U2"].port_id]["aggressor_class"] == "gate_driver"

    # High-speed USB2 HS bridge SL2.1A -> derived from interface_profiles usb2hs
    assert "U3" in agg_by_ref
    u3 = agg_by_ref["U3"]
    assert u3.kind == "high_speed_io"
    assert u3.fundamental_hz == pytest.approx(0.48 * 5e8, rel=1e-3)  # 240 MHz
    assert u3.rise_time_ns == pytest.approx(0.5, rel=1e-3)  # 500 ps
    assert u3.current_peak_a == pytest.approx(800.0 / (2.0 * 45.0 * 1000.0), abs=1e-3)
    assert u3.waveform_source == "interface_profile"
    assert u3.waveform_assumed is False

    # Transient load ESP32-C3 -> datasheet step_di_a = 0.25 A
    assert "U4" in agg_by_ref
    u4 = agg_by_ref["U4"]
    assert u4.kind == "transient_load"
    assert u4.current_peak_a == pytest.approx(0.25, rel=1e-3)
    assert u4.waveform_source == "datasheet_catalog"
    assert u4.waveform_assumed is False

    # Precision victims detected via catalog even with generic net names!
    for ref, max_budget in (("U5", 2.0), ("U6", 2.0), ("U7", 3.0), ("U8", 3.0), ("U9", 5.0)):
        assert ref in vic_by_ref, f"Expected precision victim {ref} to be detected"
        v = vic_by_ref[ref]
        assert v.kind == "analog_ref"
        assert v.noise_budget_mv <= max_budget
        vmeta = payload["victim_meta"][v.port_id]
        assert vmeta["victim_source"] == "datasheet_catalog"
        assert vmeta["datasheet_ref"]
        assert vmeta["part_family"]

    # Passive crystal Y1 stays a clock victim, not an aggressor
    assert "Y1" not in agg_by_ref
    assert "Y1" in vic_by_ref and vic_by_ref["Y1"].kind == "clock_pll"

    # Round-trip parse_gnd_scan_config preserves new aggressor_meta and victim_meta
    cfg = parse_gnd_scan_config(
        {
            "aggressors": payload["aggressors"],
            "aggressor_meta": payload["aggressor_meta"],
            "victims": payload["victims"],
            "victim_meta": payload["victim_meta"],
        }
    )
    assert cfg.aggressors is not None and cfg.victims is not None
    parsed_u1 = next(a for a in cfg.aggressors if a.refdes == "U1")
    assert parsed_u1.waveform_source == "datasheet_catalog"
    assert parsed_u1.waveform_assumed is False
    assert parsed_u1.part_family == "FD6288 / FD6288Q"
    parsed_u5 = next(v for v in cfg.victims if v.refdes == "U5")
    assert parsed_u5.victim_source == "datasheet_catalog"
    assert parsed_u5.part_family == "ADS8329"


def test_gnd_return_unified_decap_rl_bulk_caps_and_split_ground_domains() -> None:
    """Verify PACKAGE_CAP_RL single source of truth, bulk caps & split GND (no double-count)."""
    # Single source of truth against passive_fields.PACKAGE_CAP_RL (0603, 0805, bulk CASE-B, CAP-TH)
    c0603, esl0603, esr0603 = parse_capacitance_farads("100nF", "C_0603")
    assert c0603 == pytest.approx(100e-9)
    assert esl0603 == pytest.approx(PACKAGE_CAP_RL["0603"][0] * 1e-9, rel=1e-6)
    assert esr0603 == pytest.approx(PACKAGE_CAP_RL["0603"][1] * 1e-3, rel=1e-6)

    c0805, esl0805, esr0805 = parse_capacitance_farads("1uF", "C_0805")
    assert c0805 == pytest.approx(1e-6)
    assert esl0805 == pytest.approx(PACKAGE_CAP_RL["0805"][0] * 1e-9, rel=1e-6)
    assert esr0805 == pytest.approx(PACKAGE_CAP_RL["0805"][1] * 1e-3, rel=1e-6)

    c_tant, esl_tant, esr_tant = parse_capacitance_farads("47uF", "CASE-B_3528")
    assert c_tant == pytest.approx(47e-6)
    assert esl_tant == pytest.approx(PACKAGE_CAP_RL["CASE-B"][0] * 1e-9, rel=1e-6)
    assert esr_tant == pytest.approx(PACKAGE_CAP_RL["CASE-B"][1] * 1e-3, rel=1e-6)

    board = BoardGeometry(
        name="decap_and_split_gnd",
        stackup=_base_4layer_stackup(),
        nets={
            "GND": NetInfo("GND", is_ground=True),
            "AGND": NetInfo("AGND", is_ground=True),
            "PGND": NetInfo("PGND", is_ground=True),
            "+5V": NetInfo("+5V", is_power=True),
        },
        polygons=[
            CopperPolygon("GND", "Inner1_GND", _rect(0.0, 0.0, 40.0, 24.0)),
            CopperPolygon("AGND", "TopLayer", _rect(25.0, 2.0, 38.0, 20.0)),
            CopperPolygon("+5V", "Inner2_PWR", _rect(0.0, 0.0, 40.0, 24.0)),
        ],
        pads=[
            Pad("J1", "1", "+5V", "TopLayer", 3.0, 12.0, 1.2, 1.2),
            Pad("J1", "2", "GND", "TopLayer", 3.0, 8.0, 1.2, 1.2),
            # C1: 0402 100nF X7R MLCC (body ESL 0.40 nH + mounting ESL)
            Pad("C1", "1", "+5V", "TopLayer", 10.0, 12.0, 0.6, 0.6),
            Pad("C1", "2", "GND", "TopLayer", 10.0, 10.5, 0.6, 0.6),
            # C2: Tantalum bulk cap TAJB476K010RNJ (47 uF, 1000 mOhm ESR, 1.0 DC bias factor!)
            Pad("C2", "1", "+5V", "TopLayer", 16.0, 12.0, 1.2, 1.2),
            Pad("C2", "2", "GND", "TopLayer", 16.0, 9.0, 1.2, 1.2),
            # C3: Through-hole aluminum electrolytic bulk cap (100 uF, CAP-TH_BD6.3)
            Pad("C3", "1", "+5V", "TopLayer", 21.0, 12.0, 1.4, 1.4, drill_mm=0.8),
            Pad("C3", "2", "GND", "TopLayer", 21.0, 9.5, 1.4, 1.4, drill_mm=0.8),
            # R0: 0-ohm bridge between GND and AGND
            Pad("R0", "1", "GND", "TopLayer", 24.5, 10.0, 0.6, 0.6),
            Pad("R0", "2", "AGND", "TopLayer", 26.0, 10.0, 0.6, 0.6),
            # Unbridged PGND pad
            Pad("U1", "1", "+5V", "TopLayer", 14.0, 18.0, 0.8, 0.8),
            Pad("U1", "2", "GND", "TopLayer", 14.0, 16.0, 0.8, 0.8),
            Pad("U1", "3", "PGND", "TopLayer", 16.0, 16.0, 0.8, 0.8),
        ],
        components=[
            Component("J1", "c_j1", "TopLayer", 3.0, 10.0, value="PWR"),
            Component(
                "C1",
                "c_c1",
                "TopLayer",
                10.0,
                11.25,
                value="100nF",
                footprint_name="C_0402",
                attributes={"Manufacturer Part": "GRM155R71H104KE14D"},
            ),
            Component(
                "C2",
                "c_c2",
                "TopLayer",
                16.0,
                10.5,
                value="47uF",
                footprint_name="CASE-B_3528",
                attributes={"Manufacturer Part": "TAJB476K010RNJ"},
            ),
            Component(
                "C3",
                "c_c3",
                "TopLayer",
                21.0,
                10.75,
                value="100uF 25V",
                footprint_name="CAP-TH_BD6.3-P2.50",
            ),
            Component("R0", "c_r0", "TopLayer", 25.25, 10.0, value="0R", footprint_name="R0603"),
            Component("U1", "c_u1", "TopLayer", 15.0, 17.0, value="STM32F407"),
        ],
        outline=BoardOutline(_rect(0.0, 0.0, 40.0, 24.0)),
    )

    ident = auto_identify_gnd_noise_setup(board)
    payload = ident.to_dict()
    decaps_by_ref = {d["refdes"]: d for d in payload["decaps"]}

    # C1 MLCC body ESL == 0.40 nH and mounting ESL added cleanly once
    c1 = decaps_by_ref["C1"]
    assert c1["package_esl_nh"] == pytest.approx(0.40, abs=0.01)
    assert c1["esl_nh"] == pytest.approx(c1["package_esl_nh"] + c1["mounting_esl_nh"], abs=1e-4)
    assert c1["nominal_nf"] == pytest.approx(100.0, rel=1e-3)
    assert c1["dielectric"] == "X7R"
    assert c1["decap_source"] in {"board_attribute", "datasheet_catalog", "package_template"}

    # C2 Tantalum bulk cap: 1.0 DC bias factor (only 10% K tolerance, zero MLCC collapse!)
    # & ~1000 mOhm ESR
    c2 = decaps_by_ref["C2"]
    assert c2["nominal_nf"] == pytest.approx(47_000.0, rel=1e-3)
    assert c2["derating"]["factors"]["bias"] == pytest.approx(1.0)
    assert c2["derated_nf"] == pytest.approx(47_000.0 * 0.9, rel=1e-3)
    assert c2["esr_mohm"] >= 500.0
    assert c2["decap_source"] == "datasheet_catalog"

    # C3 Aluminum electrolytic bulk cap: 1.0 DC bias factor & realistic ESR/body ESL
    c3 = decaps_by_ref["C3"]
    assert c3["dielectric"] == "AL_ELEC"
    assert c3["derated_nf"] == pytest.approx(100_000.0, rel=1e-3)
    assert c3["package_esl_nh"] >= 5.0
    assert c3["esr_mohm"] >= 200.0

    # Split ground domains detected with bridge_refs
    domains = {d["net"]: d for d in payload["split_ground_domains"]}
    assert set(domains) == {"GND", "AGND", "PGND"}
    assert domains["AGND"]["domain"] == "analog"
    assert domains["AGND"]["bridge_refs"] == ["R0"]
    assert domains["PGND"]["domain"] == "power"
    assert domains["PGND"]["bridge_refs"] == []


# ---------------------------------------------------------------------------
# 2. Thermal Catalog: Non-DAPLINK Auto-Estimated Dissipation & Unified Roles
# ---------------------------------------------------------------------------


def test_thermal_catalog_estimates_watts_on_non_daplink_board() -> None:
    """thermal_catalog() computes LDO, Buck, and load watts + theta_ja/tj_max/role_label_zh."""
    board = BoardGeometry(
        name="custom_eth_motor_ctrl",
        stackup=_base_4layer_stackup(),
        nets={
            "GND": NetInfo("GND", is_ground=True),
            "+12V": NetInfo("+12V", is_power=True),
            "+5V": NetInfo("+5V", is_power=True),
            "+3V3": NetInfo("+3V3", is_power=True),
            "SW_5V": NetInfo("SW_5V"),
        },
        pads=[
            Pad("J1", "1", "+12V", "TopLayer", 2.0, 10.0, 1.2, 1.2),
            Pad("J1", "2", "GND", "TopLayer", 2.0, 8.0, 1.2, 1.2),
            # U_BUCK (TPS5430): +12V -> SW_5V -> L1 -> +5V
            Pad("U1", "1", "+12V", "TopLayer", 10.0, 12.0, 0.8, 0.8),
            Pad("U1", "2", "SW_5V", "TopLayer", 11.0, 12.0, 0.8, 0.8),
            Pad("U1", "3", "GND", "TopLayer", 10.0, 10.0, 0.8, 0.8),
            Pad("L1", "1", "SW_5V", "TopLayer", 13.0, 12.0, 1.2, 1.2),
            Pad("L1", "2", "+5V", "TopLayer", 15.0, 12.0, 1.2, 1.2),
            # U2 (AMS1117-3.3 LDO): +5V -> +3V3
            Pad("U2", "1", "GND", "TopLayer", 20.0, 10.0, 1.0, 1.0),
            Pad("U2", "2", "+3V3", "TopLayer", 20.0, 12.0, 1.0, 1.0),
            Pad("U2", "3", "+5V", "TopLayer", 20.0, 14.0, 1.0, 1.0),
            # U3 (RTL8211F Ethernet PHY on +3V3: i_typ_a=0.135 A)
            Pad("U3", "1", "+3V3", "TopLayer", 30.0, 12.0, 0.5, 0.5),
            Pad("U3", "2", "GND", "TopLayer", 30.0, 10.0, 0.5, 0.5),
            # U4 (ESP32-C3 on +3V3: i_typ_a=0.085 A)
            Pad("U4", "1", "+3V3", "TopLayer", 38.0, 12.0, 0.5, 0.5),
            Pad("U4", "2", "GND", "TopLayer", 38.0, 10.0, 0.5, 0.5),
            # U5 (MP1907 gate driver) & T1 (G4812S Ethernet magnetics) & Q1 (662K LDO)
            Pad("U5", "1", "+12V", "TopLayer", 45.0, 12.0, 0.6, 0.6),
            Pad("U5", "2", "GND", "TopLayer", 45.0, 10.0, 0.6, 0.6),
            Pad("T1", "1", "MDI_P", "TopLayer", 50.0, 12.0, 0.8, 0.8),
            Pad("T1", "2", "MDI_N", "TopLayer", 50.0, 10.0, 0.8, 0.8),
            Pad("Q1", "1", "GND", "TopLayer", 26.0, 20.0, 0.8, 0.8),
            Pad("Q1", "2", "+3V3", "TopLayer", 26.0, 22.0, 0.8, 0.8),
            Pad("Q1", "3", "+5V", "TopLayer", 26.0, 24.0, 0.8, 0.8),
        ],
        components=[
            Component("J1", "c_j1", "TopLayer", 2.0, 9.0, value="PWR"),
            Component(
                "U1", "c_u1", "TopLayer", 10.5, 11.0, value="TPS5430", footprint_name="SOIC-8-EP"
            ),
            Component("L1", "c_l1", "TopLayer", 14.0, 12.0, value="10uH"),
            Component(
                "U2", "c_u2", "TopLayer", 20.0, 12.0, value="AMS1117-3.3", footprint_name="SOT-223"
            ),
            Component(
                "U3", "c_u3", "TopLayer", 30.0, 11.0, value="RTL8211F", footprint_name="QFN-40"
            ),
            Component(
                "U4", "c_u4", "TopLayer", 38.0, 11.0, value="ESP32-C3", footprint_name="QFN-32"
            ),
            Component(
                "U5", "c_u5", "TopLayer", 45.0, 11.0, value="MP1907A", footprint_name="QFN-10"
            ),
            Component(
                "T1", "c_t1", "TopLayer", 50.0, 11.0, value="G4812S", footprint_name="SMD-24"
            ),
            Component(
                "Q1", "c_q1", "TopLayer", 26.0, 22.0, value="662K", footprint_name="SOT-23-3"
            ),
        ],
        outline=BoardOutline(_rect(0.0, 0.0, 60.0, 30.0)),
    )

    cat = thermal_catalog(board)
    by_ref = {c["ref"]: c for c in cat["components"]}

    # Role classification & anti-misclassification guards
    assert by_ref["U1"]["role"] == "dcdc" and by_ref["U1"]["role_label_zh"]
    assert by_ref["U2"]["role"] == "ldo" and by_ref["U2"]["role_label_zh"]
    assert by_ref["U3"]["role"] == "ic"
    assert by_ref["U4"]["role"] == "mcu"
    assert by_ref["U5"]["role"] == "motor_driver"  # NOT dcdc!
    assert by_ref["T1"]["role"] == "inductor" and by_ref["T1"]["is_heat_candidate"] is False
    assert by_ref["Q1"]["role"] == "ldo"  # 662K marking is XC6206-3.3 LDO!

    # Every candidate exposes thermal_source, thermal_basis, theta_ja, tj_max_c
    # (V1: theta_ja-only parts like AMS1117-3.3 degrade to pad_flux without fabricating 2R)
    for ref in ("U1", "U2", "U3", "U4"):
        item = by_ref[ref]
        assert item["theta_ja"] is not None and item["theta_ja"] > 0
        assert item["tj_max_c"] is not None and item["tj_max_c"] >= 85.0
        assert item["thermal_source"] in {"datasheet_catalog", "package_template", "pad_flux"}
        if item["thermal_source"] == "pad_flux":
            assert item["pad_heat_only"] is True
            assert item["status"]["thermal_model_status"] == "theta_ja_only_no_2r"
        assert item["thermal_basis"]

    # Non-DAPLINK auto-estimated dissipation watts + provenance
    assert by_ref["U3"]["estimated_dissipation_w"] == pytest.approx(3.3 * 0.135, rel=0.05)
    assert by_ref["U3"]["power_source"] in {"datasheet_catalog", "power_tree_derived"}
    assert by_ref["U3"]["power_confidence"] in {"high", "medium"}
    assert by_ref["U3"]["power_basis"]

    assert by_ref["U4"]["estimated_dissipation_w"] == pytest.approx(3.3 * 0.085, rel=0.05)
    assert by_ref["U2"]["estimated_dissipation_w"] is not None
    assert (
        by_ref["U2"]["estimated_dissipation_w"] > 0.2
    )  # (5 - 3.3) * (0.135 + 0.085) + 5*5mA ~ 0.40 W
    assert by_ref["U1"]["estimated_dissipation_w"] is not None
    assert by_ref["U1"]["estimated_dissipation_w"] > 0.0


# ---------------------------------------------------------------------------
# 3. Topology Parts Classification & Anti-Misclassification Guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ref", "model", "expected_role", "expected_cat_substr"),
    [
        ("U1", "ADS8329", "transceiver_ic", "ADC"),
        ("U2", "CS4398", "transceiver_ic", "音频"),
        ("U3", "OPA333", "transceiver_ic", "放大器"),
        ("U4", "REF3025", "transceiver_ic", "电压基准"),
        ("U5", "FD6288Q", "transceiver_ic", "电机"),
        ("U6", "MP1907A", "transceiver_ic", "半桥驱动"),
        ("U7", "TP4056", "power_converter", "充电"),
        ("U8", "MAX5980", "power_converter", "PoE"),
        ("U9", "AD8317", "transceiver_ic", "射频"),
        ("U10", "MPU6500", "transceiver_ic", "传感器"),
        ("U11", "W25Q128JV", "transceiver_ic", "闪存"),
        ("U12", "RTL8370N", "transceiver_ic", "以太网"),
        ("U13", "CH340N", "transceiver_ic", "USB"),
        ("U14", "G4812S", "cm_choke", "以太网变压器"),
        ("Q1", "662K", "power_converter", "LDO"),
        ("U15", "SY8089A1", "power_converter", "降压转换器"),
        ("U16", "SY6288", "power_switch", "限流开关"),
    ],
)
def test_topology_parts_catalog_classification_and_guards(
    ref: str,
    model: str,
    expected_role: str,
    expected_cat_substr: str,
) -> None:
    pins = tuple(PinRecord(ref, str(i), f"N{i}", f"P{i}") for i in range(1, 9))
    role = _role(ref, pins, model.upper())
    assert role == expected_role
    part = Part(ref, role, pins, model, model, "QFN-16", None, model, {})
    cat_zh, cat_src = device_category(part)
    assert expected_cat_substr in cat_zh
    assert cat_src == "datasheet_catalog"


# ---------------------------------------------------------------------------
# 4. Interface Profiles: PHY / Bridge / Transceiver Catalog Matching
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("part", "expected_profile"),
    [
        ("RTL8370N", "1000baset"),
        ("RTL8367S", "1000baset"),
        ("RTL8156BG", "1000baset"),
        ("RTL8211F", "1000baset"),
        ("JL1111", "1000baset"),
        ("CH340N", "usb2fs"),
        ("CH334F", "usb2hs"),
        ("CH634X", "usb32gen1"),
        ("VL160", "usb32gen1"),
        ("FSUSB42", "usb2hs"),
        ("MAX3485", "rs485"),
        ("W25Q128JV", "qspi"),
        ("CS4398", "i2s"),
        ("CS4344", "i2s"),
        ("MS8416", "i2s"),
    ],
)
def test_interface_profiles_match_phy_and_bridge_catalog_parts(
    part: str, expected_profile: str
) -> None:
    # Even with a terse generic net name, device text & component helper resolve the real profile.
    prof_dev = match_interface_profile(net="NET_A1", device=part)
    assert prof_dev is not None and prof_dev.name == expected_profile

    comp = Component("U1", "c1", "TopLayer", 10.0, 10.0, value=part)
    prof_comp = match_interface_profile_for_component(comp, net="NET_A1")
    assert prof_comp is not None and prof_comp.name == expected_profile


# ---------------------------------------------------------------------------
# 5. Readiness: Catalog-Backed Suggestions & Hard-Missing vs Needs-Confirmation
# ---------------------------------------------------------------------------


def test_readiness_emits_suggested_autofill_and_distinguishes_status() -> None:
    board = BoardGeometry(
        name="readiness_autofill",
        stackup=[
            StackupLayer("TopLayer", 0, "copper", oz_to_m(1.0)),
            StackupLayer("Core", 1, "dielectric", 1.5e-3, assumed=frozenset({"permittivity"})),
            StackupLayer("BottomLayer", 2, "copper", oz_to_m(1.0)),
        ],
        nets={
            "GND": NetInfo("GND", is_ground=True),
            "+3V3": NetInfo("+3V3", is_power=True),
            "ETH_MDI0_P": NetInfo("ETH_MDI0_P", is_high_speed=True),
        },
        pads=[
            Pad("U1", "1", "+3V3", "TopLayer", 10.0, 10.0, 0.8, 0.8),
            Pad("U1", "2", "GND", "TopLayer", 10.0, 12.0, 0.8, 0.8),
            Pad("U2", "1", "+3V3", "TopLayer", 20.0, 10.0, 0.6, 0.6),
            Pad("U2", "2", "ETH_MDI0_P", "TopLayer", 21.0, 10.0, 0.6, 0.6),
            Pad("U2", "3", "GND", "TopLayer", 20.0, 12.0, 0.6, 0.6),
            Pad("C1", "1", "+3V3", "TopLayer", 18.0, 10.0, 0.6, 0.6),
            Pad("C1", "2", "GND", "TopLayer", 18.0, 12.0, 0.6, 0.6),
        ],
        components=[
            Component("U1", "c1", "TopLayer", 10.0, 11.0, value="AMS1117-3.3"),
            Component("U2", "c2", "TopLayer", 20.5, 11.0, value="RTL8211F"),
            Component(
                "C1", "c3", "TopLayer", 18.0, 11.0, value="10uF X5R", footprint_name="C_0603"
            ),
        ],
    )

    rep = evaluate_board_readiness(board, PowerIntent())
    assert rep == evaluate_board_readiness(board, PowerIntent())
    assert "suggested_autofill" in rep
    assert "hard_missing_count" in rep and "needs_confirmation_count" in rep
    assert rep["needs_confirmation_count"] > 0

    by_key = {(s["category"], s["target"], s["field"]): s for s in rep["suggested_autofill"]}
    assert ("power", "+3V3", "nominal_voltage_v") in by_key
    assert by_key[("power", "+3V3", "nominal_voltage_v")]["value"] == pytest.approx(3.3)
    assert ("power", "+3V3", "max_current_a") in by_key
    assert by_key[("power", "+3V3", "max_current_a")]["value"] == pytest.approx(0.135, rel=0.05)
    assert ("power", "+3V3", "source_refs") in by_key
    assert "U1" in by_key[("power", "+3V3", "source_refs")]["value"]
    assert ("power", "+3V3", "load_refs") in by_key
    assert "U2" in by_key[("power", "+3V3", "load_refs")]["value"]
    assert ("channel", "ETH_MDI0_P", "interface_profile") in by_key
    assert by_key[("channel", "ETH_MDI0_P", "interface_profile")]["value"] == "1000baset"
    assert ("power", "C1", "rated_voltage_v") in by_key


# ---------------------------------------------------------------------------
# 6. SI Crosstalk: Driver IC Supply Rail-Derived v_aggressor_v
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rail_name", "expected_v"), [("VDD_1V8", 1.8), ("+5V", 5.0), ("+3V3", 3.3)]
)
def test_si_crosstalk_infers_v_aggressor_from_driver_io_rail(
    rail_name: str, expected_v: float
) -> None:
    stackup = [
        StackupLayer("L1", 0, "copper", 35e-6),
        StackupLayer("prepreg", 1, "dielectric", 0.15e-3, permittivity=4.2, loss_tangent=0.018),
        StackupLayer("GND", 2, "copper", 35e-6),
    ]
    board = BoardGeometry(
        name=f"xtalk_{rail_name}",
        stackup=stackup,
        nets={
            "GND": NetInfo("GND", is_ground=True),
            rail_name: NetInfo(rail_name, is_power=True),
            "SPI_CLK": NetInfo("SPI_CLK"),
            "SPI_MOSI": NetInfo("SPI_MOSI"),
        },
        traces=[
            TraceSegment("SPI_CLK", "L1", (0.0, 0.0), (30.0, 0.0), 0.18),
            TraceSegment("SPI_MOSI", "L1", (0.0, 0.30), (30.0, 0.30), 0.18),
        ],
        polygons=[CopperPolygon("GND", "GND", _rect(-2.0, -2.0, 32.0, 3.0))],
        pads=[
            Pad("U1", "1", rail_name, "L1", 0.0, 1.0, 0.5, 0.5),
            Pad("U1", "2", "GND", "L1", 0.0, -1.0, 0.5, 0.5),
            Pad("U1", "3", "SPI_MOSI", "L1", 0.0, 0.30, 0.5, 0.5),
            Pad("U1", "4", "SPI_CLK", "L1", 0.0, 0.0, 0.5, 0.5),
        ],
        components=[Component("U1", "c_u1", "L1", 0.0, 0.0, value="CUSTOM_SOC")],
    )

    res = scan_crosstalk(board, ["SPI_CLK"], rise_ps=120, refine=False)
    assert res["v_aggressor_v"] == pytest.approx(expected_v, rel=1e-4)
    assert res["v_aggressor_source"] == "power_tree_derived"
    assert rail_name in res["v_aggressor_basis"]

    seg = res["segments"][0]
    assert seg["v_aggressor_v"] == pytest.approx(expected_v, rel=1e-4)
    assert seg["v_aggressor_source"] == "power_tree_derived"
    assert seg["next_mv"] == pytest.approx(seg["next_pct"] * expected_v * 10.0, rel=1e-4)

    # Explicit v_aggressor_v overrides inferred rail voltage
    explicit = scan_crosstalk(board, ["SPI_CLK"], rise_ps=120, refine=False, v_aggressor_v=2.5)
    assert explicit["v_aggressor_v"] == pytest.approx(2.5)
    assert explicit["v_aggressor_source"] == "user"


# ---------------------------------------------------------------------------
# 7. Real-Board Smoke Test on 5+ Boards from sample_40.json
# ---------------------------------------------------------------------------


def test_real_boards_smoke_from_sample_40() -> None:
    if not SAMPLE_40_PATH.exists():
        pytest.skip("Local calibration sample_40.json not available")

    from eprjphys.adapters import load_board
    from eprjphys.adapters.jlc_schematic import extract_project_pinout
    from eprjphys.adapters.pcb_documents import load_document, pcb_documents

    sample = json.loads(SAMPLE_40_PATH.read_text(encoding="utf-8"))
    by_domain: dict[str, dict] = {}
    for entry in sample.get("calibration_set", []):
        epro2 = REPO_ROOT / entry["answer_key"]
        dom = entry["domain"]
        if dom not in by_domain and epro2.exists():
            by_domain[dom] = entry
        if len(by_domain) >= 6:
            break

    if len(by_domain) < 5:
        pytest.skip("Fewer than 5 real .epro2 boards available locally")

    gnd_catalog_hits = 0
    thermal_watts_boards = 0
    readiness_autofill_boards = 0

    for _dom, entry in sorted(by_domain.items()):
        epro2_path = REPO_ROOT / entry["answer_key"]
        ordinal = entry.get("selected_pcb_ordinal")
        docs = pcb_documents(epro2_path)
        chosen = next((d for d in docs if getattr(d, "ordinal", None) == ordinal), None)
        if chosen is None and docs and isinstance(ordinal, int) and 1 <= ordinal <= len(docs):
            chosen = docs[ordinal - 1]
        board = load_document(epro2_path, chosen) if chosen is not None else load_board(epro2_path)

        # Pass raw PCB board directly with pinout (NO manual caller-side component mutation!)
        pinout = None
        try:
            pinout = extract_project_pinout(epro2_path)
        except Exception:
            pinout = None

        # 1. GND return identification (merges schematic pinout MPN/device metadata internally)
        ident = auto_identify_gnd_noise_setup(board, pinout=pinout)
        ident_dict = ident.to_dict()
        assert ident_dict["primary_gnd_net"]
        assert "aggressor_meta" in ident_dict and "victim_meta" in ident_dict
        assert "split_ground_domains" in ident_dict
        if any(
            m.get("waveform_source")
            in {"datasheet_catalog", "interface_profile", "power_tree_derived"}
            for m in ident_dict["aggressor_meta"].values()
        ) or any(
            m.get("victim_source") == "datasheet_catalog"
            for m in ident_dict["victim_meta"].values()
        ):
            gnd_catalog_hits += 1

        # 2. Thermal catalog auto-estimation (merges schematic pinout internally)
        tcat = thermal_catalog(board, pinout=pinout)
        assert tcat["components"]
        if any((c.get("estimated_dissipation_w") or 0.0) > 0.0 for c in tcat["components"]):
            thermal_watts_boards += 1
        assert any(c.get("part_family") for c in tcat["components"])
        for c in tcat["components"]:
            assert "role" in c and "role_label_zh" in c
            assert "thermal_source" in c and "thermal_basis" in c

        # 3. Readiness suggested_autofill
        rep = evaluate_board_readiness(board, PowerIntent())
        assert "suggested_autofill" in rep
        if rep["suggested_autofill"]:
            readiness_autofill_boards += 1

    assert gnd_catalog_hits >= 4, (
        f"Expected catalog/interface hits on >=4/6, got {gnd_catalog_hits}"
    )
    assert thermal_watts_boards >= 4, f"Expected thermal watts on >=4/6, got {thermal_watts_boards}"
    assert readiness_autofill_boards >= 4, (
        f"Expected readiness autofill on >=4/6, got {readiness_autofill_boards}"
    )


def test_empty_pcb_values_resolved_via_schematic_pinout_in_gnd_and_thermal() -> None:
    """Epro2-style board with empty PCB comp.value resolves catalog MPNs from schematic pinout."""
    board = BoardGeometry(
        name="epro2_empty_pcb_values",
        stackup=_base_4layer_stackup(),
        nets={
            "GND": NetInfo("GND", is_ground=True),
            "+5V": NetInfo("+5V", is_power=True),
            "+3V3": NetInfo("+3V3", is_power=True),
            "$1N100": NetInfo("$1N100"),
            "N_SIG1": NetInfo("N_SIG1"),
            "N_SIG2": NetInfo("N_SIG2"),
        },
        polygons=[
            CopperPolygon("GND", "Inner1_GND", _rect(0.0, 0.0, 50.0, 30.0)),
            CopperPolygon("+3V3", "Inner2_PWR", _rect(0.0, 0.0, 50.0, 30.0)),
        ],
        pads=[
            Pad("J1", "1", "+5V", "TopLayer", 3.0, 15.0, 1.2, 1.2),
            Pad("J1", "2", "GND", "TopLayer", 3.0, 12.0, 1.2, 1.2),
            Pad("U1", "1", "+5V", "TopLayer", 12.0, 16.0, 0.8, 0.8),
            Pad("U1", "2", "GND", "TopLayer", 12.0, 14.0, 0.8, 0.8),
            Pad("U1", "3", "$1N100", "TopLayer", 13.5, 15.0, 0.8, 0.8),
            Pad("L1", "1", "$1N100", "TopLayer", 15.5, 15.0, 1.2, 1.2),
            Pad("L1", "2", "+3V3", "TopLayer", 18.0, 15.0, 1.2, 1.2),
            Pad("U2", "1", "+3V3", "TopLayer", 28.0, 16.0, 0.6, 0.6),
            Pad("U2", "2", "N_SIG1", "TopLayer", 29.0, 16.0, 0.6, 0.6),
            Pad("U2", "3", "GND", "TopLayer", 28.0, 14.0, 0.6, 0.6),
            Pad("U3", "1", "+3V3", "TopLayer", 38.0, 16.0, 0.6, 0.6),
            Pad("U3", "2", "N_SIG2", "TopLayer", 39.0, 16.0, 0.6, 0.6),
            Pad("U3", "3", "GND", "TopLayer", 38.0, 14.0, 0.6, 0.6),
            Pad("C1", "1", "+3V3", "TopLayer", 22.0, 16.0, 1.0, 1.0),
            Pad("C1", "2", "GND", "TopLayer", 22.0, 14.0, 1.0, 1.0),
        ],
        components=[
            Component("J1", "c_j1", "TopLayer", 3.0, 13.5, value=""),
            Component("U1", "c_u1", "TopLayer", 12.5, 15.0, value="", footprint_name="SOT-23-5"),
            Component("L1", "c_l1", "TopLayer", 16.8, 15.0, value=""),
            Component("U2", "c_u2", "TopLayer", 28.5, 15.0, value="", footprint_name="QFN-40"),
            Component("U3", "c_u3", "TopLayer", 38.5, 15.0, value="", footprint_name="MSOP-10"),
            Component("C1", "c_c1", "TopLayer", 22.0, 15.0, value="", footprint_name="CASE-B_3528"),
        ],
        outline=BoardOutline(_rect(0.0, 0.0, 50.0, 30.0)),
    )
    pinout = ProjectPinNetlist(
        project_name="epro2_empty_pcb_values",
        source_kind="jlc_epro2_schematic",
        components=(
            ComponentPinout(
                designator="U1",
                value="a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4",
                symbol="SY8089A1",
                device={"model": "SY8089A1AAC", "title": "SY8089A1"},
            ),
            ComponentPinout(
                designator="U2",
                value="b1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4",
                symbol="RTL8211F",
                device={"model": "RTL8211F-CG", "title": "RTL8211F"},
            ),
            ComponentPinout(
                designator="U3",
                value="c1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4",
                symbol="ADS8329",
                device={"model": "ADS8329IRSAT", "title": "ADS8329"},
            ),
            ComponentPinout(
                designator="C1",
                value="d1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4",
                symbol="TAJB476K010RNJ",
                device={"model": "TAJB476K010RNJ", "value": "47uF"},
            ),
        ),
    )

    # GND Return resolves switcher U1, HS PHY U2, precision ADC victim U3, and tantalum decap C1
    ident = auto_identify_gnd_noise_setup(board, pinout=pinout)
    payload = ident.to_dict()
    agg_by_ref = {a.refdes: a for a in ident.aggressors}
    vic_by_ref = {v.refdes: v for v in ident.victims}
    decaps_by_ref = {d["refdes"]: d for d in payload["decaps"]}

    assert "U1" in agg_by_ref
    assert agg_by_ref["U1"].kind == "switching_power"
    assert agg_by_ref["U1"].fundamental_hz == pytest.approx(1.5e6, rel=1e-3)
    assert agg_by_ref["U1"].waveform_source == "datasheet_catalog"
    assert payload["aggressor_meta"][agg_by_ref["U1"].port_id]["part_family"] == "SY8089A1"

    assert "U2" in agg_by_ref and agg_by_ref["U2"].kind == "high_speed_io"
    assert agg_by_ref["U2"].waveform_source == "interface_profile"
    assert (
        payload["aggressor_meta"][agg_by_ref["U2"].port_id]["part_family"] == "RTL8211F / RTL8211E"
    )

    assert "U3" in vic_by_ref and vic_by_ref["U3"].noise_budget_mv == pytest.approx(2.0)
    assert payload["victim_meta"][vic_by_ref["U3"].port_id]["victim_source"] == "datasheet_catalog"
    assert payload["victim_meta"][vic_by_ref["U3"].port_id]["part_family"] == "ADS8329"

    assert decaps_by_ref["C1"]["decap_source"] == "datasheet_catalog"
    assert decaps_by_ref["C1"]["nominal_nf"] == pytest.approx(47_000.0, rel=1e-3)

    # Thermal catalog resolves part_family, datasheet_ref, role, and watts from pinout
    tcat = thermal_catalog(board, pinout=pinout)
    t_by_ref = {c["ref"]: c for c in tcat["components"]}
    assert t_by_ref["U1"]["role"] == "dcdc" and t_by_ref["U1"]["part_family"] == "SY8089A1"
    assert t_by_ref["U2"]["part_family"] == "RTL8211F / RTL8211E"
    assert t_by_ref["U2"]["estimated_dissipation_w"] == pytest.approx(3.3 * 0.135, rel=0.05)
    assert t_by_ref["U3"]["part_family"] == "ADS8329"
    assert t_by_ref["U3"]["datasheet_ref"]
    assert t_by_ref["U1"]["estimated_dissipation_w"] is not None
    assert t_by_ref["U1"]["estimated_dissipation_w"] > 0.0


def test_thermal_catalog_lazy_epro2_source_path_extraction() -> None:
    """Passing source_path=.epro2 to thermal_catalog lazily extracts schematic MPNs."""
    epro2 = (
        REPO_ROOT
        / ".local"
        / "deeppcb-tasks-100"
        / "027_rtl8156bg_2500m_usb3_eth"
        / "answer-key"
        / "027_rtl8156bg_2500m_usb3_eth.epro2"
    )
    if not epro2.exists():
        pytest.skip("Local .epro2 fixture not available")
    from eprjphys.adapters.pcb_documents import load_document, pcb_documents

    docs = pcb_documents(epro2)
    chosen = next((d for d in docs if getattr(d, "ordinal", None) == 3), docs[-1])
    raw_board = load_document(epro2, chosen)
    tcat = thermal_catalog(raw_board, source_path=epro2)
    by_ref = {c["ref"]: c for c in tcat["components"]}
    assert by_ref["U1"]["part_family"] == "RTL8156BG"
    assert by_ref["U2"]["part_family"] == "AMS1117"
    assert by_ref["U2"]["role"] == "ldo"
    # U2 on 027_rtl8156bg is AMS1117-3.3V (SOT-89-3, theta_ja=110 C/W, theta_ja-only per V1)
    assert by_ref["U2"]["theta_ja"] == pytest.approx(110.0)
    assert by_ref["U2"]["thermal_source"] == "pad_flux"
    assert by_ref["U2"]["pad_heat_only"] is True
    assert by_ref["U2"]["status"]["thermal_model_status"] == "theta_ja_only_no_2r"
    assert any((c.get("estimated_dissipation_w") or 0.0) > 0.0 for c in tcat["components"])
