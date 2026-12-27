"""JLC EDA Pro layer table, physical stackup and design-rule records."""

from __future__ import annotations

import math
import re
from typing import Any

from eprjphys.adapters.copper_contours import _parse_keyed_id
from eprjphys.adapters.format_errors import BoardFormatError
from eprjphys.core.ir import BoardDesignRules, StackupLayer
from eprjphys.core.units import MIL_TO_MM, mil_to_m, oz_to_m

# JLC EDA Pro default solder-mask expansion (2 mil) and tented-via expansion (-25.4 mil).
DEFAULT_SOLDER_MASK_EXPANSION_MM: float = 2.0 * MIL_TO_MM
DEFAULT_VIA_TENT_EXPANSION_MM: float = -25.4 * MIL_TO_MM
_COPPER_LAYER_TYPES: frozenset[str] = frozenset(
    {"TOP", "BOTTOM", "SIGNAL", "PLANE", "INNER", "INNER_PLANE"}
)
_DEFAULT_LAYER_NAMES: dict[int, str] = {
    1: "Top Layer",
    2: "Bottom Layer",
    3: "Top Silkscreen Layer",
    4: "Bottom Silkscreen Layer",
    11: "Board Outline Layer",
    12: "Multi-Layer",
}
_NON_DIELECTRIC_PHYS_IDS: frozenset[int] = frozenset(range(1, 57))
_COATING_MAT_RE = re.compile(r"solder\s*mask|soldermask|paste\s*mask|silk\s*screen", re.I)


def _infer_jlc_substrate_thermal_k(material: str) -> tuple[float | None, float | None]:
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
            return 1.0, 1.0
        return 130.0, 130.0
    if any(tok in low for tok in ("polyimide", "kapton")):
        return 0.20, 0.12
    return None, None


def _positive_material_number(value: Any) -> float:
    """Zero denotes a missing physical property, so callers can mark their fallback."""
    if isinstance(value, bool):
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return number if number > 0.0 and math.isfinite(number) else 0.0


