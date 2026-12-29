"""Thermal IC package 2R template and offline package library tests."""

from __future__ import annotations

import importlib.util
import json
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest

from eprjphys.core.thermal_packages import (
    _PACKAGE_TEMPLATES,
    PACKAGE_TEMPLATES,
    PackageThermalTemplate,
    _normalize_key,
    estimate_power_dissipation_note,
    get_package_template,
    list_package_templates,
    match_package_template,
)

pytestmark = pytest.mark.numerical


# ===========================================================================
# Source: test_thermal_packages.py
# ===========================================================================

_REQUIRED_FAMILIES: tuple[str, ...] = (
    # Small signal / LDO
    "SOT-23-3",
    "SOT-23-5",
    "SOT-23-6",
    "SC-70",
    "SOT-89",
    "SOT-223",
    "SOD-123",
    # Standard & EPAD SO / TSSOP
    "SOIC-8",
    "SOIC-16",
    "SOP-8-EP",
    "MSOP-8",
    "MSOP-8-EP",
    "TSSOP-16",
    "TSSOP-20-EP",
    # QFN / DFN with EPAD
    "QFN-3x3-EP",
    "QFN-4x4-EP",
    "QFN-5x5-EP",
    "QFN-7x7-EP",
    "DFN-2x2-EP",
    "DFN-3x3-EP",
    "DFN-5x6-EP",
    # Power Tabs
    "TO-252",
    "TO-263",
    "TO-220",
    # High-pin MCU / SoC
    "LQFP-32",
    "LQFP-48",
    "LQFP-64",
    "LQFP-100",
    "LQFP-144",
    "BGA-64",
    "BGA-100",
    "BGA-256",
)


def test_required_package_families_present() -> None:
    for family in _REQUIRED_FAMILIES:
        assert family in PACKAGE_TEMPLATES, f"Missing required package family {family!r}"
        tpl = get_package_template(family)
        assert tpl.package_family == family


def test_template_immutability_and_properties() -> None:
    tpl = get_package_template("QFN-4x4-EP")
    assert isinstance(tpl, PackageThermalTemplate)
    assert tpl.body_area_mm2 == pytest.approx(16.0)
    assert tpl.epad_area_mm2 == pytest.approx(16.0 * tpl.epad_ratio)
    with pytest.raises(FrozenInstanceError):
        tpl.theta_jb_c_per_w = 1.0  # type: ignore[misc]


def test_all_templates_physical_sanity() -> None:
    templates = list_package_templates()
    assert len(templates) >= len(_REQUIRED_FAMILIES)

    for tpl in templates:
        assert tpl.theta_jb_c_per_w > 0.0
        assert tpl.theta_jc_top_c_per_w > 0.0
        assert tpl.theta_ja_ref_c_per_w > 0.0
        # Junction-to-board resistance must be strictly lower than 2s2p junction-to-ambient
        assert tpl.theta_jb_c_per_w < tpl.theta_ja_ref_c_per_w, tpl.package_family
        length_mm, width_mm = tpl.body_size_mm
        assert length_mm > 0.0 and width_mm > 0.0
        assert tpl.body_area_mm2 == pytest.approx(length_mm * width_mm)
        if tpl.has_exposed_pad:
            assert 0.0 < tpl.epad_ratio <= 1.0
            assert tpl.epad_area_mm2 > 0.0
        else:
            assert tpl.epad_ratio == 0.0
            assert tpl.epad_area_mm2 == 0.0
        assert 100.0 <= tpl.default_tj_max_c <= 175.0
        assert tpl.source_note.strip() != ""


