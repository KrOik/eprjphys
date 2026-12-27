"""Terminable worker-isolated board analysis and result reconstruction."""

from __future__ import annotations

import copy
import time
from dataclasses import asdict
from typing import Any

from eprjphys.core.dc_precheck import EnvelopePolicy, envelope_spec
from eprjphys.core.envelope import canonical_json_fingerprint
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.payload import PREC_MM, PREC_TEMP_C, quantize_float
from eprjphys.core.stackup_presets import apply_stackup_preset
from eprjphys.core.watermark import build_payload as build_watermark_payload
from eprjphys.core.watermark import seal_structured_dict
from eprjphys.patching.generator import (
    IrDropHotspot,
    OverloadedViaSpec,
    generate_additive_patches,
)
from eprjphys.patching.generator import (
    ThermalHotspot as PatchThermalHotspot,
)
from eprjphys.pipeline import compute_geometry_hash
from eprjphys.solvers.dc_ir_25d import ViaCurrentResult
from eprjphys.solvers.layout_review import LayoutCache
from eprjphys.solvers.plugin_contract import board_geometry_to_dict
from eprjphys.solvers.return_path import BoardReturnPathCrossing, ReturnPathIssueKind
from eprjphys.solvers.return_voids import AntipadVia
from eprjphys.solvers.safe_current_envelope import envelope_health
from eprjphys.solvers.via_check import check_via_currents
from eprjphys.solvers.worker_frame import PreparedBoard
from eprjphys.solvers.worker_runner import TerminableSolverRunner

from .analysis import (
    _analysis_conditions,
    _analysis_revision,
    _build_provenance,
    _dc_plan,
    _extract_phase3_request_options,
    _screening_context,
)
from .cache import BoardCache, _deferred_layout_audit_stub, _ImpedanceCache, _LayoutAuditCache
from .common import (
    CACHE_ITEM_CAP,
    BoardTokenNotFoundError,
    _board_bbox_list,
    _mm_to_mil,
    _q0,
    _stamp_performance_metadata,
    _zoom_box_mil,
)
from .findings import (
    _append_manual_layout_findings,
    _audit_geometry_key,
    _bridge_constraints,
    _extract_layout_limit_overrides,
    _format_patches_payload,
    _layout_input_hash,
    _resolve_device_xy_mm,
    _return_violations,
    _run_layout_audit_with_overrides,
)
from .heatmaps import (
    _analysis_primary_layer,
    _build_heatmaps_payload_from_dicts,
    _scan_board_impedance_cached,
    _serialize_impedance_summary,
)
from .inspect import _resolve_cached_rail_inputs


def _reconstruct_via_currents(raw_vias: list[dict[str, Any]]) -> list[ViaCurrentResult]:
    out: list[ViaCurrentResult] = []
    for item in raw_vias:
        seg_raw = item.get("segment_currents_a") or {}
        seg_map: dict[tuple[str, str], float] = {}
        if isinstance(seg_raw, dict):
            for key, val in seg_raw.items():
                if "->" in str(key):
                    left, right = str(key).split("->", 1)
                else:
                    left = right = str(key)
                seg_map[(left, right)] = float(val)
        out.append(
            ViaCurrentResult(
                via_id=str(item["via_id"]),
                net=str(item["net"]),
                x_mm=float(item["x_mm"]),
                y_mm=float(item["y_mm"]),
                start_layer=str(item["start_layer"]),
                end_layer=str(item["end_layer"]),
                drill_mm=float(item["drill_mm"]),
                pad_mm=float(item["pad_mm"]),
                plating_m=float(item["plating_m"]),
                barrel_length_m=float(item["barrel_length_m"]),
                resistance_ohm=float(item["resistance_ohm"]),
                current_a=float(item["current_a"]),
                joule_power_w=float(item["joule_power_w"]),
                connected=bool(item.get("connected", True)),
                segment_currents_a=seg_map,
            )
        )
    return out


