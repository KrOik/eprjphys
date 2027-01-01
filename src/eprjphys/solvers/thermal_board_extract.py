"""Board-level extraction of stackup conductivity, device heat sources, vias, sinks, and copper fill."""

from __future__ import annotations

import math
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import numpy as np
import shapely
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from eprjphys.core.component_catalog import match_component_spec
from eprjphys.core.intent import DevicePowerIntent, PowerIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.thermal_packages import (
    get_package_template,
    match_package_template,
    resolve_component_thermal_spec,
)
from eprjphys.solvers.collision_3d import BoardSurface3D, Solid3D, solid_exterior_area_mm2
from eprjphys.solvers.dc_ir_25d import DcIr25DResult
from eprjphys.solvers.mesh_geometry import (
    extract_polygonal,
    polygon_cell_areas,
    rasterize_board_copper_fill,
)
from eprjphys.solvers.thermal_contact_overlap import (
    _contact_pads,
    _is_mechanical_only_pad,
    _pad_contact_wkb_hex,
    detect_epad_pad,
    extract_typed_pad_contacts,
)
from eprjphys.solvers.thermal_escape import compute_epad_via_wick_fraction
from eprjphys.solvers.thermal_specs import (
    BoardHeatSinkSpec,
    HeatSourceSpec,
    InterconnectConfig,
    PadContactGroups,
    ThermalMaterialProps,
    ThermalViaSpec,
    merge_interconnect_config,
)


def estimate_epad_via_wick_interconnect(
    board: BoardGeometry,
    pad_groups: PadContactGroups | None,
) -> InterconnectConfig | None:
    """Estimate uncapped via-in-pad wicking loss when thermal vias pierce an EPAD."""
    if (
        pad_groups is None
        or pad_groups.package_kind != "epad_leads"
        or pad_groups.epad_wkb_hex is None
        or pad_groups.epad_area_mm2 <= 0.0
        or not getattr(board, "vias", None)
    ):
        return None
    epad_geom = shapely.from_wkb(pad_groups.epad_wkb_hex)
    uncapped_bores = []
    for v in board.vias:
        if float(getattr(v, "drill_mm", 0.0) or 0.0) <= 0.0:
            continue
        if float(getattr(v, "fill_k_w_per_mk", 0.0) or 0.0) > 0.0:
            continue
        pt = shapely.Point(float(v.x_mm), float(v.y_mm))
        if epad_geom.covers(pt):
            uncapped_bores.append(pt.buffer(0.5 * float(v.drill_mm), quad_segs=24))
    if not uncapped_bores:
        return None
    drill_frac = (
        epad_geom.intersection(shapely.union_all(uncapped_bores)).area
        / pad_groups.epad_area_mm2
    )
    wick_frac = compute_epad_via_wick_fraction(drill_frac)
    return InterconnectConfig(via_wick_fraction=wick_frac) if wick_frac > 0.0 else None

_detect_epad_pad = detect_epad_pad
_polygon_cell_areas = polygon_cell_areas


def resolve_copper_fill_rasterizer() -> Callable[..., np.ndarray]:
    """Return the active copper-fill rasterizer, honoring legacy thermal_25d monkeypatches."""
    facade = sys.modules.get("eprjphys.solvers.thermal_25d")
    if facade is not None:
        patched = getattr(facade, "_rasterize_board_copper_fill", None)
        if patched is not None and patched is not rasterize_board_copper_fill:
            return patched
    return rasterize_board_copper_fill


def _lookup_package_template(
    *,
    package_family: str | None,
    footprint: str,
    pad_count: int | None,
    has_large_center_pad: bool,
) -> Any | None:
    """Resolve a JEDEC 2R package template from `eprjphys.core.thermal_packages`."""
    if package_family and package_family.strip():
        try:
            return get_package_template(package_family.strip())
        except KeyError:
            pass
    if footprint and footprint.strip():
        return match_package_template(
            footprint.strip(),
            pad_count=pad_count,
            has_large_center_pad=has_large_center_pad,
        )
    return None


def _infer_region_area_m2(region: Any, n_region_cells: int, cell_area_m2: float) -> float:
    """Infer package top body area in m^2 from region geometry or rasterized cell count."""
    if isinstance(region, tuple) and len(region) == 4:
        w_mm = float(region[2])
        h_mm = float(region[3])
        if w_mm > 0.0 and h_mm > 0.0:
            return (w_mm * h_mm) * 1.0e-6
    area_attr = getattr(region, "area", None)
    if area_attr is not None:
        area_mm2 = float(area_attr)
        if area_mm2 > 0.0:
            return area_mm2 * 1.0e-6
    return max(float(n_region_cells), 1.0) * cell_area_m2


