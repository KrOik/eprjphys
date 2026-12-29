"""Full 2.5D analysis orchestration, progressive stream, and response builder."""

from __future__ import annotations

import contextlib
import contextvars
import copy
import hashlib
import inspect
import json
import math
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import asdict, replace
from dataclasses import fields as dataclass_fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import eprjphys.pipeline as _pipeline
from eprjphys.core.dc_precheck import (
    DEFAULT_POWER_GRID_CELLS,
    DCPrecheck,
    EnvelopePolicy,
    dc_reference,
    envelope_spec,
    nominal_loads,
    resolve_precheck,
    screening_options,
)
from eprjphys.core.envelope import canonical_json_fingerprint
from eprjphys.core.intent import DEFAULT_MAX_IR_DROP_MV, PowerIntent, is_ground_net_name
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.payload import (
    PREC_A,
    PREC_J,
    PREC_MM,
    PREC_MV,
    PREC_TEMP_C,
    PREC_V,
    dumps_canonical,
    quantize_float,
)
from eprjphys.core.performance_mode import PERFORMANCE_MODE_RATIO, current_performance_budget
from eprjphys.core.stackup_presets import apply_stackup_preset
from eprjphys.core.watermark import build_payload as build_watermark_payload
from eprjphys.core.watermark import seal_structured_dict
from eprjphys.patching.generator import PatchConstraints
from eprjphys.patching.models import PatchKind, widening_disabled
from eprjphys.pipeline import (
    BoardAnalysisBundle,
    RailScanItem,
    RailScanReport,
    _extract_loop_drop_mv,
    _serialize_optional_solver_result,
    compute_geometry_hash,
    inspect_rail_roles,
    run_board_analysis,
)
from eprjphys.report.summary import build_overall_assessment, describe_hotspot, describe_via
from eprjphys.server.progressive_jobs import ProgressiveJob
from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.return_path import BoardReturnPathReport, scan_board_return_paths
from eprjphys.solvers.safe_current_envelope import envelope_health, solve_safe_current_envelope
from eprjphys.solvers.thermal_25d import solve_coupled_electro_thermal_from_board
from eprjphys.solvers.via_check import check_via_currents
from eprjphys.vcs.metric_catalog import conditions_hash
from eprjphys.vcs.store import HardwareRepo, RefNotFoundError

from .cache import (
    AnalysisCache,
    BoardCache,
    CachedBoardEntry,
    _deferred_layout_audit_stub,
    _ImpedanceCache,
    _LayoutAuditCache,
    _ReturnPathCache,
)
from .common import (
    CACHE_ITEM_CAP,
    CACHE_SCHEMA_VERSION,
    MAX_AMBIENT_TEMP_C,
    MAX_DX_MM,
    MAX_TOP_N,
    MIN_AMBIENT_TEMP_C,
    MIN_DX_MM,
    MIN_TOP_N,
    BoardTokenNotFoundError,
    BridgeValidationError,
    _board_bbox_list,
    _mm_to_mil,
    _parse_bounded_int,
    _parse_finite_float,
    _q0,
    _stamp_performance_metadata,
    _vcs_resolve_path,
    _zoom_box_mil,
)
from .findings import (
    _HOTSPOT_MERGE_RADIUS_MM,
    _append_manual_layout_findings,
    _audit_geometry_key,
    _bridge_constraints,
    _build_device_junctions_summary,
    _build_findings_list,
    _build_rule_thresholds,
    _call_with_thresholds,
    _dedupe_findings_by_fix,
    _extract_layout_limit_overrides,
    _format_patches_payload,
    _generate_bridge_patches,
    _guidance_fields,
    _layout_input_hash,
    _link_findings_to_patches,
    _lookup_cached_layout_audit,
    _merge_nearby_hotspots,
    _rail_drop_finding,
    _rail_drop_insert_index,
    _return_violations,
    _run_or_get_cached_layout_audit,
)
from .heatmaps import (
    _analysis_primary_layer,
    _build_heatmaps_payload,
    _drop_fields,
    _scan_board_impedance_cached,
    _serialize_impedance_summary,
)
from .inspect import _resolve_cached_rail_inputs
from .worker import _LARGE_BOARD_WORKER, _outer_pool_max_workers


def _parse_optional_float_map(raw: Any, name: str) -> dict[str, float] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise BridgeValidationError(
            f"Parameter '{name}' must be an object mapping refdes to float."
        )
    out: dict[str, float] = {}
    for key, val in raw.items():
        ref = str(key).strip()
        if not ref or val is None:
            continue
        fv = _parse_finite_float(val, f"{name}.{ref}", min_val=0.0)
        out[ref] = fv
    return out


def _parse_device_powers_from_req(req: Mapping[str, Any]) -> dict[str, float] | None:
    raw_map = req.get("device_powers_w")
    raw_list = req.get("devices")
    if raw_map is None and raw_list is None:
        return None
    powers: dict[str, float] = {}
    if raw_map is not None:
        parsed = _parse_optional_float_map(raw_map, "device_powers_w")
        if parsed:
            powers.update(parsed)
    if raw_list is not None:
        if not isinstance(raw_list, list):
            raise BridgeValidationError("Parameter 'devices' must be a list of device objects.")
        for item in raw_list:
            if not isinstance(item, Mapping):
                continue
            ref = str(item.get("refdes") or "").strip()
            p_raw = item.get("dissipation_w")
            if p_raw is None:
                p_raw = item.get("power_w")
            if ref and p_raw is not None:
                powers[ref] = _parse_finite_float(p_raw, f"devices.{ref}", min_val=0.0)
    return powers


def _parse_device_thermal_overrides_from_req(
    req: Mapping[str, Any],
) -> dict[str, dict[str, Any]] | None:
    raw_ov = req.get("device_thermal_overrides")
    raw_list = req.get("devices")
    if raw_ov is None and raw_list is None:
        return None
    out: dict[str, dict[str, Any]] = {}

    def _ingest(ref: str, spec: Mapping[str, Any]) -> None:
        row: dict[str, Any] = dict(out.get(ref) or {})
        for fkey in (
            "dissipation_w",
            "theta_ja_c_per_w",
            "theta_jb_c_per_w",
            "theta_jc_c_per_w",
            "heatsink_rth_c_per_w",
            "tj_max_c",
        ):
            if fkey in spec and spec[fkey] is not None:
                val = spec[fkey]
                if isinstance(val, bool):
                    raise BridgeValidationError(
                        f"Parameter 'device_thermal_overrides.{ref}.{fkey}' must be a number."
                    )
                min_v = 0.0 if fkey == "dissipation_w" else 0.001
                row[fkey] = _parse_finite_float(
                    val, f"device_thermal_overrides.{ref}.{fkey}", min_val=min_v
                )
        for skey in ("package_family", "layer", "thermal_model_source", "thermal_source", "thermal_basis"):
            if skey in spec and spec[skey] is not None:
                val = spec[skey]
                if not isinstance(val, str):
                    raise BridgeValidationError(
                        f"Parameter 'device_thermal_overrides.{ref}.{skey}' must be a string."
                    )
                if val.strip():
                    row[skey] = val.strip()[:512]
        if "footprint_size_mm" in spec and spec["footprint_size_mm"] is not None:
            fp = spec["footprint_size_mm"]
            if not isinstance(fp, (list, tuple)) or len(fp) != 2 or any(
                isinstance(x, bool) for x in fp
            ):
                raise BridgeValidationError(
                    f"Parameter 'device_thermal_overrides.{ref}.footprint_size_mm' must be [w, h]."
                )
            row["footprint_size_mm"] = [
                _parse_finite_float(fp[0], f"device_thermal_overrides.{ref}.w", min_val=0.001),
                _parse_finite_float(fp[1], f"device_thermal_overrides.{ref}.h", min_val=0.001),
            ]
        if "pad_heat_only" in spec and spec["pad_heat_only"] is not None:
            if not isinstance(spec["pad_heat_only"], bool):
                raise BridgeValidationError(
                    f"Parameter 'device_thermal_overrides.{ref}.pad_heat_only' must be a boolean."
                )
            row["pad_heat_only"] = bool(spec["pad_heat_only"])
        if row:
            out[ref] = row

    if raw_ov is not None:
        if not isinstance(raw_ov, Mapping):
            raise BridgeValidationError("Parameter 'device_thermal_overrides' must be an object.")
        for k, v in raw_ov.items():
            ref = str(k or "").strip() if isinstance(k, str) else ""
            if not ref:
                raise BridgeValidationError(
                    "Parameter 'device_thermal_overrides' keys must be non-empty refdes."
                )
            if not isinstance(v, Mapping):
                raise BridgeValidationError(
                    f"Parameter 'device_thermal_overrides.{ref}' must be an object."
                )
            _ingest(ref, v)
    if isinstance(raw_list, list):
        for item in raw_list:
            if not isinstance(item, Mapping):
                raise BridgeValidationError("Each item in 'devices' must be an object.")
            ref = str(item.get("refdes") or "").strip()
            if ref:
                _ingest(ref, item)
    return out or None


