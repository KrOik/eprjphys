"""Regression tests for Thermal100 integration: V1-V6, 5D status, contacts, and frozen physics."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import shapely as sh

from eprjphys.core.component_catalog import match_component_spec
from eprjphys.core.ir import BoardGeometry, Component, NetInfo, Pad, StackupLayer, Via
from eprjphys.core.thermal_packages import (
    _DATASHEET_2R_OVERRIDES,
    match_package_template,
    resolve_component_thermal_spec,
)
from eprjphys.server.thermal_study import thermal_catalog, thermal_trial
from eprjphys.solvers.thermal_25d import (
    _AIR_K_300K,
    _AIR_NU_300K,
    _AIR_PR,
    STEFAN_BOLTZMANN,
    ThermalMaterialProps,
    _detect_epad_pad,
)
from eprjphys.solvers.thermal_escape import evaluate as evaluate_escape


def _make_grid(board: BoardGeometry, dx: float = 1.0) -> SimpleNamespace:
    xs = np.arange(0.5, 20.0, dx)
    ys = np.arange(0.5, 20.0, dx)
    return SimpleNamespace(
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=dx,
        dy_mm=dx,
        max_grid_cells=500_000,
    )


def test_datasheet_overrides_and_catalog_corrections():
    assert _DATASHEET_2R_OVERRIDES["ISOUSB211"] == (19.0, 13.9, 44.2)
    assert _DATASHEET_2R_OVERRIDES["USB7206"] == (9.0, 1.3, 19.0)
    assert "AD9959" not in _DATASHEET_2R_OVERRIDES
    assert "FT2232" not in _DATASHEET_2R_OVERRIDES

    cat_path = Path("src/eprjphys/core/data/datasheet_catalog.json")
    entries = {e["id"]: e for e in json.loads(cat_path.read_text(encoding="utf-8"))["entries"]}
    assert entries["fet_bsc014n04ls"]["thermal"]["tj_max_c"] == 175.0
    assert entries["fet_irfh7440"]["thermal"]["tj_max_c"] == 175.0
    assert entries["fet_tph1r403nl"]["thermal"]["tj_max_c"] == 150.0


def test_package_mapping_corrections():
    assert (
        match_package_template("QFN-8_L2.0-W2.0-P0.50-TL-EP1.2", pad_count=9).package_family
        == "QFN-2x2-EP"
    )
    assert (
        match_package_template("LFCSP-8_L3.0-W2.0-P0.50-BL-EP1.6", pad_count=9).package_family
        == "DFN-3x2-EP"
    )
    assert (
        match_package_template("TSSOP-8_L3.0-W4.4-P0.65-LS6.4-BL", pad_count=8).package_family
        == "TSSOP-8"
    )
    assert (
        match_package_template("TSSOP-14_L5.0-W4.4-P0.65-LS6.4-BL", pad_count=14).package_family
        == "TSSOP-14"
    )
    assert (
        match_package_template("SOIC-14_L8.7-W3.9-P1.27-LS6.0-BL", pad_count=14).package_family
        == "SOIC-14"
    )
    assert (
        match_package_template("SOD-523_L1.2-W0.8-LS1.6-RD", pad_count=2).package_family
        == "SOD-523"
    )
    sma = match_package_template("SMA_L4.3-W2.6-LS5.2-RD", pad_count=2)
    assert sma.package_family == "DO-214AC"
    assert sma.has_exposed_pad is False


def test_role_classification_and_v3_passive_no_junction():
    board = BoardGeometry(
        name="class_test",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        nets={"GND": NetInfo("GND", is_ground=True), "5V": NetInfo("5V")},
        components=[
            Component(
                "J1",
                "RJ45-TH_HR911130A",
                "Top",
                5,
                5,
                value="HR911130A",
                footprint_name="RJ45-TH_HR911130A",
            ),
            Component("H1", "M3_HOLE", "Top", 2, 2, value="M3", footprint_name="M3_HOLE"),
            Component(
                "TP1", "TESTPOINT_1MM", "Top", 3, 3, value="TP", footprint_name="TESTPOINT_1MM"
            ),
            Component("Q1", "SOT-23-3", "Top", 6, 6, value="SS8050", footprint_name="SOT-23-3"),
            Component("D1", "SMA", "Top", 8, 8, value="SS34", footprint_name="SMA"),
            Component("U1", "SOT-23-6", "Top", 10, 10, value="BL9342", footprint_name="SOT-23-6"),
            Component("U2", "SOT-23-6", "Top", 12, 12, value="RY8411", footprint_name="SOT-23-6"),
            Component(
                "U3", "SOT-23-6", "Top", 14, 14, value="SGM6623YN6G/TR", footprint_name="SOT-23-6"
            ),
            Component(
                "U4",
                "QFN-24_L4.0-W4.0-P0.50-TL-EP",
                "Top",
                16,
                16,
                value="",
                footprint_name="QFN-24_L4.0-W4.0-P0.50-TL-EP",
            ),
        ],
        pads=[
            Pad("D1", "1", "5V", "Top", 7.5, 8, 1.5, 1.5),
            Pad("D1", "2", "GND", "Top", 8.5, 8, 1.5, 1.5),
            Pad("H1", "1", "", "Top", 2, 2, 3.2, 3.2, drill_mm=3.2),
            Pad("TP1", "1", "5V", "Top", 3, 3, 1.0, 1.0),
        ],
    )
    cat = thermal_catalog(board)
    by_ref = {c["ref"]: c for c in cat["components"]}

    # Classification corrections
    assert by_ref["J1"]["role"] == "connector"
    assert by_ref["H1"]["role"] == "non_heat_source"
    assert by_ref["TP1"]["role"] == "non_heat_source"
    assert by_ref["Q1"]["role"] == "bjt"
    assert by_ref["D1"]["role"] == "power_diode"
    assert by_ref["U1"]["role"] == "dcdc"
    assert by_ref["U2"]["role"] == "dcdc"
    assert by_ref["U3"]["role"] == "dcdc"

    # V3: passives / connectors / non-heat-sources never have tj_max_c
    for ref in ("J1", "H1", "TP1"):
        assert by_ref[ref]["tj_max_c"] is None
        assert by_ref[ref]["temp_type"] != "junction"
        assert by_ref[ref]["pad_heat_only"] is True

    # V5: unknown MPN never labeled manufacturer_verified or exact_mpn_verified
    assert by_ref["U4"]["status"]["identity_status"] == "footprint_only_unknown_mpn"
    assert by_ref["U4"]["status"]["thermal_model_status"] != "manufacturer_verified"

    # Five-dimensional status keys present on all entries
    required_dims = {
        "identity_status",
        "power_status",
        "thermal_model_status",
        "temp_limit_status",
        "verification_status",
    }
    for c in cat["components"]:
        assert required_dims.issubset(c["status"].keys())


def test_v1_v2_and_user_manual_preservation_in_trial():
    board = BoardGeometry(
        name="v1_v2_test",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Diel", 1, "dielectric", 1.5e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={"GND": NetInfo("GND", is_ground=True), "5V": NetInfo("5V"), "3V3": NetInfo("3V3")},
        components=[
            Component(
                "U1",
                "ME6211C33M5G-N",
                "Top",
                10,
                10,
                attributes={"Manufacturer Part": "ME6211C33M5G-N"},
                footprint_name="SOT-23-5_L3.0-W1.7-P0.95-LS2.8-BR",
            ),
        ],
        pads=[
            Pad("U1", "1", "5V", "Top", 9.0, 9.5, 0.7, 1.0),
            Pad("U1", "2", "GND", "Top", 10.0, 9.5, 0.7, 1.0),
            Pad("U1", "3", "5V", "Top", 11.0, 9.5, 0.7, 1.0),
            Pad("U1", "4", "", "Top", 9.0, 10.5, 0.7, 1.0),
            Pad("U1", "5", "3V3", "Top", 11.0, 10.5, 0.7, 1.0),
        ],
    )
    # A reference theta_JA does not convert the default heated area into a 2R model.
    res = thermal_trial(
        board,
        {
            "dx_mm": 1.0,
            "mesh_check": False,
            "devices": [{"refdes": "U1", "dissipation_w": 0.1}],
        },
        lambda pitch: _make_grid(board, pitch),
    )
    (row,) = res["devices"]
    assert row["pad_heat_only"] is False
    assert row["heat_source_kind"] == "component_area"
    assert row["temperature_kind"] == "board_only"
    assert row["junction_temp_c"] is None
    assert row["margin_c"] is None
    assert row["status"]["thermal_model_status"] == "theta_ja_only_no_2r"
    assert row["status"]["power_status"] == "user_manual"
    assert "dissipation_w" in row["user_manual_fields"]

    # User manual 2R override is preserved and never overwritten
    res_manual = thermal_trial(
        board,
        {
            "dx_mm": 1.0,
            "mesh_check": False,
            "devices": [
                {
                    "refdes": "U1",
                    "dissipation_w": 0.1,
                    "theta_jb_c_per_w": 35.0,
                    "theta_jc_c_per_w": 80.0,
                    "thermal_model_source": "Lab measurement #42",
                }
            ],
        },
        lambda pitch: _make_grid(board, pitch),
    )
    (row_m,) = res_manual["devices"]
    assert row_m["pad_heat_only"] is False
    assert row_m["theta_jb"] == 35.0
    assert row_m["theta_jc"] == 80.0
    assert row_m["status"]["thermal_model_status"] == "user_manual"
    assert "theta_jb_c_per_w" in row_m["user_manual_fields"]
    assert "theta_jc_c_per_w" in row_m["user_manual_fields"]


def test_epad_3_4_pin_power_tab_and_2pin_sma_exclusion():
    # SOT-223 (4 pads: 3 leads + 1 large VOUT tab) MUST detect the tab
    sot223_pads = [
        Pad("U1", "1", "GND", "Top", 0.0, 0.0, 0.9, 1.5),
        Pad("U1", "2", "VOUT", "Top", 2.3, 0.0, 0.9, 1.5),
        Pad("U1", "3", "VIN", "Top", 4.6, 0.0, 0.9, 1.5),
        Pad("U1", "4", "VOUT", "Top", 2.3, 6.0, 3.2, 1.8),
    ]
    tab = _detect_epad_pad(sot223_pads)
    assert tab is not None
    assert tab.pin == "4"
    assert tab.net == "VOUT"

    # 2-pin SMA diode MUST NOT detect an EPAD
    sma_pads = [
        Pad("D1", "1", "SW", "Top", 0.0, 0.0, 1.8, 1.5),
        Pad("D1", "2", "VOUT", "Top", 4.0, 0.0, 1.8, 1.5),
    ]
    assert _detect_epad_pad(sma_pads) is None


def test_thermal_escape_supports_non_gnd_power_tab():
    vout_tab = Pad("U1", "4", "VOUT", "front", 0, 0, 3.5, 2.5)
    plane = sh.box(-5, -5, 5, 5)
    vias = [Via("VOUT", x, 0, 0.3, 0.6, "front", "rear") for x in (-0.6, 0.6)]
    atlas = SimpleNamespace(
        layers=["front", "rear"],
        spans={"VOUT": [(v, ["front", "rear"]) for v in vias]},
        z={"front": 0.0, "rear": 1.6},
        solid=lambda *_: plane,
        plane=lambda *_: plane,
    )
    ctx = SimpleNamespace(
        board=SimpleNamespace(stackup=[], pads=[vout_tab]),
        parts={"U1": SimpleNamespace(kind="power_converter")},
        copper=atlas,
        grounds_for=lambda ref: [],
        function=lambda p: "EP",
    )
    rows = evaluate_escape(ctx)
    assert len(rows) == 1
    assert rows[0]["net"] == "VOUT"
    assert rows[0]["is_ground_net"] is False
    assert rows[0]["connected_count"] == 2
    assert rows[0]["status"] == "pass"


def test_f3_regressions_v5_suffix_bjt_and_power_prior():
    # 1. Family-matched part without exact MPN/suffix must NOT claim suffix_verified_operating
    c_fam = Component("Q1", "DFN-5x6", "Top", 0, 0, value="BSC059N04", footprint_name="DFN-5x6")
    spec = match_component_spec(component=c_fam)
    resolved = resolve_component_thermal_spec(
        c_fam.footprint_name, spec_match=spec, component=c_fam
    )
    assert resolved is not None
    assert resolved.identity_status != "exact_mpn_verified"
    assert resolved.temp_limit_status != "suffix_verified_operating"

    # 2. SS8550W (with suffix W) classified as bjt, NOT mosfet
    board = BoardGeometry(
        name="f3_reg",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        nets={"GND": NetInfo("GND", is_ground=True), "3V3": NetInfo("3V3")},
        components=[
            Component("Q1", "SOT-323", "Top", 2, 2, value="SS8550W", footprint_name="SOT-323"),
            Component("U1", "LQFP-48", "Top", 10, 10, value="STM32F405", footprint_name="LQFP-48"),
        ],
        pads=[
            Pad("U1", "1", "3V3", "Top", 9, 10, 0.5, 0.5),
            Pad("U1", "2", "GND", "Top", 11, 10, 0.5, 0.5),
        ],
    )
    cat = thermal_catalog(board)
    by_ref = {c["ref"]: c for c in cat["components"]}
    assert by_ref["Q1"]["role"] == "bjt"
    # 3. Non-exact MPN IC must NOT have datasheet_catalog/high power
    assert not (
        by_ref["U1"]["power_source"] == "datasheet_catalog"
        and by_ref["U1"]["power_confidence"] == "high"
    )


def test_frozen_physics_boundary_constants_unchanged():
    props = ThermalMaterialProps()
    assert props.k_cu_w_per_mk == pytest.approx(385.0)
    assert props.k_fr4_xy_w_per_mk == pytest.approx(0.8)
    assert props.k_fr4_z_w_per_mk == pytest.approx(0.3)
    assert props.emissivity == pytest.approx(0.85)
    assert pytest.approx(5.670374419e-8) == STEFAN_BOLTZMANN
    assert pytest.approx(1.589e-5) == _AIR_NU_300K
    assert pytest.approx(0.0263) == _AIR_K_300K
    assert pytest.approx(0.707) == _AIR_PR
