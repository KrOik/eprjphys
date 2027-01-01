"""Formal solver plugin contract, registry, and built-in solver adapters.

Decouples higher layers (`server/`, `mcp/`, `cli/`) from concrete solver internals
and provides lossless JSON conversion helpers for isolated worker execution.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass
from enum import Enum
from typing import Any, Protocol, runtime_checkable

import numpy as np

from eprjphys.core.dc_precheck import dc_reference
from eprjphys.core.intent import DevicePowerIntent, PowerIntent
from eprjphys.core.ir import (
    AssemblyVariantSpec,
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    FootprintGraphic,
    KeepoutRegion,
    NetClassSpec,
    NetInfo,
    Pad,
    Point2D,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.stackup_presets import (
    COPPER_THERMAL_K_W_PER_MK,
    FR4_THERMAL_K_XY_W_PER_MK,
    FR4_THERMAL_K_Z_W_PER_MK,
)
from eprjphys.core.thermal_packages import get_package_template, match_package_template
from eprjphys.solvers.benchmark_reference import (
    ReferenceCase,
    ReferenceMetric,
    ToleranceBand,
    evaluate_reference_case,
    get_default_tolerance_band,
)
from eprjphys.solvers.dc_ir_25d import (
    DcIr25DResult,
    LayerCopperSpec,
    TerminalSpec,
    ViaSpec,
    solve_dc_ir_25d,
    solve_dc_ir_from_board,
)
from eprjphys.solvers.return_path import (
    BoardReturnPathReport,
    ReturnPathCheckResult,
    check_trace_return_path,
    scan_board_return_paths,
)
from eprjphys.solvers.thermal_25d import (
    CoupledElectroThermal25DResult,
    DeviceThermalResult,
    HeatSourceSpec,
    InterconnectConfig,
    PadContactGroups,
    Thermal25DResult,
    ThermalLayerSpec,
    ThermalMaterialProps,
    ThermalViaSpec,
    solve_coupled_electro_thermal_from_board,
    solve_thermal_25d,
)


class PluginError(RuntimeError):
    """Base error raised by the solver plugin registry and adapters."""

    def __init__(self, message: str, *, error_code: str = "PLUGIN_ERROR") -> None:
        super().__init__(message)
        self.error_code = error_code


class PluginNotFoundError(PluginError, KeyError):
    """Raised when a requested plugin ID is not registered."""

    def __init__(self, plugin_id: str) -> None:
        super().__init__(
            f"Solver plugin {plugin_id!r} is not registered.",
            error_code="PLUGIN_NOT_FOUND",
        )
        self.plugin_id = plugin_id


class PluginActionError(PluginError, ValueError):
    """Raised when a plugin receives an unsupported action or invalid payload."""

    def __init__(self, message: str, *, error_code: str = "PLUGIN_ACTION_UNSUPPORTED") -> None:
        super().__init__(message, error_code=error_code)


@dataclass(frozen=True, slots=True)
class PluginMetadata:
    """Immutable identity descriptor for a registered solver plugin."""

    id: str
    version: str
    display_name: str

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("PluginMetadata.id must be a non-empty string.")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("PluginMetadata.version must be a non-empty string.")
        if not isinstance(self.display_name, str) or not self.display_name.strip():
            raise ValueError("PluginMetadata.display_name must be a non-empty string.")


@runtime_checkable
class SolverPlugin(Protocol):
    """Minimal structural contract implemented by all solver plugins."""

    @property
    def metadata(self) -> PluginMetadata: ...

    def execute(self, action: str, payload: Mapping[str, Any]) -> Any: ...


class SolverPluginRegistry:
    """Registry decoupling callers from concrete solver plugin implementations."""

    def __init__(self) -> None:
        self._plugins: dict[str, SolverPlugin] = {}

    def register(self, plugin: SolverPlugin, *, replace: bool = False) -> None:
        if not isinstance(plugin, SolverPlugin):
            raise TypeError(f"Expected SolverPlugin instance, got {type(plugin).__name__}.")
        meta = plugin.metadata
        if not isinstance(meta, PluginMetadata):
            raise TypeError(f"Plugin metadata must be PluginMetadata, got {type(meta).__name__}.")
        if not replace and meta.id in self._plugins:
            raise PluginError(
                f"Solver plugin {meta.id!r} is already registered.",
                error_code="PLUGIN_ALREADY_REGISTERED",
            )
        self._plugins[meta.id] = plugin

    def get(self, plugin_id: str) -> SolverPlugin:
        plugin = self._plugins.get(plugin_id)
        if plugin is None:
            raise PluginNotFoundError(plugin_id)
        return plugin

    def has(self, plugin_id: str) -> bool:
        return plugin_id in self._plugins

    def list_plugins(self) -> list[PluginMetadata]:
        return [self._plugins[pid].metadata for pid in sorted(self._plugins)]

    def execute(
        self,
        plugin_id: str,
        action: str,
        payload: Mapping[str, Any] | None = None,
    ) -> Any:
        if not isinstance(action, str) or not action.strip():
            raise PluginActionError(
                "Plugin action must be a non-empty string.",
                error_code="PLUGIN_ACTION_INVALID",
            )
        if payload is not None and not isinstance(payload, Mapping):
            raise PluginActionError(
                f"Plugin payload must be a mapping, got {type(payload).__name__}.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
        plugin = self.get(plugin_id)
        return plugin.execute(action, {} if payload is None else payload)


# ---------------------------------------------------------------------------
# BoardGeometry & Solver Result JSON Serialization Helpers
# ---------------------------------------------------------------------------


def _pt_to_list(pt: Point2D) -> list[float]:
    return [float(pt[0]), float(pt[1])]


def _pt_from_seq(seq: Sequence[Any]) -> Point2D:
    return (float(seq[0]), float(seq[1]))


def _pts_from_seq(seq: Sequence[Sequence[Any]]) -> tuple[Point2D, ...]:
    return tuple(_pt_from_seq(p) for p in seq)


def board_geometry_to_dict(board: BoardGeometry) -> dict[str, Any]:
    """Serialize a BoardGeometry IR instance into a pure JSON-compatible dict."""
    return {
        "name": board.name,
        "source_eda": board.source_eda,
        "stackup": [
            {
                "name": layer.name,
                "index": layer.index,
                "kind": layer.kind,
                "thickness_m": layer.thickness_m,
                "material": layer.material,
                "layer_id": layer.layer_id,
                "permittivity": layer.permittivity,
                "thermal_k_xy_w_per_mk": layer.thermal_k_xy_w_per_mk,
                "thermal_k_z_w_per_mk": layer.thermal_k_z_w_per_mk,
                "loss_tangent": layer.loss_tangent,
                "assumed": list(layer.assumed),
                "foil_record": layer.foil_record,
                "tcr_per_c": layer.tcr_per_c,
            }
            for layer in board.stackup
        ],
        "nets": {
            net_name: {
                "name": info.name,
                "is_power": info.is_power,
                "is_ground": info.is_ground,
                "is_high_speed": info.is_high_speed,
                "high_speed_inferred": info.high_speed_inferred,
            }
            for net_name, info in board.nets.items()
        },
        "polygons": [
            {
                "net": poly.net,
                "layer": poly.layer,
                "exterior_mm": [_pt_to_list(p) for p in poly.exterior_mm],
                "holes_mm": [[_pt_to_list(p) for p in hole] for hole in poly.holes_mm],
            }
            for poly in board.polygons
        ],
        "traces": [
            {
                "net": tr.net,
                "layer": tr.layer,
                "start_mm": _pt_to_list(tr.start_mm),
                "end_mm": _pt_to_list(tr.end_mm),
                "width_mm": tr.width_mm,
            }
            for tr in board.traces
        ],
        "vias": [
            {
                "net": via.net,
                "x_mm": via.x_mm,
                "y_mm": via.y_mm,
                "drill_mm": via.drill_mm,
                "pad_mm": via.pad_mm,
                "start_layer": via.start_layer,
                "end_layer": via.end_layer,
                "plating_m": via.plating_m,
                "is_tht_pad": via.is_tht_pad,
            }
            for via in board.vias
        ],
        "pads": [
            {
                "refdes": pad.refdes,
                "pin": pad.pin,
                "net": pad.net,
                "layer": pad.layer,
                "x_mm": pad.x_mm,
                "y_mm": pad.y_mm,
                "width_mm": pad.width_mm,
                "height_mm": pad.height_mm,
                "drill_mm": pad.drill_mm,
                "plated": pad.plated,
                "copper_polygons": serialize_solver_result(pad.copper_polygons),
                "drill_outline_mm": [_pt_to_list(p) for p in pad.drill_outline_mm],
            }
            for pad in board.pads
        ],
        "keepouts": [
            {
                "layer": ko.layer,
                "exterior_mm": [_pt_to_list(p) for p in ko.exterior_mm],
                "reason": ko.reason,
                "prohibit_types": list(ko.prohibit_types),
            }
            for ko in board.keepouts
        ],
        "components": [
            {
                "refdes": comp.refdes,
                "component_id": comp.component_id,
                "layer": comp.layer,
                "x_mm": comp.x_mm,
                "y_mm": comp.y_mm,
                "angle_deg": comp.angle_deg,
                "footprint": comp.footprint,
                "value": comp.value,
                "part_class": comp.part_class,
                "footprint_name": comp.footprint_name,
                "attributes": dict(comp.attributes),
                "pin_functions": dict(comp.pin_functions),
                "dnp": comp.dnp,
                "footprint_graphics": serialize_solver_result(comp.footprint_graphics),
            }
            for comp in board.components
        ],
        "outline": (
            None
            if board.outline is None
            else {
                "exterior_mm": [_pt_to_list(p) for p in board.outline.exterior_mm],
                "cutouts_mm": [
                    [_pt_to_list(p) for p in cutout] for cutout in board.outline.cutouts_mm
                ],
            }
        ),
        "pours": [
            {
                "pour_id": pour.pour_id,
                "net": pour.net,
                "layer": pour.layer,
                "exterior_mm": [_pt_to_list(p) for p in pour.exterior_mm],
                "name": pour.name,
                "order": pour.order,
            }
            for pour in board.pours
        ],
        "layer_id_to_name": {str(lid): lname for lid, lname in board.layer_id_to_name.items()},
        "parse_warnings": list(board.parse_warnings),
        "stackup_preset": board.stackup_preset,
        "design_rules": serialize_solver_result(board.design_rules),
        "net_classes": serialize_solver_result(board.net_classes),
        "variants": serialize_solver_result(board.variants),
        "stackup_detection": (
            None
            if board.stackup_detection is None
            else serialize_solver_result(board.stackup_detection)
        ),
    }


def board_geometry_from_dict(data: Mapping[str, Any]) -> BoardGeometry:
    """Reconstruct a BoardGeometry IR instance from a JSON-compatible dict."""
    outline_raw = data.get("outline")
    outline = (
        None
        if outline_raw is None
        else BoardOutline(
            exterior_mm=_pts_from_seq(outline_raw.get("exterior_mm", ())),
            cutouts_mm=tuple(_pts_from_seq(c) for c in outline_raw.get("cutouts_mm", ())),
        )
    )
    return BoardGeometry(
        name=str(data["name"]),
        source_eda=str(data.get("source_eda", "jlc-eprj3")),
        stackup=[
            StackupLayer(
                name=str(item["name"]),
                index=int(item["index"]),
                kind=str(item["kind"]),
                thickness_m=float(item["thickness_m"]),
                material=str(item.get("material", "copper")),
                layer_id=None if item.get("layer_id") is None else int(item["layer_id"]),
                permittivity=(
                    None if item.get("permittivity") is None else float(item["permittivity"])
                ),
                thermal_k_xy_w_per_mk=(
                    None
                    if item.get("thermal_k_xy_w_per_mk") is None
                    else float(item["thermal_k_xy_w_per_mk"])
                ),
                thermal_k_z_w_per_mk=(
                    None
                    if item.get("thermal_k_z_w_per_mk") is None
                    else float(item["thermal_k_z_w_per_mk"])
                ),
                assumed=tuple(item.get("assumed", ())),
                # Old contracts predate foil provenance and may contain parser defaults.
                foil_record=(None, None) if "foil_record" not in item and item["kind"] == "copper"
                else (tuple(item["foil_record"]) if item.get("foil_record") is not None else None),
                tcr_per_c=item.get("tcr_per_c"),
                loss_tangent=(
                    None if item.get("loss_tangent") is None else float(item["loss_tangent"])
                ),
            )
            for item in data.get("stackup", ())
        ],
        nets={
            str(net_name): NetInfo(
                name=str(info.get("name", net_name)),
                is_power=bool(info.get("is_power", False)),
                is_ground=bool(info.get("is_ground", False)),
                is_high_speed=bool(info.get("is_high_speed", False)),
                high_speed_inferred=bool(info.get("high_speed_inferred", False)),
            )
            for net_name, info in data.get("nets", {}).items()
        },
        polygons=[
            CopperPolygon(
                net=str(item["net"]),
                layer=str(item["layer"]),
                exterior_mm=_pts_from_seq(item["exterior_mm"]),
                holes_mm=tuple(_pts_from_seq(h) for h in item.get("holes_mm", ())),
            )
            for item in data.get("polygons", ())
        ],
        traces=[
            TraceSegment(
                net=str(item["net"]),
                layer=str(item["layer"]),
                start_mm=_pt_from_seq(item["start_mm"]),
                end_mm=_pt_from_seq(item["end_mm"]),
                width_mm=float(item["width_mm"]),
            )
            for item in data.get("traces", ())
        ],
        vias=[
            Via(
                net=str(item["net"]),
                x_mm=float(item["x_mm"]),
                y_mm=float(item["y_mm"]),
                drill_mm=float(item["drill_mm"]),
                pad_mm=float(item["pad_mm"]),
                start_layer=str(item["start_layer"]),
                end_layer=str(item["end_layer"]),
                plating_m=float(item.get("plating_m", 20.0e-6)),
                is_tht_pad=bool(item.get("is_tht_pad", False)),
            )
            for item in data.get("vias", ())
        ],
        pads=[
            Pad(
                refdes=str(item["refdes"]),
                pin=str(item["pin"]),
                net=str(item["net"]),
                layer=str(item["layer"]),
                x_mm=float(item["x_mm"]),
                y_mm=float(item["y_mm"]),
                width_mm=float(item["width_mm"]),
                height_mm=float(item["height_mm"]),
                drill_mm=float(item.get("drill_mm", 0.0)),
                plated=bool(item.get("plated", True)),
                copper_polygons=tuple(
                    CopperPolygon(
                        net=str(item["net"]),
                        layer=str(item["layer"]),
                        exterior_mm=_pts_from_seq(poly["exterior_mm"]),
                        holes_mm=tuple(_pts_from_seq(h) for h in poly.get("holes_mm", ())),
                    )
                    for poly in item.get("copper_polygons", ())
                ),
                drill_outline_mm=_pts_from_seq(item.get("drill_outline_mm", ())),
            )
            for item in data.get("pads", ())
        ],
        keepouts=[
            KeepoutRegion(
                layer=str(item["layer"]),
                exterior_mm=_pts_from_seq(item["exterior_mm"]),
                reason=str(item.get("reason", "keepout")),
                prohibit_types=tuple(str(t) for t in item.get("prohibit_types", ())),
            )
            for item in data.get("keepouts", ())
        ],
        components=[
            Component(
                refdes=str(item["refdes"]),
                component_id=str(item["component_id"]),
                layer=str(item["layer"]),
                x_mm=float(item["x_mm"]),
                y_mm=float(item["y_mm"]),
                angle_deg=float(item.get("angle_deg", 0.0)),
                footprint=str(item.get("footprint", "")),
                value=str(item.get("value", "")),
                part_class=str(item.get("part_class", "")),
                footprint_name=str(item.get("footprint_name", "")),
                attributes=dict(item.get("attributes", {})),
                pin_functions=dict(item.get("pin_functions", {})),
                dnp=bool(item.get("dnp", False)),
                footprint_graphics=tuple(
                    FootprintGraphic(
                        layer=str(g["layer"]),
                        paths_mm=tuple(_pts_from_seq(path) for path in g["paths_mm"]),
                        width_mm=float(g["width_mm"]),
                        filled=bool(g.get("filled", False)),
                    )
                    for g in item.get("footprint_graphics", ())
                ),
            )
            for item in data.get("components", ())
        ],
        outline=outline,
        pours=[
            PourRegion(
                pour_id=str(item["pour_id"]),
                net=str(item["net"]),
                layer=str(item["layer"]),
                exterior_mm=_pts_from_seq(item["exterior_mm"]),
                name=str(item.get("name", "")),
                order=int(item.get("order", 0)),
            )
            for item in data.get("pours", ())
        ],
        layer_id_to_name={
            int(lid): str(lname) for lid, lname in data.get("layer_id_to_name", {}).items()
        },
        parse_warnings=[str(w) for w in data.get("parse_warnings", ())],
        design_rules=BoardDesignRules(**data["design_rules"]) if data.get("design_rules") else None,
        net_classes=[
            NetClassSpec(**dict(c, nets=tuple(c.get("nets", ()))))
            for c in data.get("net_classes", [])
        ],
        variants=[
            AssemblyVariantSpec(
                **dict(
                    v,
                    dnp_refs=tuple(v.get("dnp_refs", ())),
                    fitted_refs=tuple(v.get("fitted_refs", ())),
                )
            )
            for v in data.get("variants", [])
        ],
        stackup_preset=(
            None if data.get("stackup_preset") is None else str(data["stackup_preset"])
        ),
        stackup_detection=(
            None if data.get("stackup_detection") is None else dict(data["stackup_detection"])
        ),
    )


def _coerce_board(raw: Any) -> BoardGeometry:
    if isinstance(raw, BoardGeometry):
        return raw
    if isinstance(raw, Mapping):
        return board_geometry_from_dict(raw)
    raise PluginActionError(
        "Payload 'board' must be a BoardGeometry or serialized board mapping.",
        error_code="PLUGIN_PAYLOAD_INVALID",
    )


def _coerce_terminals(raw: Sequence[Any] | None) -> list[TerminalSpec] | None:
    if raw is None:
        return None
    out: list[TerminalSpec] = []
    for item in raw:
        if isinstance(item, TerminalSpec):
            out.append(item)
        elif isinstance(item, Mapping):
            region = item["region"]
            if isinstance(region, list) and all(isinstance(v, (int, float)) for v in region):
                region = tuple(float(v) for v in region)
            out.append(
                TerminalSpec(
                    name=str(item["name"]),
                    layer=str(item["layer"]),
                    region=region,
                    voltage_v=None if item.get("voltage_v") is None else float(item["voltage_v"]),
                    current_a=None if item.get("current_a") is None else float(item["current_a"]),
                )
            )
        else:
            raise PluginActionError(
                f"Invalid terminal specification type: {type(item).__name__}.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
    return out


def _coerce_heat_sources(raw: Sequence[Any]) -> list[HeatSourceSpec]:
    out: list[HeatSourceSpec] = []
    for item in raw:
        if isinstance(item, HeatSourceSpec):
            out.append(item)
        elif isinstance(item, Mapping):
            region = item["region"]
            if isinstance(region, list) and all(isinstance(v, (int, float)) for v in region):
                region = tuple(float(v) for v in region)
            epad_region = item.get("epad_region")
            if (
                isinstance(epad_region, list)
                and all(isinstance(v, (int, float)) for v in epad_region)
            ):
                epad_region = tuple(float(v) for v in epad_region)
            out.append(
                HeatSourceSpec(
                    name=str(item["name"]),
                    layer=str(item["layer"]),
                    region=region,
                    power_w=float(item["power_w"]),
                    theta_jb_c_per_w=(
                        None
                        if item.get("theta_jb_c_per_w") is None
                        else float(item["theta_jb_c_per_w"])
                    ),
                    theta_jc_c_per_w=(
                        None
                        if item.get("theta_jc_c_per_w") is None
                        else float(item["theta_jc_c_per_w"])
                    ),
                    heatsink_rth_c_per_w=(
                        None
                        if item.get("heatsink_rth_c_per_w") is None
                        else float(item["heatsink_rth_c_per_w"])
                    ),
                    tj_max_c=(
                        None if item.get("tj_max_c") is None else float(item["tj_max_c"])
                    ),
                    body_area_mm2=(
                        None
                        if item.get("body_area_mm2") is None
                        else float(item["body_area_mm2"])
                    ),
                    epad_region=epad_region,
                    contact_wkb_hex=item.get("contact_wkb_hex"),
                    contact_clipped_to_board=bool(item.get("contact_clipped_to_board", False)),
                    uniform_component_area=bool(item.get("uniform_component_area", False)),
                    jesd51_footprint_coupling=bool(item.get("jesd51_footprint_coupling", False)),
                    theta_ja_c_per_w=(
                        None
                        if item.get("theta_ja_c_per_w") is None
                        else float(item["theta_ja_c_per_w"])
                    ),
                    theta_jc_bottom_c_per_w=(
                        None
                        if item.get("theta_jc_bottom_c_per_w") is None
                        else float(item["theta_jc_bottom_c_per_w"])
                    ),
                    psi_jt_c_per_w=(
                        None
                        if item.get("psi_jt_c_per_w") is None
                        else float(item["psi_jt_c_per_w"])
                    ),
                    psi_jb_c_per_w=(
                        None
                        if item.get("psi_jb_c_per_w") is None
                        else float(item["psi_jb_c_per_w"])
                    ),
                    pad_groups=(
                        None
                        if item.get("pad_groups") is None
                        else (
                            item["pad_groups"]
                            if isinstance(item["pad_groups"], PadContactGroups)
                            else PadContactGroups(
                                package_kind=item["pad_groups"].get("package_kind", "generic"),
                                epad_wkb_hex=item["pad_groups"].get("epad_wkb_hex"),
                                epad_area_mm2=float(item["pad_groups"].get("epad_area_mm2", 0.0)),
                                lead_wkb_hex=item["pad_groups"].get("lead_wkb_hex"),
                                lead_count=int(item["pad_groups"].get("lead_count", 0)),
                                lead_area_mm2=float(item["pad_groups"].get("lead_area_mm2", 0.0)),
                                lead_pad_wkbs=tuple(item["pad_groups"].get("lead_pad_wkbs") or ()),
                                bga_inner_wkb_hex=item["pad_groups"].get("bga_inner_wkb_hex"),
                                bga_outer_wkb_hex=item["pad_groups"].get("bga_outer_wkb_hex"),
                                bga_inner_count=int(item["pad_groups"].get("bga_inner_count", 0)),
                                bga_outer_count=int(item["pad_groups"].get("bga_outer_count", 0)),
                                bga_mean_pad_radius_mm=float(
                                    item["pad_groups"].get("bga_mean_pad_radius_mm", 0.0)
                                ),
                            )
                        )
                    ),
                    interconnect=(
                        None
                        if item.get("interconnect") is None
                        else (
                            item["interconnect"]
                            if isinstance(item["interconnect"], InterconnectConfig)
                            else InterconnectConfig(**item["interconnect"])
                        )
                    ),
                )
            )
        else:
            raise PluginActionError(
                f"Invalid heat source specification type: {type(item).__name__}.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
    return out


def _coerce_thermal_vias(raw: Sequence[Any]) -> list[ThermalViaSpec]:
    out: list[ThermalViaSpec] = []
    for item in raw:
        if isinstance(item, ThermalViaSpec):
            out.append(item)
        elif isinstance(item, Mapping):
            out.append(
                ThermalViaSpec(
                    x_mm=float(item["x_mm"]),
                    y_mm=float(item["y_mm"]),
                    drill_mm=float(item["drill_mm"]),
                    start_layer=str(item["start_layer"]),
                    end_layer=str(item["end_layer"]),
                    plating_m=float(item.get("plating_m", 20.0e-6)),
                    fill_k_w_per_mk=float(item.get("fill_k_w_per_mk", 0.0)),
                    count=int(item.get("count", 1)),
                )
            )
        else:
            raise PluginActionError(
                f"Invalid thermal via specification type: {type(item).__name__}.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
    return out


def _coerce_materials(raw: Any) -> ThermalMaterialProps | None:
    if raw is None or isinstance(raw, ThermalMaterialProps):
        return raw
    if isinstance(raw, Mapping):
        return ThermalMaterialProps(
            k_cu_w_per_mk=float(raw.get("k_cu_w_per_mk", COPPER_THERMAL_K_W_PER_MK)),
            k_fr4_xy_w_per_mk=float(raw.get("k_fr4_xy_w_per_mk", FR4_THERMAL_K_XY_W_PER_MK)),
            k_fr4_z_w_per_mk=float(raw.get("k_fr4_z_w_per_mk", FR4_THERMAL_K_Z_W_PER_MK)),
            h_conv_top_w_per_m2k=float(raw.get("h_conv_top_w_per_m2k", 10.0)),
            h_conv_bottom_w_per_m2k=float(raw.get("h_conv_bottom_w_per_m2k", 8.0)),
            emissivity=float(raw.get("emissivity", 0.85)),
            include_radiation=bool(raw.get("include_radiation", True)),
            use_temp_dependent_convection=bool(raw.get("use_temp_dependent_convection", False)),
            convection_char_length_m=(
                None
                if raw.get("convection_char_length_m") is None
                else float(raw["convection_char_length_m"])
            ),
            convection_orientation=str(raw.get("convection_orientation", "horizontal")),
            airflow_m_per_s=(
                None
                if raw.get("airflow_m_per_s") is None
                else float(raw["airflow_m_per_s"])
            ),
            airflow_side=str(raw.get("airflow_side", "both")),
            forced_h_conv_top_override_w_per_m2k=(
                None
                if raw.get("forced_h_conv_top_override_w_per_m2k") is None
                else float(raw["forced_h_conv_top_override_w_per_m2k"])
            ),
            forced_h_conv_bottom_override_w_per_m2k=(
                None
                if raw.get("forced_h_conv_bottom_override_w_per_m2k") is None
                else float(raw["forced_h_conv_bottom_override_w_per_m2k"])
            ),
            coating_top_m2k_per_w=float(raw.get("coating_top_m2k_per_w", 0.0)),
            coating_bottom_m2k_per_w=float(raw.get("coating_bottom_m2k_per_w", 0.0)),
            small_board_convection=bool(raw.get("small_board_convection", False)),
            _coated_signature=(
                tuple(
                    (int(row[0]), str(row[1]), float(row[2]), float(row[3]), float(row[4]))
                    for row in raw["_coated_signature"]
                )
                if raw.get("_coated_signature") is not None
                else None
            ),
        )
    raise PluginActionError(
        f"Invalid materials specification type: {type(raw).__name__}.",
        error_code="PLUGIN_PAYLOAD_INVALID",
    )


def _json_safe_float(val: float) -> float | None:
    fval = float(val)
    return fval if math.isfinite(fval) else None


def _ndarray_to_json(arr: np.ndarray) -> Any:
    if arr.ndim == 0:
        return serialize_solver_result(arr.item())
    if np.issubdtype(arr.dtype, np.floating):
        if arr.ndim > 1:
            return [_ndarray_to_json(row) for row in arr]
        return [_json_safe_float(v) for v in arr]
    return arr.tolist()


def serialize_solver_result(value: Any, *, include_fields: bool = False) -> Any:
    """Convert solver results (dataclasses, enums, numpy arrays) to JSON-safe values.

    When `include_fields` is False (default), large 2D/3D raster fields on
    `DcIr25DResult` and `Thermal25DResult` are summarized by shape to stay well
    under the worker 1.8 MB output cap while preserving all scalar metrics,
    hotspots, via currents, and return-path crossings.
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return _json_safe_float(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, np.generic):
        return serialize_solver_result(value.item(), include_fields=include_fields)
    if isinstance(value, np.ndarray):
        return _ndarray_to_json(value)
    if isinstance(value, DcIr25DResult):
        out: dict[str, Any] = {
            "layer_names": list(value.layer_names),
            "layer_thicknesses_m": [float(v) for v in value.layer_thicknesses_m],
            "layer_z_mm": [float(v) for v in value.layer_z_mm],
            "grid_shape": [int(d) for d in value.voltage_v.shape],
            "dx_mm": _json_safe_float(value.dx_mm),
            "dy_mm": _json_safe_float(value.dy_mm),
            "max_ir_drop_v": _json_safe_float(value.max_ir_drop_v),
            "sink_avg_ir_drop_v": _json_safe_float(value.sink_avg_ir_drop_v),
            "effective_resistance_ohm": _json_safe_float(value.effective_resistance_ohm),
            "total_current_a": _json_safe_float(value.total_current_a),
            "source_current_a": _json_safe_float(value.source_current_a),
            "joule_power_w": _json_safe_float(value.joule_power_w),
            "peak_current_density_a_per_mm2": _json_safe_float(
                value.peak_current_density_a_per_mm2
            ),
            "active_cell_count": int(value.active_cell_count),
            "island_count": int(value.island_count),
            "island_cell_count": int(value.island_cell_count),
            "via_currents": [
                serialize_solver_result(vc, include_fields=include_fields)
                for vc in value.via_currents
            ],
            "hotspots": [
                serialize_solver_result(hs, include_fields=include_fields)
                for hs in value.hotspots
            ],
            "solver_used": value.solver_used,
            "residual_norm": _json_safe_float(value.residual_norm),
            "reference_voltage_v": _json_safe_float(value.reference_voltage_v),
            "skipped_sinks": list(value.skipped_sinks),
            "sink_voltages_v": {
                str(k): _json_safe_float(v) for k, v in value.sink_voltages_v.items()
            },
            "dc_reference": dc_reference(value),
        }
        if include_fields:
            out["x_coords_mm"] = _ndarray_to_json(value.x_coords_mm)
            out["y_coords_mm"] = _ndarray_to_json(value.y_coords_mm)
            out["voltage_v"] = _ndarray_to_json(value.voltage_v)
            out["current_density_a_per_mm2"] = _ndarray_to_json(value.current_density_a_per_mm2)
            if value.current_density_x_a_per_mm2 is not None:
                out["current_density_x_a_per_mm2"] = _ndarray_to_json(
                    value.current_density_x_a_per_mm2
                )
            if value.current_density_y_a_per_mm2 is not None:
                out["current_density_y_a_per_mm2"] = _ndarray_to_json(
                    value.current_density_y_a_per_mm2
                )
            out["joule_power_map_w"] = _ndarray_to_json(value.joule_power_map_w)
        return out
    if isinstance(value, DeviceThermalResult):
        out_dev: dict[str, Any] = {
            "refdes": value.refdes,
            "layer": value.layer,
            "power_w": _json_safe_float(value.power_w),
            "board_temp_c": _json_safe_float(value.board_temp_c),
            "junction_temp_c": (
                _json_safe_float(value.junction_temp_c)
                if value.junction_temp_c is not None else None
            ),
            "tj_max_c": None if value.tj_max_c is None else _json_safe_float(value.tj_max_c),
            "margin_c": None if value.margin_c is None else _json_safe_float(value.margin_c),
            "over_temp": bool(value.over_temp),
            "heat_to_board_w": _json_safe_float(value.heat_to_board_w),
            "heat_to_top_w": _json_safe_float(value.heat_to_top_w),
            "heat_to_board_ratio": _json_safe_float(value.heat_to_board_ratio),
            "model_kind": value.model_kind,
            "network_topology": value.network_topology,
        }
        for opt_key in (
            "case_top_temp_c",
            "heat_to_epad_w",
            "heat_to_leads_w",
            "heat_to_balls_inner_w",
            "heat_to_balls_outer_w",
            "psi_jt_implied_c_per_w",
            "psi_jb_implied_c_per_w",
            "psi_jt_spec_c_per_w",
            "psi_jb_spec_c_per_w",
            "energy_balance_rel_err",
        ):
            opt_val = getattr(value, opt_key, None)
            if opt_val is not None:
                out_dev[opt_key] = _json_safe_float(opt_val)
        return out_dev
    if isinstance(value, Thermal25DResult):
        out = {
            "layer_names": list(value.layer_names),
            "layer_z_mm": [float(v) for v in value.layer_z_mm],
            "grid_shape": [int(d) for d in value.temperature_c.shape],
            "dx_mm": _json_safe_float(value.dx_mm),
            "dy_mm": _json_safe_float(value.dy_mm),
            "ambient_temp_c": _json_safe_float(value.ambient_temp_c),
            "total_power_w": _json_safe_float(value.total_power_w),
            "peak_temp_c": _json_safe_float(value.peak_temp_c),
            "peak_temp_rise_c": _json_safe_float(value.peak_temp_rise_c),
            "mean_temp_c": _json_safe_float(value.mean_temp_c),
            "hotspots": [
                serialize_solver_result(hs, include_fields=include_fields)
                for hs in value.hotspots
            ],
            "solver_used": value.solver_used,
            "residual_norm": _json_safe_float(value.residual_norm),
            "radiation_iterations": int(value.radiation_iterations),
            "boundary_converged": bool(value.boundary_converged),
            "ambient_heat_w": _json_safe_float(value.ambient_heat_w),
            "face_convection_heat_w": _json_safe_float(value.face_convection_heat_w),
            "face_radiation_heat_w": _json_safe_float(value.face_radiation_heat_w),
            "edge_heat_w": _json_safe_float(value.edge_heat_w),
            "board_sink_heat_w": _json_safe_float(value.board_sink_heat_w),
            "top_package_heat_w": _json_safe_float(value.top_package_heat_w),
            "heat_balance_error_w": _json_safe_float(value.heat_balance_error_w),
            "device_results": [
                serialize_solver_result(dr, include_fields=include_fields)
                for dr in value.device_results
            ],
        }
        if include_fields:
            out["x_coords_mm"] = _ndarray_to_json(value.x_coords_mm)
            out["y_coords_mm"] = _ndarray_to_json(value.y_coords_mm)
            out["temperature_c"] = _ndarray_to_json(value.temperature_c)
            if value.peak_map_c is not None:
                out["peak_map_c"] = _ndarray_to_json(value.peak_map_c)
            out["temp_rise_c"] = _ndarray_to_json(value.temp_rise_c)
            out["power_map_w"] = _ndarray_to_json(value.power_map_w)
        return out
    if isinstance(value, CoupledElectroThermal25DResult):
        return {
            "converged": bool(value.converged),
            "thermal_runaway_risk": bool(value.thermal_runaway_risk),
            "iterations": int(value.iterations),
            "ambient_temp_c": _json_safe_float(value.ambient_temp_c),
            "peak_temp_c": _json_safe_float(value.peak_temp_c),
            "peak_temp_rise_c": _json_safe_float(value.peak_temp_rise_c),
            "joule_power_w": _json_safe_float(value.joule_power_w),
            "device_power_w": _json_safe_float(value.device_power_w),
            "total_power_w": _json_safe_float(value.total_power_w),
            "thermal_result": serialize_solver_result(
                value.thermal_result, include_fields=include_fields
            ),
            "cold_dc": value.cold_dc,
            "final_ir_result": serialize_solver_result(
                value.final_ir_result, include_fields=include_fields
            ),
            "via_check": serialize_solver_result(value.via_check, include_fields=include_fields),
            "trace": [
                serialize_solver_result(it, include_fields=include_fields) for it in value.trace
            ],
        }
    if isinstance(value, (BoardReturnPathReport, ReturnPathCheckResult)):
        out = {
            f.name: serialize_solver_result(getattr(value, f.name), include_fields=include_fields)
            for f in fields(value)
        }
        out["passed"] = bool(value.passed)
        if isinstance(value, BoardReturnPathReport):
            out["total_crossings"] = int(value.total_crossings)
        return out
    if is_dataclass(value) and not isinstance(value, type):
        return {
            f.name: serialize_solver_result(getattr(value, f.name), include_fields=include_fields)
            for f in fields(value)
        }
    if isinstance(value, Mapping):
        return {
            (f"{k[0]}->{k[1]}" if isinstance(k, tuple) and len(k) == 2 else str(k)): (
                serialize_solver_result(v, include_fields=include_fields)
            )
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [serialize_solver_result(item, include_fields=include_fields) for item in value]
    raise TypeError(f"Value of type {type(value).__name__} is not JSON-serializable.")


# ---------------------------------------------------------------------------
# Built-in Thin Solver Plugin Adapters
# ---------------------------------------------------------------------------


class DcIr25DPlugin:
    """Thin plugin adapter exposing 2.5D DC IR-Drop solver actions."""

    _METADATA = PluginMetadata(
        id="dc_ir_25d",
        version="1.0.0",
        display_name="2.5D Multi-Layer DC IR-Drop Solver",
    )

    @property
    def metadata(self) -> PluginMetadata:
        return self._METADATA

    def execute(self, action: str, payload: Mapping[str, Any]) -> Any:
        if action == "safe_current_envelope":
            from eprjphys.core.dc_precheck import EnvelopeSpec
            from eprjphys.solvers.safe_current_envelope import solve_safe_current_envelope

            return solve_safe_current_envelope(
                _coerce_board(payload["board"]), EnvelopeSpec.from_dict(payload["spec"])
            )
        if action in ("solve_from_board", "solve"):
            board = _coerce_board(payload.get("board"))
            bounds = payload.get("bounds_mm")
            bounds_tuple = None if bounds is None else tuple(float(v) for v in bounds)
            return solve_dc_ir_from_board(
                board=board,
                net=str(payload["net"]),
                sources=_coerce_terminals(payload.get("sources")),
                sinks=_coerce_terminals(payload.get("sinks")),
                source_refs=tuple(payload.get("source_refs", ())),
                sink_refs=tuple(payload.get("sink_refs", ())),
                sink_currents=payload.get("sink_currents"),
                sink_weights=payload.get("sink_weights"),
                v_source=float(payload.get("v_source", 3.3)),
                total_current_a=(
                    None
                    if payload.get("total_current_a") is None
                    else float(payload["total_current_a"])
                ),
                dx_mm=float(payload.get("dx_mm", 0.5)),
                dy_mm=float(payload.get("dy_mm", payload.get("dx_mm", 0.5))),
                bounds_mm=bounds_tuple,  # type: ignore[arg-type]
                temp_c=float(payload.get("temp_c", 25.0)),
                subtract_foreign_via_antipads=bool(
                    payload.get("subtract_foreign_via_antipads", True)
                ),
                antipad_clearance_mm=float(payload.get("antipad_clearance_mm", 0.1)),
                default_board_thickness_mm=float(payload.get("default_board_thickness_mm", 1.6)),
                top_n_hotspots=int(payload.get("top_n_hotspots", 10)),
                max_grid_cells=int(payload.get("max_grid_cells", 500_000)),
                auto_coarsen=bool(payload.get("auto_coarsen", False)),
                solver=str(payload.get("solver", "auto")),
                ignore_disconnected_sinks=bool(payload.get("ignore_disconnected_sinks", False)),
            )
        if action == "solve_25d":
            raw_layers = payload.get("layers", ())
            layers: list[LayerCopperSpec] = []
            for item in raw_layers:
                if isinstance(item, LayerCopperSpec):
                    layers.append(item)
                elif isinstance(item, Mapping):
                    layers.append(
                        LayerCopperSpec(
                            name=str(item["name"]),
                            thickness_m=float(item["thickness_m"]),
                            polygons=tuple(item.get("polygons", ())),
                            traces=tuple(item.get("traces", ())),
                            antipads=tuple(item.get("antipads", ())),
                            z_mm=None if item.get("z_mm") is None else float(item["z_mm"]),
                        )
                    )
                else:
                    raise PluginActionError(
                        f"Invalid layer spec type: {type(item).__name__}.",
                        error_code="PLUGIN_PAYLOAD_INVALID",
                    )
            raw_vias = payload.get("vias", ())
            vias: list[Any] = []
            for item in raw_vias:
                if isinstance(item, (ViaSpec, Via)):
                    vias.append(item)
                elif isinstance(item, Mapping):
                    vias.append(
                        ViaSpec(
                            x_mm=float(item["x_mm"]),
                            y_mm=float(item["y_mm"]),
                            drill_mm=float(item["drill_mm"]),
                            start_layer=str(item["start_layer"]),
                            end_layer=str(item["end_layer"]),
                            pad_mm=float(item.get("pad_mm", 0.0)),
                            plating_m=float(item.get("plating_m", 20.0e-6)),
                            barrel_length_m=(
                                None
                                if item.get("barrel_length_m") is None
                                else float(item["barrel_length_m"])
                            ),
                            via_id=str(item.get("via_id", "")),
                            net=str(item.get("net", "")),
                        )
                    )
                else:
                    raise PluginActionError(
                        f"Invalid via spec type: {type(item).__name__}.",
                        error_code="PLUGIN_PAYLOAD_INVALID",
                    )
            bounds = payload.get("bounds_mm")
            bounds_tuple = None if bounds is None else tuple(float(v) for v in bounds)
            return solve_dc_ir_25d(
                layers=layers,
                sources=_coerce_terminals(payload.get("sources")) or [],
                sinks=_coerce_terminals(payload.get("sinks")) or [],
                vias=vias,
                dx_mm=float(payload.get("dx_mm", 0.5)),
                dy_mm=float(payload.get("dy_mm", payload.get("dx_mm", 0.5))),
                bounds_mm=bounds_tuple,  # type: ignore[arg-type]
                temp_c=float(payload.get("temp_c", 25.0)),
                default_board_thickness_mm=float(payload.get("default_board_thickness_mm", 1.6)),
                top_n_hotspots=int(payload.get("top_n_hotspots", 10)),
                max_grid_cells=int(payload.get("max_grid_cells", 500_000)),
                auto_coarsen=bool(payload.get("auto_coarsen", False)),
                solver=str(payload.get("solver", "auto")),
                ignore_disconnected_sinks=bool(payload.get("ignore_disconnected_sinks", False)),
            )
        raise PluginActionError(f"Unsupported action {action!r} for plugin 'dc_ir_25d'.")


class Thermal25DPlugin:
    """Thin plugin adapter exposing 2.5D thermal and coupled electro-thermal solver actions."""

    _METADATA = PluginMetadata(
        id="thermal_25d",
        version="1.0.0",
        display_name="2.5D Anisotropic Thermal & Coupled Electro-Thermal Solver",
    )

    @property
    def metadata(self) -> PluginMetadata:
        return self._METADATA

    def execute(self, action: str, payload: Mapping[str, Any]) -> Any:
        if action in ("solve_coupled_from_board", "solve_from_board", "solve"):
            board = _coerce_board(payload.get("board"))
            bounds = payload.get("bounds_mm")
            bounds_tuple = None if bounds is None else tuple(float(v) for v in bounds)
            return solve_coupled_electro_thermal_from_board(
                board=board,
                net=str(payload["net"]),
                sources=_coerce_terminals(payload.get("sources")),
                sinks=_coerce_terminals(payload.get("sinks")),
                source_refs=tuple(payload.get("source_refs", ())),
                sink_refs=tuple(payload.get("sink_refs", ())),
                sink_currents=payload.get("sink_currents"),
                sink_weights=payload.get("sink_weights"),
                v_source=float(payload.get("v_source", 3.3)),
                total_current_a=(
                    None
                    if payload.get("total_current_a") is None
                    else float(payload["total_current_a"])
                ),
                heat_sources=_coerce_heat_sources(payload.get("heat_sources", ())),
                extra_thermal_vias=_coerce_thermal_vias(payload.get("extra_thermal_vias", ())),
                include_board_outline=bool(payload.get("include_board_outline", True)),
                edge_cooling=(
                    None
                    if payload.get("edge_cooling") is None
                    else bool(payload["edge_cooling"])
                ),
                include_connector_sinks=bool(payload.get("include_connector_sinks", True)),
                connector_cooling=(
                    None
                    if payload.get("connector_cooling") is None
                    else bool(payload["connector_cooling"])
                ),
                connector_conductance_w_per_k=payload.get("connector_conductance_w_per_k"),
                dx_mm=float(payload.get("dx_mm", 0.5)),
                dy_mm=float(payload.get("dy_mm", payload.get("dx_mm", 0.5))),
                bounds_mm=bounds_tuple,  # type: ignore[arg-type]
                ambient_temp_c=float(payload.get("ambient_temp_c", 25.0)),
                materials=_coerce_materials(payload.get("materials")),
                default_board_thickness_mm=float(payload.get("default_board_thickness_mm", 1.6)),
                damping=float(payload.get("damping", 0.7)),
                tol_c=float(payload.get("tol_c", 1.0e-2)),
                max_iter=int(payload.get("max_iter", 30)),
                max_safe_temp_c=float(payload.get("max_safe_temp_c", 250.0)),
                top_n_hotspots=int(payload.get("top_n_hotspots", 10)),
                max_grid_cells=int(payload.get("max_grid_cells", 500_000)),
                auto_coarsen=bool(payload.get("auto_coarsen", False)),
                solver=str(payload.get("solver", "auto")),
                ignore_disconnected_sinks=bool(payload.get("ignore_disconnected_sinks", False)),
            )
        if action == "solve_thermal_25d":
            raw_layers = payload.get("layers", ())
            layers: list[ThermalLayerSpec] = []
            for item in raw_layers:
                if isinstance(item, ThermalLayerSpec):
                    layers.append(item)
                elif isinstance(item, Mapping):
                    fill = item.get("copper_fill", 0.2)
                    copper_fill = (
                        np.asarray(fill, dtype=np.float64)
                        if isinstance(fill, (list, tuple, np.ndarray))
                        else float(fill)
                    )
                    layers.append(
                        ThermalLayerSpec(
                            name=str(item["name"]),
                            copper_thickness_m=float(item["copper_thickness_m"]),
                            copper_fill=copper_fill,
                            z_mm=None if item.get("z_mm") is None else float(item["z_mm"]),
                            k_cu_w_per_mk=(
                                None
                                if item.get("k_cu_w_per_mk") is None
                                else float(item["k_cu_w_per_mk"])
                            ),
                            k_diel_xy_w_per_mk=(
                                None
                                if item.get("k_diel_xy_w_per_mk") is None
                                else float(item["k_diel_xy_w_per_mk"])
                            ),
                            k_diel_z_w_per_mk=(
                                None
                                if item.get("k_diel_z_w_per_mk") is None
                                else float(item["k_diel_z_w_per_mk"])
                            ),
                        )
                    )
                else:
                    raise PluginActionError(
                        f"Invalid thermal layer spec type: {type(item).__name__}.",
                        error_code="PLUGIN_PAYLOAD_INVALID",
                    )
            x_coords = np.asarray(payload["x_coords_mm"], dtype=np.float64)
            y_coords = np.asarray(payload["y_coords_mm"], dtype=np.float64)
            joule_map = payload.get("joule_power_map_w")
            return solve_thermal_25d(
                layers=layers,
                x_coords_mm=x_coords,
                y_coords_mm=y_coords,
                dx_mm=float(payload["dx_mm"]),
                dy_mm=float(payload.get("dy_mm", payload["dx_mm"])),
                joule_power_map_w=(
                    None if joule_map is None else np.asarray(joule_map, dtype=np.float64)
                ),
                heat_sources=_coerce_heat_sources(payload.get("heat_sources", ())),
                thermal_vias=_coerce_thermal_vias(payload.get("thermal_vias", ())),
                ambient_temp_c=float(payload.get("ambient_temp_c", 25.0)),
                materials=_coerce_materials(payload.get("materials")),
                default_board_thickness_mm=float(payload.get("default_board_thickness_mm", 1.6)),
                top_n_hotspots=int(payload.get("top_n_hotspots", 10)),
                max_grid_cells=int(payload.get("max_grid_cells", 500_000)),
                solver=str(payload.get("solver", "auto")),
            )
        raise PluginActionError(f"Unsupported action {action!r} for plugin 'thermal_25d'.")


class ReturnPathPlugin:
    """Thin plugin adapter exposing high-speed return-path pre-check actions."""

    _METADATA = PluginMetadata(
        id="return_path",
        version="1.0.0",
        display_name="High-Speed Trace Return-Path Pre-Check Solver",
    )

    @property
    def metadata(self) -> PluginMetadata:
        return self._METADATA

    def execute(self, action: str, payload: Mapping[str, Any]) -> Any:
        if action in ("scan_board", "solve"):
            board = _coerce_board(payload.get("board"))
            hs_nets = payload.get("high_speed_nets")
            return scan_board_return_paths(
                board=board,
                high_speed_nets=None if hs_nets is None else tuple(str(n) for n in hs_nets),
                min_gap_mm=float(payload.get("min_gap_mm", 0.05)),
                max_transition_via_dist_mm=float(
                    payload.get("max_transition_via_dist_mm", 2.5)
                ),
                require_all_stripline_refs=bool(payload.get("require_all_stripline_refs", False)),
                merge_radius_mm=float(payload.get("merge_radius_mm", 3.0)),
            )
        if action == "check_trace":
            trace_coords = [_pt_from_seq(p) for p in payload["trace_coords_mm"]]
            ref_polys = [
                [_pt_from_seq(p) for p in poly] for poly in payload.get("ref_polygons_mm", ())
            ]
            ref_cutouts = [
                [_pt_from_seq(p) for p in cut] for cut in payload.get("ref_cutouts_mm", ())
            ]
            return check_trace_return_path(
                trace_coords_mm=trace_coords,
                ref_polygons_mm=ref_polys,
                ref_cutouts_mm=ref_cutouts,
                net_name=str(payload.get("net_name", "")),
                layer_name=str(payload.get("layer_name", "TopLayer")),
                ref_layer_name=str(payload.get("ref_layer_name", "Inner1_GND")),
                min_gap_mm=float(payload.get("min_gap_mm", 0.05)),
            )
        raise PluginActionError(f"Unsupported action {action!r} for plugin 'return_path'.")


EXTERNAL_CASE_SCHEMA_VERSION: str = "1.0.0"
EXTERNAL_REFERENCE_SCHEMA_VERSION: str = "1.0.0"
SUPPORTED_EXTERNAL_SOLVERS: tuple[str, ...] = (
    "generic",
    "fem_dc_3d",
    "fem_thermal_3d",
    "elmer",
    "openems",
    "ngspice",
)
SUPPORTED_REFERENCE_DOMAINS: tuple[str, ...] = (
    "dc_ir",
    "via_current",
    "thermal",
    "thermal_steady",
    "thermal_2r_analytical",
    "coupled",
    "impedance",
    "em",
    "return_path",
    "pdn",
    "generic",
)

_SOLVER_RECOMMENDED_FORMATS: dict[str, str] = {
    "generic": "json",
    "fem_dc_3d": "json_fem_dc",
    "fem_thermal_3d": "json_fem_thermal",
    "elmer": "elmer_sif",
    "openems": "openems_csxcad",
    "ngspice": "spice_netlist",
}


def _require_finite_number(value: Any, *, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PluginActionError(
            f"Field {field_name!r} must be a finite number, got {type(value).__name__}.",
            error_code="PLUGIN_PAYLOAD_INVALID",
        )
    fval = float(value)
    if not math.isfinite(fval):
        raise PluginActionError(
            f"Field {field_name!r} must be finite, got {value!r}.",
            error_code="PLUGIN_PAYLOAD_INVALID",
        )
    return fval


def _optional_finite_number(value: Any, *, field_name: str) -> float | None:
    if value is None:
        return None
    return _require_finite_number(value, field_name=field_name)


def _normalize_intent_dict(raw_intent: Any) -> dict[str, Any] | None:
    if raw_intent is None:
        return None
    if isinstance(raw_intent, PowerIntent):
        return {
            "ambient_temp_c": float(raw_intent.ambient_temp_c),
            "stackup_preset": raw_intent.stackup_preset,
            "ground_nets": list(raw_intent.ground_nets),
            "rails": [
                {
                    "net": r.net,
                    "nominal_voltage_v": r.nominal_voltage_v,
                    "max_current_a": r.max_current_a,
                    "source_refs": list(r.source_refs),
                    "load_refs": list(r.load_refs),
                    "sink_currents": dict(r.sink_currents),
                    "return_gnd_net": r.return_gnd_net,
                }
                for r in raw_intent.rails
            ],
            "devices": [
                {
                    "refdes": d.refdes,
                    "dissipation_w": d.dissipation_w,
                    "theta_ja_c_per_w": d.theta_ja_c_per_w,
                    "theta_jb_c_per_w": d.theta_jb_c_per_w,
                    "theta_jc_c_per_w": d.theta_jc_c_per_w,
                    "heatsink_rth_c_per_w": d.heatsink_rth_c_per_w,
                    "tj_max_c": d.tj_max_c,
                    "package_family": d.package_family,
                    "layer": d.layer,
                }
                for d in raw_intent.devices
            ],
        }
    if isinstance(raw_intent, Mapping):
        return dict(raw_intent)
    raise PluginActionError(
        f"Payload 'intent' must be a PowerIntent or mapping, got {type(raw_intent).__name__}.",
        error_code="PLUGIN_PAYLOAD_INVALID",
    )


def _export_external_case(payload: Mapping[str, Any]) -> dict[str, Any]:
    board = _coerce_board(payload.get("board"))
    raw_solver = payload.get("target_solver", "generic")
    if not isinstance(raw_solver, str) or not raw_solver.strip():
        raise PluginActionError(
            "Payload 'target_solver' must be a non-empty string.",
            error_code="PLUGIN_PAYLOAD_INVALID",
        )
    target_solver = raw_solver.strip().lower()
    if target_solver not in SUPPORTED_EXTERNAL_SOLVERS:
        raise PluginActionError(
            f"Unsupported target_solver {raw_solver!r}; expected one of "
            f"{', '.join(SUPPORTED_EXTERNAL_SOLVERS)}.",
            error_code="PLUGIN_PAYLOAD_INVALID",
        )

    raw_net = payload.get("net")
    if raw_net is not None and not isinstance(raw_net, str):
        raise PluginActionError(
            f"Payload 'net' must be a string or None, got {type(raw_net).__name__}.",
            error_code="PLUGIN_PAYLOAD_INVALID",
        )
    target_net = raw_net.strip() if isinstance(raw_net, str) and raw_net.strip() else None

    intent_dict = _normalize_intent_dict(payload.get("intent"))
    default_ambient = 25.0
    if intent_dict is not None and intent_dict.get("ambient_temp_c") is not None:
        default_ambient = _require_finite_number(
            intent_dict["ambient_temp_c"], field_name="intent.ambient_temp_c"
        )
    ambient_temp_c = (
        default_ambient
        if payload.get("ambient_temp_c") is None
        else _require_finite_number(payload["ambient_temp_c"], field_name="ambient_temp_c")
    )

    raw_case_id = payload.get("case_id")
    if raw_case_id is not None:
        if not isinstance(raw_case_id, str) or not raw_case_id.strip():
            raise PluginActionError(
                "Payload 'case_id' must be a non-empty string when provided.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
        case_id = raw_case_id.strip()
    elif target_net is not None:
        case_id = f"{board.name}:{target_net}:{target_solver}"
    else:
        case_id = f"{board.name}:{target_solver}"

    # Stackup summary (ordered deterministically)
    ordered_stackup = sorted(board.stackup, key=lambda layer: (layer.index, layer.name))
    stackup_preset = board.stackup_preset
    if stackup_preset is None and intent_dict is not None:
        raw_preset = intent_dict.get("stackup_preset")
        if isinstance(raw_preset, str) and raw_preset.strip():
            stackup_preset = raw_preset.strip()
    total_thickness_m = sum(float(layer.thickness_m) for layer in ordered_stackup)
    copper_stackup = [layer for layer in ordered_stackup if layer.kind == "copper"]

    stackup_layers_out = [
        {
            "name": layer.name,
            "index": int(layer.index),
            "kind": layer.kind,
            "thickness_m": _json_safe_float(layer.thickness_m),
            "material": layer.material,
            "layer_id": layer.layer_id,
            "permittivity": (
                None if layer.permittivity is None else _json_safe_float(layer.permittivity)
            ),
            "loss_tangent": (
                None if layer.loss_tangent is None else _json_safe_float(layer.loss_tangent)
            ),
            "thermal_k_xy_w_per_mk": (
                None
                if layer.thermal_k_xy_w_per_mk is None
                else _json_safe_float(layer.thermal_k_xy_w_per_mk)
            ),
            "thermal_k_z_w_per_mk": (
                None
                if layer.thermal_k_z_w_per_mk is None
                else _json_safe_float(layer.thermal_k_z_w_per_mk)
            ),
        }
        for layer in ordered_stackup
    ]

    # Copper layer summary
    copper_layers_out: list[dict[str, Any]] = []
    for layer in copper_stackup:
        lname = layer.name
        layer_polys = [p for p in board.polygons if p.layer == lname]
        layer_traces = [t for t in board.traces if t.layer == lname]
        layer_pours = [p for p in board.pours if p.layer == lname]
        layer_pads = [p for p in board.pads if p.layer == lname]
        layer_nets = sorted(
            {
                n
                for n in (
                    *(p.net for p in layer_polys),
                    *(t.net for t in layer_traces),
                    *(p.net for p in layer_pours),
                    *(p.net for p in layer_pads),
                )
                if n
            }
        )
        copper_layers_out.append(
            {
                "name": lname,
                "index": int(layer.index),
                "thickness_m": _json_safe_float(layer.thickness_m),
                "material": layer.material,
                "polygon_count": len(layer_polys),
                "trace_count": len(layer_traces),
                "pour_count": len(layer_pours),
                "pad_count": len(layer_pads),
                "nets": layer_nets,
            }
        )

    # Index rails from intent by net
    rail_by_net: dict[str, Mapping[str, Any]] = {}
    if intent_dict is not None:
        raw_rails = intent_dict.get("rails", ())
        if isinstance(raw_rails, Sequence) and not isinstance(raw_rails, (str, bytes)):
            for rail in raw_rails:
                if isinstance(rail, Mapping) and rail.get("net"):
                    rail_by_net[str(rail["net"])] = rail

    # Collect net names deterministically
    all_net_names: set[str] = set(board.nets.keys()) | set(rail_by_net.keys())
    all_net_names.update(p.net for p in board.pads if p.net)
    all_net_names.update(t.net for t in board.traces if t.net)
    all_net_names.update(p.net for p in board.polygons if p.net)
    all_net_names.update(v.net for v in board.vias if v.net)
    selected_nets = [target_net] if target_net is not None else sorted(all_net_names)

    net_to_refs = board.net_to_refs()
    nets_out: list[dict[str, Any]] = []
    for nname in selected_nets:
        ninfo = board.nets.get(nname)
        rail = rail_by_net.get(nname)
        entry: dict[str, Any] = {
            "name": nname,
            "is_power": bool(ninfo.is_power) if ninfo is not None else (rail is not None),
            "is_ground": bool(ninfo.is_ground) if ninfo is not None else False,
            "is_high_speed": bool(ninfo.is_high_speed) if ninfo is not None else False,
            "pad_count": sum(1 for p in board.pads if p.net == nname),
            "via_count": sum(1 for v in board.vias if v.net == nname),
            "trace_count": sum(1 for t in board.traces if t.net == nname),
            "polygon_count": sum(1 for p in board.polygons if p.net == nname),
            "refs": list(net_to_refs.get(nname, ())),
        }
        if rail is not None:
            entry["nominal_voltage_v"] = _optional_finite_number(
                rail.get("nominal_voltage_v"), field_name=f"intent.rails[{nname}].nominal_voltage_v"
            )
            entry["max_current_a"] = _optional_finite_number(
                rail.get("max_current_a"), field_name=f"intent.rails[{nname}].max_current_a"
            )
            entry["source_refs"] = sorted(str(r) for r in rail.get("source_refs", ()))
            entry["load_refs"] = sorted(str(r) for r in rail.get("load_refs", ()))
            entry["return_gnd_net"] = (
                None if rail.get("return_gnd_net") is None else str(rail["return_gnd_net"])
            )
        nets_out.append(entry)

    # Terminals (from intent rails + board pads)
    comp_by_ref = {comp.refdes: comp for comp in board.components}
    terminals_out: list[dict[str, Any]] = []
    seen_terminal_keys: set[tuple[str, str, str]] = set()
    for nname in selected_nets:
        rail = rail_by_net.get(nname)
        net_pads = [p for p in board.pads if p.net == nname]
        if rail is not None:
            v_nom = _optional_finite_number(
                rail.get("nominal_voltage_v"), field_name=f"intent.rails[{nname}].nominal_voltage_v"
            )
            max_i = _optional_finite_number(
                rail.get("max_current_a"), field_name=f"intent.rails[{nname}].max_current_a"
            )
            sink_currents = rail.get("sink_currents") or {}
            src_refs = sorted(str(r) for r in rail.get("source_refs", ()))
            load_refs = sorted(str(r) for r in rail.get("load_refs", ()))

            for role, refs in (("source", src_refs), ("sink", load_refs)):
                for ref in refs:
                    ref_pads = [p for p in net_pads if p.refdes == ref]
                    comp = comp_by_ref.get(ref)
                    if ref_pads:
                        cx = sum(p.x_mm for p in ref_pads) / len(ref_pads)
                        cy = sum(p.y_mm for p in ref_pads) / len(ref_pads)
                        layer_name = sorted(p.layer for p in ref_pads)[0]
                    elif comp is not None:
                        cx, cy = comp.x_mm, comp.y_mm
                        layer_name = comp.layer
                    else:
                        cx, cy = 0.0, 0.0
                        layer_name = copper_stackup[0].name if copper_stackup else "TopLayer"
                    current_a: float | None = None
                    if role == "sink":
                        if isinstance(sink_currents, Mapping) and ref in sink_currents:
                            current_a = _require_finite_number(
                                sink_currents[ref],
                                field_name=f"intent.rails[{nname}].sink_currents[{ref}]",
                            )
                        elif max_i is not None and load_refs:
                            current_a = max_i / len(load_refs)
                    terminals_out.append(
                        {
                            "net": nname,
                            "refdes": ref,
                            "role": role,
                            "layer": layer_name,
                            "x_mm": _json_safe_float(cx),
                            "y_mm": _json_safe_float(cy),
                            "voltage_v": v_nom if role == "source" else None,
                            "current_a": None if current_a is None else _json_safe_float(current_a),
                            "pad_count": len(ref_pads),
                        }
                    )
                    seen_terminal_keys.add((nname, role, ref))
        else:
            # Group pads by refdes on this net when no explicit rail intent exists
            pads_by_ref: dict[str, list[Pad]] = {}
            for pad in net_pads:
                pads_by_ref.setdefault(pad.refdes, []).append(pad)
            for ref in sorted(pads_by_ref):
                if (nname, "pad", ref) in seen_terminal_keys:
                    continue
                ref_pads = pads_by_ref[ref]
                cx = sum(p.x_mm for p in ref_pads) / len(ref_pads)
                cy = sum(p.y_mm for p in ref_pads) / len(ref_pads)
                layer_name = sorted(p.layer for p in ref_pads)[0]
                terminals_out.append(
                    {
                        "net": nname,
                        "refdes": ref,
                        "role": "pad",
                        "layer": layer_name,
                        "x_mm": _json_safe_float(cx),
                        "y_mm": _json_safe_float(cy),
                        "voltage_v": None,
                        "current_a": None,
                        "pad_count": len(ref_pads),
                    }
                )
    terminals_out.sort(
        key=lambda t: (
            str(t["net"]),
            str(t["role"]),
            str(t["refdes"]),
            str(t["layer"]),
            float(t["x_mm"] or 0.0),
            float(t["y_mm"] or 0.0),
        )
    )

    # Vias (filtered to target_net when specified, sorted deterministically)
    selected_vias = (
        [v for v in board.vias if v.net == target_net]
        if target_net is not None
        else list(board.vias)
    )
    selected_vias.sort(
        key=lambda v: (v.net, v.x_mm, v.y_mm, v.start_layer, v.end_layer, v.drill_mm)
    )
    vias_out = [
        {
            "net": via.net,
            "x_mm": _json_safe_float(via.x_mm),
            "y_mm": _json_safe_float(via.y_mm),
            "drill_mm": _json_safe_float(via.drill_mm),
            "pad_mm": _json_safe_float(via.pad_mm),
            "start_layer": via.start_layer,
            "end_layer": via.end_layer,
            "plating_m": _json_safe_float(via.plating_m),
            "is_tht_pad": bool(via.is_tht_pad),
        }
        for via in selected_vias
    ]

    # 2R device thermal specs (merged from intent.devices + optional payload["devices"])
    merged_devices: dict[str, dict[str, Any]] = {}

    def _ingest_device_entry(item: Any) -> None:
        if isinstance(item, DevicePowerIntent):
            ref = item.refdes.strip()
            rec: dict[str, Any] = {
                "refdes": ref,
                "layer": item.layer,
                "package_family": item.package_family,
                "dissipation_w": item.dissipation_w,
                "theta_jb_c_per_w": item.theta_jb_c_per_w,
                "theta_jc_c_per_w": item.theta_jc_c_per_w,
                "theta_ja_c_per_w": item.theta_ja_c_per_w,
                "heatsink_rth_c_per_w": item.heatsink_rth_c_per_w,
                "tj_max_c": item.tj_max_c,
            }
        elif isinstance(item, HeatSourceSpec):
            ref = item.name.strip()
            rec = {
                "refdes": ref,
                "layer": item.layer,
                "package_family": None,
                "dissipation_w": item.power_w,
                "theta_jb_c_per_w": item.theta_jb_c_per_w,
                "theta_jc_c_per_w": item.theta_jc_c_per_w,
                "theta_ja_c_per_w": item.theta_ja_c_per_w,
                "heatsink_rth_c_per_w": item.heatsink_rth_c_per_w,
                "tj_max_c": item.tj_max_c,
            }
        elif isinstance(item, Mapping):
            raw_ref = item.get("refdes") or item.get("name")
            if not isinstance(raw_ref, str) or not raw_ref.strip():
                raise PluginActionError(
                    "Each device entry must include a non-empty 'refdes' (or 'name').",
                    error_code="PLUGIN_PAYLOAD_INVALID",
                )
            ref = raw_ref.strip()
            power_raw = (
                item.get("dissipation_w")
                if item.get("dissipation_w") is not None
                else item.get("power_w")
            )
            rec = {
                "refdes": ref,
                "layer": None if item.get("layer") is None else str(item["layer"]),
                "package_family": (
                    None if item.get("package_family") is None else str(item["package_family"])
                ),
                "dissipation_w": _optional_finite_number(
                    power_raw, field_name=f"devices[{ref}].dissipation_w"
                ),
                "theta_jb_c_per_w": _optional_finite_number(
                    item.get("theta_jb_c_per_w", item.get("theta_jb")),
                    field_name=f"devices[{ref}].theta_jb_c_per_w",
                ),
                "theta_jc_c_per_w": _optional_finite_number(
                    item.get("theta_jc_c_per_w", item.get("theta_jc")),
                    field_name=f"devices[{ref}].theta_jc_c_per_w",
                ),
                "theta_ja_c_per_w": _optional_finite_number(
                    item.get("theta_ja_c_per_w", item.get("theta_ja")),
                    field_name=f"devices[{ref}].theta_ja_c_per_w",
                ),
                "heatsink_rth_c_per_w": _optional_finite_number(
                    item.get("heatsink_rth_c_per_w", item.get("heatsink_rth")),
                    field_name=f"devices[{ref}].heatsink_rth_c_per_w",
                ),
                "tj_max_c": _optional_finite_number(
                    item.get("tj_max_c"), field_name=f"devices[{ref}].tj_max_c"
                ),
            }
        else:
            raise PluginActionError(
                f"Invalid device entry type: {type(item).__name__}.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
        if ref in merged_devices:
            existing = merged_devices[ref]
            for k, v in rec.items():
                if v is not None:
                    existing[k] = v
        else:
            merged_devices[ref] = rec

    if intent_dict is not None:
        raw_intent_devs = intent_dict.get("devices", ())
        if isinstance(raw_intent_devs, Sequence) and not isinstance(raw_intent_devs, (str, bytes)):
            for dev in raw_intent_devs:
                _ingest_device_entry(dev)

    raw_extra_devs = payload.get("devices")
    if raw_extra_devs is not None:
        if not isinstance(raw_extra_devs, Sequence) or isinstance(raw_extra_devs, (str, bytes)):
            raise PluginActionError(
                "Payload 'devices' must be a sequence of device thermal specifications.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
        for dev in raw_extra_devs:
            _ingest_device_entry(dev)

    devices_2r_out: list[dict[str, Any]] = []
    for ref in sorted(merged_devices):
        rec = merged_devices[ref]
        comp = comp_by_ref.get(ref)
        footprint = comp.footprint if comp is not None else ""
        pkg_family = rec.get("package_family")
        template = (
            get_package_template(pkg_family)
            if isinstance(pkg_family, str) and pkg_family.strip()
            else None
        )
        if template is None and footprint:
            template = match_package_template(footprint)

        explicit_jb = rec.get("theta_jb_c_per_w")
        explicit_jc = rec.get("theta_jc_c_per_w")
        explicit_ja = rec.get("theta_ja_c_per_w")
        explicit_tj = rec.get("tj_max_c")
        theta_jb = (
            explicit_jb
            if explicit_jb is not None
            else (template.theta_jb_c_per_w if template is not None else None)
        )
        theta_jc = (
            explicit_jc
            if explicit_jc is not None
            else (template.theta_jc_top_c_per_w if template is not None else None)
        )
        theta_ja = (
            explicit_ja
            if explicit_ja is not None
            else (template.theta_ja_ref_c_per_w if template is not None else None)
        )
        tj_max = (
            explicit_tj
            if explicit_tj is not None
            else (template.default_tj_max_c if template is not None else None)
        )

        has_explicit = any(v is not None for v in (explicit_jb, explicit_jc, explicit_tj))
        used_template = template is not None and any(
            v is None for v in (explicit_jb, explicit_jc, explicit_tj)
        )
        if has_explicit and used_template:
            spec_source = "mixed"
        elif used_template:
            spec_source = "template"
        else:
            spec_source = "explicit"

        devices_2r_out.append(
            {
                "refdes": ref,
                "layer": rec.get("layer") or (comp.layer if comp is not None else "TopLayer"),
                "x_mm": None if comp is None else _json_safe_float(comp.x_mm),
                "y_mm": None if comp is None else _json_safe_float(comp.y_mm),
                "footprint": footprint,
                "package_family": (
                    pkg_family
                    if pkg_family
                    else (template.package_family if template is not None else None)
                ),
                "dissipation_w": (
                    None
                    if rec.get("dissipation_w") is None
                    else _json_safe_float(rec["dissipation_w"])
                ),
                "theta_jb_c_per_w": None if theta_jb is None else _json_safe_float(theta_jb),
                "theta_jc_c_per_w": None if theta_jc is None else _json_safe_float(theta_jc),
                "theta_ja_c_per_w": None if theta_ja is None else _json_safe_float(theta_ja),
                "heatsink_rth_c_per_w": (
                    None
                    if rec.get("heatsink_rth_c_per_w") is None
                    else _json_safe_float(rec["heatsink_rth_c_per_w"])
                ),
                "tj_max_c": None if tj_max is None else _json_safe_float(tj_max),
                "spec_source": spec_source,
            }
        )

    bbox = board.bounding_box_mm()
    return {
        "schema_version": EXTERNAL_CASE_SCHEMA_VERSION,
        "case_id": case_id,
        "target_solver": target_solver,
        "board": {
            "name": board.name,
            "source_eda": board.source_eda,
            "bounding_box_mm": None if bbox is None else [float(v) for v in bbox],
            "outline_exterior_mm": (
                None
                if board.outline is None
                else [_pt_to_list(pt) for pt in board.outline.exterior_mm]
            ),
            "target_net": target_net,
            "ambient_temp_c": _json_safe_float(ambient_temp_c),
        },
        "stackup": {
            "stackup_preset": stackup_preset,
            "total_thickness_m": _json_safe_float(total_thickness_m),
            "copper_layer_count": len(copper_stackup),
            "layers": stackup_layers_out,
        },
        "copper_layers": copper_layers_out,
        "nets": nets_out,
        "terminals": terminals_out,
        "vias": vias_out,
        "devices_2r": devices_2r_out,
        "solver_hints": {
            "target_solver": target_solver,
            "recommended_format": _SOLVER_RECOMMENDED_FORMATS[target_solver],
            "coordinate_system": "right_handed_y_up",
            "units": {
                "length": "mm",
                "thickness": "m",
                "temperature": "C",
                "power": "W",
                "voltage": "V",
                "current": "A",
                "thermal_resistance": "C/W",
                "thermal_conductivity": "W/(m*K)",
            },
        },
    }


def _import_external_reference(payload: Mapping[str, Any]) -> dict[str, Any]:
    ref_payload = payload.get("reference")
    if ref_payload is not None:
        if not isinstance(ref_payload, Mapping):
            raise PluginActionError(
                f"Payload 'reference' must be a mapping, got {type(ref_payload).__name__}.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
        source_map: Mapping[str, Any] = ref_payload
    else:
        source_map = payload

    raw_case_id = source_map.get("case_id")
    if not isinstance(raw_case_id, str) or not raw_case_id.strip():
        raise PluginActionError(
            "Reference payload requires a non-empty string 'case_id'.",
            error_code="PLUGIN_PAYLOAD_INVALID",
        )
    case_id = raw_case_id.strip()

    raw_domain = source_map.get("domain")
    if not isinstance(raw_domain, str) or not raw_domain.strip():
        raise PluginActionError(
            "Reference payload requires a non-empty string 'domain'.",
            error_code="PLUGIN_PAYLOAD_INVALID",
        )
    domain = raw_domain.strip().lower().replace("-", "_")
    if domain not in SUPPORTED_REFERENCE_DOMAINS:
        raise PluginActionError(
            f"Unsupported reference domain {raw_domain!r}; expected one of "
            f"{', '.join(SUPPORTED_REFERENCE_DOMAINS)}.",
            error_code="PLUGIN_PAYLOAD_INVALID",
        )

    raw_solver_source = source_map.get("solver_source")
    if not isinstance(raw_solver_source, str) or not raw_solver_source.strip():
        raise PluginActionError(
            "Reference payload requires a non-empty string 'solver_source'.",
            error_code="PLUGIN_PAYLOAD_INVALID",
        )
    solver_source = raw_solver_source.strip()

    domain_band = get_default_tolerance_band(domain)
    raw_default_rel = payload.get("default_rel_tol", source_map.get("default_rel_tol"))
    raw_default_abs = payload.get("default_abs_tol", source_map.get("default_abs_tol"))
    default_rel_pct: float | None = (
        domain_band.max_rel_err_pct
        if raw_default_rel is None
        else _require_finite_number(raw_default_rel, field_name="default_rel_tol") * 100.0
    )
    default_abs_err: float | None = (
        domain_band.max_abs_err
        if raw_default_abs is None
        else _require_finite_number(raw_default_abs, field_name="default_abs_tol")
    )
    if (default_rel_pct is not None and default_rel_pct < 0.0) or (
        default_abs_err is not None and default_abs_err < 0.0
    ):
        raise PluginActionError(
            "Tolerance values 'default_rel_tol' and 'default_abs_tol' must be non-negative.",
            error_code="PLUGIN_PAYLOAD_INVALID",
        )

    raw_metrics = source_map.get("metrics")
    if isinstance(raw_metrics, Mapping):
        if not raw_metrics:
            raise PluginActionError(
                "Reference payload requires a non-empty 'metrics' collection.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
        metric_entries: list[tuple[str, Any]] = [
            (raw_key, raw_metrics[raw_key]) for raw_key in sorted(raw_metrics, key=str)
        ]
    elif isinstance(raw_metrics, Sequence) and not isinstance(raw_metrics, (str, bytes)):
        if not raw_metrics:
            raise PluginActionError(
                "Reference payload requires a non-empty 'metrics' collection.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
        metric_entries = []
        for idx, item in enumerate(raw_metrics):
            if not isinstance(item, Mapping) or not isinstance(item.get("name"), str):
                raise PluginActionError(
                    f"List entry metrics[{idx}] must be a mapping with a string 'name'.",
                    error_code="PLUGIN_PAYLOAD_INVALID",
                )
            metric_entries.append((item["name"], item))
        metric_entries.sort(key=lambda pair: pair[0])
    else:
        raise PluginActionError(
            "Reference payload requires a non-empty mapping or list 'metrics'.",
            error_code="PLUGIN_PAYLOAD_INVALID",
        )

    raw_tols = payload.get("tolerances", source_map.get("tolerances"))
    if raw_tols is not None and not isinstance(raw_tols, Mapping):
        raise PluginActionError(
            f"Payload 'tolerances' must be a mapping, got {type(raw_tols).__name__}.",
            error_code="PLUGIN_PAYLOAD_INVALID",
        )
    raw_units = source_map.get("units")
    if raw_units is not None and not isinstance(raw_units, Mapping):
        raise PluginActionError(
            f"Reference 'units' must be a mapping, got {type(raw_units).__name__}.",
            error_code="PLUGIN_PAYLOAD_INVALID",
        )

    normalized_metrics: dict[str, float] = {}
    metric_specs: dict[str, dict[str, Any]] = {}
    ref_metrics_list: list[ReferenceMetric] = []

    for raw_key, mval in metric_entries:
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise PluginActionError(
                "All metric names in 'metrics' must be non-empty strings.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
        mkey = raw_key.strip()
        unit = ""
        if raw_units is not None and raw_units.get(mkey) is not None:
            unit = str(raw_units[mkey])
        max_rel_pct = default_rel_pct
        max_abs_err = default_abs_err

        if isinstance(mval, Mapping):
            val_field = mval.get("expected", mval.get("value", mval.get("reference")))
            ref_val = _require_finite_number(val_field, field_name=f"metrics[{mkey}].value")
            if mval.get("unit") is not None:
                unit = str(mval["unit"])
            if mval.get("rel_tol") is not None:
                max_rel_pct = (
                    _require_finite_number(mval["rel_tol"], field_name=f"metrics[{mkey}].rel_tol")
                    * 100.0
                )
            if mval.get("abs_tol") is not None:
                max_abs_err = _require_finite_number(
                    mval["abs_tol"], field_name=f"metrics[{mkey}].abs_tol"
                )
            tol_nested = mval.get("tolerance")
            if isinstance(tol_nested, Mapping):
                if tol_nested.get("max_rel_err_pct") is not None:
                    max_rel_pct = _require_finite_number(
                        tol_nested["max_rel_err_pct"],
                        field_name=f"metrics[{mkey}].tolerance.max_rel_err_pct",
                    )
                if tol_nested.get("max_abs_err") is not None:
                    max_abs_err = _require_finite_number(
                        tol_nested["max_abs_err"],
                        field_name=f"metrics[{mkey}].tolerance.max_abs_err",
                    )
        else:
            ref_val = _require_finite_number(mval, field_name=f"metrics[{mkey}]")

        if raw_tols is not None and mkey in raw_tols:
            tol_override = raw_tols[mkey]
            if isinstance(tol_override, Mapping):
                if tol_override.get("rel_tol") is not None:
                    max_rel_pct = (
                        _require_finite_number(
                            tol_override["rel_tol"], field_name=f"tolerances[{mkey}].rel_tol"
                        )
                        * 100.0
                    )
                if tol_override.get("max_rel_err_pct") is not None:
                    max_rel_pct = _require_finite_number(
                        tol_override["max_rel_err_pct"],
                        field_name=f"tolerances[{mkey}].max_rel_err_pct",
                    )
                if tol_override.get("abs_tol") is not None:
                    max_abs_err = _require_finite_number(
                        tol_override["abs_tol"], field_name=f"tolerances[{mkey}].abs_tol"
                    )
                if tol_override.get("max_abs_err") is not None:
                    max_abs_err = _require_finite_number(
                        tol_override["max_abs_err"],
                        field_name=f"tolerances[{mkey}].max_abs_err",
                    )
            else:
                max_rel_pct = (
                    _require_finite_number(tol_override, field_name=f"tolerances[{mkey}]") * 100.0
                )

        if (max_rel_pct is not None and max_rel_pct < 0.0) or (
            max_abs_err is not None and max_abs_err < 0.0
        ):
            raise PluginActionError(
                f"Tolerances for metric {mkey!r} must be non-negative.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
        if max_rel_pct is None and max_abs_err is None:
            max_rel_pct = 5.0

        band = ToleranceBand(max_rel_err_pct=max_rel_pct, max_abs_err=max_abs_err)
        ref_metrics_list.append(
            ReferenceMetric(name=mkey, expected=ref_val, unit=unit, tolerance=band)
        )
        normalized_metrics[mkey] = ref_val
        metric_specs[mkey] = {
            "reference": ref_val,
            "unit": unit or None,
            "rel_tol": None if max_rel_pct is None else max_rel_pct / 100.0,
            "abs_tol": max_abs_err,
            "tolerance": band.to_dict(),
        }

    description = str(source_map.get("description", ""))
    ref_case = ReferenceCase(
        case_id=case_id,
        domain=domain,
        solver_source=solver_source,
        metrics=tuple(ref_metrics_list),
        description=description,
    )

    raw_actual = payload.get("actual_metrics", source_map.get("actual_metrics"))
    actual_metrics: dict[str, float] | None = None
    comparison: dict[str, Any] | None = None
    overall_passed: bool | None = None

    if raw_actual is not None:
        if not isinstance(raw_actual, Mapping):
            raise PluginActionError(
                f"Payload 'actual_metrics' must be a mapping, got {type(raw_actual).__name__}.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
        actual_metrics = {}
        for raw_key in sorted(raw_actual, key=str):
            if not isinstance(raw_key, str) or not raw_key.strip():
                raise PluginActionError(
                    "All metric names in 'actual_metrics' must be non-empty strings.",
                    error_code="PLUGIN_PAYLOAD_INVALID",
                )
            akey = raw_key.strip()
            actual_metrics[akey] = _require_finite_number(
                raw_actual[raw_key], field_name=f"actual_metrics[{akey}]"
            )
        case_result = evaluate_reference_case(ref_case, actual_metrics)
        comparison = case_result.to_dict()
        comparison["extra_actual_metrics"] = sorted(
            k for k in actual_metrics if k not in metric_specs
        )
        overall_passed = bool(case_result.passed)

    raw_metadata = source_map.get("metadata")
    metadata_out: dict[str, Any] = {}
    if raw_metadata is not None:
        if not isinstance(raw_metadata, Mapping):
            raise PluginActionError(
                f"Reference 'metadata' must be a mapping, got {type(raw_metadata).__name__}.",
                error_code="PLUGIN_PAYLOAD_INVALID",
            )
        metadata_out = serialize_solver_result(dict(raw_metadata))

    return {
        "schema_version": EXTERNAL_REFERENCE_SCHEMA_VERSION,
        "case_id": case_id,
        "domain": domain,
        "solver_source": solver_source,
        "metrics": normalized_metrics,
        "metric_specs": metric_specs,
        "reference_case": ref_case.to_dict(),
        "actual_metrics": actual_metrics,
        "comparison": comparison,
        "passed": overall_passed,
        "metadata": metadata_out,
    }


class ExternalSolverBridgePlugin:
    """Thin plugin adapter for external heavy-solver case export and reference import.

    Provides standardized, zero-dependency handoff payloads for optional external
    signoff solvers (3D DC/Thermal FEM, Elmer FEM, OpenEMS, Ngspice) and canonical
    validation/normalization of external reference results.
    """

    _METADATA = PluginMetadata(
        id="external_bridge",
        version="1.0.0",
        display_name="External Heavy-Solver Interoperability Bridge",
    )

    @property
    def metadata(self) -> PluginMetadata:
        return self._METADATA

    def execute(self, action: str, payload: Mapping[str, Any]) -> Any:
        if action == "export_case":
            return _export_external_case(payload)
        if action == "import_reference":
            return _import_external_reference(payload)
        raise PluginActionError(f"Unsupported action {action!r} for plugin 'external_bridge'.")


def register_external_bridge(
    registry: SolverPluginRegistry,
    *,
    replace: bool = False,
) -> SolverPluginRegistry:
    """Register the built-in ExternalSolverBridgePlugin on *registry* and return it."""
    registry.register(ExternalSolverBridgePlugin(), replace=replace)
    return registry


def create_default_solver_registry(
    *,
    include_external_bridge: bool = False,
) -> SolverPluginRegistry:
    """Create a registry pre-populated with built-in deterministic solver plugins."""
    registry = SolverPluginRegistry()
    registry.register(DcIr25DPlugin())
    registry.register(Thermal25DPlugin())
    registry.register(ReturnPathPlugin())
    if include_external_bridge:
        register_external_bridge(registry)
    return registry


_DEFAULT_REGISTRY: SolverPluginRegistry | None = None


def get_default_solver_registry() -> SolverPluginRegistry:
    """Return a shared default SolverPluginRegistry instance."""
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = create_default_solver_registry()
    return _DEFAULT_REGISTRY


__all__ = [
    "EXTERNAL_CASE_SCHEMA_VERSION",
    "EXTERNAL_REFERENCE_SCHEMA_VERSION",
    "SUPPORTED_EXTERNAL_SOLVERS",
    "SUPPORTED_REFERENCE_DOMAINS",
    "DcIr25DPlugin",
    "ExternalSolverBridgePlugin",
    "PluginActionError",
    "PluginError",
    "PluginMetadata",
    "PluginNotFoundError",
    "ReturnPathPlugin",
    "SolverPlugin",
    "SolverPluginRegistry",
    "Thermal25DPlugin",
    "board_geometry_from_dict",
    "board_geometry_to_dict",
    "create_default_solver_registry",
    "get_default_solver_registry",
    "register_external_bridge",
    "serialize_solver_result",
]
