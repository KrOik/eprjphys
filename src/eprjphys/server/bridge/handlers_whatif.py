"""HTTP mixin for previews, what-if, recheck, comparison, rail scan, and intent."""

from __future__ import annotations

import copy
import hashlib
import tempfile
from collections.abc import Mapping
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

import eprjphys.pipeline as _pipeline
from eprjphys.adapters.topology import complete_rail_roles, draft_project_intent
from eprjphys.core.dc_precheck import DEFAULT_POWER_GRID_CELLS
from eprjphys.core.intent import PowerIntent
from eprjphys.core.payload import PREC_MM, dumps_canonical, sanitize_error_text
from eprjphys.core.performance_mode import performance_budget_scope
from eprjphys.core.vault_crypto import vault_key_fingerprint
from eprjphys.core.watermark import maybe_seal_structured_dict
from eprjphys.orchestration.comparison import comparison_origin as _comparison_origin
from eprjphys.orchestration.summaries import build_html_report_data
from eprjphys.patching.line_edits import LINE_KINDS
from eprjphys.patching.models import PatchKind
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.pipeline import (
    BoardAnalysisBundle,
    inspect_rail_roles,
    intent_from_dict,
    intent_to_dict,
    load_or_draft_intent,
    render_comparison_html,
    run_board_analysis,
    run_recheck,
    run_what_if,
    save_intent,
    scan_all_rails,
)
from eprjphys.pipeline import (
    bundle_metrics_dict as _bundle_metrics_dict,
)
from eprjphys.pipeline import (
    safe_load_power_intent as _safe_load_power_intent,
)
from eprjphys.report.html_report import render_interactive_html_report
from eprjphys.server.progressive_jobs import job_stages
from eprjphys.services.output_paths import reject_protected_metadata_dirs
from eprjphys.solvers.field_whatif import evaluate_whatif_local_roi
from eprjphys.vcs.store import HardwareRepo, VcsError

from .analysis import (
    _analyze_cached_board_with_headers,
    _dc_scan_grid_key,
    _extract_phase3_request_options,
    _screening_limits,
)
from .common import (
    MAX_AMBIENT_TEMP_C,
    MAX_DX_MM,
    MAX_TOP_N,
    MIN_AMBIENT_TEMP_C,
    MIN_DX_MM,
    MIN_TOP_N,
    BridgeValidationError,
    VaultAccessDeniedError,
    _parse_bounded_int,
    _parse_finite_float,
    _q0,
    _stamp_performance_metadata,
    _vcs_opt_str,
)
from .context import DomainController
from .findings import (
    _compute_what_if_delta_metrics,
    _format_patches_payload,
    _generate_bridge_patches,
    _is_widen_patch_dict,
    _parse_candidate_patch_dict,
)
from .heatmaps import _build_heatmaps_payload
from .inspect import _resolve_cached_rail_inputs
from .studies import _build_what_if_model_scope, _preview_dc_via, _preview_return
from .workspace import (
    _ensure_managed_baseline,
    _managed_workspaces_root,
    _scope_intent_review,
    _snapshot_managed_repair,
    _write_managed_file,
)

if TYPE_CHECKING:
    from .cache import CachedBoardEntry
    from .server import BridgeServer


_INTENT_ALLOWED_SUFFIXES: frozenset[str] = frozenset({".yaml", ".yml"})


def _resolve_intent_anchor_root(
    *,
    repo_root: str | None,
    board_path: str | None,
    entry: CachedBoardEntry | None,
) -> Path | None:
    """Resolve the anchoring directory for bridge intent file reads/writes."""
    if repo_root is not None:
        if "\x00" in repo_root:
            raise BridgeValidationError(
                "Invalid null byte in 'repo_root'.", error_code="INVALID_PARAM"
            )
        return Path(repo_root).resolve()
    if board_path is not None:
        if "\x00" in board_path:
            raise BridgeValidationError(
                "Invalid null byte in 'board_path'.", error_code="INVALID_PARAM"
            )
        return Path(board_path).resolve().parent
    if entry is not None and not entry.workspace_error:
        if entry.managed_workspace_root:
            return Path(entry.managed_workspace_root).resolve()
        if entry.managed_board_path:
            return Path(entry.managed_board_path).resolve().parent
    return None


def _validate_intent_path(
    raw_path: str,
    *,
    anchor_root: Path | None,
    field_name: str = "intent_path",
) -> Path:
    """Validate an intent file path for anchoring, containment, suffix, symlinks, and metadata dirs."""
    cleaned = raw_path.strip()
    if not cleaned:
        raise BridgeValidationError(
            f"Parameter '{field_name}' must be a non-empty string.",
            error_code="INVALID_PARAM",
        )
    if "\x00" in cleaned:
        raise BridgeValidationError(
            f"Invalid null byte in '{field_name}'.",
            error_code="INVALID_PARAM",
        )

    candidate = Path(cleaned)
    safe_raw = sanitize_error_text(cleaned)
    if ".." in candidate.parts or ".." in Path(cleaned.replace("\\", "/")).parts:
        raise BridgeValidationError(
            f"Path traversal ('..') is forbidden in '{field_name}': {safe_raw!r}",
            error_code="INVALID_PARAM",
        )

    if anchor_root is None:
        raise BridgeValidationError(
            f"Parameter '{field_name}' requires 'repo_root', 'board_path', or a workspace-backed 'board_token'.",
            error_code="INVALID_PARAM",
        )

    base_root = anchor_root.resolve()
    raw_target = candidate if candidate.is_absolute() else (base_root / candidate)

    if raw_target.is_symlink():
        raise BridgeValidationError(
            f"Parameter '{field_name}' cannot target a symbolic link.",
            error_code="INVALID_PARAM",
        )

    if not candidate.is_absolute():
        cur = base_root
        for part in candidate.parts:
            cur = cur / part
            if cur.is_symlink():
                raise BridgeValidationError(
                    f"Parameter '{field_name}' cannot traverse a symbolic link.",
                    error_code="INVALID_PARAM",
                )
    elif candidate.is_relative_to(base_root):
        cur = base_root
        for part in candidate.relative_to(base_root).parts:
            cur = cur / part
            if cur.is_symlink():
                raise BridgeValidationError(
                    f"Parameter '{field_name}' cannot traverse a symbolic link.",
                    error_code="INVALID_PARAM",
                )

    resolved = raw_target.resolve()
    if resolved == base_root or not resolved.is_relative_to(base_root):
        raise BridgeValidationError(
            f"Parameter '{field_name}' must stay inside the workspace, repository, or board directory.",
            error_code="INVALID_PARAM",
        )

    if (
        candidate.suffix.lower() not in _INTENT_ALLOWED_SUFFIXES
        or resolved.suffix.lower() not in _INTENT_ALLOWED_SUFFIXES
    ):
        raise BridgeValidationError(
            f"Parameter '{field_name}' must end with .yaml or .yml.",
            error_code="INVALID_PARAM",
        )

    managed_root = _managed_workspaces_root()
    metadata_check_path = (
        resolved.relative_to(managed_root) if resolved.is_relative_to(managed_root) else resolved
    )
    try:
        reject_protected_metadata_dirs(metadata_check_path, safe_raw)
    except ValueError as exc:
        raise BridgeValidationError(str(exc), error_code="INVALID_PARAM") from exc

    return resolved