def extract_stackup_layer_thermal_k(
    board: BoardGeometry,
    layer_names: Sequence[str],
    materials: ThermalMaterialProps,
) -> dict[str, tuple[float | None, float | None, float | None]]:
    """Compute per-copper-layer `(k_cu, k_diel_xy, k_diel_z)` from `board.stackup`.

    Multiple dielectric sub-layers between adjacent copper layers (or below a 1-layer
    MCPCB copper layer) are combined in parallel for in-plane `k_xy` and in series for
    through-plane `k_z`. Returns `None` entries when the stackup specifies no custom k.
    """
    ordered = board.ordered_stackup()
    if not ordered:
        return {}

    name_set = set(layer_names)
    cu_positions: list[tuple[str, int, Any]] = []
    for pos, layer in enumerate(ordered):
        if layer.kind == "copper" and layer.name in name_set:
            cu_positions.append((layer.name, pos, layer))

    if not cu_positions:
        return {}

    n_cu = len(cu_positions)

    def _combine_dielectrics(diels: Sequence[Any]) -> tuple[float | None, float | None]:
        if not diels:
            return (None, None)
        has_xy = any(
            d.thermal_k_xy_w_per_mk is not None and d.thermal_k_xy_w_per_mk > 0.0 for d in diels
        )
        has_z = any(
            d.thermal_k_z_w_per_mk is not None and d.thermal_k_z_w_per_mk > 0.0 for d in diels
        )
        if not has_xy and not has_z:
            return (None, None)
        total_t = sum(max(float(d.thickness_m), 1.0e-9) for d in diels)
        k_xy_eff: float | None = None
        k_z_eff: float | None = None
        if has_xy:
            k_xy_eff = (
                sum(
                    max(float(d.thickness_m), 1.0e-9)
                    * (
                        float(d.thermal_k_xy_w_per_mk)
                        if (d.thermal_k_xy_w_per_mk is not None and d.thermal_k_xy_w_per_mk > 0.0)
                        else materials.k_fr4_xy_w_per_mk
                    )
                    for d in diels
                )
                / total_t
            )
        if has_z:
            denom = sum(
                max(float(d.thickness_m), 1.0e-9)
                / (
                    float(d.thermal_k_z_w_per_mk)
                    if (d.thermal_k_z_w_per_mk is not None and d.thermal_k_z_w_per_mk > 0.0)
                    else materials.k_fr4_z_w_per_mk
                )
                for d in diels
            )
            k_z_eff = total_t / denom
        return (k_xy_eff, k_z_eff)

    gap_k_xy: list[float | None] = []
    gap_k_z: list[float | None] = []
    gap_t: list[float] = []

    if n_cu == 1:
        pos0 = cu_positions[0][1]
        diels = [d for d in ordered[pos0 + 1 :] if d.kind == "dielectric"]
        if not diels:
            diels = [d for d in ordered[:pos0] if d.kind == "dielectric"]
        kxy, kz = _combine_dielectrics(diels)
        gap_k_xy.append(kxy)
        gap_k_z.append(kz)
        gap_t.append(sum(max(float(d.thickness_m), 1.0e-9) for d in diels) or 1.0)
    else:
        for i in range(n_cu - 1):
            p0 = cu_positions[i][1]
            p1 = cu_positions[i + 1][1]
            diels = [d for d in ordered[p0 + 1 : p1] if d.kind == "dielectric"]
            kxy, kz = _combine_dielectrics(diels)
            gap_k_xy.append(kxy)
            gap_k_z.append(kz)
            gap_t.append(sum(max(float(d.thickness_m), 1.0e-9) for d in diels) or 1.0)

    out: dict[str, tuple[float | None, float | None, float | None]] = {}
    for i, (name, _pos, cu_layer) in enumerate(cu_positions):
        k_cu = (
            float(cu_layer.thermal_k_xy_w_per_mk)
            if (cu_layer.thermal_k_xy_w_per_mk is not None and cu_layer.thermal_k_xy_w_per_mk > 0.0)
            else None
        )
        if n_cu == 1:
            k_diel_xy = gap_k_xy[0]
            k_diel_z = gap_k_z[0]
        else:
            if i == 0:
                k_diel_xy = gap_k_xy[0]
                k_diel_z = gap_k_z[0]
            elif i == n_cu - 1:
                k_diel_xy = gap_k_xy[-1]
                k_diel_z = gap_k_z[-1]
            else:
                # Thickness-weighted average of upper and lower adjacent gaps for in-plane share.
                k_up = gap_k_xy[i - 1]
                k_dn = gap_k_xy[i]
                if k_up is None and k_dn is None:
                    k_diel_xy = None
                else:
                    ku = k_up if k_up is not None else materials.k_fr4_xy_w_per_mk
                    kd = k_dn if k_dn is not None else materials.k_fr4_xy_w_per_mk
                    k_diel_xy = (gap_t[i - 1] * ku + gap_t[i] * kd) / (gap_t[i - 1] + gap_t[i])
                k_diel_z = gap_k_z[i]
        out[name] = (k_cu, k_diel_xy, k_diel_z)
    return out