def test_physical_thermal_ordering_trends() -> None:
    # Exposed pad packages have much lower theta_jb than non-EPAD counterparts
    assert get_package_template("SOP-8-EP").theta_jb_c_per_w < (
        get_package_template("SOIC-8").theta_jb_c_per_w * 0.5
    )
    assert get_package_template("MSOP-8-EP").theta_jb_c_per_w < (
        get_package_template("MSOP-8").theta_jb_c_per_w * 0.5
    )
    assert get_package_template("TSSOP-20-EP").theta_jb_c_per_w < (
        get_package_template("TSSOP-16").theta_jb_c_per_w * 0.5
    )

    # Larger QFN bodies have strictly lower theta_jb
    qfn_rjb = [
        get_package_template(f).theta_jb_c_per_w
        for f in ("QFN-3x3-EP", "QFN-4x4-EP", "QFN-5x5-EP", "QFN-7x7-EP")
    ]
    assert qfn_rjb == sorted(qfn_rjb, reverse=True)
    assert len(set(qfn_rjb)) == 4

    # Larger LQFP & BGA packages have strictly lower theta_jb
    lqfp_rjb = [
        get_package_template(f).theta_jb_c_per_w
        for f in ("LQFP-32", "LQFP-48", "LQFP-64", "LQFP-100", "LQFP-144")
    ]
    assert lqfp_rjb == sorted(lqfp_rjb, reverse=True)

    bga_rjb = [get_package_template(f).theta_jb_c_per_w for f in ("BGA-64", "BGA-100", "BGA-256")]
    assert bga_rjb == sorted(bga_rjb, reverse=True)

    # Power tabs: TO-263 < TO-252 < SOT-223 < SOT-89 < SOT-23-3
    tab_rjb = [
        get_package_template(f).theta_jb_c_per_w
        for f in ("TO-263", "TO-252", "SOT-223", "SOT-89", "SOT-23-3")
    ]
    assert tab_rjb == sorted(tab_rjb)

    # TO-220 metal tab gives low theta_jc_top for heatsink attachment
    assert get_package_template("TO-220").theta_jc_top_c_per_w <= 5.0


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("sot-23", "SOT-23-3"),
        ("SOT23", "SOT-23-3"),
        ("sot_23_5", "SOT-23-5"),
        ("esop-8", "SOP-8-EP"),
        ("ESOP8", "SOP-8-EP"),
        ("dpak", "TO-252"),
        ("D2PAK", "TO-263"),
        ("qfn_4x4_ep", "QFN-4x4-EP"),
        ("VQFN-24", "QFN-4x4-EP"),
        ("PowerPAK-SO-8", "DFN-5x6-EP"),
        ("TDSON-8", "DFN-5x6-EP"),
        ("LFPAK56", "DFN-5x6-EP"),
        ("HTSSOP-20", "TSSOP-20-EP"),
        ("TFBGA-64", "BGA-64"),
        ("  lqfp 48  ", "LQFP-48"),
    ],
)
def test_get_package_template_case_and_alias_insensitive(query: str, expected: str) -> None:
    assert get_package_template(query).package_family == expected


def test_get_package_template_unknown_raises() -> None:
    with pytest.raises(KeyError, match="Unknown package family"):
        get_package_template("NON_EXISTENT_PKG_999")


def test_zero_alias_collisions_and_tssop_regression() -> None:
    """Every canonical package_family and alias must map to a unique normalized key."""
    seen: dict[str, tuple[str, str]] = {}
    collisions: list[str] = []
    for tpl in _PACKAGE_TEMPLATES:
        for token in (tpl.package_family, *tpl.aliases):
            key = _normalize_key(token)
            if key in seen:
                prev_fam, prev_tok = seen[key]
                collisions.append(
                    f"{key!r} claimed by {tpl.package_family!r} ({token!r}) "
                    f"and {prev_fam!r} ({prev_tok!r})"
                )
            else:
                seen[key] = (tpl.package_family, token)
    assert not collisions, "Normalized package alias collisions:\n" + "\n".join(collisions)

    # Regression checks for previously colliding TSSOP / MSOP lookups:
    assert get_package_template("TSSOP-8").package_family == "TSSOP-8"
    assert get_package_template("MSOP-8").package_family == "MSOP-8"
    assert get_package_template("TSSOP-14").package_family == "TSSOP-14"
    assert get_package_template("PW-14").package_family == "TSSOP-14"
    assert get_package_template("TSSOP-16").package_family == "TSSOP-16"


def test_list_package_templates_filter() -> None:
    all_tpls = list_package_templates()
    epad_tpls = list_package_templates(has_exposed_pad=True)
    no_epad_tpls = list_package_templates(has_exposed_pad=False)
    assert len(epad_tpls) > 0
    assert len(no_epad_tpls) > 0
    assert all(t.has_exposed_pad for t in epad_tpls)
    assert all(not t.has_exposed_pad for t in no_epad_tpls)
    assert len(epad_tpls) + len(no_epad_tpls) == len(all_tpls)


