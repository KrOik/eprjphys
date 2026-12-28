"""Comprehensive unit tests for Foundation Catalog & Core Recognition (Stage 2A)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from eprjphys.adapters import topology as topo_adapter
from eprjphys.adapters.pcb_documents import PCBSource
from eprjphys.core.capacitor_derating import (
    derate_capacitor,
    is_non_mlcc_dielectric,
    resolve_capacitor_derating,
)
from eprjphys.core.component_catalog import (
    ComponentSpecMatch,
    ProvenanceField,
    catalog_entries,
    catalog_summary,
    lookup_aggressor_spec,
    lookup_esd_spec,
    lookup_load_spec,
    lookup_passive_spec,
    lookup_regulator_spec,
    lookup_thermal_spec,
    lookup_victim_spec,
    make_provenance,
    match_component_spec,
)
from eprjphys.core.intent_presets import get_intent_presets_payload
from eprjphys.core.ir import BoardGeometry, Component
from eprjphys.core.net_classification import guess_voltage_from_net_name
from eprjphys.core.passive_fields import (
    NON_MLCC_DIELECTRICS,
    PACKAGE_CAP_RL,
    bias_factor,
    capacitor_fields,
    ferrite_bead_fields,
    inductor_fields,
    package_cap_rl,
)
from eprjphys.core.pinout import ProjectPinNetlist
from eprjphys.core.thermal_packages import (
    match_package_template,
    resolve_component_thermal_spec,
)

# ---------------------------------------------------------------------------
# 1. Catalog Integrity & Provenance Contract
# ---------------------------------------------------------------------------


def test_catalog_integrity_and_zero_fabricated_metadata() -> None:
    entries = catalog_entries()
    summary = catalog_summary()
    assert len(entries) >= 180
    assert summary["total_entries"] == len(entries)
    assert summary["schema_version"] == "1.0"

    seen_ids: set[str] = set()
    for entry in entries:
        eid = entry["id"]
        assert eid not in seen_ids, f"Duplicate catalog id: {eid}"
        seen_ids.add(eid)
        assert entry["part_family"].strip()
        assert entry["manufacturer"].strip()
        assert entry["category"].strip()
        assert isinstance(entry["roles"], list) and len(entry["roles"]) >= 1
        assert entry["datasheet_ref"].strip(), f"Missing datasheet_ref on {eid}"
        assert entry["source_url"].strip(), f"Missing source_url on {eid}"
        assert entry["verification_level"] in {
            "datasheet_verified",
            "family_datasheet_verified",
        }
        # Every regex must compile cleanly
        compiled = re.compile(entry["mpn_regex"], re.I)
        # Every declared alias must match its own entry's regex
        for alias in entry.get("aliases", ()):
            assert compiled.search(alias), f"Alias {alias!r} failed regex on {eid}"
        # Zero null values stuffed into electrical params (omission policy)
        for k, v in (entry.get("electrical") or {}).items():
            assert v is not None, f"Null fabricated param {k!r} in {eid}"


def test_provenance_helper_contract() -> None:
    p = make_provenance(580.0, "datasheet_catalog", "high", "TI TPS563201 (SLVSD93)")
    assert p == {
        "value": 580.0,
        "source": "datasheet_catalog",
        "confidence": "high",
        "basis": "TI TPS563201 (SLVSD93)",
    }
    pf = ProvenanceField(3.3, "schematic_divider", "high", "R1/R2 divider")
    assert pf.to_dict()["value"] == 3.3
    with pytest.raises(ValueError, match="Invalid confidence"):
        make_provenance(1.0, "heuristic_default", "bogus", "bad")


# ---------------------------------------------------------------------------
# 2. Anti-Misclassification & Specificity Ranking
# ---------------------------------------------------------------------------


def test_anti_misclassification_guards() -> None:
    # MP20051 is a 1A LDO, NOT a buck converter
    m_mp20051 = match_component_spec(refdes="U1", mpn="MP20051DQ-LF-Z")
    assert m_mp20051 is not None
    assert m_mp20051.category == "ldo"
    assert m_mp20051.topology == "ldo"
    assert lookup_regulator_spec(mpn="MP20051DQ-LF-Z").topology == "ldo"

    # HE9073 is a 500mA LDO, NOT a buck converter
    m_he9073 = match_component_spec(refdes="U2", mpn="HE9073A33M5R")
    assert m_he9073 is not None
    assert m_he9073.category == "ldo"
    assert m_he9073.topology == "ldo"

    # 662K marking is XC6206 3.3V LDO on U*, NOT a MOSFET — and NOT matched on R* resistor
    m_662k = match_component_spec(refdes="U3", value="662K")
    assert m_662k is not None
    assert m_662k.category == "ldo"
    assert m_662k.topology == "ldo"
    assert m_662k.params["vout_v"] == pytest.approx(3.3)
    assert match_component_spec(refdes="R15", value="662K") is None

    # MP1907 is a 100V half-bridge gate driver, NOT a buck regulator
    m_mp1907 = match_component_spec(refdes="U4", mpn="MP1907GQ-Z")
    assert m_mp1907 is not None
    assert m_mp1907.category == "motor_gate_driver"
    assert m_mp1907.topology == "half_bridge_gate_driver"
    assert lookup_regulator_spec(mpn="MP1907GQ-Z") is None
    assert lookup_aggressor_spec(mpn="MP1907GQ-Z") is not None

    # G4812S is PoE+ Ethernet magnetics, NOT a DC/DC converter
    m_g4812s = match_component_spec(refdes="T1", mpn="G4812S")
    assert m_g4812s is not None
    assert m_g4812s.category == "passive_inductor"
    assert m_g4812s.topology == "eth_magnetics"
    assert lookup_regulator_spec(mpn="G4812S") is None
    assert lookup_passive_spec(mpn="G4812S") is not None

    # STC8H* is an MCU, NOT a TVS diode or clock
    m_stc8h = match_component_spec(refdes="U5", mpn="STC8H1K17-36I-QFN20")
    assert m_stc8h is not None
    assert m_stc8h.category == "mcu_soc"
    assert lookup_esd_spec(mpn="STC8H1K17-36I-QFN20") is None
    assert lookup_load_spec(mpn="STC8H1K17-36I-QFN20") is not None


def test_specificity_ranking_exact_variant_beats_prefix() -> None:
    # SY8089A1 is 1.5 MHz whereas SY8089 is 1.0 MHz
    m_a1 = match_component_spec(mpn="SY8089A1AAC")
    m_base = match_component_spec(mpn="SY8089AAC")
    assert m_a1 is not None and m_a1.entry_id == "buck_sy8089a1"
    assert m_a1.params["fsw_khz"] == pytest.approx(1500.0)
    assert m_base is not None and m_base.entry_id == "buck_sy8089"
    assert m_base.params["fsw_khz"] == pytest.approx(1000.0)


def test_specialized_lookup_helpers_and_component_object() -> None:
    assert lookup_regulator_spec(mpn="TPS563201DDCR").params["fsw_khz"] == pytest.approx(580.0)
    assert lookup_load_spec(mpn="STM32F407VGT6").params["i_typ_a"] == pytest.approx(0.059)
    assert lookup_victim_spec(mpn="OPA333AIDBVR") is not None
    assert lookup_esd_spec(mpn="TPD4E05U06").params["cj_pf"] == pytest.approx(0.42)
    assert lookup_passive_spec(mpn="BLM18PG121SN1").params["z_100mhz_ohm"] == pytest.approx(120.0)
    assert lookup_thermal_spec(mpn="AMS1117-3.3").thermal["tj_max_c"] == pytest.approx(125.0)

    comp = Component(
        "U9",
        "IC",
        "Top",
        0.0,
        0.0,
        value="TPS5430DDAR",
        footprint_name="ESOP-8",
        attributes={"Manufacturer Part": "TPS5430DDAR"},
    )
    m = match_component_spec(component=comp)
    assert isinstance(m, ComponentSpecMatch)
    assert m.entry_id == "buck_tps5430"
    prov = m.provenance("fsw_khz")
    assert prov["value"] == pytest.approx(500.0)
    assert prov["source"] == "datasheet_catalog"
    assert prov["confidence"] == "high"
    assert "TPS5430" in prov["basis"]


# ---------------------------------------------------------------------------
# 3. Passive Fields: Unified PACKAGE_CAP_RL, MLCC MPNs, Bulk Caps, Beads, Inductors
# ---------------------------------------------------------------------------


def test_package_cap_rl_single_source_of_truth() -> None:
    for pkg in ("0201", "0402", "0603", "0805", "1206", "1210", "1812", "2220"):
        esl_nh, esr_mohm = PACKAGE_CAP_RL[pkg]
        assert esl_nh > 0.0 and esr_mohm > 0.0
    for bulk_pkg in ("CAP-TH", "RADIAL", "CASE-A", "CASE-B", "CASE-C", "CASE-D", "SMD-D6.3"):
        esl_nh, esr_mohm = PACKAGE_CAP_RL[bulk_pkg]
        assert esl_nh >= 1.5 and esr_mohm >= 100.0
    assert package_cap_rl("0402") == (0.40, 25.0)
    assert package_cap_rl("CASE-B") == (2.20, 1200.0)


@pytest.mark.parametrize(
    ("mpn", "exp_f", "exp_v", "exp_diel", "exp_pkg"),
    [
        ("GRM155R71H104KE14D", 100e-9, 50.0, "X7R", "0402"),
        ("GRM155R6YA225KE11D", 2.2e-6, 35.0, "X5R", "0402"),
        ("CL10A226MQ8NRNC", 22e-6, 6.3, "X5R", "0603"),
        ("CC0603KRX7R9BB104", 100e-9, 50.0, "X7R", "0603"),
        ("C1608X7R1H104K080AA", 100e-9, 50.0, "X7R", "0603"),
        ("LMK105BJ105KV-F", 1e-6, 10.0, "X5R", "0402"),
        ("0805B104K500NT", 100e-9, 50.0, "X7R", "0805"),
        ("06031C472K4T2A", 4.7e-9, 100.0, "X7R", "0603"),
        ("04023D105KAT2A", 1e-6, 25.0, "X5R", "0402"),
        ("TAJB476K010RNJ", 47e-6, 10.0, "TANTALUM", "CASE-B"),
        ("KM107M035E11RR", 100e-6, 35.0, "AL_ELEC", "CAP-TH"),
        ("SPZ1VM101E08O00RAXXX", 100e-6, 35.0, "POLYMER", "POLYMER-D"),
    ],
)
def test_mlcc_and_tantalum_mpn_decoders(
    mpn: str, exp_f: float, exp_v: float, exp_diel: str, exp_pkg: str
) -> None:
    comp = Component("C1", "C", "Top", 0.0, 0.0, value="", attributes={"MPN": mpn})
    cf = capacitor_fields(comp)
    assert cf.nominal == pytest.approx(exp_f)
    assert cf.rated == pytest.approx(exp_v)
    assert cf.dielectric == exp_diel
    assert cf.package == exp_pkg
    model = cf.model(bias_v=3.3)
    assert model is not None
    assert model["nominal_f"] == pytest.approx(exp_f)
    if exp_diel in {"AL_ELEC", "TANTALUM", "POLYMER"}:
        assert "bias_curve" not in model


def test_polymer_and_electrolytic_mpn_preserve_radial_footprint() -> None:
    poly = Component(
        "C12",
        "C",
        "Top",
        0.0,
        0.0,
        value="SPZ1VM101E08O00RAXXX",
        footprint_name="CAP-TH_BD6.3-P2.50-D0.6-FD",
    )
    cf_poly = capacitor_fields(poly)
    assert cf_poly.nominal == pytest.approx(100e-6)
    assert cf_poly.rated == pytest.approx(35.0)
    assert cf_poly.dielectric == "POLYMER"
    assert cf_poly.package == "RADIAL-D6.3"
    m_poly = cf_poly.model(bias_v=12.0)
    assert m_poly is not None
    assert m_poly["esr_ohm"] <= 0.04
    assert "bias_curve" not in m_poly

    elec = Component(
        "C13",
        "C",
        "Top",
        0.0,
        0.0,
        value="",
        footprint_name="CAP-TH_BD6.3-P2.50-D0.6-FD",
        attributes={"MPN": "KM107M035E11RR"},
    )
    cf_elec = capacitor_fields(elec)
    assert cf_elec.nominal == pytest.approx(100e-6)
    assert cf_elec.rated == pytest.approx(35.0)
    assert cf_elec.dielectric == "AL_ELEC"
    assert cf_elec.package == "RADIAL-D6.3"
    m_elec = cf_elec.model(bias_v=12.0)
    assert m_elec is not None
    assert m_elec["esr_ohm"] == pytest.approx(0.4)
    assert "bias_curve" not in m_elec


@pytest.mark.parametrize(
    ("value", "fp", "desc", "exp_diel", "exp_pkg"),
    [
        ("470uF 25V", "CAP-TH_BD8.0-P3.50-D0.6-FD", "", "AL_ELEC", "RADIAL-D8.0"),
        ("100uF 16V", "CM D(6.3*5.4)", "", "AL_ELEC", "SMD-D6.3"),
        ("220uF 16V", "CAP-SMD_BD6.3-L6.6-W6.6-LS7.6-FD-1", "", "AL_ELEC", "SMD-D6.3"),
        ("47uF 10V", "CASE-B_3528", "", "TANTALUM", "CASE-B"),
        ("100uF 16V", "CAP-SMD_L7.3-W4.3-R-RD", "固态聚合物电容", "POLYMER", "POLYMER-D"),
        ("47uF 35V", "CAP-D5.0-F2.0", "", "AL_ELEC", "RADIAL-D5.0"),
    ],
)
def test_bulk_capacitors_modeled_not_none(
    value: str, fp: str, desc: str, exp_diel: str, exp_pkg: str
) -> None:
    comp = Component(
        "C10",
        "C",
        "Top",
        0.0,
        0.0,
        value=value,
        footprint_name=fp,
        attributes={"Description": desc} if desc else {},
    )
    cf = capacitor_fields(comp)
    assert cf.dielectric == exp_diel
    assert cf.package == exp_pkg
    model = cf.model(bias_v=5.0)
    assert model is not None
    assert model["dielectric"] == exp_diel
    assert "bias_curve" not in model
    assert model["esr_ohm"] >= 0.03
    assert model["esl_h"] >= 1.5e-9


def test_ferrite_bead_and_inductor_helpers() -> None:
    fb_comp = Component(
        "FB1",
        "FB",
        "Top",
        0.0,
        0.0,
        value="BLM18PG121SN1",
        footprint_name="L0603",
        attributes={"MPN": "BLM18PG121SN1D"},
    )
    fb = ferrite_bead_fields(fb_comp)
    assert fb is not None
    assert fb.source == "datasheet_catalog"
    assert fb.z_100mhz_ohm == pytest.approx(120.0)
    assert fb.dcr_ohm == pytest.approx(0.050)
    assert fb.i_rated_a == pytest.approx(2.0)
    assert fb.esl_nh is not None and fb.esl_nh > 100.0

    ind_comp = Component(
        "L1",
        "L",
        "Top",
        0.0,
        0.0,
        value="2.2uH",
        footprint_name="IND-SMD_L2.0-W1.6",
        attributes={"MPN": "DFE201612E-2R2M=P2"},
    )
    ind = inductor_fields(ind_comp)
    assert ind is not None
    assert ind.source == "datasheet_catalog"
    assert ind.inductance_h == pytest.approx(2.2e-6)
    assert ind.dcr_ohm == pytest.approx(0.116)
    assert ind.i_sat_a == pytest.approx(2.4)
    assert ind.i_rms_a == pytest.approx(1.8)


# ---------------------------------------------------------------------------
# 4. Non-MLCC Capacitor Derating
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("diel", ["AL_ELEC", "TANTALUM", "POLYMER", "C0G", "NP0", "FILM"])
def test_non_mlcc_derating_zero_bias_collapse(diel: str) -> None:
    assert diel in NON_MLCC_DIELECTRICS
    assert is_non_mlcc_dielectric(diel)
    assert bias_factor(diel, "0402", 0.8) == pytest.approx(1.0)

    comp = Component(
        "C20", "C", "Top", 0.0, 0.0, value=f"100uF 16V {diel}", footprint_name="CAP-TH"
    )
    res = derate_capacitor(comp, 100e-6, 12.0)
    assert res["effective_f"] == pytest.approx(100e-6)

    spec_res = resolve_capacitor_derating(
        comp,
        100e-6,
        12.0,
        model_spec={
            "nominal_f": 100e-6,
            "rated_v": 16.0,
            "dielectric": diel,
            "esr_ohm": 0.3,
            "esl_h": 5e-9,
        },
    )
    assert spec_res["effective_f"] == pytest.approx(100e-6)
    assert spec_res["factors"]["bias"] == pytest.approx(1.0)
    assert spec_res["overvoltage"] is False


def test_mlcc_x5r_still_derates_under_dc_bias() -> None:
    comp = Component("C21", "C", "Top", 0.0, 0.0, value="10uF 6.3V X5R", footprint_name="0402")
    res = derate_capacitor(comp, 10e-6, 3.3)
    assert 0.0 < res["effective_f"] < 10e-6


# ---------------------------------------------------------------------------
# 5. Thermal Packages: Corpus Footprints & Datasheet-Layered Resolution
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fp", "expected"),
    [
        ("SOT-25-5_L3.0-W1.8-P0.95-LS3.0-BR", "SOT-23-5"),
        ("SSOP-20_L7.5-W5.2-P0.65-LS8.0-BL", "TSSOP-16"),
        ("UFQFPN-48_L7.0-W7.0-P0.50-BL-EP", "QFN-7x7-EP"),
        ("UFQFPN-32_L5.0-W5.0-P0.50-BL-EP3.5", "QFN-5x5-EP"),
        ("LFCSP-8_L3.0-W2.0-P0.50-BL-EP", "DFN-3x2-EP"),
        ("QFN16C_2X2", "QFN-2x2-EP"),
        ("eLQFP-100", "LQFP-100-EP"),
        ("LQFP-100", "LQFP-100"),
        ("ECLGA-10_L3.0-W3.0-P0.65-TL", "LGA-14"),
        ("TO-92-3_L4.9-W3.7-P1.27-L", "TO-92"),
        ("SOD-323", "SOD-323"),
        ("DO-214AC_L4.3-W2.7-LS5.3-RD", "DO-214AC"),
        ("SMB_L4.6-W3.6-LS5.3-BI", "DO-214AA"),
        ("SMC_L6.9-W5.9-LS7.9-RD", "DO-214AB"),
    ],
)
def test_corpus_footprint_aliases_matched(fp: str, expected: str) -> None:
    tpl = match_package_template(fp)
    assert tpl is not None, f"Failed to match footprint {fp!r}"
    assert tpl.package_family == expected


def test_resolve_component_thermal_spec_layers_datasheet_over_jedec() -> None:
    spec = match_component_spec(mpn="AMS1117-3.3")
    assert spec is not None
    resolved = resolve_component_thermal_spec("SOT-223-3_L6.5-W3.4", pad_count=4, spec_match=spec)
    assert resolved is not None
    assert resolved.package_family == "SOT-223"
    assert resolved.theta_ja_c_per_w == pytest.approx(90.0)
    assert resolved.tj_max_c == pytest.approx(125.0)
    assert resolved.source == "datasheet_catalog"
    assert resolved.theta_ja_provenance["source"] == "datasheet_catalog"
    assert resolved.theta_jb_c_per_w == pytest.approx(15.0)

    fallback = resolve_component_thermal_spec("QFN-24_L4.0-W4.0-P0.50-EP", pad_count=25)
    assert fallback is not None
    assert fallback.source == "package_template"
    assert fallback.theta_ja_provenance["source"] == "package_template"


# ---------------------------------------------------------------------------
# 6. Net Classification: Compact/Dot/Negative Voltage Parsing & Signal Guards
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("net", "expected"),
    [
        ("VDD33", 3.3),
        ("VCC33", 3.3),
        ("VDD_33", 3.3),
        ("VCC_33", 3.3),
        ("VDD09", 0.9),
        ("VCC12", 12.0),
        ("VCC3.3", 3.3),
        ("VDD_1.8", 1.8),
        ("V3V3", 3.3),
        ("V1V8", 1.8),
        ("V5V0", 5.0),
        ("VBUS_5V", 5.0),
        ("VDD_1V2", 1.2),
        ("-5V", -5.0),
        ("-12V", -12.0),
        ("VEE_N12V", -12.0),
        ("AVSS_N5V", -5.0),
        ("VEE_-15V", -15.0),
        ("VIN5V", 5.0),
        # Negative signal-net tests: MUST return None
        ("GPIO33", None),
        ("CAN12", None),
        ("LED33", None),
        ("NET12", None),
        ("PA12", None),
        ("VIN2", None),
        ("REV1.2", None),
        ("VDD_CPU_BIG1_S0", None),
    ],
)
def test_guess_voltage_compact_dot_negative_and_signal_guards(
    net: str, expected: float | None
) -> None:
    got = guess_voltage_from_net_name(net)
    if expected is None:
        assert got is None, f"False positive voltage {got} on signal net {net!r}"
    else:
        assert got == pytest.approx(expected), f"Net {net!r}: expected {expected}, got {got}"


# ---------------------------------------------------------------------------
# 7. Intent Presets Confirmed Datasheet Bug Fixes
# ---------------------------------------------------------------------------


def test_intent_presets_datasheet_bug_fixes() -> None:
    payload = get_intent_presets_payload()
    regs = {x["id"]: x["params"] for x in payload["categories"]["regulators"]}
    loads = {x["id"]: x["params"] for x in payload["categories"]["loads"]}
    series = {x["id"]: x["params"] for x in payload["categories"]["series_links"]}
    caps = {x["id"]: x["params"] for x in payload["categories"]["capacitors"]}

    # Active Iq (not shutdown current!)
    assert regs["reg_buck_tps5430"]["quiescent_current_a"] == pytest.approx(3.0e-3)
    assert regs["reg_buck_tps54331"]["quiescent_current_a"] == pytest.approx(110e-6)
    assert regs["reg_buck_lm2596s"]["quiescent_current_a"] == pytest.approx(5.0e-3)
    assert regs["reg_buck_tps563201"]["quiescent_current_a"] == pytest.approx(380e-6)
    assert regs["reg_buck_mp2315"]["quiescent_current_a"] == pytest.approx(180e-6)
    assert regs["reg_boost_tps61022"]["package"] == "VQFN-7 RWU"

    # Realistic single-die / datasheet load currents
    assert 0.05 <= loads["load_ddr4_x16"]["current_a"] <= 0.08
    assert 0.13 <= loads["load_ddr4_x16"]["i_peak_a"] <= 0.18
    assert 0.10 <= loads["load_gbe_phy_rtl8211f"]["current_a"] <= 0.15
    assert loads["load_stm32f407"]["current_a"] == pytest.approx(0.059)
    assert loads["load_stm32f407"]["i_peak_a"] == pytest.approx(0.084)

    # Nonzero effective ESL on ferrite beads & CMCs
    for pid in (
        "series_fb_blm15pd121sn1",
        "series_fb_blm15px121sn1",
        "series_fb_blm18pg121sn1",
        "series_fb_blm18pg471sn1",
        "series_fb_blm18ag601sn1",
        "series_fb_blm21pg221sn1",
        "series_fb_blm21pg331sn1",
        "series_fb_mpz1608s221a",
        "series_cmc_acm2012_900",
        "series_cmc_dlw21sn900",
    ):
        assert series[pid]["esl_nh"] > 0.0, f"{pid} should have nonzero inductive ESL"

    # Realistic 0402 10uF X5R ESR near SRF (5-20 mOhm)
    assert 5.0 <= caps["cap_0402_10uf_x5r_6v3"]["esr_mohm"] <= 20.0


# ---------------------------------------------------------------------------
# 8. adapters/topology.py Empty board_id Bug Fix
# ---------------------------------------------------------------------------


def test_topology_sources_never_passes_empty_string_board_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    archive = tmp_path / "multi_pcb.epro2"
    archive.write_bytes(b"PK\x05\x06" + b"\x00" * 18)

    docs = (
        PCBSource(
            ordinal=0,
            document_uuid="uuid-1",
            title="MainPCB",
            board_id="",
            member="PCB/uuid-1.epcb",
            components=42,
            pad_nets=120,
        ),
        PCBSource(
            ordinal=1,
            document_uuid="uuid-2",
            title="SubPCB",
            board_id="board-2",
            member="PCB/uuid-2.epcb",
            components=5,
            pad_nets=10,
        ),
    )
    captured: dict[str, object] = {}

    monkeypatch.setattr(topo_adapter, "pcb_documents", lambda _p: docs)
    monkeypatch.setattr(topo_adapter, "load_document", lambda _p, d: BoardGeometry(d.title))

    def fake_extract(path, *, board=None, include_pcb_parity=False, schematic_board=None):
        captured["schematic_board"] = schematic_board
        return ProjectPinNetlist(
            source_kind="jlc_project", project_name="multi", components=(), nets=()
        )

    monkeypatch.setattr(topo_adapter, "extract_project_pinout", fake_extract)

    pins, board = topo_adapter.topology_sources(archive)
    assert board is not None and board.name == "MainPCB"
    assert captured["schematic_board"] is None
    assert any("2 张 PCB" in w for w in pins.parse_warnings)

    # Non-empty board_id is still forwarded cleanly
    topo_adapter.topology_sources(archive, document_uuid="uuid-2")
    assert captured["schematic_board"] == "board-2"
