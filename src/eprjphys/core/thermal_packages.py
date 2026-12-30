"""JEDEC 2-Resistor (2R) IC & power package thermal template catalog.

This module lives in the ``core`` layer and imports only Python stdlib.

Thermal parameters follow JEDEC JESD51-8 (``theta_jb``), JEDEC JESD51-14 /
TI SPRA953 (``theta_jc_top``), and JEDEC 2s2p reference board ``theta_ja_ref``
values compiled from TI, STMicroelectronics (AN5036), Infineon, Vishay, and
Nexperia package datasheets.

These templates provide physically grounded default 2-resistor junction models
(``T_j -> R_jb -> T_board`` and ``T_j -> R_jc_top + R_top_amb -> T_amb``) when
explicit datasheet thermal resistances are not overridden in ``power-intent.yaml``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .component_catalog import make_provenance
from .ota_registry import get_ota_domain
from .thermal_ratings import evidence_for, rating_for

if TYPE_CHECKING:
    from .ir import Component

# ---------------------------------------------------------------------------
# Public dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PackageThermalTemplate:
    """Immutable JEDEC 2-resistor thermal template for a semiconductor package family."""

    package_family: str
    aliases: tuple[str, ...]
    theta_jb_c_per_w: float
    theta_jc_top_c_per_w: float
    theta_ja_ref_c_per_w: float
    body_size_mm: tuple[float, float]
    has_exposed_pad: bool
    epad_ratio: float
    default_tj_max_c: float
    source_note: str

    @property
    def body_area_mm2(self) -> float:
        """Package mold body footprint area in mm^2."""
        return self.body_size_mm[0] * self.body_size_mm[1]

    @property
    def epad_area_mm2(self) -> float:
        """Estimated exposed thermal pad area in mm^2 (0.0 when no EPAD)."""
        if not self.has_exposed_pad or self.epad_ratio <= 0.0:
            return 0.0
        return self.body_area_mm2 * self.epad_ratio


# ---------------------------------------------------------------------------
# Verified JEDEC / TI SPRA953 / ST AN5036 / Infineon package catalog
# ---------------------------------------------------------------------------

_PACKAGE_TEMPLATES: tuple[PackageThermalTemplate, ...] = (
    # ---- Small signal / LDO ----
    PackageThermalTemplate(
        package_family="SOT-23-3",
        aliases=(
            "SOT-23",
            "SOT-23-3L",
            "TO-236",
            "TO-236AB",
            "SC-59",
            "SOT-143",
            "SOT-143-4",
            "TO-253",
        ),
        theta_jb_c_per_w=55.0,
        theta_jc_top_c_per_w=110.0,
        theta_ja_ref_c_per_w=220.0,
        body_size_mm=(2.9, 1.3),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=150.0,
        source_note="JEDEC TO-236AB / TO-253 / TI DBV / Nexperia SOT-23-3 & SOT-143 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="SOT-23-5",
        aliases=(
            "SOT-23-5L",
            "TSOT-23-5",
            "SOT-25",
            "SOT-25-5",
            "SC-74A",
            "DBV-5",
        ),
        theta_jb_c_per_w=42.0,
        theta_jc_top_c_per_w=95.0,
        theta_ja_ref_c_per_w=195.0,
        body_size_mm=(2.9, 1.6),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI DBV (SOT-23-5 / SOT-25) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="SOT-23-6",
        aliases=("SOT-23-6L", "TSOT-23-6", "SOT-26", "SC-74", "DBV-6", "DDC-6"),
        theta_jb_c_per_w=38.0,
        theta_jc_top_c_per_w=90.0,
        theta_ja_ref_c_per_w=175.0,
        body_size_mm=(2.9, 1.6),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI DBV/DDC (SOT-23-6 / SOT-26) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="SOT-23-8",
        aliases=("SOT-23-8L", "TSOT-23-8", "DCN", "DCN-8"),
        theta_jb_c_per_w=34.0,
        theta_jc_top_c_per_w=82.0,
        theta_ja_ref_c_per_w=155.0,
        body_size_mm=(2.9, 1.6),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI DCN / MPS TSOT-23-8 JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="SC-70",
        aliases=(
            "SC-70-3",
            "SC-70-5",
            "SC-70-6",
            "SOT-323",
            "SOT-353",
            "SOT-363",
            "DCK",
        ),
        theta_jb_c_per_w=75.0,
        theta_jc_top_c_per_w=135.0,
        theta_ja_ref_c_per_w=280.0,
        body_size_mm=(2.0, 1.25),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI DCK (SC-70 / SOT-323/353/363) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="SOT-563",
        aliases=("SOT-563-6", "SOT-583", "SOT-583-8", "DRL", "DRL-6"),
        theta_jb_c_per_w=80.0,
        theta_jc_top_c_per_w=130.0,
        theta_ja_ref_c_per_w=235.0,
        body_size_mm=(1.6, 1.2),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI DRL / Nexperia SOT-563 & SOT-583 JEDEC 2s2p typical (JESD51-8)",
    ),
    PackageThermalTemplate(
        package_family="USIP-8",
        aliases=("SIL-8", "SIL"),
        theta_jb_c_per_w=14.4,
        theta_jc_top_c_per_w=9.4,
        theta_ja_ref_c_per_w=58.2,
        body_size_mm=(3.0, 2.8),
        has_exposed_pad=True,
        epad_ratio=0.38,
        default_tj_max_c=125.0,
        source_note="TI TPS82130SILR (uSiP-8 / SIL) JEDEC 2s2p datasheet (SLVSBH9)",
    ),
    PackageThermalTemplate(
        package_family="SOT-89",
        aliases=(
            "SOT-89-3",
            "SOT-89-3L",
            "SOT-89-5",
            "TO-243",
            "TO-243AA",
            "SC-62",
            "PK",
        ),
        theta_jb_c_per_w=15.2,
        theta_jc_top_c_per_w=38.0,
        theta_ja_ref_c_per_w=64.0,
        body_size_mm=(4.5, 2.5),
        has_exposed_pad=True,
        epad_ratio=0.32,
        default_tj_max_c=125.0,
        source_note="JEDEC TO-243AA / TI PK (SOT-89) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="SOT-223",
        aliases=("SOT-223-3", "SOT-223-4", "TO-261", "TO-261AA", "DCY"),
        theta_jb_c_per_w=15.0,
        theta_jc_top_c_per_w=45.0,
        theta_ja_ref_c_per_w=62.0,
        body_size_mm=(6.5, 3.5),
        has_exposed_pad=True,
        epad_ratio=0.30,
        default_tj_max_c=125.0,
        source_note="TI DCY (SOT-223 / TO-261) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="SOD-123",
        aliases=("SOD-123F", "SOD-123FL", "SOD-123W", "DO-219AD"),
        theta_jb_c_per_w=45.0,
        theta_jc_top_c_per_w=105.0,
        theta_ja_ref_c_per_w=200.0,
        body_size_mm=(2.7, 1.6),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=150.0,
        source_note="Nexperia / ON Semi SOD-123 JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="SOD-323",
        aliases=("SOD-323F", "SOD-323FL", "SC-76"),
        theta_jb_c_per_w=85.0,
        theta_jc_top_c_per_w=140.0,
        theta_ja_ref_c_per_w=320.0,
        body_size_mm=(1.7, 1.25),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=150.0,
        source_note="Nexperia / Diodes Inc. SOD-323 (SC-76) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="SOD-523",
        aliases=("SOD-523F", "SC-79"),
        theta_jb_c_per_w=110.0,
        theta_jc_top_c_per_w=170.0,
        theta_ja_ref_c_per_w=400.0,
        body_size_mm=(1.2, 0.8),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=150.0,
        source_note="Nexperia / ON Semi SOD-523 (SC-79) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="DO-214AC",
        aliases=("SMA", "DO-214AC-SMA", "SMAF"),
        theta_jb_c_per_w=18.0,
        theta_jc_top_c_per_w=28.0,
        theta_ja_ref_c_per_w=75.0,
        body_size_mm=(4.3, 2.6),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=150.0,
        source_note="Vishay / Diodes Inc. DO-214AC (SMA, SS14/SS32) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="DO-214AA",
        aliases=("SMB", "DO-214AA-SMB", "SMBF"),
        theta_jb_c_per_w=14.0,
        theta_jc_top_c_per_w=22.0,
        theta_ja_ref_c_per_w=60.0,
        body_size_mm=(4.4, 3.6),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=150.0,
        source_note="Vishay / ON Semi DO-214AA (SMB, SS34) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="DO-214AB",
        aliases=("SMC", "DO-214AB-SMC", "SMCF"),
        theta_jb_c_per_w=10.0,
        theta_jc_top_c_per_w=16.0,
        theta_ja_ref_c_per_w=45.0,
        body_size_mm=(6.8, 5.9),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=150.0,
        source_note="Vishay / ON Semi DO-214AB (SMC, SS54/MBRS340) JEDEC 2s2p typical",
    ),
    # ---- Standard & EPAD SO / TSSOP ----
    PackageThermalTemplate(
        package_family="SOIC-8",
        aliases=("SOP-8", "SO-8", "SOIC-8-N", "D-8"),
        theta_jb_c_per_w=58.0,
        theta_jc_top_c_per_w=62.0,
        theta_ja_ref_c_per_w=115.0,
        body_size_mm=(4.9, 3.9),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI D (SOIC-8, JEDEC MS-012) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="SOIC-14",
        aliases=("SOP-14", "SO-14", "SOIC-14-N", "D-14"),
        theta_jb_c_per_w=42.0,
        theta_jc_top_c_per_w=48.0,
        theta_ja_ref_c_per_w=88.0,
        body_size_mm=(8.65, 3.9),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI D (SOIC-14, JEDEC MS-012) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="TSSOP-8",
        aliases=("PW-8",),
        theta_jb_c_per_w=72.0,
        theta_jc_top_c_per_w=58.0,
        theta_ja_ref_c_per_w=145.0,
        body_size_mm=(3.0, 4.4),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI PW (TSSOP-8, JEDEC MO-153) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="TSSOP-14",
        aliases=("PW-14",),
        theta_jb_c_per_w=52.0,
        theta_jc_top_c_per_w=44.0,
        theta_ja_ref_c_per_w=112.0,
        body_size_mm=(5.0, 4.4),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI PW (TSSOP-14, JEDEC MO-153) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="QFN-2x2-EP",
        aliases=("QFN-8-2x2", "UTQFN-8", "QFN-8-EP"),
        theta_jb_c_per_w=26.0,
        theta_jc_top_c_per_w=68.0,
        theta_ja_ref_c_per_w=68.0,
        body_size_mm=(2.0, 2.0),
        has_exposed_pad=True,
        epad_ratio=0.32,
        default_tj_max_c=125.0,
        source_note="JEDEC MO-220 2x2mm QFN-8 with exposed pad, 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="DFN-3x2-EP",
        aliases=("DFN-8-3x2", "LFCSP-8-3x2", "WSON-8-3x2", "VSON-8-3x2"),
        theta_jb_c_per_w=22.0,
        theta_jc_top_c_per_w=56.0,
        theta_ja_ref_c_per_w=58.0,
        body_size_mm=(3.0, 2.0),
        has_exposed_pad=True,
        epad_ratio=0.35,
        default_tj_max_c=125.0,
        source_note="ADI CP-8-13 / JEDEC MO-229 3x2mm 8-lead DFN/LFCSP with EPAD, 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="SOIC-16",
        aliases=("SOP-16", "SO-16", "SOIC-16-N", "SOIC-16W", "D-16"),
        theta_jb_c_per_w=36.0,
        theta_jc_top_c_per_w=45.0,
        theta_ja_ref_c_per_w=80.0,
        body_size_mm=(9.9, 3.9),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI D (SOIC-16, JEDEC MS-012) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="SOIC-20",
        aliases=("SOP-20", "SO-20", "SOIC-20W", "DW-20"),
        theta_jb_c_per_w=30.0,
        theta_jc_top_c_per_w=42.0,
        theta_ja_ref_c_per_w=75.0,
        body_size_mm=(12.8, 7.5),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI DW (SOIC-20 wide body, JEDEC MS-013) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="SOIC-20-EP",
        aliases=(
            "HSOIC-20",
            "HSOP-20",
            "ESOP-20",
            "SOIC-20W-EP",
            "DWP",
            "DWP-20",
        ),
        theta_jb_c_per_w=14.0,
        theta_jc_top_c_per_w=33.8,
        theta_ja_ref_c_per_w=44.4,
        body_size_mm=(12.8, 7.5),
        has_exposed_pad=True,
        epad_ratio=0.36,
        default_tj_max_c=150.0,
        source_note="TI DWP (20-pin PowerPAD SOIC, TPA6120A2 SLOS431) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="SOP-8-EP",
        aliases=(
            "ESOP-8",
            "SOIC-8-EP",
            "HSOP-8",
            "PSOP-8",
            "SO-8-EP",
            "HSOIC-8",
            "DDA",
            "DDA-8",
        ),
        theta_jb_c_per_w=16.0,
        theta_jc_top_c_per_w=48.0,
        theta_ja_ref_c_per_w=44.0,
        body_size_mm=(4.9, 3.9),
        has_exposed_pad=True,
        epad_ratio=0.38,
        default_tj_max_c=150.0,
        source_note="TI DDA (HSOIC-8 / ESOP-8 PowerPAD) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="ESSOP-10",
        aliases=(
            "ESOP-10",
            "SOP-10-EP",
            "SOIC-10-EP",
            "MSOP-10-EP",
            "EMSOP-10",
            "HVSSOP-10",
            "DGS-10-EP",
        ),
        theta_jb_c_per_w=18.0,
        theta_jc_top_c_per_w=48.0,
        theta_ja_ref_c_per_w=46.0,
        body_size_mm=(4.9, 3.9),
        has_exposed_pad=True,
        epad_ratio=0.36,
        default_tj_max_c=150.0,
        source_note="JEDEC MS-012 / TI PowerPAD 10-pin EP (ESSOP-10 / MSOP-10-EP) 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="MSOP-8",
        aliases=("VSSOP-8", "MiniSO-8", "uMAX-8", "DGK", "DGK-8"),
        theta_jb_c_per_w=82.0,
        theta_jc_top_c_per_w=68.0,
        theta_ja_ref_c_per_w=165.0,
        body_size_mm=(3.0, 3.0),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI DGK (MSOP-8 / VSSOP-8) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="MSOP-10",
        aliases=("VSSOP-10", "MiniSO-10", "uMAX-10", "DGS", "DGS-10"),
        theta_jb_c_per_w=62.0,
        theta_jc_top_c_per_w=58.0,
        theta_ja_ref_c_per_w=145.0,
        body_size_mm=(3.0, 3.0),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI DGS (VSSOP-10 / MSOP-10, INA226) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="MSOP-8-EP",
        aliases=("EMSOP-8", "MSOP-8-EPAD", "VSSOP-8-EP", "HVSSOP-8", "DGN", "DGN-8"),
        theta_jb_c_per_w=24.0,
        theta_jc_top_c_per_w=58.0,
        theta_ja_ref_c_per_w=56.0,
        body_size_mm=(3.0, 3.0),
        has_exposed_pad=True,
        epad_ratio=0.34,
        default_tj_max_c=150.0,
        source_note="TI DGN (MSOP-8-EP / HVSSOP-8 PowerPAD) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="TSSOP-16",
        aliases=(
            "PW-16",
            "SSOP-16",
            "QSOP-16",
            "QSOP-24",
        ),
        theta_jb_c_per_w=48.0,
        theta_jc_top_c_per_w=42.0,
        theta_ja_ref_c_per_w=105.0,
        body_size_mm=(5.0, 4.4),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI PW (TSSOP-16 / SSOP) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="TSSOP-20-EP",
        aliases=(
            "HTSSOP-20",
            "ETSSOP-20",
            "TSSOP-20-EPAD",
            "HTSSOP-16",
            "HTSSOP-24",
            "HTSSOP-28",
            "PWP",
            "PWP-20",
        ),
        theta_jb_c_per_w=15.0,
        theta_jc_top_c_per_w=34.0,
        theta_ja_ref_c_per_w=39.0,
        body_size_mm=(6.5, 4.4),
        has_exposed_pad=True,
        epad_ratio=0.42,
        default_tj_max_c=150.0,
        source_note="TI PWP (HTSSOP-20 / TSSOP-20-EP PowerPAD) JEDEC 2s2p typical (SPRA953)",
    ),
    # ---- QFN / DFN with EPAD ----
    PackageThermalTemplate(
        package_family="QFN-14-EP",
        aliases=(
            "MLP-14",
            "QFN-14",
            "WQFN-14",
            "VQFN-14",
            "QFN-2.5x2.5-EP",
        ),
        theta_jb_c_per_w=22.0,
        theta_jc_top_c_per_w=58.0,
        theta_ja_ref_c_per_w=62.0,
        body_size_mm=(2.5, 2.5),
        has_exposed_pad=True,
        epad_ratio=0.30,
        default_tj_max_c=125.0,
        source_note="onsemi WQFN14/MLP-14 (Case 510BR) / TI 2.5x2.5mm QFN-EP JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="QFN-3x3-EP",
        aliases=(
            "QFN-3x3",
            "QFN-16-EP",
            "QFN-20-EP",
            "QFN-16",
            "VQFN-16",
            "WQFN-16",
            "RGT",
        ),
        theta_jb_c_per_w=18.0,
        theta_jc_top_c_per_w=52.0,
        theta_ja_ref_c_per_w=47.0,
        body_size_mm=(3.0, 3.0),
        has_exposed_pad=True,
        epad_ratio=0.32,
        default_tj_max_c=125.0,
        source_note="TI RGT (VQFN-16 3x3mm EP) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="QFN-4x4-EP",
        aliases=(
            "QFN-4x4",
            "QFN-24-EP",
            "QFN-28-EP",
            "QFN-24",
            "VQFN-24",
            "WQFN-24",
            "RGE",
        ),
        theta_jb_c_per_w=13.5,
        theta_jc_top_c_per_w=42.0,
        theta_ja_ref_c_per_w=37.0,
        body_size_mm=(4.0, 4.0),
        has_exposed_pad=True,
        epad_ratio=0.41,
        default_tj_max_c=125.0,
        source_note="TI RGE (VQFN-24 4x4mm EP) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="QFN-5x5-EP",
        aliases=(
            "QFN-5x5",
            "QFN-32-EP",
            "QFN-40-EP",
            "QFN-32",
            "VQFN-32",
            "WQFN-32",
            "RHB",
            "RSM",
        ),
        theta_jb_c_per_w=11.0,
        theta_jc_top_c_per_w=34.0,
        theta_ja_ref_c_per_w=32.0,
        body_size_mm=(5.0, 5.0),
        has_exposed_pad=True,
        epad_ratio=0.46,
        default_tj_max_c=125.0,
        source_note="TI RHB/RSM (VQFN-32 5x5mm EP) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="QFN-6x6-EP",
        aliases=("QFN-6x6", "QFN-44-EP", "VQFN-40", "WQFN-40"),
        theta_jb_c_per_w=9.5,
        theta_jc_top_c_per_w=28.0,
        theta_ja_ref_c_per_w=29.0,
        body_size_mm=(6.0, 6.0),
        has_exposed_pad=True,
        epad_ratio=0.50,
        default_tj_max_c=125.0,
        source_note="Realtek / TI QFN 6x6mm EP (QFN-40/48/56) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="QFN-7x7-EP",
        aliases=("QFN-7x7", "QFN-48-EP", "QFN-56-EP", "QFN-48", "VQFN-48", "RGZ"),
        theta_jb_c_per_w=8.5,
        theta_jc_top_c_per_w=24.0,
        theta_ja_ref_c_per_w=27.0,
        body_size_mm=(7.0, 7.0),
        has_exposed_pad=True,
        epad_ratio=0.54,
        default_tj_max_c=125.0,
        source_note="TI RGZ (VQFN-48 7x7mm EP) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="QFN-8x8-EP",
        aliases=("QFN-8x8", "QFN-64-EP", "QFN-68-EP", "VQFN-64"),
        theta_jb_c_per_w=7.5,
        theta_jc_top_c_per_w=21.0,
        theta_ja_ref_c_per_w=24.0,
        body_size_mm=(8.0, 8.0),
        has_exposed_pad=True,
        epad_ratio=0.55,
        default_tj_max_c=125.0,
        source_note="WCH / TI QFN-64/68 (8x8mm EP) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="QFN-9x9-EP",
        aliases=("QFN-9x9", "QFN-76-EP", "LFCSP-64"),
        theta_jb_c_per_w=7.0,
        theta_jc_top_c_per_w=19.5,
        theta_ja_ref_c_per_w=22.5,
        body_size_mm=(9.0, 9.0),
        has_exposed_pad=True,
        epad_ratio=0.56,
        default_tj_max_c=125.0,
        source_note="ADI LFCSP-56/64 & VIA QFN-76 (8x8-9x9mm EP) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="QFN-10x10-EP",
        aliases=(
            "QFN-10x10",
            "QFN-88-EP",
        ),
        theta_jb_c_per_w=6.5,
        theta_jc_top_c_per_w=18.0,
        theta_ja_ref_c_per_w=21.0,
        body_size_mm=(10.0, 10.0),
        has_exposed_pad=True,
        epad_ratio=0.58,
        default_tj_max_c=125.0,
        source_note="Realtek / Genesys QFN-88 (10x10mm EP) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="QFN-12x12-EP",
        aliases=("QFN-12x12", "VQFN-100", "QFN-100-EP"),
        theta_jb_c_per_w=5.5,
        theta_jc_top_c_per_w=15.0,
        theta_ja_ref_c_per_w=19.0,
        body_size_mm=(12.0, 12.0),
        has_exposed_pad=True,
        epad_ratio=0.60,
        default_tj_max_c=125.0,
        source_note="Microchip VQFN-100 (12x12mm EP8.0) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="DFN-2x2-EP",
        aliases=("DFN-2x2", "DFN-6-2x2", "DFN-8-2x2", "WSON-6", "WSON-8-2x2", "DRV"),
        theta_jb_c_per_w=28.0,
        theta_jc_top_c_per_w=72.0,
        theta_ja_ref_c_per_w=70.0,
        body_size_mm=(2.0, 2.0),
        has_exposed_pad=True,
        epad_ratio=0.36,
        default_tj_max_c=125.0,
        source_note="TI DRV (WSON-6 / DFN-2x2 EP) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="DFN-3x3-EP",
        aliases=(
            "DFN-3x3",
            "DFN-8",
            "DFN-8-EP",
            "TDFN-8",
            "TDFN-8-EP",
            "DFN-8-3x3",
            "DFN-10-3x3",
            "WSON-8",
            "WSON-10",
            "VSON-10",
            "VSON-14",
            "WSON-14",
            "PDFN-3x3",
            "PowerPAK-1212",
            "DRB",
        ),
        theta_jb_c_per_w=15.0,
        theta_jc_top_c_per_w=48.0,
        theta_ja_ref_c_per_w=44.0,
        body_size_mm=(3.0, 3.0),
        has_exposed_pad=True,
        epad_ratio=0.44,
        default_tj_max_c=150.0,
        source_note="TI DRB (WSON-8 3x3mm) / TDFN-8 EP / Vishay PowerPAK 1212-8 JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="DFN-5x6-EP",
        aliases=(
            "DFN-5x6",
            "PDFN-8",
            "PDFN-5x6",
            "PowerPAK-SO-8",
            "SO-8FL",
            "TDSON-8",
            "TDSON-8-EP",
            "PG-TDSON-8",
            "LFPAK56",
            "DFN-8-5x6",
        ),
        theta_jb_c_per_w=3.5,
        theta_jc_top_c_per_w=22.0,
        theta_ja_ref_c_per_w=40.0,
        body_size_mm=(6.0, 5.0),
        has_exposed_pad=True,
        epad_ratio=0.58,
        default_tj_max_c=150.0,
        source_note="Infineon TDSON-8 / Vishay PowerPAK SO-8 (DFN-5x6 MOSFET) JEDEC 2s2p typical",
    ),
    # ---- LGA / WLCSP ----
    PackageThermalTemplate(
        package_family="FCLGA-8",
        aliases=("FCLGA-6", "FCLGA-10"),
        theta_jb_c_per_w=6.5,
        theta_jc_top_c_per_w=1.0,
        theta_ja_ref_c_per_w=46.0,
        body_size_mm=(3.3, 3.3),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=150.0,
        source_note="Innoscience / EPC Flip-Chip LGA GaN FET (3.3x3.3mm, bare-die top) JEDEC 2s2p",
    ),
    PackageThermalTemplate(
        package_family="LGA-14",
        aliases=("LGA-12", "LGA-14L"),
        theta_jb_c_per_w=45.0,
        theta_jc_top_c_per_w=65.0,
        theta_ja_ref_c_per_w=115.0,
        body_size_mm=(3.0, 2.5),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="Bosch / ST LGA-14 (3.0x2.5mm IMU/sensor) JEDEC 2s2p typical (JESD51-8)",
    ),
    PackageThermalTemplate(
        package_family="LGA-16",
        aliases=("LGA-16L", "LGA-20", "LGA-24"),
        theta_jb_c_per_w=34.0,
        theta_jc_top_c_per_w=52.0,
        theta_ja_ref_c_per_w=88.0,
        body_size_mm=(4.0, 4.0),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="ST / Bosch LGA-16 (4.0x4.0mm sensor/RF) JEDEC 2s2p typical (JESD51-8)",
    ),
    PackageThermalTemplate(
        package_family="WLCSP-9",
        aliases=("WLCSP-12", "DSBGA-9", "DSBGA-12", "CSP-9"),
        theta_jb_c_per_w=38.0,
        theta_jc_top_c_per_w=1.5,
        theta_ja_ref_c_per_w=95.0,
        body_size_mm=(1.4, 1.4),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI DSBGA/WLCSP-9 (1.4x1.4mm, bare-die top) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="WLCSP-20",
        aliases=("WLCSP-16", "WLCSP-25", "DSBGA-16", "DSBGA-20", "DSBGA-25", "CSP-20"),
        theta_jb_c_per_w=24.0,
        theta_jc_top_c_per_w=1.2,
        theta_ja_ref_c_per_w=68.0,
        body_size_mm=(2.0, 1.6),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI DSBGA/WLCSP-20 (2.0x1.6mm, bare-die top) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="WLCSP-36",
        aliases=("WLCSP-30", "WLCSP-42", "DSBGA-36", "CSP-36"),
        theta_jb_c_per_w=16.0,
        theta_jc_top_c_per_w=1.0,
        theta_ja_ref_c_per_w=48.0,
        body_size_mm=(2.8, 2.8),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI / ST WLCSP-36 (2.8x2.8mm, bare-die top) JEDEC 2s2p typical (SPRA953)",
    ),
    # ---- Power Tabs ----
    PackageThermalTemplate(
        package_family="DIRECTFET-ME",
        aliases=(
            "DIRECTFET",
            "DIRECTFET-MX",
            "DIRECTFET-M",
            "DIRECTFET2-ME",
            "DIRECTFET2-MX",
            "IRF7480MTRPBF",
        ),
        theta_jb_c_per_w=1.5,
        theta_jc_top_c_per_w=1.3,
        theta_ja_ref_c_per_w=45.0,
        body_size_mm=(6.3, 4.9),
        has_exposed_pad=True,
        epad_ratio=0.55,
        default_tj_max_c=175.0,
        source_note="Infineon DirectFET2 MX/ME (IRF7480MTRPBF, dual-side metal can) datasheet",
    ),
    PackageThermalTemplate(
        package_family="TOLL-8",
        aliases=("TOLL", "MO-299", "H-PSOF8", "PG-HSOF-8"),
        theta_jb_c_per_w=1.8,
        theta_jc_top_c_per_w=12.0,
        theta_ja_ref_c_per_w=32.0,
        body_size_mm=(10.4, 9.9),
        has_exposed_pad=True,
        epad_ratio=0.68,
        default_tj_max_c=175.0,
        source_note="JEDEC MO-299 (TO-Leadless TOLL-8 9.9x10.4mm power MOSFET) 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="TO-252",
        aliases=("DPAK", "TO-252-2", "TO-252-3", "TO-252-4", "TO-252-5", "SOT-428", "KVU"),
        theta_jb_c_per_w=5.0,
        theta_jc_top_c_per_w=28.0,
        theta_ja_ref_c_per_w=38.0,
        body_size_mm=(6.6, 6.1),
        has_exposed_pad=True,
        epad_ratio=0.65,
        default_tj_max_c=150.0,
        source_note="JEDEC TO-252 (DPAK) / TI KVU / Infineon DPAK 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="TO-263",
        aliases=(
            "D2PAK",
            "DDPAK",
            "TO-263-2",
            "TO-263-3",
            "TO-263-5",
            "TO-263-7",
            "SOT-404",
            "KTT",
        ),
        theta_jb_c_per_w=3.0,
        theta_jc_top_c_per_w=20.0,
        theta_ja_ref_c_per_w=26.0,
        body_size_mm=(10.1, 8.9),
        has_exposed_pad=True,
        epad_ratio=0.72,
        default_tj_max_c=150.0,
        source_note="JEDEC TO-263 (D2PAK) / TI KTT JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="TO-220",
        aliases=("TO-220-3", "TO-220-5", "TO-220AB", "TO-220FP", "KC", "KCT"),
        theta_jb_c_per_w=18.0,
        theta_jc_top_c_per_w=2.5,
        theta_ja_ref_c_per_w=50.0,
        body_size_mm=(10.2, 4.5),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=150.0,
        source_note="JEDEC TO-220AB / TI KC (Rtheta_JC to metal mounting tab)",
    ),
    PackageThermalTemplate(
        package_family="TO-92",
        aliases=("TO-92-3", "TO-92-3L", "TO-226AA"),
        theta_jb_c_per_w=80.0,
        theta_jc_top_c_per_w=90.0,
        theta_ja_ref_c_per_w=180.0,
        body_size_mm=(4.9, 3.7),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=150.0,
        source_note="JEDEC TO-226AA (TO-92) through-hole sensor/regulator typical",
    ),
    # ---- High-pin MCU / SoC ----
    PackageThermalTemplate(
        package_family="LQFP-32",
        aliases=("TQFP-32", "QFP-32"),
        theta_jb_c_per_w=28.0,
        theta_jc_top_c_per_w=18.0,
        theta_ja_ref_c_per_w=58.0,
        body_size_mm=(7.0, 7.0),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="ST AN5036 / JEDEC MS-026 (LQFP-32 7x7mm) 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="LQFP-48",
        aliases=("TQFP-48", "QFP-48"),
        theta_jb_c_per_w=26.0,
        theta_jc_top_c_per_w=15.0,
        theta_ja_ref_c_per_w=55.0,
        body_size_mm=(7.0, 7.0),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="ST STM32 / AN5036 (LQFP-48 7x7mm) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="LQFP-64",
        aliases=("TQFP-64", "QFP-64"),
        theta_jb_c_per_w=23.0,
        theta_jc_top_c_per_w=13.0,
        theta_ja_ref_c_per_w=46.0,
        body_size_mm=(10.0, 10.0),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="ST STM32 / AN5036 (LQFP-64 10x10mm) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="LQFP-100",
        aliases=("TQFP-100", "QFP-100"),
        theta_jb_c_per_w=20.0,
        theta_jc_top_c_per_w=11.5,
        theta_ja_ref_c_per_w=42.0,
        body_size_mm=(14.0, 14.0),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="ST STM32 / AN5036 (LQFP-100 14x14mm) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="LQFP-64-EP",
        aliases=("ELQFP-64", "HTQFP-64", "TQFP-64-EP"),
        theta_jb_c_per_w=12.0,
        theta_jc_top_c_per_w=10.0,
        theta_ja_ref_c_per_w=30.0,
        body_size_mm=(10.0, 10.0),
        has_exposed_pad=True,
        epad_ratio=0.45,
        default_tj_max_c=125.0,
        source_note="TI HTQFP-64 / JEDEC MS-026 PowerPAD 10x10mm EP 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="LQFP-100-EP",
        aliases=("ELQFP-100", "HTQFP-100", "TQFP-100-EP"),
        theta_jb_c_per_w=10.0,
        theta_jc_top_c_per_w=8.5,
        theta_ja_ref_c_per_w=26.0,
        body_size_mm=(14.0, 14.0),
        has_exposed_pad=True,
        epad_ratio=0.45,
        default_tj_max_c=125.0,
        source_note="HPMicro / TI eLQFP-100 14x14mm exposed thermal pad JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="LQFP-128-EP",
        aliases=("ELQFP-128", "LQFP-128-EPAD", "HTQFP-128", "TQFP-128-EP", "ELQFP-144"),
        theta_jb_c_per_w=8.5,
        theta_jc_top_c_per_w=7.5,
        theta_ja_ref_c_per_w=22.0,
        body_size_mm=(20.0, 14.0),
        has_exposed_pad=True,
        epad_ratio=0.42,
        default_tj_max_c=125.0,
        source_note="Realtek LQFP-128-EP (14x20mm, 7x7mm EPAD) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="SSOP-28",
        aliases=("SSOP-24", "SSOP-20", "QSOP-28", "TSSOP-28"),
        theta_jb_c_per_w=32.0,
        theta_jc_top_c_per_w=24.0,
        theta_ja_ref_c_per_w=72.0,
        body_size_mm=(10.2, 5.3),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="FTDI / WCH SSOP-20/24/28 JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="RF-MODULE-SMD",
        aliases=("ESP32-WROOM", "BULETM-SMD"),
        theta_jb_c_per_w=14.0,
        theta_jc_top_c_per_w=18.0,
        theta_ja_ref_c_per_w=32.0,
        body_size_mm=(18.0, 13.0),
        has_exposed_pad=True,
        epad_ratio=0.25,
        default_tj_max_c=125.0,
        source_note="Espressif WROOM / shielded castellated Wi-Fi/BLE SMD module typical",
    ),
    PackageThermalTemplate(
        package_family="LQFP-144",
        aliases=("TQFP-144", "QFP-144"),
        theta_jb_c_per_w=17.5,
        theta_jc_top_c_per_w=10.0,
        theta_ja_ref_c_per_w=36.0,
        body_size_mm=(20.0, 20.0),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="ST STM32 / AN5036 (LQFP-144 20x20mm) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="BGA-64",
        aliases=("TFBGA-64", "LFBGA-64", "UFBGA-64", "FBGA-64"),
        theta_jb_c_per_w=22.0,
        theta_jc_top_c_per_w=16.0,
        theta_ja_ref_c_per_w=52.0,
        body_size_mm=(5.0, 5.0),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="ST TFBGA-64 / JEDEC MO-275 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="BGA-100",
        aliases=("TFBGA-100", "LFBGA-100", "UFBGA-100", "FBGA-100"),
        theta_jb_c_per_w=16.0,
        theta_jc_top_c_per_w=12.0,
        theta_ja_ref_c_per_w=39.0,
        body_size_mm=(8.0, 8.0),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="ST TFBGA-100 / JEDEC MO-275 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="BGA-256",
        aliases=(
            "TFBGA-256",
            "LFBGA-256",
            "FBGA-256",
            "PBGA-256",
            "CABGA-256",
        ),
        theta_jb_c_per_w=10.5,
        theta_jc_top_c_per_w=7.5,
        theta_ja_ref_c_per_w=26.0,
        body_size_mm=(14.0, 14.0),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="JEDEC MO-275 / SoC BGA-256 (14x14mm) 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="FBGA-315",
        aliases=(
            "LPDDR5-315",
            "LPDDR5-315BALL",
            "LPDDR4-200",
            "LPDDR4X-200",
            "FBGA-200",
            "BGA-315",
            "TFBGA-315",
        ),
        theta_jb_c_per_w=11.5,
        theta_jc_top_c_per_w=6.0,
        theta_ja_ref_c_per_w=28.0,
        body_size_mm=(15.0, 12.4),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=105.0,
        source_note="JEDEC MO-275 / Micron & Samsung LPDDR5 315-ball FBGA (15x12.4mm) 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="FCBGA-676",
        aliases=(
            "FFG-676",
            "FCCSP-698",
            "BGA-676",
        ),
        theta_jb_c_per_w=7.5,
        theta_jc_top_c_per_w=2.5,
        theta_ja_ref_c_per_w=19.0,
        body_size_mm=(17.0, 17.0),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="Medium flip-chip BGA / FCCSP (15–19 mm), estimated package template",
    ),
    PackageThermalTemplate(
        package_family="FCBGA-1088",
        aliases=("BGA-1088",),
        theta_jb_c_per_w=5.5,
        theta_jc_top_c_per_w=1.5,
        theta_ja_ref_c_per_w=14.5,
        body_size_mm=(23.0, 23.0),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="Large flip-chip BGA (23x23 mm), estimated package template",
    ),
    # ---- Through-hole DIP & Isolated Modules / Wide-body Optocouplers ----
    PackageThermalTemplate(
        package_family="DIP-8",
        aliases=("PDIP-8", "CDIP-8", "DIP-8P"),
        theta_jb_c_per_w=55.0,
        theta_jc_top_c_per_w=45.0,
        theta_ja_ref_c_per_w=100.0,
        body_size_mm=(9.5, 6.4),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI P (PDIP-8, JEDEC MS-001) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="DIP-16",
        aliases=("PDIP-16", "DIP-14", "PDIP-14", "DIP-16P", "DIP-18", "DIP-20"),
        theta_jb_c_per_w=42.0,
        theta_jc_top_c_per_w=34.0,
        theta_ja_ref_c_per_w=78.0,
        body_size_mm=(19.3, 6.4),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI N (PDIP-16, JEDEC MS-001) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="DIP-40",
        aliases=("PDIP-40", "DIP-40P", "DIP-28", "PDIP-28"),
        theta_jb_c_per_w=26.0,
        theta_jc_top_c_per_w=20.0,
        theta_ja_ref_c_per_w=52.0,
        body_size_mm=(52.0, 13.7),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="JEDEC MS-011 / STC89C52RC PDIP-40 (52x13.7mm) typical",
    ),
    PackageThermalTemplate(
        package_family="SMD-8",
        aliases=("SMD-8P", "SOP-8W", "SOIC-8W", "DIP-8-SMD"),
        theta_jb_c_per_w=48.0,
        theta_jc_top_c_per_w=52.0,
        theta_ja_ref_c_per_w=95.0,
        body_size_mm=(9.8, 6.6),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="Broadcom / Toshiba wide-body SMD-8 optocoupler/isolator (9.8x6.6mm) typical",
    ),
    PackageThermalTemplate(
        package_family="PWRM-TH",
        aliases=("SIP-4", "SIP-4P", "PWRM-TH-4P", "PWRM-SMD"),
        theta_jb_c_per_w=35.0,
        theta_jc_top_c_per_w=25.0,
        theta_ja_ref_c_per_w=65.0,
        body_size_mm=(19.6, 6.0),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=105.0,
        source_note="Mornsun B0505S/F0505S/F2403S-1WR3 SIP-4 & SMD isolated power module typical",
    ),
    # ---- SMD Power / Shunt Chip Resistors (selectable, not auto-matched on signal R/C) ----
    PackageThermalTemplate(
        package_family="CHIP-0402",
        aliases=("RES-0402", "WSL-0402", "SHUNT-0402"),
        theta_jb_c_per_w=95.0,
        theta_jc_top_c_per_w=140.0,
        theta_ja_ref_c_per_w=260.0,
        body_size_mm=(1.0, 0.5),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=155.0,
        source_note="Vishay D/CRCW0402 e3 / Yageo 0402 chip resistor JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="CHIP-0603",
        aliases=("RES-0603", "WSL-0603", "SHUNT-0603"),
        theta_jb_c_per_w=65.0,
        theta_jc_top_c_per_w=105.0,
        theta_ja_ref_c_per_w=195.0,
        body_size_mm=(1.6, 0.8),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=155.0,
        source_note="Vishay WSL0603 / D/CRCW0603 chip resistor JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="CHIP-0805",
        aliases=("RES-0805", "WSL-0805", "SHUNT-0805"),
        theta_jb_c_per_w=48.0,
        theta_jc_top_c_per_w=85.0,
        theta_ja_ref_c_per_w=150.0,
        body_size_mm=(2.0, 1.25),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=155.0,
        source_note="Vishay WSL0805 / D/CRCW0805 chip resistor JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="CHIP-1206",
        aliases=("RES-1206", "WSL-1206", "SHUNT-1206"),
        theta_jb_c_per_w=32.0,
        theta_jc_top_c_per_w=65.0,
        theta_ja_ref_c_per_w=110.0,
        body_size_mm=(3.2, 1.6),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=155.0,
        source_note="Vishay WSL1206 / Yageo RL1206 current-sense resistor JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="CHIP-2512",
        aliases=("RES-2512", "WSL-2512", "SHUNT-2512"),
        theta_jb_c_per_w=12.0,
        theta_jc_top_c_per_w=35.0,
        theta_ja_ref_c_per_w=55.0,
        body_size_mm=(6.35, 3.2),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=155.0,
        source_note="Vishay WSL2512 / Yageo RL2512 1W metal-strip shunt JEDEC 2s2p typical",
    ),
)

PACKAGE_TEMPLATES: dict[str, PackageThermalTemplate] = {
    tpl.package_family: tpl for tpl in _PACKAGE_TEMPLATES
}


def _normalize_key(raw: str) -> str:
    """Normalize package family / alias string for case- and separator-insensitive lookup."""
    return re.sub(r"[\s_\-]+", "", raw.strip().upper())


_LOOKUP_INDEX: dict[str, PackageThermalTemplate] = {}
for _tpl in _PACKAGE_TEMPLATES:
    for _raw_key in (_tpl.package_family, *_tpl.aliases):
        _norm = _normalize_key(_raw_key)
        if _norm in _LOOKUP_INDEX:
            raise ValueError(
                f"Duplicate thermal package lookup key {_norm!r} ({_raw_key!r}) between "
                f"{_LOOKUP_INDEX[_norm].package_family!r} and {_tpl.package_family!r}."
            )
        _LOOKUP_INDEX[_norm] = _tpl


# ---------------------------------------------------------------------------
# Public catalog lookup API
# ---------------------------------------------------------------------------


def _ota_templates() -> tuple[dict[str, PackageThermalTemplate], dict[str, PackageThermalTemplate]]:
    ota_raw = get_ota_domain("thermal_packages").get("templates")
    if not ota_raw:
        return {}, {}
    by_fam: dict[str, PackageThermalTemplate] = {}
    index: dict[str, PackageThermalTemplate] = {}
    for _fam, spec in ota_raw.items():
        tpl = PackageThermalTemplate(
            package_family=spec["package_family"],
            aliases=tuple(spec.get("aliases", ())),
            theta_jb_c_per_w=spec["theta_jb_c_per_w"],
            theta_jc_top_c_per_w=spec["theta_jc_top_c_per_w"],
            theta_ja_ref_c_per_w=spec["theta_ja_ref_c_per_w"],
            body_size_mm=(spec["body_size_mm"][0], spec["body_size_mm"][1]),
            has_exposed_pad=bool(spec.get("has_exposed_pad", False)),
            epad_ratio=spec.get("epad_ratio", 0.0),
            default_tj_max_c=spec.get("default_tj_max_c", 125.0),
            source_note=spec.get("source_note", "OTA thermal package template"),
        )
        by_fam[tpl.package_family] = tpl
        index[_normalize_key(tpl.package_family)] = tpl
        for alias in tpl.aliases:
            index[_normalize_key(alias)] = tpl
    return by_fam, index


def get_package_template(family: str) -> PackageThermalTemplate:
    """Return the ``PackageThermalTemplate`` for a canonical family or alias.

    Lookup is case-insensitive and ignores hyphens, underscores, and whitespace.
    Raises ``KeyError`` if no template matches ``family``.
    """
    key = _normalize_key(family)
    _, ota_index = _ota_templates()
    if key in ota_index:
        return ota_index[key]
    if key in _LOOKUP_INDEX:
        return _LOOKUP_INDEX[key]
    available = ", ".join(tpl.package_family for tpl in _PACKAGE_TEMPLATES)
    raise KeyError(f"Unknown package family {family!r}. Available: {available}")


def list_package_templates(*, has_exposed_pad: bool | None = None) -> list[PackageThermalTemplate]:
    """Return all registered package thermal templates, optionally filtered by EPAD presence."""
    ota_by_fam, _ = _ota_templates()
    merged = {**PACKAGE_TEMPLATES, **ota_by_fam} if ota_by_fam else PACKAGE_TEMPLATES
    templates = list(merged.values())
    if has_exposed_pad is None:
        return templates
    return [tpl for tpl in templates if tpl.has_exposed_pad is has_exposed_pad]


# ---------------------------------------------------------------------------
# Regex footprint matcher (JLC EDA Pro / EasyEDA & KiCad conventions)
# ---------------------------------------------------------------------------

# Dimension extractors: JLC "L4.0-W4.0" or KiCad "4x4mm" / "3.9x4.9mm" / "5x6"
_DIM_LW_RE = re.compile(r"(?<![A-Z0-9])L(\d+(?:\.\d+)?)[-x_]W(\d+(?:\.\d+)?)", re.I)
_DIM_AXB_RE = re.compile(
    r"(?<![A-Z0-9])(\d+(?:\.\d+)?)\s*[xX]\s*(\d+(?:\.\d+)?)\s*(?:mm)?(?![A-Z0-9])"
)
# Exclude EPAD dimensions like "EP2.6x2.6mm" when scanning body dimensions
_EP_DIM_STRIP_RE = re.compile(r"EP\d+(?:\.\d+)?[xX]\d+(?:\.\d+)?(?:mm)?", re.I)
_EPAD_TOKEN_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:1?EP(?:\d+(?:\.\d+)?)?|EPAD|POWERPAD|THERMALPAD)(?:$|[^A-Z0-9])",
    re.I,
)

# Family regexes (ordered from most specific to most general)
_DIRECTFET_RE = re.compile(
    r"(?<![A-Z0-9])(?:DIRECTFET\w*|IRF7480\w*|IRF67\d\d\w*|IRF68\d\d\w*|AUIRF\d+M\w*)(?![A-Z0-9])",
    re.I,
)
_TOLL_RE = re.compile(
    r"(?<![A-Z0-9])(?:TOLL(?:[-_]?\d+)?|MO[-_]?299|H[-_]?PSOF\d*|PG[-_]?HSOF[-_]?\d+)(?![A-Z0-9])",
    re.I,
)
_TO263_RE = re.compile(r"(?<![A-Z0-9])(?:TO[-_]?263|D2PAK|DDPAK|SOT[-_]?404)(?![A-Z0-9])", re.I)
_TO252_RE = re.compile(r"(?<![A-Z0-9])(?:TO[-_]?252|DPAK|SOT[-_]?428)(?![A-Z0-9])", re.I)
_TO220_RE = re.compile(r"(?<![A-Z0-9])TO[-_]?220(?:AB|FP)?(?:[-_]\d+)?(?![A-Z0-9])", re.I)
_TO92_RE = re.compile(r"(?<![A-Z0-9])(?:TO[-_]?92(?:[-_]\d+L?)?|TO[-_]?226AA)(?![A-Z0-9])", re.I)

_SOT223_RE = re.compile(r"(?<![A-Z0-9])(?:SOT[-_]?223|TO[-_]?261)(?![A-Z0-9])", re.I)
_SOT89_RE = re.compile(r"(?<![A-Z0-9])(?:SOT[-_]?89|TO[-_]?243|SC[-_]?62)(?![A-Z0-9])", re.I)
_SOT563_RE = re.compile(r"(?<![A-Z0-9])SOT[-_]?(?:563|583)(?:[-_]\d+)?(?![A-Z0-9])", re.I)
_SC70_RE = re.compile(
    r"(?<![A-Z0-9])(?:SC[-_]?70|SOT[-_]?323|SOT[-_]?353|SOT[-_]?363)(?![A-Z0-9])",
    re.I,
)
_SOD123_RE = re.compile(r"(?<![A-Z0-9])(?:SOD[-_]?123[A-Z]*|DO[-_]?219AD)(?![A-Z0-9])", re.I)
_SOD523_RE = re.compile(r"(?<![A-Z0-9])(?:SOD[-_]?523[A-Z]*|SC[-_]?79)(?![A-Z0-9])", re.I)
_SOD323_RE = re.compile(r"(?<![A-Z0-9])(?:SOD[-_]?323[A-Z]*|SC[-_]?76)(?![A-Z0-9])", re.I)
_DO214AC_RE = re.compile(r"(?<![A-Z0-9])(?:DO[-_]?214AC|SMA[FG]?)(?![A-Z0-9]|[-_]?[JK])", re.I)
_DO214AA_RE = re.compile(r"(?<![A-Z0-9])(?:DO[-_]?214AA|SMB[FG]?)(?![A-Z0-9]|[-_]?J)", re.I)
_DO214AB_RE = re.compile(r"(?<![A-Z0-9])(?:DO[-_]?214AB|SMC[FG]?)(?![A-Z0-9]|[-_]?J)", re.I)
_SOT25_RE = re.compile(r"(?<![A-Z0-9])SOT[-_]?25(?:[-_]?5L?)?(?![A-Z0-9])", re.I)
_SOT26_RE = re.compile(r"(?<![A-Z0-9])SOT[-_]?26(?:[-_]?6L?)?(?![A-Z0-9])", re.I)
_SOT23_RE = re.compile(
    r"(?<![A-Z0-9])(?:T?SOT[-_]?(?:23|143)|TO[-_]?(?:236(?:AB)?|253)|SC[-_]?59|SC[-_]?74A?)"
    r"(?:[-_]?(\d+)(?:L)?)?(?![A-Z0-9])",
    re.I,
)
_USIP_RE = re.compile(r"(?<![A-Z0-9])USIP(?:[-_]?\d+)?(?![A-Z0-9])", re.I)
_PWRM_RE = re.compile(
    r"(?<![A-Z0-9])(?:PWRM[-_]?(?:TH|SMD)|SIP[-_]?[4-7]P?|PW\d{2}ASAB)(?![A-Z0-9])",
    re.I,
)
_RF_MODULE_RE = re.compile(
    r"(?<![A-Z0-9])(?:BULETM[-_]?SMD|WROOM|WROVER|MINI[-_]?1U?|AN3034|QCC30\d\d)(?![A-Z0-9])",
    re.I,
)
_OPTO_LGA12_RE = re.compile(
    r"(?<![A-Z0-9])(?:OPTO[-_]?SMD[-_]?12P\w*|VL53L0\w*|VL53L1\w*)(?![A-Z0-9])",
    re.I,
)
_IP2368_RE = re.compile(r"(?<![A-Z0-9])IP236[689]\w*(?![A-Z0-9])", re.I)
_SMD_OPTO_RE = re.compile(r"^SMD[-_]?(?:6|8)P?(?![A-Z0-9])", re.I)
_DIP_RE = re.compile(r"(?<![A-Z0-9])[PC]?DIP[-_]?(\d+)P?(?![A-Z0-9])", re.I)

_POWER_DFN_5X6_RE = re.compile(
    r"(?<![A-Z0-9])(?:PG[-_]?)?(?:TDSON[-_]?8|LFPAK56|SO[-_]?8FL|POWERPAK[-_]?SO[-_]?8|POWERDI[-_]?5060(?:[-_]?\d+)?)(?![A-Z0-9])",
    re.I,
)
_POWERPAK_1212_RE = re.compile(
    r"(?<![A-Z0-9])(?:POWERPAK[-_]?1212|POWERDI[-_]?3333(?:[-_]?\d+)?)(?![A-Z0-9])",
    re.I,
)

_QFN_RE = re.compile(
    r"(?<![A-Z0-9])(?:[EHLMSTVWUX]?QFN|[UVWH]?FQFPN|QFPN|MLF|MLP)(?:[-_]?(\d+)[A-Z]?)?(?![A-Z0-9])",
    re.I,
)
_LFCSP_RE = re.compile(r"(?<![A-Z0-9])LFCSP(?:[-_]?(\d+)[A-Z]?)?(?![A-Z0-9])", re.I)
_DFN_RE = re.compile(
    r"(?<![A-Z0-9])(?:[PTVWUX]?DFN|(?:H?V|[LWUX])?SON)(?:[-_]?(\d+)[A-Z]?)?(?![A-Z0-9])",
    re.I,
)
_LGA_RE = re.compile(r"(?<![A-Z0-9])(?:FC|EC|[HVTU])?LGA(?:[-_]?(\d+)L?)?(?![A-Z0-9])", re.I)
_WLCSP_RE = re.compile(r"(?<![A-Z0-9])(?:WLCSP|DSBGA)(?:[-_]?(\d+))?(?![A-Z0-9])", re.I)

_HTSSOP_RE = re.compile(r"(?<![A-Z0-9])[HE]TSSOP(?:[-_]?(\d+))?(?![A-Z0-9])", re.I)
_TSSOP_RE = re.compile(r"(?<![A-Z0-9])(?:TSSOP|[QS]SOP)(?:[-_]?(\d+))?(?![A-Z0-9])", re.I)
_EMSOP_RE = re.compile(r"(?<![A-Z0-9])(?:EMSOP|HVSSOP)(?:[-_]?(\d+))?(?![A-Z0-9])", re.I)
_MSOP_RE = re.compile(
    r"(?<![A-Z0-9])(?:MSOP|VSSOP|MINISO|UMAX)(?:[-_]?(\d+))?(?![A-Z0-9])",
    re.I,
)
_ESOP_RE = re.compile(
    r"(?<![A-Z0-9])(?:ESSOP|ESOP|HSOP|HSOIC|PSOP)(?:[-_]?(\d+))?(?![A-Z0-9])",
    re.I,
)
_SOIC_RE = re.compile(r"(?<![A-Z0-9])(?:SOIC|SOP|SO)[-_]?(\d+)(?![A-Z0-9])", re.I)

_QFP_RE = re.compile(r"(?<![A-Z0-9])[EH]?[LT]?QFP(?:[-_]?(\d+))?(?![A-Z0-9])", re.I)
_LPDDR_RE = re.compile(r"(?<![A-Z0-9])LPDDR\d*X?(?:[-_]?(\d+)(?:BALL)?)?(?![A-Z0-9])", re.I)
_BGA_RE = re.compile(
    r"(?<![A-Z0-9])(?:(?:FC|TF|LF|UF|CA|FB|PB|VFB|L|T|U|F|P)?BGA|FCCSP|FFG)"
    r"(?:[-_]?(\d+))?(?![A-Z0-9])",
    re.I,
)


def _extract_body_dims_mm(name: str) -> tuple[float, float] | None:
    """Extract (dim_a_mm, dim_b_mm) body dimensions from a footprint name if present."""
    cleaned = _EP_DIM_STRIP_RE.sub("", name)
    m = _DIM_LW_RE.search(cleaned)
    if m:
        return (float(m.group(1)), float(m.group(2)))
    for m in _DIM_AXB_RE.finditer(cleaned):
        a, b = float(m.group(1)), float(m.group(2))
        # Reject implausible body sizes (e.g. pin header "1x4" or pitch)
        if 1.0 <= a <= 40.0 and 1.0 <= b <= 40.0:
            return (a, b)
    return None


def _has_epad_hint(name: str, has_large_center_pad: bool) -> bool:
    return has_large_center_pad or bool(_EPAD_TOKEN_RE.search(name))


def _match_qfn(
    name: str,
    pin_str: str | None,
    pad_count: int | None,
    has_large_center_pad: bool,
) -> PackageThermalTemplate:
    dims = _extract_body_dims_mm(name)
    if dims is not None:
        side = max(dims)
        if side <= 2.2:
            return PACKAGE_TEMPLATES["QFN-2x2-EP"]
        if side <= 2.7:
            return PACKAGE_TEMPLATES["QFN-14-EP"]
        if side <= 3.5:
            return PACKAGE_TEMPLATES["QFN-3x3-EP"]
        if side <= 4.5:
            return PACKAGE_TEMPLATES["QFN-4x4-EP"]
        if side <= 5.5:
            return PACKAGE_TEMPLATES["QFN-5x5-EP"]
        if side <= 6.5:
            return PACKAGE_TEMPLATES["QFN-6x6-EP"]
        if side <= 7.5:
            return PACKAGE_TEMPLATES["QFN-7x7-EP"]
        if side <= 8.5:
            return PACKAGE_TEMPLATES["QFN-8x8-EP"]
        if side <= 9.5:
            return PACKAGE_TEMPLATES["QFN-9x9-EP"]
        if side <= 11.0:
            return PACKAGE_TEMPLATES["QFN-10x10-EP"]
        return PACKAGE_TEMPLATES["QFN-12x12-EP"]

    pins = int(pin_str) if pin_str else None
    if pins is None and pad_count is not None:
        pins = pad_count - 1 if (has_large_center_pad or pad_count % 2 == 1) else pad_count
    if pins is not None:
        if pins <= 8:
            return PACKAGE_TEMPLATES["QFN-2x2-EP"]
        if pins <= 14:
            return PACKAGE_TEMPLATES["QFN-14-EP"]
        if pins <= 20:
            return PACKAGE_TEMPLATES["QFN-3x3-EP"]
        if pins <= 28:
            return PACKAGE_TEMPLATES["QFN-4x4-EP"]
        if pins <= 40:
            return PACKAGE_TEMPLATES["QFN-5x5-EP"]
        if pins <= 56:
            return PACKAGE_TEMPLATES["QFN-7x7-EP"]
        if pins <= 68:
            return PACKAGE_TEMPLATES["QFN-8x8-EP"]
        if pins <= 76:
            return PACKAGE_TEMPLATES["QFN-9x9-EP"]
        if pins <= 88:
            return PACKAGE_TEMPLATES["QFN-10x10-EP"]
        return PACKAGE_TEMPLATES["QFN-12x12-EP"]
    return PACKAGE_TEMPLATES["QFN-4x4-EP"]


def _match_dfn(
    name: str,
    pin_str: str | None,
    pad_count: int | None,
) -> PackageThermalTemplate:
    dims = _extract_body_dims_mm(name)
    if dims is not None:
        max_dim = max(dims)
        min_dim = min(dims)
        if max_dim <= 2.5:
            return PACKAGE_TEMPLATES["DFN-2x2-EP"]
        if max_dim <= 3.3 and min_dim <= 2.3:
            return PACKAGE_TEMPLATES["DFN-3x2-EP"]
        if max_dim <= 4.0:
            return PACKAGE_TEMPLATES["DFN-3x3-EP"]
        return PACKAGE_TEMPLATES["DFN-5x6-EP"]

    pins = int(pin_str) if pin_str else pad_count
    if pins is not None and pins <= 6:
        return PACKAGE_TEMPLATES["DFN-2x2-EP"]
    return PACKAGE_TEMPLATES["DFN-3x3-EP"]


def _match_lqfp(
    name: str,
    pin_str: str | None,
    pad_count: int | None,
    epad_hint: bool = False,
) -> PackageThermalTemplate:
    pins = int(pin_str) if pin_str else pad_count
    has_ep = epad_hint or bool(re.search(r"(?<![A-Z0-9])[EH][LT]?QFP", name, re.I))
    if pins is None:
        return PACKAGE_TEMPLATES["LQFP-64-EP"] if has_ep else PACKAGE_TEMPLATES["LQFP-48"]
    if pins <= 36:
        return PACKAGE_TEMPLATES["LQFP-32"]
    if pins <= 56:
        return PACKAGE_TEMPLATES["LQFP-64-EP"] if has_ep else PACKAGE_TEMPLATES["LQFP-48"]
    if pins <= 80:
        return PACKAGE_TEMPLATES["LQFP-64-EP"] if has_ep else PACKAGE_TEMPLATES["LQFP-64"]
    if pins <= 120:
        return PACKAGE_TEMPLATES["LQFP-100-EP"] if has_ep else PACKAGE_TEMPLATES["LQFP-100"]
    return PACKAGE_TEMPLATES["LQFP-128-EP"] if has_ep else PACKAGE_TEMPLATES["LQFP-144"]


def _match_bga(name: str, pin_str: str | None, pad_count: int | None) -> PackageThermalTemplate:
    pins = int(pin_str) if pin_str else pad_count
    dims = _extract_body_dims_mm(name)
    if pins == 1088 or (dims and min(dims) >= 21) or (not dims and (pins or 0) >= 900):
        return PACKAGE_TEMPLATES["FCBGA-1088"]
    if dims and min(dims) >= 15 and re.search(r"FCBGA|FCCSP|FFG", name, re.I):
        return PACKAGE_TEMPLATES["FCBGA-676"]
    if pins == 200 and re.search(r"FBGA", name, re.I):
        return PACKAGE_TEMPLATES["FBGA-315"]
    if pins is None:
        return PACKAGE_TEMPLATES["BGA-100"]
    if pins <= 80:
        return PACKAGE_TEMPLATES["BGA-64"]
    if pins <= 160:
        return PACKAGE_TEMPLATES["BGA-100"]
    if pins <= 280:
        return PACKAGE_TEMPLATES["BGA-256"]
    if pins <= 400:
        return PACKAGE_TEMPLATES["FBGA-315"]
    return PACKAGE_TEMPLATES["FCBGA-676"]


def _match_lga(name: str, pin_str: str | None, pad_count: int | None) -> PackageThermalTemplate:
    if "FCLGA" in name.upper() or "FC-LGA" in name.upper():
        return PACKAGE_TEMPLATES["FCLGA-8"]
    dims = _extract_body_dims_mm(name)
    if dims is not None:
        return PACKAGE_TEMPLATES["LGA-14"] if max(dims) <= 3.2 else PACKAGE_TEMPLATES["LGA-16"]
    pins = int(pin_str) if pin_str else pad_count
    if pins is not None and pins <= 14:
        return PACKAGE_TEMPLATES["LGA-14"]
    return PACKAGE_TEMPLATES["LGA-16"]


def _match_wlcsp(name: str, pin_str: str | None, pad_count: int | None) -> PackageThermalTemplate:
    dims = _extract_body_dims_mm(name)
    if dims is not None:
        area = dims[0] * dims[1]
        if area <= 2.2:
            return PACKAGE_TEMPLATES["WLCSP-9"]
        if area <= 5.0:
            return PACKAGE_TEMPLATES["WLCSP-20"]
        return PACKAGE_TEMPLATES["WLCSP-36"]
    pins = int(pin_str) if pin_str else pad_count
    if pins is None:
        return PACKAGE_TEMPLATES["WLCSP-20"]
    if pins <= 12:
        return PACKAGE_TEMPLATES["WLCSP-9"]
    if pins <= 25:
        return PACKAGE_TEMPLATES["WLCSP-20"]
    return PACKAGE_TEMPLATES["WLCSP-36"]


def _match_dip(pin_str: str | None, pad_count: int | None) -> PackageThermalTemplate:
    pins = int(pin_str) if pin_str else pad_count
    if pins is None or pins <= 10:
        return PACKAGE_TEMPLATES["DIP-8"]
    if pins <= 22:
        return PACKAGE_TEMPLATES["DIP-16"]
    return PACKAGE_TEMPLATES["DIP-40"]


def match_package_template(
    footprint: str,
    *,
    pad_count: int | None = None,
    has_large_center_pad: bool = False,
) -> PackageThermalTemplate | None:
    """Match a JLC EDA / EasyEDA or KiCad footprint name to a ``PackageThermalTemplate``.

    Args:
        footprint: Raw footprint string (e.g. ``"QFN-24_L4.0-W4.0-P0.50-TL-EP"``,
            ``"Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"``, ``"SOT-223-3_L6.5-W3.4"``).
        pad_count: Optional total copper pad count on the component to disambiguate
            pin-count variants when omitted from the footprint name.
        has_large_center_pad: True when board geometry detects a large center thermal
            pad (EPAD), upgrading e.g. ``SOIC-8`` -> ``SOP-8-EP`` or ``MSOP-8`` -> ``MSOP-8-EP``.

    Returns:
        Matching ``PackageThermalTemplate`` or ``None`` if the footprint is unrecognized
        (e.g. chip passives, connectors, mounting holes).
    """
    raw = footprint.strip()
    if not raw:
        return None

    # Strip KiCad library prefix ("Package_TO_SOT_SMD:TDSON-8-1" -> "TDSON-8-1")
    name = raw.split(":", 1)[1].strip() if ":" in raw else raw
    if not name:
        return None

    # 1. Exact canonical family / alias match (fast path; OTA takes precedence)
    norm = _normalize_key(name)
    ota_by_fam, ota_index = _ota_templates()
    if norm in ota_index:
        return ota_index[norm]
    if norm in _LOOKUP_INDEX:
        tpl = _LOOKUP_INDEX[norm]
        # Disambiguate generic "SOT-23" via pad_count when pin count is omitted
        if norm == "SOT23" and pad_count in (5, 6):
            fam = f"SOT-23-{pad_count}"
            return ota_by_fam.get(fam, PACKAGE_TEMPLATES[fam])
        # Upgrade non-EPAD SOIC/MSOP/TSSOP if board geometry reports a large center pad
        if has_large_center_pad and not tpl.has_exposed_pad:
            if tpl.package_family == "SOIC-8":
                return ota_by_fam.get("SOP-8-EP", PACKAGE_TEMPLATES["SOP-8-EP"])
            if tpl.package_family == "SOIC-20":
                return ota_by_fam.get("SOIC-20-EP", PACKAGE_TEMPLATES["SOIC-20-EP"])
            if tpl.package_family == "MSOP-8":
                return ota_by_fam.get("MSOP-8-EP", PACKAGE_TEMPLATES["MSOP-8-EP"])
            if tpl.package_family == "MSOP-10":
                return ota_by_fam.get("ESSOP-10", PACKAGE_TEMPLATES["ESSOP-10"])
            if tpl.package_family == "TSSOP-16":
                return ota_by_fam.get("TSSOP-20-EP", PACKAGE_TEMPLATES["TSSOP-20-EP"])
        return ota_by_fam.get(tpl.package_family, tpl)
    # Substring match against OTA template families/aliases for custom footprint strings
    # (runs after exact built-in matches; longest key wins to prevent short aliases hijacking).
    if ota_index:
        best_ota = None
        best_len = 0
        for ota_key, ota_tpl in ota_index.items():
            if len(ota_key) >= 4 and len(ota_key) > best_len and ota_key in norm:
                best_ota = ota_tpl
                best_len = len(ota_key)
        if best_ota is not None:
            return best_ota

    # 2. Power tab & through-hole transistor packages (check DirectFET/TOLL/TO-263 before TO-252)
    if _DIRECTFET_RE.search(name):
        return PACKAGE_TEMPLATES["DIRECTFET-ME"]
    if _TOLL_RE.search(name):
        return PACKAGE_TEMPLATES["TOLL-8"]
    if _TO263_RE.search(name):
        return PACKAGE_TEMPLATES["TO-263"]
    if _TO252_RE.search(name):
        return PACKAGE_TEMPLATES["TO-252"]
    if _TO220_RE.search(name):
        return PACKAGE_TEMPLATES["TO-220"]
    if _TO92_RE.search(name):
        return PACKAGE_TEMPLATES["TO-92"]

    # 3. Small-signal / LDO SOT & SOD & MicroSiP packages (specific before generic SOT-23)
    if _SOT223_RE.search(name):
        return PACKAGE_TEMPLATES["SOT-223"]
    if _SOT89_RE.search(name):
        return PACKAGE_TEMPLATES["SOT-89"]
    if _SOT563_RE.search(name):
        return PACKAGE_TEMPLATES["SOT-563"]
    if _SC70_RE.search(name):
        return PACKAGE_TEMPLATES["SC-70"]
    if _SOD123_RE.search(name):
        return PACKAGE_TEMPLATES["SOD-123"]
    if _SOD523_RE.search(name):
        return PACKAGE_TEMPLATES["SOD-523"]
    if _SOD323_RE.search(name):
        return PACKAGE_TEMPLATES["SOD-323"]
    if _DO214AB_RE.search(name):
        return PACKAGE_TEMPLATES["DO-214AB"]
    if _DO214AA_RE.search(name):
        return PACKAGE_TEMPLATES["DO-214AA"]
    if _DO214AC_RE.search(name):
        return PACKAGE_TEMPLATES["DO-214AC"]
    if _USIP_RE.search(name):
        return PACKAGE_TEMPLATES["USIP-8"]
    if _PWRM_RE.search(name):
        return PACKAGE_TEMPLATES["PWRM-TH"]
    if _RF_MODULE_RE.search(name):
        return PACKAGE_TEMPLATES["RF-MODULE-SMD"]
    if _OPTO_LGA12_RE.search(name):
        return PACKAGE_TEMPLATES["LGA-14"]
    if _IP2368_RE.search(name):
        return PACKAGE_TEMPLATES["QFN-7x7-EP"]
    if _SOT25_RE.search(name):
        return PACKAGE_TEMPLATES["SOT-23-5"]
    if _SOT26_RE.search(name):
        return PACKAGE_TEMPLATES["SOT-23-6"]

    m_sot23 = _SOT23_RE.search(name)
    if m_sot23:
        pins = int(m_sot23.group(1)) if m_sot23.group(1) else pad_count
        if pins == 5:
            return PACKAGE_TEMPLATES["SOT-23-5"]
        if pins == 6:
            return PACKAGE_TEMPLATES["SOT-23-6"]
        if pins is not None and pins >= 8:
            return PACKAGE_TEMPLATES["SOT-23-8"]
        return PACKAGE_TEMPLATES["SOT-23-3"]

    # 4. Special power MOSFET DFN packages (before generic SO/DFN)
    if _POWERPAK_1212_RE.search(name):
        return PACKAGE_TEMPLATES["DFN-3x3-EP"]
    if _POWER_DFN_5X6_RE.search(name):
        return PACKAGE_TEMPLATES["DFN-5x6-EP"]

    # 5. QFN / LFCSP / DFN / WSON / LGA / WLCSP
    m_qfn = _QFN_RE.search(name)
    if m_qfn:
        return _match_qfn(name, m_qfn.group(1), pad_count, has_large_center_pad)

    m_lfcsp = _LFCSP_RE.search(name)
    if m_lfcsp:
        pins = int(m_lfcsp.group(1)) if m_lfcsp.group(1) else pad_count
        if pins is not None and pins <= 10:
            return _match_dfn(name, m_lfcsp.group(1), pad_count)
        return _match_qfn(name, m_lfcsp.group(1), pad_count, has_large_center_pad)

    m_dfn = _DFN_RE.search(name)
    if m_dfn:
        return _match_dfn(name, m_dfn.group(1), pad_count)

    m_lga = _LGA_RE.search(name)
    if m_lga:
        return _match_lga(name, m_lga.group(1), pad_count)

    m_wlcsp = _WLCSP_RE.search(name)
    if m_wlcsp:
        return _match_wlcsp(name, m_wlcsp.group(1), pad_count)

    # 6. High-pin MCU / SoC / Memory (LQFP / TQFP / LPDDR / BGA)
    epad_hint = _has_epad_hint(name, has_large_center_pad)

    m_qfp = _QFP_RE.search(name)
    if m_qfp:
        return _match_lqfp(name, m_qfp.group(1), pad_count, epad_hint=epad_hint)

    if _LPDDR_RE.search(name):
        return PACKAGE_TEMPLATES["FBGA-315"]

    m_bga = _BGA_RE.search(name)
    if m_bga:
        return _match_bga(name, m_bga.group(1), pad_count)

    # 7. TSSOP / MSOP / SOIC / SOP (EPAD-aware)

    if _HTSSOP_RE.search(name):
        return PACKAGE_TEMPLATES["TSSOP-20-EP"]

    m_tssop = _TSSOP_RE.search(name)
    if m_tssop:
        if epad_hint:
            return PACKAGE_TEMPLATES["TSSOP-20-EP"]
        pins = int(m_tssop.group(1)) if m_tssop.group(1) else pad_count
        if pins is not None and pins <= 8:
            return PACKAGE_TEMPLATES["TSSOP-8"]
        if pins is not None and 12 <= pins <= 14:
            return PACKAGE_TEMPLATES["TSSOP-14"]
        return PACKAGE_TEMPLATES["TSSOP-16"]

    m_emsop = _EMSOP_RE.search(name)
    if m_emsop:
        pins = int(m_emsop.group(1)) if m_emsop.group(1) else pad_count
        if pins is not None and 10 <= pins <= 12:
            return PACKAGE_TEMPLATES["ESSOP-10"]
        return PACKAGE_TEMPLATES["MSOP-8-EP"]

    m_msop = _MSOP_RE.search(name)
    if m_msop:
        pins = int(m_msop.group(1)) if m_msop.group(1) else pad_count
        if epad_hint:
            if pins is not None and 10 <= pins <= 12:
                return PACKAGE_TEMPLATES["ESSOP-10"]
            return PACKAGE_TEMPLATES["MSOP-8-EP"]
        if pins is not None and 10 <= pins <= 12:
            return PACKAGE_TEMPLATES["MSOP-10"]
        return PACKAGE_TEMPLATES["MSOP-8"]

    m_esop = _ESOP_RE.search(name)
    if m_esop:
        pins = int(m_esop.group(1)) if m_esop.group(1) else pad_count
        if pins is not None and pins >= 16:
            return PACKAGE_TEMPLATES["SOIC-20-EP"]
        if pins is not None and 10 <= pins <= 12:
            return PACKAGE_TEMPLATES["ESSOP-10"]
        return PACKAGE_TEMPLATES["SOP-8-EP"]

    m_soic = _SOIC_RE.search(name)
    if m_soic:
        pins = int(m_soic.group(1))
        if epad_hint:
            if pins >= 16 or (pad_count is not None and pad_count >= 17):
                return PACKAGE_TEMPLATES["SOIC-20-EP"]
            if 10 <= pins <= 12:
                return PACKAGE_TEMPLATES["ESSOP-10"]
            return PACKAGE_TEMPLATES["SOP-8-EP"]
        if pins >= 18 or (pad_count is not None and pad_count >= 18):
            return PACKAGE_TEMPLATES["SOIC-20"]
        if 12 <= pins <= 14:
            return PACKAGE_TEMPLATES["SOIC-14"]
        if pins >= 15 or (pad_count is not None and pad_count >= 15):
            return PACKAGE_TEMPLATES["SOIC-16"]
        return PACKAGE_TEMPLATES["SOIC-8"]

    # 8. Through-hole DIP & wide-body SMD optocouplers/isolators
    m_dip = _DIP_RE.search(name)
    if m_dip:
        return _match_dip(m_dip.group(1), pad_count)

    if _SMD_OPTO_RE.search(name):
        return PACKAGE_TEMPLATES["SMD-8"]

    return None


# ---------------------------------------------------------------------------
# Power dissipation guidance note helper
# ---------------------------------------------------------------------------


def estimate_power_dissipation_note(
    *,
    role: str = "generic",
    package_family: str | None = None,
    vin_v: float | None = None,
    vout_v: float | None = None,
    iout_a: float | None = None,
    efficiency: float | None = None,
    rds_on_mohm: float | None = None,
    duty_cycle: float = 1.0,
) -> str:
    """Draft a concise power-dissipation guidance note for ``power-intent.yaml``.

    Supports ``role`` values ``"ldo"``, ``"dcdc"`` (or ``"buck"`` / ``"boost"``),
    ``"mosfet"`` (or ``"fet"``), ``"mcu"`` (or ``"ic"``), and ``"generic"``.
    When sufficient operating parameters are supplied, includes an indicative
    power-loss estimate in watts while reminding the engineer to confirm
    ``dissipation_w`` from the datasheet.
    """
    role_norm = role.strip().lower()
    pkg_suffix = ""
    if package_family:
        try:
            tpl = get_package_template(package_family)
            pkg_suffix = (
                f" [pkg={tpl.package_family}, Rjb={tpl.theta_jb_c_per_w:g} C/W, "
                f"Rjc={tpl.theta_jc_top_c_per_w:g} C/W, Tj_max={tpl.default_tj_max_c:g} C]"
            )
        except KeyError:
            pkg_suffix = f" [pkg={package_family}]"

    if role_norm == "ldo":
        base = "LDO dissipation: P = (Vin - Vout) * Iout + Vin * Iq."
        if vin_v is not None and vout_v is not None and iout_a is not None:
            dv = max(0.0, vin_v - vout_v)
            p_est = dv * max(0.0, iout_a)
            return (
                f"{base} Estimated ~{p_est:.3f} W at Vin={vin_v:g} V, "
                f"Vout={vout_v:g} V, Iout={iout_a:g} A; verify and set dissipation_w.{pkg_suffix}"
            )
        return f"{base} Set dissipation_w for worst-case Vin/Iout.{pkg_suffix}"

    if role_norm in {"dcdc", "dc-dc", "buck", "boost", "switching"}:
        base = "DC-DC converter loss: P = Vout * Iout * (1/eta - 1)."
        if vout_v is not None and iout_a is not None and efficiency is not None:
            eta = min(max(efficiency, 0.05), 0.999)
            p_est = max(0.0, vout_v * iout_a) * (1.0 / eta - 1.0)
            return (
                f"{base} Estimated ~{p_est:.3f} W at Vout={vout_v:g} V, "
                f"Iout={iout_a:g} A, eta={eta * 100.0:.1f}%; confirm IC vs inductor share."
                f"{pkg_suffix}"
            )
        return f"{base} Typical eta=85-92%; set dissipation_w from datasheet curves.{pkg_suffix}"

    if role_norm in {"mosfet", "fet", "switch"}:
        base = "MOSFET loss: P_cond = I^2 * Rds(on) * D (+ switching loss P_sw)."
        if iout_a is not None and rds_on_mohm is not None:
            d = min(max(duty_cycle, 0.0), 1.0)
            p_cond = (iout_a**2) * (max(0.0, rds_on_mohm) * 1e-3) * d
            return (
                f"{base} Conduction ~{p_cond:.3f} W at I={iout_a:g} A, "
                f"Rds(on)={rds_on_mohm:g} mOhm, D={d:g} (use hot Rds(on) at Tj)."
                f"{pkg_suffix}"
            )
        return f"{base} Use elevated-Tj Rds(on) and add switching loss if PWM.{pkg_suffix}"

    if role_norm in {"mcu", "soc", "ic", "processor"}:
        base = "IC/MCU dissipation: P = Vdd * Idd_active + P_io."
        if vout_v is not None and iout_a is not None:
            p_est = max(0.0, vout_v * iout_a)
            return (
                f"{base} Estimated ~{p_est:.3f} W at Vdd={vout_v:g} V, "
                f"Idd={iout_a:g} A; confirm active clock/peripheral load.{pkg_suffix}"
            )
        return f"{base} Set dissipation_w from active-mode supply current.{pkg_suffix}"

    return (
        "Estimate device power loss (LDO: dV*I; DC-DC: Pout*(1/eta-1); "
        f"MOSFET: I^2*Rds_on*D) and set dissipation_w.{pkg_suffix}"
    )


# ---------------------------------------------------------------------------
# Datasheet-layered thermal resolution helper
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ResolvedThermalSpec:
    """Resolved component thermal properties layering datasheet overrides above JEDEC fallback."""

    package_family: str | None
    theta_ja_c_per_w: float | None
    theta_jb_c_per_w: float | None
    theta_jc_top_c_per_w: float | None
    tj_max_c: float | None
    body_size_mm: tuple[float, float] | None
    has_exposed_pad: bool
    epad_ratio: float
    source: str
    confidence: str
    basis: str
    theta_ja_provenance: dict[str, Any] | None
    tj_max_provenance: dict[str, Any] | None
    template: PackageThermalTemplate | None = None
    theta_jb_provenance: dict[str, Any] | None = None
    theta_jc_top_provenance: dict[str, Any] | None = None
    theta_jc_bottom_c_per_w: float | None = None
    psi_jt_c_per_w: float | None = None
    psi_jb_c_per_w: float | None = None
    theta_jc_bottom_provenance: dict[str, Any] | None = None
    psi_jt_provenance: dict[str, Any] | None = None
    psi_jb_provenance: dict[str, Any] | None = None
    # Five-dimensional independent status & traceable evidence fields (V1-V6)
    identity_status: str = "footprint_only_unknown_mpn"
    thermal_model_status: str = "template_estimate"
    temp_limit_status: str = "template_default_estimate"
    temp_type: str = "junction"
    operating_max_c: float | None = None
    abs_max_c: float | None = None
    pad_heat_only: bool = False
    fallback_reason: str | None = None
    evidence_sources: tuple[dict[str, Any], ...] = ()
    adoption_conditions: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "package_family": self.package_family,
            "theta_ja_c_per_w": self.theta_ja_c_per_w,
            "theta_jb_c_per_w": self.theta_jb_c_per_w,
            "theta_jc_top_c_per_w": self.theta_jc_top_c_per_w,
            "theta_jc_bottom_c_per_w": self.theta_jc_bottom_c_per_w,
            "psi_jt_c_per_w": self.psi_jt_c_per_w,
            "psi_jb_c_per_w": self.psi_jb_c_per_w,
            "tj_max_c": self.tj_max_c,
            "body_size_mm": list(self.body_size_mm) if self.body_size_mm else None,
            "has_exposed_pad": self.has_exposed_pad,
            "epad_ratio": self.epad_ratio,
            "source": self.source,
            "confidence": self.confidence,
            "basis": self.basis,
            "theta_ja_provenance": self.theta_ja_provenance,
            "theta_jb_provenance": self.theta_jb_provenance,
            "theta_jc_top_provenance": self.theta_jc_top_provenance,
            "theta_jc_bottom_provenance": self.theta_jc_bottom_provenance,
            "psi_jt_provenance": self.psi_jt_provenance,
            "psi_jb_provenance": self.psi_jb_provenance,
            "tj_max_provenance": self.tj_max_provenance,
            "identity_status": self.identity_status,
            "thermal_model_status": self.thermal_model_status,
            "temp_limit_status": self.temp_limit_status,
            "temp_type": self.temp_type,
            "operating_max_c": self.operating_max_c,
            "abs_max_c": self.abs_max_c,
            "pad_heat_only": self.pad_heat_only,
            "fallback_reason": self.fallback_reason,
            "evidence_sources": list(self.evidence_sources),
            "adoption_conditions": list(self.adoption_conditions),
        }


_DATASHEET_2R_OVERRIDES: dict[str, tuple[float, float, float]] = {
    # canonical_prefix: (theta_jb_c_per_w, theta_jc_top_c_per_w, theta_ja_c_per_w)
    # Verified against manufacturer datasheets; fabricated AD9959 & FT2232 entries removed.
    "TPS7A47": (10.7, 25.0, 32.1),
    "TPS7A33": (8.5, 29.5, 34.4),
    "USB7206": (9.0, 1.3, 19.0),  # Microchip DS00003388 Table 9-1 (VQFN-100 12x12mm)
    "ISOUSB211": (19.0, 13.9, 44.2),  # TI SLVSEJ9 DPR SSOP-28
    "MP2980": (19.0, 9.0, 42.0),
    "BSC059N04": (2.0, 22.0, 50.0),
    "LM5069": (64.0, 42.0, 125.0),
    # Batch-2 verified JEDEC / manufacturer thermal overrides:
    "TPA6120": (14.0, 33.8, 44.4),
    "DRV8701": (12.2, 37.1, 34.8),
    "IRF7480": (1.5, 1.3, 45.0),
    "TPS54360": (23.4, 45.8, 42.0),
    "MAX5980": (10.0, 18.0, 29.0),
    "LM74800": (31.5, 45.0, 60.9),
    "LM74700": (45.8, 85.0, 189.8),
    "TMC2209": (12.0, 18.0, 30.0),
    "IP2368": (12.0, 18.0, 28.0),
}


def _extract_pin_count_hint(text: str) -> int | None:
    m = re.search(
        r"(?<![A-Z0-9])(?:LQFP|TQFP|QFP|QFN|BGA|SOIC|SOP|TSSOP|MSOP|DIP)[-_]?(\d+)(?![0-9])",
        text,
        re.I,
    )
    if m:
        return int(m.group(1))
    m2 = re.search(r"(?<![0-9])(\d{2,3})P(?:$|[^A-Z0-9])", text, re.I)
    if m2:
        return int(m2.group(1))
    return None


def resolve_component_thermal_spec(
    footprint_name: str,
    pad_count: int | None = None,
    spec_match: Any = None,
    *,
    component: Component | None = None,
    has_large_center_pad: bool = False,
) -> ResolvedThermalSpec | None:
    """Layer datasheet-verified thermal specs above generic JEDEC footprint templates.

    Accepts a ``ComponentSpecMatch`` (or mapping with ``thermal`` / ``datasheet_ref``)
    in ``spec_match``. Returns ``None`` only when neither the footprint nor the catalog
    entry yields any thermal parameters.
    """
    tpl = match_package_template(
        footprint_name or "",
        pad_count=pad_count,
        has_large_center_pad=has_large_center_pad,
    )

    thermal_meta: Mapping[str, Any] = {}
    spec_name = ""
    spec_ref = ""
    spec_conf = "high"
    if spec_match is not None:
        if isinstance(spec_match, Mapping):
            thermal_meta = spec_match.get("thermal") or {}
            spec_name = str(spec_match.get("canonical_name") or spec_match.get("part_family") or "")
            spec_ref = str(spec_match.get("datasheet_ref") or "")
            spec_conf = str(spec_match.get("confidence") or "high")
        else:
            thermal_meta = getattr(spec_match, "thermal", None) or {}
            spec_name = str(getattr(spec_match, "canonical_name", "") or "")
            spec_ref = str(getattr(spec_match, "datasheet_ref", "") or "")
            spec_conf = str(getattr(spec_match, "confidence", "high") or "high")

    if tpl is None and thermal_meta:
        pkg_hints = list(thermal_meta.get("packages") or ())
        target_pins = _extract_pin_count_hint(footprint_name or "") or pad_count
        matched_cands: list[tuple[int, PackageThermalTemplate]] = []
        for idx, pkg_hint in enumerate(pkg_hints):
            cand_tpl = match_package_template(
                str(pkg_hint),
                pad_count=pad_count,
                has_large_center_pad=has_large_center_pad,
            )
            if cand_tpl is None:
                continue
            hint_pins = _extract_pin_count_hint(str(pkg_hint)) or _extract_pin_count_hint(
                cand_tpl.package_family
            )
            if target_pins is not None and hint_pins is not None:
                # Prefer closest pin count (allowing +1/+2 for exposed thermal pad).
                diff = min(abs(hint_pins - target_pins), abs(hint_pins + 1 - target_pins))
                matched_cands.append((diff * 100 + idx, cand_tpl))
            else:
                matched_cands.append((10_000 + idx, cand_tpl))
        if matched_cands:
            matched_cands.sort(key=lambda item: item[0])
            tpl = matched_cands[0][1]

    ds_theta_ja = thermal_meta.get("theta_ja_c_per_w") if thermal_meta else None
    ds_theta_jb = thermal_meta.get("theta_jb_c_per_w") if thermal_meta else None
    ds_theta_jc = thermal_meta.get("theta_jc_top_c_per_w") if thermal_meta else None
    ds_theta_jc_bottom = thermal_meta.get("theta_jc_bottom_c_per_w") if thermal_meta else None
    ds_psi_jt = thermal_meta.get("psi_jt_c_per_w") if thermal_meta else None
    ds_psi_jb = thermal_meta.get("psi_jb_c_per_w") if thermal_meta else None
    ds_tj_max = thermal_meta.get("tj_max_c") if thermal_meta else None
    rating = rating_for(component) if component is not None else {}
    ev = evidence_for(component) if component is not None else None

    # Track five-dimensional independent status and V1-V6 metadata
    identity_status = "footprint_only_unknown_mpn"
    if ev is not None:
        identity_status = str(ev.get("identity_status") or "exact_mpn_verified")
    elif rating.get("rating_source"):
        identity_status = "exact_mpn_verified"
    elif spec_match is not None:
        identity_status = "family_matched_suffix_unknown"

    is_passive_ev = bool(ev.get("is_passive")) if ev is not None else False
    temp_type = str(ev.get("temp_type") or ("body" if is_passive_ev else "junction")) if ev is not None else "junction"
    operating_max_c: float | None = None
    abs_max_c: float | None = None
    ev_sources: tuple[dict[str, Any], ...] = tuple(ev.get("sources") or ()) if ev is not None else ()
    adoption_conds: tuple[str, ...] = tuple(ev.get("adoption_conditions") or ()) if ev is not None else ()
    fallback_reason: str | None = (ev.get("fallback_reason") if ev is not None else None)
    theta_ja_only_v1 = False

    ev_pad_heat_only = False
    # Layer verified exact-MPN evidence DB first (highest fidelity)
    if ev is not None:
        ev_tm_status = str(ev.get("thermal_model_status") or "")
        if ev.get("theta_ja_c_per_w") is not None:
            ds_theta_ja = float(ev["theta_ja_c_per_w"])
        if not is_passive_ev:
            if ev.get("theta_jc_bottom_c_per_w") is not None:
                ds_theta_jc_bottom = float(ev["theta_jc_bottom_c_per_w"])
            if ev.get("psi_jt_c_per_w") is not None:
                ds_psi_jt = float(ev["psi_jt_c_per_w"])
            if ev.get("psi_jb_c_per_w") is not None:
                ds_psi_jb = float(ev["psi_jb_c_per_w"])
        if ev_tm_status == "manufacturer_verified":
            ev_jb = ev.get("theta_jb_c_per_w")
            ev_jc = ev.get("theta_jc_top_c_per_w")
            if ev_jb is not None and ev_jc is not None:
                ds_theta_jb = float(ev_jb)
                ds_theta_jc = float(ev_jc)
            else:
                # V1 guardrail: never splice a single datasheet leg (or theta_JA-only entry)
                # with a generic JEDEC package template leg.
                ds_theta_jb = None
                ds_theta_jc = None
                if ev_jb is None and ev_jc is None and ds_theta_ja is not None:
                    theta_ja_only_v1 = True
                    fallback_reason = fallback_reason or (
                        "Manufacturer datasheet provides theta_JA only; 2R decomposition "
                        "prohibited (V1); use pad_heat_only for board temperature evaluation."
                    )
                else:
                    ev_pad_heat_only = True
                    fallback_reason = fallback_reason or (
                        "Manufacturer datasheet lacks complete 2R (theta_JB and theta_JC_top); "
                        "hybrid template splicing prohibited (V1); pad_heat_only enforced."
                    )
            spec_conf = "high"
        elif ev_tm_status == "pad_heat_only" or bool(ev.get("pad_heat_only")):
            ds_theta_jb = None
            ds_theta_jc = None
            ev_pad_heat_only = True
            fallback_reason = fallback_reason or (
                "Incomplete manufacturer 2R model; hybrid template splicing prohibited (V1); "
                "pad_heat_only enforced."
            )
            spec_conf = "high"
        elif ev_tm_status == "theta_ja_only_no_2r":
            # V1: theta_JA-only parts MUST NOT be decomposed into 2R
            ds_theta_jb = None
            ds_theta_jc = None
            theta_ja_only_v1 = True
            fallback_reason = fallback_reason or (
                "Manufacturer datasheet provides theta_JA only; 2R decomposition prohibited (V1); "
                "use pad_heat_only for board temperature evaluation."
            )
            spec_conf = "high"
        if ev.get("operating_max_c") is not None and ev.get("temp_limit_status") != "abs_max_only":
            operating_max_c = float(ev["operating_max_c"])
        if ev.get("abs_max_c") is not None:
            abs_max_c = float(ev["abs_max_c"])
        # V3: non-semiconductor passives/connectors NEVER emit tj_max_c
        ds_tj_max = operating_max_c if not is_passive_ev and temp_type == "junction" else None

    if rating.get("theta_ja_datasheet") is not None:
        ds_theta_ja = rating["theta_ja_datasheet"]
        # Absolute maximum junction temperature is never a design target (V6).
        if not is_passive_ev:
            if rating.get("tj_operating_max_c") is not None:
                operating_max_c = float(rating["tj_operating_max_c"])
                ds_tj_max = operating_max_c
            else:
                ds_tj_max = None
            if rating.get("tj_abs_max_c") is not None:
                abs_max_c = float(rating["tj_abs_max_c"])
        spec_conf = "high"

    # Only apply family 2R overrides when no exact-MPN evidence entry blocks or governs the part
    if ev is None and not theta_ja_only_v1 and not ev_pad_heat_only and not is_passive_ev:
        norm_spec = re.sub(r"[^A-Z0-9]+", "", spec_name.upper())
        for prefix, (ov_jb, ov_jc, ov_ja) in _DATASHEET_2R_OVERRIDES.items():
            if norm_spec.startswith(prefix):
                if ds_theta_jb is None:
                    ds_theta_jb = ov_jb
                if ds_theta_jc is None:
                    ds_theta_jc = ov_jc
                if ds_theta_ja is None:
                    ds_theta_ja = ov_ja
                break

    # V1 guardrail: never splice a single catalog 2R leg with a generic package template leg
    if not is_passive_ev and (ds_theta_jb is None) != (ds_theta_jc is None):
        ds_theta_jb = None
        ds_theta_jc = None
        ev_pad_heat_only = True
        fallback_reason = fallback_reason or (
            "Partial 2R specification cannot be spliced with a generic package template (V1); "
            "pad_heat_only enforced."
        )

    # V1 guardrail: if exact manufacturer rating gave ONLY theta_ja (no verified 2R), forbid template 2R
    if (
        not is_passive_ev
        and rating.get("theta_ja_datasheet") is not None
        and ds_theta_jb is None
        and ds_theta_jc is None
    ):
        theta_ja_only_v1 = True
        fallback_reason = fallback_reason or (
            "Manufacturer datasheet provides theta_JA only; 2R decomposition prohibited (V1); "
            "use pad_heat_only for board temperature evaluation."
        )

    if tpl is None and ds_theta_ja is None and ds_tj_max is None and operating_max_c is None and abs_max_c is None:
        return None

    cite = f"{spec_name} ({spec_ref})" if spec_ref else (spec_name or "datasheet catalog")
    if rating.get("rating_source"):
        cite = (
            f"{rating['rating_source']} ({rating['rating_url']})"
            if rating.get("rating_url")
            else str(rating["rating_source"])
        )

    if ds_theta_ja is not None:
        theta_ja = float(ds_theta_ja)
        theta_ja_prov = make_provenance(
            theta_ja,
            "datasheet_catalog",
            spec_conf,
            f"{cite}: theta_ja={theta_ja:g} C/W",
        )
    elif tpl is not None and not is_passive_ev:
        theta_ja = float(tpl.theta_ja_ref_c_per_w)
        theta_ja_prov = make_provenance(
            theta_ja,
            "package_template",
            "medium",
            f"JEDEC {tpl.package_family}: {tpl.source_note}",
        )
    else:
        theta_ja = None
        theta_ja_prov = None

    if is_passive_ev:
        # V3: passives/connectors have body/terminal/hotspot limits, NEVER tj_max_c
        tj_max = None
        tj_max_prov = None
        temp_limit_status = (
            str(ev.get("temp_limit_status"))
            if ev is not None and ev.get("temp_limit_status")
            else ("passive_rating_verified" if operating_max_c is not None else "unknown")
        )
    elif ds_tj_max is not None:
        tj_max = float(ds_tj_max)
        if operating_max_c is None:
            operating_max_c = tj_max
        tj_max_prov = make_provenance(
            tj_max,
            "datasheet_catalog",
            spec_conf,
            f"{cite}: Tj_max={tj_max:g} C",
        )
        if ev is not None and ev.get("temp_limit_status"):
            temp_limit_status = str(ev.get("temp_limit_status"))
        elif rating.get("tj_operating_max_c") is not None and identity_status == "exact_mpn_verified":
            temp_limit_status = "suffix_verified_operating"
        else:
            # V5/V6: family-matched or unknown-suffix parts must never claim suffix_verified_operating
            temp_limit_status = "template_default_estimate"
    elif abs_max_c is not None:
        # V6: abs_max_only must not be promoted to operating_max_c
        tj_max = None
        tj_max_prov = None
        temp_limit_status = "abs_max_only"
    elif tpl is not None:
        tj_max = float(tpl.default_tj_max_c)
        tj_max_prov = make_provenance(
            tj_max,
            "package_template",
            "medium",
            f"Package template {tpl.package_family}: design limit Tj={tj_max:g} C",
        )
        temp_limit_status = "template_default_estimate"
    else:
        tj_max = None
        tj_max_prov = None
        temp_limit_status = "unknown"

    # Compute 2R parameters honoring V1 & V3
    if is_passive_ev:
        theta_jb = None
        theta_jc_top = None
        pad_heat_only = True
        thermal_model_status = "passive_body_model"
    elif theta_ja_only_v1:
        theta_jb = None
        theta_jc_top = None
        pad_heat_only = True
        thermal_model_status = "theta_ja_only_no_2r"
    elif ev_pad_heat_only:
        theta_jb = None
        theta_jc_top = None
        pad_heat_only = True
        thermal_model_status = "pad_heat_only"
    elif ds_theta_jb is not None and ds_theta_jc is not None:
        theta_jb = float(ds_theta_jb)
        theta_jc_top = float(ds_theta_jc)
        pad_heat_only = False
        thermal_model_status = "manufacturer_verified"
    else:
        theta_jb = (
            float(ds_theta_jb)
            if ds_theta_jb is not None
            else (float(tpl.theta_jb_c_per_w) if tpl is not None else None)
        )
        theta_jc_top = (
            float(ds_theta_jc)
            if ds_theta_jc is not None
            else (float(tpl.theta_jc_top_c_per_w) if tpl is not None else None)
        )
        pad_heat_only = theta_jb is None or theta_jc_top is None
        thermal_model_status = (
            "template_estimate" if (theta_jb is not None and theta_jc_top is not None) else "pad_heat_only"
        )
        if thermal_model_status == "template_estimate" and fallback_reason is None:
            fallback_reason = (
                f"No manufacturer 2R model; using generic JEDEC {tpl.package_family} template estimate"
                if tpl is not None
                else "No manufacturer 2R model"
            )

    def resistance_provenance(
        value: float | None, from_catalog: bool, label: str
    ) -> dict[str, Any] | None:
        if value is None:
            return None
        if from_catalog:
            return make_provenance(
                value, "datasheet_catalog", spec_conf, f"{cite}: {label}={value:g} C/W"
            )
        assert tpl is not None
        return make_provenance(
            value, "package_template", "medium", f"{tpl.package_family} {label}: {tpl.source_note}"
        )

    theta_jc_bottom = (
        float(ds_theta_jc_bottom)
        if (not is_passive_ev and ds_theta_jc_bottom is not None)
        else None
    )
    psi_jt = float(ds_psi_jt) if (not is_passive_ev and ds_psi_jt is not None) else None
    psi_jb = float(ds_psi_jb) if (not is_passive_ev and ds_psi_jb is not None) else None

    jb_prov = resistance_provenance(theta_jb, ds_theta_jb is not None, "theta_jb")
    jc_prov = resistance_provenance(theta_jc_top, ds_theta_jc is not None, "theta_jc_top")
    jc_bot_prov = resistance_provenance(theta_jc_bottom, True, "theta_jc_bottom")
    psi_jt_prov = resistance_provenance(psi_jt, True, "psi_jt")
    psi_jb_prov = resistance_provenance(psi_jb, True, "psi_jb")
    # Preserve the legacy summary source for theta_ja; 2R fields have independent origins.
    summary = theta_ja_prov or tj_max_prov
    summary_source = (
        summary["source"] if summary is not None else ("datasheet_catalog" if ev is not None else "package_template")
    )
    summary_conf = summary["confidence"] if summary is not None else ("high" if ev is not None else "medium")
    origins: dict[str, list[str]] = {}
    for label, prov in (
        ("theta_ja", theta_ja_prov),
        ("theta_jb", jb_prov),
        ("theta_jc_top", jc_prov),
        ("Tj design limit" if ds_tj_max is None else "Tj", tj_max_prov),
    ):
        if prov:
            origins.setdefault(prov["source"], []).append(label)
    basis_parts = []
    for origin, fields in origins.items():
        reference = cite
        if origin == "package_template" and tpl is not None:
            reference = f"package template {tpl.package_family}"
        basis_parts.append(f"{', '.join(fields)}: {reference}")
    if not basis_parts and fallback_reason:
        basis_parts.append(fallback_reason)

    return ResolvedThermalSpec(
        package_family=tpl.package_family if tpl is not None else (ev.get("canonical_package") if ev else None),
        theta_ja_c_per_w=theta_ja,
        theta_jb_c_per_w=theta_jb,
        theta_jc_top_c_per_w=theta_jc_top,
        tj_max_c=tj_max,
        body_size_mm=tpl.body_size_mm if tpl is not None else None,
        has_exposed_pad=bool(tpl.has_exposed_pad) if tpl is not None else False,
        epad_ratio=float(tpl.epad_ratio) if tpl is not None else 0.0,
        source=summary_source,
        confidence=summary_conf,
        basis="; ".join(basis_parts),
        theta_ja_provenance=theta_ja_prov,
        theta_jb_provenance=jb_prov,
        theta_jc_top_provenance=jc_prov,
        theta_jc_bottom_c_per_w=theta_jc_bottom,
        psi_jt_c_per_w=psi_jt,
        psi_jb_c_per_w=psi_jb,
        theta_jc_bottom_provenance=jc_bot_prov,
        psi_jt_provenance=psi_jt_prov,
        psi_jb_provenance=psi_jb_prov,
        tj_max_provenance=tj_max_prov,
        template=tpl,
        identity_status=identity_status,
        thermal_model_status=thermal_model_status,
        temp_limit_status=temp_limit_status,
        temp_type=temp_type,
        operating_max_c=operating_max_c,
        abs_max_c=abs_max_c,
        pad_heat_only=pad_heat_only,
        fallback_reason=fallback_reason,
        evidence_sources=ev_sources,
        adoption_conditions=adoption_conds,
    )
