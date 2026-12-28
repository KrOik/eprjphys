"""Unit tests for expanded 2R IC thermal package templates and corpus audit script."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from eprjphys.core.thermal_packages import (
    PACKAGE_TEMPLATES,
    get_package_template,
    match_package_template,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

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