@pytest.mark.parametrize(
    ("footprint", "expected"),
    [
        # JLC EDA Pro / EasyEDA conventions
        ("QFN-24_L4.0-W4.0-P0.50-TL-EP", "QFN-4x4-EP"),
        ("QFN-16_L3.0-W3.0-P0.50-TL-EP", "QFN-3x3-EP"),
        ("QFN-32_L5.0-W5.0-P0.50-BL-EP", "QFN-5x5-EP"),
        ("QFN-48_L7.0-W7.0-P0.50-TL-EP", "QFN-7x7-EP"),
        ("VQFN-24_L4.0-W4.0-P0.50-EP", "QFN-4x4-EP"),
        ("SOT-223-3_L6.5-W3.4-P2.30-LS7.0-BR", "SOT-223"),
        ("SOT-89-3_L4.5-W2.5-P1.50-LS4.2-BR", "SOT-89"),
        ("SOT-23-3_L2.9-W1.3-P1.90-LS2.4-BR", "SOT-23-3"),
        ("SOT-23-5_L2.9-W1.6-P0.95-LS2.8-BL", "SOT-23-5"),
        ("SOT-23-6_L2.9-W1.6-P0.95-LS2.8-TL", "SOT-23-6"),
        ("SC-70-5_L2.0-W1.3-P0.65-LS2.1-BL", "SC-70"),
        ("SOD-123_L2.7-W1.6-LS3.7-RD", "SOD-123"),
        ("TO-252-2_L6.5-W6.1-P4.58-LS9.9-TL", "TO-252"),
        ("TO-252-2", "TO-252"),
        ("TO-263-2_L10.1-W8.9-P5.08-LS15.2-TL", "TO-263"),
        ("TO-220-3_Vertical", "TO-220"),
        ("ESOP-8_L4.9-W3.9-P1.27-LS6.0-BL-EP", "SOP-8-EP"),
        ("ESOP-8", "SOP-8-EP"),
        ("SOP-8_L4.9-W3.9-P1.27-LS6.0-BL", "SOIC-8"),
        ("SOIC-16_L9.9-W3.9-P1.27-LS6.0-BL", "SOIC-16"),
        ("MSOP-8_L3.0-W3.0-P0.65-LS4.9-BL", "MSOP-8"),
        ("EMSOP-8_L3.0-W3.0-P0.65-BL-EP", "MSOP-8-EP"),
        ("HTSSOP-20_L6.5-W4.4-P0.65-BL-EP", "TSSOP-20-EP"),
        ("TSSOP-16_L5.0-W4.4-P0.65-LS6.4-BL", "TSSOP-16"),
        ("PDFN-8_L5.0-W6.0-P1.27-BL-EP", "DFN-5x6-EP"),
        ("DFN-8_L3.0-W3.0-P0.65-BL-EP", "DFN-3x3-EP"),
        ("DFN-6_L2.0-W2.0-P0.65-BL-EP", "DFN-2x2-EP"),
        ("LQFP-32_L7.0-W7.0-P0.80-LS9.0-BL", "LQFP-32"),
        ("LQFP-48_L7.0-W7.0-P0.50-LS9.0-BL", "LQFP-48"),
        ("LQFP-64_L10.0-W10.0-P0.50-LS12.0-BL", "LQFP-64"),
        ("LQFP-100_L14.0-W14.0-P0.50-LS16.0-BL", "LQFP-100"),
        ("LQFP-144_L20.0-W20.0-P0.50-LS22.0-BL", "LQFP-144"),
        ("TFBGA-64_L5.0-W5.0-P0.50-BL", "BGA-64"),
        ("LFBGA-100_L8.0-W8.0-P0.80", "BGA-100"),
        ("BGA-256_L14.0-W14.0-P0.80", "BGA-256"),
        # KiCad library-prefixed conventions
        ("Package_DFN_QFN:QFN-24-1EP_4x4mm_P0.5mm_EP2.6x2.6mm", "QFN-4x4-EP"),
        ("Package_DFN_QFN:DFN-8-1EP_3x3mm_P0.5mm_EP1.55x2.4mm", "DFN-3x3-EP"),
        ("Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", "SOIC-8"),
        ("Package_SO:SOIC-8-1EP_3.9x4.9mm_P1.27mm_EP2.29x3mm", "SOP-8-EP"),
        ("Package_SO:MSOP-8-1EP_3x3mm_P0.65mm_EP1.68x1.88mm", "MSOP-8-EP"),
        ("Package_TO_SOT_SMD:TDSON-8-1", "DFN-5x6-EP"),
        ("Package_TO_SOT_SMD:SOT-223-3_TabPin2", "SOT-223"),
        ("Package_TO_SOT_SMD:SOT-353_SC-70-5", "SC-70"),
        ("Package_TO_SOT_THT:TO-220-3_Vertical", "TO-220"),
        ("Package_QFP:TQFP-32_7x7mm_P0.8mm", "LQFP-32"),
        ("Package_BGA:TFBGA-64_5x5mm_Layout8x8_P0.5mm", "BGA-64"),
        ("Diode_SMD:D_SOD-123", "SOD-123"),
    ],
)
def test_match_package_template_conventions(footprint: str, expected: str) -> None:
    matched = match_package_template(footprint)
    assert matched is not None, f"Failed to match {footprint!r}"
    assert matched.package_family == expected


