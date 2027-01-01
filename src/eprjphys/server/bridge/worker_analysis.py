"""Terminable worker-isolated board analysis and result reconstruction."""

from __future__ import annotations

import contextvars
import copy
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from typing import Any

from eprjphys.core.dc_precheck import EnvelopePolicy, envelope_spec
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.stackup_presets import apply_stackup_preset
from eprjphys.core.watermark import maybe_seal_structured_dict
from eprjphys.patching.generator import (
    IrDropHotspot,
    OverloadedViaSpec,
    generate_additive_patches,
)
from eprjphys.patching.generator import (
    ThermalHotspot as PatchThermalHotspot,
)
from eprjphys.pipeline import compute_geometry_hash
from eprjphys.report.summary import build_overall_assessment
from eprjphys.solvers.dc_ir_25d import ViaCurrentResult
from eprjphys.solvers.plugin_contract import board_geometry_to_dict
from eprjphys.solvers.return_path import BoardReturnPathCrossing, ReturnPathIssueKind
from eprjphys.solvers.return_voids import AntipadVia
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
from .cache import (
    BoardCache,
    _deferred_layout_audit_stub,
    _ImpedanceCache,
    _LayoutAuditCache,
    _restore_trace,
    _ReturnPathCache,
)
from .common import (
    CACHE_ITEM_CAP,
    BoardTokenNotFoundError,
)
from .findings import (
    _audit_geometry_key,
    _bridge_constraints,
    _build_rule_thresholds,
    _extract_layout_limit_overrides,
    _filter_low_speed_crossings,
    _format_patches_payload,
    _return_violations,
    _run_or_get_cached_layout_audit,
)
from .heatmaps import (
    _build_heatmaps_payload_from_dicts,
    _scan_board_impedance_cached,
    _serialize_impedance_summary,
)
from .inspect import _resolve_cached_rail_inputs
from .postprocess import (
    NormalizedCoupledResult,
    NormalizedIrResult,
    NormalizedReturnPath,
    NormalizedSolverOutput,
    NormalizedViaCheck,
    _assemble_findings_payload,
    _build_analysis_summary_and_payload,
    _build_hotspots_payload,
    _build_rp_cache_key,
    _build_vias_payload,
    _extract_impedance_overrides,
    _resolve_rp_merge_radius_mm,
    _serialize_heat_sources,
    _serialize_thermal_materials,
)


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
        raw_field_res = cr.get("field_result")
        field_result = dict(raw_field_res) if isinstance(raw_field_res, dict) else {}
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
                end_ref_layer=str(cr.get("end_ref_layer", "")),
                field_result=field_result,
                candidate_drill_mm=float(cr.get("candidate_drill_mm", 0.3)),
                candidate_pad_mm=float(cr.get("candidate_pad_mm", 0.6)),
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
    return_path_cache: _ReturnPathCache | None = None,
    impedance_cache: _ImpedanceCache | None = None,
    layout_audit_cache: _LayoutAuditCache | None = None,
    prepared_board: PreparedBoard | None = None,
    precomputed_safe_current: dict[str, Any] | None = None,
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
    geometry_hash = entry.geometry_hash or compute_geometry_hash(board)
    entry.geometry_hash = geometry_hash
    board_dict = (
        prepared_board
        if prepared_board is not None
        else PreparedBoard(board_geometry_to_dict(board))
    )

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
        "top_n_hotspots": max(top_n, CACHE_ITEM_CAP),
        "auto_coarsen": True,
        "ignore_disconnected_sinks": not bool(req.get("strict_connectivity", False)),
    }
    if perf_budget is not None and perf_budget.enabled:
        solver_payload["max_grid_cells"] = perf_budget.max_grid_cells

    rail = entry.intent.get_rail(target_net)
    if not rail and entry.draft_intent:
        rail = entry.draft_intent.get_rail(target_net)
    spec_dict: dict[str, Any] | None = None
    if precomputed_safe_current is None:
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
        spec_dict = asdict(spec)

    force_refresh_worker = bool(req.get("force_refresh", False))
    perf_active = bool(perf_budget is not None and perf_budget.enabled)
    rule_overrides_map = (
        req.get("rule_overrides") if isinstance(req.get("rule_overrides"), dict) else None
    )
    thresholds = _build_rule_thresholds(rule_overrides_map)
    rp_merge_radius_mm = _resolve_rp_merge_radius_mm(thresholds)
    audit_key = _audit_geometry_key(geometry_hash, entry.intent)
    rp_cache_key = _build_rp_cache_key(
        audit_key, perf_active=perf_active, rp_merge_radius_mm=rp_merge_radius_mm
    )
    imp_overrides = (
        _extract_impedance_overrides(rule_overrides_map) if not skip_return_path else {}
    )

    def _run_primary_solve() -> tuple[
        dict[str, Any] | None,
        dict[str, Any],
        dict[str, Any] | None,
        NormalizedViaCheck,
    ]:
        if coupled:
            c_dict = solver_runner.run(
                "thermal_25d",
                "solve_coupled_from_board",
                solver_payload,
                timeout_ms=worker_timeout_ms,
                include_fields=True,
            )
            c_ir = c_dict["final_ir_result"]
            c_th = c_dict["thermal_result"]
            via_check = NormalizedViaCheck.from_worker(c_dict["via_check"])
            return c_dict, c_ir, c_th, via_check
        d_ir = solver_runner.run(
            "dc_ir_25d",
            "solve_from_board",
            solver_payload,
            timeout_ms=worker_timeout_ms,
            include_fields=True,
        )
        v_objs = _reconstruct_via_currents(list(d_ir.get("via_currents", ())))
        rule_ov = rule_overrides_map or {}
        via_kw: dict[str, float] = {}
        if rule_ov.get("via_target_temp_rise_c") is not None:
            via_kw["target_temp_rise_c"] = float(rule_ov["via_target_temp_rise_c"])
        if rule_ov.get("via_warn_util_pct") is not None:
            via_kw["warning_utilization"] = float(rule_ov["via_warn_util_pct"]) / 100.0
        if rule_ov.get("via_error_util_pct") is not None:
            via_kw["overload_utilization"] = float(rule_ov["via_error_util_pct"]) / 100.0
        v_rep_obj = check_via_currents(
            v_objs, ambient_temp_c=ambient_temp_c, top_n=top_n, **via_kw
        )
        return None, d_ir, None, NormalizedViaCheck.from_inproc(v_rep_obj)

    def _run_safe_envelope() -> dict[str, Any]:
        if precomputed_safe_current is not None:
            return precomputed_safe_current
        assert spec_dict is not None
        return solver_runner.run(
            "dc_ir_25d",
            "safe_current_envelope",
            {"board": board_dict, "spec": spec_dict},
            timeout_ms=worker_timeout_ms,
            include_fields=False,
        )

    def _run_rp_worker() -> tuple[int, int, list[BoardReturnPathCrossing]]:
        if return_path_cache is not None and not force_refresh_worker:
            rp_hit = return_path_cache.get(rp_cache_key)
            if rp_hit is not None:
                return (
                    int(rp_hit.total_crossings),
                    int(rp_hit.screened_via_escapes),
                    list(rp_hit.crossings),
                )
        raw_rp = solver_runner.run(
            "return_path",
            "scan_board",
            {"board": board_dict, "merge_radius_mm": rp_merge_radius_mm},
            timeout_ms=worker_timeout_ms,
        )
        crossings = _reconstruct_return_path_crossings(list(raw_rp.get("crossings", ())))
        total_cr = int(raw_rp.get("total_crossings", 0))
        screened_esc = int(raw_rp.get("screened_via_escapes", 0))
        if return_path_cache is not None:
            from eprjphys.solvers.return_path import BoardReturnPathReport

            trace_results = [
                _restore_trace({k: v for k, v in t.items() if k != "passed"})
                for t in raw_rp.get("trace_results", ())
                if isinstance(t, dict)
            ]
            return_path_cache.put(
                rp_cache_key,
                BoardReturnPathReport(
                    board_name=str(raw_rp.get("board_name") or board.name),
                    scanned_nets=[str(n) for n in raw_rp.get("scanned_nets", ())],
                    screened_via_escapes=screened_esc,
                    trace_results=trace_results,
                    crossings=crossings,
                    layer_transitions=_reconstruct_return_path_crossings(
                        list(raw_rp.get("layer_transitions", ()))
                    ),
                    reference_layer_map={
                        str(k): tuple(str(x) for x in v)
                        for k, v in (raw_rp.get("reference_layer_map") or {}).items()
                    },
                ),
            )
        return total_cr, screened_esc, crossings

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
            solver_payload["heat_sources"] = _serialize_heat_sources(heat_sources)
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
            solver_payload["materials"] = _serialize_thermal_materials(mats)
            solver_payload["edge_cooling"] = bool(eff_env.edge_cooling)
            solver_payload["connector_cooling"] = bool(eff_env.connector_cooling)
            if eff_env.connector_conductance_w_per_k:
                solver_payload["connector_conductance_w_per_k"] = dict(
                    eff_env.connector_conductance_w_per_k
                )
        solver_payload["ambient_temp_c"] = ambient_temp_c
    else:
        solver_payload["temp_c"] = ambient_temp_c

    eff_max_workers = max(
        solver_runner.max_workers,
        perf_budget.solve_slots if perf_active and perf_budget is not None else 1,
    )
    free_slots = max(0, eff_max_workers - solver_runner.active_workers)
    idle_warm = getattr(solver_runner, "idle_workers", 0)
    # Only spawn additional parallel worker processes in Performance Mode or when
    # multiple warm workers are already resident; otherwise reuse one warm worker
    # sequentially to avoid ~1.3s Windows cold-spawn + extra RAM overhead.
    parallel_slots = min(3, free_slots) if perf_active else min(3, free_slots, idle_warm)
    rp_needs_worker = not skip_return_path and (
        return_path_cache is None
        or force_refresh_worker
        or return_path_cache.get(rp_cache_key) is None
    )
    needed_actions = (
        1 + int(precomputed_safe_current is None) + int(rp_needs_worker)
    )
    can_parallelize_actions = parallel_slots >= 2 and needed_actions >= 2

    rp_screened_escapes = 0
    rp_crossings_objs: list[BoardReturnPathCrossing] = []

    if can_parallelize_actions:
        max_parallel = min(needed_actions, parallel_slots)
        with ThreadPoolExecutor(
            max_workers=max_parallel, thread_name_prefix="worker-stage"
        ) as pool:
            fut_primary = pool.submit(contextvars.copy_context().run, _run_primary_solve)
            fut_env = (
                pool.submit(contextvars.copy_context().run, _run_safe_envelope)
                if precomputed_safe_current is None
                else None
            )
            fut_rp = (
                pool.submit(contextvars.copy_context().run, _run_rp_worker)
                if not skip_return_path
                else None
            )
            try:
                coupled_dict, ir_dict, thermal_dict, via_check = fut_primary.result()
                safe_current = (
                    fut_env.result() if fut_env is not None else precomputed_safe_current
                )
                if fut_rp is not None:
                    _, rp_screened_escapes, rp_crossings_objs = fut_rp.result()
            except BaseException:
                for f in (fut_primary, fut_env, fut_rp):
                    if f is not None:
                        f.cancel()
                raise
    else:
        coupled_dict, ir_dict, thermal_dict, via_check = _run_primary_solve()
        safe_current = _run_safe_envelope()
        if not skip_return_path:
            _, rp_screened_escapes, rp_crossings_objs = _run_rp_worker()

    ir_norm = NormalizedIrResult.from_worker(
        ir_dict, default_dx_mm=dx_mm, default_voltage_v=voltage_v
    )
    coupled_norm = NormalizedCoupledResult.from_worker(coupled_dict, thermal_dict)
    target_net_traces = tuple(t for t in board.traces if t.net == target_net)

    ir_hs = [
        IrDropHotspot(
            net=target_net,
            layer=h.layer,
            x_mm=h.x_mm,
            y_mm=h.y_mm,
            current_density_a_per_mm2=h.current_density_a_per_mm2,
            ir_drop_mv=h.ir_drop_mv,
        )
        for h in ir_norm.hotspots
    ]
    th_hs = (
        [
            PatchThermalHotspot(
                layer=str(h.layer or ""),
                x_mm=h.x_mm,
                y_mm=h.y_mm,
                temp_c=h.temperature_c,
                temp_rise_c=h.temp_rise_c,
                net=target_net,
            )
            for h in coupled_norm.thermal_result.hotspots
            if h.temp_rise_c >= 5.0
        ]
        if coupled_norm is not None
        else []
    )
    via_pad_lookup = {(round(v.x_mm, 3), round(v.y_mm, 3)): v.pad_mm for v in ir_norm.via_currents}
    ov_specs = [
        OverloadedViaSpec(
            net=v.net or target_net,
            x_mm=v.x_mm,
            y_mm=v.y_mm,
            start_layer=v.start_layer,
            end_layer=v.end_layer,
            current_a=v.abs_current_a,
            utilization_ratio=v.utilization,
            drill_mm=v.drill_mm,
            pad_mm=max(
                via_pad_lookup.get((round(v.x_mm, 3), round(v.y_mm, 3)), v.drill_mm * 2.0),
                v.drill_mm + 0.25,
            ),
        )
        for v in via_check.assessments
        if v.status in {"WARNING", "OVERLOAD"}
    ]
    rp_crossings_objs = _filter_low_speed_crossings(rp_crossings_objs, rule_overrides_map)
    patch_res = generate_additive_patches(
        board,
        ir_hotspots=ir_hs,
        thermal_hotspots=th_hs,
        overloaded_vias=ov_specs,
        return_path_crossings=rp_crossings_objs,
        constraints=_bridge_constraints(entry, rule_overrides_map),
    )

    item_cap = max(top_n, CACHE_ITEM_CAP)
    full_hotspots = _build_hotspots_payload(
        ir_norm,
        target_net=target_net,
        voltage_v=voltage_v,
        target_net_traces=target_net_traces,
        thresholds=thresholds,
        item_cap=item_cap,
    )
    full_vias = _build_vias_payload(
        ir_norm,
        via_check,
        target_net=target_net,
        thresholds=thresholds,
        item_cap=item_cap,
    )
    rp_rows = _return_violations(
        rp_crossings_objs, patch_res, thresholds=thresholds, rule_overrides=rule_overrides_map
    )
    rp_payload = rp_rows[:top_n]
    if not skip_return_path:
        with entry._rail_cache_lock:
            entry.last_rp_crossings = rp_rows
    patches_payload, downgraded_payload = _format_patches_payload(patch_res)

    impedance_payload: dict[str, Any] | None = None
    if not skip_return_path:
        imp_rep, _ = _scan_board_impedance_cached(
            board,
            audit_key,
            impedance_cache=impedance_cache,
            force_refresh=force_refresh_worker,
            **imp_overrides,
        )
        impedance_payload = _serialize_impedance_summary(imp_rep, top_n=top_n)

    if skip_board_audits:
        layout = _deferred_layout_audit_stub()
    else:
        layout_limit_overrides = _extract_layout_limit_overrides(req)
        full_layout = _run_or_get_cached_layout_audit(
            board,
            entry,
            geometry_hash=geometry_hash,
            layout_limit_overrides=layout_limit_overrides,
            layout_audit_cache=layout_audit_cache,
            force_refresh=force_refresh_worker,
        )
        layout = dict(full_layout)
        for key, omitted in (("findings", "omitted"), ("decoupling_loops", "loops_omitted")):
            items = full_layout.get(key) or ()
            sliced = copy.deepcopy(list(items[:top_n]))
            layout[key] = sliced
            layout[omitted] = int(full_layout.get(omitted, 0)) + (len(items) - len(sliced))

    findings = _assemble_findings_payload(
        target_net=target_net,
        voltage_v=voltage_v,
        ambient_temp_c=ambient_temp_c,
        ir=ir_norm,
        coupled=coupled_norm,
        hotspots_payload=full_hotspots,
        vias_payload=full_vias,
        rp_payload=rp_rows[:item_cap],
        patches_payload=patches_payload,
        layout=layout,
        target_net_traces=target_net_traces,
        board=board,
        thresholds=thresholds,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    heatmaps = _build_heatmaps_payload_from_dicts(
        ir_dict, thermal_dict, coupled_requested=coupled
    )
    split_crossings_total = len(rp_rows)
    precheck_result = plan.result(
        coupled_dict.get("cold_dc") if coupled and coupled_dict is not None else ir_dict.get("dc_reference"),
        coupled=coupled,
    )
    solver_output = NormalizedSolverOutput(
        ir=ir_norm,
        via_check=via_check,
        coupled=coupled_norm,
        return_path=NormalizedReturnPath(
            crossings=tuple(rp_crossings_objs),
            total_crossings=split_crossings_total,
            screened_via_escapes=rp_screened_escapes if not skip_return_path else 0,
        ),
        precheck=precheck_result,
    )
    payload = _build_analysis_summary_and_payload(
        entry=entry,
        board=board,
        solver_output=solver_output,
        target_net=target_net,
        srcs=srcs,
        snks=snks,
        voltage_v=voltage_v,
        current_a=current_a,
        dx_mm=dx_mm,
        ambient_temp_c=ambient_temp_c,
        skip_board_audits=skip_board_audits,
        worker_isolated=True,
        hotspots_payload=full_hotspots[:top_n],
        vias_payload=full_vias[:top_n],
        rp_payload=rp_payload,
        split_crossings_total=split_crossings_total,
        patches_payload=patches_payload,
        downgraded_payload=downgraded_payload,
        findings_payload=findings,
        layout=layout,
        heatmaps_payload=heatmaps,
        impedance_payload=impedance_payload,
        safe_current=safe_current,
        thresholds=thresholds,
        perf_budget=perf_budget,
        assess_fn=build_overall_assessment,
        extra_summary={"elapsed_ms": elapsed_ms},
        extra_payload={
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
        },
    )
    return maybe_seal_structured_dict(payload, surface="ext_ui")
