"""Published JLCPCB PCB stackup & copper weight reference preset catalog with auto-detection.

This module lives in the ``core`` layer and imports only Python stdlib plus
``eprjphys.core.ir`` and ``eprjphys.core.units``.

Data sources:
- JLCPCB Controlled Impedance PCB Layer Stackup & Multilayer Laminated Structure:
  https://jlcpcb.com/impedance
- JLCPCB PCB Manufacturing Capabilities (1L-20L FR-4, Aluminum MCPCB, FPC):
  https://jlcpcb.com/capabilities/pcb-capabilities
- Nan Ya Plastics NP-155F / NP-155FR FR-4 laminate datasheet (Dk, Df, Tg, k).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from eprjphys.core.ir import BoardGeometry, StackupLayer
from eprjphys.core.ota_registry import get_ota_domain
from eprjphys.core.units import MIL_TO_MM, MM_TO_METERS

# ---------------------------------------------------------------------------
# JLCPCB physical & material constants
# ---------------------------------------------------------------------------

JLC_IMPEDANCE_SOURCE_URL: str = "https://jlcpcb.com/impedance"
JLC_CAPABILITIES_SOURCE_URL: str = "https://jlcpcb.com/capabilities/pcb-capabilities"

# Published JLCPCB solder mask reference parameters (Polar Si9000 / JLC Impedance Calculator)
JLC_SOLDERMASK_ER: float = 3.8
JLC_SOLDERMASK_OVER_SUBSTRATE_MM: float = 1.2 * MIL_TO_MM  # C1 = 1.2 mil = 0.03048 mm
JLC_SOLDERMASK_OVER_TRACE_MM: float = 0.6 * MIL_TO_MM  # C2 = 0.6 mil = 0.01524 mm
JLC_SOLDERMASK_BETWEEN_TRACES_MM: float = 1.2 * MIL_TO_MM  # C3 = 1.2 mil = 0.03048 mm

# Anisotropic thermal conductivity [W/(m*K)]
COPPER_THERMAL_K_W_PER_MK: float = 385.0
FR4_THERMAL_K_XY_W_PER_MK: float = 0.80  # in-plane woven fiberglass + epoxy
FR4_THERMAL_K_Z_W_PER_MK: float = 0.30  # through-plane resin-dominated
ALUMINUM_DIELECTRIC_K_W_PER_MK: float = 1.0  # JLCPCB standard 1 W/(m*K) MCPCB dielectric
ALUMINUM_BASE_K_W_PER_MK: float = 130.0  # 5052 / 1060 aluminum core
POLYIMIDE_THERMAL_K_XY_W_PER_MK: float = 0.20
POLYIMIDE_THERMAL_K_Z_W_PER_MK: float = 0.12


def infer_substrate_thermal_k(material: str) -> tuple[float | None, float | None]:
    """Infer anisotropic thermal conductivity ``(k_xy, k_z)`` [W/(m*K)] from a substrate name.

    Recognises explicit ``<value> W/(m*K)`` annotations as well as aluminum MCPCB
    (dielectric vs metal base) and polyimide/Kapton FPC substrates. Returns
    ``(None, None)`` when no explicit conductivity or special substrate matches so
    callers can fall back to their default FR-4 thermal model.
    """
    low = material.strip().lower()
    if not low:
        return None, None
    explicit = re.search(r"(\d+(?:\.\d+)?)\s*w\s*/\s*\(?\s*m[·*.\s-]*k\s*\)?", low)
    if explicit:
        k_val = float(explicit.group(1))
        if k_val > 0.0:
            return k_val, k_val
    if any(tok in low for tok in ("aluminum", "aluminium", "mcpcb", "alu")):
        if any(tok in low for tok in ("dielectric", "insulat", "prepreg", "resin", "thermal pad")):
            return ALUMINUM_DIELECTRIC_K_W_PER_MK, ALUMINUM_DIELECTRIC_K_W_PER_MK
        return ALUMINUM_BASE_K_W_PER_MK, ALUMINUM_BASE_K_W_PER_MK
    if any(tok in low for tok in ("polyimide", "kapton")):
        return POLYIMIDE_THERMAL_K_XY_W_PER_MK, POLYIMIDE_THERMAL_K_Z_W_PER_MK
    return None, None

# Dielectric loss tangent (Df @ 1 GHz)
FR4_CORE_ER: float = 4.6
FR4_CORE_DF: float = 0.015  # NP-155F typical @ 1 GHz (0.014-0.016)
ALUMINUM_DIELECTRIC_ER: float = 4.2
ALUMINUM_DIELECTRIC_DF: float = 0.020
POLYIMIDE_ER: float = 3.4
POLYIMIDE_DF: float = 0.004

# JLCPCB finished copper thicknesses [mm]
# Note: JLCPCB 0.5 oz inner copper starts as 17.5 um raw foil and finishes at
# 15.2 um (0.598 mil) after inner-layer treatment & deoxidation.
JLC_OUTER_CU_MM: dict[float, float] = {
    0.5: 0.0175,
    1.0: 0.0350,
    2.0: 0.0700,
    3.0: 0.1050,
}
JLC_INNER_CU_MM: dict[float, float] = {
    0.5: 0.0152,
    1.0: 0.0350,
    2.0: 0.0700,
}


@dataclass(frozen=True, slots=True)
class PrepregSpec:
    """Single-ply JLCPCB prepreg pressed thickness and dielectric properties."""

    code: str
    thickness_mm: float
    er: float
    df: float
    aliases: tuple[str, ...] = ()
    note: str = ""


# Published JLCPCB prepreg reference specifications (@ 1 GHz)
PREPREG_SPECS: dict[str, PrepregSpec] = {
    "7628": PrepregSpec(
        code="7628",
        thickness_mm=0.2104,
        er=4.40,
        df=0.016,
        note="JLCPCB standard thick prepreg (1 ply = 0.2104 mm / 8.28 mil, Er=4.4)",
    ),
    "2116": PrepregSpec(
        code="2116",
        thickness_mm=0.1164,
        er=4.16,
        df=0.016,
        note="JLCPCB medium prepreg (1 ply = 0.1164 mm / 4.58 mil, Er=4.16)",
    ),
    "3313": PrepregSpec(
        code="3313",
        thickness_mm=0.0994,
        er=4.10,
        df=0.016,
        aliases=("2313",),
        note="JLCPCB standard thin prepreg (1 ply = 0.0994 mm / 3.91 mil, Er=4.1; replaces 2313)",
    ),
    "1080": PrepregSpec(
        code="1080",
        thickness_mm=0.0764,
        er=3.91,
        df=0.016,
        note="JLCPCB thin high-density prepreg (1 ply = 0.0764 mm / 3.01 mil, Er=3.91)",
    ),
    "10806": PrepregSpec(
        code="10806",
        thickness_mm=0.0650,
        er=3.88,
        df=0.016,
        note="JLCPCB ultra-thin prepreg for 18L-20L dense builds (1 ply = 0.065 mm, Er=3.88)",
    ),
    "106": PrepregSpec(
        code="106",
        thickness_mm=0.0500,
        er=3.80,
        df=0.016,
        note="Ultra-thin resin-rich prepreg (1 ply = 0.050 mm, Er=3.80)",
    ),
}

PREPREG_ALIASES: dict[str, str] = {
    "2313": "3313",
}


# ---------------------------------------------------------------------------
# Public dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StackupPreset:
    """Immutable specification of a reference preset derived from public JLCPCB stackup tables."""

    id: str
    aliases: tuple[str, ...]
    vendor: str
    layer_count: int
    board_thickness_mm: float
    outer_copper_oz: float
    inner_copper_oz: float
    prepreg_family: str
    substrate_type: str  # "FR-4" | "Aluminum" | "FPC"
    soldermask_er: float = JLC_SOLDERMASK_ER
    soldermask_over_trace_mm: float = JLC_SOLDERMASK_OVER_TRACE_MM
    soldermask_over_substrate_mm: float = JLC_SOLDERMASK_OVER_SUBSTRATE_MM
    soldermask_between_traces_mm: float = JLC_SOLDERMASK_BETWEEN_TRACES_MM
    layers: tuple[StackupLayer, ...] = ()
    source_url: str = JLC_IMPEDANCE_SOURCE_URL
    source_note: str = ""

    @property
    def total_thickness_mm(self) -> float:
        """Sum of all copper and dielectric layer thicknesses in mm."""
        return round(sum(layer.thickness_m for layer in self.layers) * 1.0e3, 4)

    def copper_layers(self) -> tuple[StackupLayer, ...]:
        """Return copper layers ordered top to bottom."""
        return tuple(layer for layer in self.layers if layer.kind == "copper")

    def dielectric_layers(self) -> tuple[StackupLayer, ...]:
        """Return dielectric layers ordered top to bottom."""
        return tuple(layer for layer in self.layers if layer.kind == "dielectric")

    @property
    def outer_prepreg_thickness_mm(self) -> float | None:
        """Return top-most dielectric thickness in mm (L1-to-L2), or None if absent."""
        diels = self.dielectric_layers()
        if not diels:
            return None
        return round(diels[0].thickness_m * 1.0e3, 4)

    @property
    def outer_prepreg_er(self) -> float | None:
        """Return top-most dielectric permittivity (L1-to-L2), or None if absent."""
        diels = self.dielectric_layers()
        if not diels:
            return None
        return diels[0].permittivity


@dataclass(frozen=True, slots=True)
class StackupDetectionResult:
    """Result of automatic JLCPCB stackup and copper weight detection."""

    preset: StackupPreset | None
    preset_id: str | None
    confidence: float
    matched_features: tuple[str, ...]
    warnings: tuple[str, ...]
    candidates: tuple[tuple[str, float], ...]
    inferred_layer_count: int
    inferred_board_thickness_mm: float | None
    inferred_outer_copper_oz: float | None
    inferred_inner_copper_oz: float | None

    def to_dict(self) -> dict[str, object]:
        """Serialize detection summary for JSON/IR metadata."""
        return {
            "preset_id": self.preset_id,
            "confidence": round(self.confidence, 4),
            "matched_features": list(self.matched_features),
            "warnings": list(self.warnings),
            "candidates": [[pid, round(score, 4)] for pid, score in self.candidates],
            "inferred_layer_count": self.inferred_layer_count,
            "inferred_board_thickness_mm": self.inferred_board_thickness_mm,
            "inferred_outer_copper_oz": self.inferred_outer_copper_oz,
            "inferred_inner_copper_oz": self.inferred_inner_copper_oz,
        }


# ---------------------------------------------------------------------------
# Internal stackup builder helpers
# ---------------------------------------------------------------------------


def _cu_layer(
    name: str,
    index: int,
    thickness_mm: float,
    weight_oz: float,
    is_outer: bool,
) -> StackupLayer:
    role = "Outer" if is_outer else "Inner"
    return StackupLayer(
        name=name,
        index=index,
        kind="copper",
        thickness_m=thickness_mm * MM_TO_METERS,
        material=f"Copper ({role} {weight_oz:g}oz)",
        permittivity=None,
        thermal_k_xy_w_per_mk=COPPER_THERMAL_K_W_PER_MK,
        thermal_k_z_w_per_mk=COPPER_THERMAL_K_W_PER_MK,
        loss_tangent=None,
    )


def _fr4_core(name: str, index: int, thickness_mm: float) -> StackupLayer:
    return StackupLayer(
        name=name,
        index=index,
        kind="dielectric",
        thickness_m=thickness_mm * MM_TO_METERS,
        material=f"FR-4 Core NP-155F ({thickness_mm:g}mm)",
        permittivity=FR4_CORE_ER,
        thermal_k_xy_w_per_mk=FR4_THERMAL_K_XY_W_PER_MK,
        thermal_k_z_w_per_mk=FR4_THERMAL_K_Z_W_PER_MK,
        loss_tangent=FR4_CORE_DF,
    )


def _fr4_prepreg(
    name: str,
    index: int,
    thickness_mm: float,
    pp_code: str,
    plies: int = 1,
    er: float | None = None,
) -> StackupLayer:
    spec = PREPREG_SPECS[pp_code]
    label = f"Prepreg {pp_code}*{plies}" if plies > 1 else f"Prepreg {pp_code}"
    return StackupLayer(
        name=name,
        index=index,
        kind="dielectric",
        thickness_m=thickness_mm * MM_TO_METERS,
        material=label,
        permittivity=er if er is not None else spec.er,
        thermal_k_xy_w_per_mk=FR4_THERMAL_K_XY_W_PER_MK,
        thermal_k_z_w_per_mk=FR4_THERMAL_K_Z_W_PER_MK,
        loss_tangent=spec.df,
    )


def _copper_layer_names(layer_count: int) -> list[str]:
    if layer_count == 1:
        return ["TopLayer"]
    if layer_count == 2:
        return ["TopLayer", "BottomLayer"]
    return ["TopLayer", *[f"InnerLayer{i}" for i in range(1, layer_count - 1)], "BottomLayer"]


def _build_fr4_1l(
    preset_id: str,
    board_thickness_mm: float,
    outer_cu_oz: float,
) -> StackupPreset:
    cu_mm = JLC_OUTER_CU_MM[outer_cu_oz]
    core_mm = round(board_thickness_mm - cu_mm, 4)
    layers = (
        _cu_layer("TopLayer", 0, cu_mm, outer_cu_oz, is_outer=True),
        _fr4_core("Core1", 1, core_mm),
    )
    return StackupPreset(
        id=preset_id,
        aliases=(),
        vendor="JLCPCB",
        layer_count=1,
        board_thickness_mm=board_thickness_mm,
        outer_copper_oz=outer_cu_oz,
        inner_copper_oz=0.0,
        prepreg_family="core-only",
        substrate_type="FR-4",
        layers=layers,
        source_url=JLC_CAPABILITIES_SOURCE_URL,
        source_note=f"JLCPCB 1-layer FR-4 {board_thickness_mm:g}mm ({outer_cu_oz:g}oz Cu)",
    )


def _build_alu_1l(
    preset_id: str,
    board_thickness_mm: float,
    outer_cu_oz: float,
) -> StackupPreset:
    cu_mm = JLC_OUTER_CU_MM[outer_cu_oz]
    diel_mm = 0.100  # 100 um thermally conductive dielectric (1 W/mK, 3000 VAC)
    alu_mm = round(board_thickness_mm - cu_mm - diel_mm, 4)
    layers = (
        _cu_layer("TopLayer", 0, cu_mm, outer_cu_oz, is_outer=True),
        StackupLayer(
            name="ThermalDielectric",
            index=1,
            kind="dielectric",
            thickness_m=diel_mm * MM_TO_METERS,
            material="Aluminum MCPCB Thermal Dielectric (1W/mK)",
            permittivity=ALUMINUM_DIELECTRIC_ER,
            thermal_k_xy_w_per_mk=ALUMINUM_DIELECTRIC_K_W_PER_MK,
            thermal_k_z_w_per_mk=ALUMINUM_DIELECTRIC_K_W_PER_MK,
            loss_tangent=ALUMINUM_DIELECTRIC_DF,
        ),
        StackupLayer(
            name="AluminumBase",
            index=2,
            kind="dielectric",
            thickness_m=alu_mm * MM_TO_METERS,
            material="Aluminum Base Core (5052/1060)",
            permittivity=None,
            thermal_k_xy_w_per_mk=ALUMINUM_BASE_K_W_PER_MK,
            thermal_k_z_w_per_mk=ALUMINUM_BASE_K_W_PER_MK,
            loss_tangent=None,
        ),
    )
    return StackupPreset(
        id=preset_id,
        aliases=(),
        vendor="JLCPCB",
        layer_count=1,
        board_thickness_mm=board_thickness_mm,
        outer_copper_oz=outer_cu_oz,
        inner_copper_oz=0.0,
        prepreg_family="aluminum-dielectric",
        substrate_type="Aluminum",
        layers=layers,
        source_url=JLC_CAPABILITIES_SOURCE_URL,
        source_note=(
            f"JLCPCB 1-layer Aluminum MCPCB {board_thickness_mm:g}mm "
            f"({outer_cu_oz:g}oz Cu, 1W/mK dielectric)"
        ),
    )


def _build_fr4_2l(
    preset_id: str,
    board_thickness_mm: float,
    outer_cu_oz: float,
) -> StackupPreset:
    cu_mm = JLC_OUTER_CU_MM[outer_cu_oz]
    core_mm = round(board_thickness_mm - 2.0 * cu_mm, 4)
    layers = (
        _cu_layer("TopLayer", 0, cu_mm, outer_cu_oz, is_outer=True),
        _fr4_core("Core1", 1, core_mm),
        _cu_layer("BottomLayer", 2, cu_mm, outer_cu_oz, is_outer=True),
    )
    return StackupPreset(
        id=preset_id,
        aliases=(),
        vendor="JLCPCB",
        layer_count=2,
        board_thickness_mm=board_thickness_mm,
        outer_copper_oz=outer_cu_oz,
        inner_copper_oz=0.0,
        prepreg_family="core-only",
        substrate_type="FR-4",
        layers=layers,
        source_url=JLC_CAPABILITIES_SOURCE_URL,
        source_note=f"JLCPCB 2-layer FR-4 {board_thickness_mm:g}mm ({outer_cu_oz:g}oz Cu)",
    )


def _build_fpc(
    preset_id: str,
    layer_count: int,
    board_thickness_mm: float,
    copper_oz: float,
    dielectric_thicknesses_mm: tuple[float, ...],
    source_note: str,
) -> StackupPreset:
    cu_mm = JLC_OUTER_CU_MM[copper_oz]
    cu_names = _copper_layer_names(layer_count)
    layers: list[StackupLayer] = []
    idx = 0
    for i, cname in enumerate(cu_names):
        layers.append(_cu_layer(cname, idx, cu_mm, copper_oz, is_outer=(i in (0, layer_count - 1))))
        idx += 1
        if i < len(dielectric_thicknesses_mm):
            d_mm = dielectric_thicknesses_mm[i]
            mat = "Polyimide Core (PI)" if (i % 2 == 0) else "FPC Bondply Adhesive"
            layers.append(
                StackupLayer(
                    name=f"Polyimide{i + 1}",
                    index=idx,
                    kind="dielectric",
                    thickness_m=d_mm * MM_TO_METERS,
                    material=mat,
                    permittivity=POLYIMIDE_ER,
                    thermal_k_xy_w_per_mk=POLYIMIDE_THERMAL_K_XY_W_PER_MK,
                    thermal_k_z_w_per_mk=POLYIMIDE_THERMAL_K_Z_W_PER_MK,
                    loss_tangent=POLYIMIDE_DF,
                )
            )
            idx += 1
    return StackupPreset(
        id=preset_id,
        aliases=(),
        vendor="JLCPCB",
        layer_count=layer_count,
        board_thickness_mm=board_thickness_mm,
        outer_copper_oz=copper_oz,
        inner_copper_oz=copper_oz if layer_count >= 4 else 0.0,
        prepreg_family="polyimide",
        substrate_type="FPC",
        soldermask_er=POLYIMIDE_ER,
        soldermask_over_trace_mm=0.025,
        soldermask_over_substrate_mm=0.0275,
        soldermask_between_traces_mm=0.025,
        layers=tuple(layers),
        source_url=JLC_CAPABILITIES_SOURCE_URL,
        source_note=source_note,
    )


def _build_multilayer_fr4(
    preset_id: str,
    layer_count: int,
    board_thickness_mm: float,
    outer_cu_oz: float,
    inner_cu_oz: float,
    prepreg_family: str,
    dielectrics: tuple[tuple[str, float, str, int], ...],
    *,
    aliases: tuple[str, ...] = (),
    source_note: str = "",
) -> StackupPreset:
    """Build a symmetric multilayer FR-4 stackup (4L through 20L).

    Each item in ``dielectrics`` is ``(kind, thickness_mm, code, plies)`` where
    ``kind`` is ``"pp"`` or ``"core"``. There must be ``layer_count - 1`` entries.
    """
    if len(dielectrics) != layer_count - 1:
        raise ValueError(
            f"{preset_id}: expected {layer_count - 1} dielectrics, got {len(dielectrics)}"
        )

    outer_mm = JLC_OUTER_CU_MM[outer_cu_oz]
    inner_mm = JLC_INNER_CU_MM[inner_cu_oz]
    cu_names = _copper_layer_names(layer_count)

    layers: list[StackupLayer] = []
    idx = 0
    pp_num = 1
    core_num = 1

    for i, cname in enumerate(cu_names):
        is_outer = i == 0 or i == layer_count - 1
        c_oz = outer_cu_oz if is_outer else inner_cu_oz
        c_mm = outer_mm if is_outer else inner_mm
        layers.append(_cu_layer(cname, idx, c_mm, c_oz, is_outer=is_outer))
        idx += 1

        if i < len(dielectrics):
            dkind, d_mm, code, plies = dielectrics[i]
            if dkind == "core":
                layers.append(_fr4_core(f"Core{core_num}", idx, d_mm))
                core_num += 1
            else:
                layers.append(_fr4_prepreg(f"Prepreg{pp_num}", idx, d_mm, code, plies=plies))
                pp_num += 1
            idx += 1

    # Auto-add 2313 alias for any 3313 preset if not already provided
    alias_list = list(aliases)
    if preset_id.endswith("-3313"):
        legacy_alias = preset_id[:-5] + "-2313"
        if legacy_alias not in alias_list:
            alias_list.append(legacy_alias)

    return StackupPreset(
        id=preset_id,
        aliases=tuple(alias_list),
        vendor="JLCPCB",
        layer_count=layer_count,
        board_thickness_mm=board_thickness_mm,
        outer_copper_oz=outer_cu_oz,
        inner_copper_oz=inner_cu_oz,
        prepreg_family=prepreg_family,
        substrate_type="FR-4",
        layers=tuple(layers),
        source_url=JLC_IMPEDANCE_SOURCE_URL,
        source_note=source_note
        or (
            f"JLCPCB {layer_count}-layer {board_thickness_mm:g}mm "
            f"({outer_cu_oz:g}oz/{inner_cu_oz:g}oz, {prepreg_family})"
        ),
    )


def _symmetric_multilayer_dielectrics(
    layer_count: int,
    outer_pp: tuple[str, float, int],
    inner_cores_mm: tuple[float, ...],
    inner_pps: tuple[tuple[str, float, int], ...],
) -> tuple[tuple[str, float, str, int], ...]:
    """Assemble alternating (pp, core, pp, core, ..., pp) for even N>=4 layers.

    For N layers (N even, N>=4), there are N-1 dielectrics:
    - index 0, 2, 4, ..., N-2 are prepregs (N/2 total): outer_pp at ends, inner_pps in middle
    - index 1, 3, 5, ..., N-3 are cores (N/2 - 1 total): inner_cores_mm
    """
    n_pp = layer_count // 2
    n_core = n_pp - 1
    if len(inner_cores_mm) != n_core:
        raise ValueError(f"Expected {n_core} cores for {layer_count}L, got {len(inner_cores_mm)}")
    if len(inner_pps) != max(0, n_pp - 2):
        raise ValueError(
            f"Expected {max(0, n_pp - 2)} inner prepregs for {layer_count}L, got {len(inner_pps)}"
        )

    all_pps = (outer_pp, *inner_pps, outer_pp)
    result: list[tuple[str, float, str, int]] = []
    for i in range(layer_count - 1):
        if i % 2 == 0:
            code, thick, plies = all_pps[i // 2]
            result.append(("pp", thick, code, plies))
        else:
            result.append(("core", inner_cores_mm[i // 2], "core", 1))
    return tuple(result)


# ---------------------------------------------------------------------------
# Catalog construction (1L through 20L, FR-4 + Aluminum MCPCB + FPC)
# ---------------------------------------------------------------------------


def _build_catalog() -> tuple[StackupPreset, ...]:
    presets: list[StackupPreset] = []

    # ---- 1-Layer FR-4 ----
    for thick in (0.6, 0.8, 1.0, 1.2, 1.6, 2.0):
        tcode = f"{int(round(thick * 10)):02d}"
        presets.append(_build_fr4_1l(f"JLC01{tcode}10", thick, 1.0))
    for thick in (1.0, 1.6, 2.0):
        tcode = f"{int(round(thick * 10)):02d}"
        presets.append(_build_fr4_1l(f"JLC01{tcode}20", thick, 2.0))

    # ---- 1-Layer Aluminum MCPCB ----
    for thick in (1.0, 1.2, 1.6, 2.0):
        tcode = f"{int(round(thick * 10)):02d}"
        presets.append(_build_alu_1l(f"JLC01{tcode}10-ALU", thick, 1.0))
    presets.append(_build_alu_1l("JLC011620-ALU", 1.6, 2.0))

    # ---- 2-Layer FR-4 (0.4mm - 2.5mm, 1oz / 2oz / 3oz) ----
    for thick in (0.4, 0.6, 0.8, 1.0, 1.2, 1.6, 2.0, 2.5):
        tcode = f"{int(round(thick * 10)):02d}"
        presets.append(_build_fr4_2l(f"JLC02{tcode}10", thick, 1.0))
    for thick in (0.8, 1.0, 1.2, 1.6, 2.0):
        tcode = f"{int(round(thick * 10)):02d}"
        presets.append(_build_fr4_2l(f"JLC02{tcode}20", thick, 2.0))
    for thick in (1.6, 2.0):
        tcode = f"{int(round(thick * 10)):02d}"
        presets.append(_build_fr4_2l(f"JLC02{tcode}30", thick, 3.0))

    # ---- FPC (1L, 2L, 4L) ----
    presets.extend(
        [
            _build_fpc(
                "JLC0101H0-FPC",
                1,
                0.10,
                0.5,
                (0.025,),
                "JLCPCB 1-layer FPC (0.5oz Cu, 25um PI core)",
            ),
            _build_fpc(
                "JLC010110-FPC",
                1,
                0.12,
                1.0,
                (0.025,),
                "JLCPCB 1-layer FPC (1oz Cu, 25um PI core)",
            ),
            _build_fpc(
                "JLC0201H0-FPC",
                2,
                0.11,
                0.5,
                (0.025,),
                "JLCPCB 2-layer FPC (0.5oz Cu, 25um PI core)",
            ),
            _build_fpc(
                "JLC020210-FPC",
                2,
                0.15,
                1.0,
                (0.050,),
                "JLCPCB 2-layer FPC (1oz Cu, 50um PI core)",
            ),
            _build_fpc(
                "JLC0403HH-FPC",
                4,
                0.30,
                0.5,
                (0.025, 0.050, 0.025),
                "JLCPCB 4-layer FPC (0.5oz Cu, 25um PI cores + 50um bondply)",
            ),
        ]
    )

    # ---- 4-Layer FR-4 (0.6mm, 0.8mm, 1.0mm, 1.2mm, 1.6mm, 2.0mm, 2.5mm) ----
    # Exact JLCPCB controlled-impedance laminated structures
    four_layer_defs: list[tuple[str, float, float, float, str, float, float]] = [
        # (id, board_mm, outer_oz, inner_oz, pp_code, pp_mm, core_mm)
        # 1.6 mm 1oz/0.5oz (most common JLCPCB stackups)
        ("JLC04161H-7628", 1.6, 1.0, 0.5, "7628", 0.2104, 1.065),
        ("JLC04161H-3313", 1.6, 1.0, 0.5, "3313", 0.0994, 1.265),
        ("JLC04161H-2116", 1.6, 1.0, 0.5, "2116", 0.1164, 1.265),
        ("JLC04161H-1080", 1.6, 1.0, 0.5, "1080", 0.0764, 1.300),
        # 1.6 mm 1oz/1oz
        ("JLC041611-7628", 1.6, 1.0, 1.0, "7628", 0.2104, 1.065),
        ("JLC041611-3313", 1.6, 1.0, 1.0, "3313", 0.0994, 1.265),
        ("JLC041611-2116", 1.6, 1.0, 1.0, "2116", 0.1164, 1.265),
        # 1.6 mm 2oz outer (0.5oz / 1oz / 2oz inner)
        ("JLC04162H-7628", 1.6, 2.0, 0.5, "7628", 0.2104, 1.065),
        ("JLC04162H-3313", 1.6, 2.0, 0.5, "3313", 0.0994, 1.220),
        ("JLC04162H-2116", 1.6, 2.0, 0.5, "2116", 0.1164, 1.200),
        ("JLC041621-7628", 1.6, 2.0, 1.0, "7628", 0.2104, 1.000),
        ("JLC041621-3313", 1.6, 2.0, 1.0, "3313", 0.0994, 1.200),
        ("JLC041622-7628", 1.6, 2.0, 2.0, "7628", 0.2104, 0.900),
        # 0.6 mm
        ("JLC04061H-1080", 0.6, 1.0, 0.5, "1080", 0.0764, 0.350),
        # 0.8 mm
        ("JLC04081H-7628", 0.8, 1.0, 0.5, "7628", 0.2104, 0.300),
        ("JLC04081H-3313", 0.8, 1.0, 0.5, "3313", 0.0994, 0.500),
        ("JLC04081H-2116", 0.8, 1.0, 0.5, "2116", 0.1164, 0.450),
        ("JLC04081H-1080", 0.8, 1.0, 0.5, "1080", 0.0764, 0.550),
        # 1.0 mm
        ("JLC04101H-7628", 1.0, 1.0, 0.5, "7628", 0.2104, 0.500),
        ("JLC04101H-3313", 1.0, 1.0, 0.5, "3313", 0.0994, 0.700),
        ("JLC04101H-2116", 1.0, 1.0, 0.5, "2116", 0.1164, 0.650),
        # 1.2 mm
        ("JLC04121H-7628", 1.2, 1.0, 0.5, "7628", 0.2104, 0.700),
        ("JLC04121H-3313", 1.2, 1.0, 0.5, "3313", 0.0994, 0.900),
        ("JLC04121H-2116", 1.2, 1.0, 0.5, "2116", 0.1164, 0.850),
        ("JLC04121H-1080", 1.2, 1.0, 0.5, "1080", 0.0764, 0.950),
        # 2.0 mm
        ("JLC04201H-7628", 2.0, 1.0, 0.5, "7628", 0.2104, 1.465),
        ("JLC04201H-3313", 2.0, 1.0, 0.5, "3313", 0.0994, 1.665),
        ("JLC04202H-7628", 2.0, 2.0, 0.5, "7628", 0.2104, 1.400),
        # 2.5 mm
        ("JLC04251H-7628", 2.5, 1.0, 0.5, "7628", 0.2104, 1.965),
    ]
    for pid, bmm, ooz, ioz, pp, ppmm, cmm in four_layer_defs:
        presets.append(
            _build_multilayer_fr4(
                pid,
                4,
                bmm,
                ooz,
                ioz,
                pp,
                _symmetric_multilayer_dielectrics(4, (pp, ppmm, 1), (cmm,), ()),
            )
        )

    # ---- 6-Layer FR-4 (0.8mm, 1.0mm, 1.2mm, 1.6mm, 2.0mm) ----
    # 6L has 3 prepregs (outer, center, outer) and 2 cores (Core1, Core2)
    presets.extend(
        [
            # 1.6 mm 1oz/0.5oz
            _build_multilayer_fr4(
                "JLC06161H-3313",
                6,
                1.6,
                1.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    6, ("3313", 0.0994, 1), (0.550, 0.550), (("2116", 0.1308, 1),)
                ),
            ),
            _build_multilayer_fr4(
                "JLC06161H-2116",
                6,
                1.6,
                1.0,
                0.5,
                "2116",
                _symmetric_multilayer_dielectrics(
                    6, ("2116", 0.2234, 2), (0.300, 0.300), (("7628", 0.4168, 2),)
                ),
                source_note=(
                    "JLCPCB 6L 1.6mm 2116+3313 outer (0.2234mm), 0.3mm cores, 7628*2 center"
                ),
            ),
            _build_multilayer_fr4(
                "JLC06161H-7628",
                6,
                1.6,
                1.0,
                0.5,
                "7628",
                _symmetric_multilayer_dielectrics(
                    6, ("7628", 0.2104, 1), (0.400, 0.400), (("7628", 0.2028, 1),)
                ),
            ),
            _build_multilayer_fr4(
                "JLC06161H-1080",
                6,
                1.6,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    6, ("1080", 0.0764, 1), (0.550, 0.550), (("7628", 0.2028, 1),)
                ),
            ),
            # 1.6 mm 1oz/1oz & 2oz outer variants
            _build_multilayer_fr4(
                "JLC061611-3313",
                6,
                1.6,
                1.0,
                1.0,
                "3313",
                _symmetric_multilayer_dielectrics(
                    6, ("3313", 0.0994, 1), (0.500, 0.500), (("2116", 0.1900, 2),)
                ),
            ),
            _build_multilayer_fr4(
                "JLC06162H-3313",
                6,
                1.6,
                2.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    6, ("3313", 0.0994, 1), (0.500, 0.500), (("2116", 0.1900, 2),)
                ),
            ),
            _build_multilayer_fr4(
                "JLC061621-3313",
                6,
                1.6,
                2.0,
                1.0,
                "3313",
                _symmetric_multilayer_dielectrics(
                    6, ("3313", 0.0994, 1), (0.450, 0.450), (("7628", 0.2104, 1),)
                ),
            ),
            # 0.8 mm, 1.0 mm, 1.2 mm, 2.0 mm
            _build_multilayer_fr4(
                "JLC06081H-1080",
                6,
                0.8,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    6, ("1080", 0.0764, 1), (0.150, 0.150), (("7628", 0.2028, 1),)
                ),
            ),
            _build_multilayer_fr4(
                "JLC06101H-3313",
                6,
                1.0,
                1.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    6, ("3313", 0.0994, 1), (0.250, 0.250), (("2116", 0.1700, 2),)
                ),
            ),
            _build_multilayer_fr4(
                "JLC06121H-3313",
                6,
                1.2,
                1.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    6, ("3313", 0.0994, 1), (0.350, 0.350), (("2116", 0.1700, 2),)
                ),
            ),
            _build_multilayer_fr4(
                "JLC06121H-1080",
                6,
                1.2,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    6, ("1080", 0.0764, 1), (0.350, 0.350), (("7628", 0.2104, 1),)
                ),
            ),
            _build_multilayer_fr4(
                "JLC06201H-3313",
                6,
                2.0,
                1.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    6, ("3313", 0.0994, 1), (0.650, 0.650), (("7628", 0.3600, 2),)
                ),
            ),
            _build_multilayer_fr4(
                "JLC06201H-7628",
                6,
                2.0,
                1.0,
                0.5,
                "7628",
                _symmetric_multilayer_dielectrics(
                    6, ("7628", 0.2104, 1), (0.550, 0.550), (("7628", 0.3500, 2),)
                ),
            ),
        ]
    )

    # ---- 8-Layer FR-4 (1.0mm, 1.2mm, 1.6mm, 2.0mm) ----
    # 8L has 4 prepregs (outer, inner, inner, outer) and 3 cores
    presets.extend(
        [
            _build_multilayer_fr4(
                "JLC08161H-3313",
                8,
                1.6,
                1.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    8,
                    ("3313", 0.0994, 1),
                    (0.100, 0.300, 0.100),
                    (("2116", 0.3568, 3), ("2116", 0.3568, 3)),
                ),
                source_note=(
                    "JLCPCB 8L 1.6mm 3313 (0.0994mm outer, 0.1/0.3/0.1mm cores, 2116*3 inner)"
                ),
            ),
            _build_multilayer_fr4(
                "JLC08161H-2116",
                8,
                1.6,
                1.0,
                0.5,
                "2116",
                _symmetric_multilayer_dielectrics(
                    8,
                    ("2116", 0.1164, 1),
                    (0.100, 0.300, 0.100),
                    (("2116", 0.3400, 3), ("2116", 0.3400, 3)),
                ),
            ),
            _build_multilayer_fr4(
                "JLC08161H-1080",
                8,
                1.6,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    8,
                    ("1080", 0.0764, 1),
                    (0.100, 0.300, 0.100),
                    (("2116", 0.3800, 3), ("2116", 0.3800, 3)),
                ),
            ),
            _build_multilayer_fr4(
                "JLC08161H-7628",
                8,
                1.6,
                1.0,
                0.5,
                "7628",
                _symmetric_multilayer_dielectrics(
                    8,
                    ("7628", 0.2104, 1),
                    (0.150, 0.300, 0.150),
                    (("7628", 0.2104, 1), ("7628", 0.2104, 1)),
                ),
            ),
            _build_multilayer_fr4(
                "JLC081611-3313",
                8,
                1.6,
                1.0,
                1.0,
                "3313",
                _symmetric_multilayer_dielectrics(
                    8,
                    ("3313", 0.0994, 1),
                    (0.100, 0.250, 0.100),
                    (("2116", 0.3300, 3), ("2116", 0.3300, 3)),
                ),
            ),
            _build_multilayer_fr4(
                "JLC08162H-3313",
                8,
                1.6,
                2.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    8,
                    ("3313", 0.0994, 1),
                    (0.100, 0.250, 0.100),
                    (("2116", 0.3400, 3), ("2116", 0.3400, 3)),
                ),
            ),
            _build_multilayer_fr4(
                "JLC08101H-1080",
                8,
                1.0,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    8,
                    ("1080", 0.0764, 1),
                    (0.100, 0.150, 0.100),
                    (("2116", 0.1700, 2), ("2116", 0.1700, 2)),
                ),
            ),
            _build_multilayer_fr4(
                "JLC08121H-3313",
                8,
                1.2,
                1.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    8,
                    ("3313", 0.0994, 1),
                    (0.100, 0.200, 0.100),
                    (("2116", 0.2200, 2), ("2116", 0.2200, 2)),
                ),
            ),
            _build_multilayer_fr4(
                "JLC08121H-1080",
                8,
                1.2,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    8,
                    ("1080", 0.0764, 1),
                    (0.100, 0.200, 0.100),
                    (("2116", 0.2400, 2), ("2116", 0.2400, 2)),
                ),
            ),
            _build_multilayer_fr4(
                "JLC08201H-3313",
                8,
                2.0,
                1.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    8,
                    ("3313", 0.0994, 1),
                    (0.200, 0.400, 0.200),
                    (("7628", 0.4100, 2), ("7628", 0.4100, 2)),
                ),
            ),
            _build_multilayer_fr4(
                "JLC08201H-7628",
                8,
                2.0,
                1.0,
                0.5,
                "7628",
                _symmetric_multilayer_dielectrics(
                    8,
                    ("7628", 0.2104, 1),
                    (0.200, 0.350, 0.200),
                    (("7628", 0.3200, 2), ("7628", 0.3200, 2)),
                ),
            ),
        ]
    )

    # ---- 10-Layer FR-4 (1.2mm, 1.6mm, 2.0mm) ----
    # 10L has 5 prepregs (outer + 3 inner + outer) and 4 cores
    presets.extend(
        [
            _build_multilayer_fr4(
                "JLC10161H-3313",
                10,
                1.6,
                1.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    10,
                    ("3313", 0.0994, 1),
                    (0.130, 0.130, 0.130, 0.130),
                    (("2116", 0.2150, 2), ("2116", 0.2400, 2), ("2116", 0.2150, 2)),
                ),
            ),
            _build_multilayer_fr4(
                "JLC10161H-2116",
                10,
                1.6,
                1.0,
                0.5,
                "2116",
                _symmetric_multilayer_dielectrics(
                    10,
                    ("2116", 0.1164, 1),
                    (0.130, 0.130, 0.130, 0.130),
                    (("2116", 0.2000, 2), ("2116", 0.2400, 2), ("2116", 0.2000, 2)),
                ),
            ),
            _build_multilayer_fr4(
                "JLC10161H-1080",
                10,
                1.6,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    10,
                    ("1080", 0.0764, 1),
                    (0.130, 0.130, 0.130, 0.130),
                    (("2116", 0.2300, 2), ("2116", 0.2600, 2), ("2116", 0.2300, 2)),
                ),
            ),
            _build_multilayer_fr4(
                "JLC10121H-1080",
                10,
                1.2,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    10,
                    ("1080", 0.0764, 1),
                    (0.100, 0.100, 0.100, 0.100),
                    (("3313", 0.1400, 2), ("3313", 0.1600, 2), ("3313", 0.1400, 2)),
                ),
            ),
            _build_multilayer_fr4(
                "JLC10201H-3313",
                10,
                2.0,
                1.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    10,
                    ("3313", 0.0994, 1),
                    (0.150, 0.200, 0.200, 0.150),
                    (("2116", 0.2800, 2), ("7628", 0.3400, 2), ("2116", 0.2800, 2)),
                ),
            ),
        ]
    )

    # ---- 12-Layer FR-4 (1.6mm, 2.0mm, 2.5mm) ----
    # 12L has 6 prepregs (outer + 4 inner + outer) and 5 cores
    presets.extend(
        [
            _build_multilayer_fr4(
                "JLC12161H-3313",
                12,
                1.6,
                1.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    12,
                    ("3313", 0.0994, 1),
                    (0.100, 0.100, 0.150, 0.100, 0.100),
                    (
                        ("3313", 0.1500, 2),
                        ("3313", 0.1600, 2),
                        ("3313", 0.1600, 2),
                        ("3313", 0.1500, 2),
                    ),
                ),
            ),
            _build_multilayer_fr4(
                "JLC12161H-1080",
                12,
                1.6,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    12,
                    ("1080", 0.0764, 1),
                    (0.100, 0.100, 0.150, 0.100, 0.100),
                    (
                        ("3313", 0.1600, 2),
                        ("3313", 0.1750, 2),
                        ("3313", 0.1750, 2),
                        ("3313", 0.1600, 2),
                    ),
                ),
            ),
            _build_multilayer_fr4(
                "JLC12201H-3313",
                12,
                2.0,
                1.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    12,
                    ("3313", 0.0994, 1),
                    (0.130, 0.130, 0.200, 0.130, 0.130),
                    (
                        ("2116", 0.2100, 2),
                        ("2116", 0.2200, 2),
                        ("2116", 0.2200, 2),
                        ("2116", 0.2100, 2),
                    ),
                ),
            ),
            _build_multilayer_fr4(
                "JLC12251H-2116",
                12,
                2.5,
                1.0,
                0.5,
                "2116",
                _symmetric_multilayer_dielectrics(
                    12,
                    ("2116", 0.1164, 1),
                    (0.150, 0.200, 0.250, 0.200, 0.150),
                    (
                        ("2116", 0.2600, 2),
                        ("2116", 0.2800, 2),
                        ("2116", 0.2800, 2),
                        ("2116", 0.2600, 2),
                    ),
                ),
            ),
        ]
    )

    # ---- 14-Layer FR-4 (1.6mm, 2.0mm, 2.5mm) ----
    # 14L has 7 prepregs (outer + 5 inner + outer) and 6 cores
    presets.extend(
        [
            _build_multilayer_fr4(
                "JLC14161H-1080",
                14,
                1.6,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    14,
                    ("1080", 0.0764, 1),
                    (0.100, 0.100, 0.100, 0.100, 0.100, 0.100),
                    (
                        ("1080", 0.1150, 2),
                        ("1080", 0.1150, 2),
                        ("3313", 0.1300, 2),
                        ("1080", 0.1150, 2),
                        ("1080", 0.1150, 2),
                    ),
                ),
            ),
            _build_multilayer_fr4(
                "JLC14201H-3313",
                14,
                2.0,
                1.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    14,
                    ("3313", 0.0994, 1),
                    (0.100, 0.130, 0.130, 0.130, 0.130, 0.100),
                    (
                        ("3313", 0.1600, 2),
                        ("3313", 0.1700, 2),
                        ("3313", 0.1800, 2),
                        ("3313", 0.1700, 2),
                        ("3313", 0.1600, 2),
                    ),
                ),
            ),
            _build_multilayer_fr4(
                "JLC14251H-2116",
                14,
                2.5,
                1.0,
                0.5,
                "2116",
                _symmetric_multilayer_dielectrics(
                    14,
                    ("2116", 0.1164, 1),
                    (0.150, 0.150, 0.200, 0.200, 0.150, 0.150),
                    (
                        ("2116", 0.2000, 2),
                        ("2116", 0.2000, 2),
                        ("2116", 0.2200, 2),
                        ("2116", 0.2000, 2),
                        ("2116", 0.2000, 2),
                    ),
                ),
            ),
        ]
    )

    # ---- 16-Layer FR-4 (1.6mm, 2.0mm, 2.5mm) ----
    # 16L has 8 prepregs (outer + 6 inner + outer) and 7 cores
    presets.extend(
        [
            _build_multilayer_fr4(
                "JLC16161H-1080",
                16,
                1.6,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    16,
                    ("1080", 0.0764, 1),
                    (0.080, 0.080, 0.080, 0.100, 0.080, 0.080, 0.080),
                    (
                        ("1080", 0.0950, 1),
                        ("1080", 0.1000, 1),
                        ("1080", 0.1000, 1),
                        ("1080", 0.1000, 1),
                        ("1080", 0.1000, 1),
                        ("1080", 0.0950, 1),
                    ),
                ),
            ),
            _build_multilayer_fr4(
                "JLC16201H-1080",
                16,
                2.0,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    16,
                    ("1080", 0.0764, 1),
                    (0.100, 0.100, 0.100, 0.130, 0.100, 0.100, 0.100),
                    (
                        ("3313", 0.1350, 2),
                        ("3313", 0.1450, 2),
                        ("3313", 0.1450, 2),
                        ("3313", 0.1450, 2),
                        ("3313", 0.1450, 2),
                        ("3313", 0.1350, 2),
                    ),
                ),
            ),
            _build_multilayer_fr4(
                "JLC16251H-3313",
                16,
                2.5,
                1.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    16,
                    ("3313", 0.0994, 1),
                    (0.130, 0.130, 0.130, 0.150, 0.130, 0.130, 0.130),
                    (
                        ("2116", 0.1750, 2),
                        ("2116", 0.1800, 2),
                        ("2116", 0.1900, 2),
                        ("2116", 0.1900, 2),
                        ("2116", 0.1800, 2),
                        ("2116", 0.1750, 2),
                    ),
                ),
            ),
        ]
    )

    # ---- 18-Layer FR-4 (1.6mm, 2.0mm, 2.5mm) ----
    # 18L has 9 prepregs (outer + 7 inner + outer) and 8 cores
    presets.extend(
        [
            _build_multilayer_fr4(
                "JLC18161H-10806",
                18,
                1.6,
                1.0,
                0.5,
                "10806",
                _symmetric_multilayer_dielectrics(
                    18,
                    ("10806", 0.0650, 1),
                    (0.075, 0.075, 0.075, 0.075, 0.075, 0.075, 0.075, 0.075),
                    (
                        ("10806", 0.0750, 1),
                        ("10806", 0.0800, 1),
                        ("10806", 0.0800, 1),
                        ("1080", 0.0850, 1),
                        ("10806", 0.0800, 1),
                        ("10806", 0.0800, 1),
                        ("10806", 0.0750, 1),
                    ),
                ),
            ),
            _build_multilayer_fr4(
                "JLC18201H-1080",
                18,
                2.0,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    18,
                    ("1080", 0.0764, 1),
                    (0.090, 0.090, 0.090, 0.100, 0.100, 0.090, 0.090, 0.090),
                    (
                        ("1080", 0.1050, 1),
                        ("1080", 0.1100, 1),
                        ("1080", 0.1150, 1),
                        ("3313", 0.1200, 1),
                        ("1080", 0.1150, 1),
                        ("1080", 0.1100, 1),
                        ("1080", 0.1050, 1),
                    ),
                ),
            ),
            _build_multilayer_fr4(
                "JLC18251H-3313",
                18,
                2.5,
                1.0,
                0.5,
                "3313",
                _symmetric_multilayer_dielectrics(
                    18,
                    ("3313", 0.0994, 1),
                    (0.100, 0.120, 0.120, 0.130, 0.130, 0.120, 0.120, 0.100),
                    (
                        ("3313", 0.1450, 2),
                        ("3313", 0.1500, 2),
                        ("3313", 0.1500, 2),
                        ("3313", 0.1600, 2),
                        ("3313", 0.1500, 2),
                        ("3313", 0.1500, 2),
                        ("3313", 0.1450, 2),
                    ),
                ),
            ),
        ]
    )

    # ---- 20-Layer FR-4 (2.0mm, 2.5mm) ----
    # 20L has 10 prepregs (outer + 8 inner + outer) and 9 cores
    presets.extend(
        [
            _build_multilayer_fr4(
                "JLC20201H-1080",
                20,
                2.0,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    20,
                    ("1080", 0.0764, 1),
                    (0.080, 0.080, 0.080, 0.080, 0.100, 0.080, 0.080, 0.080, 0.080),
                    (
                        ("1080", 0.0950, 1),
                        ("1080", 0.0950, 1),
                        ("1080", 0.1000, 1),
                        ("1080", 0.1000, 1),
                        ("1080", 0.1000, 1),
                        ("1080", 0.1000, 1),
                        ("1080", 0.0950, 1),
                        ("1080", 0.0950, 1),
                    ),
                ),
            ),
            _build_multilayer_fr4(
                "JLC20201H-10806",
                20,
                2.0,
                1.0,
                0.5,
                "10806",
                _symmetric_multilayer_dielectrics(
                    20,
                    ("10806", 0.0650, 1),
                    (0.085, 0.085, 0.085, 0.085, 0.100, 0.085, 0.085, 0.085, 0.085),
                    (
                        ("10806", 0.0900, 1),
                        ("10806", 0.0950, 1),
                        ("10806", 0.1000, 1),
                        ("10806", 0.1000, 1),
                        ("10806", 0.1000, 1),
                        ("10806", 0.1000, 1),
                        ("10806", 0.0950, 1),
                        ("10806", 0.0900, 1),
                    ),
                ),
            ),
            _build_multilayer_fr4(
                "JLC20251H-1080",
                20,
                2.5,
                1.0,
                0.5,
                "1080",
                _symmetric_multilayer_dielectrics(
                    20,
                    ("1080", 0.0764, 1),
                    (0.100, 0.100, 0.100, 0.100, 0.130, 0.100, 0.100, 0.100, 0.100),
                    (
                        ("3313", 0.1300, 1),
                        ("3313", 0.1350, 1),
                        ("3313", 0.1400, 1),
                        ("3313", 0.1400, 1),
                        ("3313", 0.1400, 1),
                        ("3313", 0.1400, 1),
                        ("3313", 0.1350, 1),
                        ("3313", 0.1300, 1),
                    ),
                ),
            ),
        ]
    )

    return tuple(presets)


STACKUP_PRESETS: tuple[StackupPreset, ...] = _build_catalog()

_PRESET_BY_ID: dict[str, StackupPreset] = {p.id.upper(): p for p in STACKUP_PRESETS}
_ALIAS_TO_ID: dict[str, str] = {}
for _preset in STACKUP_PRESETS:
    _ALIAS_TO_ID[_preset.id.upper()] = _preset.id
    for _alias in _preset.aliases:
        _ALIAS_TO_ID[_alias.upper()] = _preset.id

# Preferred default preset per layer count when geometry lacks physical stackup info
_DEFAULT_PRESET_BY_LAYERS: dict[int, str] = {
    1: "JLC011610",
    2: "JLC021610",
    4: "JLC04161H-7628",
    6: "JLC06161H-3313",
    8: "JLC08161H-3313",
    10: "JLC10161H-3313",
    12: "JLC12161H-3313",
    14: "JLC14161H-1080",
    16: "JLC16161H-1080",
    18: "JLC18161H-10806",
    20: "JLC20201H-1080",
}


# ---------------------------------------------------------------------------
# Lookup & listing API
# ---------------------------------------------------------------------------


def _ota_presets() -> tuple[list[StackupPreset], dict[str, StackupPreset], dict[str, str]]:
    ota = get_ota_domain("stackup_presets")
    raw_presets = ota.get("presets")
    if not raw_presets:
        return [], {}, {}
    mat = ota.get("material_constants") or {}
    cu_k = mat.get("copper_thermal_k", COPPER_THERMAL_K_W_PER_MK)
    fr4_k_xy = mat.get("fr4_thermal_k_xy", FR4_THERMAL_K_XY_W_PER_MK)
    fr4_k_z = mat.get("fr4_thermal_k_z", FR4_THERMAL_K_Z_W_PER_MK)
    sm_er = mat.get("soldermask_er", JLC_SOLDERMASK_ER)
    presets: list[StackupPreset] = []
    by_id: dict[str, StackupPreset] = {}
    aliases: dict[str, str] = {}
    for p in raw_presets:
        layers = tuple(
            StackupLayer(
                name=lyr["name"],
                index=lyr["index"],
                kind=lyr["kind"],
                thickness_m=lyr["thickness_mm"] * MM_TO_METERS,
                material=lyr["material"],
                permittivity=lyr.get("permittivity"),
                loss_tangent=lyr.get("loss_tangent"),
                thermal_k_xy_w_per_mk=(
                    lyr["thermal_k_xy_w_per_mk"]
                    if lyr.get("thermal_k_xy_w_per_mk") is not None
                    else (cu_k if lyr["kind"] == "copper" else fr4_k_xy)
                ),
                thermal_k_z_w_per_mk=(
                    lyr["thermal_k_z_w_per_mk"]
                    if lyr.get("thermal_k_z_w_per_mk") is not None
                    else (cu_k if lyr["kind"] == "copper" else fr4_k_z)
                ),
            )
            for lyr in p.get("layers", ())
        )
        preset = StackupPreset(
            id=p["id"],
            aliases=tuple(p.get("aliases", ())),
            vendor=p.get("vendor", "OTA"),
            layer_count=p["layer_count"],
            board_thickness_mm=p["board_thickness_mm"],
            outer_copper_oz=p.get("outer_copper_oz", 1.0),
            inner_copper_oz=p.get("inner_copper_oz", 0.5),
            prepreg_family=p.get("prepreg_family", "custom"),
            substrate_type=p.get("substrate_type", "FR-4"),
            soldermask_er=sm_er,
            layers=layers,
            source_note=p.get("source_note", "OTA stackup preset"),
        )
        presets.append(preset)
        by_id[preset.id] = preset
        aliases[preset.id.upper().replace("_", "-")] = preset.id
        for a in preset.aliases:
            aliases[a.upper().replace("_", "-")] = preset.id
    return presets, by_id, aliases


def normalize_preset_id(preset_id: str) -> str:
    """Normalize a preset ID (case-insensitive) and resolve legacy aliases (e.g. 2313->3313)."""
    cleaned = preset_id.strip().upper().replace("_", "-")
    _, _, ota_aliases = _ota_presets()
    if cleaned in ota_aliases:
        return ota_aliases[cleaned]
    if cleaned in _ALIAS_TO_ID:
        return _ALIAS_TO_ID[cleaned]
    # Generic -2313 -> -3313 normalization fallback
    if cleaned.endswith("-2313"):
        candidate = cleaned[:-5] + "-3313"
        if candidate in _ALIAS_TO_ID:
            return _ALIAS_TO_ID[candidate]
    return cleaned


def get_stackup_preset(preset_id: str) -> StackupPreset:
    """Return the immutable ``StackupPreset`` matching ``preset_id`` or an alias.

    Raises ``KeyError`` if no matching preset exists.
    """
    canonical = normalize_preset_id(preset_id)
    _, ota_by_id, _ = _ota_presets()
    preset = ota_by_id.get(canonical) or _PRESET_BY_ID.get(canonical)
    if preset is None:
        sample = ", ".join(sorted(_PRESET_BY_ID)[:8])
        raise KeyError(
            f"Unknown JLCPCB stackup preset '{preset_id}'. "
            f"Known presets include: {sample}, ... ({len(_PRESET_BY_ID)} total)."
        )
    return preset


def list_stackup_presets(
    *,
    layer_count: int | None = None,
    board_thickness_mm: float | None = None,
    outer_copper_oz: float | None = None,
    inner_copper_oz: float | None = None,
    prepreg_family: str | None = None,
    substrate_type: str | None = None,
) -> list[StackupPreset]:
    """Return presets matching all provided filter criteria."""
    pp_norm: str | None = None
    if prepreg_family is not None:
        pp_raw = prepreg_family.strip().lower()
        pp_norm = PREPREG_ALIASES.get(pp_raw, pp_raw)
    sub_norm = substrate_type.strip().lower() if substrate_type is not None else None

    ota_list, ota_by_id, _ = _ota_presets()
    pool: list[StackupPreset] = (
        [*ota_list, *(p for p in STACKUP_PRESETS if p.id not in ota_by_id)]
        if ota_list
        else list(STACKUP_PRESETS)
    )
    results: list[StackupPreset] = []
    for preset in pool:
        if layer_count is not None and preset.layer_count != layer_count:
            continue
        if (
            board_thickness_mm is not None
            and abs(preset.board_thickness_mm - board_thickness_mm) > 0.05
        ):
            continue
        if outer_copper_oz is not None and abs(preset.outer_copper_oz - outer_copper_oz) > 0.05:
            continue
        if inner_copper_oz is not None and abs(preset.inner_copper_oz - inner_copper_oz) > 0.05:
            continue
        if pp_norm is not None and preset.prepreg_family.lower() != pp_norm:
            continue
        if sub_norm is not None and preset.substrate_type.lower() != sub_norm:
            continue
        results.append(preset)
    return results


# ---------------------------------------------------------------------------
# Automatic stackup & copper detection
# ---------------------------------------------------------------------------

_PREPREG_RE = re.compile(r"\b(10806|7628|3313|2313|2116|1080|106)\b")
_CU_OZ_RE = re.compile(r"(\d+(?:\.\d+)?)\s*oz\b", re.IGNORECASE)


def _thickness_m_to_copper_oz(thickness_m: float) -> float | None:
    """Map physical copper thickness in meters to standard JLCPCB oz/ft^2 weight.

    Recognizes both JLCPCB finished inner 0.5oz (15.2 um / 0.598 mil) and
    nominal 0.5oz (17.5 um / 0.689 mil), as well as 1oz (35 um), 2oz (70 um),
    and 3oz (105 um).
    """
    um = thickness_m * 1.0e6
    if um <= 1.0:
        return None
    if um < 24.0:
        return 0.5
    if um < 52.0:
        return 1.0
    if um < 88.0:
        return 2.0
    if um < 130.0:
        return 3.0
    return round(um / 35.0, 1)


def _extract_prepreg_hint(dielectric_layers: list[StackupLayer]) -> str | None:
    """Extract canonical prepreg code from outer dielectric material strings."""
    if not dielectric_layers:
        return None
    outer_diels = [dielectric_layers[0]]
    if len(dielectric_layers) > 1:
        outer_diels.append(dielectric_layers[-1])
    ota_pp = get_ota_domain("stackup_presets").get("prepreg_specs") or {}
    for layer in outer_diels:
        mat = layer.material or ""
        if ota_pp:
            mat_up = mat.upper()
            for code, spec in ota_pp.items():
                if code in mat_up or any(a in mat_up for a in spec.get("aliases", ())):
                    return code
        match = _PREPREG_RE.search(mat)
        if match:
            code = match.group(1)
            return PREPREG_ALIASES.get(code, code)
    return None


def _extract_substrate_hint(stackup: list[StackupLayer]) -> str:
    """Infer substrate family ('FR-4', 'Aluminum', 'FPC') from layer materials."""
    text = " ".join((layer.material or "") + " " + (layer.name or "") for layer in stackup).lower()
    if any(tok in text for tok in ("aluminum", "aluminium", "mcpcb", "alu")):
        return "Aluminum"
    if any(tok in text for tok in ("polyimide", "kapton", "fpc", "flex", "bondply")):
        return "FPC"
    return "FR-4"


def _is_generic_fallback_stackup(
    copper_layers: list[StackupLayer],
    dielectric_layers: list[StackupLayer],
) -> bool:
    """Return True if stackup looks like an unpopulated uniform-0.2mm adapter fallback."""
    if not dielectric_layers:
        return False
    all_generic_mat = all(
        (d.material or "").strip().upper() in ("", "FR-4", "FR4", "DIELECTRIC")
        for d in dielectric_layers
    )
    all_uniform_02 = all(abs(d.thickness_m * 1.0e3 - 0.2) < 1e-3 for d in dielectric_layers)
    return len(copper_layers) >= 4 and all_generic_mat and all_uniform_02


def _inter_copper_dielectric_spans_mm(ordered: list[StackupLayer]) -> list[float]:
    """Sum consecutive dielectric layers located between adjacent copper layers."""
    cu_positions = [idx for idx, layer in enumerate(ordered) if layer.kind == "copper"]
    if len(cu_positions) < 2:
        return [layer.thickness_m * 1.0e3 for layer in ordered if layer.kind == "dielectric"]
    spans: list[float] = []
    for left, right in zip(cu_positions, cu_positions[1:], strict=False):
        span_mm = sum(
            layer.thickness_m * 1.0e3
            for layer in ordered[left + 1 : right]
            if layer.kind == "dielectric"
        )
        if span_mm > 0.0:
            spans.append(span_mm)
    return spans


def _closeness(actual: float, target: float, scale: float) -> float:
    """Return smooth 0..1 closeness score that drops linearly over ``scale``."""
    if scale <= 0.0:
        return 1.0 if abs(actual - target) < 1e-9 else 0.0
    return max(0.0, 1.0 - abs(actual - target) / scale)


def detect_stackup_preset(board: BoardGeometry) -> StackupDetectionResult:
    """Automatically identify the best-matching JLCPCB stackup preset for ``board``.

    Inspects:
    1. Explicit ``board.stackup_preset`` hint (e.g. from JLC ``PREFERENCE.preferenceConfig``).
    2. Copper layer count, outer & inner copper thicknesses (supporting both 15.2 um
       finished and 17.5 um nominal 0.5 oz inner copper).
    3. Total board thickness, outer dielectric thickness, and internal dielectric profile.
    4. Dielectric material strings (e.g. ``"7628 RC49% 8.6mil"``, aluminum/FPC markers).
    """
    ordered = board.ordered_stackup()
    copper_layers = [layer for layer in ordered if layer.kind == "copper"]
    dielectric_layers = [layer for layer in ordered if layer.kind == "dielectric"]
    n_cu = len(copper_layers)

    warnings: list[str] = []

    # Infer copper weights
    inferred_outer_oz: float | None = None
    inferred_inner_oz: float | None = None
    if n_cu >= 1:
        outer_thicknesses = (
            [copper_layers[0].thickness_m]
            if n_cu == 1
            else [copper_layers[0].thickness_m, copper_layers[-1].thickness_m]
        )
        avg_outer_m = sum(outer_thicknesses) / len(outer_thicknesses)
        inferred_outer_oz = _thickness_m_to_copper_oz(avg_outer_m)
        if inferred_outer_oz is None:
            m = _CU_OZ_RE.search(copper_layers[0].material or "")
            if m:
                inferred_outer_oz = float(m.group(1))
    if n_cu >= 4:
        inner_cu = copper_layers[1:-1]
        avg_inner_m = sum(c.thickness_m for c in inner_cu) / len(inner_cu)
        inferred_inner_oz = _thickness_m_to_copper_oz(avg_inner_m)
    elif n_cu in (1, 2):
        inferred_inner_oz = 0.0

    # Infer total board thickness
    inferred_board_mm: float | None = None
    if ordered and dielectric_layers:
        total_mm = sum(layer.thickness_m for layer in ordered) * 1.0e3
        if total_mm > 0.01:
            inferred_board_mm = round(total_mm, 4)

    # 1. Explicit hint check (from JLC PREFERENCE.preferenceConfig or user metadata)
    hint = getattr(board, "stackup_preset", None)
    if hint:
        canonical_hint = normalize_preset_id(hint)
        if canonical_hint in _PRESET_BY_ID:
            preset = _PRESET_BY_ID[canonical_hint]
            if n_cu == 0 or preset.layer_count == n_cu:
                matched = [f"explicit_preset={preset.id}", f"layer_count={preset.layer_count}"]
                if inferred_outer_oz is not None:
                    matched.append(f"outer_cu={inferred_outer_oz:g}oz")
                if inferred_inner_oz is not None and preset.layer_count >= 4:
                    matched.append(f"inner_cu={inferred_inner_oz:g}oz")
                if inferred_board_mm is not None:
                    matched.append(f"board_thickness={inferred_board_mm:.3f}mm")
                return StackupDetectionResult(
                    preset=preset,
                    preset_id=preset.id,
                    confidence=1.0,
                    matched_features=tuple(matched),
                    warnings=tuple(warnings),
                    candidates=((preset.id, 1.0),),
                    inferred_layer_count=n_cu or preset.layer_count,
                    inferred_board_thickness_mm=inferred_board_mm,
                    inferred_outer_copper_oz=inferred_outer_oz,
                    inferred_inner_copper_oz=inferred_inner_oz,
                )
            warnings.append(
                f"Board stackup_preset hint '{hint}' ({preset.layer_count}L) does not match "
                f"board copper layer count ({n_cu}L); falling back to geometric detection."
            )
        else:
            warnings.append(
                f"Unrecognized board stackup_preset hint '{hint}'; "
                "falling back to geometric detection."
            )

    if n_cu == 0:
        warnings.append("Board has no copper layers in stackup.")
        return StackupDetectionResult(
            preset=None,
            preset_id=None,
            confidence=0.0,
            matched_features=(),
            warnings=tuple(warnings),
            candidates=(),
            inferred_layer_count=0,
            inferred_board_thickness_mm=inferred_board_mm,
            inferred_outer_copper_oz=None,
            inferred_inner_copper_oz=None,
        )

    ota_list, ota_by_id, _ = _ota_presets()
    all_presets = (
        [*ota_list, *(p for p in STACKUP_PRESETS if p.id not in ota_by_id)]
        if ota_list
        else list(STACKUP_PRESETS)
    )
    candidates_pool = [p for p in all_presets if p.layer_count == n_cu]
    if not candidates_pool:
        warnings.append(f"No JLCPCB preset available for {n_cu}-layer board.")
        return StackupDetectionResult(
            preset=None,
            preset_id=None,
            confidence=0.0,
            matched_features=(f"layer_count={n_cu}",),
            warnings=tuple(warnings),
            candidates=(),
            inferred_layer_count=n_cu,
            inferred_board_thickness_mm=inferred_board_mm,
            inferred_outer_copper_oz=inferred_outer_oz,
            inferred_inner_copper_oz=inferred_inner_oz,
        )

    # Detect fallback uniform-0.2mm stackups (boards lacking LAYER_PHYS)
    is_fallback = _is_generic_fallback_stackup(copper_layers, dielectric_layers)
    if is_fallback:
        warnings.append(
            "Board stackup appears to use uniform 0.2mm fallback dielectrics without physical "
            "LAYER_PHYS data; selecting default JLCPCB preset for this layer count."
        )

    substrate_hint = _extract_substrate_hint(ordered)
    prepreg_hint = _extract_prepreg_hint(dielectric_layers)
    inter_copper_spans_mm = _inter_copper_dielectric_spans_mm(ordered)
    outer_diel_mm = (
        inter_copper_spans_mm[0]
        if inter_copper_spans_mm
        else (dielectric_layers[0].thickness_m * 1.0e3 if dielectric_layers else None)
    )
    diel_profile_mm = [d.thickness_m * 1.0e3 for d in dielectric_layers]
    default_id = _DEFAULT_PRESET_BY_LAYERS.get(n_cu)

    scored: list[tuple[float, StackupPreset, list[str]]] = []
    for preset in candidates_pool:
        feats: list[str] = [f"layer_count={n_cu}"]
        weight_sum = 0.0
        score_sum = 0.0

        # Substrate type (weight 0.20)
        weight_sum += 0.20
        if preset.substrate_type == substrate_hint:
            score_sum += 0.20
            feats.append(f"substrate={substrate_hint}")
        else:
            # Strong penalty for cross-substrate mismatch (e.g., FR-4 vs Aluminum/FPC)
            score_sum -= 0.25

        # Outer copper weight (weight 0.15)
        if inferred_outer_oz is not None:
            weight_sum += 0.15
            cu_score = _closeness(inferred_outer_oz, preset.outer_copper_oz, 1.0)
            score_sum += 0.15 * cu_score
            if cu_score >= 0.95:
                feats.append(f"outer_cu={inferred_outer_oz:g}oz")

        # Inner copper weight for >=4L (weight 0.10)
        if n_cu >= 4 and inferred_inner_oz is not None:
            weight_sum += 0.10
            in_score = _closeness(inferred_inner_oz, preset.inner_copper_oz, 0.75)
            score_sum += 0.10 * in_score
            if in_score >= 0.95:
                feats.append(f"inner_cu={inferred_inner_oz:g}oz")

        if not is_fallback:
            # Total board thickness (weight 0.25)
            if inferred_board_mm is not None:
                weight_sum += 0.25
                # Compare against both nominal and exact summed preset thickness
                c_nom = _closeness(inferred_board_mm, preset.board_thickness_mm, 0.35)
                c_sum = _closeness(inferred_board_mm, preset.total_thickness_mm, 0.35)
                t_score = max(c_nom, c_sum)
                score_sum += 0.25 * t_score
                if t_score >= 0.75:
                    feats.append(f"board_thickness={preset.board_thickness_mm:g}mm")

            # Outer dielectric thickness for >=4L (weight 0.25)
            if n_cu >= 4 and outer_diel_mm is not None and preset.outer_prepreg_thickness_mm:
                weight_sum += 0.25
                od_score = _closeness(outer_diel_mm, preset.outer_prepreg_thickness_mm, 0.08)
                score_sum += 0.25 * od_score
                if od_score >= 0.75:
                    feats.append(
                        f"outer_dielectric={outer_diel_mm:.3f}mm->{preset.prepreg_family}"
                    )

            # Prepreg code parsed directly from dielectric material text (weight 0.25)
            if prepreg_hint is not None:
                weight_sum += 0.25
                if preset.prepreg_family == prepreg_hint:
                    score_sum += 0.25
                    feats.append(f"material_prepreg={prepreg_hint}")

            # Full dielectric vector profile similarity when lengths match (weight 0.10)
            preset_diels = [d.thickness_m * 1.0e3 for d in preset.dielectric_layers()]
            profile_vec = (
                diel_profile_mm
                if len(diel_profile_mm) == len(preset_diels)
                else (
                    inter_copper_spans_mm
                    if len(inter_copper_spans_mm) == len(preset_diels)
                    else []
                )
            )
            if profile_vec and preset_diels:
                weight_sum += 0.10
                mean_rel_err = sum(
                    abs(a - b) / max(b, 0.05)
                    for a, b in zip(profile_vec, preset_diels, strict=True)
                ) / len(preset_diels)
                prof_score = max(0.0, 1.0 - mean_rel_err)
                score_sum += 0.10 * prof_score

        raw_score = max(0.0, min(1.0, score_sum / weight_sum)) if weight_sum > 0 else 0.0

        # Tiny deterministic tie-breaker for JLCPCB default preset when scores tie
        if is_fallback:
            # Cap confidence for fallback stackups since physical thicknesses are absent
            raw_score = min(raw_score, 0.45)
            if preset.id == default_id:
                raw_score += 0.05
        elif preset.id == default_id:
            raw_score = min(1.0, raw_score + 0.005)

        scored.append((raw_score, preset, feats))

    scored.sort(key=lambda item: (-item[0], item[1].id))
    best_score, best_preset, best_feats = scored[0]

    if len(scored) >= 2 and (best_score - scored[1][0]) < 0.04 and not is_fallback:
        warnings.append(
            f"Ambiguous stackup match: '{best_preset.id}' ({best_score:.2f}) vs "
            f"'{scored[1][1].id}' ({scored[1][0]:.2f}). Specify --stackup-preset explicitly "
            "for highest accuracy."
        )

    top_candidates = tuple((p.id, round(s, 4)) for s, p, _ in scored[:5])
    return StackupDetectionResult(
        preset=best_preset,
        preset_id=best_preset.id,
        confidence=round(best_score, 4),
        matched_features=tuple(best_feats),
        warnings=tuple(warnings),
        candidates=top_candidates,
        inferred_layer_count=n_cu,
        inferred_board_thickness_mm=inferred_board_mm,
        inferred_outer_copper_oz=inferred_outer_oz,
        inferred_inner_copper_oz=inferred_inner_oz,
    )


# ---------------------------------------------------------------------------
# Preset application
# ---------------------------------------------------------------------------


def apply_stackup_preset(board: BoardGeometry, preset_id: str) -> BoardGeometry:
    """Return a copy of ``board`` with the specified JLCPCB stackup preset applied.

    Original copper layer names and ``layer_id`` values from ``board`` are preserved
    so all traces, polygons, vias, and pads remain validly bound.
    Raises ``KeyError`` for an unknown preset ID or ``ValueError`` if the board's
    copper layer count does not match the preset.
    """
    preset = get_stackup_preset(preset_id)
    orig_copper = board.copper_layers()
    if len(orig_copper) != preset.layer_count:
        raise ValueError(
            f"Stackup preset '{preset.id}' requires {preset.layer_count} copper layers, "
            f"but board '{board.name}' has {len(orig_copper)} copper layers."
        )

    new_stackup: list[StackupLayer] = []
    cu_idx = 0
    for preset_layer in preset.layers:
        if preset_layer.kind == "copper":
            orig = orig_copper[cu_idx]
            cu_idx += 1
            new_stackup.append(
                StackupLayer(
                    name=orig.name,
                    index=preset_layer.index,
                    kind="copper",
                    thickness_m=preset_layer.thickness_m,
                    material=preset_layer.material,
                    layer_id=orig.layer_id,
                    permittivity=None,
                    thermal_k_xy_w_per_mk=preset_layer.thermal_k_xy_w_per_mk,
                    thermal_k_z_w_per_mk=preset_layer.thermal_k_z_w_per_mk,
                    loss_tangent=None,
                )
            )
        else:
            new_stackup.append(preset_layer)

    return BoardGeometry(
        name=board.name,
        source_eda=board.source_eda,
        stackup=new_stackup,
        nets=dict(board.nets),
        polygons=list(board.polygons),
        traces=list(board.traces),
        vias=list(board.vias),
        pads=list(board.pads),
        keepouts=list(board.keepouts),
        components=list(board.components),
        net_classes=list(board.net_classes),
        variants=list(board.variants),
        outline=board.outline,
        pours=list(board.pours),
        layer_id_to_name=dict(board.layer_id_to_name),
        parse_warnings=list(board.parse_warnings),
        stackup_preset=preset.id,
        stackup_detection=dict(board.stackup_detection) if board.stackup_detection else None,
    )