def _reconstruct_return_path_crossings(
    raw_crossings: list[dict[str, Any]],
) -> list[BoardReturnPathCrossing]:
    out: list[BoardReturnPathCrossing] = []
    for cr in raw_crossings:
        kind_raw = str(cr.get("kind", ReturnPathIssueKind.SPLIT_CROSSING.value))
        try:
            kind = ReturnPathIssueKind(kind_raw)
        except ValueError:
            kind = ReturnPathIssueKind.SPLIT_CROSSING
        start = cr["start_mm"]
        end = cr["end_mm"]
        stitch = cr.get("suggested_stitching_via_mm") or [
            0.5 * (float(start[0]) + float(end[0])),
            0.5 * (float(start[1]) + float(end[1])),
        ]
        out.append(
            BoardReturnPathCrossing(
                net=str(cr["net"]),
                layer=str(cr["layer"]),
                ref_layer=str(cr["ref_layer"]),
                kind=kind,
                start_mm=(float(start[0]), float(start[1])),
                end_mm=(float(end[0]), float(end[1])),
                length_mm=float(cr.get("length_mm", 0.0)),
                trace_width_mm=float(cr.get("trace_width_mm", 0.0)),
                severity_score=float(cr.get("severity_score", 0.0)),
                suggested_stitching_via_mm=(float(stitch[0]), float(stitch[1])),
                stitching_net=str(cr.get("stitching_net", "GND")),
                reference_layers_checked=tuple(
                    str(layer) for layer in cr.get("reference_layers_checked", ())
                ),
                note=str(cr.get("note", "")),
                merged_count=int(cr.get("merged_count", 1)),
                antipad_vias=tuple(AntipadVia(**v) for v in cr.get("antipad_vias", ())),
                max_transition_via_dist_mm=float(cr.get("max_transition_via_dist_mm", 2.5)),
            )
        )
    return out


