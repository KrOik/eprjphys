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
from dataclasses import dataclass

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
        aliases=("SOT-23", "SOT23", "SOT-23-3L", "TO-236", "TO-236AB", "SC-59"),
        theta_jb_c_per_w=55.0,
        theta_jc_top_c_per_w=110.0,
        theta_ja_ref_c_per_w=220.0,
        body_size_mm=(2.9, 1.3),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=150.0,
        source_note="JEDEC TO-236AB / TI DBV / Nexperia SOT-23-3 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="SOT-23-5",
        aliases=("SOT23-5", "SOT-23-5L", "TSOT-23-5", "SC-74A", "DBV-5"),
        theta_jb_c_per_w=42.0,
        theta_jc_top_c_per_w=95.0,
        theta_ja_ref_c_per_w=195.0,
        body_size_mm=(2.9, 1.6),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI DBV (SOT-23-5) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="SOT-23-6",
        aliases=("SOT23-6", "SOT-23-6L", "TSOT-23-6", "SC-74", "DBV-6", "DDC-6"),
        theta_jb_c_per_w=38.0,
        theta_jc_top_c_per_w=90.0,
        theta_ja_ref_c_per_w=175.0,
        body_size_mm=(2.9, 1.6),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI DBV/DDC (SOT-23-6) JEDEC 2s2p typical (SPRA953)",
    ),
    PackageThermalTemplate(
        package_family="SC-70",
        aliases=(
            "SC-70-3",
            "SC-70-5",
            "SC-70-6",
            "SC70",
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
        package_family="SOT-89",
        aliases=("SOT-89-3", "SOT89", "TO-243", "TO-243AA", "SC-62", "PK"),
        theta_jb_c_per_w=22.0,
        theta_jc_top_c_per_w=58.0,
        theta_ja_ref_c_per_w=95.0,
        body_size_mm=(4.5, 2.5),
        has_exposed_pad=True,
        epad_ratio=0.28,
        default_tj_max_c=150.0,
        source_note="JEDEC TO-243AA / TI PK (SOT-89) JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="SOT-223",
        aliases=("SOT-223-3", "SOT-223-4", "SOT223", "TO-261", "TO-261AA", "DCY"),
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
        aliases=("SOD123", "SOD-123F", "SOD-123FL", "SOD-123W", "DO-219AD"),
        theta_jb_c_per_w=45.0,
        theta_jc_top_c_per_w=105.0,
        theta_ja_ref_c_per_w=200.0,
        body_size_mm=(2.7, 1.6),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=150.0,
        source_note="Nexperia / ON Semi SOD-123 JEDEC 2s2p typical",
    ),
    # ---- Standard & EPAD SO / TSSOP ----
    PackageThermalTemplate(
        package_family="SOIC-8",
        aliases=("SOP-8", "SO-8", "SOIC8", "SOP8", "SOIC-8-N", "SOIC-8_N", "D-8"),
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
        package_family="SOIC-16",
        aliases=("SOP-16", "SO-16", "SOIC16", "SOP16", "SOIC-16-N", "SOIC-16W", "D-16"),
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
        package_family="SOP-8-EP",
        aliases=(
            "ESOP-8",
            "ESOP8",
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
        package_family="MSOP-8",
        aliases=("MSOP8", "VSSOP-8", "MiniSO-8", "uMAX-8", "DGK", "DGK-8", "TSSOP-8"),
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
        package_family="MSOP-8-EP",
        aliases=("EMSOP-8", "EMSOP8", "MSOP-8-EPAD", "VSSOP-8-EP", "HVSSOP-8", "DGN", "DGN-8"),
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
        aliases=("TSSOP16", "TSSOP-14", "PW-16", "PW-14"),
        theta_jb_c_per_w=48.0,
        theta_jc_top_c_per_w=42.0,
        theta_ja_ref_c_per_w=105.0,
        body_size_mm=(5.0, 4.4),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=125.0,
        source_note="TI PW (TSSOP-16) JEDEC 2s2p typical (SPRA953)",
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
        package_family="QFN-3x3-EP",
        aliases=(
            "QFN-3x3",
            "QFN3x3",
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
            "QFN4x4",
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
            "QFN5x5",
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
        package_family="QFN-7x7-EP",
        aliases=("QFN-7x7", "QFN7x7", "QFN-48-EP", "QFN-56-EP", "QFN-48", "VQFN-48", "RGZ"),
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
        package_family="DFN-2x2-EP",
        aliases=("DFN-2x2", "DFN2x2", "DFN-6-2x2", "DFN-8-2x2", "WSON-6", "WSON-8-2x2", "DRV"),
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
            "DFN3x3",
            "DFN-8-3x3",
            "DFN-10-3x3",
            "WSON-8",
            "WSON-10",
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
        source_note="TI DRB (WSON-8 3x3mm) / Vishay PowerPAK 1212-8 JEDEC 2s2p typical",
    ),
    PackageThermalTemplate(
        package_family="DFN-5x6-EP",
        aliases=(
            "DFN-5x6",
            "DFN5x6",
            "PDFN-5x6",
            "PDFN5x6",
            "PowerPAK-SO-8",
            "SO-8FL",
            "TDSON-8",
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
    # ---- Power Tabs ----
    PackageThermalTemplate(
        package_family="TO-252",
        aliases=("DPAK", "TO-252-2", "TO-252-3", "TO-252-4", "TO-252-5", "TO252", "SOT-428", "KVU"),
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
            "TO263",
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
        aliases=("TO-220-3", "TO-220-5", "TO-220AB", "TO-220FP", "TO220", "KC", "KCT"),
        theta_jb_c_per_w=18.0,
        theta_jc_top_c_per_w=2.5,
        theta_ja_ref_c_per_w=50.0,
        body_size_mm=(10.2, 4.5),
        has_exposed_pad=False,
        epad_ratio=0.0,
        default_tj_max_c=150.0,
        source_note="JEDEC TO-220AB / TI KC (Rtheta_JC to metal mounting tab)",
    ),
    # ---- High-pin MCU / SoC ----
    PackageThermalTemplate(
        package_family="LQFP-32",
        aliases=("LQFP32", "TQFP-32", "TQFP32", "QFP-32"),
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
        aliases=("LQFP48", "TQFP-48", "TQFP48", "QFP-48"),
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
        aliases=("LQFP64", "TQFP-64", "TQFP64", "QFP-64"),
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
        aliases=("LQFP100", "TQFP-100", "TQFP100", "QFP-100"),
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
        package_family="LQFP-144",
        aliases=("LQFP144", "TQFP-144", "TQFP144", "QFP-144"),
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
        aliases=("BGA64", "TFBGA-64", "TFBGA64", "LFBGA-64", "UFBGA-64", "FBGA-64"),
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
        aliases=("BGA100", "TFBGA-100", "TFBGA100", "LFBGA-100", "UFBGA-100", "FBGA-100"),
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
            "BGA256",
            "TFBGA-256",
            "TFBGA256",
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
)

PACKAGE_TEMPLATES: dict[str, PackageThermalTemplate] = {
    tpl.package_family: tpl for tpl in _PACKAGE_TEMPLATES
}


def _normalize_key(raw: str) -> str:
    """Normalize package family / alias string for case- and separator-insensitive lookup."""
    return re.sub(r"[\s_\-]+", "", raw.strip().upper())


_LOOKUP_INDEX: dict[str, PackageThermalTemplate] = {}
for _tpl in _PACKAGE_TEMPLATES:
    _LOOKUP_INDEX[_normalize_key(_tpl.package_family)] = _tpl
    for _alias in _tpl.aliases:
        _LOOKUP_INDEX[_normalize_key(_alias)] = _tpl


# ---------------------------------------------------------------------------
# Public catalog lookup API
# ---------------------------------------------------------------------------


def get_package_template(family: str) -> PackageThermalTemplate:
    """Return the ``PackageThermalTemplate`` for a canonical family or alias.

    Lookup is case-insensitive and ignores hyphens, underscores, and whitespace.
    Raises ``KeyError`` if no template matches ``family``.
    """
    key = _normalize_key(family)
    if key in _LOOKUP_INDEX:
        return _LOOKUP_INDEX[key]
    available = ", ".join(tpl.package_family for tpl in _PACKAGE_TEMPLATES)
    raise KeyError(f"Unknown package family {family!r}. Available: {available}")


def list_package_templates(*, has_exposed_pad: bool | None = None) -> list[PackageThermalTemplate]:
    """Return all registered package thermal templates, optionally filtered by EPAD presence."""
    if has_exposed_pad is None:
        return list(_PACKAGE_TEMPLATES)
    return [tpl for tpl in _PACKAGE_TEMPLATES if tpl.has_exposed_pad is has_exposed_pad]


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
    r"(?:^|[^A-Z0-9])(?:1?EP|EPAD|POWERPAD|THERMALPAD)(?:$|[^A-Z0-9])",
    re.I,
)

# Family regexes (ordered from most specific to most general)
_TO263_RE = re.compile(r"(?<![A-Z0-9])(?:TO[-_]?263|D2PAK|DDPAK|SOT[-_]?404)(?![A-Z0-9])", re.I)
_TO252_RE = re.compile(r"(?<![A-Z0-9])(?:TO[-_]?252|DPAK|SOT[-_]?428)(?![A-Z0-9])", re.I)
_TO220_RE = re.compile(r"(?<![A-Z0-9])TO[-_]?220(?:AB|FP)?(?:[-_]\d+)?(?![A-Z0-9])", re.I)

_SOT223_RE = re.compile(r"(?<![A-Z0-9])(?:SOT[-_]?223|TO[-_]?261)(?![A-Z0-9])", re.I)
_SOT89_RE = re.compile(r"(?<![A-Z0-9])(?:SOT[-_]?89|TO[-_]?243|SC[-_]?62)(?![A-Z0-9])", re.I)
_SC70_RE = re.compile(
    r"(?<![A-Z0-9])(?:SC[-_]?70|SOT[-_]?323|SOT[-_]?353|SOT[-_]?363)(?![A-Z0-9])",
    re.I,
)
_SOD123_RE = re.compile(r"(?<![A-Z0-9])(?:SOD[-_]?123[A-Z]*|DO[-_]?219AD)(?![A-Z0-9])", re.I)
_SOT23_RE = re.compile(
    r"(?<![A-Z0-9])(?:T?SOT[-_]?23|TO[-_]?236(?:AB)?|SC[-_]?59|SC[-_]?74A?)"
    r"(?:[-_]?(\d+)(?:L)?)?(?![A-Z0-9])",
    re.I,
)

_POWER_DFN_5X6_RE = re.compile(
    r"(?<![A-Z0-9])(?:PG[-_]?)?(?:TDSON[-_]?8|LFPAK56|SO[-_]?8FL|POWERPAK[-_]?SO[-_]?8)(?![A-Z0-9])",
    re.I,
)
_POWERPAK_1212_RE = re.compile(r"(?<![A-Z0-9])POWERPAK[-_]?1212(?![A-Z0-9])", re.I)

_QFN_RE = re.compile(
    r"(?<![A-Z0-9])(?:[VWUMT]?QFN|MLF|MLP)(?:[-_]?(\d+))?(?![A-Z0-9])",
    re.I,
)
_DFN_RE = re.compile(
    r"(?<![A-Z0-9])(?:[PVWU]?DFN|[VWU]?SON)(?:[-_]?(\d+))?(?![A-Z0-9])",
    re.I,
)

_HTSSOP_RE = re.compile(r"(?<![A-Z0-9])[HE]TSSOP(?:[-_]?(\d+))?(?![A-Z0-9])", re.I)
_TSSOP_RE = re.compile(r"(?<![A-Z0-9])TSSOP(?:[-_]?(\d+))?(?![A-Z0-9])", re.I)
_EMSOP_RE = re.compile(r"(?<![A-Z0-9])(?:EMSOP|HVSSOP)(?:[-_]?(\d+))?(?![A-Z0-9])", re.I)
_MSOP_RE = re.compile(
    r"(?<![A-Z0-9])(?:MSOP|VSSOP|MINISO|UMAX)(?:[-_]?(\d+))?(?![A-Z0-9])",
    re.I,
)
_ESOP_RE = re.compile(r"(?<![A-Z0-9])(?:ESOP|HSOP|HSOIC|PSOP)(?:[-_]?(\d+))?(?![A-Z0-9])", re.I)
_SOIC_RE = re.compile(r"(?<![A-Z0-9])(?:SOIC|SOP|SO)[-_]?(\d+)(?![A-Z0-9])", re.I)

_QFP_RE = re.compile(r"(?<![A-Z0-9])[LT]?QFP(?:[-_]?(\d+))?(?![A-Z0-9])", re.I)
_BGA_RE = re.compile(
    r"(?<![A-Z0-9])(?:TF|LF|UF|CA|FB|PB|VFB|L|T|U|F|P)?BGA(?:[-_]?(\d+))?(?![A-Z0-9])",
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
        if side <= 3.5:
            return PACKAGE_TEMPLATES["QFN-3x3-EP"]
        if side <= 4.5:
            return PACKAGE_TEMPLATES["QFN-4x4-EP"]
        if side <= 6.0:
            return PACKAGE_TEMPLATES["QFN-5x5-EP"]
        return PACKAGE_TEMPLATES["QFN-7x7-EP"]

    pins = int(pin_str) if pin_str else None
    if pins is None and pad_count is not None:
        pins = pad_count - 1 if (has_large_center_pad or pad_count % 2 == 1) else pad_count
    if pins is not None:
        if pins <= 20:
            return PACKAGE_TEMPLATES["QFN-3x3-EP"]
        if pins <= 28:
            return PACKAGE_TEMPLATES["QFN-4x4-EP"]
        if pins <= 40:
            return PACKAGE_TEMPLATES["QFN-5x5-EP"]
        return PACKAGE_TEMPLATES["QFN-7x7-EP"]
    return PACKAGE_TEMPLATES["QFN-4x4-EP"]


def _match_dfn(
    name: str,
    pin_str: str | None,
    pad_count: int | None,
) -> PackageThermalTemplate:
    dims = _extract_body_dims_mm(name)
    if dims is not None:
        max_dim = max(dims)
        if max_dim <= 2.5:
            return PACKAGE_TEMPLATES["DFN-2x2-EP"]
        if max_dim <= 4.0:
            return PACKAGE_TEMPLATES["DFN-3x3-EP"]
        return PACKAGE_TEMPLATES["DFN-5x6-EP"]

    pins = int(pin_str) if pin_str else pad_count
    if pins is not None and pins <= 6:
        return PACKAGE_TEMPLATES["DFN-2x2-EP"]
    return PACKAGE_TEMPLATES["DFN-3x3-EP"]


def _match_lqfp(pin_str: str | None, pad_count: int | None) -> PackageThermalTemplate:
    pins = int(pin_str) if pin_str else pad_count
    if pins is None:
        return PACKAGE_TEMPLATES["LQFP-48"]
    if pins <= 36:
        return PACKAGE_TEMPLATES["LQFP-32"]
    if pins <= 56:
        return PACKAGE_TEMPLATES["LQFP-48"]
    if pins <= 80:
        return PACKAGE_TEMPLATES["LQFP-64"]
    if pins <= 120:
        return PACKAGE_TEMPLATES["LQFP-100"]
    return PACKAGE_TEMPLATES["LQFP-144"]


def _match_bga(pin_str: str | None, pad_count: int | None) -> PackageThermalTemplate:
    pins = int(pin_str) if pin_str else pad_count
    if pins is None:
        return PACKAGE_TEMPLATES["BGA-100"]
    if pins <= 80:
        return PACKAGE_TEMPLATES["BGA-64"]
    if pins <= 160:
        return PACKAGE_TEMPLATES["BGA-100"]
    return PACKAGE_TEMPLATES["BGA-256"]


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

    # 1. Exact canonical family / alias match (fast path)
    norm = _normalize_key(name)
    if norm in _LOOKUP_INDEX:
        tpl = _LOOKUP_INDEX[norm]
        # Disambiguate generic "SOT-23" via pad_count when pin count is omitted
        if norm == "SOT23" and pad_count in (5, 6):
            return PACKAGE_TEMPLATES[f"SOT-23-{pad_count}"]
        # Upgrade non-EPAD SOIC/MSOP/TSSOP if board geometry reports a large center pad
        if has_large_center_pad and not tpl.has_exposed_pad:
            if tpl.package_family == "SOIC-8":
                return PACKAGE_TEMPLATES["SOP-8-EP"]
            if tpl.package_family == "MSOP-8":
                return PACKAGE_TEMPLATES["MSOP-8-EP"]
            if tpl.package_family == "TSSOP-16":
                return PACKAGE_TEMPLATES["TSSOP-20-EP"]
        return tpl

    # 2. Power tab packages (check TO-263/D2PAK before TO-252/DPAK)
    if _TO263_RE.search(name):
        return PACKAGE_TEMPLATES["TO-263"]
    if _TO252_RE.search(name):
        return PACKAGE_TEMPLATES["TO-252"]
    if _TO220_RE.search(name):
        return PACKAGE_TEMPLATES["TO-220"]

    # 3. Small-signal / LDO SOT & SOD packages (specific before generic SOT-23)
    if _SOT223_RE.search(name):
        return PACKAGE_TEMPLATES["SOT-223"]
    if _SOT89_RE.search(name):
        return PACKAGE_TEMPLATES["SOT-89"]
    if _SC70_RE.search(name):
        return PACKAGE_TEMPLATES["SC-70"]
    if _SOD123_RE.search(name):
        return PACKAGE_TEMPLATES["SOD-123"]

    m_sot23 = _SOT23_RE.search(name)
    if m_sot23:
        pins = int(m_sot23.group(1)) if m_sot23.group(1) else pad_count
        if pins == 5:
            return PACKAGE_TEMPLATES["SOT-23-5"]
        if pins == 6:
            return PACKAGE_TEMPLATES["SOT-23-6"]
        return PACKAGE_TEMPLATES["SOT-23-3"]

    # 4. Special power MOSFET DFN packages (before generic SO/DFN)
    if _POWERPAK_1212_RE.search(name):
        return PACKAGE_TEMPLATES["DFN-3x3-EP"]
    if _POWER_DFN_5X6_RE.search(name):
        return PACKAGE_TEMPLATES["DFN-5x6-EP"]

    # 5. QFN / DFN / WSON
    m_qfn = _QFN_RE.search(name)
    if m_qfn:
        return _match_qfn(name, m_qfn.group(1), pad_count, has_large_center_pad)

    m_dfn = _DFN_RE.search(name)
    if m_dfn:
        return _match_dfn(name, m_dfn.group(1), pad_count)

    # 6. High-pin MCU / SoC (LQFP / TQFP / BGA)
    m_qfp = _QFP_RE.search(name)
    if m_qfp:
        return _match_lqfp(m_qfp.group(1), pad_count)

    m_bga = _BGA_RE.search(name)
    if m_bga:
        return _match_bga(m_bga.group(1), pad_count)

    # 7. TSSOP / MSOP / SOIC / SOP (EPAD-aware)
    epad_hint = _has_epad_hint(name, has_large_center_pad)

    if _HTSSOP_RE.search(name):
        return PACKAGE_TEMPLATES["TSSOP-20-EP"]

    m_tssop = _TSSOP_RE.search(name)
    if m_tssop:
        if epad_hint:
            return PACKAGE_TEMPLATES["TSSOP-20-EP"]
        pins = int(m_tssop.group(1)) if m_tssop.group(1) else pad_count
        if pins is not None and pins <= 8:
            return PACKAGE_TEMPLATES["MSOP-8"]
        return PACKAGE_TEMPLATES["TSSOP-16"]

    if _EMSOP_RE.search(name):
        return PACKAGE_TEMPLATES["MSOP-8-EP"]

    if _MSOP_RE.search(name):
        return PACKAGE_TEMPLATES["MSOP-8-EP"] if epad_hint else PACKAGE_TEMPLATES["MSOP-8"]

    if _ESOP_RE.search(name):
        return PACKAGE_TEMPLATES["SOP-8-EP"]

    m_soic = _SOIC_RE.search(name)
    if m_soic:
        pins = int(m_soic.group(1))
        if epad_hint:
            return PACKAGE_TEMPLATES["SOP-8-EP"]
        if pins >= 12 or (pad_count is not None and pad_count >= 12):
            return PACKAGE_TEMPLATES["SOIC-16"]
        return PACKAGE_TEMPLATES["SOIC-8"]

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
