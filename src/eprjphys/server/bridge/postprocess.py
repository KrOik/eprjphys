"""Shared bridge post-processing, solver output normalization, and payload assembly.

Used by both in-process (`analysis.py`) and isolated worker (`worker_analysis.py`)
bridge orchestrators so both modes emit identical findings, merged hotspots,
described vias, cache keys, impedance overrides, and summary text.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from eprjphys.core.ir import BoardGeometry, TraceSegment
from eprjphys.core.payload import (
    PREC_A,
    PREC_J,
    PREC_MM,
    PREC_MV,
    PREC_TEMP_C,
    PREC_V,
    quantize_float,
)
from eprjphys.core.performance_mode import PerformanceBudget
from eprjphys.report.summary import build_overall_assessment, describe_hotspot, describe_via
from eprjphys.solvers.dc_ir_25d import DcIr25DResult
from eprjphys.solvers.plugin_contract import serialize_solver_result
from eprjphys.solvers.return_path import BoardReturnPathCrossing, BoardReturnPathReport
from eprjphys.solvers.safe_current_envelope import envelope_health
from eprjphys.solvers.thermal_25d import (
    CoupledElectroThermal25DResult,
    HeatSourceSpec,
    ThermalMaterialProps,
)
from eprjphys.solvers.via_check import ViaCheckReport

from .cache import CachedBoardEntry
from .common import (
    CACHE_ITEM_CAP,
    _board_bbox_list,
    _mm_to_mil,
    _q0,
    _stamp_performance_metadata,
    _zoom_box_mil,
)
from .findings import (
    _HOTSPOT_MERGE_RADIUS_MM,
    _append_manual_layout_findings,
    _build_device_junctions_summary,
    _build_findings_list,
    _call_with_thresholds,
    _dedupe_findings_by_fix,
    _guidance_fields,
    _link_findings_to_patches,
    _merge_nearby_hotspots,
    _rail_drop_finding,
    _rail_drop_insert_index,
)
from .heatmaps import _analysis_primary_layer

_IMPEDANCE_OVERRIDE_KEYS: tuple[str, ...] = (
    "default_er",
    "se_target_ohm",
    "dp_target_ohm",
    "dp_override_protocol",
    "tolerance_pct",
    "max_skew_ps",
    "include_soldermask",
    "detect_cpwg",
)


# ---------------------------------------------------------------------------
# Cache-key and override helpers
# ---------------------------------------------------------------------------


def _resolve_rp_merge_radius_mm(thresholds: Any | None) -> float:
    """Resolve return-path crossing spatial merge radius from rule thresholds."""
    return (
        max(0.0, float(thresholds.return_path_merge_radius_mm))
        if thresholds is not None and hasattr(thresholds, "return_path_merge_radius_mm")
        else 3.0
    )


def _build_rp_cache_key(
    audit_key: str,
    *,
    perf_active: bool,
    rp_merge_radius_mm: float,
) -> str:
    """Build canonical return-path cache key including performance mode and merge-radius tag."""
    rp_merge_tag = f":m{rp_merge_radius_mm:.2f}" if abs(rp_merge_radius_mm - 3.0) > 1e-6 else ""
    return (f"{audit_key}:perf" if perf_active else audit_key) + rp_merge_tag


def _extract_impedance_overrides(
    rule_overrides: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Extract all eight impedance rule override keys from `rule_overrides`."""
    if not isinstance(rule_overrides, Mapping):
        return {}
    return {
        k: rule_overrides[k]
        for k in _IMPEDANCE_OVERRIDE_KEYS
        if rule_overrides.get(k) is not None
    }


# ---------------------------------------------------------------------------
# Shared thermal payload serializers (HeatSourceSpec / ThermalMaterialProps)
# ---------------------------------------------------------------------------


def _serialize_heat_sources(
    heat_sources: Sequence[HeatSourceSpec],
) -> list[dict[str, Any]]:
    """Serialize `HeatSourceSpec` instances into JSON-safe worker payload dicts."""
    return [serialize_solver_result(hs) for hs in heat_sources]


def _serialize_thermal_materials(
    materials: ThermalMaterialProps,
) -> dict[str, Any]:
    """Serialize `ThermalMaterialProps` into a JSON-safe worker payload dict."""
    return dict(serialize_solver_result(materials))