def test_match_package_template_geometry_hints() -> None:
    # Large center pad upgrades SOIC-8 -> SOP-8-EP and MSOP-8 -> MSOP-8-EP
    assert match_package_template("SOIC-8", has_large_center_pad=True) == get_package_template(
        "SOP-8-EP"
    )
    assert match_package_template(
        "SOIC-8_3.9x4.9mm_P1.27mm", has_large_center_pad=True
    ) == get_package_template("SOP-8-EP")
    assert match_package_template("MSOP-8", has_large_center_pad=True) == get_package_template(
        "MSOP-8-EP"
    )
    # Generic SOT-23 disambiguated by pad_count
    assert match_package_template("SOT-23", pad_count=5) == get_package_template("SOT-23-5")
    assert match_package_template("SOT-23", pad_count=6) == get_package_template("SOT-23-6")
    # Dimensionless QFN disambiguated by pad_count + EPAD
    assert match_package_template(
        "QFN", pad_count=25, has_large_center_pad=True
    ) == get_package_template("QFN-4x4-EP")
    assert match_package_template("LQFP", pad_count=64) == get_package_template("LQFP-64")
    assert match_package_template("BGA", pad_count=256) == get_package_template("BGA-256")


@pytest.mark.parametrize(
    "footprint",
    [
        "",
        "   ",
        "R0603",
        "C0805",
        "0402",
        "LED_0603_1608Metric",
        "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
        "Connector_USB:USB_C_Receptacle_HRO_TYPE-C-31-M-12",
        "MountingHole:MountingHole_3.2mm_M3",
    ],
)
def test_match_package_template_returns_none_for_non_ic(footprint: str) -> None:
    assert match_package_template(footprint) is None


def test_estimate_power_dissipation_note_roles() -> None:
    ldo = estimate_power_dissipation_note(
        role="ldo", package_family="SOT-223", vin_v=5.0, vout_v=3.3, iout_a=0.5
    )
    assert "0.850 W" in ldo
    assert "SOT-223" in ldo
    assert "Rjb=15" in ldo

    dcdc = estimate_power_dissipation_note(
        role="dcdc", package_family="QFN-4x4-EP", vout_v=3.3, iout_a=2.0, efficiency=0.90
    )
    assert "0.733 W" in dcdc
    assert "QFN-4x4-EP" in dcdc

    mosfet = estimate_power_dissipation_note(
        role="mosfet", package_family="DFN-5x6-EP", iout_a=10.0, rds_on_mohm=5.0, duty_cycle=0.5
    )
    assert "0.250 W" in mosfet
    assert "DFN-5x6-EP" in mosfet

    mcu = estimate_power_dissipation_note(
        role="mcu", package_family="LQFP-64", vout_v=3.3, iout_a=0.1
    )
    assert "0.330 W" in mcu
    assert "LQFP-64" in mcu

    generic = estimate_power_dissipation_note()
    assert "dissipation_w" in generic