def extract_device_heat_sources_from_board(
    board: BoardGeometry,
    *,
    intent: PowerIntent | None = None,
    device_powers: Mapping[str, float] | None = None,
    default_pad_margin_mm: float = 0.5,
    default_body_size_mm: tuple[float, float] = (3.0, 3.0),
    component_area_refs: frozenset[str] = frozenset(),
    solids_by_refdes: Mapping[str, Sequence[Solid3D]] | None = None,
    board_surface: BoardSurface3D | None = None,
) -> list[HeatSourceSpec]:
    """Map component power dissipations (from `PowerIntent.devices` and/or `device_powers`)
    to board copper `HeatSourceSpec` regions using component pad bboxes or placements.

    Reads JEDEC 2-Resistor (2R) fields from `DevicePowerIntent` (`package_family`,
    `theta_jb_c_per_w`, `theta_jc_c_per_w`, `heatsink_rth_c_per_w`, `tj_max_c`), falls
    back to `eprjphys.core.thermal_packages.match_package_template` when a device has a
    recognizable `Component.footprint`, and auto-detects exposed thermal pads (EPAD) from
    `board.pads` for packages with `has_exposed_pad=True`.

    `device_powers` overrides `intent.devices` when both specify the same refdes.
    Devices not found on the board or with non-positive power are skipped cleanly.
    """
    copper_layers = board.copper_layers()
    if not copper_layers:
        return []
    layer_names = tuple(layer.name for layer in copper_layers)
    layer_set = set(layer_names)
    top_layer = layer_names[0]
    bot_layer = layer_names[-1]

    # Collect merged device specs: refdes -> (power_w, DevicePowerIntent | None).
    merged: dict[str, tuple[float, DevicePowerIntent | None]] = {}
    if intent is not None:
        for dev in intent.devices:
            if not isinstance(dev, DevicePowerIntent):
                continue
            selected = dev.selected_dissipation_w
            if selected is None or float(selected) <= 0.0:
                continue
            merged[dev.refdes] = (float(selected), dev)

    if device_powers:
        for ref, raw_p in device_powers.items():
            p_w = float(raw_p)
            if p_w < 0.0:
                raise ValueError(f"device_powers[{ref!r}] must be non-negative, got {p_w}.")
            if p_w == 0.0:
                merged.pop(str(ref), None)
                continue
            prev = merged.get(str(ref))
            merged[str(ref)] = (p_w, prev[1] if prev is not None else None)

    if not merged:
        return []

    comp_map = {c.refdes: c for c in board.components}
    pads_by_ref: dict[str, list[Any]] = {}
    for pad in board.pads:
        if pad.refdes and pad.is_conductive:
            pads_by_ref.setdefault(pad.refdes, []).append(pad)

    def _resolve_layer(refdes: str, explicit_layer: str | None) -> str:
        if explicit_layer and explicit_layer in layer_set:
            return explicit_layer
        comp = comp_map.get(refdes)
        if comp is not None and comp.layer:
            if comp.layer in layer_set:
                return comp.layer
            low = comp.layer.strip().lower()
            if "bot" in low:
                return bot_layer
            if "top" in low:
                return top_layer
        ref_pads = pads_by_ref.get(refdes, [])
        layer_counts: dict[str, int] = {}
        for pad in ref_pads:
            if pad.layer in layer_set:
                layer_counts[pad.layer] = layer_counts.get(pad.layer, 0) + 1
        if layer_counts:
            return max(layer_counts.items(), key=lambda item: (item[1], item[0]))[0]
        return top_layer

    sources: list[HeatSourceSpec] = []
    min_dim = max(float(default_pad_margin_mm), 0.25)
    def_w, def_h = float(default_body_size_mm[0]), float(default_body_size_mm[1])

    for refdes in sorted(merged):
        power_w, dev_intent = merged[refdes]
        comp = comp_map.get(refdes)
        ref_pads = pads_by_ref.get(refdes, [])
        if comp is None and not ref_pads:
            continue

        explicit_layer = dev_intent.layer if dev_intent is not None else None
        fp_size = dev_intent.footprint_size_mm if dev_intent is not None else None
        target_layer = _resolve_layer(refdes, explicit_layer)

        layer_pads = _contact_pads(ref_pads, target_layer, layer_names)
        epad_pad = _detect_epad_pad(layer_pads, comp)

        pkg_family = getattr(dev_intent, "package_family", None) if dev_intent is not None else None
        footprint_str = (comp.footprint_name or comp.footprint) if comp is not None else ""
        explicit_tpl = None
        if pkg_family and pkg_family.strip() and pkg_family.strip().lower() != "custom":
            try:
                explicit_tpl = get_package_template(pkg_family.strip())
            except KeyError:
                explicit_tpl = None

        spec_match = match_component_spec(component=comp) if comp is not None else None
        resolved = resolve_component_thermal_spec(
            footprint_str,
            pad_count=len(layer_pads) if layer_pads else None,
            spec_match=spec_match,
            component=comp,
            has_large_center_pad=epad_pad is not None,
        )
        template = (
            explicit_tpl
            if explicit_tpl is not None
            else (
                resolved.template
                if resolved is not None
                else _lookup_package_template(
                    package_family=pkg_family,
                    footprint=footprint_str,
                    pad_count=len(layer_pads) if layer_pads else None,
                    has_large_center_pad=epad_pad is not None,
                )
            )
        )

        theta_jb = getattr(dev_intent, "theta_jb_c_per_w", None) if dev_intent is not None else None
        theta_jc = getattr(dev_intent, "theta_jc_c_per_w", None) if dev_intent is not None else None
        heatsink_rth = (
            getattr(dev_intent, "heatsink_rth_c_per_w", None) if dev_intent is not None else None
        )
        heatsink_fin_density = (
            getattr(dev_intent, "heatsink_fin_density_per_cm", None)
            if dev_intent is not None
            else None
        )
        heatsink_k = (
            getattr(dev_intent, "heatsink_conductivity_w_per_mk", None)
            if dev_intent is not None
            else None
        )
        heatsink_fin_height = (
            getattr(dev_intent, "heatsink_fin_height_mm", None)
            if dev_intent is not None
            else None
        )
        tj_max = getattr(dev_intent, "tj_max_c", None) if dev_intent is not None else None
        theta_ja = getattr(dev_intent, "theta_ja_c_per_w", None) if dev_intent is not None else None
        is_pad_flux = (
            dev_intent is not None and getattr(dev_intent, "thermal_source", None) == "pad_flux"
        )
        is_passive_body = resolved is not None and (
            resolved.thermal_model_status == "passive_body_model" or resolved.temp_type == "body"
        )
        body_area_mm2: float | None = None

        if is_pad_flux:
            # Explicit pad-heat-only mode: inject directly into solder contacts with no 2R/Tj.
            theta_jb = None
            theta_jc = None
            theta_ja = None
            heatsink_rth = None
            tj_max = None
        elif (
            resolved is not None and resolved.thermal_model_status == "theta_ja_only_no_2r"
            and (theta_jb is None or theta_jc is None)
        ):
            # Preserve the published limit as metadata even though there is
            # no junction to evaluate against that limit.
            theta_jb = theta_jc = heatsink_rth = None
            if tj_max is None:
                tj_max = resolved.tj_max_c
            if theta_ja is None:
                theta_ja = resolved.theta_ja_c_per_w
        elif is_passive_body:
            # V3: passives/connectors NEVER fabricate 2R or tj_max from templates.
            if theta_ja is None and resolved is not None and resolved.theta_ja_c_per_w is not None:
                theta_ja = float(resolved.theta_ja_c_per_w)
            tj_max = None
        elif explicit_tpl is not None:
            same_resolved = (
                resolved is not None
                and resolved.package_family == explicit_tpl.package_family
                and not resolved.pad_heat_only
            )
            if theta_jb is None:
                theta_jb = (
                    float(resolved.theta_jb_c_per_w)
                    if (same_resolved and resolved.theta_jb_c_per_w is not None)
                    else float(explicit_tpl.theta_jb_c_per_w)
                )
            if theta_jc is None:
                theta_jc = (
                    float(resolved.theta_jc_top_c_per_w)
                    if (same_resolved and resolved.theta_jc_top_c_per_w is not None)
                    else float(explicit_tpl.theta_jc_top_c_per_w)
                )
            if tj_max is None:
                if resolved is not None and resolved.tj_max_c is not None:
                    tj_max = float(resolved.tj_max_c)
                elif resolved is None or resolved.temp_limit_status != "passive_rating_verified":
                    tj_max = float(explicit_tpl.default_tj_max_c)
            if theta_ja is None and resolved is not None and resolved.theta_ja_c_per_w is not None:
                theta_ja = float(resolved.theta_ja_c_per_w)
        elif resolved is not None:
            # Honor V1 (theta_ja_only_no_2r -> pad_heat_only, no fabricated 2R),
            # V3 (passives -> no 2R, no tj_max), and V6 (operating_max_c != abs_max_c).
            if theta_jb is None and resolved.theta_jb_c_per_w is not None:
                theta_jb = float(resolved.theta_jb_c_per_w)
            if theta_jc is None and resolved.theta_jc_top_c_per_w is not None:
                theta_jc = float(resolved.theta_jc_top_c_per_w)
            if tj_max is None and resolved.tj_max_c is not None:
                tj_max = float(resolved.tj_max_c)
            if theta_ja is None and resolved.theta_ja_c_per_w is not None:
                theta_ja = float(resolved.theta_ja_c_per_w)
        elif template is not None:
            if theta_jb is None:
                theta_jb = float(template.theta_jb_c_per_w)
            if theta_jc is None:
                theta_jc = float(template.theta_jc_top_c_per_w)
            if tj_max is None:
                tj_max = float(template.default_tj_max_c)

        # V6: never allow an explicit DevicePowerIntent.tj_max_c to raise a manufacturer limit.
        if tj_max is not None and resolved is not None and not is_pad_flux and not is_passive_body:
            mfg_limits = [
                float(v)
                for v in (resolved.operating_max_c, resolved.abs_max_c)
                if v is not None
            ]
            if (
                resolved.tj_max_c is not None
                and resolved.temp_limit_status != "template_default_estimate"
            ):
                mfg_limits.append(float(resolved.tj_max_c))
            if mfg_limits:
                tj_max = min(float(tj_max), *mfg_limits)

        ref_3d_solids = solids_by_refdes.get(refdes) if solids_by_refdes else None
        if ref_3d_solids:
            measured_ext_mm2 = sum(
                solid_exterior_area_mm2(s, board_surface) for s in ref_3d_solids
            )
            if measured_ext_mm2 > 0.0:
                body_area_mm2 = float(measured_ext_mm2)
        if body_area_mm2 is None and template is not None:
            bl_mm, bw_mm = float(template.body_size_mm[0]), float(template.body_size_mm[1])
            h_pkg_mm = min(1.5, 0.35 * math.sqrt(max(bl_mm * bw_mm, 1.0)))
            body_area_mm2 = float(bl_mm * bw_mm + 2.0 * (bl_mm + bw_mm) * h_pkg_mm)

        block = refdes in component_area_refs
        block_contact = None
        footprint_pads = [
            p for p in layer_pads if not _is_mechanical_only_pad(p) and not p.is_footprint_via
        ] if block else ref_pads
        if fp_size is not None and fp_size[0] > 0.0 and fp_size[1] > 0.0:
            if comp is not None:
                cx, cy = float(comp.x_mm), float(comp.y_mm)
            else:
                cx = float(np.mean([p.x_mm for p in ref_pads]))
                cy = float(np.mean([p.y_mm for p in ref_pads]))
            region: tuple[float, float, float, float] = (
                cx,
                cy,
                float(fp_size[0]),
                float(fp_size[1]),
            )
            if body_area_mm2 is None:
                body_area_mm2 = float(fp_size[0]) * float(fp_size[1])
        elif footprint_pads:
            pad_xs: list[float] = []
            pad_ys: list[float] = []
            for p in footprint_pads:
                c_polys = getattr(p, "copper_polygons", ()) or ()
                used_poly = False
                for cp in c_polys:
                    if cp.exterior_mm:
                        for px, py in cp.exterior_mm:
                            pad_xs.append(float(px))
                            pad_ys.append(float(py))
                        used_poly = True
                if not used_poly:
                    hw = 0.5 * max(float(p.width_mm), 0.0)
                    hh = 0.5 * max(float(p.height_mm), 0.0)
                    pad_xs.extend((p.x_mm - hw, p.x_mm + hw, p.x_mm + hw, p.x_mm - hw))
                    pad_ys.extend((p.y_mm - hh, p.y_mm - hh, p.y_mm + hh, p.y_mm + hh))
            minx, maxx = min(pad_xs), max(pad_xs)
            miny, maxy = min(pad_ys), max(pad_ys)
            if block and comp is not None and abs(comp.angle_deg % 90) > 1.e-8:
                # Project the actual face lands into the placement frame.
                # A board-axis envelope spreads a diagonal package over its
                # empty corners and can nearly double the footprint area.
                angle = math.radians(comp.angle_deg)
                cos_a, sin_a = math.cos(angle), math.sin(angle)
                axes = np.array([[cos_a, -sin_a], [sin_a, cos_a]])
                local = np.column_stack((pad_xs, pad_ys)) @ axes
                left, bottom = local.min(axis=0)
                right, top = local.max(axis=0)
                box_points = np.array([
                    [left, bottom], [right, bottom], [right, top], [left, top]
                ])
                block_contact = Polygon(box_points @ axes.T)
                minx, miny, maxx, maxy = block_contact.bounds
            if not block and template is not None:
                b0, b1 = float(template.body_size_mm[0]), float(template.body_size_mm[1])
                b_long, b_short = max(b0, b1), min(b0, b1)
                p_cx = [float(p.x_mm) for p in ref_pads]
                p_cy = [float(p.y_mm) for p in ref_pads]
                if (max(p_cx) - min(p_cx)) >= (max(p_cy) - min(p_cy)):
                    bw, bh = b_long, b_short
                else:
                    bw, bh = b_short, b_long
                bcx = float(comp.x_mm) if comp is not None else 0.5 * (minx + maxx)
                bcy = float(comp.y_mm) if comp is not None else 0.5 * (miny + maxy)
                if abs(bcx - 0.5 * (minx + maxx)) <= max(bw, maxx - minx) and abs(
                    bcy - 0.5 * (miny + maxy)
                ) <= max(bh, maxy - miny):
                    minx = min(minx, bcx - 0.5 * bw)
                    maxx = max(maxx, bcx + 0.5 * bw)
                    miny = min(miny, bcy - 0.5 * bh)
                    maxy = max(maxy, bcy + 0.5 * bh)
            cx = 0.5 * (minx + maxx)
            cy = 0.5 * (miny + maxy)
            w_mm = max(maxx - minx, min_dim)
            h_mm = max(maxy - miny, min_dim)
            region = (cx, cy, w_mm, h_mm)
        elif template is not None:
            assert comp is not None
            bw, bh = float(template.body_size_mm[0]), float(template.body_size_mm[1])
            region = (float(comp.x_mm), float(comp.y_mm), bw, bh)
        else:
            assert comp is not None
            region = (float(comp.x_mm), float(comp.y_mm), def_w, def_h)

        epad_region: tuple[float, float, float, float] | None = None
        if epad_pad is not None and template is not None and template.has_exposed_pad:
            epad_w = max(float(epad_pad.width_mm), 0.1)
            epad_h = max(float(epad_pad.height_mm), 0.1)
            epad_region = (float(epad_pad.x_mm), float(epad_pad.y_mm), epad_w, epad_h)

        if block:
            # A prescribed board heat block has no junction or top path,
            # even when the package name happens to match a 2R template.
            theta_jb = theta_jc = theta_ja = heatsink_rth = epad_region = None
            contact_wkb = block_contact.wkb_hex if block_contact is not None else None
            pad_groups = None
            theta_jc_bot = psi_jt = psi_jb = None
            interconnect_cfg = None
        else:
            contact_wkb = _pad_contact_wkb_hex(layer_pads, epad_pad)
            pad_groups = extract_typed_pad_contacts(
                layer_pads,
                epad_pad,
                footprint=footprint_str,
                package_family=template.package_family if template is not None else pkg_family,
            )
            # Only flow verified multi-node thermal metadata when junction model is enabled (V1/V3).
            if theta_jb is not None and not is_pad_flux and not is_passive_body:
                resolved_ok = resolved is not None and not resolved.pad_heat_only
                dev_rjc_bot = getattr(dev_intent, "theta_jc_bottom_c_per_w", None) if dev_intent is not None else None
                dev_psi_jt = getattr(dev_intent, "psi_jt_c_per_w", None) if dev_intent is not None else None
                dev_psi_jb = getattr(dev_intent, "psi_jb_c_per_w", None) if dev_intent is not None else None
                theta_jc_bot = (
                    dev_rjc_bot
                    if dev_rjc_bot is not None
                    else (resolved.theta_jc_bottom_c_per_w if resolved_ok else None)
                )
                psi_jt = (
                    dev_psi_jt
                    if dev_psi_jt is not None
                    else (resolved.psi_jt_c_per_w if resolved_ok else None)
                )
                psi_jb = (
                    dev_psi_jb
                    if dev_psi_jb is not None
                    else (resolved.psi_jb_c_per_w if resolved_ok else None)
                )
                base_ic = estimate_epad_via_wick_interconnect(board, pad_groups)
                dev_ic = getattr(dev_intent, "interconnect", None) if dev_intent is not None else None
                interconnect_cfg = merge_interconnect_config(base_ic, dev_ic)
            else:
                theta_jc_bot = psi_jt = psi_jb = None
                interconnect_cfg = None
        dev_ic_mode = getattr(dev_intent, "interconnect_mode", None) if dev_intent is not None else None
        sources.append(
            HeatSourceSpec(
                name=refdes,
                layer=target_layer,
                region=region,
                power_w=power_w,
                theta_jb_c_per_w=float(theta_jb) if theta_jb is not None else None,
                theta_jc_c_per_w=float(theta_jc) if theta_jc is not None else None,
                heatsink_rth_c_per_w=float(heatsink_rth) if heatsink_rth is not None else None,
                heatsink_fin_density_per_cm=(
                    float(heatsink_fin_density) if heatsink_fin_density is not None else None
                ),
                heatsink_conductivity_w_per_mk=(
                    float(heatsink_k) if heatsink_k is not None else None
                ),
                heatsink_fin_height_mm=(
                    float(heatsink_fin_height) if heatsink_fin_height is not None else None
                ),
                tj_max_c=float(tj_max) if tj_max is not None else None,
                body_area_mm2=body_area_mm2,
                epad_region=epad_region,
                theta_ja_c_per_w=float(theta_ja) if theta_ja is not None else None,
                jesd51_footprint_coupling=bool(
                    theta_jb is not None
                    and (
                        dev_ic_mode == "legacy_2r"
                        or pad_groups is None
                        or pad_groups.package_kind == "generic"
                    )
                ),
                contact_wkb_hex=contact_wkb,
                uniform_component_area=block,
                theta_jc_bottom_c_per_w=float(theta_jc_bot) if theta_jc_bot is not None else None,
                psi_jt_c_per_w=float(psi_jt) if psi_jt is not None else None,
                psi_jb_c_per_w=float(psi_jb) if psi_jb is not None else None,
                pad_groups=pad_groups,
                interconnect=interconnect_cfg,
                package_family=template.package_family if template is not None else pkg_family,
            )
        )

    return sources