def _analyze_cached_board_via_worker(
    cache: BoardCache,
    req: dict[str, Any],
    *,
    solver_runner: TerminableSolverRunner,
    impedance_cache: _ImpedanceCache | None = None,
    layout_audit_cache: _LayoutAuditCache | None = None,
) -> dict[str, Any]:
    """Run `/api/v1/analyze` through the isolated `TerminableSolverRunner`."""
    t0 = time.perf_counter()
    token = str(req.get("board_token") or "").strip()
    if not token:
        raise ValueError("Missing required field 'board_token'.")
    entry = cache.get(token)
    if entry is None:
        raise BoardTokenNotFoundError(
            f"Unknown or evicted board_token '{token}'. Re-run /api/v1/inspect."
        )

    target_net, srcs, snks, voltage_v, current_a = _resolve_cached_rail_inputs(entry, req)
    dx_mm = float(req.get("dx_mm", 0.5))
    if dx_mm <= 0.0:
        raise ValueError("dx_mm must be positive.")
    coupled = bool(req.get("coupled", False))
    skip_board_audits = bool(req.get("skip_board_audits", False))
    skip_return_path = bool(req.get("skip_return_path", False)) or skip_board_audits
    top_n = max(1, int(req.get("top_n", 10)))
    ambient_temp_c = float(req.get("ambient_temp_c", entry.intent.ambient_temp_c))
    options = _extract_phase3_request_options(entry, req, target_net)
    plan = _dc_plan(
        entry, req, target_net, voltage_v, current_a, ambient_temp_c, options, srcs, snks
    )
    current_a = plan.excitation_a
    screening = _screening_context(entry, req, target_net)
    worker_timeout_raw = req.get("worker_timeout_ms")
    worker_timeout_ms = None if worker_timeout_raw is None else worker_timeout_raw
    perf_budget = current_performance_budget()
    if perf_budget is not None and perf_budget.enabled and worker_timeout_ms is None:
        worker_timeout_ms = perf_budget.worker_timeout_ms

    board = entry.board
    if entry.intent.stackup_preset:
        board = apply_stackup_preset(board, entry.intent.stackup_preset)
    board_dict = PreparedBoard(board_geometry_to_dict(board))

    solver_payload: dict[str, Any] = {
        "board": board_dict,
        "sink_currents": plan.scaled_currents(options["sink_currents"]),
        "sink_weights": options["sink_weights"],
        "net": target_net,
        "source_refs": srcs,
        "sink_refs": snks,
        "v_source": voltage_v,
        "total_current_a": current_a,
        "dx_mm": dx_mm,
        "dy_mm": dx_mm,
        "top_n_hotspots": top_n,
        "auto_coarsen": True,
        "ignore_disconnected_sinks": not bool(req.get("strict_connectivity", False)),
    }
    if perf_budget is not None and perf_budget.enabled:
        solver_payload["max_grid_cells"] = perf_budget.max_grid_cells

    thermal_dict: dict[str, Any] | None = None
    if coupled:
        from eprjphys.orchestration.analysis import (
            apply_device_thermal_overrides,
            build_shared_thermal_materials,
            resolve_effective_thermal_env,
        )
        from eprjphys.solvers.thermal_25d import extract_device_heat_sources_from_board

        eff_intent = apply_device_thermal_overrides(
            entry.intent, options.get("device_thermal_overrides")
        )
        heat_sources = extract_device_heat_sources_from_board(
            board,
            intent=eff_intent,
            device_powers=options.get("device_powers_w"),
        )
        if heat_sources:
            solver_payload["heat_sources"] = [
                {
                    "name": hs.name,
                    "layer": hs.layer,
                    "region": list(hs.region),
                    "power_w": float(hs.power_w),
                    "theta_ja_c_per_w": hs.theta_ja_c_per_w,
                    "theta_jb_c_per_w": hs.theta_jb_c_per_w,
                    "theta_jc_c_per_w": hs.theta_jc_c_per_w,
                    "heatsink_rth_c_per_w": hs.heatsink_rth_c_per_w,
                    "tj_max_c": hs.tj_max_c,
                    "body_area_mm2": hs.body_area_mm2,
                    "epad_region": list(hs.epad_region) if hs.epad_region is not None else None,
                    "contact_wkb_hex": hs.contact_wkb_hex,
                    "jesd51_footprint_coupling": hs.jesd51_footprint_coupling,
                }
                for hs in heat_sources
            ]
        has_th_env = (
            getattr(eff_intent, "thermal_env", None) is not None
            or options.get("thermal_env") is not None
        )
        if has_th_env:
            eff_env = resolve_effective_thermal_env(
                eff_intent, thermal_env=options.get("thermal_env")
            )
            # Pass board=None so stackup coatings are applied once inside the worker's
            # solve_coupled_electro_thermal_from_board (avoiding double-counted mask Rth).
            mats = build_shared_thermal_materials(None, eff_env, ambient_temp_c=ambient_temp_c)
            solver_payload["materials"] = {
                "k_cu_w_per_mk": mats.k_cu_w_per_mk,
                "k_fr4_xy_w_per_mk": mats.k_fr4_xy_w_per_mk,
                "k_fr4_z_w_per_mk": mats.k_fr4_z_w_per_mk,
                "h_conv_top_w_per_m2k": mats.h_conv_top_w_per_m2k,
                "h_conv_bottom_w_per_m2k": mats.h_conv_bottom_w_per_m2k,
                "emissivity": mats.emissivity,
                "include_radiation": mats.include_radiation,
                "use_temp_dependent_convection": mats.use_temp_dependent_convection,
                "convection_char_length_m": mats.convection_char_length_m,
                "convection_orientation": mats.convection_orientation,
                "airflow_m_per_s": mats.airflow_m_per_s,
                "airflow_side": mats.airflow_side,
                "forced_h_conv_top_override_w_per_m2k": mats.forced_h_conv_top_override_w_per_m2k,
                "forced_h_conv_bottom_override_w_per_m2k": mats.forced_h_conv_bottom_override_w_per_m2k,
                "coating_top_m2k_per_w": mats.coating_top_m2k_per_w,
                "coating_bottom_m2k_per_w": mats.coating_bottom_m2k_per_w,
                "small_board_convection": mats.small_board_convection,
            }
            solver_payload["edge_cooling"] = bool(eff_env.edge_cooling)
            solver_payload["connector_cooling"] = bool(eff_env.connector_cooling)
            if eff_env.connector_conductance_w_per_k:
                solver_payload["connector_conductance_w_per_k"] = dict(
                    eff_env.connector_conductance_w_per_k
                )
        solver_payload["ambient_temp_c"] = ambient_temp_c
        coupled_dict = solver_runner.run(
            "thermal_25d",
            "solve_coupled_from_board",
            solver_payload,
            timeout_ms=worker_timeout_ms,
            include_fields=True,
        )
        ir_dict = coupled_dict["final_ir_result"]
        thermal_dict = coupled_dict["thermal_result"]
        via_rep_dict = coupled_dict["via_check"]
        via_top_overloaded = list(via_rep_dict.get("top_overloaded", ()))
        overloaded_vias_count = int(via_rep_dict.get("overloaded_count", 0))
        peak_temp_c = (
            round(float(thermal_dict["peak_temp_c"]), 3)
            if thermal_dict.get("peak_temp_c") is not None
            else None
        )
    else:
        solver_payload["temp_c"] = ambient_temp_c
        ir_dict = solver_runner.run(
            "dc_ir_25d",
            "solve_from_board",
            solver_payload,
            timeout_ms=worker_timeout_ms,
            include_fields=True,
        )
        via_objs = _reconstruct_via_currents(list(ir_dict.get("via_currents", ())))
        via_rep = check_via_currents(via_objs, ambient_temp_c=ambient_temp_c, top_n=top_n)
        via_top_overloaded = [asdict(v) for v in via_rep.top_overloaded]
        overloaded_vias_count = int(via_rep.overloaded_count)
        peak_temp_c = None

    rail = entry.intent.get_rail(target_net)
    if not rail and entry.draft_intent:
        rail = entry.draft_intent.get_rail(target_net)
    spec = envelope_spec(
        board,
        rail,
        plan,
        net=target_net,
        source_refs=srcs,
        sink_refs=snks,
        sink_currents=options["sink_currents"],
        sink_weights=options["sink_weights"],
        policy=EnvelopePolicy(**screening["policy"]),
        dx_mm=dx_mm,
        nominal_currents=screening["nominal_currents"],
        include_loop_gnd=options["include_loop_gnd"],
        gnd_net=options["gnd_net"],
    )
    safe_current = solver_runner.run(
        "dc_ir_25d",
        "safe_current_envelope",
        {"board": board_dict, "spec": asdict(spec)},
        timeout_ms=worker_timeout_ms,
        include_fields=False,
    )
    rp_dict: dict[str, Any] | None = None
    rp_crossings_objs: list[BoardReturnPathCrossing] = []
    if not skip_return_path:
        rp_dict = solver_runner.run(
            "return_path",
            "scan_board",
            {"board": board_dict},
            timeout_ms=worker_timeout_ms,
        )
        rp_crossings_objs = _reconstruct_return_path_crossings(
            list(rp_dict.get("crossings", ()))
        )

    ir_hs = [
        IrDropHotspot(
            net=target_net,
            layer=str(h["layer"]),
            x_mm=float(h["x_mm"]),
            y_mm=float(h["y_mm"]),
            current_density_a_per_mm2=float(h["current_density_a_per_mm2"]),
            ir_drop_mv=float(h["ir_drop_mv"]),
        )
        for h in ir_dict.get("hotspots", ())
    ]
    th_hs = (
        [
            PatchThermalHotspot(
                layer=str(h["layer"]),
                x_mm=float(h["x_mm"]),
                y_mm=float(h["y_mm"]),
                temp_c=float(h["temperature_c"]),
                temp_rise_c=float(h["temp_rise_c"]),
                net=target_net,
            )
            for h in thermal_dict.get("hotspots", ())
            if float(h.get("temp_rise_c", 0.0)) >= 5.0
        ]
        if thermal_dict is not None
        else []
    )
    via_pad_lookup = {
        (round(float(v["x_mm"]), 3), round(float(v["y_mm"]), 3)): float(v["pad_mm"])
        for v in ir_dict.get("via_currents", ())
    }
    ov_specs = [
        OverloadedViaSpec(
            net=str(v.get("net") or target_net),
            x_mm=float(v["x_mm"]),
            y_mm=float(v["y_mm"]),
            start_layer=str(v["start_layer"]),
            end_layer=str(v["end_layer"]),
            current_a=float(v["abs_current_a"]),
            utilization_ratio=float(v["utilization"]),
            drill_mm=float(v["drill_mm"]),
            pad_mm=max(
                via_pad_lookup.get(
                    (round(float(v["x_mm"]), 3), round(float(v["y_mm"]), 3)),
                    float(v["drill_mm"]) * 2.0,
                ),
                float(v["drill_mm"]) + 0.25,
            ),
        )
        for v in via_top_overloaded
        if v.get("status") in {"WARNING", "OVERLOAD"}
    ]
    patch_res = generate_additive_patches(
        board,
        ir_hotspots=ir_hs,
        thermal_hotspots=th_hs,
        overloaded_vias=ov_specs,
        return_path_crossings=rp_crossings_objs,
        constraints=_bridge_constraints(entry, req.get("rule_overrides")),
    )

    hotspots_payload = [
        {
            "rank": int(h["rank"]),
            "layer": str(h["layer"]),
            "x_mm": round(float(h["x_mm"]), 3),
            "y_mm": round(float(h["y_mm"]), 3),
            "x_mil": _mm_to_mil(float(h["x_mm"])),
            "y_mil": _mm_to_mil(float(h["y_mm"])),
            "zoom_box_mil": _zoom_box_mil(float(h["x_mm"]), float(h["y_mm"])),
            "current_density_a_mm2": round(float(h["current_density_a_per_mm2"]), 3),
            "drop_mv": round(float(h["ir_drop_mv"]), 3),
            "reason": (
                f"Peak |J|={float(h['current_density_a_per_mm2']):.1f} A/mm^2, "
                f"IR drop={float(h['ir_drop_mv']):.2f} mV on {h['layer']}"
            ),
        }
        for h in list(ir_dict.get("hotspots", ()))[:top_n]
    ]

    vias_payload = []
    for v in via_top_overloaded[:top_n]:
        vx, vy = float(v["x_mm"]), float(v["y_mm"])
        drill_mm = float(v["drill_mm"])
        pad_mm = via_pad_lookup.get((round(vx, 3), round(vy, 3)), drill_mm * 2.0)
        vias_payload.append(
            {
                "via_id": str(v["via_id"]),
                "net": str(v.get("net") or target_net),
                "x_mm": round(vx, 3),
                "y_mm": round(vy, 3),
                "x_mil": _mm_to_mil(vx),
                "y_mil": _mm_to_mil(vy),
                "zoom_box_mil": _zoom_box_mil(vx, vy),
                "current_a": round(float(v["abs_current_a"]), 4),
                "max_current_a": round(float(v["rated_current_a"]), 4),
                "utilization": round(float(v["utilization"]), 3),
                "drill_mm": round(drill_mm, 3),
                "pad_mm": round(pad_mm, 3),
            }
        )

    rp_rows = _return_violations(rp_crossings_objs, patch_res)
    rp_payload = rp_rows[:top_n]
    if not skip_return_path:
        with entry._rail_cache_lock:
            entry.last_rp_crossings = rp_rows
    patches_payload, downgraded_payload = _format_patches_payload(patch_res)

    impedance_payload: dict[str, Any] | None = None
    if not skip_return_path:
        geometry_hash = entry.geometry_hash or compute_geometry_hash(board)
        entry.geometry_hash = geometry_hash
        imp_rep, _ = _scan_board_impedance_cached(
            board,
            _audit_geometry_key(geometry_hash, entry.intent),
            impedance_cache=impedance_cache,
            force_refresh=bool(req.get("force_refresh", False)),
        )
        impedance_payload = _serialize_impedance_summary(imp_rep, top_n=top_n)

    max_ir_drop_v = float(ir_dict.get("max_ir_drop_v") or 0.0)
    ref_v = float(ir_dict.get("reference_voltage_v") or voltage_v)
    max_drop_mv = max_ir_drop_v * 1.0e3
    min_voltage_v = ref_v - max_ir_drop_v
    if skip_board_audits:
        layout = _deferred_layout_audit_stub()
    else:
        geometry_hash = entry.geometry_hash or compute_geometry_hash(board)
        entry.geometry_hash = geometry_hash
        layout_limit_overrides = _extract_layout_limit_overrides(req)
        layout_hash = _layout_input_hash(board, entry.intent)
        overrides_fp = canonical_json_fingerprint(dict(layout_limit_overrides or {}))
        force_refresh_worker = bool(req.get("force_refresh", False))
        full_layout = (
            layout_audit_cache.get(geometry_hash, layout_hash, overrides_fp)
            if (layout_audit_cache is not None and not force_refresh_worker)
            else None
        )
        if full_layout is None:
            review = LayoutCache() if force_refresh_worker else entry.layout_review
            with review.scope(board), entry.mountings.inputs.scope(board):
                full_layout = _run_layout_audit_with_overrides(
                    board,
                    entry.intent,
                    top_n=CACHE_ITEM_CAP,
                    layout_limit_overrides=layout_limit_overrides,
                )
            if layout_audit_cache is not None:
                layout_audit_cache.put(geometry_hash, layout_hash, overrides_fp, full_layout)
        layout = copy.deepcopy(full_layout)
        for key, omitted in (("findings", "omitted"), ("decoupling_loops", "loops_omitted")):
            items = list(layout.get(key) or ())
            layout[key] = items[:top_n]
            layout[omitted] = int(layout.get(omitted, 0)) + (len(items) - len(layout[key]))
    findings: list[dict] = []
    device_junctions_payload: list[dict[str, Any]] | None = None
    max_junction_temp_c: float | None = None
    over_temp_devices: int | None = None
    thermal_runaway_risk = bool(coupled_dict.get("thermal_runaway_risk", False)) if coupled else False
    coupled_converged = bool(coupled_dict.get("converged", False)) if coupled else None
    if thermal_dict is not None:
        from eprjphys.report.rule_catalog import (
            TEMP_ERROR_C,
            TEMP_RISE_ERROR_C,
            TEMP_RISE_WARN_C,
            TEMP_WARN_C,
            rule_limit_text,
            rule_why,
        )
        from eprjphys.report.summary import (
            grade_temperature,
            layer_display_name,
            make_finding_id,
        )

        th_layers = list(thermal_dict.get("layer_names") or ())
        default_th_layer = str(th_layers[0]) if th_layers else ""
        if thermal_dict.get("peak_temp_c") is not None:
            th_peak = float(thermal_dict["peak_temp_c"])
            t_sev = grade_temperature(
                th_peak,
                ambient_temp_c,
                thermal_runaway_risk=thermal_runaway_risk,
            )
            if thermal_runaway_risk or t_sev != "ok":
                th_hotspots = list(thermal_dict.get("hotspots") or ())
                top_th = th_hotspots[0] if th_hotspots else None
                tx = float(top_th["x_mm"]) if top_th is not None else 0.0
                ty = float(top_th["y_mm"]) if top_th is not None else 0.0
                tlayer = str(top_th.get("layer") or default_th_layer) if top_th is not None else default_th_layer
                tlayer_cn = layer_display_name(tlayer)
                rise = th_peak - float(ambient_temp_c)
                is_err = t_sev == "error"
                abs_lim = TEMP_ERROR_C if is_err else TEMP_WARN_C
                rise_lim = TEMP_RISE_ERROR_C if is_err else TEMP_RISE_WARN_C
                by_rise = th_peak < abs_lim and rise >= rise_lim
                if thermal_runaway_risk:
                    title = f"存在热失控风险（峰值 {th_peak:.1f}°C）"
                    headline = f"{target_net} 有热失控风险：越热电阻越大、越大越热"
                    explanation = (
                        f"网络 {target_net} 在电热耦合迭代中温升持续发散或超过安全上限"
                        f"（峰值 {th_peak:.1f}°C，温升 +{rise:.1f} K），"
                        "铜阻随温度升高引发恶性发热循环。"
                    )
                    fix = (
                        "请立即核对工作电流是否超出预期，"
                        "并大幅加宽主干铜皮、增厚铜箔或并联多颗载流/散热过孔。"
                    )
                else:
                    title = f"局部温升偏高（{th_peak:.1f}°C / +{rise:.1f} K）"
                    headline = f"{target_net} 附近会热到约 {th_peak:.0f} °C"
                    explanation = (
                        f"网络 {target_net} 在{tlayer_cn} ({tx:.2f}, {ty:.2f}) mm 附近稳态温度约 "
                        f"{th_peak:.1f}°C"
                        f"（相对环境 {ambient_temp_c:.0f}°C 温升 +{rise:.1f} K）。"
                    )
                    fix = "建议在高温区域扩大散热铺铜并增加散热过孔，将热量导通到其他铜层。"
                findings.append(
                    {
                        "id": make_finding_id("thermal", target_net, tlayer, tx, ty),
                        "category": "thermal",
                        "rule": "温升检查",
                        "rule_code": "PHY_TEMP",
                        "headline": headline,
                        "measured": round(rise if by_rise else th_peak, 2),
                        "limit": rise_lim if by_rise else abs_lim,
                        "unit": "K" if by_rise else "°C",
                        "measured_text": (
                            f"最高约 {th_peak:.2f} °C"
                            f"（比环境 {ambient_temp_c:.0f} °C 高 {rise:.2f} K）"
                        ),
                        "limit_text": rule_limit_text("PHY_TEMP"),
                        "why": rule_why("PHY_TEMP"),
                        "fix_steps": [
                            f"在{tlayer_cn} ({tx:.1f}, {ty:.1f}) mm 附近扩大 {target_net} 铺铜面积，帮助散热",
                            "在发热区域加几个散热过孔，把热量导到其他铜层",
                            "核对面板里填写的工作电流是否偏大",
                        ],
                        "severity_level": "error" if thermal_runaway_risk else t_sev,
                        "title": title,
                        "net": target_net,
                        "layer": tlayer,
                        "layer_display": tlayer_cn,
                        "explanation": explanation,
                        "fix_suggestion": fix,
                        "x_mm": _q0(tx, PREC_MM),
                        "y_mm": _q0(ty, PREC_MM),
                        "x_mil": _mm_to_mil(tx),
                        "y_mil": _mm_to_mil(ty),
                        "zoom_box_mil": _zoom_box_mil(tx, ty),
                    }
                )

        raw_dev_results = list(thermal_dict.get("device_results") or ())
        device_junctions_payload = [
            {
                "refdes": str(dr["refdes"]),
                "layer": str(dr.get("layer") or ""),
                "power_w": _q0(float(dr["power_w"]), 4),
                "board_temp_c": quantize_float(float(dr["board_temp_c"]), PREC_TEMP_C),
                "junction_temp_c": (
                    quantize_float(float(dr["junction_temp_c"]), PREC_TEMP_C)
                    if dr.get("junction_temp_c") is not None
                    else None
                ),
                "tj_max_c": (
                    quantize_float(float(dr["tj_max_c"]), PREC_TEMP_C)
                    if dr.get("tj_max_c") is not None
                    else None
                ),
                "margin_c": (
                    quantize_float(float(dr["margin_c"]), PREC_TEMP_C)
                    if dr.get("margin_c") is not None
                    else None
                ),
                "over_temp": bool(dr.get("over_temp")),
                "heat_to_board_w": _q0(float(dr.get("heat_to_board_w") or 0.0), 4),
                "heat_to_top_w": _q0(float(dr.get("heat_to_top_w") or 0.0), 4),
                "heat_to_board_ratio": _q0(float(dr.get("heat_to_board_ratio") or 0.0), 4),
                "model_kind": str(dr.get("model_kind") or "2r"),
            }
            for dr in raw_dev_results
        ]
        junc_temps = [
            float(dr["junction_temp_c"])
            for dr in raw_dev_results
            if dr.get("junction_temp_c") is not None
        ]
        if junc_temps:
            max_junction_temp_c = quantize_float(max(junc_temps), PREC_TEMP_C)
        over_temp_devices = sum(1 for dr in raw_dev_results if dr.get("over_temp"))
        for dr in raw_dev_results:
            if not dr.get("over_temp"):
                continue
            ref = str(dr["refdes"])
            dx_x, dx_y = _resolve_device_xy_mm(board, ref)
            dlayer = str(dr.get("layer") or default_th_layer)
            dlayer_cn = layer_display_name(dlayer)
            t_meas = float(
                dr["junction_temp_c"] if dr.get("junction_temp_c") is not None else dr["board_temp_c"]
            )
            t_lim = float(dr["tj_max_c"]) if dr.get("tj_max_c") is not None else float(TEMP_ERROR_C)
            t_board = float(dr["board_temp_c"])
            p_w = float(dr["power_w"])
            temp_label = "结温" if dr.get("junction_temp_c") is not None else "表面温度"
            findings.append(
                {
                    "id": make_finding_id("thermal", f"{target_net}:{ref}", dlayer, dx_x, dx_y),
                    "category": "thermal",
                    "rule": "器件结温超限",
                    "rule_code": "PHY_DEVICE_TJ",
                    "refdes": ref,
                    "headline": f"器件 {ref} 预测{temp_label} {t_meas:.1f} °C 超过上限 {t_lim:g} °C",
                    "measured": round(t_meas, 2),
                    "limit": round(t_lim, 2),
                    "unit": "°C",
                    "measured_text": (
                        f"{ref} {temp_label}约 {t_meas:.2f} °C"
                        f"（板温 {t_board:.2f} °C，功耗 {p_w:.3f} W）"
                    ),
                    "limit_text": f"器件允许工作{temp_label} ≤ {t_lim:g} °C",
                    "why": "半导体结温超过额定工作上限会加速老化、引发热关断甚至导致永久失效。",
                    "fix_steps": [
                        f"在 {ref} 散热焊盘或周边铜皮补充散热过孔阵列，将热量导通至内层/底层完整地平面",
                        f"扩大 {dlayer_cn} ({dx_x:.1f}, {dx_y:.1f}) mm 附近散热铺铜或加装顶部散热片",
                        f"核对 {ref} 功耗（{p_w:.3f} W）与封装热阻参数，必要时降低压差或分担负载电流",
                    ],
                    "severity_level": "error",
                    "title": f"器件 {ref} {temp_label}超限（{t_meas:.1f}°C > {t_lim:g}°C）",
                    "net": target_net,
                    "layer": dlayer,
                    "layer_display": dlayer_cn,
                    "explanation": (
                        f"器件 {ref} 在功耗 {p_w:.3f} W 与当前散热条件下，"
                        f"预测{temp_label}达到 {t_meas:.1f}°C（焊盘板温 {t_board:.1f}°C），"
                        f"超过允许上限 {t_lim:g}°C。"
                    ),
                    "fix_suggestion": (
                        f"建议在 {ref} 热焊盘下方增加散热过孔、扩大多层散热铜皮，"
                        "或加装散热片/增强风冷以降低结温。"
                    ),
                    "x_mm": _q0(dx_x, PREC_MM),
                    "y_mm": _q0(dx_y, PREC_MM),
                    "x_mil": _mm_to_mil(dx_x),
                    "y_mil": _mm_to_mil(dx_y),
                    "zoom_box_mil": _zoom_box_mil(dx_x, dx_y),
                }
            )
    if layout["finding_count"]:
        _append_manual_layout_findings(findings, layout)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    heatmaps = _build_heatmaps_payload_from_dicts(ir_dict, thermal_dict)
    worker_summary: dict[str, Any] = {
        "net": target_net,
        "primary_layer": _analysis_primary_layer(entry, target_net, heatmaps),
        "safe_current_envelope": safe_current,
        "health_basis": plan.current_purpose,
        "overall_summary": safe_current["summary_zh"],
        **({"health_level": envelope_health("ok", safe_current)}
           if safe_current.get("decision") in {"exceeds", "allocation_sensitive"} else {}),
        "precheck": plan.result(
            coupled_dict.get("cold_dc") if coupled else ir_dict.get("dc_reference"),
            coupled=coupled,
        ),
        "voltage_v": round(voltage_v, 4),
        "current_a": round(current_a, 4),
        "max_drop_mv": round(max_drop_mv, 3),
        "min_voltage_v": round(min_voltage_v, 5),
        "peak_j_a_per_mm2": round(
            float(ir_dict.get("peak_current_density_a_per_mm2") or 0.0), 3
        ),
        "peak_temp_c": peak_temp_c,
        "max_junction_temp_c": max_junction_temp_c,
        "over_temp_devices": over_temp_devices,
        "device_junctions": device_junctions_payload,
        "thermal_runaway_risk": thermal_runaway_risk,
        "coupled_converged": coupled_converged,
        "solver_backend": str(ir_dict.get("solver_used") or "worker"),
        "overloaded_vias_count": overloaded_vias_count,
        "split_crossings_count": int(rp_dict.get("total_crossings", 0)) if rp_dict else 0,
        "screened_via_escapes": int(rp_dict.get("screened_via_escapes", 0)) if rp_dict else 0,
        "proposed_patches_count": len(patches_payload),
        "skipped_sinks": list(ir_dict.get("skipped_sinks", ())),
        "elapsed_ms": elapsed_ms,
        "worker_isolated": True,
        "layout_findings_count": layout["finding_count"],
        "source_refs": srcs,
        "sink_refs": snks,
    }
    if label := worker_summary["precheck"].get("trial_label_zh"):
        scope = "，温度仅适用于本次试算" if coupled else ""
        worker_summary["overall_summary"] = f"{label}{scope}。{worker_summary['overall_summary']}"
    if thermal_runaway_risk:
        worker_summary["health_level"] = "error"
    if over_temp_devices:
        worker_summary["health_level"] = "error"
        worker_summary["overall_summary"] = (
            f"{worker_summary['overall_summary']}另有 {over_temp_devices} 颗器件预测结温超过上限。"
        )
    if skip_board_audits:
        worker_summary["board_audits_deferred"] = True

    payload = {
        "ok": True,
        "layout_audit": layout,
        "findings": findings,
        "device_junctions": device_junctions_payload,
        "parse_warnings": list(board.parse_warnings),
        "summary": worker_summary,
        "impedance": impedance_payload,
        "bbox_mm": _board_bbox_list(board),
        "layers": [layer.name for layer in board.copper_layers()],
        "hotspots": hotspots_payload,
        "overloaded_vias": vias_payload,
        "return_path_violations": rp_payload,
        "patches": patches_payload,
        "downgraded": downgraded_payload,
        "heatmaps": heatmaps,
        "provenance": _build_provenance(
            scope="net",
            net=target_net,
            revision=_analysis_revision(req),
            conditions=_analysis_conditions(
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
                    "sink_currents": options["sink_currents"],
                    "sink_weights": options["sink_weights"],
                    "skip_board_audits": True if skip_board_audits else None,
                },
            ),
            geometry_hash=entry.geometry_hash or compute_geometry_hash(board),
            computed_at=None,
            source="solved",
        ),
    }
    _stamp_performance_metadata(payload, perf_budget)
    return seal_structured_dict(payload, build_watermark_payload(surface="ext_ui"))