def test_ota_substring_does_not_hijack_exact_builtin_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Short OTA alias (e.g. 'SOT-23') must not hijack exact built-in match ('SOT-23-5');
    among OTA substring matches, longest matching key wins."""
    from eprjphys.core import thermal_packages as tp

    ota_domain = {
        "templates": {
            "SOT-23-3": {
                "package_family": "SOT-23-3",
                "aliases": ["SOT-23"],
                "theta_jb_c_per_w": 50.0,
                "theta_jc_top_c_per_w": 100.0,
                "theta_ja_ref_c_per_w": 200.0,
                "body_size_mm": [2.9, 1.3],
            },
            "CUSTOM-QFN": {
                "package_family": "CUSTOM-QFN",
                "aliases": ["MYPKG"],
                "theta_jb_c_per_w": 20.0,
                "theta_jc_top_c_per_w": 40.0,
                "theta_ja_ref_c_per_w": 60.0,
                "body_size_mm": [4.0, 4.0],
            },
            "CUSTOM-QFN-EP": {
                "package_family": "CUSTOM-QFN-EP",
                "aliases": ["MYPKG-EP"],
                "theta_jb_c_per_w": 10.0,
                "theta_jc_top_c_per_w": 30.0,
                "theta_ja_ref_c_per_w": 35.0,
                "body_size_mm": [4.0, 4.0],
                "has_exposed_pad": True,
                "epad_ratio": 0.4,
            },
        }
    }
    monkeypatch.setattr(
        tp, "get_ota_domain", lambda domain: ota_domain if domain == "thermal_packages" else {}
    )

    # Exact built-in "SOT-23-5" must NOT be hijacked by OTA alias "SOT-23"
    sot23_5 = match_package_template("SOT-23-5")
    assert sot23_5 is not None
    assert sot23_5.package_family == "SOT-23-5"

    # Exact OTA match still takes precedence over built-in
    sot23_3 = match_package_template("SOT-23-3")
    assert sot23_3 is not None
    assert sot23_3.theta_jb_c_per_w == 50.0

    # Longest OTA substring wins for non-builtin custom footprint strings
    custom_ep = match_package_template("MYPKG-EP_L4.0-W4.0")
    assert custom_ep is not None
    assert custom_ep.package_family == "CUSTOM-QFN-EP"


# ===========================================================================
# Source: test_offline_thermal_packages.py
# ===========================================================================

REPO_ROOT = Path(__file__).resolve().parents[3]


_NEW_FAMILIES: tuple[str, ...] = (
    "SOT-563",
    "USIP-8",
    "ESSOP-10",
    "QFN-14-EP",
    "LGA-14",
    "LGA-16",
    "WLCSP-9",
    "WLCSP-20",
    "WLCSP-36",
    "FBGA-315",
    "FCBGA-676",
    "DIP-8",
    "DIP-16",
    "DIP-40",
    "SMD-8",
    "PWRM-TH",
)


def _load_audit_module() -> Any:
    script_path = REPO_ROOT / "scripts" / "audit_corpus_coverage.py"
    spec = importlib.util.spec_from_file_location("audit_corpus_coverage", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_new_package_families_present_and_sane() -> None:
    for family in _NEW_FAMILIES:
        assert family in PACKAGE_TEMPLATES, f"Missing new package family {family!r}"
        tpl = get_package_template(family)
        assert tpl.package_family == family
        assert 0.0 < tpl.theta_jb_c_per_w < tpl.theta_ja_ref_c_per_w
        assert tpl.theta_jc_top_c_per_w > 0.0
        assert 100.0 <= tpl.default_tj_max_c <= 175.0
        assert tpl.source_note.strip() != ""
        if tpl.has_exposed_pad:
            assert 0.0 < tpl.epad_ratio <= 1.0
        else:
            assert tpl.epad_ratio == 0.0


def test_new_families_physical_ordering() -> None:
    # WLCSP area tiers: smaller die -> higher theta_jb
    wlcsp_rjb = [
        get_package_template(f).theta_jb_c_per_w for f in ("WLCSP-9", "WLCSP-20", "WLCSP-36")
    ]
    assert wlcsp_rjb == sorted(wlcsp_rjb, reverse=True)
    assert len(set(wlcsp_rjb)) == 3

    # DIP pin tiers: fewer pins -> higher theta_jb
    dip_rjb = [get_package_template(f).theta_jb_c_per_w for f in ("DIP-8", "DIP-16", "DIP-40")]
    assert dip_rjb == sorted(dip_rjb, reverse=True)
    assert len(set(dip_rjb)) == 3

    # LGA tiers
    assert (
        get_package_template("LGA-14").theta_jb_c_per_w
        > get_package_template("LGA-16").theta_jb_c_per_w
    )

    # QFN tiers including 2.5x2.5 QFN-14-EP
    qfn_rjb = [
        get_package_template(f).theta_jb_c_per_w
        for f in ("QFN-14-EP", "QFN-3x3-EP", "QFN-4x4-EP", "QFN-5x5-EP", "QFN-7x7-EP")
    ]
    assert qfn_rjb == sorted(qfn_rjb, reverse=True)
    assert len(set(qfn_rjb)) == 5

    # Large Flip-Chip BGA has lower theta_jb than smaller BGA-256
    assert (
        get_package_template("FCBGA-676").theta_jb_c_per_w
        < get_package_template("BGA-256").theta_jb_c_per_w
    )


@pytest.mark.parametrize(
    ("alias", "expected"),
    [
        ("SOT-563", "SOT-563"),
        ("sot563", "SOT-563"),
        ("SOT-583-8", "SOT-563"),
        ("uSiP-8", "USIP-8"),
        ("USIP8", "USIP-8"),
        ("TDFN-8", "DFN-3x3-EP"),
        ("DFN-8-EP", "DFN-3x3-EP"),
        ("PDFN-8", "DFN-5x6-EP"),
        ("TDSON-8", "DFN-5x6-EP"),
        ("LFPAK56", "DFN-5x6-EP"),
        ("ESSOP-10", "ESSOP-10"),
        ("ESOP-10", "ESSOP-10"),
        ("MSOP-10-EP", "ESSOP-10"),
        ("MLP-14", "QFN-14-EP"),
        ("QFN-14", "QFN-14-EP"),
        ("LGA-14", "LGA-14"),
        ("LGA-16", "LGA-16"),
        ("WLCSP-9", "WLCSP-9"),
        ("WLCSP-20", "WLCSP-20"),
        ("WLCSP-36", "WLCSP-36"),
        ("LPDDR5-315ball", "FBGA-315"),
        ("FBGA-315", "FBGA-315"),
        ("FFG-676", "FCBGA-676"),
        ("FCBGA-1088", "FCBGA-1088"),
        ("FCCSP-698", "FCBGA-676"),
        ("DIP-8", "DIP-8"),
        ("PDIP-16", "DIP-16"),
        ("DIP-40P", "DIP-40"),
        ("SMD-8", "SMD-8"),
        ("SIP-4", "PWRM-TH"),
        ("PWRM-TH", "PWRM-TH"),
        ("PWRM-SMD", "PWRM-TH"),
    ],
)
def test_new_template_aliases(alias: str, expected: str) -> None:
    assert get_package_template(alias).package_family == expected


@pytest.mark.parametrize(
    ("footprint", "expected"),
    [
        # 20-board real JLC EDA Pro & KiCad footprints
        ("SOT-563_L1.6-W1.2-P0.50-LS1.6-BL", "SOT-563"),
        ("SOT-583-8_L2.1-W1.2-P0.50-LS1.6-BL", "SOT-563"),
        ("USIP-8_L3.0-W2.8-P0.65-TL-EP", "USIP-8"),
        ("uSIP-8", "USIP-8"),
        ("TDFN-8_L3.0-W2.0-P0.50-BL-EP1.4-1", "DFN-3x2-EP"),
        ("TDFN-8_L3.0-W3.0-P0.50-BL-EP1.4-1", "DFN-3x3-EP"),
        ("LSON-22_L6.0-W5.0-P0.50-BL-EP", "DFN-5x6-EP"),
        ("PDFN-8_L5.0-W6.0-P1.27-BL-EP", "DFN-5x6-EP"),
        ("ESSOP-10_L4.9-W3.9-P1.0-LS6.0-TL-EP", "ESSOP-10"),
        ("Package_SO:MSOP-10-1EP_3x3mm_P0.5mm_EP1.68x1.88mm", "ESSOP-10"),
        ("MLP-14_L2.5-W2.5-P0.50-BL-EP", "QFN-14-EP"),
        ("QFN-14_L2.5-W2.5-P0.50-EP", "QFN-14-EP"),
        ("LGA-14_L3.0-W2.5-P0.50-TL", "LGA-14"),
        ("Package_LGA:LGA-16_4x4mm_P0.65mm", "LGA-16"),
        ("WLCSP-20_L2.0-W1.6-R5-C4-P0.40-TL", "WLCSP-20"),
        ("WLCSP-9_L1.4-W1.4-P0.40", "WLCSP-9"),
        ("WLCSP-36_L2.8-W2.8-P0.40", "WLCSP-36"),
        ("LPDDR5-315ball", "FBGA-315"),
        ("FCBGA-1088_L23.0-W23.0-P0.65-TL_RK3588", "FCBGA-1088"),
        ("FCCSP-698_L17.2-W16.1-TL_RK3576", "FCBGA-676"),
        ("FFG-676", "FCBGA-676"),
        ("DIP-8_L9.7-W6.4-P2.54-LS7.6-BL", "DIP-8"),
        ("DIP-8_L10.1-W6.3-P2.54-LS7.6-BL-1", "DIP-8"),
        ("PDIP-8_L9.3-W6.4-P2.54-LS7.6-BL", "DIP-8"),
        ("Package_DIP:DIP-16_W7.62mm", "DIP-16"),
        ("DIP-40_L52.0-W13.7-P2.54-LS15.2-BL", "DIP-40"),
        ("SMD-8_L9.8-W6.6-P2.54-LS10.3-BL", "SMD-8"),
        ("PWRM-TH_4P-L19.7-W6.0-P2.54_F2403S-1WR3", "PWRM-TH"),
        ("PWRM-SMD_HUAWEI_NAM12S06", "PWRM-TH"),
    ],
)
def test_match_new_20_board_ic_footprints(footprint: str, expected: str) -> None:
    matched = match_package_template(footprint)
    assert matched is not None, f"Failed to match {footprint!r}"
    assert matched.package_family == expected


def test_match_wlcsp_and_lga_by_pad_count() -> None:
    assert match_package_template("WLCSP", pad_count=9) == get_package_template("WLCSP-9")
    assert match_package_template("WLCSP", pad_count=20) == get_package_template("WLCSP-20")
    assert match_package_template("WLCSP", pad_count=36) == get_package_template("WLCSP-36")
    assert match_package_template("LGA", pad_count=14) == get_package_template("LGA-14")
    assert match_package_template("LGA", pad_count=16) == get_package_template("LGA-16")
    assert match_package_template("MSOP-10", has_large_center_pad=True) == get_package_template(
        "ESSOP-10"
    )


@pytest.mark.parametrize(
    "footprint",
    [
        "IND-SMD_L4.0-W4.0",
        "LED-SMD_0603",
        "SW-SMD_4P-L4.0-W3.0",
        "KEY-SMD_4P-L4.2-W3.2",
        "OPTO-SMD_IRM-V838M3-C-TR1",
        "TF-SMD_TF-01A",
    ],
)
def test_non_ic_smd_footprints_still_return_none(footprint: str) -> None:
    assert match_package_template(footprint) is None


def test_audit_corpus_coverage_skips_cleanly_when_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    audit_mod = _load_audit_module()
    missing_dir = tmp_path / "does_not_exist"

    rc_text = audit_mod.main(["--corpus-dir", str(missing_dir)])
    assert rc_text == 0
    out_text = capsys.readouterr().out
    assert "Corpus directory not found" in out_text

    rc_json = audit_mod.main(["--corpus-dir", str(missing_dir), "--json"])
    assert rc_json == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["skipped"] is True