def _build_layers_and_stackup(
    layer_records: dict[str, dict[str, Any]],
    layer_phys_records: dict[str, dict[str, Any]],
) -> tuple[dict[int, str], set[int], list[StackupLayer]]:
    """Build canonical layer-ID mapping and ordered `StackupLayer` list."""
    layer_id_to_name: dict[int, str] = dict(_DEFAULT_LAYER_NAMES)
    layer_id_to_color: dict[int, str] = {}
    copper_ids: set[int] = set()
    used_copper_names: dict[str, int] = {}

    for rid, pl in layer_records.items():
        key = _parse_keyed_id(rid)
        lid_raw = pl.get("layerId", key[1] if len(key) >= 2 else None)
        if isinstance(lid_raw, bool) or not isinstance(lid_raw, int):
            continue
        lid = int(lid_raw)
        ltype = str(pl.get("layerType", "")).upper()
        use = bool(pl.get("use", True))
        raw_name = str(pl.get("layerName", "")).strip()
        raw_color = str(pl.get("activeColor") or pl.get("color") or pl.get("layerColor") or "")
        raw_color = raw_color.strip()
        if raw_color:
            layer_id_to_color[lid] = raw_color
        is_copper = (lid in (1, 2) and use) or (
            use and (ltype in _COPPER_LAYER_TYPES or 15 <= lid <= 46)
        )
        canonical_name = raw_name or _DEFAULT_LAYER_NAMES.get(lid) or f"Layer_{lid}"
        if is_copper:
            if canonical_name in used_copper_names and used_copper_names[canonical_name] != lid:
                raise ValueError(
                    f"Duplicate copper layer name {canonical_name!r} "
                    f"(layer IDs {used_copper_names[canonical_name]} and {lid})."
                )
            used_copper_names[canonical_name] = lid
            copper_ids.add(lid)
        layer_id_to_name[lid] = canonical_name

    if not copper_ids:
        copper_ids = {1, 2}

    # Parse LAYER_PHYS entries keyed by ["LAYER_PHYS", phys_layer_id].
    phys_entries: list[tuple[int, int, dict[str, Any]]] = []
    for rid, pl in layer_phys_records.items():
        key = _parse_keyed_id(rid)
        if len(key) < 2 or isinstance(key[1], bool) or not isinstance(key[1], int):
            continue
        phys_id = int(key[1])
        try:
            z_index = int(pl.get("zIndex", 0))
        except (TypeError, ValueError, OverflowError) as exc:
            raise BoardFormatError(f"Invalid zIndex for LAYER_PHYS {phys_id}") from exc
        phys_entries.append((z_index, phys_id, pl))

    stackup: list[StackupLayer] = []
    physical = {lid: data for _, lid, data in phys_entries}
    if phys_entries and copper_ids.issubset(physical):
        phys_entries.sort(key=lambda item: (item[0], item[1]))
        copper_z = [z for z, pid, _ in phys_entries if pid in copper_ids]
        z_min = min(copper_z) if copper_z else -1
        z_max = max(copper_z) if copper_z else -1
        single_cu_id = next(iter(copper_ids)) if len(copper_ids) == 1 else None

        def _include_single_layer_substrate(z_idx: int, phys_id: int, pl: dict[str, Any]) -> bool:
            if phys_id in _NON_DIELECTRIC_PHYS_IDS or phys_id in layer_records:
                return False
            mat_raw = str(pl.get("material") or "").strip()
            if _COATING_MAT_RE.search(mat_raw):
                return False
            if single_cu_id == 2:
                return z_idx < z_max
            return z_idx > z_min

        seq_index = 1
        diel_count = 0
        for z_idx, phys_id, pl in phys_entries:
            thick_mil = _positive_material_number(pl.get("thickness"))
            eps_raw = _positive_material_number(pl.get("permittivity"))
            eps = eps_raw if eps_raw > 0.0 else None
            lt_raw = _positive_material_number(pl.get("lossTangent") or pl.get("loss_tangent"))
            loss_tan = lt_raw if lt_raw > 0.0 else None
            if phys_id in copper_ids:
                if thick_mil > 0.0:
                    thick_m = mil_to_m(thick_mil)
                else:
                    thick_m = oz_to_m(1.0) if phys_id in (1, 2) else oz_to_m(0.5)
                stackup.append(
                    StackupLayer(
                        name=layer_id_to_name[phys_id],
                        index=seq_index,
                        kind="copper",
                        thickness_m=thick_m,
                        material="copper",
                        layer_id=phys_id,
                        color=layer_id_to_color.get(phys_id),
                        assumed=() if thick_mil else ("thickness_m",),
                    )
                )
                seq_index += 1
            elif z_min < z_idx < z_max or (
                single_cu_id is not None and _include_single_layer_substrate(z_idx, phys_id, pl)
            ):
                diel_count += 1
                mat = str(pl.get("material") or "").strip() or "FR4"
                k_xy, k_z = _infer_jlc_substrate_thermal_k(mat)
                thick_m = mil_to_m(thick_mil) if thick_mil > 0.0 else 0.15e-3
                stackup.append(
                    StackupLayer(
                        name=f"{mat}_{diel_count}",
                        index=seq_index,
                        kind="dielectric",
                        thickness_m=thick_m,
                        material=mat,
                        layer_id=phys_id,
                        permittivity=eps or 4.5,
                        thermal_k_xy_w_per_mk=k_xy,
                        thermal_k_z_w_per_mk=k_z,
                        assumed=tuple(
                            k
                            for k, v in (("permittivity", eps), ("thickness_m", thick_mil))
                            if not v and not (k == "permittivity" and k_xy == 130.0)
                        ),
                        loss_tangent=loss_tan,
                    )
                )
                seq_index += 1
    else:
        # The editor may enable additional signal layers while retaining only
        # the old two-layer LAYER_PHYS records. Never append an inner layer
        # below Bottom. Retain measured foil and flag inferred spacing.
        ordered_cu: list[int] = []
        if 1 in copper_ids:
            ordered_cu.append(1)
        ordered_cu.extend(sorted(lid for lid in copper_ids if lid not in (1, 2)))
        if 2 in copper_ids:
            ordered_cu.append(2)

        gap_m, permittivity = 0.2e-3, 4.5
        if 1 in physical and 2 in physical and len(ordered_cu) > 2:
            order = {pid: z for z, pid, _ in phys_entries}
            z1, z2 = sorted((order[1], order[2]))
            cores = [pl for z, pid, pl in phys_entries if z1 < z < z2 and pid not in copper_ids]
            if len(cores) == 1:
                core = cores[0]
                permittivity = _positive_material_number(core.get("permittivity")) or 4.5
                old_gap_m = mil_to_m(_positive_material_number(core.get("thickness")))
                new_foil_m = len(copper_ids - physical.keys()) * oz_to_m(0.5)
                if old_gap_m > new_foil_m:
                    gap_m = (old_gap_m - new_foil_m) / (len(ordered_cu) - 1)

        seq_index = 1
        if len(ordered_cu) == 1 and ordered_cu[0] == 2:
            stackup.append(
                StackupLayer(
                    name="FR4_1",
                    index=seq_index,
                    kind="dielectric",
                    thickness_m=max(1.6e-3 - oz_to_m(1.0), 0.15e-3),
                    material="FR4",
                    permittivity=permittivity,
                    assumed=("thickness_m", "permittivity"),
                )
            )
            seq_index += 1
        for idx, lid in enumerate(ordered_cu):
            known_mil = _positive_material_number(physical.get(lid, {}).get("thickness"))
            thick_m = (
                mil_to_m(known_mil) if known_mil > 0 else oz_to_m(1.0 if lid in (1, 2) else 0.5)
            )
            stackup.append(
                StackupLayer(
                    name=layer_id_to_name[lid],
                    index=seq_index,
                    kind="copper",
                    thickness_m=thick_m,
                    material="copper",
                    layer_id=lid,
                    color=layer_id_to_color.get(lid),
                    assumed=("thickness_m",) if physical and not known_mil else (),
                )
            )
            seq_index += 1
            if idx + 1 < len(ordered_cu):
                stackup.append(
                    StackupLayer(
                        name=f"FR4_{idx + 1}",
                        index=seq_index,
                        kind="dielectric",
                        thickness_m=gap_m,
                        material="FR4",
                        permittivity=permittivity,
                        assumed=("thickness_m", "permittivity") if physical else (),
                    )
                )
                seq_index += 1
            elif len(ordered_cu) == 1 and ordered_cu[0] != 2:
                stackup.append(
                    StackupLayer(
                        name="FR4_1",
                        index=seq_index,
                        kind="dielectric",
                        thickness_m=max(1.6e-3 - thick_m, 0.15e-3),
                        material="FR4",
                        permittivity=permittivity,
                        assumed=("thickness_m", "permittivity"),
                    )
                )
                seq_index += 1

    return layer_id_to_name, copper_ids, stackup