# ---------------------------------------------------------------------------
# Normalized solver output adapters (in-process dataclasses & worker dicts)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NormalizedHotspot:
    rank: int
    layer: str
    x_mm: float
    y_mm: float
    current_density_a_per_mm2: float
    ir_drop_mv: float


@dataclass(frozen=True, slots=True)
class NormalizedViaCurrent:
    x_mm: float
    y_mm: float
    pad_mm: float


@dataclass(frozen=True, slots=True)
class NormalizedViaAssessment:
    via_id: str
    net: str
    start_layer: str
    end_layer: str
    x_mm: float
    y_mm: float
    abs_current_a: float
    rated_current_a: float
    utilization: float
    drill_mm: float
    status: str
    estimated_temp_rise_c: float
    temp_rise_model: str
    recommended_additional_vias: int


@dataclass(frozen=True, slots=True)
class NormalizedIrResult:
    dx_mm: float
    max_ir_drop_v: float
    reference_voltage_v: float
    peak_current_density_a_per_mm2: float
    island_count: int
    solver_used: str
    skipped_sinks: tuple[str, ...]
    sink_voltages_v: dict[str, float]
    hotspots: tuple[NormalizedHotspot, ...]
    via_currents: tuple[NormalizedViaCurrent, ...]
    contact_calibration: Any = None

    @classmethod
    def from_inproc(cls, ir_res: DcIr25DResult) -> NormalizedIrResult:
        return cls(
            dx_mm=float(ir_res.dx_mm),
            max_ir_drop_v=float(ir_res.max_ir_drop_v),
            reference_voltage_v=float(ir_res.reference_voltage_v),
            peak_current_density_a_per_mm2=float(ir_res.peak_current_density_a_per_mm2),
            island_count=int(ir_res.island_count),
            solver_used=str(ir_res.solver_used),
            skipped_sinks=tuple(str(s) for s in ir_res.skipped_sinks),
            sink_voltages_v={
                str(k): float(v)
                for k, v in (getattr(ir_res, "sink_voltages_v", None) or {}).items()
                if v is not None
            },
            hotspots=tuple(
                NormalizedHotspot(
                    rank=int(h.rank),
                    layer=str(h.layer),
                    x_mm=float(h.x_mm),
                    y_mm=float(h.y_mm),
                    current_density_a_per_mm2=float(h.current_density_a_per_mm2),
                    ir_drop_mv=float(h.ir_drop_mv),
                )
                for h in ir_res.hotspots
            ),
            via_currents=tuple(
                NormalizedViaCurrent(
                    x_mm=float(v.x_mm),
                    y_mm=float(v.y_mm),
                    pad_mm=float(v.pad_mm),
                )
                for v in ir_res.via_currents
            ),
            contact_calibration=getattr(ir_res, "contact_calibration", None),
        )

    @classmethod
    def from_worker(
        cls,
        ir_dict: Mapping[str, Any],
        *,
        default_dx_mm: float,
        default_voltage_v: float,
    ) -> NormalizedIrResult:
        raw_ref_v = ir_dict.get("reference_voltage_v")
        raw_sink_v = ir_dict.get("sink_voltages_v") or {}
        return cls(
            dx_mm=float(ir_dict.get("dx_mm") or default_dx_mm),
            max_ir_drop_v=float(ir_dict.get("max_ir_drop_v") or 0.0),
            reference_voltage_v=(
                float(raw_ref_v) if raw_ref_v is not None else float(default_voltage_v)
            ),
            peak_current_density_a_per_mm2=float(
                ir_dict.get("peak_current_density_a_per_mm2") or 0.0
            ),
            island_count=int(ir_dict.get("island_count") or 0),
            solver_used=str(ir_dict.get("solver_used") or "worker"),
            skipped_sinks=tuple(str(s) for s in (ir_dict.get("skipped_sinks") or ())),
            sink_voltages_v={
                str(k): float(v)
                for k, v in (raw_sink_v.items() if isinstance(raw_sink_v, Mapping) else ())
                if v is not None
            },
            hotspots=tuple(
                NormalizedHotspot(
                    rank=int(h["rank"]),
                    layer=str(h["layer"]),
                    x_mm=float(h["x_mm"]),
                    y_mm=float(h["y_mm"]),
                    current_density_a_per_mm2=float(h["current_density_a_per_mm2"]),
                    ir_drop_mv=float(h["ir_drop_mv"]),
                )
                for h in (ir_dict.get("hotspots") or ())
            ),
            via_currents=tuple(
                NormalizedViaCurrent(
                    x_mm=float(v["x_mm"]),
                    y_mm=float(v["y_mm"]),
                    pad_mm=float(v["pad_mm"]),
                )
                for v in (ir_dict.get("via_currents") or ())
            ),
            contact_calibration=ir_dict.get("contact_calibration"),
        )


