"""Read-only ODB++ (`.tgz`, `.tar.gz`, `.zip`, or directory) board adapter into `BoardGeometry`.

ODB++ coordinates are already right-handed Y-up; this adapter converts all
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
from eprjphys.core.units import MIL_TO_MM, mm_to_m, oz_to_m
from eprjphys.formats.odbpp import (
    OdbppDocument,
    parse_odbpp,
)

if TYPE_CHECKING:
    from eprjphys.patching.models import AdditivePatch

DEFAULT_COPPER_THICKNESS_M: float = oz_to_m(1.0)
DEFAULT_BOARD_THICKNESS_MM: float = 1.6
DEFAULT_DIELECTRIC_EPS_R: float = 4.5
DEFAULT_DIELECTRIC_MATERIAL: str = "FR4"
_MIN_DIELECTRIC_MM: float = 0.05

_COPPER_TYPES: frozenset[str] = frozenset({"SIGNAL", "POWER_GROUND", "MIXED"})


def _parse_thickness_mm(attrs: dict[str, str], units: str) -> float | None:
    for key in ("LAYER_THICKNESS", "THICKNESS", "CU_THICKNESS", "DIELECTRIC_THICKNESS", ".LAYER_THICKNESS"):
        raw = attrs.get(key)
        if not raw:
            continue
        low = raw.lower().strip()
        try:
            if low.endswith("mm"):
                val = float(low[:-2].strip())
            elif low.endswith("mil"):
                val = float(low[:-3].strip()) * MIL_TO_MM
            elif low.endswith("um"):
                val = float(low[:-2].strip()) * 1.0e-3
            elif low.endswith("oz"):
                val = float(low[:-2].strip()) * oz_to_m(1.0) * 1000.0
            else:
                num = float(low)
                val = num if units.upper() == "MM" else num * 25.4
            if math.isfinite(val) and val > 0:
                return val
        except ValueError:
            continue
    return None


def _parse_float_attr(attrs: dict[str, str], *keys: str) -> float | None:
    for key in keys:
        raw = attrs.get(key)
        if raw:
            try:
                val = float(raw)
                if math.isfinite(val) and val > 0:
                    return val
            except ValueError:
                continue
    return None


def _build_stackup(
    doc: OdbppDocument,
    warnings: list[str],
) -> tuple[list[StackupLayer], dict[int, str], list[str]]:
    stackup: list[StackupLayer] = []
    layer_id_to_name: dict[int, str] = {}
    copper_names: list[str] = []
    missing_diel_thickness = False
    missing_cu_thickness = False

    board_layers = [ml for ml in doc.matrix_layers if ml.context == "BOARD"]
    copper_count = sum(1 for ml in board_layers if ml.layer_type in _COPPER_TYPES)
    default_diel_mm = max(
        (DEFAULT_BOARD_THICKNESS_MM - copper_count * 0.035) / max(copper_count - 1, 1),
        _MIN_DIELECTRIC_MM,
    )

    next_cu_id = 1
    idx = 0
    for ml in board_layers:
        attrs = doc.layer_attrs.get(ml.name, {})
        if ml.layer_type in _COPPER_TYPES:
            t_mm = _parse_thickness_mm(attrs, doc.units)
            assumed: list[str] = []
            if t_mm is not None:
                thick_m = mm_to_m(t_mm)
            else:
                thick_m = DEFAULT_COPPER_THICKNESS_M
                assumed.append("thickness")
                missing_cu_thickness = True
            cu_id = next_cu_id
            next_cu_id += 1
            layer_id_to_name[cu_id] = ml.name
            copper_names.append(ml.name)
            stackup.append(
                StackupLayer(
                    name=ml.name,
                    index=idx,
                    kind="copper",
                    thickness_m=thick_m,
                    material="copper",
                    layer_id=cu_id,
                    assumed=tuple(assumed),
                )
            )
            idx += 1
        elif ml.layer_type == "DIELECTRIC":
            t_mm = _parse_thickness_mm(attrs, doc.units)
            assumed = []
            if t_mm is not None:
                thick_m = mm_to_m(max(t_mm, _MIN_DIELECTRIC_MM))
            else:
                thick_m = mm_to_m(default_diel_mm)
                assumed.append("thickness")
                missing_diel_thickness = True
            mat = attrs.get("MATERIAL") or attrs.get("DIELECTRIC_NAME") or DEFAULT_DIELECTRIC_MATERIAL
            er = _parse_float_attr(attrs, "ER", "DIELECTRIC_CONSTANT", "EPSILON_R")
            if er is None:
                er = DEFAULT_DIELECTRIC_EPS_R
                assumed.append("permittivity")
            df = _parse_float_attr(attrs, "DF", "LOSS_TANGENT")
            k_xy, k_z = infer_substrate_thermal_k(mat)
            stackup.append(
                StackupLayer(
                    name=ml.name,
                    index=idx,
                    kind="dielectric",
                    thickness_m=thick_m,
                    material=mat,
                    permittivity=er,
                    thermal_k_xy_w_per_mk=k_xy,
                    thermal_k_z_w_per_mk=k_z,
                    loss_tangent=df,
                    assumed=tuple(assumed),
                )
            )
            idx += 1
        elif ml.layer_type == "SOLDER_MASK":
            stackup.append(
                StackupLayer(
                    name=ml.name,
                    index=idx,
                    kind="solder_mask",
                    thickness_m=mm_to_m(0.02),
                    material="solder_mask",
                )
            )
            idx += 1
        elif ml.layer_type == "SILK_SCREEN":
            stackup.append(
                StackupLayer(
                    name=ml.name,
                    index=idx,
                    kind="silkscreen",
                    thickness_m=mm_to_m(0.01),
                    material="silkscreen",
                )
            )
            idx += 1

    # Insert default dielectrics between copper layers if matrix omitted DIELECTRIC rows
    if len(copper_names) >= 2 and not any(s.kind == "dielectric" for s in stackup):
        missing_diel_thickness = True
        k_xy, k_z = infer_substrate_thermal_k(DEFAULT_DIELECTRIC_MATERIAL)
        rebuilt: list[StackupLayer] = []
        r_idx = 0
        cu_seen = 0
        for layer in stackup:
            rebuilt.append(
                StackupLayer(
                    name=layer.name,
                    index=r_idx,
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
            r_idx += 1
            if layer.kind == "copper":
                cu_seen += 1
                if cu_seen < len(copper_names):
                    rebuilt.append(
                        StackupLayer(
                            name=f"Dielectric_{cu_seen}",
                            index=r_idx,
                            kind="dielectric",
                            thickness_m=mm_to_m(default_diel_mm),
                            material=DEFAULT_DIELECTRIC_MATERIAL,
                            permittivity=DEFAULT_DIELECTRIC_EPS_R,
                            thermal_k_xy_w_per_mk=k_xy,
                            thermal_k_z_w_per_mk=k_z,
                            assumed=("thickness", "permittivity"),
                        )
                    )
                    r_idx += 1
        stackup = rebuilt

    if missing_diel_thickness:
        warnings.append(
            "ODB++ matrix omitted one or more dielectric thicknesses; defaulted to FR4 nominal thickness."
        )
    if missing_cu_thickness:
        warnings.append(
            "ODB++ layer attributes omitted copper thickness; defaulted to 1 oz (34.8 um)."
        )

    return stackup, layer_id_to_name, copper_names


def load_odbpp_board(path: Path | str) -> BoardGeometry:
    """Load an ODB++ archive (`.tgz`, `.tar.gz`, `.zip`) or directory into `BoardGeometry`."""
    doc = parse_odbpp(path)
    warnings = list(doc.warnings)
    stackup, layer_id_to_name, copper_names = _build_stackup(doc, warnings)
    copper_set = set(copper_names)
    top_cu = copper_names[0] if copper_names else "top"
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

    # Separate component toeprint pads (have refdes/pin) and raw copper pads
    comp_pads = [p for p in doc.pads if p.refdes]
    cu_pads = [p for p in doc.pads if not p.refdes and p.layer in copper_set]

    # Enrich component toeprint pads with matching copper pad geometry (if co-located)
    matched_cu_idx: set[int] = set()
    pads: list[Pad] = []
    for cp in comp_pads:
        layer = cp.layer if cp.layer in copper_set else top_cu
        w_mm, h_mm = cp.width_mm, cp.height_mm
        net_name = cp.net
        for i, fp in enumerate(cu_pads):
            if i in matched_cu_idx or fp.layer != layer:
                continue
            if math.hypot(fp.x_mm - cp.x_mm, fp.y_mm - cp.y_mm) <= 0.15:
                w_mm = max(fp.width_mm, 0.05)
                h_mm = max(fp.height_mm, 0.05)
                if not net_name and fp.net:
                    net_name = fp.net
                matched_cu_idx.add(i)
                break
        pads.append(
            Pad(
                refdes=cp.refdes,
                pin=cp.pin,
                net=net_name,
                layer=layer,
                x_mm=cp.x_mm,
                y_mm=cp.y_mm,
                width_mm=max(w_mm, 0.05),
                height_mm=max(h_mm, 0.05),
                drill_mm=cp.drill_mm,
                plated=cp.plated,
            )
        )

    # Keep unmatched copper pads (e.g. testpoints or boards without component files)
    for i, fp in enumerate(cu_pads):
        if i in matched_cu_idx:
            continue
        pads.append(
            Pad(
                refdes="",
                pin="",
                net=fp.net,
                layer=fp.layer,
                x_mm=fp.x_mm,
                y_mm=fp.y_mm,
                width_mm=max(fp.width_mm, 0.05),
                height_mm=max(fp.height_mm, 0.05),
            )
        )

    # Vias: infer net from co-located copper pads/traces if drill layer didn't carry net
    vias: list[Via] = []
    for v in doc.vias:
        if not v.plated:
            continue
        net_name = v.net
        pad_mm = v.pad_mm
        if not net_name:
            for p in pads:
                if p.net and math.hypot(p.x_mm - v.x_mm, p.y_mm - v.y_mm) <= max(v.drill_mm, 0.25):
                    net_name = p.net
                    pad_mm = max(pad_mm, p.width_mm, p.height_mm)
                    break
        if not net_name:
            for tr in traces:
                if tr.net and (
                    math.hypot(tr.start_mm[0] - v.x_mm, tr.start_mm[1] - v.y_mm) <= max(v.drill_mm, 0.25)
                    or math.hypot(tr.end_mm[0] - v.x_mm, tr.end_mm[1] - v.y_mm) <= max(v.drill_mm, 0.25)
                ):
                    net_name = tr.net
                    break
        s_layer = v.start_layer if v.start_layer in copper_set else top_cu
        e_layer = v.end_layer if v.end_layer in copper_set else bot_cu
        vias.append(
            Via(
                net=net_name,
                x_mm=v.x_mm,
                y_mm=v.y_mm,
                drill_mm=max(v.drill_mm, 0.05),
                pad_mm=max(pad_mm, v.drill_mm),
                start_layer=s_layer,
                end_layer=e_layer,
            )
        )

    components: list[Component] = []
    for c in doc.components:
        layer = c.layer if c.layer in copper_set else top_cu
        components.append(
            Component(
                refdes=c.refdes,
                component_id=c.refdes,
                layer=layer,
                x_mm=c.x_mm,
                y_mm=c.y_mm,
                angle_deg=c.angle_deg,
                footprint=c.package_name,
                footprint_name=c.package_name,
                value=c.part_name,
            )
        )

    outline = (
        BoardOutline(exterior_mm=doc.outline_mm, cutouts_mm=tuple(doc.cutouts_mm))
        if len(doc.outline_mm) >= 4
        else None
    )

    all_net_names: set[str] = {n for n in doc.nets if n}
    all_net_names.update(t.net for t in traces if t.net)
    all_net_names.update(p.net for p in polygons if p.net)
    all_net_names.update(v.net for v in vias if v.net)
    all_net_names.update(p.net for p in pads if p.net)
    nets: dict[str, NetInfo] = {
        n: _classify_net(n, net_names=all_net_names) for n in sorted(all_net_names) if n
    }

    board = BoardGeometry(
        name=doc.name,
        source_eda="odbpp",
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
            f"ODB++ board contains {summary.unassigned_traces} unassigned copper trace(s) without net names."
        )
    return board


class OdbppBoardAdapter:
    """Read-only `BoardAdapter` for ODB++ archives and directories."""

    def load_board(self, project_path: Path) -> BoardGeometry:
        return load_odbpp_board(project_path)

    def apply_patch(self, patch: AdditivePatch) -> None:
        raise NotImplementedError("OdbppBoardAdapter is read-only")

    def rollback_patch(self, patch: AdditivePatch) -> None:
        raise NotImplementedError("OdbppBoardAdapter is read-only")

    def run_drc(self) -> DrcReport:
        raise NotImplementedError("OdbppBoardAdapter is read-only")


__all__ = [
    "OdbppBoardAdapter",
    "load_odbpp_board",
]