_USB_REF_RE = re.compile(r"^USB\d*$", re.I)
_USB_FP_RE = re.compile(r"USB|TYPE[-_]?C|AM180", re.I)
_CONN_REF_RE = re.compile(r"^(?:J|CN|CON|P|H|JP|SWD|XT|DC|PWR|TB)\d+$", re.I)
_CONN_FP_RE = re.compile(
    r"IDC|HEADER|PINHEADER|CONN|JST|MOLEX|TERMINAL|BARREL|JACK|RJ45|HDMI|SMA|XT30|XT60",
    re.I,
)
_MTG_REF_RE = re.compile(r"^(?:MH|MTG|M)\d+$", re.I)
_MTG_FP_RE = re.compile(r"MOUNTINGHOLE|STANDOFF|MTG", re.I)
_NON_SINK_REF_RE = re.compile(
    r"^(?:U|IC|VR|REG|LDO|Q|MOS|D|LED|R|C|L|FB|F|TP|FID|X|Y|SW|KEY)\d*", re.I
)


def compute_board_thermal_copper_fill(
    board: BoardGeometry,
    layer_names: tuple[str, ...],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    solved_copper: Mapping[str, DcIr25DResult] | None = None,
) -> np.ndarray:
    """Fraction of each thermal cell covered by the union of physical copper."""
    return resolve_copper_fill_rasterizer()(
        board, layer_names, x_coords_mm, y_coords_mm, dx_mm, dy_mm, solved_copper
    )