@dataclass(frozen=True, slots=True)
class NormalizedViaCheck:
    assessments: tuple[NormalizedViaAssessment, ...]
    overloaded_count: int
    warning_count: int
    total_vias: int

    @classmethod
    def from_inproc(cls, via_rep: ViaCheckReport) -> NormalizedViaCheck:
        return cls(
            assessments=tuple(
                NormalizedViaAssessment(
                    via_id=str(v.via_id),
                    net=str(v.net),
                    start_layer=str(v.start_layer),
                    end_layer=str(v.end_layer),
                    x_mm=float(v.x_mm),
                    y_mm=float(v.y_mm),
                    abs_current_a=float(v.abs_current_a),
                    rated_current_a=float(v.rated_current_a),
                    utilization=float(v.utilization),
                    drill_mm=float(v.drill_mm),
                    status=str(v.status),
                    estimated_temp_rise_c=float(v.estimated_temp_rise_c),
                    temp_rise_model=str(v.temp_rise_model),
                    recommended_additional_vias=int(v.recommended_additional_vias),
                )
                for v in via_rep.assessments
            ),
            overloaded_count=int(via_rep.overloaded_count),
            warning_count=int(via_rep.warning_count),
            total_vias=int(via_rep.total_vias),
        )

    @classmethod
    def from_worker(cls, via_rep: Mapping[str, Any]) -> NormalizedViaCheck:
        raw_items = list(via_rep.get("assessments") or ())
        if not raw_items:
            raw_items = list(via_rep.get("top_overloaded") or ())
        assessments = tuple(
            NormalizedViaAssessment(
                via_id=str(v["via_id"]),
                net=str(v.get("net") or ""),
                start_layer=str(v.get("start_layer") or ""),
                end_layer=str(v.get("end_layer") or ""),
                x_mm=float(v["x_mm"]),
                y_mm=float(v["y_mm"]),
                abs_current_a=float(v["abs_current_a"]),
                rated_current_a=float(v["rated_current_a"]),
                utilization=float(v["utilization"]),
                drill_mm=float(v["drill_mm"]),
                status=str(v.get("status") or "OK"),
                estimated_temp_rise_c=float(v.get("estimated_temp_rise_c", 0.0)),
                temp_rise_model=str(v.get("temp_rise_model") or "ipc2152_barrel_screening"),
                recommended_additional_vias=int(v.get("recommended_additional_vias", 0)),
            )
            for v in raw_items
        )
        return cls(
            assessments=assessments,
            overloaded_count=int(via_rep.get("overloaded_count", 0)),
            warning_count=int(via_rep.get("warning_count", 0)),
            total_vias=int(via_rep.get("total_vias", len(assessments))),
        )


@dataclass(frozen=True, slots=True)
class NormalizedThermalHotspot:
    layer: str | None
    x_mm: float
    y_mm: float
    temperature_c: float
    temp_rise_c: float