def _canonical_thermal_cache_context(
    intent: PowerIntent,
    *,
    device_thermal_overrides: Mapping[str, Mapping[str, Any]] | None = None,
    request_thermal_env: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    ctx: dict[str, Any] = {}
    dev_specs: dict[str, dict[str, Any]] = {}
    for d in sorted(intent.devices, key=lambda x: x.refdes):
        if not d.refdes:
            continue
        row: dict[str, Any] = {}
        for fk in (
            "theta_ja_c_per_w",
            "theta_jb_c_per_w",
            "theta_jc_c_per_w",
            "heatsink_rth_c_per_w",
            "tj_max_c",
        ):
            val = getattr(d, fk, None)
            if val is not None:
                row[fk] = round(float(val), 6)
        for sk in ("package_family", "layer", "thermal_source"):
            sval = getattr(d, sk, None)
            if isinstance(sval, str) and sval.strip():
                row[sk] = sval.strip()
        if d.footprint_size_mm is not None and len(d.footprint_size_mm) == 2:
            row["footprint_size_mm"] = [
                round(float(d.footprint_size_mm[0]), 4),
                round(float(d.footprint_size_mm[1]), 4),
            ]
        if row:
            dev_specs[d.refdes] = row
    if dev_specs:
        ctx["intent_devices"] = dev_specs
    if getattr(intent, "thermal_env", None) is not None:
        ctx["intent_thermal_env"] = intent.thermal_env.to_compact_dict()
    if device_thermal_overrides:
        norm_ov: dict[str, dict[str, Any]] = {}
        for ref in sorted(device_thermal_overrides):
            spec = device_thermal_overrides[ref]
            row = {}
            for k in sorted(spec):
                v = spec[k]
                if isinstance(v, float):
                    row[k] = round(v, 6)
                elif isinstance(v, (list, tuple)):
                    row[k] = [round(float(x), 4) for x in v]
                else:
                    row[k] = v
            if row:
                norm_ov[ref] = row
        if norm_ov:
            ctx["device_thermal_overrides"] = norm_ov
    if request_thermal_env:
        ctx["request_thermal_env"] = dict(sorted(request_thermal_env.items()))
    return ctx or None


def _dc_port_radius(req: Mapping[str, Any]) -> float | None:
    value = req.get("port_radius_mm")
    if value is None:
        return None
    return _parse_finite_float(value, "port_radius_mm", min_val=0.02, max_val=5.0)


def _extract_phase3_request_options(
    entry: CachedBoardEntry,
    req: Mapping[str, Any],
    target_net: str,
) -> dict[str, Any]:
    """Extract & merge optional per-load currents/weights, device powers, loop GND, and ROI."""
    req_sc = _parse_optional_float_map(req.get("sink_currents"), "sink_currents")
    raw_sw = (
        req.get("sink_weights") if req.get("sink_weights") is not None else req.get("load_weights")
    )
    req_sw = _parse_optional_float_map(raw_sw, "sink_weights")
    req_dev = _parse_device_powers_from_req(req)
    req_dev_th_ov = _parse_device_thermal_overrides_from_req(req)
    raw_th_env = req.get("thermal_env")
    req_th_env: dict[str, Any] = {}
    if raw_th_env is not None:
        if not isinstance(raw_th_env, Mapping):
            raise BridgeValidationError("Parameter 'thermal_env' must be an object.")
        req_th_env.update({str(k): v for k, v in raw_th_env.items() if v is not None})
    if req.get("convection") is not None:
        if not isinstance(req.get("convection"), str) or not req["convection"].strip():
            raise BridgeValidationError("Parameter 'convection' must be a non-empty string.")
        req_th_env["convection"] = req["convection"].strip()
    if req.get("airflow_m_per_s") is not None:
        req_th_env["airflow_m_per_s"] = _parse_finite_float(
            req["airflow_m_per_s"], "airflow_m_per_s", min_val=0.0
        )
    if req_th_env:
        from eprjphys.core.intent import ThermalEnvironmentIntent

        try:
            te_norm = ThermalEnvironmentIntent.from_dict(req_th_env)
        except (ValueError, TypeError) as exc:
            raise BridgeValidationError(str(exc)) from exc
        req_th_env = te_norm.to_compact_dict() if te_norm is not None else {}

    # Merge cached per-board intent extras when request did not override them.
    extra = entry.extra_rail_fields.get(target_net) or {}
    rail = entry.intent.get_rail(target_net)
    if req_sc is None and req_sw is None:
        req_sc = extra.get("sink_currents") or (rail.sink_currents if rail else None)
        req_sw = extra.get("sink_weights") or (rail.sink_weights if rail else None)
        # The bridge passes the merged maps to both solvers as explicit inputs.
        # A new total must keep only the proportions of a complete inherited map.
        refs = req.get("sink_refs") or (rail.load_refs if rail else None)
        if req.get("current_a") is not None and refs and req_sc and set(refs) == set(req_sc):
            total = sum(req_sc.values())
            if total > 0:
                scale = float(req["current_a"]) / total
                req_sc = {ref: value * scale for ref, value in req_sc.items()}

    if req_dev is None and entry.intent.devices:
        intent_devs = entry.intent.device_powers_dict()
        if intent_devs:
            req_dev = intent_devs
    if req_dev_th_ov:
        merged_dev = dict(req_dev or {})
        for ov_ref, ov_spec in req_dev_th_ov.items():
            if "dissipation_w" in ov_spec and ov_spec["dissipation_w"] is not None:
                pw = float(ov_spec["dissipation_w"])
                if pw <= 0.0:
                    merged_dev.pop(ov_ref, None)
                else:
                    merged_dev[ov_ref] = pw
        req_dev = merged_dev or None

    include_loop_gnd = bool(req.get("include_loop_gnd", False))
    gnd_raw = req.get("gnd_net")
    if gnd_raw is not None and not isinstance(gnd_raw, str):
        raise BridgeValidationError("Parameter 'gnd_net' must be a string.")
    gnd_net = gnd_raw.strip() if isinstance(gnd_raw, str) and gnd_raw.strip() else None
    if gnd_net is None and extra.get("return_gnd_net"):
        gnd_net = str(extra["return_gnd_net"])

    roi_bc_raw = req.get("roi_bc_mode")
    if roi_bc_raw is None or (isinstance(roi_bc_raw, str) and not roi_bc_raw.strip()):
        roi_bc_mode = "flux_matched"
    elif isinstance(roi_bc_raw, str) and roi_bc_raw.strip() in {"flux_matched", "schur"}:
        roi_bc_mode = roi_bc_raw.strip()
    else:
        raise BridgeValidationError(
            "Parameter 'roi_bc_mode' must be 'flux_matched' or 'schur'."
        )
    roi_zoom = bool(req.get("roi_zoom", False)) or roi_bc_mode == "schur"
    calibrate_vias = bool(req.get("calibrate_vias", False))
    port_radius_mm = _dc_port_radius(req)
    roi_dx_raw = req.get("roi_dx_mm")
    roi_dx_mm = (
        _parse_finite_float(roi_dx_raw, "roi_dx_mm", min_val=0.01, max_val=MAX_DX_MM)
        if roi_dx_raw is not None
        else None
    )
    return {
        "sink_currents": req_sc or None,
        "sink_weights": req_sw or None,
        "device_powers_w": req_dev or None,
        "device_thermal_overrides": req_dev_th_ov,
        "thermal_env": req_th_env or None,
        "include_loop_gnd": include_loop_gnd,
        "gnd_net": gnd_net,
        "roi_zoom": roi_zoom,
        "roi_bc_mode": roi_bc_mode,
        "calibrate_vias": calibrate_vias,
        "port_radius_mm": port_radius_mm,
        "roi_dx_mm": roi_dx_mm,
    }


def _dc_scan_grid_key(board, dx_mm, limit):
    """Caps above the complete copper envelope cannot coarsen a DC rail."""
    from eprjphys.solvers.mesh_geometry import board_extent_mm

    left, bottom, right, top = board_extent_mm(board)
    # Custom land polygons can extend beyond the nominal pad dimensions.
    for pad in board.pads:
        for polygon in pad.copper_polygons:
            for x, y in polygon.exterior_mm:
                left, right = min(left, x), max(right, x)
                bottom, top = min(bottom, y), max(top, y)
    nx = math.ceil((right - left) / dx_mm) + 2
    ny = math.ceil((top - bottom) / dx_mm) + 2
    return min(limit, nx * ny * len(board.copper_layers()))


def _screening_limits(req: Mapping[str, Any]) -> dict[str, float]:
    try:
        return screening_options(req)
    except (TypeError, ValueError, OverflowError) as exc:
        raise BridgeValidationError(str(exc), error_code="INVALID_PARAM") from exc


def _screening_context(entry: CachedBoardEntry, req: Mapping[str, Any], net: str) -> dict[str, Any]:
    rail = entry.intent.get_rail(net)
    if rail is None and entry.draft_intent:
        rail = entry.draft_intent.get_rail(net)
    limits = dict(_screening_limits(req))
    rules = req.get("rule_overrides")
    if isinstance(rules, Mapping):
        if "max_density_a_mm2" not in limits and rules.get("j_error_a_mm2") is not None:
            with contextlib.suppress(TypeError, ValueError):
                val = float(rules["j_error_a_mm2"])
                if math.isfinite(val) and val > 0.0:
                    limits["max_density_a_mm2"] = val
        if "max_via_rise_c" not in limits and rules.get("via_target_temp_rise_c") is not None:
            with contextlib.suppress(TypeError, ValueError):
                val = float(rules["via_target_temp_rise_c"])
                if math.isfinite(val) and val > 0.0:
                    limits["max_via_rise_c"] = val
    policy = EnvelopePolicy.from_options(
        entry.intent.analysis.get("safe_current_envelope") or {}, limits
    )
    return {
        "version": 2,
        "supply_limit_a": rail.supply_limit_a if rail else None,
        "load_limits_a": rail.load_limits_a if rail else {},
        "policy": asdict(policy),
        "optional_load_refs": list(rail.optional_load_refs) if rail else [],
        "return_gnd_net": rail.return_gnd_net if rail else None,
        "ground_nets": list(entry.intent.ground_nets) if entry.intent else [],
        "nominal_currents": nominal_loads(entry.intent.analysis, net),
    }


def _dc_plan(
    entry: CachedBoardEntry,
    req: Mapping[str, Any],
    target_net: str,
    voltage_v: float,
    current_a: float,
    temp_c: float,
    options: Mapping[str, Any],
    srcs: list[str],
    snks: list[str],
) -> DCPrecheck:
    rules = req.get("rule_overrides")
    rail = entry.intent.get_rail(target_net)
    if rail is None and entry.draft_intent:
        rail = entry.draft_intent.get_rail(target_net)
    try:
        return resolve_precheck(
            rail,
            voltage_v=voltage_v,
            current_a=current_a if req.get("current_a") is not None else None,
            current_purpose=req.get("current_purpose"),
            sink_currents=options["sink_currents"],
            sink_weights=options["sink_weights"],
            temp_c=temp_c,
            voltage_override=req.get("voltage_v") is not None,
            source_refs=srcs,
            sink_refs=snks,
            sink_override=bool(req.get("sink_refs")),
            source_override=bool(req.get("source_refs")),
            loads_override=any(
                req.get(k) is not None for k in ("sink_currents", "sink_weights", "load_weights")
            ),
            mode=req.get("analysis_mode", "auto"),
            budget_mv=req.get("max_ir_drop_mv"),
            warn_pct=req.get("drop_pct") or (
                rules.get("drop_warn_pct") if isinstance(rules, dict) else None
            ),
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise BridgeValidationError(str(exc), error_code="INVALID_PARAM") from exc


def _build_analysis_cache_key(
    *,
    geometry_hash: str,
    target_net: str,
    srcs: list[str],
    snks: list[str],
    explicit_sinks: bool,
    voltage_v: float,
    current_a: float,
    dx_mm: float,
    coupled: bool,
    skip_return_path: bool,
    ambient_temp_c: float,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    thermal_context: Mapping[str, Any] | None = None,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    context: Mapping[str, Any] | None = None,
    performance_mode: bool = False,
    skip_board_audits: bool = False,
) -> str:
    """Canonical SHA-256 cache key for `/api/v1/analyze` (intentionally excludes `top_n`)."""
    canonical: dict[str, Any] = {
        "schema": CACHE_SCHEMA_VERSION,
        "trace_widening": not widening_disabled(PatchKind.WIDEN_TRACE),
        "dc_reference": 2,
        "context": context,
        "geometry_hash": geometry_hash,
        "net": target_net,
        "source_refs": sorted(srcs),
        "sink_refs": sorted(snks),
        "explicit_sinks": bool(explicit_sinks),
        "voltage_v": float(voltage_v),
        "current_a": float(current_a),
        "dx_mm": float(dx_mm),
        "coupled": bool(coupled),
        "skip_return_path": bool(skip_return_path),
        "ambient_temp_c": float(ambient_temp_c),
    }
    if sink_currents:
        canonical["sink_currents"] = {
            k: float(v) for k, v in sorted(sink_currents.items())
        }
    if sink_weights:
        canonical["sink_weights"] = {k: float(v) for k, v in sorted(sink_weights.items())}
    if device_powers_w:
        canonical["device_powers_w"] = {
            k: float(v) for k, v in sorted(device_powers_w.items())
        }
    if coupled and thermal_context:
        canonical["thermal_context"] = dict(thermal_context)
    if include_loop_gnd:
        canonical["include_loop_gnd"] = True
        canonical["loop_drop_basis"] = "coupled_return_v3"
        if gnd_net:
            canonical["gnd_net"] = gnd_net
    if roi_zoom:
        canonical["roi_zoom"] = True
        if roi_dx_mm is not None:
            canonical["roi_dx_mm"] = round(float(roi_dx_mm), 6)
    if roi_bc_mode != "flux_matched":
        canonical["roi_bc_mode"] = roi_bc_mode
    if calibrate_vias:
        canonical["calibrate_vias"] = True
    if port_radius_mm is not None:
        canonical["port_radius_mm"] = round(float(port_radius_mm), 6)
    if performance_mode:
        canonical["performance_mode"] = True
    if skip_board_audits:
        canonical["skip_board_audits"] = True
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )
    return hashlib.sha256(blob).hexdigest()


def _cached_gnd_scan(entry, cfg, budget, *, cache_options=None):
    """Non-computing probe of the pipeline's field LRU, for a CachedDiscretization.

    Mirror the public config and assembly fingerprint rather than keying on the
    POST body (which also contains transport flags and omits resolved defaults).
    Always reseal locally: never reuse another surface's watermark.
    """
    board = entry.board
    probe = getattr(_pipeline, "get_cached_gnd_noise_scan", None)
    if probe is not None:
        hit = probe(
            board,
            config=cfg,
            intent=entry.intent,
            pinout=entry._pins,
            surface="ext_ui",
            _geometry_hash=entry.geometry_hash,
            **(cache_options or {}),
        )
        return hit if hit is not None and hit.get("board_name") == board.name else None

    # Legacy pipeline: no public non-computing probe yet.
    options = {field.name: getattr(cfg, field.name) for field in dataclass_fields(cfg)}
    for name in ("aggressors", "victims"):
        if options[name] is not None:
            options[name] = [item.to_dict() for item in options[name]]
    for name in ("decaps", "reference_point"):
        if options[name] is not None:
            options[name] = list(options[name])
    options.update(
        components=[
            (c.refdes, c.value, c.footprint, c.footprint_name, c.dnp, c.attributes)
            for c in board.components
        ],
        clearance=getattr(board.design_rules, "min_clearance_mm", None),
        intent=entry.intent,
        pinout=None,
        lattice=None,
        sweep_cpu_threads=budget.cpu_threads if budget else None,
    )
    fingerprint = hashlib.sha256(dumps_canonical(options).encode()).hexdigest()[:16]
    key = f"{entry.geometry_hash}:{fingerprint}"
    cache_lock = getattr(_pipeline, "_GND_RETURN_CACHE_LOCK", None)
    scan_cache = getattr(_pipeline, "_GND_RETURN_SCAN_CACHE", None)
    if cache_lock is None or scan_cache is None:
        return None
    with cache_lock:
        hit = scan_cache.get(key)
        if hit is None or hit.get("board_name") != board.name:
            return None
        scan_cache.move_to_end(key)
        payload = dict(hit)
    payload["cache_hit"] = True
    if board.parse_warnings:
        payload["parse_warnings"] = list(board.parse_warnings)
    return seal_structured_dict(payload, build_watermark_payload(surface="ext_ui"))


def _scan_rails_compat(
    job: ProgressiveJob,
    board: BoardGeometry,
    *,
    discretization: CachedDiscretization,
    intent: PowerIntent,
    intent_path: Path | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    max_grid_cells: int = DEFAULT_POWER_GRID_CELLS,
    include_loop_gnd: bool = False,
    max_rails: int | None = None,
    max_ir_drop_mv: float | None = None,
    drop_pct: float | None = None,
    max_trace_rise_c: float | None = None,
    max_via_rise_c: float | None = None,
    max_density_a_mm2: float | None = None,
) -> RailScanReport:
    """Compatibility with the pre-callback pipeline: same scoring and skip policy."""
    _perf_budget = current_performance_budget()
    if _perf_budget is not None:
        if max_grid_cells == DEFAULT_POWER_GRID_CELLS:
            max_grid_cells = max(max_grid_cells, _perf_budget.max_grid_cells)
        if max_rails == 20 and _perf_budget.max_rails is None:
            max_rails = None
    copper_nets = {p.net for p in board.polygons if p.net} | {t.net for t in board.traces if t.net}
    copper_nets.update(v.net for v in board.vias if v.net)
    candidate_nets: list[str] = []
    seen: set[str] = set()

    for rail in sorted(intent.rails, key=lambda item: item.net):
        if rail.net in copper_nets and rail.net not in seen:
            pad_refs = sorted(
                dict.fromkeys(p.refdes for p in board.pads_on_net(rail.net) if p.refdes)
            )
            if len(pad_refs) >= 2:
                candidate_nets.append(rail.net)
                seen.add(rail.net)

    # Fallback if no power-named nets were analyzable: include non-ground copper nets with >=2 refs.
    if not candidate_nets:
        for net_name in sorted(copper_nets):
            if net_name in seen or is_ground_net_name(net_name):
                continue
            pad_refs = sorted(
                dict.fromkeys(p.refdes for p in board.pads_on_net(net_name) if p.refdes)
            )
            if len(pad_refs) >= 2:
                candidate_nets.append(net_name)
                seen.add(net_name)

    options = screening_options(
        {
            "max_ir_drop_mv": max_ir_drop_mv,
            "drop_pct": drop_pct,
            "max_trace_rise_c": max_trace_rise_c,
            "max_via_rise_c": max_via_rise_c,
            "max_density_a_mm2": max_density_a_mm2,
        }
    )
    items: list[RailScanItem] = []
    skipped: list[str] = []
    skipped_envelopes = []

    scan_count = len(candidate_nets) if max_rails is None else max(1, int(max_rails))
    for rail in intent.rails:
        if rail.net not in seen:
            skipped_envelopes.append(
                {
                    "net": rail.net,
                    "status": "unrated",
                    "reason": "missing_copper"
                    if rail.net not in copper_nets
                    else "missing_terminals",
                }
            )
    for net_name in candidate_nets[scan_count:]:
        skipped_envelopes.append({"net": net_name, "status": "omitted", "reason": "max_rails"})

    def _scan_one_rail(net_name: str) -> tuple[str, Any]:
        job.check()
        matching = next((r for r in intent.rails if r.net == net_name), None)
        limit_mv = (
            float(matching.max_ir_drop_mv)
            if (matching is not None and matching.max_ir_drop_mv > 0.0)
            else DEFAULT_MAX_IR_DROP_MV
        )
        try:
            bundle = run_board_analysis(
                board,
                discretization=discretization,
                net=net_name,
                intent=intent,
                intent_path=intent_path,
                dx_mm=dx_mm,
                coupled=coupled,
                ambient_temp_c=ambient_temp_c,
                skip_return_path=True,
                top_n=5,
                max_grid_cells=max_grid_cells,
                include_loop_gnd=include_loop_gnd,
                **options,
            )
        except Exception:
            job.check()
            # A disconnected legacy aggregate must not hide a valid independent
            # connector. Preserve every unrated terminal and the legacy skipped list.
            if matching and matching.source_refs:
                fallback = resolve_precheck(
                    matching,
                    voltage_v=matching.nominal_voltage_v or 3.3,
                    current_a=None,
                    sink_currents=matching.sink_currents,
                    sink_weights=matching.sink_weights,
                    temp_c=ambient_temp_c,
                    source_refs=matching.source_refs,
                    sink_refs=matching.load_refs,
                    budget_mv=max_ir_drop_mv,
                    warn_pct=drop_pct,
                )
                physical = (
                    apply_stackup_preset(board, intent.stackup_preset)
                    if intent.stackup_preset
                    else board
                )
                req = envelope_spec(
                    physical,
                    matching,
                    fallback,
                    net=net_name,
                    source_refs=matching.source_refs,
                    sink_refs=matching.load_refs,
                    sink_currents=matching.sink_currents,
                    sink_weights=matching.sink_weights,
                    nominal_currents=nominal_loads(intent.analysis, net_name),
                    policy=EnvelopePolicy.from_options(
                        intent.analysis.get("safe_current_envelope") or {}, options
                    ),
                    dx_mm=dx_mm,
                    max_grid_cells=max_grid_cells,
                    include_loop_gnd=include_loop_gnd,
                )
                return ("skip", (net_name, solve_safe_current_envelope(physical, req)))
            return (
                "skip",
                (net_name, {"net": net_name, "status": "unrated", "reason": "missing_roles"}),
            )

        limit_mv = float(bundle.precheck.get("budget_mv", limit_mv))
        max_drop_mv = float(bundle.ir_result.max_ir_drop_v) * 1.0e3
        ir_ratio = max_drop_mv / max(limit_mv, 1e-6)
        v_drop_pct = (max_drop_mv / max(abs(bundle.voltage_v) * 1e3, 1e-6)) * 100.0
        peak_t = (
            float(bundle.coupled_result.peak_temp_c) if bundle.coupled_result is not None else None
        )
        peak_tr = (
            float(bundle.coupled_result.peak_temp_rise_c)
            if bundle.coupled_result is not None
            else None
        )
        via_util = float(bundle.via_report.max_utilization)
        ov_count = int(bundle.via_report.overloaded_count)
        loop_mv = _extract_loop_drop_mv(bundle.loop_ir_result)

        # Severity scoring: IR-drop violation ratio + temp rise + via overload/utilization.
        temp_term = max(0.0, (peak_tr or 0.0) / 30.0)
        via_term = via_util + 0.5 * ov_count
        severity = ir_ratio * 2.0 + temp_term * 1.5 + via_term

        if ir_ratio >= 1.0 or ov_count > 0 or (peak_tr is not None and peak_tr >= 40.0):
            health = "error"
        elif ir_ratio >= 0.6 or via_util >= 0.8 or (peak_tr is not None and peak_tr >= 20.0):
            health = "warn"
        else:
            health = "ok"

        return (
            "ok",
            RailScanItem(
                rank=0,
                net=net_name,
                health_level=envelope_health(health, bundle.safe_current_envelope),
                severity_score=severity,
                nominal_voltage_v=bundle.voltage_v,
                current_a=bundle.current_a,
                max_drop_mv=max_drop_mv,
                max_drop_limit_mv=limit_mv,
                ir_drop_ratio=ir_ratio,
                voltage_drop_pct=v_drop_pct,
                peak_temp_c=peak_t,
                peak_temp_rise_c=peak_tr,
                via_max_utilization=via_util,
                overloaded_vias_count=ov_count,
                source_refs=sorted(bundle.source_refs),
                sink_refs=sorted(bundle.sink_refs),
                loop_drop_mv=loop_mv,
                precheck=bundle.precheck,
                safe_current_envelope=bundle.safe_current_envelope,
            ),
        )

    targets = candidate_nets[:scan_count]
    total = len(targets)
    job.publish(
        "rails_init",
        {
            "board_name": board.name,
            "nets": targets,
            "total_rails": total,
            "skipped_envelopes": list(skipped_envelopes),
        },
        immutable=True,
    )
    job.start("rail_scan")
    completed = {}

    def _deliver(index, result):
        job.check()
        completed[index] = result
        kind, payload = result
        counts = {"done_rails": len(completed), "total_rails": total}
        if kind == "ok":
            job.emit("rail_item", {"rail": payload.to_dict(), **counts}, immutable=True)
        else:
            job.emit("rail_skipped", {"skipped_envelope": payload[1], **counts}, immutable=True)
        job.tracker.update_subprogress(
            "rail_scan",
            len(completed) / total,
            f"已扫描 {len(completed)}/{total} 路电源",
            done_units=len(completed),
            total_units=total,
        )

    rail_workers = min(
        total,
        _perf_budget.cpu_threads if _perf_budget is not None else 1,
        _outer_pool_max_workers(),
    )
    if _perf_budget is not None and total > 1 and rail_workers > 1:
        with ThreadPoolExecutor(max_workers=rail_workers) as pool:
            futures = {
                pool.submit(contextvars.copy_context().run, _scan_one_rail, net): i
                for i, net in enumerate(targets)
            }
            try:
                for future in as_completed(futures):
                    _deliver(futures[future], future.result())
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
    else:
        for i, net in enumerate(targets):
            _deliver(i, _scan_one_rail(net))
    job.tracker.finish_stage("rail_scan")
    # Restore candidate order for skipped rows, independent of completion order.
    rail_results = [completed[i] for i in range(total)]
    for kind, payload in rail_results:
        if kind == "ok":
            items.append(payload)
        else:
            net_name, env_entry = payload
            skipped.append(net_name)
            skipped_envelopes.append(env_entry)

    health_rank = {"error": 0, "warn": 1, "ok": 2}
    items.sort(
        key=lambda r: (
            health_rank.get(r.health_level, 2),
            -round(r.severity_score, 4),
            -round(r.max_drop_mv, 4),
            r.net,
        )
    )
    for idx, item in enumerate(items, start=1):
        item.rank = idx

    return RailScanReport(
        board_name=board.name,
        rails=items,
        skipped_rails=skipped,
        skipped_envelopes=skipped_envelopes,
    )


class _AnalysisStream:
    """A delta is a top-level replacement except for a shallow summary merge."""

    _FIELDS = {
        "grid_roles": (
            "board_token",
            "geometry_hash",
            "parse_warnings",
            "bbox_mm",
            "layers",
            "roles",
        ),
        "dc_ir_vias": (
            "heatmaps",
            "hotspots",
            "overloaded_vias",
            "findings",
            "contact_calibration",
        ),
        "thermal_coupled": (
            "heatmaps",
            "hotspots",
            "overloaded_vias",
            "findings",
            "device_junctions",
            "contact_calibration",
        ),
        "loop_and_roi": ("loop_ir", "roi_refinement"),
        "rail_patches": ("patches", "downgraded", "findings"),
        "return_path": ("return_path_violations", "patches", "downgraded", "findings"),
        "impedance": ("impedance",),
        "layout_audit": ("layout_audit", "findings"),
    }
    _ENVELOPE = ("safe_current_envelope", "health_basis", "overall_summary")
    _LOOP = ("loop_drop_mv", "gnd_bounce_mv", "power_drop_mv")

    def __init__(self, job: ProgressiveJob, top_n: int, *, entry: CachedBoardEntry):
        self.job = job
        self.top_n = top_n
        self.entry = entry
        self.sent: set[str] = set()
        self.summary: dict[str, Any] = {}
        self.stages = tuple(row["id"] for row in job.tracker.snapshot_progress()["stages"])
        self.finished: set[str] = set()

    def begin(self, name):
        self.job.start(name)

    def publish(self, name, payload, *, full=False):
        """Use the synchronous materializer for every public top_n projection."""
        self.job.check()
        if full:
            payload, _ = _materialize_analysis_response(
                {"payload": payload, "cache_key": ""},
                top_n=self.top_n,
                request_t0=time.perf_counter(),
                cache_hit=False,
                cache_source="computed",
                entry=self.entry,
                seal=False,
            )
        fields = self._FIELDS.get(name, ())
        patch = {k: payload[k] for k in fields if k in payload}
        raw = payload.get("summary", {})
        if name == "safe_current_envelope":
            summary = {k: raw[k] for k in self._ENVELOPE if k in raw}
        elif name == "loop_and_roi":
            summary = {k: raw[k] for k in self._LOOP if k in raw}
        elif name in ("grid_roles", "impedance"):
            summary = {}
        else:
            summary = {
                k: v
                for k, v in raw.items()
                if (k not in self.summary or v != self.summary[k])
                and (k not in self._LOOP or "loop_and_roi" in self.finished)
                and not (name == "dc_ir_vias" and k in self._ENVELOPE)
            }
        if name == "dc_ir_vias" and "thermal_coupled" in self.stages:
            patch["heatmaps"] = [
                {**layer, "temp_c": None, "temp_c_null_reason": "正在迭代温升场…"}
                for layer in patch["heatmaps"]
            ]
        self.sent.update(patch)
        if summary:
            patch["summary"] = summary
            self.summary.update(summary)
        self.job.publish(name, patch, immutable=True)
        self.finished.add(name)

    def finish(self, payload):
        # Cache races and isolated workers return a single synchronous result.
        # Project that result only onto stages not already emitted by the solver.
        for name in self.stages:
            if name not in self.finished:
                self.publish(name, payload)
        metadata = {k: v for k, v in payload.items() if k not in self.sent and k != "summary"}
        changed = {
            k: v
            for k, v in payload["summary"].items()
            if k not in self.summary or self.summary[k] != v
        }
        if changed:
            metadata["summary"] = changed
        return metadata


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


def _compute_full_analysis_payload(
    entry: CachedBoardEntry,
    *,
    target_net: str,
    srcs: list[str],
    snks: list[str],
    voltage_v: float,
    current_a: float,
    dx_mm: float,
    coupled: bool,
    skip_return_path: bool,
    ambient_temp_c: float,
    force_refresh: bool,
    return_path_cache: _ReturnPathCache | None,
    impedance_cache: _ImpedanceCache | None = None,
    layout_audit_cache: _LayoutAuditCache | None = None,
    skip_board_audits: bool = False,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    device_thermal_overrides: Mapping[str, Mapping[str, Any]] | None = None,
    thermal_env: Mapping[str, Any] | None = None,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    rule_overrides: dict[str, Any] | None = None,
    layout_limit_overrides: Mapping[str, Any] | None = None,
    dc_plan: DCPrecheck | None = None,
    envelope_policy: Mapping[str, float] | None = None,
    stream: _AnalysisStream | None = None,
) -> tuple[dict[str, Any], float]:
    """Run 2.5D solvers via `eprjphys.pipeline` and build the full cached payload."""
    t0 = time.perf_counter()
    if skip_board_audits:
        skip_return_path = True
    board = entry.board
    geometry_hash = entry.geometry_hash or compute_geometry_hash(board)
    entry.geometry_hash = geometry_hash
    # Hoist immutable per-board projections once rather than rescanning on every stage snapshot.
    target_net_traces = tuple(t for t in board.traces if t.net == target_net)
    board_bbox_mm = _board_bbox_list(board)
    copper_layer_names = [layer.name for layer in board.copper_layers()]

    perf_budget = current_performance_budget()
    thresholds = _build_rule_thresholds(rule_overrides)
    perf_active = bool(perf_budget is not None and perf_budget.enabled)
    rp_merge_radius_mm = (
        max(0.0, float(thresholds.return_path_merge_radius_mm))
        if thresholds is not None and hasattr(thresholds, "return_path_merge_radius_mm")
        else 3.0
    )
    audit_key = _audit_geometry_key(geometry_hash, entry.intent)
    rp_merge_tag = f":m{rp_merge_radius_mm:.2f}" if abs(rp_merge_radius_mm - 3.0) > 1e-6 else ""
    rp_cache_key = (f"{audit_key}:perf" if perf_active else audit_key) + rp_merge_tag
    rp_cached: BoardReturnPathReport | None = None
    if not skip_return_path and return_path_cache is not None and not force_refresh:
        rp_cached = return_path_cache.get(rp_cache_key)

    eff_board = (
        apply_stackup_preset(board, entry.intent.stackup_preset)
        if entry.intent.stackup_preset
        else board
    )

    imp_overrides: dict[str, Any] = {}
    if not skip_return_path and isinstance(rule_overrides, Mapping):
        for k in (
            "default_er",
            "se_target_ohm",
            "dp_target_ohm",
            "dp_override_protocol",
            "tolerance_pct",
            "max_skew_ps",
            "include_soldermask",
            "detect_cpwg",
        ):
            if rule_overrides.get(k) is not None:
                imp_overrides[k] = rule_overrides[k]

    layout_hash = ""
    overrides_fp = ""
    cached_layout: dict[str, Any] | None = None
    if not skip_board_audits:
        layout_hash, overrides_fp, cached_layout = _lookup_cached_layout_audit(
            eff_board,
            entry,
            geometry_hash=geometry_hash,
            layout_limit_overrides=layout_limit_overrides,
            layout_audit_cache=layout_audit_cache,
            force_refresh=force_refresh,
        )

    thermal_ctx = _canonical_thermal_cache_context(
        entry.intent,
        device_thermal_overrides=device_thermal_overrides,
        request_thermal_env=thermal_env,
    )
    resolved_loop_gnd: str | None = None
    if include_loop_gnd:
        rail_intent = entry.intent.get_rail(target_net) if entry.intent else None
        resolved_loop_gnd = (
            gnd_net
            or (rail_intent.return_gnd_net if rail_intent else None)
            or (entry.intent.primary_ground_net() if entry.intent else None)
        )
    rail_req_ctx: dict[str, Any] = {}
    if isinstance(rule_overrides, Mapping) and rule_overrides:
        rail_req_ctx["rule_overrides"] = dict(rule_overrides)
    rail_solve_key = _build_analysis_cache_key(
        context={
            "rail_only": True,
            "screening": _screening_context(entry, rail_req_ctx, target_net),
            "precheck": dc_plan.inputs() if dc_plan is not None else None,
            "policy": dict(envelope_policy or {}),
            "stackup": entry.intent.stackup_preset,
            "ground_nets": list(entry.intent.ground_nets) if entry.intent else [],
        },
        geometry_hash=geometry_hash,
        target_net=target_net,
        srcs=srcs,
        snks=snks,
        explicit_sinks=True,
        voltage_v=voltage_v,
        current_a=current_a,
        dx_mm=dx_mm,
        coupled=coupled,
        skip_return_path=True,
        ambient_temp_c=ambient_temp_c,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
        device_powers_w=device_powers_w,
        thermal_context=thermal_ctx,
        include_loop_gnd=include_loop_gnd,
        gnd_net=resolved_loop_gnd,
        roi_zoom=roi_zoom,
        roi_bc_mode=roi_bc_mode,
        calibrate_vias=calibrate_vias,
        port_radius_mm=port_radius_mm,
        roi_dx_mm=roi_dx_mm,
        performance_mode=perf_active,
        skip_board_audits=True,
    )

    cached_rail_pair: tuple[BoardAnalysisBundle, list[dict[str, Any]]] | None = None
    if not force_refresh:
        with entry._rail_cache_lock:
            hit_pair = entry.rail_solves.get(rail_solve_key)
            if hit_pair is not None:
                entry.rail_solves.move_to_end(rail_solve_key)
                cloned_bundle = replace(hit_pair[0], return_path_report=None)
                cloned_bundle._envelope = hit_pair[0]._envelope
                cached_rail_pair = (cloned_bundle, hit_pair[1])

    fut_layout: Future[Any] | None = None
    if (
        not skip_board_audits
        and cached_layout is None
        and (force_refresh or not entry.layout_review.has_board(eff_board))
        and stream is None
        and (len(eff_board.traces) + len(eff_board.vias) >= 10_000)
    ):
        with contextlib.suppress(Exception):
            fut_layout = _LARGE_BOARD_WORKER.submit(
                "layout_audit",
                eff_board,
                entry.intent,
                CACHE_ITEM_CAP,
                dict(layout_limit_overrides) if layout_limit_overrides else None,
                perf_active,
                perf_budget.ratio if perf_budget is not None else PERFORMANCE_MODE_RATIO,
            )

    def _run_rp_only() -> BoardReturnPathReport:
        if rp_cached is not None:
            return rp_cached
        with entry.mountings.scope(eff_board):
            computed_rp = scan_board_return_paths(eff_board, merge_radius_mm=rp_merge_radius_mm)
        if return_path_cache is not None:
            return_path_cache.put(rp_cache_key, computed_rp)
        return computed_rp

    def _run_impedance_only() -> dict[str, Any]:
        imp_summary_key = f"{audit_key}:{canonical_json_fingerprint(imp_overrides)}"
        if not force_refresh:
            with entry._rail_cache_lock:
                imp_hit = entry.impedance_summary_cache.get(imp_summary_key)
                if imp_hit is not None:
                    entry.impedance_summary_cache.move_to_end(imp_summary_key)
            if imp_hit is not None:
                return copy.deepcopy(imp_hit)
        imp_rep, _ = _scan_board_impedance_cached(
            eff_board,
            audit_key,
            impedance_cache=impedance_cache,
            force_refresh=force_refresh,
            **imp_overrides,
        )
        serialized_imp = _serialize_impedance_summary(imp_rep)
        cached_copy = copy.deepcopy(serialized_imp)
        with entry._rail_cache_lock:
            entry.impedance_summary_cache[imp_summary_key] = cached_copy
            while len(entry.impedance_summary_cache) > 8:
                entry.impedance_summary_cache.popitem(last=False)
        return serialized_imp

    def _run_layout_task() -> dict[str, Any]:
        if cached_layout is not None:
            return cached_layout
        computed_layout: dict[str, Any] | None = None
        if fut_layout is not None:
            with contextlib.suppress(Exception):
                res_layout = fut_layout.result()
                if isinstance(res_layout, tuple):
                    res_layout, measurements = res_layout
                    if measurements:
                        entry.layout_review.snapshot = (eff_board, *measurements)
                if isinstance(res_layout, dict):
                    computed_layout = res_layout
        # An abandoned helper must not restart the audit locally after cancellation.
        check_solver_cancelled()
        return _run_or_get_cached_layout_audit(
            eff_board,
            entry,
            geometry_hash=geometry_hash,
            layout_limit_overrides=layout_limit_overrides,
            layout_audit_cache=layout_audit_cache,
            force_refresh=force_refresh,
            enrich_mil=True,
            precomputed=computed_layout,
            cache_keys=(layout_hash, overrides_fp),
        )

    impedance_payload: dict[str, Any] | None = None
    layout = _deferred_layout_audit_stub()
    if stream is not None:
        stream.begin("grid_roles")
    try:
        grid = entry.power_grid(dx_mm) if stream is not None or cached_rail_pair is None else None
        roles_payload = inspect_rail_roles(
            board,
            net=target_net,
            intent=entry.intent,
            extra_rail_fields=entry.extra_rail_fields,
        )
    except BaseException:
        if fut_layout is not None and not fut_layout.done():
            fut_layout.cancel()
        raise
    if stream is not None:
        stream.publish(
            "grid_roles",
            {
                "board_token": entry.board_token,
                "geometry_hash": geometry_hash,
                "bbox_mm": list(board_bbox_mm),
                "layers": list(copper_layer_names),
                "roles": roles_payload,
                "parse_warnings": list(board.parse_warnings),
            },
        )
        stream.begin("dc_ir_vias")

    def _solve(with_thermal, *, preview=False):
        return run_board_analysis(
            board,
            discretization=grid,
            net=target_net,
            intent=entry.intent,
            dc_plan=dc_plan,
            **(envelope_policy or {}),
            source_refs=srcs,
            sink_refs=snks,
            voltage_v=voltage_v,
            current_a=current_a,
            sink_currents=sink_currents,
            sink_weights=sink_weights,
            device_powers_w=device_powers_w,
            device_thermal_overrides=device_thermal_overrides,
            thermal_env=thermal_env,
            dx_mm=dx_mm,
            coupled=with_thermal,
            ambient_temp_c=ambient_temp_c,
            skip_return_path=True,
            top_n=CACHE_ITEM_CAP,
            include_loop_gnd=include_loop_gnd and not preview,
            gnd_net=gnd_net,
            roi_zoom=roi_zoom,
            roi_bc_mode=roi_bc_mode,
            calibrate_vias=calibrate_vias,
            port_radius_mm=port_radius_mm,
            roi_dx_mm=roi_dx_mm,
        )

    def _dc_fields(bundle):
        ir_res = bundle.ir_result
        via_rep = bundle.via_report
        if isinstance(rule_overrides, Mapping) and any(
            rule_overrides.get(k) is not None
            for k in ("via_target_temp_rise_c", "via_warn_util_pct", "via_error_util_pct")
        ):
            vc_params = inspect.signature(check_via_currents).parameters
            vc_kwargs: dict[str, Any] = {}
            if (
                rule_overrides.get("via_target_temp_rise_c") is not None
                and "target_temp_rise_c" in vc_params
            ):
                with contextlib.suppress(TypeError, ValueError):
                    val = float(rule_overrides["via_target_temp_rise_c"])
                    if math.isfinite(val) and val > 0.0:
                        vc_kwargs["target_temp_rise_c"] = val
            if (
                rule_overrides.get("via_warn_util_pct") is not None
                and "warn_utilization_ratio" in vc_params
            ):
                with contextlib.suppress(TypeError, ValueError):
                    val = float(rule_overrides["via_warn_util_pct"])
                    if math.isfinite(val) and val > 0.0:
                        vc_kwargs["warn_utilization_ratio"] = val / 100.0
            if (
                rule_overrides.get("via_error_util_pct") is not None
                and "error_utilization_ratio" in vc_params
            ):
                with contextlib.suppress(TypeError, ValueError):
                    val = float(rule_overrides["via_error_util_pct"])
                    if math.isfinite(val) and val > 0.0:
                        vc_kwargs["error_utilization_ratio"] = val / 100.0
            if vc_kwargs:
                via_rep = check_via_currents(ir_res.via_currents, **vc_kwargs)
                bundle.via_report = via_rep

        via_pad_lookup = {
            (round(v.x_mm, 3), round(v.y_mm, 3)): v.pad_mm for v in ir_res.via_currents
        }
        flagged_vias = [v for v in via_rep.assessments if v.status in {"WARNING", "OVERLOAD"}]

        hotspots_payload = []
        for h in ir_res.hotspots[:CACHE_ITEM_CAP]:
            desc = _call_with_thresholds(
                describe_hotspot,
                net=target_net,
                layer=h.layer,
                x_mm=float(h.x_mm),
                y_mm=float(h.y_mm),
                current_density_a_mm2=float(h.current_density_a_per_mm2),
                drop_mv=float(h.ir_drop_mv),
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
        hotspots_payload = _merge_nearby_hotspots(
            hotspots_payload,
            target_net_traces,
            merge_radius_mm=hotspot_merge_radius_mm,
            include_ok=True,
        )

        # Preserve all assessments before projecting to the requested top_n.
        vias_source = flagged_vias if flagged_vias else via_rep.assessments
        vias_payload = []
        for v in vias_source[:CACHE_ITEM_CAP]:
            pad_mm = via_pad_lookup.get((round(v.x_mm, 3), round(v.y_mm, 3)), v.drill_mm * 2.0)
            via_net = v.net or target_net
            vdesc = _call_with_thresholds(
                describe_via,
                via_id=v.via_id,
                net=via_net,
                x_mm=float(v.x_mm),
                y_mm=float(v.y_mm),
                start_layer=v.start_layer,
                end_layer=v.end_layer,
                current_a=float(v.abs_current_a),
                rated_current_a=float(v.rated_current_a),
                utilization=float(v.utilization),
                status=v.status,
                estimated_temp_rise_c=float(v.estimated_temp_rise_c),
                recommended_additional_vias=int(v.recommended_additional_vias),
                drill_mm=float(v.drill_mm),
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
                    "recommended_additional_vias": int(v.recommended_additional_vias),
                    "title": vdesc["title"],
                    "explanation": vdesc["explanation"],
                    "fix_suggestion": vdesc["fix_suggestion"],
                    **_guidance_fields(vdesc),
                }
            )
        return hotspots_payload, vias_payload

    def _snapshot(bundle, fields, heatmaps_payload, safe_current, patch_res=None):
        ir_res = bundle.ir_result
        coupled_res = bundle.coupled_result
        via_rep = bundle.via_report
        rp_rep = bundle.return_path_report
        hotspots_payload, vias_payload = fields
        if rp_rep is not None:
            rp_fixes = patch_res.return_fixes()
            rp_err_tag = (
                f":e{float(thresholds.return_path_error_score):.2f}"
                if thresholds is not None and hasattr(thresholds, "return_path_error_score")
                else ""
            )
            low_speed_pat = (
                str(rule_overrides.get("low_speed_net_pattern")).strip()
                if isinstance(rule_overrides, Mapping)
                and isinstance(rule_overrides.get("low_speed_net_pattern"), str)
                and str(rule_overrides.get("low_speed_net_pattern")).strip()
                else ""
            )
            low_speed_tag = (
                f":ls{canonical_json_fingerprint(low_speed_pat)}" if low_speed_pat else ""
            )
            rp_viol_key = f"{rp_cache_key}{rp_err_tag}{low_speed_tag}:" + canonical_json_fingerprint(
                {
                    fid: [
                        p.patch_id,
                        round(float(p.params["x_mm"]), 4),
                        round(float(p.params["y_mm"]), 4),
                    ]
                    for fid, p in sorted(rp_fixes.items())
                }
            )
            rp_hit: list[dict[str, Any]] | None = None
            if not force_refresh:
                with entry._rail_cache_lock:
                    rp_hit = entry.rp_violations_cache.get(rp_viol_key)
                    if rp_hit is not None:
                        entry.rp_violations_cache.move_to_end(rp_viol_key)
            rp_payload_cached = [dict(row) for row in rp_hit] if rp_hit is not None else None
            if rp_payload_cached is not None:
                rp_payload = rp_payload_cached
            else:
                all_rp_rows = _return_violations(
                    rp_rep.crossings,
                    patch_res,
                    thresholds=thresholds,
                    rule_overrides=rule_overrides,
                )
                rp_payload = all_rp_rows[:CACHE_ITEM_CAP]
                rp_cached_copy = [dict(row) for row in rp_payload]
                with entry._rail_cache_lock:
                    entry.last_rp_crossings = all_rp_rows
                    entry.rp_violations_cache[rp_viol_key] = rp_cached_copy
                    while len(entry.rp_violations_cache) > 8:
                        entry.rp_violations_cache.popitem(last=False)
            if rp_payload_cached is not None and (
                (not low_speed_pat and len(entry.last_rp_crossings) != len(rp_rep.crossings))
                or entry.last_rp_crossings[:CACHE_ITEM_CAP] != rp_payload
            ):
                all_rp_rows = _return_violations(
                    rp_rep.crossings,
                    patch_res,
                    thresholds=thresholds,
                    rule_overrides=rule_overrides,
                )
                with entry._rail_cache_lock:
                    entry.last_rp_crossings = all_rp_rows
            split_total = len(entry.last_rp_crossings) if low_speed_pat else int(rp_rep.total_crossings)
        else:
            rp_payload = []
            split_total = 0
        patches_payload, downgraded_payload = (
            _format_patches_payload(patch_res) if patch_res is not None else ([], [])
        )

        max_drop_mv = float(ir_res.max_ir_drop_v) * 1.0e3
        min_voltage_v = float(ir_res.reference_voltage_v - ir_res.max_ir_drop_v)
        peak_temp_c = (
            quantize_float(coupled_res.thermal_result.peak_temp_c, PREC_TEMP_C)
            if coupled_res is not None
            else None
        )
        peak_temp_rise_c = (
            quantize_float(coupled_res.peak_temp_rise_c, PREC_TEMP_C)
            if coupled_res is not None
            else None
        )
        actual_dx_mm = _q0(ir_res.dx_mm, 4)
        auto_coarsened = actual_dx_mm > (dx_mm * 1.01)
        thermal_runaway_risk = (
            bool(coupled_res.thermal_runaway_risk) if coupled_res is not None else False
        )
        coupled_converged = bool(coupled_res.converged) if coupled_res is not None else None

        device_junctions_payload: list[dict[str, Any]] | None = None
        max_junction_temp_c: float | None = None
        over_temp_devices: int | None = None
        if coupled_res is not None:
            (
                device_junctions_payload,
                max_junction_temp_c,
                over_temp_devices,
            ) = _build_device_junctions_summary(
                getattr(coupled_res.thermal_result, "device_results", None)
            )

        findings_payload = _build_findings_list(
            target_net=target_net,
            voltage_v=voltage_v,
            ambient_temp_c=ambient_temp_c,
            hotspots=hotspots_payload,
            vias=vias_payload,
            splits=rp_payload,
            coupled_res=coupled_res,
            traces=target_net_traces,
            thresholds=thresholds,
            board=board,
        )
        rail_drop = _rail_drop_finding(
            target_net=target_net,
            voltage_v=voltage_v,
            max_drop_mv=max_drop_mv,
            sink_voltages_v=dict(getattr(ir_res, "sink_voltages_v", {}) or {}),
            reference_voltage_v=float(ir_res.reference_voltage_v),
            board=board,
            findings=findings_payload,
            thresholds=thresholds,
        )
        if rail_drop is not None:
            findings_payload.insert(_rail_drop_insert_index(findings_payload, rail_drop), rail_drop)
        _link_findings_to_patches(findings_payload, patches_payload)
        findings_payload = _dedupe_findings_by_fix(findings_payload)
        if layout["finding_count"]:
            _append_manual_layout_findings(findings_payload, layout)
        for f in findings_payload:
            n = int(f.get("merged_count", 1))
            if n > 1 and f.get("category") != "return_path" and f.get("measured_text"):
                f["measured_text"] = f"{f['measured_text']}（沿这段线共有 {n} 处类似热点，已合并）"

        basis = bundle.precheck.get("current_purpose", "operating")
        finalized = _finalize_analysis_summary(
            target_net=target_net,
            voltage_v=voltage_v,
            max_drop_mv=max_drop_mv,
            peak_j_a_per_mm2=float(ir_res.peak_current_density_a_per_mm2),
            peak_temp_c=peak_temp_c,
            ambient_temp_c=ambient_temp_c,
            overloaded_vias_count=int(via_rep.overloaded_count),
            warning_vias_count=int(via_rep.warning_count),
            split_crossings_count=split_total,
            proposed_patches_count=len(patches_payload),
            island_count=int(ir_res.island_count),
            thermal_runaway_risk=thermal_runaway_risk,
            auto_coarsened=auto_coarsened,
            actual_dx_mm=actual_dx_mm,
            thresholds=thresholds,
            layout=layout,
            safe_current=safe_current,
            health_basis=basis,
            precheck=bundle.precheck,
            coupled=coupled_res is not None,
            over_temp_devices=over_temp_devices,
            include_layout_summary_text=True,
        )
        loop_ir_payload = _serialize_optional_solver_result(bundle.loop_ir_result)
        roi_payload = _serialize_optional_solver_result(bundle.roi_result)
        summary_dict: dict[str, Any] = {
            "net": target_net,
            "primary_layer": _analysis_primary_layer(entry, target_net, heatmaps_payload),
            "precheck": bundle.precheck,
            "safe_current_envelope": safe_current,
            "health_basis": basis,
            "source_refs": sorted(srcs),
            "sink_refs": sorted(snks),
            "voltage_v": _q0(voltage_v, PREC_V),
            "current_a": _q0(current_a, PREC_A),
            "max_drop_mv": _q0(max_drop_mv, PREC_MV),
            "voltage_drop_pct": finalized["voltage_drop_pct"],
            "min_voltage_v": _q0(min_voltage_v, 5),
            "peak_j_a_per_mm2": _q0(ir_res.peak_current_density_a_per_mm2, PREC_J),
            "ambient_temp_c": _q0(ambient_temp_c, PREC_TEMP_C),
            "peak_temp_c": peak_temp_c,
            "peak_temp_rise_c": peak_temp_rise_c,
            "max_junction_temp_c": max_junction_temp_c,
            "over_temp_devices": over_temp_devices,
            "device_junctions": device_junctions_payload,
            "actual_dx_mm": actual_dx_mm,
            "auto_coarsened": auto_coarsened,
            "island_count": int(ir_res.island_count),
            "thermal_runaway_risk": thermal_runaway_risk,
            "coupled_converged": coupled_converged,
            "layout_findings_count": layout["finding_count"],
            "health_level": finalized["health_level"],
            "overall_summary": finalized["overall_summary"],
            "top_actions": finalized["top_actions"],
            "solver_backend": ir_res.solver_used,
            "overloaded_vias_count": int(via_rep.overloaded_count),
            "warning_vias_count": int(via_rep.warning_count),
            "total_vias_count": int(via_rep.total_vias),
            "split_crossings_count": split_total,
            "screened_via_escapes": rp_rep.screened_via_escapes if rp_rep else 0,
            "proposed_patches_count": len(patches_payload),
            "skipped_sinks": sorted(ir_res.skipped_sinks),
            "cache_hit": False,
            "worker_isolated": False,
        }
        if skip_board_audits:
            summary_dict["board_audits_deferred"] = True
        if loop_ir_payload is not None:
            if coupled_res is not None and getattr(coupled_res, "return_net", None):
                th = coupled_res.thermal_result
                loop_ir_payload.update(
                    device_power_w=coupled_res.device_power_w,
                    total_thermal_power_w=coupled_res.total_power_w,
                    ambient_heat_w=th.ambient_heat_w,
                    clamp_heat_w=sum(th.clamp_heat_w),
                    heat_balance_error_w=th.heat_balance_error_w,
                )
            loop_mv = _extract_loop_drop_mv(loop_ir_payload)
            if loop_mv is not None:
                summary_dict["loop_drop_mv"] = _q0(loop_mv, PREC_MV)
            if loop_ir_payload.get("gnd_bounce_mv") is not None:
                summary_dict["gnd_bounce_mv"] = _q0(
                    float(loop_ir_payload["gnd_bounce_mv"]), PREC_MV
                )
            if loop_ir_payload.get("power_drop_mv") is not None:
                summary_dict["power_drop_mv"] = _q0(
                    float(loop_ir_payload["power_drop_mv"]), PREC_MV
                )

        from eprjphys.core.accuracy_catalog import tags

        full_payload = {
            "ok": True,
            "models": {"via": tags("via_dc"), "temperature": tags("thermal"), "pdn": tags("pdn")},
            "board_token": entry.board_token,
            "geometry_hash": geometry_hash,
            "parse_warnings": list(board.parse_warnings),
            "summary": summary_dict,
            "roles": roles_payload,
            "loop_ir": loop_ir_payload,
            "roi_refinement": roi_payload,
            "contact_calibration": getattr(ir_res, "contact_calibration", None),
            "impedance": impedance_payload,
            "bbox_mm": list(board_bbox_mm),
            "layers": list(copper_layer_names),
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
        _stamp_performance_metadata(full_payload, perf_budget)
        return full_payload

    # The cold hook runs synchronously, before the thermal matrix is assembled.
    # Keep only the envelope (not a second full field) after the preview.
    early_request = early_envelope = None

    def _emit_dc(cold, fields, maps):
        nonlocal early_request, early_envelope
        first = _snapshot(cold, fields, maps, {})
        stream.publish("dc_ir_vias", first, full=True)
        stream.begin("safe_current_envelope")
        early_request = cold.envelope_request
        early_envelope = cold.safe_current_envelope
        summary = first["summary"]
        summary["health_level"] = envelope_health(summary["health_level"], early_envelope)
        if early_envelope and (
            summary["health_basis"] == "unit_current_trial"
            or early_envelope.get("decision") in {"exceeds", "allocation_sensitive"}
        ):
            label = cold.precheck.get("trial_label_zh")
            summary["overall_summary"] = (f"{label}。" if label else "") + early_envelope["summary_zh"]
        summary["safe_current_envelope"] = early_envelope
        stream.publish("safe_current_envelope", first)
        if coupled:
            stream.begin("thermal_coupled")

    def _on_cold(ir_cold):
        if "dc_ir_vias" in stream.finished:
            return
        stream.job.check()
        preview = BoardAnalysisBundle(
            board=eff_board,
            target_net=target_net,
            source_refs=srcs,
            sink_refs=snks,
            voltage_v=voltage_v,
            current_a=current_a,
            ir_result=ir_cold,
            coupled_result=None,
            return_path_report=None,
            via_report=check_via_currents(
                ir_cold.via_currents,
                ambient_temp_c=ambient_temp_c,
                top_n=CACHE_ITEM_CAP,
            ),
            precheck=dc_plan.result(dc_reference(ir_cold), coupled=True),
            envelope_request=envelope_spec(
                eff_board,
                entry.intent.get_rail(target_net),
                dc_plan,
                net=target_net,
                source_refs=srcs,
                sink_refs=snks,
                sink_currents=sink_currents,
                sink_weights=sink_weights,
                dx_mm=dx_mm,
                include_loop_gnd=include_loop_gnd,
                gnd_net=gnd_net,
                nominal_currents=nominal_loads(entry.intent.analysis, target_net),
                policy=EnvelopePolicy.from_options(
                    entry.intent.analysis.get("safe_current_envelope") or {},
                    envelope_policy or {},
                ),
                max_grid_cells=12_000
                if perf_active and len(board.copper_layers()) >= 6
                else DEFAULT_POWER_GRID_CELLS,
            ),
        )
        _emit_dc(preview, _dc_fields(preview), _build_heatmaps_payload(ir_cold, None))

    heatmaps_payload_opt = None
    try:
        with contextlib.ExitStack() as handlers:
            if stream is not None and coupled:
                supports_hook = (
                    "on_cold_dc"
                    in inspect.signature(solve_coupled_electro_thermal_from_board).parameters
                )
                if supports_hook and cached_rail_pair is None:
                    handlers.callback(stream.job.tracker.register_callback("cold_dc", _on_cold))
                else:
                    # Independent bridge builds lack a thermal hook. Reuse the same
                    # CachedDiscretization, without running a redundant loop solve.
                    _on_cold(_solve(False, preview=True).ir_result)
            if cached_rail_pair is not None:
                bundle, heatmaps_payload_opt = cached_rail_pair
            else:
                bundle = _solve(coupled)
        if stream is not None:
            stream.job.check()
        elif not skip_return_path:
            bundle.return_path_report = _run_rp_only()
            impedance_payload = _run_impedance_only()
        fields = _dc_fields(bundle)
        heatmaps_payload = (
            heatmaps_payload_opt
            if heatmaps_payload_opt is not None
            else _build_heatmaps_payload(
                bundle.ir_result, bundle.coupled_result, coupled_requested=coupled
            )
        )
        if stream is not None and "dc_ir_vias" not in stream.finished:
            _emit_dc(bundle, fields, heatmaps_payload)
        if early_envelope is not None and bundle.envelope_request == early_request:
            bundle._envelope = early_envelope
        safe_current = bundle.safe_current_envelope
        if stream is not None:
            if coupled or include_loop_gnd or roi_zoom:
                solved = _snapshot(bundle, fields, heatmaps_payload, safe_current)
                if coupled:
                    stream.publish("thermal_coupled", solved, full=True)
                if include_loop_gnd or roi_zoom:
                    stream.begin("loop_and_roi")
                    stream.publish("loop_and_roi", solved, full=True)
            stream.begin("rail_patches")

        patch_res = _generate_bridge_patches(entry, bundle, rule_overrides=rule_overrides)
    except BaseException:
        if fut_layout is not None and not fut_layout.done():
            fut_layout.cancel()
        raise
    if stream is None:
        if not skip_board_audits:
            layout = _run_layout_task()
        full_payload = _snapshot(bundle, fields, heatmaps_payload, safe_current, patch_res)
    else:
        full_payload = _snapshot(bundle, fields, heatmaps_payload, safe_current, patch_res)
        stream.publish("rail_patches", full_payload, full=True)
        audits = {}
        if not skip_return_path:
            audits.update(return_path=_run_rp_only, impedance=_run_impedance_only)
        if not skip_board_audits:
            audits["layout_audit"] = _run_layout_task

        def _audit(stage, fn):
            stream.begin(stage)
            return fn()

        if audits:
            # Each audit needs a distinct context copy, in particular for the
            # vault-keyed cache and performance budget. Only this thread merges.
            workers = max(
                1,
                min(
                    len(audits),
                    perf_budget.cpu_threads if perf_active else 3,
                    _outer_pool_max_workers(),
                ),
            )
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="board-audit") as pool:
                futures = {
                    pool.submit(contextvars.copy_context().run, _audit, stage, fn): stage
                    for stage, fn in audits.items()
                }
                try:
                    for future in as_completed(futures):
                        stream.job.check()
                        stage = futures[future]
                        if stage == "return_path":
                            bundle.return_path_report = future.result()
                            patch_res = _generate_bridge_patches(
                                entry, bundle, rule_overrides=rule_overrides
                            )
                        elif stage == "impedance":
                            impedance_payload = future.result()
                        else:
                            layout = future.result()
                        full_payload = _snapshot(
                            bundle, fields, heatmaps_payload, safe_current, patch_res
                        )
                        stream.publish(stage, full_payload, full=True)
                except BaseException:
                    for future in futures:
                        future.cancel()
                    raise
        stream.job.check()

    if cached_rail_pair is None:
        stored_b = replace(bundle, return_path_report=None)
        stored_b._envelope = bundle._envelope
        with entry._rail_cache_lock:
            entry.rail_solves[rail_solve_key] = (stored_b, heatmaps_payload)
            while len(entry.rail_solves) > 8:
                entry.rail_solves.popitem(last=False)
    entry.last_bundles[target_net] = bundle
    entry.last_patches[target_net] = full_payload["patches"]
    return full_payload, round((time.perf_counter() - t0) * 1000.0, 2)


def _provenance_source(cache_source: str) -> str:
    """Map an `AnalysisCache.get()` status to the public provenance `source` vocabulary."""
    return {"memory": "cache_memory", "disk": "cache_disk"}.get(str(cache_source), "solved")


def _build_provenance(
    *,
    scope: str,
    net: str | None,
    revision: Mapping[str, Any] | None,
    conditions: Mapping[str, Any],
    geometry_hash: str | None,
    computed_at: str | None,
    source: str,
    include_computed_at: bool = True,
    **extra: Any,
) -> dict[str, Any]:
    """Uniform provenance block so every physics number can show scope/rev/conditions/source."""
    rev = dict(revision) if revision else {"kind": "working", "sha": None, "dirty": None}
    cond = {str(k): v for k, v in conditions.items() if v is not None}
    ts: str | None = (computed_at or datetime.now(UTC).isoformat()) if include_computed_at else None
    prov: dict[str, Any] = {
        "scope": scope,
        "net": net,
        "revision": rev,
        "conditions": cond,
        "conditions_hash": conditions_hash(cond),
        "geometry_hash": geometry_hash or None,
        "computed_at": ts,
        "source": source,
    }
    prov.update(extra)
    return prov


def _working_revision(
    repo_root: str | None,
    board_path: str | None,
    *,
    canonical_sha256: str | None = None,
) -> dict[str, Any]:
    """Best-effort `{kind: working, sha: HEAD, dirty}` for a working-copy board.

    Never raises; unknown fields stay ``None`` (e.g. a live board without a repo).
    """
    rev: dict[str, Any] = {"kind": "working", "sha": None, "dirty": None}
    if not repo_root:
        return rev
    with contextlib.suppress(Exception):
        repo = HardwareRepo(repo_root)
        if not repo.is_initialized():
            return rev
        head: dict[str, Any] | None = None
        with contextlib.suppress(RefNotFoundError):
            head = repo.get_commit("HEAD")
        if head is None:
            rev["dirty"] = True
            return rev
        rev["sha"] = head.get("commit_id") or repo.resolve_ref("HEAD")
        if canonical_sha256:
            rev["dirty"] = canonical_sha256 != head.get("canonical_sha256")
        elif board_path:
            board_p = _vcs_resolve_path(board_path, repo.root_dir)
            if board_p.exists():
                rev["dirty"] = repo.status(board_p).get("state") != "clean"
    return rev


def _analysis_conditions(
    *,
    current_a: float,
    voltage_v: float,
    ambient_c: float,
    dx_mm: float,
    coupled: bool,
    skip_return_path: bool,
    srcs: Sequence[str] | None = None,
    snks: Sequence[str] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    cond: dict[str, Any] = {
        "current_a": round(float(current_a), 6),
        "voltage_v": round(float(voltage_v), 6),
        "ambient_c": round(float(ambient_c), 4),
        "dx_mm": round(float(dx_mm), 6),
        "coupled": bool(coupled),
        "skip_return_path": bool(skip_return_path),
    }
    if srcs:
        cond["sources"] = sorted(str(s) for s in srcs)
    if snks:
        cond["sinks"] = sorted(str(s) for s in snks)
    for k, v in (extra or {}).items():
        if v is not None and v != {} and v != []:
            cond[str(k)] = v
    return cond


def _analysis_revision(req: Mapping[str, Any]) -> dict[str, Any]:
    repo_root = req.get("repo_root")
    board_path = req.get("board_path")
    return _working_revision(
        repo_root if isinstance(repo_root, str) else None,
        board_path if isinstance(board_path, str) else None,
    )


def _materialize_analysis_response(
    cache_entry: dict[str, Any],
    *,
    top_n: int,
    request_t0: float,
    cache_hit: bool,
    cache_source: str,
    entry: CachedBoardEntry,
    include_timing: bool = False,
    seal: bool = True,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Slice a cached full payload to `top_n` and isolate volatile timings into HTTP headers."""
    full = cache_entry["payload"]
    full_hotspots: list[dict[str, Any]] = full["hotspots"]
    full_vias: list[dict[str, Any]] = full["overloaded_vias"]
    full_splits: list[dict[str, Any]] = full["return_path_violations"]
    full_findings: list[dict[str, Any]] = full["findings"]

    hotspots = full_hotspots[:top_n]
    vias = full_vias[:top_n]
    splits = full_splits[:top_n]
    findings = full_findings[: max(top_n * 3, 20)]
    raw_layout = full.get("layout_audit")
    if isinstance(raw_layout, dict) and raw_layout:
        # Shallow-copy container and copy only the sliced top_n items rather than
        # deep-copying up to 200+ findings/loops only to discard most of them.
        layout = dict(raw_layout)
        for key, omitted in (("findings", "omitted"), ("decoupling_loops", "loops_omitted")):
            items = raw_layout.get(key) or ()
            sliced = list(items[:top_n])
            layout[key] = sliced
            layout[omitted] = int(raw_layout.get(omitted, 0)) + (len(items) - len(sliced))
    else:
        layout = {}

    elapsed_ms = _q0((time.perf_counter() - request_t0) * 1000.0, 2)
    compute_ms = _q0(float(cache_entry.get("compute_elapsed_ms", 0.0)), 2)
    cached_ts = float(cache_entry.get("cached_ts", time.time()))
    age_s = 0.0 if not cache_hit else _q0(max(0.0, time.time() - cached_ts), 2)

    summary = dict(full["summary"])
    heatmaps = full["heatmaps"]
    if "primary_layer" not in summary:
        # A v9 disk hit may predate these additive view fields. Reuse its solution
        # and upgrade only the response, never a shared cached object.
        heatmaps = [{**hm, **_drop_fields(hm["drop_mv"])} for hm in heatmaps]
        summary["primary_layer"] = _analysis_primary_layer(entry, summary["net"], heatmaps)
    summary.pop("elapsed_ms", None)
    summary["cache_hit"] = bool(cache_hit)
    summary["counts"] = {
        "hotspots": {"total": len(full_hotspots), "shown": len(hotspots)},
        "vias": {"total": len(full_vias), "shown": len(vias)},
        "splits": {"total": int(summary["split_crossings_count"]), "shown": len(splits)},
    }

    cache_meta: dict[str, Any] = {
        "hit": bool(cache_hit),
        "source": cache_source,
        "cache_key": str(cache_entry["cache_key"])[:16],
    }
    if include_timing:
        summary["elapsed_ms"] = elapsed_ms
        cache_meta["cached_at"] = str(cache_entry["cached_at"])
        cache_meta["age_s"] = age_s
        cache_meta["compute_elapsed_ms"] = compute_ms

    timing_headers = {
        "X-EprjPhys-Elapsed-Ms": f"{elapsed_ms:.2f}",
        "X-EprjPhys-Compute-Ms": f"{compute_ms:.2f}",
        "X-EprjPhys-Cache-Age-S": f"{age_s:.2f}",
    }

    raw_imp = full.get("impedance")
    impedance_out: dict[str, Any] | None = None
    if isinstance(raw_imp, Mapping):
        impedance_out = dict(raw_imp)
        se_full = raw_imp.get("single_ended_checks")
        dp_full = raw_imp.get("diff_pair_checks")
        impedance_out["single_ended_checks"] = (
            list(se_full[:top_n]) if isinstance(se_full, list) else []
        )
        impedance_out["diff_pair_checks"] = (
            list(dp_full[:top_n]) if isinstance(dp_full, list) else []
        )

    payload = {
        "ok": True,
        "board_token": entry.board_token,
        "geometry_hash": full["geometry_hash"],
        "parse_warnings": list(full.get("parse_warnings") or []),
        "cache": cache_meta,
        "summary": summary,
        "roles": full.get("roles"),
        "loop_ir": full.get("loop_ir"),
        "roi_refinement": full.get("roi_refinement"),
        "contact_calibration": full.get("contact_calibration"),
        "impedance": impedance_out,
        "bbox_mm": full["bbox_mm"],
        "layers": full["layers"],
        "hotspots": hotspots,
        "overloaded_vias": vias,
        "return_path_violations": splits,
        "patches": full["patches"],
        "downgraded": full["downgraded"],
        "findings": findings,
        "device_junctions": full.get("device_junctions"),
        "heatmaps": heatmaps,
        "layout_audit": layout,
    }
    if full.get("performance_mode"):
        payload["performance_mode"] = True
    if "performance_budget" in full:
        payload["performance_budget"] = full["performance_budget"]
    with entry._rail_cache_lock:
        if (
            full_splits
            and entry.last_rp_crossings is not full_splits
            and (
                len(entry.last_rp_crossings) != summary["split_crossings_count"]
                or entry.last_rp_crossings[: len(full_splits)] != full_splits
            )
        ):
            entry.last_rp_crossings = full_splits
        entry.last_analysis_payload = dict(payload)
        entry.analysis_history.append({
            "time": time.time(), "summary": dict(summary),
            "geometry_hash": entry.geometry_hash,
            "analysis_key": payload.get("analysis_key"),
        })
        del entry.analysis_history[:-50]
    if not seal:
        return payload, timing_headers
    return seal_structured_dict(payload, build_watermark_payload(surface="ext_ui")), timing_headers


def _analysis_cache_record(entry, cache_key, payload, elapsed_ms):
    now = time.time()
    return {
        "schema_version": CACHE_SCHEMA_VERSION,
        "cache_key": cache_key,
        "geometry_hash": entry.geometry_hash,
        "board_token": entry.board_token,
        "cached_at": datetime.fromtimestamp(now, tz=UTC).isoformat(),
        "cached_ts": now,
        "compute_elapsed_ms": elapsed_ms,
        "payload": payload,
    }


def _analyze_cached_board_with_headers(
    cache: BoardCache,
    req: dict[str, Any],
    *,
    analysis_cache: AnalysisCache | None = None,
    return_path_cache: _ReturnPathCache | None = None,
    impedance_cache: _ImpedanceCache | None = None,
    layout_audit_cache: _LayoutAuditCache | None = None,
    solve_semaphore: threading.Semaphore | None = None,
    key_lock_getter: Any = None,
    seal: bool = True,
    probe_only: bool = False,
    stream: _AnalysisStream | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    t0 = time.perf_counter()
    token_raw = req.get("board_token")
    if token_raw is not None and not isinstance(token_raw, str):
        raise BridgeValidationError("Parameter 'board_token' must be a string.")
    token = (token_raw or "").strip()
    if not token:
        raise BridgeValidationError("Missing required field 'board_token'.")
    entry = cache.get(token)
    if entry is None:
        raise BoardTokenNotFoundError(
            f"Unknown or evicted board_token '{token}'. Re-run /api/v1/inspect."
        )

    target_net, srcs, snks, voltage_v, current_a = _resolve_cached_rail_inputs(entry, req)
    dx_mm = _parse_finite_float(
        req.get("dx_mm", 0.5),
        "dx_mm",
        min_val=MIN_DX_MM,
        max_val=MAX_DX_MM,
    )
    coupled = bool(req.get("coupled", False))
    skip_board_audits = bool(req.get("skip_board_audits", False))
    skip_return_path = bool(req.get("skip_return_path", False)) or skip_board_audits
    top_n = _parse_bounded_int(
        req.get("top_n", 10),
        "top_n",
        min_val=MIN_TOP_N,
        max_val=MAX_TOP_N,
    )
    ambient_temp_c = _parse_finite_float(
        req.get("ambient_temp_c", entry.intent.ambient_temp_c),
        "ambient_temp_c",
        min_val=MIN_AMBIENT_TEMP_C,
        max_val=MAX_AMBIENT_TEMP_C,
    )
    force_refresh = bool(req.get("force_refresh", False))
    include_timing = bool(req.get("include_timing", False))
    explicit_sinks = isinstance(req.get("sink_refs"), list) and len(req["sink_refs"]) > 0
    p3 = _extract_phase3_request_options(entry, req, target_net)
    plan = _dc_plan(entry, req, target_net, voltage_v, current_a, ambient_temp_c, p3, srcs, snks)
    current_a = plan.excitation_a

    geometry_hash = entry.geometry_hash or compute_geometry_hash(entry.board)
    entry.geometry_hash = geometry_hash

    screening = _screening_context(entry, req, target_net)
    layout_limit_overrides = _extract_layout_limit_overrides(req)
    active_perf_budget = current_performance_budget()
    perf_mode_active = bool(req.get("performance_mode", False)) or (
        active_perf_budget is not None and active_perf_budget.enabled
    )
    thermal_ctx = _canonical_thermal_cache_context(
        entry.intent,
        device_thermal_overrides=p3["device_thermal_overrides"],
        request_thermal_env=p3["thermal_env"],
    )
    cache_key = _build_analysis_cache_key(
        context={
            "precheck": plan.inputs(),
            "layout_v1": (
                None if skip_board_audits else _layout_input_hash(entry.board, entry.intent)
            ),
            "layout_limits": layout_limit_overrides,
            "safe_current_envelope": screening,
            "stackup": entry.intent.stackup_preset,
            "rules": req.get("rule_overrides"),
            "board_rules": asdict(entry.board.design_rules) if entry.board.design_rules else None,
            "patch_constraints": asdict(
                _bridge_constraints(entry, req.get("rule_overrides")) or PatchConstraints()
            ),
        },
        geometry_hash=geometry_hash,
        target_net=target_net,
        srcs=srcs,
        snks=snks,
        explicit_sinks=explicit_sinks,
        voltage_v=voltage_v,
        current_a=current_a,
        dx_mm=dx_mm,
        coupled=coupled,
        skip_return_path=skip_return_path,
        ambient_temp_c=ambient_temp_c,
        sink_currents=p3["sink_currents"],
        sink_weights=p3["sink_weights"],
        device_powers_w=p3["device_powers_w"],
        thermal_context=thermal_ctx,
        include_loop_gnd=p3["include_loop_gnd"],
        gnd_net=(
            p3["gnd_net"]
            or (
                entry.intent.get_rail(target_net).return_gnd_net
                if (entry.intent and entry.intent.get_rail(target_net))
                else None
            )
            or (entry.intent.primary_ground_net() if entry.intent else None)
        )
        if p3["include_loop_gnd"]
        else p3["gnd_net"],
        roi_zoom=p3["roi_zoom"],
        roi_bc_mode=p3["roi_bc_mode"],
        calibrate_vias=p3["calibrate_vias"],
        port_radius_mm=p3["port_radius_mm"],
        roi_dx_mm=p3["roi_dx_mm"],
        performance_mode=perf_mode_active,
        skip_board_audits=skip_board_audits,
    )

    prov_conditions = _analysis_conditions(
        current_a=current_a,
        voltage_v=voltage_v,
        ambient_c=ambient_temp_c,
        dx_mm=dx_mm,
        coupled=coupled,
        skip_return_path=skip_return_path,
        srcs=srcs,
        snks=snks,
        extra={
            "precheck": plan.inputs(),
            "safe_current_envelope": screening,
            "sink_currents": p3["sink_currents"],
            "sink_weights": p3["sink_weights"],
            "device_powers_w": p3["device_powers_w"],
            "include_loop_gnd": p3["include_loop_gnd"] or None,
            "roi_zoom": p3["roi_zoom"] or None,
            "roi_bc_mode": p3["roi_bc_mode"] if p3["roi_bc_mode"] != "flux_matched" else None,
            "calibrate_vias": p3["calibrate_vias"] or None,
            "port_radius_mm": p3["port_radius_mm"],
            "roi_dx_mm": p3["roi_dx_mm"],
            "skip_board_audits": True if skip_board_audits else None,
        },
    )
    prov_revision = _analysis_revision(req)

    def _with_provenance(
        result: tuple[dict[str, Any], dict[str, str]],
        record: Mapping[str, Any],
        cache_source: str,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        payload_out, headers_out = result
        computed_iso = str(record.get("cached_at") or "") or datetime.now(UTC).isoformat()
        headers_out["X-EprjPhys-Computed-At"] = computed_iso
        payload_out["provenance"] = _build_provenance(
            scope="net",
            net=target_net,
            revision=prov_revision,
            conditions=prov_conditions,
            geometry_hash=geometry_hash,
            computed_at=computed_iso,
            source=_provenance_source(cache_source),
            include_computed_at=include_timing,
        )
        return payload_out, headers_out

    if analysis_cache is not None and not force_refresh:
        cached_entry, source = analysis_cache.get(cache_key, record_miss=False)
        if cached_entry is not None:
            return _with_provenance(
                _materialize_analysis_response(
                    cached_entry,
                    top_n=top_n,
                    request_t0=t0,
                    cache_hit=True,
                    cache_source=source,
                    entry=entry,
                    include_timing=include_timing,
                    seal=seal,
                ),
                cached_entry,
                source,
            )

    if probe_only:
        return {}, {}

    key_lock = key_lock_getter(cache_key) if key_lock_getter is not None else threading.Lock()
    with key_lock:
        if analysis_cache is not None and not force_refresh:
            cached_entry, source = analysis_cache.get(cache_key)
            if cached_entry is not None:
                return _with_provenance(
                    _materialize_analysis_response(
                        cached_entry,
                        top_n=top_n,
                        request_t0=t0,
                        cache_hit=True,
                        cache_source=source,
                        entry=entry,
                        include_timing=include_timing,
                        seal=seal,
                    ),
                    cached_entry,
                    source,
                )

        if solve_semaphore is not None:
            solve_semaphore.acquire()
        try:
            if analysis_cache is not None:
                entry.expire_rail_results(analysis_cache._ttl)
            full_payload, compute_elapsed_ms = _compute_full_analysis_payload(
                entry,
                stream=stream,
                dc_plan=plan,
                envelope_policy=screening["policy"],
                target_net=target_net,
                srcs=srcs,
                snks=snks,
                voltage_v=voltage_v,
                current_a=current_a,
                dx_mm=dx_mm,
                coupled=coupled,
                skip_return_path=skip_return_path,
                ambient_temp_c=ambient_temp_c,
                force_refresh=force_refresh,
                return_path_cache=return_path_cache,
                impedance_cache=impedance_cache,
                layout_audit_cache=layout_audit_cache,
                skip_board_audits=skip_board_audits,
                sink_currents=p3["sink_currents"],
                sink_weights=p3["sink_weights"],
                device_powers_w=p3["device_powers_w"],
                device_thermal_overrides=p3["device_thermal_overrides"],
                thermal_env=p3["thermal_env"],
                include_loop_gnd=p3["include_loop_gnd"],
                gnd_net=p3["gnd_net"],
                roi_zoom=p3["roi_zoom"],
                roi_bc_mode=p3["roi_bc_mode"],
                calibrate_vias=p3["calibrate_vias"],
                port_radius_mm=p3["port_radius_mm"],
                roi_dx_mm=p3["roi_dx_mm"],
                rule_overrides=req.get("rule_overrides")
                if isinstance(req.get("rule_overrides"), dict)
                else None,
                layout_limit_overrides=layout_limit_overrides,
            )
        finally:
            if solve_semaphore is not None:
                solve_semaphore.release()

        if stream is not None:
            stream.job.check()
        cache_record = _analysis_cache_record(entry, cache_key, full_payload, compute_elapsed_ms)
        if analysis_cache is not None:
            analysis_cache.put(cache_key, cache_record)

    return _with_provenance(
        _materialize_analysis_response(
            cache_record,
            top_n=top_n,
            request_t0=t0,
            cache_hit=False,
            cache_source="computed",
            entry=entry,
            include_timing=include_timing,
            seal=seal,
        ),
        cache_record,
        "computed",
    )


def _analyze_cached_board(
    cache: BoardCache,
    req: dict[str, Any],
    *,
    analysis_cache: AnalysisCache | None = None,
    return_path_cache: _ReturnPathCache | None = None,
    impedance_cache: _ImpedanceCache | None = None,
    layout_audit_cache: _LayoutAuditCache | None = None,
    solve_semaphore: threading.Semaphore | None = None,
    key_lock_getter: Any = None,
) -> dict[str, Any]:
    payload, _ = _analyze_cached_board_with_headers(
        cache,
        req,
        analysis_cache=analysis_cache,
        return_path_cache=return_path_cache,
        impedance_cache=impedance_cache,
        layout_audit_cache=layout_audit_cache,
        solve_semaphore=solve_semaphore,
        key_lock_getter=key_lock_getter,
    )
    return payload
