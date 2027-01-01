"""Read-only IPC-2581 (`.xml`, `.cvg`) board adapter into canonical `BoardGeometry`.

IPC-2581 coordinates are already right-handed Y-up; this adapter converts all
dimensions to millimeters and stackup thicknesses to SI meters.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING

from eprjphys.adapters.base import DrcReport
from eprjphys.adapters.copper_contours import _classify_net
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.net_classification import summarize_unassigned_copper
from eprjphys.core.stackup_presets import infer_substrate_thermal_k
from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.formats.ipc2581 import (
    Ipc2581Document,
    parse_ipc2581,
)

if TYPE_CHECKING:
    from eprjphys.patching.models import AdditivePatch

DEFAULT_COPPER_THICKNESS_M: float = oz_to_m(1.0)
DEFAULT_BOARD_THICKNESS_MM: float = 1.6
DEFAULT_DIELECTRIC_EPS_R: float = 4.5
DEFAULT_DIELECTRIC_MATERIAL: str = "FR4"
_MIN_DIELECTRIC_MM: float = 0.05

_COPPER_FUNCTIONS: frozenset[str] = frozenset(
    {"CONDUCTOR", "SIGNAL", "PLANE", "MIXED", "CONDFILM", "COND_FILM"}
)
_DIELECTRIC_FUNCTIONS: frozenset[str] = frozenset(
    {"DIELCORE", "DIELPREG", "DIELADHV", "DIELBASE", "DIELECTRIC"}
)
_MASK_FUNCTIONS: frozenset[str] = frozenset({"SOLDERMASK", "SOLDER_MASK"})
_SILK_FUNCTIONS: frozenset[str] = frozenset({"SILKSCREEN", "SILK_SCREEN", "LEGEND"})


def _ipc_layer_kind(func: str) -> str | None:
    f = func.upper()
    if f in _COPPER_FUNCTIONS:
        return "copper"
    if f in _DIELECTRIC_FUNCTIONS:
        return "dielectric"
    if f in _MASK_FUNCTIONS:
        return "solder_mask"
    if f in _SILK_FUNCTIONS:
        return "silkscreen"
    return None


def _build_stackup(
    doc: Ipc2581Document,
    warnings: list[str],
) -> tuple[list[StackupLayer], dict[int, str], list[str]]:
    stackup: list[StackupLayer] = []
    layer_id_to_name: dict[int, str] = {}
    copper_names: list[str] = []
    missing_diel_thickness = False
    missing_cu_thickness = False

    entries = list(doc.stackup)
    if entries and all(e.sequence is not None for e in entries):
        entries.sort(key=lambda e: int(e.sequence or 0))

    if entries:
        next_cu_id = 1
        for idx, entry in enumerate(entries):
            ldef = doc.layers.get(entry.name)
            kind = _ipc_layer_kind(ldef.function) if ldef is not None else None
            if kind is None:
                low = entry.name.lower()
                if any(k in low for k in ("diel", "core", "prepreg", "fr4", "sub")):
                    kind = "dielectric"
                elif "mask" in low:
                    kind = "solder_mask"
                elif "silk" in low or "legend" in low:
                    kind = "silkscreen"
                else:
                    kind = "copper"

            assumed: list[str] = []
            if kind == "copper":
                if entry.thickness_mm is not None and entry.thickness_mm > 0:
                    thick_m = mm_to_m(entry.thickness_mm)
                else:
                    thick_m = DEFAULT_COPPER_THICKNESS_M
                    assumed.append("thickness")
                    missing_cu_thickness = True
                cu_id = next_cu_id
                next_cu_id += 1
                layer_id_to_name[cu_id] = entry.name
                copper_names.append(entry.name)
                stackup.append(
                    StackupLayer(
                        name=entry.name,
                        index=idx,
                        kind="copper",
                        thickness_m=thick_m,
                        material=entry.material or "copper",
                        layer_id=cu_id,
                        assumed=tuple(assumed),
                    )
                )
            elif kind == "dielectric":
                if entry.thickness_mm is not None and entry.thickness_mm > 0:
                    thick_m = mm_to_m(max(entry.thickness_mm, _MIN_DIELECTRIC_MM))
                else:
                    thick_m = mm_to_m(0.2)
                    assumed.append("thickness")
                    missing_diel_thickness = True
                mat = entry.material or DEFAULT_DIELECTRIC_MATERIAL
                er = entry.permittivity if entry.permittivity is not None else DEFAULT_DIELECTRIC_EPS_R
                if entry.permittivity is None:
                    assumed.append("permittivity")
                k_xy, k_z = infer_substrate_thermal_k(mat)
                stackup.append(
                    StackupLayer(
                        name=entry.name,
                        index=idx,
                        kind="dielectric",
                        thickness_m=thick_m,
                        material=mat,
                        permittivity=er,
                        thermal_k_xy_w_per_mk=k_xy,
                        thermal_k_z_w_per_mk=k_z,
                        loss_tangent=entry.loss_tangent,
                        assumed=tuple(assumed),
                    )
                )
            else:
                thick_m = mm_to_m(entry.thickness_mm) if entry.thickness_mm else mm_to_m(0.02)
                stackup.append(
                    StackupLayer(
                        name=entry.name,
                        index=idx,
                        kind=kind,
                        thickness_m=thick_m,
                        material=entry.material or kind,
                    )
                )

    # Fallback: build default stackup from Layer definitions or observed feature layers
    if not copper_names:
        inferred_cu = [
            ldef.name
            for ldef in doc.layers.values()
            if _ipc_layer_kind(ldef.function) == "copper"
        ]
        if not inferred_cu:
            seen: list[str] = []
            for item_layer in (
                *(t.layer for t in doc.traces),
                *(p.layer for p in doc.polygons),
                *(p.layer for p in doc.pads),
            ):
                if item_layer and item_layer not in seen:
                    seen.append(item_layer)
            inferred_cu = seen or ["TOP", "BOTTOM"]

        warnings.append(
            f"IPC-2581 stackup missing; synthesized default {DEFAULT_BOARD_THICKNESS_MM:.2f} mm "
            f"FR4 stackup for {len(inferred_cu)} copper layer(s)."
        )
        n_diel = max(len(inferred_cu) - 1, 1)
        diel_mm = max(
            (DEFAULT_BOARD_THICKNESS_MM - len(inferred_cu) * (DEFAULT_COPPER_THICKNESS_M * 1000.0))
            / n_diel,
            _MIN_DIELECTRIC_MM,
        )
        k_xy, k_z = infer_substrate_thermal_k(DEFAULT_DIELECTRIC_MATERIAL)
        idx = 0
        for cu_num, cname in enumerate(inferred_cu, start=1):
            layer_id_to_name[cu_num] = cname
            copper_names.append(cname)
            stackup.append(
                StackupLayer(
                    name=cname,
                    index=idx,
                    kind="copper",
                    thickness_m=DEFAULT_COPPER_THICKNESS_M,
                    material="copper",
                    layer_id=cu_num,
                    assumed=("thickness",),
                )
            )
            idx += 1
            if cu_num < len(inferred_cu):
                stackup.append(
                    StackupLayer(
                        name=f"Dielectric_{cu_num}",
                        index=idx,
                        kind="dielectric",
                        thickness_m=mm_to_m(diel_mm),
                        material=DEFAULT_DIELECTRIC_MATERIAL,
                        permittivity=DEFAULT_DIELECTRIC_EPS_R,
                        thermal_k_xy_w_per_mk=k_xy,
                        thermal_k_z_w_per_mk=k_z,
                        assumed=("thickness", "permittivity"),
                    )
                )
                idx += 1

    # Ensure dielectric exists between adjacent copper layers
    if copper_names and not any(s.kind == "dielectric" for s in stackup) and len(copper_names) >= 2:
        missing_diel_thickness = True
        k_xy, k_z = infer_substrate_thermal_k(DEFAULT_DIELECTRIC_MATERIAL)
        rebuilt: list[StackupLayer] = []
        diel_mm = max(
            (DEFAULT_BOARD_THICKNESS_MM - len(copper_names) * 0.035) / max(len(copper_names) - 1, 1),
            _MIN_DIELECTRIC_MM,
        )
        idx = 0
        cu_seen = 0
        for layer in stackup:
            rebuilt.append(
                StackupLayer(
                    name=layer.name,
                    index=idx,
                    kind=layer.kind,
                    thickness_m=layer.thickness_m,
                    material=layer.material,
                    layer_id=layer.layer_id,
                    permittivity=layer.permittivity,
                    thermal_k_xy_w_per_mk=layer.thermal_k_xy_w_per_mk,
                    thermal_k_z_w_per_mk=layer.thermal_k_z_w_per_mk,
                    loss_tangent=layer.loss_tangent,
                    assumed=layer.assumed,
                )
            )
            idx += 1
            if layer.kind == "copper":
                cu_seen += 1
                if cu_seen < len(copper_names):
                    rebuilt.append(
                        StackupLayer(
                            name=f"Dielectric_{cu_seen}",
                            index=idx,
                            kind="dielectric",
                            thickness_m=mm_to_m(diel_mm),
                            material=DEFAULT_DIELECTRIC_MATERIAL,
                            permittivity=DEFAULT_DIELECTRIC_EPS_R,
                            thermal_k_xy_w_per_mk=k_xy,
                            thermal_k_z_w_per_mk=k_z,
                            assumed=("thickness", "permittivity"),
                        )
                    )
                    idx += 1
        stackup = rebuilt

    if missing_diel_thickness:
        warnings.append(
            "IPC-2581 stackup omitted one or more dielectric thicknesses; defaulted to FR4 nominal thickness."
        )
    if missing_cu_thickness:
        warnings.append(
            "IPC-2581 stackup omitted one or more copper thicknesses; defaulted to 1 oz (34.8 um)."
        )

    return stackup, layer_id_to_name, copper_names


def load_ipc2581_board(path: Path | str) -> BoardGeometry:
    """Load an IPC-2581 `.xml` or `.cvg` file into canonical :class:`BoardGeometry`."""
    doc = parse_ipc2581(path)
    warnings = list(doc.warnings)
    stackup, layer_id_to_name, copper_names = _build_stackup(doc, warnings)
    copper_set = set(copper_names)
    top_cu = copper_names[0] if copper_names else "TOP"
    bot_cu = copper_names[-1] if copper_names else top_cu

    traces: list[TraceSegment] = []
    for tr in doc.traces:
        if tr.layer not in copper_set:
            continue
        if math.hypot(tr.end_mm[0] - tr.start_mm[0], tr.end_mm[1] - tr.start_mm[1]) <= 1.0e-7:
            continue
        traces.append(
            TraceSegment(
                net=tr.net,
                layer=tr.layer,
                start_mm=tr.start_mm,
                end_mm=tr.end_mm,
                width_mm=max(tr.width_mm, 1.0e-3),
                editable=False,
                is_arc=tr.is_arc,
            )
        )

    polygons: list[CopperPolygon] = []
    for poly in doc.polygons:
        if poly.layer not in copper_set or len(poly.exterior_mm) < 4:
            continue
        polygons.append(
            CopperPolygon(
                net=poly.net,
                layer=poly.layer,
                exterior_mm=poly.exterior_mm,
                holes_mm=poly.holes_mm,
            )
        )

    vias: list[Via] = []
    for v in doc.vias:
        s_layer = v.start_layer if v.start_layer in copper_set else top_cu
        e_layer = v.end_layer if v.end_layer in copper_set else bot_cu
        vias.append(
            Via(
                net=v.net,
                x_mm=v.x_mm,
                y_mm=v.y_mm,
                drill_mm=max(v.drill_mm, 0.05),
                pad_mm=max(v.pad_mm, v.drill_mm),
                start_layer=s_layer,
                end_layer=e_layer,
            )
        )

    pads: list[Pad] = []
    for p in doc.pads:
        layer = p.layer if p.layer in copper_set else top_cu
        cu_polys = (
            (CopperPolygon(net=p.net, layer=layer, exterior_mm=p.polygon_mm),)
            if len(p.polygon_mm) >= 4
            else ()
        )
        pads.append(
            Pad(
                refdes=p.refdes,
                pin=p.pin,
                net=p.net,
                layer=layer,
                x_mm=p.x_mm,
                y_mm=p.y_mm,
                width_mm=max(p.width_mm, 0.05),
                height_mm=max(p.height_mm, 0.05),
                drill_mm=p.drill_mm,
                plated=p.plated,
                copper_polygons=cu_polys,
            )
        )

    components: list[Component] = []
    for c in doc.components:
        layer = c.layer if c.layer in copper_set else (bot_cu if "bot" in c.layer.lower() else top_cu)
        components.append(
            Component(
                refdes=c.refdes,
                component_id=c.refdes,
                layer=layer,
                x_mm=c.x_mm,
                y_mm=c.y_mm,
                angle_deg=c.angle_deg,
                footprint=c.package_ref,
                footprint_name=c.package_ref,
                value=c.value or c.part,
            )
        )

    outline = (
        BoardOutline(exterior_mm=doc.outline_mm, cutouts_mm=tuple(doc.cutouts_mm))
        if len(doc.outline_mm) >= 4
        else None
    )

    all_net_names: set[str] = set(doc.nets)
    all_net_names.update(t.net for t in traces if t.net)
    all_net_names.update(p.net for p in polygons if p.net)
    all_net_names.update(v.net for v in vias if v.net)
    all_net_names.update(p.net for p in pads if p.net)
    nets: dict[str, NetInfo] = {
        n: _classify_net(n, net_names=all_net_names) for n in sorted(all_net_names) if n
    }

    board = BoardGeometry(
        name=doc.name,
        source_eda="ipc2581",
        stackup=stackup,
        nets=nets,
        polygons=polygons,
        traces=traces,
        vias=vias,
        pads=pads,
        components=components,
        outline=outline,
        layer_id_to_name=layer_id_to_name,
        parse_warnings=warnings,
    )
    summary = summarize_unassigned_copper(board)
    if summary.is_mostly_unassigned:
        board.parse_warnings.append(summary.warning)
    elif summary.unassigned_traces > 0:
        board.parse_warnings.append(
            f"IPC-2581 board contains {summary.unassigned_traces} unassigned copper trace(s) without net names."
        )
    return board


class Ipc2581BoardAdapter:
    """Read-only `BoardAdapter` for IPC-2581 `.xml` / `.cvg` packages."""

    def load_board(self, project_path: Path) -> BoardGeometry:
        return load_ipc2581_board(project_path)

    def apply_patch(self, patch: AdditivePatch) -> None:
        raise NotImplementedError("Ipc2581BoardAdapter is read-only")

    def rollback_patch(self, patch: AdditivePatch) -> None:
        raise NotImplementedError("Ipc2581BoardAdapter is read-only")

    def run_drc(self) -> DrcReport:
        raise NotImplementedError("Ipc2581BoardAdapter is read-only")


__all__ = [
    "Ipc2581BoardAdapter",
    "load_ipc2581_board",
]