def board_thermal_domain(board: BoardGeometry) -> BaseGeometry | None:
    """Laminate in board coordinates, shared by flux and boundary integration."""
    domain = None
    if board.outline and len(board.outline.exterior_mm) >= 3:
        holes = [h for h in board.outline.cutouts_mm if len(h) >= 3]
        cand = Polygon(board.outline.exterior_mm, holes=holes)
        if not cand.is_valid:
            cand = extract_polygonal(cand)
        if not cand.is_empty and cand.area > 1.0e-6:
            domain = cand
    if domain is None:
        bbox = board.bounding_box_mm()
        if bbox is None or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
            return None
        domain = shapely.box(*bbox)
    # A mounting hole may live in a footprint instead of the outline.
    # Difference with the union also handles drills already in cutouts.
    holes = []
    for pad in board.pads:
        if pad.plated or pad.is_conductive or pad.is_placeholder:
            continue
        if len(pad.drill_outline_mm) >= 3:
            holes.append(extract_polygonal(Polygon(pad.drill_outline_mm)))
        elif pad.drill_mm and pad.drill_mm > 0:
            holes.append(shapely.Point(pad.x_mm, pad.y_mm).buffer(pad.drill_mm / 2))
    return domain.difference(shapely.union_all(holes)) if holes else domain