class WhatIfController(DomainController):
    """Domain controller for previews, what-if, recheck, comparison, rail scan, and intent."""

    if TYPE_CHECKING:
        server: BridgeServer

    def _handle_study_preview(self, body: bytes, *, dc: bool) -> dict[str, Any]:
        data = self._decode_json_object(body)
        entry = self.ctx.board._require_cached_entry(data.get("board_token"))
        perf_enabled, perf_ratio = self.ctx.board._resolve_performance_mode(data, entry.board)
        with (
            self._maybe_enforce_session_routing(data),
            self.server.solve_semaphore,
            entry.mountings.scope(entry.board),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            result = _preview_dc_via(entry, data) if dc else _preview_return(entry, data)
        if isinstance(result, dict):
            _stamp_performance_metadata(result, perf_budget)
        payload = maybe_seal_structured_dict(
            result,
            surface="ext_ui",
            build_stamp=self.server.build_info.get("build_stamp", ""),
        )
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_what_if(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        entry = self.ctx.board._require_cached_entry(data.get("board_token"))
        target_net, srcs, snks, voltage_v, current_a = _resolve_cached_rail_inputs(entry, data)
        dx_mm = _parse_finite_float(
            data.get("dx_mm", 0.5), "dx_mm", min_val=MIN_DX_MM, max_val=MAX_DX_MM
        )
        coupled = bool(data.get("coupled", False))
        ambient_temp_c = _parse_finite_float(
            data.get("ambient_temp_c", entry.intent.ambient_temp_c),
            "ambient_temp_c",
            min_val=MIN_AMBIENT_TEMP_C,
            max_val=MAX_AMBIENT_TEMP_C,
        )
        top_n = _parse_bounded_int(
            data.get("top_n", 10), "top_n", min_val=MIN_TOP_N, max_val=MAX_TOP_N
        )
        p3 = _extract_phase3_request_options(entry, data, target_net)
        perf_enabled, perf_ratio = self.ctx.board._resolve_performance_mode(
            data, entry.board, dx_mm=dx_mm
        )

        candidate_vias: list[dict[str, Any]] = []
        raw_patch_items: list[dict[str, Any]] = []
        seen_patch_ids: set[str] = set()

        raw_vias = data.get("candidate_vias")
        if raw_vias is not None:
            if not isinstance(raw_vias, list):
                raise BridgeValidationError("Parameter 'candidate_vias' must be a list.")
            for item in raw_vias:
                if isinstance(item, Mapping):
                    pid = str(item.get("patch_id") or "").strip()
                    if pid:
                        if pid in seen_patch_ids:
                            continue
                        seen_patch_ids.add(pid)
                    item_dict = dict(item)
                    if _is_widen_patch_dict(item_dict):
                        raw_patch_items.append(item_dict)
                    else:
                        candidate_vias.append(item_dict)
                else:
                    raise BridgeValidationError("Each entry in 'candidate_vias' must be an object.")

        raw_candidate_patches = data.get("candidate_patches")
        if raw_candidate_patches is not None:
            if not isinstance(raw_candidate_patches, list):
                raise BridgeValidationError("Parameter 'candidate_patches' must be a list.")
            for item in raw_candidate_patches:
                if isinstance(item, Mapping):
                    pid = str(item.get("patch_id") or "").strip()
                    if pid:
                        if pid in seen_patch_ids:
                            continue
                        seen_patch_ids.add(pid)
                    raw_patch_items.append(dict(item))
                else:
                    raise BridgeValidationError(
                        "Each entry in 'candidate_patches' must be an object."
                    )

        raw_patch_ids = data.get("patch_ids")
        if raw_patch_ids is not None:
            if not isinstance(raw_patch_ids, list):
                raise BridgeValidationError("Parameter 'patch_ids' must be a list of strings.")
            wanted_ids = {
                str(pid).strip()
                for pid in raw_patch_ids
                if str(pid).strip() and str(pid).strip() not in seen_patch_ids
            }
            known_patches = entry.get_last_patches(target_net) or []
            for p_item in known_patches:
                pid = str(p_item.get("patch_id") or "").strip()
                if pid not in wanted_ids or pid in seen_patch_ids:
                    continue
                if p_item.get("kind") in LINE_KINDS:
                    seen_patch_ids.add(pid)
                    raw_patch_items.append(dict(p_item))
                elif p_item.get("native_supported"):
                    seen_patch_ids.add(pid)
                    candidate_vias.append(dict(p_item))

        # Stitching vias only change return-path results: scan them when such a patch is tried
        # so "先试算" can show the crossing count dropping.
        check_return_path = bool(
            data.get(
                "include_return_path",
                any(
                    str(item.get("kind") or "") == PatchKind.ADD_STITCHING_VIA.value
                    for item in candidate_vias
                ),
            )
        )
        if raw_patch_items or check_return_path:
            copper_layers = entry.board.copper_layers()
            default_layer = copper_layers[0].name if copper_layers else "TopLayer"
            combined_dicts = [*candidate_vias, *raw_patch_items]
            virtual_patches = [
                _parse_candidate_patch_dict(
                    item,
                    default_net=target_net,
                    default_layer=default_layer,
                    index=idx,
                )
                for idx, item in enumerate(combined_dicts)
            ]
            with (
                self._maybe_enforce_session_routing(data),
                self.server.solve_semaphore,
                performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
            ):
                before_bundle = run_board_analysis(
                    entry.board,
                    discretization=entry.power_grid(dx_mm),
                    net=target_net,
                    intent=entry.intent,
                    source_refs=srcs,
                    sink_refs=snks,
                    voltage_v=voltage_v,
                    current_a=current_a,
                    sink_currents=p3["sink_currents"],
                    sink_weights=p3["sink_weights"],
                    device_powers_w=p3["device_powers_w"],
                    dx_mm=dx_mm,
                    coupled=coupled,
                    ambient_temp_c=ambient_temp_c,
                    skip_return_path=not check_return_path,
                    top_n=top_n,
                    include_loop_gnd=p3["include_loop_gnd"],
                    gnd_net=p3["gnd_net"],
                    roi_zoom=p3["roi_zoom"],
                    roi_bc_mode=p3["roi_bc_mode"],
                    calibrate_vias=p3["calibrate_vias"],
                    port_radius_mm=p3["port_radius_mm"],
                    roi_dx_mm=p3["roi_dx_mm"],
                    thermal_env=p3["thermal_env"],
                    device_thermal_overrides=p3["device_thermal_overrides"],
                )
                patched_board, vsummary = apply_patches_to_geometry(entry.board, virtual_patches)
                injected_vias = list(patched_board.vias[len(entry.board.vias) :])
                after_bundle = run_board_analysis(
                    patched_board,
                    dc_grid_origin_mm=_comparison_origin(before_bundle, coupled),
                    net=before_bundle.target_net,
                    intent=entry.intent,
                    source_refs=before_bundle.source_refs,
                    sink_refs=before_bundle.sink_refs,
                    voltage_v=before_bundle.voltage_v,
                    current_a=before_bundle.current_a,
                    sink_currents=before_bundle.sink_currents,
                    sink_weights=before_bundle.sink_weights,
                    device_powers_w=before_bundle.device_powers_w,
                    dx_mm=dx_mm,
                    coupled=coupled,
                    ambient_temp_c=ambient_temp_c,
                    skip_return_path=not check_return_path,
                    top_n=top_n,
                    include_loop_gnd=p3["include_loop_gnd"],
                    gnd_net=p3["gnd_net"],
                    roi_zoom=p3["roi_zoom"],
                    roi_bc_mode=p3["roi_bc_mode"],
                    calibrate_vias=p3["calibrate_vias"],
                    port_radius_mm=p3["port_radius_mm"],
                    roi_dx_mm=p3["roi_dx_mm"],
                    thermal_env=p3["thermal_env"],
                    device_thermal_overrides=p3["device_thermal_overrides"],
                )

            before_m = _bundle_metrics_dict(before_bundle)
            after_m = _bundle_metrics_dict(after_bundle)
            delta_m = _compute_what_if_delta_metrics(before_m, after_m)
            wf_rules = (
                data.get("rule_overrides") if isinstance(data.get("rule_overrides"), dict) else None
            )
            after_patch_res = _generate_bridge_patches(entry, after_bundle, rule_overrides=wf_rules)
            after_patches, _ = _format_patches_payload(after_patch_res)

            local_roi = evaluate_whatif_local_roi(
                before_bundle.ir_result,
                after_bundle.ir_result,
                virtual_patches,
                applied_patch_ids=vsummary.applied_patch_ids,
                before_coupled=before_bundle.coupled_result,
                after_coupled=after_bundle.coupled_result,
            )
            model_scope = _build_what_if_model_scope(before_bundle, after_bundle)

            payload: dict[str, Any] = {
                "ok": True,
                "board_token": entry.board_token,
                "board_name": entry.board.name,
                "net": before_bundle.target_net,
                "injected_vias_count": len(injected_vias),
                "injected_vias": [
                    {
                        "net": v.net,
                        "x_mm": _q0(v.x_mm, PREC_MM),
                        "y_mm": _q0(v.y_mm, PREC_MM),
                        "drill_mm": _q0(v.drill_mm, PREC_MM),
                        "pad_mm": _q0(v.pad_mm, PREC_MM),
                        "start_layer": v.start_layer,
                        "end_layer": v.end_layer,
                    }
                    for v in injected_vias
                ],
                "applied_patches_count": len(vsummary.applied_patch_ids),
                "widened_traces_count": int(vsummary.widened_traces),
                "applied_patch_ids": list(vsummary.applied_patch_ids),
                "skipped_patches": [
                    {"patch_id": pid, "reason": reason} for pid, reason in vsummary.skipped_patches
                ],
                "before": before_m,
                "after": after_m,
                "delta": delta_m,
                "local_roi": local_roi,
                "model_scope": model_scope,
                "patches": after_patches,
            }
            if bool(data.get("include_heatmaps", False)):
                payload["heatmaps"] = _build_heatmaps_payload(
                    after_bundle.ir_result,
                    after_bundle.coupled_result,
                    coupled_requested=coupled,
                )
            _stamp_performance_metadata(payload, perf_budget)
            self._send_json(HTTPStatus.OK, payload)
            return payload

        with (
            self._maybe_enforce_session_routing(data),
            self.server.solve_semaphore,
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            baseline_for_via: BoardAnalysisBundle | None = None
            if p3["thermal_env"] is not None or p3["device_thermal_overrides"] is not None:
                baseline_for_via = run_board_analysis(
                    entry.board,
                    discretization=entry.power_grid(dx_mm),
                    net=target_net,
                    intent=entry.intent,
                    source_refs=srcs,
                    sink_refs=snks,
                    voltage_v=voltage_v,
                    current_a=current_a,
                    sink_currents=p3["sink_currents"],
                    sink_weights=p3["sink_weights"],
                    device_powers_w=p3["device_powers_w"],
                    dx_mm=dx_mm,
                    coupled=coupled,
                    ambient_temp_c=ambient_temp_c,
                    skip_return_path=True,
                    top_n=top_n,
                    include_loop_gnd=p3["include_loop_gnd"],
                    gnd_net=p3["gnd_net"],
                    roi_zoom=p3["roi_zoom"],
                    roi_bc_mode=p3["roi_bc_mode"],
                    calibrate_vias=p3["calibrate_vias"],
                    port_radius_mm=p3["port_radius_mm"],
                    roi_dx_mm=p3["roi_dx_mm"],
                    thermal_env=p3["thermal_env"],
                    device_thermal_overrides=p3["device_thermal_overrides"],
                )
            wf = run_what_if(
                entry.board,
                candidate_vias,
                discretization=entry.power_grid(dx_mm),
                baseline_bundle=baseline_for_via,
                net=target_net,
                intent=(
                    baseline_for_via.layout_intent
                    if baseline_for_via is not None and baseline_for_via.layout_intent is not None
                    else entry.intent
                ),
                source_refs=srcs,
                sink_refs=snks,
                voltage_v=voltage_v,
                current_a=current_a,
                sink_currents=p3["sink_currents"],
                sink_weights=p3["sink_weights"],
                device_powers_w=p3["device_powers_w"],
                dx_mm=dx_mm,
                coupled=coupled,
                ambient_temp_c=ambient_temp_c,
                skip_return_path=True,
                top_n=top_n,
                include_loop_gnd=p3["include_loop_gnd"],
                gnd_net=p3["gnd_net"],
                roi_zoom=p3["roi_zoom"],
                roi_bc_mode=p3["roi_bc_mode"],
                calibrate_vias=p3["calibrate_vias"],
                port_radius_mm=p3["port_radius_mm"],
                roi_dx_mm=p3["roi_dx_mm"],
            )
            if p3["thermal_env"] is not None or p3["device_thermal_overrides"] is not None:
                patched_after = run_board_analysis(
                    wf.after_bundle.board,
                    dc_grid_origin_mm=_comparison_origin(wf.before_bundle, coupled),
                    net=wf.before_bundle.target_net,
                    intent=entry.intent,
                    source_refs=wf.before_bundle.source_refs,
                    sink_refs=wf.before_bundle.sink_refs,
                    voltage_v=wf.before_bundle.voltage_v,
                    current_a=wf.before_bundle.current_a,
                    sink_currents=wf.before_bundle.sink_currents,
                    sink_weights=wf.before_bundle.sink_weights,
                    device_powers_w=wf.before_bundle.device_powers_w,
                    dx_mm=dx_mm,
                    coupled=coupled,
                    ambient_temp_c=ambient_temp_c,
                    skip_return_path=True,
                    top_n=top_n,
                    include_loop_gnd=p3["include_loop_gnd"],
                    gnd_net=p3["gnd_net"],
                    roi_zoom=p3["roi_zoom"],
                    roi_bc_mode=p3["roi_bc_mode"],
                    calibrate_vias=p3["calibrate_vias"],
                    port_radius_mm=p3["port_radius_mm"],
                    roi_dx_mm=p3["roi_dx_mm"],
                    thermal_env=p3["thermal_env"],
                    device_thermal_overrides=p3["device_thermal_overrides"],
                )
                wf.after_bundle = patched_after
                wf.after_metrics = _bundle_metrics_dict(patched_after)
                wf.delta_metrics = _compute_what_if_delta_metrics(
                    wf.before_metrics, wf.after_metrics
                )

        wf_rules = (
            data.get("rule_overrides") if isinstance(data.get("rule_overrides"), dict) else None
        )
        after_patch_res = _generate_bridge_patches(entry, wf.after_bundle, rule_overrides=wf_rules)
        after_patches, _ = _format_patches_payload(after_patch_res)

        via_roi_inputs: list[ Any ] = []
        if candidate_vias and len(candidate_vias) == len(wf.injected_vias):
            for raw_cv, inj_v in zip(candidate_vias, wf.injected_vias, strict=False):
                merged_cv = dict(raw_cv)
                merged_cv.setdefault("x_mm", inj_v.x_mm)
                merged_cv.setdefault("y_mm", inj_v.y_mm)
                merged_cv.setdefault("drill_mm", inj_v.drill_mm)
                merged_cv.setdefault("pad_mm", inj_v.pad_mm)
                merged_cv.setdefault("start_layer", inj_v.start_layer)
                merged_cv.setdefault("end_layer", inj_v.end_layer)
                via_roi_inputs.append(merged_cv)
        else:
            via_roi_inputs = list(candidate_vias or wf.injected_vias)

        local_roi_via = evaluate_whatif_local_roi(
            wf.before_bundle.ir_result,
            wf.after_bundle.ir_result,
            via_roi_inputs,
            before_coupled=wf.before_bundle.coupled_result,
            after_coupled=wf.after_bundle.coupled_result,
        )
        model_scope_via = _build_what_if_model_scope(wf.before_bundle, wf.after_bundle)

        payload = {
            "ok": True,
            "board_token": entry.board_token,
            **wf.to_dict(),
            "applied_patches_count": len(wf.injected_vias),
            "widened_traces_count": 0,
            "local_roi": local_roi_via,
            "model_scope": model_scope_via,
            "patches": after_patches,
        }
        if bool(data.get("include_heatmaps", False)):
            payload["heatmaps"] = _build_heatmaps_payload(
                wf.after_bundle.ir_result,
                wf.after_bundle.coupled_result,
                coupled_requested=coupled,
            )
        _stamp_performance_metadata(payload, perf_budget)
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_recheck(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        before_tok = _vcs_opt_str(data, "before_board_token")
        before_entry = (
            self.ctx.board._require_cached_entry(before_tok, field_name="before_board_token")
            if before_tok
            else None
        )
        if data.get("content_base64"):
            after_entry = self.ctx.board._decode_base64_board_entry(data, before_entry)
        else:
            after_entry = self.ctx.board._require_cached_entry(data.get("board_token"))

        target_net, srcs, snks, voltage_v, current_a = _resolve_cached_rail_inputs(
            after_entry, data
        )
        dx_mm = _parse_finite_float(
            data.get("dx_mm", 0.5), "dx_mm", min_val=MIN_DX_MM, max_val=MAX_DX_MM
        )
        coupled = bool(data.get("coupled", False))
        skip_return_path = bool(data.get("skip_return_path", False))
        top_n = _parse_bounded_int(
            data.get("top_n", 10), "top_n", min_val=MIN_TOP_N, max_val=MAX_TOP_N
        )
        default_recheck_temp = (
            after_entry.intent.ambient_temp_c
            if after_entry.intent is not None
            else (before_entry.intent.ambient_temp_c if before_entry is not None else 25.0)
        )
        ambient_temp_c = _parse_finite_float(
            data.get("ambient_temp_c", default_recheck_temp),
            "ambient_temp_c",
            min_val=MIN_AMBIENT_TEMP_C,
            max_val=MAX_AMBIENT_TEMP_C,
        )
        p3 = _extract_phase3_request_options(after_entry, data, target_net)
        perf_enabled, perf_ratio = self.ctx.board._resolve_performance_mode(
            data, after_entry.board, dx_mm=dx_mm
        )

        with performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget:
            before_obj: BoardAnalysisBundle | Mapping[str, Any] | None = None
            if before_entry is not None:
                before_obj = before_entry.get_last_bundle(target_net)
                if before_obj is None:
                    before_temp_c = (
                        ambient_temp_c
                        if "ambient_temp_c" in data
                        else float(before_entry.intent.ambient_temp_c)
                    )
                    before_obj = run_board_analysis(
                        before_entry.board,
                        net=target_net,
                        intent=before_entry.intent,
                        source_refs=srcs,
                        sink_refs=snks,
                        voltage_v=voltage_v,
                        current_a=current_a,
                        sink_currents=p3["sink_currents"],
                        sink_weights=p3["sink_weights"],
                        device_powers_w=p3["device_powers_w"],
                        dx_mm=dx_mm,
                        coupled=coupled,
                        ambient_temp_c=before_temp_c,
                        skip_return_path=skip_return_path,
                        top_n=top_n,
                        include_loop_gnd=p3["include_loop_gnd"],
                        gnd_net=p3["gnd_net"],
                        roi_zoom=p3["roi_zoom"],
                        roi_bc_mode=p3["roi_bc_mode"],
                        calibrate_vias=p3["calibrate_vias"],
                        port_radius_mm=p3["port_radius_mm"],
                        roi_dx_mm=p3["roi_dx_mm"],
                        thermal_env=p3["thermal_env"],
                        device_thermal_overrides=p3["device_thermal_overrides"],
                    )
            elif isinstance(data.get("before_summary"), Mapping):
                before_obj = data["before_summary"]
            else:
                prev_bundle = after_entry.get_last_bundle(target_net)
                if prev_bundle is not None:
                    before_obj = prev_bundle

            applied_patches = data.get("applied_patches") or []
            if not isinstance(applied_patches, list):
                raise BridgeValidationError("Parameter 'applied_patches' must be a list.")

            # Clear stale analysis cache for the updated board token so re-check always recomputes.
            self.server.analysis_cache.clear(
                geometry_hash=after_entry.geometry_hash,
                board_token=after_entry.board_token,
            )
            analyze_req = dict(data)
            analyze_req["board_token"] = after_entry.board_token
            analyze_req["force_refresh"] = True

            with self._maybe_enforce_session_routing(data):
                analysis_payload, timing_headers = _analyze_cached_board_with_headers(
                    self.server.board_cache,
                    analyze_req,
                    analysis_cache=self.server.analysis_cache,
                    return_path_cache=self.server.return_path_cache,
                    impedance_cache=self.server.impedance_cache,
                    layout_audit_cache=self.server.layout_audit_cache,
                    solve_semaphore=self.server.solve_semaphore,
                    key_lock_getter=self.server.get_key_lock,
                )

            after_bundle = after_entry.get_last_bundle(target_net)
            if after_bundle is None:
                raise BridgeValidationError("Failed to compute updated analysis bundle.")
            if before_obj is None:
                before_obj = after_bundle

            recheck = run_recheck(
                before_obj,
                after_bundle.board,
                after_bundle=after_bundle,
                patch_entries=applied_patches,
            )

        payload = {
            "ok": True,
            "board_token": after_entry.board_token,
            "geometry_hash": after_entry.geometry_hash,
            **recheck.to_dict(),
            "analysis": analysis_payload,
        }
        _stamp_performance_metadata(payload, perf_budget)
        if after_entry.workspace_error:
            payload["workspace_error"] = after_entry.workspace_error
            payload["workspace_error_detail"] = after_entry.workspace_error_detail
        elif (
            before_entry is not None
            and data.get("content_base64")
            and before_entry.managed_workspace_root == after_entry.managed_workspace_root
            and before_entry.geometry_hash != after_entry.geometry_hash
        ):
            successful = [
                p
                for p in applied_patches
                if isinstance(p, Mapping)
                and p.get("status") == "applied"
                and p.get("new_drc_errors") == 0
            ]
            if successful:
                try:
                    payload["workspace_snapshot"] = _snapshot_managed_repair(
                        after_entry,
                        before_entry,
                        successful,
                        payload,
                        analysis_payload.get("provenance") or {},
                        owner=_vcs_opt_str(data, "owner") or _vcs_opt_str(data, "author"),
                        lock_token=_vcs_opt_str(data, "lock_token"),
                    )
                except (OSError, VcsError, ValueError, KeyError) as exc:
                    payload["workspace_error"] = (
                        "复检已完成，修复快照保存失败。请检查版本库后重试。"
                    )
                    payload["workspace_error_detail"] = str(exc)
        self._send_json(HTTPStatus.OK, payload, extra_headers=timing_headers or None)
        return payload

    def _handle_report_comparison(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        after_tok = data.get("after_board_token") or data.get("board_token")
        after_entry = self.ctx.board._require_cached_entry(after_tok, field_name="board_token")
        target_net, srcs, snks, voltage_v, current_a = _resolve_cached_rail_inputs(
            after_entry, data
        )
        dx_mm = _parse_finite_float(
            data.get("dx_mm", 0.5), "dx_mm", min_val=MIN_DX_MM, max_val=MAX_DX_MM
        )
        coupled = bool(data.get("coupled", False))
        ambient_temp_c = _parse_finite_float(
            data.get("ambient_temp_c", after_entry.intent.ambient_temp_c),
            "ambient_temp_c",
            min_val=MIN_AMBIENT_TEMP_C,
            max_val=MAX_AMBIENT_TEMP_C,
        )
        p3 = _extract_phase3_request_options(after_entry, data, target_net)
        applied_patches = data.get("applied_patches") or []
        comparison_mode = str(data.get("comparison_mode") or "post_patch")
        fmt = str(data.get("format") or "html").strip().lower()

        after_bundle = after_entry.get_last_bundle(target_net)
        if after_bundle is None or bool(data.get("force_refresh", False)):
            after_bundle = run_board_analysis(
                after_entry.board,
                net=target_net,
                intent=after_entry.intent,
                source_refs=srcs,
                sink_refs=snks,
                voltage_v=voltage_v,
                current_a=current_a,
                sink_currents=p3["sink_currents"],
                sink_weights=p3["sink_weights"],
                device_powers_w=p3["device_powers_w"],
                dx_mm=dx_mm,
                coupled=coupled,
                ambient_temp_c=ambient_temp_c,
                skip_return_path=bool(data.get("skip_return_path", False)),
                include_loop_gnd=p3["include_loop_gnd"],
                gnd_net=p3["gnd_net"],
                roi_zoom=p3["roi_zoom"],
                roi_bc_mode=p3["roi_bc_mode"],
                calibrate_vias=p3["calibrate_vias"],
                port_radius_mm=p3["port_radius_mm"],
                roi_dx_mm=p3["roi_dx_mm"],
                thermal_env=p3["thermal_env"],
                device_thermal_overrides=p3["device_thermal_overrides"],
            )
            after_entry.set_last_bundle(target_net, after_bundle)

        before_obj: BoardAnalysisBundle | Mapping[str, Any]
        before_tok = data.get("before_board_token")
        if isinstance(before_tok, str) and before_tok.strip():
            before_entry = self.ctx.board._require_cached_entry(
                before_tok, field_name="before_board_token"
            )
            found_b = before_entry.get_last_bundle(target_net)
            if found_b is None:
                before_cmp_temp = (
                    ambient_temp_c
                    if "ambient_temp_c" in data
                    else float(before_entry.intent.ambient_temp_c)
                )
                found_b = run_board_analysis(
                    before_entry.board,
                    net=target_net,
                    intent=before_entry.intent,
                    source_refs=srcs,
                    sink_refs=snks,
                    voltage_v=voltage_v,
                    current_a=current_a,
                    sink_currents=p3["sink_currents"],
                    sink_weights=p3["sink_weights"],
                    device_powers_w=p3["device_powers_w"],
                    dx_mm=dx_mm,
                    coupled=coupled,
                    ambient_temp_c=before_cmp_temp,
                    skip_return_path=bool(data.get("skip_return_path", False)),
                    include_loop_gnd=p3["include_loop_gnd"],
                    gnd_net=p3["gnd_net"],
                    roi_zoom=p3["roi_zoom"],
                    roi_bc_mode=p3["roi_bc_mode"],
                    calibrate_vias=p3["calibrate_vias"],
                    port_radius_mm=p3["port_radius_mm"],
                    roi_dx_mm=p3["roi_dx_mm"],
                    thermal_env=p3["thermal_env"],
                    device_thermal_overrides=p3["device_thermal_overrides"],
                )
            before_obj = found_b
        elif isinstance(data.get("before_summary"), Mapping):
            before_obj = data["before_summary"]
        else:
            before_obj = _bundle_metrics_dict(after_bundle)

        cmp_rules = (
            data.get("rule_overrides") if isinstance(data.get("rule_overrides"), dict) else None
        )
        patch_res = _generate_bridge_patches(after_entry, after_bundle, rule_overrides=cmp_rules)
        html_doc = render_comparison_html(
            before_obj,
            after_bundle,
            patch_result=patch_res,
            patch_entries=applied_patches,
            ambient_temp_c=ambient_temp_c,
            comparison_mode=comparison_mode,
        )
        safe_net = (
            "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in target_net) or "rail"
        )
        filename = f"eprjphys_comparison_{safe_net}.html"

        if fmt == "json":
            payload = {"ok": True, "filename": filename, "html": html_doc}
            self._send_json(HTTPStatus.OK, payload)
            return {"ok": True, "filename": filename, "format": "json"}

        self._send_html(HTTPStatus.OK, html_doc, filename=filename)
        return {"ok": True, "filename": filename, "format": "html"}

    def _handle_report_physics(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        entry = self.ctx.board._require_cached_entry(
            data.get("board_token"), field_name="board_token"
        )
        target_net, srcs, snks, voltage_v, current_a = _resolve_cached_rail_inputs(
            entry, data
        )
        dx_mm = _parse_finite_float(
            data.get("dx_mm", 0.5), "dx_mm", min_val=MIN_DX_MM, max_val=MAX_DX_MM
        )
        coupled = bool(data.get("coupled", False))
        ambient_temp_c = _parse_finite_float(
            data.get("ambient_temp_c", entry.intent.ambient_temp_c),
            "ambient_temp_c",
            min_val=MIN_AMBIENT_TEMP_C,
            max_val=MAX_AMBIENT_TEMP_C,
        )
        p3 = _extract_phase3_request_options(entry, data, target_net)
        fmt = str(data.get("format") or "html").strip().lower()
        force_refresh = bool(data.get("force_refresh", False))

        bundle = entry.get_last_bundle(target_net)
        cache_hit = (
            bundle is not None
            and not force_refresh
            and (not coupled or bundle.coupled_result is not None)
        )
        if not cache_hit:
            bundle = run_board_analysis(
                entry.board,
                net=target_net,
                intent=entry.intent,
                source_refs=srcs,
                sink_refs=snks,
                voltage_v=voltage_v,
                current_a=current_a,
                sink_currents=p3["sink_currents"],
                sink_weights=p3["sink_weights"],
                device_powers_w=p3["device_powers_w"],
                dx_mm=dx_mm,
                coupled=coupled,
                ambient_temp_c=ambient_temp_c,
                skip_return_path=bool(data.get("skip_return_path", False)),
                include_loop_gnd=p3["include_loop_gnd"],
                gnd_net=p3["gnd_net"],
                roi_zoom=p3["roi_zoom"],
                roi_bc_mode=p3["roi_bc_mode"],
                calibrate_vias=p3["calibrate_vias"],
                port_radius_mm=p3["port_radius_mm"],
                roi_dx_mm=p3["roi_dx_mm"],
                thermal_env=p3["thermal_env"],
                device_thermal_overrides=p3["device_thermal_overrides"],
            )
            entry.set_last_bundle(target_net, bundle)

        assert bundle is not None
        report_rules = (
            data.get("rule_overrides")
            if isinstance(data.get("rule_overrides"), dict)
            else None
        )
        patch_res = _generate_bridge_patches(entry, bundle, rule_overrides=report_rules)
        report_data = build_html_report_data(
            bundle,
            patch_result=patch_res,
            ambient_temp_c=ambient_temp_c,
        )
        html_doc = render_interactive_html_report(report_data)

        raw_board = (
            str(entry.board.name or "").strip()
            or Path(str(entry.filename or "board")).stem
        )
        safe_board = (
            "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in raw_board)
            or "board"
        )
        safe_net = (
            "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in target_net)
            or "rail"
        )
        filename = f"eprjphys_report_{safe_board}_{safe_net}.html"

        if fmt == "json":
            payload = {"ok": True, "filename": filename, "html": html_doc}
            self._send_json(HTTPStatus.OK, payload)
            return {
                "ok": True,
                "filename": filename,
                "format": "json",
                "cache_hit": cache_hit,
            }

        self._send_html(HTTPStatus.OK, html_doc, filename=filename)
        return {
            "ok": True,
            "filename": filename,
            "format": "html",
            "cache_hit": cache_hit,
        }

    def _handle_scan_rails(self, data: dict[str, Any]) -> dict[str, Any]:
        entry = self.ctx.board._require_cached_entry(data.get("board_token"))
        dx_mm = _parse_finite_float(
            data.get("dx_mm", 0.5), "dx_mm", min_val=MIN_DX_MM, max_val=MAX_DX_MM
        )
        coupled = bool(data.get("coupled", False))
        include_loop_gnd = bool(data.get("include_loop_gnd", False))
        perf_enabled, perf_ratio = self.ctx.board._resolve_performance_mode(
            data, entry.board, dx_mm=dx_mm
        )
        raw_max_rails = data.get("max_rails")
        max_rails = (
            _parse_bounded_int(raw_max_rails, "max_rails", min_val=1, max_val=100)
            if raw_max_rails is not None
            else None
        )
        intent_path_raw = data.get("intent_path")
        intent_path = (
            Path(intent_path_raw)
            if isinstance(intent_path_raw, str) and intent_path_raw.strip()
            else None
        )

        with (
            self._maybe_enforce_session_routing(data),
            performance_budget_scope(perf_enabled, ratio=perf_ratio) as perf_budget,
        ):
            intent = entry.intent
            if data.get("intent") is not None:
                if not isinstance(data["intent"], Mapping):
                    raise BridgeValidationError("Parameter 'intent' must be an object.")
                # A panel trial is local to this request. Never publish it into
                # the board cache or re-import stale loads from a sidecar file.
                intent, _ = intent_from_dict(data["intent"])
                intent_path = None
            elif intent_path is not None:
                intent, _ = load_or_draft_intent(entry.board, intent_path=intent_path)
            ambient_temp_c = _parse_finite_float(
                data.get("ambient_temp_c", intent.ambient_temp_c),
                "ambient_temp_c",
                min_val=MIN_AMBIENT_TEMP_C,
                max_val=MAX_AMBIENT_TEMP_C,
            )
            options = dict(
                **_screening_limits(data),
                intent=intent,
                intent_path=intent_path,
                dx_mm=dx_mm,
                coupled=coupled,
                ambient_temp_c=ambient_temp_c,
                include_loop_gnd=include_loop_gnd,
                max_rails=max_rails,
            )

            # The board entry is vault-local, and is discarded on replacement.
            # Key the resolved intent (not just its path) and physical grid cap.
            cap = DEFAULT_POWER_GRID_CELLS
            if perf_budget:
                cap = max(cap, perf_budget.max_grid_cells)
            scan_inputs = {k: v for k, v in options.items() if k != "intent_path"}
            if intent_path is not None:
                # Legacy files can contain per-load extras outside the intent dataclass.
                scan_inputs["extras"] = _pipeline._read_yaml_extra_rail_fields(intent_path)
            # Available RAM varies between polls. Only distinguish budgets
            # that can actually change the pitch of a power-only DC solve.
            grid_key = cap
            if perf_budget and not coupled and not include_loop_gnd:
                grid_key = _dc_scan_grid_key(entry.board, dx_mm, cap)
            scan_inputs.update(
                geometry=entry.geometry_hash,
                max_grid_cells=grid_key,
                threads=perf_budget.cpu_threads if perf_budget else None,
            )
            scan_key = hashlib.sha256(dumps_canonical(scan_inputs).encode()).hexdigest()

            def _response(result):
                payload = {
                    "ok": True, "board_token": entry.board_token,
                    "ambient_temp_c": ambient_temp_c, **result,
                }
                _stamp_performance_metadata(payload, perf_budget)
                return self.ctx.board._seal_power_result(payload)

            def _solve(job=None):
                with self.server.solve_semaphore:
                    if job is not None:
                        job.start("rails_init")
                    grid = entry.power_grid(dx_mm, cap, intent=intent)
                    if job is not None:
                        job.check()
                    report = scan_all_rails(entry.board, discretization=grid, **options)
                result = report.to_dict()
                payload = _response(result)
                if job is not None:
                    job.emit("rails_full", payload, immutable=True)
                    job.check()
                with entry._rail_cache_lock:
                    entry.rail_scan_cache[scan_key] = result
                    entry.rail_scan_cache.move_to_end(scan_key)
                    while len(entry.rail_scan_cache) > 4:
                        entry.rail_scan_cache.popitem(last=False)
                return {} if job is not None else payload

            progressive = data.get("progressive") is True
            if not data.get("force_refresh"):
                with entry._rail_cache_lock:
                    hit = entry.rail_scan_cache.get(scan_key)
                    if hit is not None:
                        entry.rail_scan_cache.move_to_end(scan_key)
                if hit is not None:
                    cached = {**hit, "cache_hit": True}
                    if progressive:
                        cached["status"] = "done"
                    payload = _response(cached)
                    self._send_json(HTTPStatus.OK, payload)
                    return payload
            if progressive:
                count = len(intent.rails)
                if max_rails is not None:
                    count = min(count, max_rails)
                hits = (
                    {"rails_init"}
                    if entry.has_discretization(dx_mm, cap, preset=intent.stackup_preset)
                    else set()
                )
                stages = job_stages(
                    "scan-rails",
                    entry.board,
                    dx_mm=dx_mm,
                    budget=perf_budget,
                    cache_hits=hits,
                    coupled=coupled,
                    include_loop_gnd=include_loop_gnd,
                    rail_count=max(1, count),
                )
                return self.ctx.board._start_progressive("scan-rails", stages, _solve)
            payload = _solve()
        self._send_json(HTTPStatus.OK, payload)
        return payload

    def _handle_intent_get(self, query: dict[str, list[str]]) -> dict[str, Any]:
        token = (query.get("board_token", [""])[0] or "").strip()
        net = (query.get("net", [""])[0] or "").strip() or None
        raw_path = (query.get("intent_path", [""])[0] or "").strip() or None
        repo_root_str = (query.get("repo_root", [""])[0] or "").strip() or None
        board_path_str = (query.get("board_path", [""])[0] or "").strip() or None
        reset_draft = (query.get("reset", [""])[0] or "").strip().lower() in {"1", "true", "yes"}

        entry = self.ctx.board._require_cached_entry(token) if token else None
        intent_path: Path | None = None
        if not reset_draft:
            if raw_path is not None:
                anchor_root = _resolve_intent_anchor_root(
                    repo_root=repo_root_str,
                    board_path=board_path_str,
                    entry=entry,
                )
                intent_path = _validate_intent_path(raw_path, anchor_root=anchor_root)
            elif entry is not None and entry.intent_path:
                explicit_anchor = (
                    _resolve_intent_anchor_root(
                        repo_root=repo_root_str,
                        board_path=board_path_str,
                        entry=None,
                    )
                    if (repo_root_str is not None or board_path_str is not None)
                    else Path(entry.intent_path).resolve().parent
                )
                intent_path = _validate_intent_path(entry.intent_path, anchor_root=explicit_anchor)

        extra_fields: dict[str, dict[str, Any]] = {}
        if reset_draft and entry is not None:
            intent_obj = (
                copy.deepcopy(entry.draft_intent)
                if entry.draft_intent is not None
                else draft_project_intent(entry.board)
            )
            entry.intent = intent_obj
            entry.intent_source = "draft"
            entry.extra_rail_fields = {}
            entry.intent_path = None
            source = "draft"
            self.server.coordinator.clear_cache(prefix=f"analyze:{vault_key_fingerprint()}:")
            entry.invalidate_intent_caches()
            self.server.analysis_cache.clear(
                geometry_hash=entry.geometry_hash,
                board_token=entry.board_token,
            )
        elif intent_path is not None and intent_path.is_file():
            intent_obj, extra_fields = _safe_load_power_intent(intent_path)
            source = "file"
            if entry is not None:
                if entry.draft_intent:
                    intent_obj = complete_rail_roles(intent_obj, entry.draft_intent)
                entry.intent = intent_obj
                entry.intent_source = "intent_file"
                entry.extra_rail_fields = extra_fields
                entry.intent_path = str(intent_path)
        elif entry is not None:
            intent_obj = entry.intent
            extra_fields = entry.extra_rail_fields
            is_user_saved = bool(
                entry.intent_source in {"manual", "intent_file"}
                or entry.intent_path
                or extra_fields
            )
            source = "memory" if is_user_saved else "draft"
        else:
            intent_obj = PowerIntent()
            source = "empty"

        roles = (
            inspect_rail_roles(
                entry.board,
                net=net,
                intent=intent_obj,
                extra_rail_fields=extra_fields,
            )
            if entry is not None
            else None
        )
        from eprjphys.core.intent import dumps_power_intent_yaml

        payload = {
            "ok": True,
            "source": source,
            "intent_path": str(intent_path) if intent_path is not None else None,
            "intent": intent_to_dict(intent_obj, extra_rail_fields=extra_fields),
            "yaml_text": dumps_power_intent_yaml(intent_obj),
            "active_rail_roles": roles,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "source": source}

    def _handle_intent_post(self, body: bytes) -> dict[str, Any]:
        from eprjphys.core.intent import dumps_power_intent_yaml

        data = self._decode_json_object(body)
        raw_tok = data.get("board_token")
        entry = self.ctx.board._require_cached_entry(raw_tok) if raw_tok else None
        net = data.get("net")
        net_str = net.strip() if isinstance(net, str) and net.strip() else None

        raw_yaml_text = data.get("yaml_text")
        intent_data = data.get("intent")
        is_yaml_mode = isinstance(raw_yaml_text, str) and (
            str(data.get("mode") or "").strip().lower() == "yaml"
            or not isinstance(intent_data, Mapping)
        )
        if is_yaml_mode:
            assert isinstance(raw_yaml_text, str)
            try:
                loaded_yaml = yaml.safe_load(raw_yaml_text)
            except yaml.YAMLError as exc:
                raise BridgeValidationError(
                    f"Invalid power-intent YAML: {exc}", error_code="INVALID_PARAM"
                ) from exc
            if not isinstance(loaded_yaml, Mapping):
                raise BridgeValidationError(
                    "Power-intent YAML must be a mapping.", error_code="INVALID_PARAM"
                )
            new_intent, extra_fields = intent_from_dict(loaded_yaml, base_intent=None)
        else:
            if not isinstance(intent_data, Mapping):
                raise BridgeValidationError("Missing required JSON object field 'intent'.")
            base_intent = entry.intent if entry is not None else None
            new_intent, extra_fields = intent_from_dict(intent_data, base_intent=base_intent)

        raw_path = data.get("intent_path")
        if raw_path is not None and not isinstance(raw_path, str):
            raise BridgeValidationError("Parameter 'intent_path' must be a string.")
        path_str = raw_path.strip() if isinstance(raw_path, str) and raw_path.strip() else None
        if "save_to_disk" in data:
            save_to_disk = bool(data.get("save_to_disk"))
        elif "save" in data:
            save_to_disk = bool(data.get("save"))
        else:
            save_to_disk = path_str is not None

        if entry is not None:
            _scope_intent_review(entry.intent, new_intent, net_str, data.get("confirm_device"))
            if entry.draft_intent:
                new_intent = complete_rail_roles(new_intent, entry.draft_intent)

        repo_root_str = _vcs_opt_str(data, "repo_root")
        board_path_str = _vcs_opt_str(data, "board_path")
        anchor_root = _resolve_intent_anchor_root(
            repo_root=repo_root_str,
            board_path=board_path_str,
            entry=entry,
        )
        using_cached_intent_path = False
        if save_to_disk and not path_str:
            if repo_root_str:
                path_str = str(Path(repo_root_str).resolve() / "power-intent.yaml")
            elif board_path_str:
                path_str = str(Path(board_path_str).resolve().parent / "power-intent.yaml")
            elif entry is not None and entry.intent_path:
                path_str = entry.intent_path
                using_cached_intent_path = True
            elif entry is not None and entry.managed_workspace_root and not entry.workspace_error:
                path_str = str(Path(entry.managed_workspace_root).resolve() / "power-intent.yaml")

        saved_path: str | None = None
        if save_to_disk and path_str:
            effective_anchor = (
                Path(path_str).resolve().parent
                if using_cached_intent_path and repo_root_str is None and board_path_str is None
                else anchor_root
            )
            target_path = _validate_intent_path(path_str, anchor_root=effective_anchor)
            board = entry.board if entry is not None else None
            if target_path.is_relative_to(_managed_workspaces_root()):
                from .vcs_helpers import _vcs_validate_repo_root

                validated_ws_root = _vcs_validate_repo_root(
                    target_path.parent,
                    allowed_roots=getattr(self.server, "allowed_repo_roots", ()),
                )
                repo = HardwareRepo(validated_ws_root)
                if (
                    not repo.is_initialized()
                    or repo._encryption_key() is None
                    or target_path.name != "power-intent.yaml"
                ):
                    raise VaultAccessDeniedError()
                _ensure_managed_baseline(target_path.parent)
                if is_yaml_mode and isinstance(raw_yaml_text, str):
                    text_out = (
                        raw_yaml_text if raw_yaml_text.endswith("\n") else raw_yaml_text + "\n"
                    )
                    _write_managed_file(target_path, text_out.encode("utf-8"))
                else:
                    with tempfile.TemporaryDirectory() as folder:
                        tmp = Path(folder) / target_path.name
                        save_intent(new_intent, tmp, board=board)
                        _write_managed_file(target_path, tmp.read_bytes())
            else:
                if is_yaml_mode and isinstance(raw_yaml_text, str):
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    text_out = (
                        raw_yaml_text if raw_yaml_text.endswith("\n") else raw_yaml_text + "\n"
                    )
                    target_path.write_text(text_out, encoding="utf-8", newline="\n")
                else:
                    save_intent(new_intent, target_path, board=board)
            saved_path = str(target_path)

        if entry is not None:
            entry.intent = new_intent
            entry.intent_source = "intent_file" if saved_path else "manual"
            entry.extra_rail_fields = extra_fields
            if saved_path is not None:
                entry.intent_path = saved_path
            self.server.board_cache.remember_saved_intent(
                entry.workspace_seed,
                new_intent,
                extra_fields,
                entry.intent_path,
            )
            # Invalidate cached analyses so updated roles/currents/powers take effect.
            self.server.coordinator.clear_cache(prefix=f"analyze:{vault_key_fingerprint()}:")
            entry.invalidate_intent_caches()
            self.server.analysis_cache.clear(
                geometry_hash=entry.geometry_hash,
                board_token=entry.board_token,
            )

        roles = (
            inspect_rail_roles(
                entry.board,
                net=net_str,
                intent=new_intent,
                extra_rail_fields=extra_fields,
            )
            if entry is not None
            else None
        )
        out_yaml = (
            raw_yaml_text
            if is_yaml_mode and isinstance(raw_yaml_text, str)
            else dumps_power_intent_yaml(new_intent)
        )
        payload = {
            "ok": True,
            "saved_path": saved_path,
            "intent": intent_to_dict(new_intent, extra_rail_fields=extra_fields),
            "yaml_text": out_yaml,
            "active_rail_roles": roles,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "saved_to_disk": saved_path is not None}


_WhatIfHandlersMixin = WhatIfController