@dataclass(frozen=True, slots=True)
class NormalizedThermalResult:
    peak_temp_c: float | None
    layer_names: tuple[str, ...]
    hotspots: tuple[NormalizedThermalHotspot, ...]
    device_results: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class NormalizedCoupledResult:
    converged: bool
    thermal_runaway_risk: bool
    peak_temp_rise_c: float | None
    thermal_result: NormalizedThermalResult

    @classmethod
    def from_inproc(
        cls, coupled_res: CoupledElectroThermal25DResult | None
    ) -> NormalizedCoupledResult | None:
        if coupled_res is None:
            return None
        th = coupled_res.thermal_result
        return cls(
            converged=bool(coupled_res.converged),
            thermal_runaway_risk=bool(coupled_res.thermal_runaway_risk),
            peak_temp_rise_c=(
                float(coupled_res.peak_temp_rise_c)
                if coupled_res.peak_temp_rise_c is not None
                else None
            ),
            thermal_result=NormalizedThermalResult(
                peak_temp_c=float(th.peak_temp_c) if th.peak_temp_c is not None else None,
                layer_names=tuple(str(n) for n in (th.layer_names or ())),
                hotspots=tuple(
                    NormalizedThermalHotspot(
                        layer=str(h.layer) if h.layer is not None else None,
                        x_mm=float(h.x_mm),
                        y_mm=float(h.y_mm),
                        temperature_c=float(getattr(h, "temperature_c", getattr(h, "temp_c", 0.0))),
                        temp_rise_c=float(getattr(h, "temp_rise_c", 0.0)),
                    )
                    for h in (th.hotspots or ())
                ),
                device_results=tuple(getattr(th, "device_results", None) or ()),
            ),
        )

    @classmethod
    def from_worker(
        cls,
        coupled_dict: Mapping[str, Any] | None,
        thermal_dict: Mapping[str, Any] | None,
    ) -> NormalizedCoupledResult | None:
        if thermal_dict is None:
            return None
        raw_peak_temp = thermal_dict.get("peak_temp_c")
        raw_peak_rise = (
            coupled_dict.get("peak_temp_rise_c")
            if coupled_dict is not None
            else thermal_dict.get("peak_temp_rise_c")
        )
        hotspots: list[NormalizedThermalHotspot] = []
        for h in thermal_dict.get("hotspots") or ():
            raw_tc = h.get("temperature_c")
            if raw_tc is None:
                raw_tc = h.get("temp_c", 0.0)
            hotspots.append(
                NormalizedThermalHotspot(
                    layer=str(h["layer"]) if h.get("layer") is not None else None,
                    x_mm=float(h.get("x_mm", 0.0)),
                    y_mm=float(h.get("y_mm", 0.0)),
                    temperature_c=float(raw_tc),
                    temp_rise_c=float(h.get("temp_rise_c", 0.0)),
                )
            )
        return cls(
            converged=bool(coupled_dict.get("converged", False))
            if coupled_dict is not None
            else False,
            thermal_runaway_risk=bool(coupled_dict.get("thermal_runaway_risk", False))
            if coupled_dict is not None
            else False,
            peak_temp_rise_c=float(raw_peak_rise) if raw_peak_rise is not None else None,
            thermal_result=NormalizedThermalResult(
                peak_temp_c=float(raw_peak_temp) if raw_peak_temp is not None else None,
                layer_names=tuple(str(n) for n in (thermal_dict.get("layer_names") or ())),
                hotspots=tuple(hotspots),
                device_results=tuple(thermal_dict.get("device_results") or ()),
            ),
        )


@dataclass(frozen=True, slots=True)
class NormalizedReturnPath:
    crossings: tuple[BoardReturnPathCrossing, ...] = ()
    total_crossings: int = 0
    screened_via_escapes: int = 0

    @classmethod
    def from_report(cls, rp_rep: BoardReturnPathReport | None) -> NormalizedReturnPath:
        if rp_rep is None:
            return cls()
        return cls(
            crossings=tuple(rp_rep.crossings),
            total_crossings=int(rp_rep.total_crossings),
            screened_via_escapes=int(rp_rep.screened_via_escapes),
        )