def compute_board_outline_and_edge(
    board: BoardGeometry,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Return `(board_area_fraction, edge_perimeter_m)` on `(ny, nx)` from `board.outline`."""
    ny, nx = len(y_coords_mm), len(x_coords_mm)
    poly = board_thermal_domain(board)
    edge_mm = np.zeros((ny, nx), dtype=np.float64)

    if poly is None:
        a_board = np.ones((ny, nx), dtype=np.float64)
        edge_mm[:, 0] += dy_mm
        edge_mm[:, -1] += dy_mm
        edge_mm[0, :] += dx_mm
        edge_mm[-1, :] += dx_mm
    else:
        # Sub-pitch slots and sloping edges must conserve integrated top
        # and bottom cooling area as the mesh pitch or origin changes.
        a_board = _polygon_cell_areas(
            poly, x_coords_mm, y_coords_mm, dx_mm, dy_mm, perimeter_mm=edge_mm
        )
        a_board[a_board < 1e-12] = 0.0
        a_board[a_board > 1.0 - 1e-12] = 1.0
        if float(a_board.sum()) <= 0.0:
            raise ValueError("Thermal mesh does not overlap the board outline.")
        edge_mm[a_board == 0] = 0.0
    return a_board, 1.e-3 * edge_mm


def extract_board_thermal_vias(board: BoardGeometry) -> list[ThermalViaSpec]:
    """Extract all board vias + soldered through-hole component barrels as `ThermalViaSpec`s."""
    cu_layers = board.copper_layers()
    if len(cu_layers) < 2:
        return []
    top_name = cu_layers[0].name
    bot_name = cu_layers[-1].name
    layer_set = {layer.name for layer in cu_layers}

    out: list[ThermalViaSpec] = []
    tol = 0.05
    buckets: dict[tuple[int, int], list[tuple[float, float]]] = {}

    def _bucket(x: float, y: float) -> tuple[int, int]:
        return math.floor(x / tol), math.floor(y / tol)

    # Some board adapters emit a via for every through-hole footprint
    # entity. Only a terminal drilled for a soldered lead gets the default
    # solder fill. Library vias keep their actual fill and copper barrel.
    pad_drills = {
        (pad.x_mm, pad.y_mm): pad
        for pad in board.pads
        if pad.is_conductive and pad.plated and pad.drill_mm > 0
    }
    for v in board.vias:
        if not math.isfinite(v.drill_mm) or v.drill_mm <= 0.0:
            continue
        if v.start_layer not in layer_set or v.end_layer not in layer_set:
            continue
        pad = pad_drills.get((v.x_mm, v.y_mm)) if v.is_tht_pad else None
        soldered = v.is_tht_pad and not (pad is not None and pad.is_footprint_via)
        fill_k = float(v.fill_k_w_per_mk) or (55.0 if soldered else 0.0)
        out.append(
            ThermalViaSpec(
                x_mm=float(v.x_mm),
                y_mm=float(v.y_mm),
                drill_mm=float(v.drill_mm),
                start_layer=v.start_layer,
                end_layer=v.end_layer,
                plating_m=float(v.plating_m),
                fill_k_w_per_mk=fill_k,
                drill_outline_mm=pad.drill_outline_mm if pad is not None else (),
                count=1,
            )
        )
        buckets.setdefault(_bucket(v.x_mm, v.y_mm), []).append((v.x_mm, v.y_mm))

    for pad in board.pads:
        if not pad.is_conductive or pad.drill_mm <= 0.0 or not pad.plated:
            continue
        bi, bj = _bucket(pad.x_mm, pad.y_mm)
        if any(
            abs(pad.x_mm - vx) < tol and abs(pad.y_mm - vy) < tol
            for u in (bi - 1, bi, bi + 1)
            for w in (bj - 1, bj, bj + 1)
            for vx, vy in buckets.get((u, w), ())
        ):
            continue
        out.append(
            ThermalViaSpec(
                x_mm=float(pad.x_mm),
                y_mm=float(pad.y_mm),
                drill_mm=float(pad.drill_mm),
                start_layer=top_name,
                end_layer=bot_name,
                plating_m=20.0e-6,
                fill_k_w_per_mk=55.0 if pad.refdes and not pad.is_footprint_via else 0.0,
                drill_outline_mm=pad.drill_outline_mm,
                count=1,
            )
        )
        buckets.setdefault((bi, bj), []).append((pad.x_mm, pad.y_mm))
    return out


def extract_board_end_heat_sinks(board: BoardGeometry) -> list[BoardHeatSinkSpec]:
    """Extract Robin thermal conductances to ambient/host for external connectors, headers, and mounts."""
    cu_layers = board.copper_layers()
    if not cu_layers:
        return []
    layer_set = {layer.name for layer in cu_layers}
    multilayer_tokens = frozenset({"multi-layer", "multilayer", "multi", "all", "through", "tht"})
    comp_map = {c.refdes: c for c in board.components if c.refdes}
    pads_by_ref: dict[str, list[Any]] = {}
    free_mount_pads: list[Any] = []
    for pad in board.pads:
        if pad.is_placeholder:
            continue
        if pad.refdes:
            pads_by_ref.setdefault(pad.refdes, []).append(pad)
        elif pad.drill_mm >= 2.0:
            free_mount_pads.append(pad)

    sinks: list[BoardHeatSinkSpec] = []
    for ref, pads in sorted(pads_by_ref.items()):
        comp = comp_map.get(ref)
        if comp is not None and comp.dnp:
            continue
        fp = ((comp.footprint_name or comp.footprint) if comp is not None else "").strip()
        val = (comp.value if comp is not None else "").strip()
        meta = f"{fp} {val}"

        is_mtg = bool(_MTG_REF_RE.match(ref) or _MTG_FP_RE.search(meta))
        is_usb = not is_mtg and bool(
            _USB_REF_RE.match(ref)
            or (_USB_FP_RE.search(meta) and not _NON_SINK_REF_RE.match(ref))
        )
        is_conn = (
            not is_mtg
            and not is_usb
            and not _NON_SINK_REF_RE.match(ref)
            and bool(_CONN_REF_RE.match(ref) or _CONN_FP_RE.search(meta))
        )
        if not (is_mtg or is_usb or is_conn):
            continue

        if is_usb:
            shield_pads: list[Any] = []
            pwr_pads: list[Any] = []
            sig_pads: list[Any] = []
            for pad in pads:
                if not pad.is_conductive:
                    continue
                area = max(float(pad.width_mm), 0.2) * max(float(pad.height_mm), 0.2)
                is_ml = pad.layer not in layer_set and (
                    pad.drill_mm > 0.0 or pad.layer.strip().lower() in multilayer_tokens
                )
                pin_u = str(pad.pin or "").strip().upper()
                if is_ml or (
                    area >= 3.0
                    and pin_u in {"S", "SH", "SHIELD", "SHELL", "0", "5", "6", "MH1", "MH2", "G"}
                ):
                    shield_pads.append((pad, is_ml))
                else:
                    net_info = board.nets.get(pad.net)
                    net_u = (pad.net or "").upper()
                    if (
                        (net_info is not None and (net_info.is_ground or net_info.is_power))
                        or "GND" in net_u
                        or "VBUS" in net_u
                        or "5V" in net_u
                    ):
                        pwr_pads.append((pad, is_ml))
                    else:
                        sig_pads.append((pad, is_ml))

            for group, g_each, g_cap in (
                (shield_pads, 0.026, 0.065),
                (pwr_pads, 0.0065, 0.022),
                (sig_pads, 0.0025, 0.015),
            ):
                if not group:
                    continue
                g_pad = min(g_each, g_cap / float(len(group)))
                for pad, is_ml in group:
                    sinks.append(
                        BoardHeatSinkSpec(
                            name=f"{ref}.{pad.pin}",
                            region=(
                                float(pad.x_mm),
                                float(pad.y_mm),
                                max(float(pad.width_mm), 0.5),
                                max(float(pad.height_mm), 0.5),
                            ),
                            conductance_w_per_k=g_pad,
                            layer=None
                            if is_ml
                            else (pad.layer if pad.layer in layer_set else cu_layers[0].name),
                        )
                    )
        elif is_mtg:
            for pad in pads:
                g_pad = 0.018 if (pad.plated and pad.drill_mm >= 1.8) else 0.004
                w_m = max(float(pad.width_mm), float(pad.drill_mm), 1.0)
                h_m = max(float(pad.height_mm), float(pad.drill_mm), 1.0)
                is_ml = pad.layer not in layer_set
                sinks.append(
                    BoardHeatSinkSpec(
                        name=f"{ref}.{pad.pin}",
                        region=(float(pad.x_mm), float(pad.y_mm), w_m, h_m),
                        conductance_w_per_k=g_pad,
                        layer=None if is_ml else pad.layer,
                    )
                )
        else:
            raw_items: list[tuple[Any, bool, float]] = []
            has_heavy = False
            for pad in pads:
                if not pad.is_conductive:
                    continue
                area = max(float(pad.width_mm), 0.2) * max(float(pad.height_mm), 0.2)
                is_ml = pad.layer not in layer_set and (
                    pad.drill_mm > 0.0 or pad.layer.strip().lower() in multilayer_tokens
                )
                if pad.drill_mm >= 1.5 or area >= 6.0:
                    g_raw = 0.010
                    has_heavy = True
                elif pad.drill_mm >= 0.7 or area >= 2.0:
                    g_raw = 0.0025
                else:
                    g_raw = 0.0012
                raw_items.append((pad, is_ml, g_raw))
            if not raw_items:
                continue
            tot_raw = sum(item[2] for item in raw_items)
            cap = 0.100 if has_heavy else 0.060
            scale = min(1.0, cap / tot_raw) if tot_raw > 0.0 else 1.0
            for pad, is_ml, g_raw in raw_items:
                sinks.append(
                    BoardHeatSinkSpec(
                        name=f"{ref}.{pad.pin}",
                        region=(
                            float(pad.x_mm),
                            float(pad.y_mm),
                            max(float(pad.width_mm), 0.5),
                            max(float(pad.height_mm), 0.5),
                        ),
                        conductance_w_per_k=g_raw * scale,
                        layer=None
                        if is_ml
                        else (pad.layer if pad.layer in layer_set else cu_layers[0].name),
                    )
                )

    for idx, pad in enumerate(free_mount_pads):
        g_pad = 0.018 if pad.plated else 0.004
        w_m = max(float(pad.width_mm), float(pad.drill_mm), 1.0)
        h_m = max(float(pad.height_mm), float(pad.drill_mm), 1.0)
        sinks.append(
            BoardHeatSinkSpec(
                name=f"MH_FREE_{idx + 1}",
                region=(float(pad.x_mm), float(pad.y_mm), w_m, h_m),
                conductance_w_per_k=g_pad,
                layer=None,
            )
        )
    return sinks