def _parse_mask_expansion_mm(raw: Any) -> float | None:
    """Parse JLC solder/paste mask expansion (mil) to mm; None means inherit rule."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val * MIL_TO_MM if math.isfinite(val) else None
    if isinstance(raw, dict):
        mode = str(raw.get("mode") or raw.get("type") or "").upper()
        if mode in {"RULE", "AUTO", "DEFAULT"}:
            return None
        if mode in {"TENT", "TENTED", "COVER", "COVERED", "CLOSE", "NONE"}:
            return DEFAULT_VIA_TENT_EXPANSION_MM
        for key in ("value", "expansion", "top", "bottom", "size"):
            if key in raw:
                parsed = _parse_mask_expansion_mm(raw[key])
                if parsed is not None:
                    return parsed
        return None
    if isinstance(raw, str):
        text = raw.strip().upper()
        if text in {"", "RULE", "AUTO", "DEFAULT"}:
            return None
        if text in {"TENT", "TENTED", "COVER", "COVERED", "CLOSE"}:
            return DEFAULT_VIA_TENT_EXPANSION_MM
        try:
            val = float(text)
        except ValueError:
            return None
        return val * MIL_TO_MM if math.isfinite(val) else None
    return None


def _positive_mil_to_mm(raw: Any, *, scale: float = 1.0) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    val = float(raw) * scale
    if not math.isfinite(val) or val <= 0.0:
        return None
    return val * MIL_TO_MM


def _parse_board_design_rules(rule_records: dict[str, dict[str, Any]]) -> BoardDesignRules | None:
    """Extract default JLC EDA manufacturing/DRC rules from RULE records."""
    if not rule_records:
        return None

    def _rule_priority(pl: dict[str, Any]) -> int:
        state = str(pl.get("ruleState") or "").upper()
        return 0 if state == "DEFAULT" else 1

    ordered = sorted(rule_records.items(), key=lambda kv: (_rule_priority(kv[1]), kv[0]))

    min_via_drill_mm: float | None = None
    default_via_drill_mm: float | None = None
    min_via_pad_mm: float | None = None
    default_via_pad_mm: float | None = None
    min_clearance_mm: float | None = None
    track_to_track_mm: float | None = None
    hole_clearance_mm: float | None = None
    min_trace_width_mm: float | None = None
    default_trace_width_mm: float | None = None
    edge_clearance_mm: float | None = None
    min_annular_ring_mm: float | None = None
    solder_mask_expansion_mm: float | None = None
    via_solder_mask_expansion_mm: float | None = None
    min_track_angle_deg: float | None = None

    for rid, pl in ordered:
        key = _parse_keyed_id(rid)
        category = str(key[1]).upper() if len(key) >= 2 else ""
        ctx = pl.get("ruleContext")
        if not isinstance(ctx, dict):
            continue

        if category == "RADIUS" and min_via_drill_mm is None and min_via_pad_mm is None:
            # JLC viaSize stores radii in mil: minInner/defInner (hole), minRadius/defRadius (pad).
            min_via_drill_mm = _positive_mil_to_mm(ctx.get("minInner"), scale=2.0)
            default_via_drill_mm = _positive_mil_to_mm(ctx.get("defInner"), scale=2.0)
            min_via_pad_mm = _positive_mil_to_mm(ctx.get("minRadius"), scale=2.0)
            default_via_pad_mm = _positive_mil_to_mm(ctx.get("defRadius"), scale=2.0)
            if min_annular_ring_mm is None:
                min_annular_ring_mm = _positive_mil_to_mm(
                    ctx.get("minAnnularRing") or ctx.get("minRing")
                )
        elif category == "SAFE" and min_clearance_mm is None:
            spacing_list = ctx.get("safeSpacing")
            if isinstance(spacing_list, list):
                vals: list[float] = []
                track_limits: list[float] = []
                for entry in spacing_list:
                    if not isinstance(entry, dict) or not entry.get("isOpen", True):
                        continue
                    matrix = entry.get("content")
                    if not isinstance(matrix, list):
                        continue
                    # SAFE uses a lower triangle. The first diagonal entry is
                    # track-to-track. Drill, outline and other non-copper rows
                    # must not skew the typical copper spacing.
                    if matrix and isinstance(matrix[0], list) and matrix[0]:
                        gap = _positive_mil_to_mm(matrix[0][0])
                        if gap is not None:
                            track_limits.append(gap)
                    for row in matrix[:7]:
                        if not isinstance(row, list):
                            continue
                        for cell in row:
                            mm = _positive_mil_to_mm(cell)
                            if mm is not None:
                                vals.append(mm)
                if vals:
                    vals.sort()
                    min_clearance_mm = vals[len(vals) // 2]
                    if track_limits:
                        track_to_track_mm = max(track_limits)
        elif category == "OTHER":
            if hole_clearance_mm is None:
                hole_clearance_mm = _positive_mil_to_mm(ctx.get("holeClearance"))
            if edge_clearance_mm is None:
                edge_clearance_mm = _positive_mil_to_mm(
                    ctx.get("boardOutlineClearance")
                    or ctx.get("edgeClearance")
                    or ctx.get("outlineClearance")
                )
            if min_annular_ring_mm is None:
                min_annular_ring_mm = _positive_mil_to_mm(
                    ctx.get("minAnnularRing") or ctx.get("minRing")
                )
            if solder_mask_expansion_mm is None:
                solder_mask_expansion_mm = _parse_mask_expansion_mm(
                    ctx.get("solderMaskExpansion")
                    if ctx.get("solderMaskExpansion") is not None
                    else ctx.get("maskExpansion")
                )
            if via_solder_mask_expansion_mm is None:
                via_solder_mask_expansion_mm = _parse_mask_expansion_mm(
                    ctx.get("viaSolderMaskExpansion")
                    if ctx.get("viaSolderMaskExpansion") is not None
                    else ctx.get("viaMaskExpansion")
                )
                if via_solder_mask_expansion_mm is None:
                    tent = ctx.get("viaTenting")
                    if tent is None:
                        tent = ctx.get("coverVia")
                    if isinstance(tent, bool):
                        via_solder_mask_expansion_mm = (
                            DEFAULT_VIA_TENT_EXPANSION_MM
                            if tent
                            else DEFAULT_SOLDER_MASK_EXPANSION_MM
                        )
            if min_track_angle_deg is None:
                raw_ang = ctx.get("minAngle") or ctx.get("minTrackAngle")
                if not isinstance(raw_ang, bool) and isinstance(raw_ang, (int, float)):
                    ang = float(raw_ang)
                    if math.isfinite(ang) and 0.0 < ang < 180.0:
                        min_track_angle_deg = ang
        elif category in {"SOLDER_MASK", "MASK"}:
            if solder_mask_expansion_mm is None:
                solder_mask_expansion_mm = _parse_mask_expansion_mm(
                    ctx.get("solderMaskExpansion")
                    if ctx.get("solderMaskExpansion") is not None
                    else ctx.get("expansion", ctx.get("maskExpansion"))
                )
            if via_solder_mask_expansion_mm is None:
                via_solder_mask_expansion_mm = _parse_mask_expansion_mm(
                    ctx.get("viaSolderMaskExpansion")
                    if ctx.get("viaSolderMaskExpansion") is not None
                    else ctx.get("viaExpansion")
                )
        elif category == "TRACK" and min_trace_width_mm is None:
            track = ctx.get("track")
            if isinstance(track, dict) and track.get("isOpen", True):
                content = track.get("content")
                if isinstance(content, list):
                    for entry in content:
                        if not isinstance(entry, dict):
                            continue
                        w_min = _positive_mil_to_mm(entry.get("stroMin"))
                        w_def = _positive_mil_to_mm(entry.get("stroDef"))
                        if w_min is not None:
                            min_trace_width_mm = (
                                w_min
                                if min_trace_width_mm is None
                                else min(min_trace_width_mm, w_min)
                            )
                        if w_def is not None and default_trace_width_mm is None:
                            default_trace_width_mm = w_def
            if min_track_angle_deg is None:
                raw_ang = ctx.get("minAngle") or ctx.get("minTrackAngle")
                if not isinstance(raw_ang, bool) and isinstance(raw_ang, (int, float)):
                    ang = float(raw_ang)
                    if math.isfinite(ang) and 0.0 < ang < 180.0:
                        min_track_angle_deg = ang

    if all(
        v is None
        for v in (
            min_via_drill_mm,
            default_via_drill_mm,
            min_via_pad_mm,
            default_via_pad_mm,
            min_clearance_mm,
            hole_clearance_mm,
            min_trace_width_mm,
            default_trace_width_mm,
            edge_clearance_mm,
            min_annular_ring_mm,
            solder_mask_expansion_mm,
            via_solder_mask_expansion_mm,
            min_track_angle_deg,
        )
    ):
        return None

    return BoardDesignRules(
        min_via_drill_mm=min_via_drill_mm,
        default_via_drill_mm=default_via_drill_mm,
        min_via_pad_mm=min_via_pad_mm,
        default_via_pad_mm=default_via_pad_mm,
        min_clearance_mm=min_clearance_mm,
        track_to_track_mm=track_to_track_mm,
        hole_clearance_mm=hole_clearance_mm,
        min_trace_width_mm=min_trace_width_mm,
        default_trace_width_mm=default_trace_width_mm,
        source="jlc_rule",
        edge_clearance_mm=edge_clearance_mm,
        min_annular_ring_mm=min_annular_ring_mm,
        solder_mask_expansion_mm=(
            solder_mask_expansion_mm
            if solder_mask_expansion_mm is not None
            else DEFAULT_SOLDER_MASK_EXPANSION_MM
        ),
        via_solder_mask_expansion_mm=(
            via_solder_mask_expansion_mm
            if via_solder_mask_expansion_mm is not None
            else DEFAULT_VIA_TENT_EXPANSION_MM
        ),
        min_track_angle_deg=min_track_angle_deg,
    )