@dataclass(frozen=True, slots=True)
class NormalizedSolverOutput:
    ir: NormalizedIrResult
    via_check: NormalizedViaCheck
    coupled: NormalizedCoupledResult | None = None
    return_path: NormalizedReturnPath = field(default_factory=NormalizedReturnPath)
    precheck: Mapping[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Shared hotspot & via description / spatial merging
# ---------------------------------------------------------------------------


def _build_hotspots_payload(
    ir: NormalizedIrResult,
    *,
    target_net: str,
    voltage_v: float,
    target_net_traces: Sequence[TraceSegment],
    thresholds: Any | None,
    item_cap: int = CACHE_ITEM_CAP,
) -> list[dict[str, Any]]:
    """Describe IR hotspots and spatially merge nearby clusters along the target net."""
    hotspots_payload: list[dict[str, Any]] = []
    for h in ir.hotspots[:item_cap]:
        desc = _call_with_thresholds(
            describe_hotspot,
            net=target_net,
            layer=h.layer,
            x_mm=h.x_mm,
            y_mm=h.y_mm,
            current_density_a_mm2=h.current_density_a_per_mm2,
            drop_mv=h.ir_drop_mv,
            nominal_voltage_v=voltage_v,
            thresholds=thresholds,
        )
        hotspots_payload.append(
            {
                "rank": h.rank,
                "layer": h.layer,
                "layer_display": desc["layer_display"],
                "x_mm": _q0(h.x_mm, PREC_MM),
                "y_mm": _q0(h.y_mm, PREC_MM),
                "x_mil": _mm_to_mil(h.x_mm),
                "y_mil": _mm_to_mil(h.y_mm),
                "zoom_box_mil": _zoom_box_mil(h.x_mm, h.y_mm),
                "current_density_a_mm2": _q0(h.current_density_a_per_mm2, PREC_J),
                "drop_mv": _q0(h.ir_drop_mv, PREC_MV),
                "voltage_drop_pct": desc["voltage_drop_pct"],
                "severity_level": desc["severity_level"],
                "title": desc["title"],
                "explanation": desc["explanation"],
                "fix_suggestion": desc["fix_suggestion"],
                **_guidance_fields(desc),
            }
        )

    hotspot_merge_radius_mm = (
        max(0.0, float(thresholds.hotspot_merge_radius_mm))
        if thresholds is not None and hasattr(thresholds, "hotspot_merge_radius_mm")
        else _HOTSPOT_MERGE_RADIUS_MM
    )
    return _merge_nearby_hotspots(
        hotspots_payload,
        target_net_traces,
        merge_radius_mm=hotspot_merge_radius_mm,
        include_ok=True,
    )


def _build_vias_payload(
    ir: NormalizedIrResult,
    via_check: NormalizedViaCheck,
    *,
    target_net: str,
    thresholds: Any | None,
    item_cap: int = CACHE_ITEM_CAP,
) -> list[dict[str, Any]]:
    """Describe overloaded/warning (or all assessed) vias with full guidance metadata."""
    via_pad_lookup = {(round(v.x_mm, 3), round(v.y_mm, 3)): v.pad_mm for v in ir.via_currents}
    flagged_vias = [v for v in via_check.assessments if v.status in {"WARNING", "OVERLOAD"}]
    vias_source = flagged_vias if flagged_vias else via_check.assessments
    vias_payload: list[dict[str, Any]] = []
    for v in vias_source[:item_cap]:
        pad_mm = via_pad_lookup.get((round(v.x_mm, 3), round(v.y_mm, 3)), v.drill_mm * 2.0)
        via_net = v.net or target_net
        vdesc = _call_with_thresholds(
            describe_via,
            via_id=v.via_id,
            net=via_net,
            x_mm=v.x_mm,
            y_mm=v.y_mm,
            start_layer=v.start_layer,
            end_layer=v.end_layer,
            current_a=v.abs_current_a,
            rated_current_a=v.rated_current_a,
            utilization=v.utilization,
            status=v.status,
            estimated_temp_rise_c=v.estimated_temp_rise_c,
            recommended_additional_vias=v.recommended_additional_vias,
            drill_mm=v.drill_mm,
            thresholds=thresholds,
        )
        vias_payload.append(
            {
                "via_id": v.via_id,
                "net": via_net,
                "start_layer": v.start_layer,
                "end_layer": v.end_layer,
                "layer_display": vdesc["layer_display"],
                "x_mm": _q0(v.x_mm, PREC_MM),
                "y_mm": _q0(v.y_mm, PREC_MM),
                "x_mil": _mm_to_mil(v.x_mm),
                "y_mil": _mm_to_mil(v.y_mm),
                "zoom_box_mil": _zoom_box_mil(v.x_mm, v.y_mm),
                "current_a": _q0(v.abs_current_a, PREC_A),
                "max_current_a": _q0(v.rated_current_a, PREC_A),
                "utilization": _q0(v.utilization, 3),
                "drill_mm": _q0(v.drill_mm, PREC_MM),
                "pad_mm": _q0(pad_mm, PREC_MM),
                "status": v.status,
                "severity_level": vdesc["severity_level"],
                "estimated_temp_rise_c": _q0(v.estimated_temp_rise_c, PREC_TEMP_C),
                "temp_rise_model": v.temp_rise_model,
                "recommended_additional_vias": v.recommended_additional_vias,
                "title": vdesc["title"],
                "explanation": vdesc["explanation"],
                "fix_suggestion": vdesc["fix_suggestion"],
                **_guidance_fields(vdesc),
            }
        )
    return vias_payload


# ---------------------------------------------------------------------------
# Shared findings assembly
# ---------------------------------------------------------------------------


def _assemble_findings_payload(
    *,
    target_net: str,
    voltage_v: float,
    ambient_temp_c: float,
    ir: NormalizedIrResult,
    coupled: NormalizedCoupledResult | None,
    hotspots_payload: list[dict[str, Any]],
    vias_payload: list[dict[str, Any]],
    rp_payload: list[dict[str, Any]],
    patches_payload: list[dict[str, Any]],
    layout: Mapping[str, Any],
    target_net_traces: Sequence[TraceSegment],
    board: BoardGeometry,
    thresholds: Any | None,
) -> list[dict[str, Any]]:
    """Build, link, deduplicate, and annotate the complete unified findings list."""
    findings_payload = _build_findings_list(
        target_net=target_net,
        voltage_v=voltage_v,
        ambient_temp_c=ambient_temp_c,
        hotspots=hotspots_payload,
        vias=vias_payload,
        splits=rp_payload,
        coupled_res=coupled,  # type: ignore[arg-type]
        traces=target_net_traces,
        thresholds=thresholds,
        board=board,
    )
    max_drop_mv = ir.max_ir_drop_v * 1.0e3
    rail_drop = _rail_drop_finding(
        target_net=target_net,
        voltage_v=voltage_v,
        max_drop_mv=max_drop_mv,
        sink_voltages_v=ir.sink_voltages_v,
        reference_voltage_v=ir.reference_voltage_v,
        board=board,
        findings=findings_payload,
        thresholds=thresholds,
    )
    if rail_drop is not None:
        findings_payload.insert(_rail_drop_insert_index(findings_payload, rail_drop), rail_drop)
    _link_findings_to_patches(findings_payload, patches_payload)
    findings_payload = _dedupe_findings_by_fix(findings_payload)
    if layout.get("finding_count"):
        _append_manual_layout_findings(findings_payload, dict(layout))
    for f in findings_payload:
        n = int(f.get("merged_count", 1))
        if n > 1 and f.get("category") != "return_path" and f.get("measured_text"):
            f["measured_text"] = f"{f['measured_text']}（沿这段线共有 {n} 处类似热点，已合并）"
    return findings_payload


# ---------------------------------------------------------------------------
# Shared summary finalization and payload construction
# ---------------------------------------------------------------------------


def _finalize_analysis_summary(
    *,
    target_net: str,
    voltage_v: float,
    max_drop_mv: float,
    peak_j_a_per_mm2: float,
    peak_temp_c: float | None,
    ambient_temp_c: float,
    overloaded_vias_count: int,
    warning_vias_count: int,
    split_crossings_count: int,
    proposed_patches_count: int,
    island_count: int,
    thermal_runaway_risk: bool,
    auto_coarsened: bool,
    actual_dx_mm: float,
    thresholds: Any | None,
    layout: Mapping[str, Any],
    safe_current: Mapping[str, Any] | None,
    health_basis: str,
    precheck: Mapping[str, Any],
    coupled: bool,
    over_temp_devices: int | None,
    include_layout_summary_text: bool = True,
    assess_fn: Any = build_overall_assessment,
) -> dict[str, Any]:
    overall = _call_with_thresholds(
        assess_fn,
        net=target_net,
        voltage_v=voltage_v,
        max_drop_mv=max_drop_mv,
        peak_j_a_per_mm2=peak_j_a_per_mm2,
        peak_temp_c=peak_temp_c,
        ambient_temp_c=ambient_temp_c,
        overloaded_vias_count=overloaded_vias_count,
        warning_vias_count=warning_vias_count,
        split_crossings_count=split_crossings_count,
        proposed_patches_count=proposed_patches_count,
        island_count=island_count,
        thermal_runaway_risk=thermal_runaway_risk,
        auto_coarsened=auto_coarsened,
        actual_dx_mm=actual_dx_mm,
        thresholds=thresholds,
    )
    layout_count = int(layout.get("finding_count") or 0)
    if layout_count:
        if overall["health_level"] == "ok":
            overall["health_level"] = "warn"
            if include_layout_summary_text:
                overall["overall_summary"] = f"网络 {target_net} 最大压降 {max_drop_mv:.2f} mV。"
        if include_layout_summary_text:
            overall["overall_summary"] += f"全板另有 {layout_count} 处布线需要复核。"
            layout_findings = layout.get("findings") or ()
            if layout_findings:
                overall["top_actions"] = (
                    overall["top_actions"] + [layout_findings[0]["fix_suggestion"]]
                )[:5]

    health_level = envelope_health(overall["health_level"], dict(safe_current or {}))
    summary_text = (
        safe_current["summary_zh"]
        if safe_current
        and (
            health_basis == "unit_current_trial"
            or safe_current.get("decision") in {"exceeds", "allocation_sensitive"}
        )
        else overall["overall_summary"]
    )
    if label := precheck.get("trial_label_zh"):
        scope = "，温度仅适用于本次试算" if coupled else ""
        summary_text = f"{label}{scope}。{summary_text}"
    if thermal_runaway_risk:
        health_level = "error"
    if over_temp_devices:
        health_level = "error"
        summary_text = f"{summary_text}另有 {over_temp_devices} 颗器件预测结温超过上限。"
    return {
        "health_level": health_level,
        "overall_summary": summary_text,
        "top_actions": overall["top_actions"],
        "voltage_drop_pct": overall["voltage_drop_pct"],
    }


def _build_analysis_summary_and_payload(
    *,
    entry: CachedBoardEntry,
    board: BoardGeometry,
    solver_output: NormalizedSolverOutput,
    target_net: str,
    srcs: Sequence[str],
    snks: Sequence[str],
    voltage_v: float,
    current_a: float,
    dx_mm: float,
    ambient_temp_c: float,
    skip_board_audits: bool,
    worker_isolated: bool,
    hotspots_payload: list[dict[str, Any]],
    vias_payload: list[dict[str, Any]],
    rp_payload: list[dict[str, Any]],
    split_crossings_total: int,
    patches_payload: list[dict[str, Any]],
    downgraded_payload: list[dict[str, Any]],
    findings_payload: list[dict[str, Any]],
    layout: dict[str, Any],
    heatmaps_payload: list[dict[str, Any]],
    impedance_payload: dict[str, Any] | None,
    safe_current: Mapping[str, Any] | None,
    thresholds: Any | None,
    perf_budget: PerformanceBudget | None,
    board_bbox_mm: Sequence[float] | None = None,
    copper_layer_names: Sequence[str] | None = None,
    assess_fn: Any = build_overall_assessment,
    extra_summary: Mapping[str, Any] | None = None,
    extra_payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble the unified summary and response payload for both bridge modes."""
    ir = solver_output.ir
    via_check = solver_output.via_check
    coupled = solver_output.coupled
    precheck = solver_output.precheck

    max_drop_mv = ir.max_ir_drop_v * 1.0e3
    min_voltage_v = ir.reference_voltage_v - ir.max_ir_drop_v
    peak_temp_c = (
        quantize_float(coupled.thermal_result.peak_temp_c, PREC_TEMP_C)
        if coupled is not None and coupled.thermal_result.peak_temp_c is not None
        else None
    )
    peak_temp_rise_c = (
        quantize_float(coupled.peak_temp_rise_c, PREC_TEMP_C)
        if coupled is not None and coupled.peak_temp_rise_c is not None
        else None
    )
    actual_dx_mm = _q0(ir.dx_mm, 4)
    auto_coarsened = actual_dx_mm > (dx_mm * 1.01)
    thermal_runaway_risk = coupled.thermal_runaway_risk if coupled is not None else False
    coupled_converged = coupled.converged if coupled is not None else None

    device_junctions_payload: list[dict[str, Any]] | None = None
    max_junction_temp_c: float | None = None
    over_temp_devices: int | None = None
    if coupled is not None:
        (
            device_junctions_payload,
            max_junction_temp_c,
            over_temp_devices,
        ) = _build_device_junctions_summary(coupled.thermal_result.device_results)

    basis = str(precheck.get("current_purpose", "operating"))
    finalized = _finalize_analysis_summary(
        target_net=target_net,
        voltage_v=voltage_v,
        max_drop_mv=max_drop_mv,
        peak_j_a_per_mm2=ir.peak_current_density_a_per_mm2,
        peak_temp_c=peak_temp_c,
        ambient_temp_c=ambient_temp_c,
        overloaded_vias_count=via_check.overloaded_count,
        warning_vias_count=via_check.warning_count,
        split_crossings_count=split_crossings_total,
        proposed_patches_count=len(patches_payload),
        island_count=ir.island_count,
        thermal_runaway_risk=thermal_runaway_risk,
        auto_coarsened=auto_coarsened,
        actual_dx_mm=actual_dx_mm,
        thresholds=thresholds,
        layout=layout,
        safe_current=safe_current,
        health_basis=basis,
        precheck=precheck,
        coupled=coupled is not None,
        over_temp_devices=over_temp_devices,
        include_layout_summary_text=True,
        assess_fn=assess_fn,
    )

    summary_dict: dict[str, Any] = {
        "net": target_net,
        "primary_layer": _analysis_primary_layer(entry, target_net, heatmaps_payload),
        "precheck": precheck,
        "safe_current_envelope": safe_current,
        "health_basis": basis,
        "source_refs": sorted(srcs),
        "sink_refs": sorted(snks),
        "voltage_v": _q0(voltage_v, PREC_V),
        "current_a": _q0(current_a, PREC_A),
        "max_drop_mv": _q0(max_drop_mv, PREC_MV),
        "voltage_drop_pct": finalized["voltage_drop_pct"],
        "min_voltage_v": _q0(min_voltage_v, 5),
        "peak_j_a_per_mm2": _q0(ir.peak_current_density_a_per_mm2, PREC_J),
        "ambient_temp_c": _q0(ambient_temp_c, PREC_TEMP_C),
        "peak_temp_c": peak_temp_c,
        "peak_temp_rise_c": peak_temp_rise_c,
        "max_junction_temp_c": max_junction_temp_c,
        "over_temp_devices": over_temp_devices,
        "device_junctions": device_junctions_payload,
        "actual_dx_mm": actual_dx_mm,
        "auto_coarsened": auto_coarsened,
        "island_count": ir.island_count,
        "thermal_runaway_risk": thermal_runaway_risk,
        "coupled_converged": coupled_converged,
        "layout_findings_count": layout["finding_count"],
        "health_level": finalized["health_level"],
        "overall_summary": finalized["overall_summary"],
        "top_actions": finalized["top_actions"],
        "solver_backend": ir.solver_used,
        "overloaded_vias_count": via_check.overloaded_count,
        "warning_vias_count": via_check.warning_count,
        "total_vias_count": via_check.total_vias,
        "split_crossings_count": split_crossings_total,
        "screened_via_escapes": solver_output.return_path.screened_via_escapes,
        "proposed_patches_count": len(patches_payload),
        "skipped_sinks": sorted(ir.skipped_sinks),
        "worker_isolated": worker_isolated,
    }
    if skip_board_audits:
        summary_dict["board_audits_deferred"] = True
    if extra_summary:
        summary_dict.update(extra_summary)

    bbox = list(board_bbox_mm) if board_bbox_mm is not None else _board_bbox_list(board)
    layers = (
        list(copper_layer_names)
        if copper_layer_names is not None
        else [layer.name for layer in board.copper_layers()]
    )
    payload: dict[str, Any] = {
        "ok": True,
        "parse_warnings": list(board.parse_warnings),
        "summary": summary_dict,
        "impedance": impedance_payload,
        "bbox_mm": bbox,
        "layers": layers,
        "hotspots": hotspots_payload,
        "overloaded_vias": vias_payload,
        "return_path_violations": rp_payload,
        "patches": patches_payload,
        "downgraded": downgraded_payload,
        "findings": findings_payload,
        "device_junctions": device_junctions_payload,
        "layout_audit": layout,
        "heatmaps": heatmaps_payload,
    }
    if extra_payload:
        payload.update(extra_payload)
    _stamp_performance_metadata(payload, perf_budget)
    return payload
