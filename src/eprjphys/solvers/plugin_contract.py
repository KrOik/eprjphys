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

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    KeepoutRegion,
    NetInfo,
    Pad,
    Point2D,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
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
    HeatSourceSpec,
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
            }
            for layer in board.stackup
        ],
        "nets": {
            net_name: {
                "name": info.name,
                "is_power": info.is_power,
                "is_ground": info.is_ground,
                "is_high_speed": info.is_high_speed,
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
            )
            for item in data.get("stackup", ())
        ],
        nets={
            str(net_name): NetInfo(
                name=str(info.get("name", net_name)),
                is_power=bool(info.get("is_power", False)),
                is_ground=bool(info.get("is_ground", False)),
                is_high_speed=bool(info.get("is_high_speed", False)),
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
            out.append(
                HeatSourceSpec(
                    name=str(item["name"]),
                    layer=str(item["layer"]),
                    region=region,
                    power_w=float(item["power_w"]),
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
            k_cu_w_per_mk=float(raw.get("k_cu_w_per_mk", 385.0)),
            k_fr4_xy_w_per_mk=float(raw.get("k_fr4_xy_w_per_mk", 0.8)),
            k_fr4_z_w_per_mk=float(raw.get("k_fr4_z_w_per_mk", 0.3)),
            h_conv_top_w_per_m2k=float(raw.get("h_conv_top_w_per_m2k", 10.0)),
            h_conv_bottom_w_per_m2k=float(raw.get("h_conv_bottom_w_per_m2k", 8.0)),
            emissivity=float(raw.get("emissivity", 0.85)),
            include_radiation=bool(raw.get("include_radiation", True)),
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
        }
        if include_fields:
            out["x_coords_mm"] = _ndarray_to_json(value.x_coords_mm)
            out["y_coords_mm"] = _ndarray_to_json(value.y_coords_mm)
            out["voltage_v"] = _ndarray_to_json(value.voltage_v)
            out["current_density_a_per_mm2"] = _ndarray_to_json(value.current_density_a_per_mm2)
            out["joule_power_map_w"] = _ndarray_to_json(value.joule_power_map_w)
        return out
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
        }
        if include_fields:
            out["x_coords_mm"] = _ndarray_to_json(value.x_coords_mm)
            out["y_coords_mm"] = _ndarray_to_json(value.y_coords_mm)
            out["temperature_c"] = _ndarray_to_json(value.temperature_c)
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
                v_source=float(payload.get("v_source", 3.3)),
                total_current_a=(
                    None
                    if payload.get("total_current_a") is None
                    else float(payload["total_current_a"])
                ),
                heat_sources=_coerce_heat_sources(payload.get("heat_sources", ())),
                extra_thermal_vias=_coerce_thermal_vias(payload.get("extra_thermal_vias", ())),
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


def create_default_solver_registry() -> SolverPluginRegistry:
    """Create a registry pre-populated with built-in deterministic solver plugins."""
    registry = SolverPluginRegistry()
    registry.register(DcIr25DPlugin())
    registry.register(Thermal25DPlugin())
    registry.register(ReturnPathPlugin())
    return registry


_DEFAULT_REGISTRY: SolverPluginRegistry | None = None


def get_default_solver_registry() -> SolverPluginRegistry:
    """Return a shared default SolverPluginRegistry instance."""
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = create_default_solver_registry()
    return _DEFAULT_REGISTRY


__all__ = [
    "DcIr25DPlugin",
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
    "serialize_solver_result",
]
