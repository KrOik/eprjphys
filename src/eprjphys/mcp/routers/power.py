"""Declarative MCP v2 `DomainRouter` for the `power` domain (9 canonical tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

import json
from pathlib import Path
from typing import Any

from eprjphys.mcp.context import PCB_PROBES_PROFILE, STANDARD_PROFILE, McpRuntimeContext
from eprjphys.mcp.middleware import McpToolError, ToolCallContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.routers.board import (
    mint_and_cache_board_ref,
    resolve_after_board_project,
    resolve_request_board_source,
)
from eprjphys.mcp.schemas.power import (
    PowerAcLossRequest,
    PowerAcLossResponse,
    PowerCrossSectionRequest,
    PowerCrosstalkRequest,
    PowerFieldStudyResponse,
    PowerHeatmapRequest,
    PowerHeatmapResponse,
    PowerIntegrityResponse,
    PowerLineProfileRequest,
    PowerMarginsRequest,
    PowerMultiphysicsRequest,
    PowerMultiphysicsResponse,
    PowerPdntargetRequest,
    PowerProbePointRequest,
    PowerResistanceRequest,
    PowerResistanceResponse,
    PowerSolveRequest,
    PowerSolveResponse,
    PowerThermalCatalogRequest,
    PowerThermalCatalogResponse,
    PowerThermalSolveRequest,
    PowerThermalSolveResponse,
    PowerThermalSpatialResponse,
    PowerVia3dResponse,
    PowerVia3dRequest,
    PowerStepContactResponse,
    PowerStepContactRequest,
    PowerThermalVolumeResponse,
    PowerThermalVolumeRequest,
    PowerTriageRequest,
    PowerTriageResponse,
    PowerViastudyRequest,
    PowerZprofileRequest,
)
from eprjphys.services.board_voxel_3d_case import (
    InputValidationError,
    MemoryBudgetExceededError,
)
from eprjphys.services.power_service import (
    run_power_ac_loss,
    run_power_cross_section,
    run_power_via_3d,
    run_power_thermal_volume,
    run_power_step_contact,
    OcpNotInstalledError,
    recompute_power_multiphysics_case,
    run_power_crosstalk,
    run_power_heatmap,
    run_power_line_profile,
    run_power_margins,
    run_power_multiphysics,
    run_power_pdntarget,
    run_power_probe_point,
    run_power_resistance,
    run_power_solve,
    run_power_thermal_catalog,
    run_power_thermal_solve,
    run_power_triage,
    run_power_viastudy,
    run_power_zprofile,
)

router = DomainRouter(domain="power", default_toolset="power")


def _extract_screening_limits(req: Any) -> dict[str, float]:
    limits: dict[str, float] = {}
    for key in (
        "max_ir_drop_mv",
        "drop_pct",
        "max_trace_rise_c",
        "max_via_rise_c",
        "max_density_a_mm2",
    ):
        val = getattr(req, key, None)
        if val is not None:
            limits[key] = float(val)
    return limits


@router.tool(
    "solve",
    request_model=PowerSolveRequest,
    response_model=PowerSolveResponse,
    lane="normal",
    read_only=True,
)
def handle_power_solve(
    req: PowerSolveRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    call_ctx.report_progress_sync(0.1, 1.0, "Preparing 2.5D power integrity mesh")
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        invalidate_fresh_path=(req.board_ref is None),
    )
    call_ctx.report_progress_sync(0.3, 1.0, "Solving DC IR-drop and via utilization")
    out = run_power_solve(
        source.board_path,
        **_extract_screening_limits(req),
        net=req.net,
        intent_path=Path(req.intent_path) if req.intent_path else None,
        source_refs=req.source_refs,
        sink_refs=req.sink_refs,
        voltage_v=req.voltage_v,
        current_a=req.current_a,
        sink_currents=req.sink_currents,
        sink_weights=req.sink_weights,
        device_powers_w=req.device_powers_w,
        dx_mm=req.dx_mm,
        coupled=req.coupled,
        ambient_temp_c=req.ambient_temp_c,
        convection=req.convection,
        airflow_m_per_s=req.airflow_m_per_s,
        thermal_env=(
            req.thermal_env.model_dump(mode="json", exclude_none=True)
            if req.thermal_env is not None
            else None
        ),
        skip_return_path=req.skip_return_path,
        include_loop_gnd=req.include_loop_gnd,
        gnd_net=req.gnd_net,
        roi_zoom=req.roi_zoom,
        roi_bc_mode=req.roi_bc_mode,
        refine_3d_rois=req.refine_3d_rois,
        calibrate_vias=req.calibrate_vias,
        port_radius_mm=req.port_radius_mm,
        roi_dx_mm=req.roi_dx_mm,
        stackup_preset=req.stackup_preset,
        top_n=req.limit,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board_name") or source.board_path.name),
        metadata={
            "target_net": out.get("target_net"),
            "source_refs": out.get("source_refs", []),
            "sink_refs": out.get("sink_refs", []),
        },
    )
    call_ctx.report_progress_sync(1.0, 1.0, "Power rail solve complete")
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "heatmap",
    request_model=PowerHeatmapRequest,
    response_model=PowerHeatmapResponse,
    lane="write",
    read_only=False,
    destructive=True,
    idempotent=True,
)
def handle_power_heatmap(
    req: PowerHeatmapRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    call_ctx.report_progress_sync(0.1, 1.0, "Solving power rail for HTML heatmap report")
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )
    out = run_power_heatmap(
        source.board_path,
        req.output_html,
        net=req.net,
        intent_path=Path(req.intent_path) if req.intent_path else None,
        source_refs=req.source_refs,
        sink_refs=req.sink_refs,
        voltage_v=req.voltage_v,
        current_a=req.current_a,
        sink_currents=req.sink_currents,
        sink_weights=req.sink_weights,
        device_powers_w=req.device_powers_w,
        dx_mm=req.dx_mm,
        coupled=req.coupled,
        ambient_temp_c=req.ambient_temp_c if req.ambient_temp_c is not None else 25.0,
        skip_return_path=req.skip_return_path,
        include_loop_gnd=req.include_loop_gnd,
        gnd_net=req.gnd_net,
        roi_zoom=req.roi_zoom,
        roi_bc_mode=req.roi_bc_mode,
        refine_3d_rois=req.refine_3d_rois,
        calibrate_vias=req.calibrate_vias,
        port_radius_mm=req.port_radius_mm,
        roi_dx_mm=req.roi_dx_mm,
        stackup_preset=req.stackup_preset,
        top_n=req.limit,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board_name") or source.board_path.name),
    )
    call_ctx.report_progress_sync(1.0, 1.0, "Heatmap report written")
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "pdn_target",
    request_model=PowerPdntargetRequest,
    response_model=PowerIntegrityResponse,
    lane="normal",
    read_only=True,
)
def handle_power_pdntarget(
    req: PowerPdntargetRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )
    out = run_power_pdntarget(
        source.board_path,
        intent_path=req.intent_path,
        config=req.config.model_dump(mode="json", by_alias=True, exclude_none=True)
        if req.config
        else None,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board") or source.board_path.name),
    )
    return {**out, "board_ref": board_ref}


@router.tool(
    "pdn_impedance",
    request_model=PowerZprofileRequest,
    response_model=PowerIntegrityResponse,
    lane="normal",
    read_only=True,
)
def handle_power_zprofile(
    req: PowerZprofileRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )
    out = run_power_zprofile(
        source.board_path,
        intent_path=req.intent_path,
        config=req.config.model_dump(mode="json", by_alias=True, exclude_none=True)
        if req.config
        else None,
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=source.board_path.name,
    )
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "margins",
    request_model=PowerMarginsRequest,
    response_model=PowerIntegrityResponse,
    lane="normal",
    read_only=True,
)
def handle_power_margins(
    req: PowerMarginsRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )
    out = run_power_margins(
        source.board_path,
        intent_path=req.intent_path,
        config=req.config.model_dump(mode="json", by_alias=True, exclude_none=True)
        if req.config
        else None,
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=source.board_path.name,
    )
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "crosstalk",
    request_model=PowerCrosstalkRequest,
    response_model=PowerIntegrityResponse,
    lane="normal",
    read_only=True,
)
def handle_power_crosstalk(
    req: PowerCrosstalkRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )
    out = run_power_crosstalk(
        source.board_path,
        intent_path=req.intent_path,
        config=req.config.model_dump(mode="json", by_alias=True, exclude_none=True)
        if req.config
        else None,
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=source.board_path.name,
    )
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "scan",
    request_model=PowerTriageRequest,
    response_model=PowerTriageResponse,
    lane="normal",
    read_only=True,
)
def handle_power_triage(
    req: PowerTriageRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    call_ctx.report_progress_sync(0.1, 1.0, "Discovering candidate power rails")
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )
    call_ctx.report_progress_sync(0.3, 1.0, "Scanning and ranking power rails")
    out = run_power_triage(
        source.board_path,
        **_extract_screening_limits(req),
        intent_path=Path(req.intent_path) if req.intent_path else None,
        dx_mm=req.dx_mm,
        coupled=req.coupled,
        ambient_temp_c=req.ambient_temp_c,
        include_loop_gnd=req.include_loop_gnd,
        max_rails=req.max_rails,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board_name") or source.board_path.name),
    )
    call_ctx.report_progress_sync(1.0, 1.0, "Power rail triage complete")
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "via_study",
    request_model=PowerViastudyRequest,
    response_model=PowerFieldStudyResponse,
    lane="normal",
    read_only=True,
)
def handle_power_viastudy(
    req: PowerViastudyRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        invalidate_fresh_path=(req.board_ref is None),
    )
    out = run_power_viastudy(
        source.board_path,
        config=req.config.model_dump(mode="json", exclude_none=True) if req.config else {},
        intent_path=Path(req.intent_path) if req.intent_path else None,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=source.board_path.name,
    )
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "resistance",
    request_model=PowerResistanceRequest,
    response_model=PowerResistanceResponse,
    lane="normal",
    read_only=True,
    profiles=(STANDARD_PROFILE, PCB_PROBES_PROFILE),
)
def handle_power_resistance(
    req: PowerResistanceRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    if req.response_detail == "changes" and not (req.after_board_ref or req.after_board_path):
        raise McpToolError(
            "A single saved board has no resistance delta; omit `response_detail` for absolute "
            "readings or pass `after_board_ref` / `after_board_path`.",
            error_code="INVALID_ARGUMENT",
            recovery_hints=[
                "Pass `after_board_ref` or `after_board_path` to compare two saved revisions.",
            ],
        )

    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        indexed=True,
        supports_pcb_index=True,
    )
    after_project = resolve_after_board_project(
        runtime,
        after_board_path=req.after_board_path,
        after_board_ref=req.after_board_ref,
        after_pcb_index=req.after_pcb_index,
    )

    options: dict[str, Any] = {
        "dx_mm": req.dx_mm,
        "max_grid_cells": req.max_grid_cells,
        "temp_c": req.temp_c,
    }
    if source.pcb_index is not None:
        options["pcb_index"] = source.pcb_index
    if req.after_board_path is not None:
        options["after_board_path"] = req.after_board_path
    if req.after_pcb_index is not None:
        options["after_pcb_index"] = req.after_pcb_index
    if req.pairs is not None:
        options["pairs"] = [p.model_dump() for p in req.pairs]
    if req.current_a is not None:
        options["current_a"] = req.current_a
    if req.sources is not None:
        options["sources"] = list(req.sources)
    if req.sinks is not None:
        options["sinks"] = [s.model_dump() for s in req.sinks]
    if req.grid_origin_mm is not None:
        options["grid_origin_mm"] = list(req.grid_origin_mm)
    if req.check_dx_mm is not None:
        options["check_dx_mm"] = req.check_dx_mm
    if req.port_radius_mm is not None:
        options["port_radius_mm"] = req.port_radius_mm

    out, project = run_power_resistance(
        source.board_path,
        options,
        project=source.project,
        after_project=after_project,
        response_detail=req.response_detail,
        compact_comparisons=True,
    )
    if out.get("evaluation_kind") != "pcb_documents":
        out["board_ref"] = mint_and_cache_board_ref(
            runtime,
            source.board_path,
            pcb_index=project.pcb_index,
            board_name=project.board.name,
            board=project.board,
            fingerprint=project.handle_revision,
        )
    return out


@router.tool(
    "thermal_catalog",
    request_model=PowerThermalCatalogRequest,
    response_model=PowerThermalCatalogResponse,
    lane="normal",
    read_only=True,
)
def handle_power_thermal_catalog(
    req: PowerThermalCatalogRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )
    out = run_power_thermal_catalog(
        source.board_path,
        intent_path=Path(req.intent_path) if req.intent_path else None,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board_name") or source.board_path.name),
    )
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "thermal_solve",
    request_model=PowerThermalSolveRequest,
    response_model=PowerThermalSolveResponse,
    lane="normal",
    read_only=True,
)
def handle_power_thermal_solve(
    req: PowerThermalSolveRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    call_ctx.report_progress_sync(0.1, 1.0, "Preparing 2.5D board thermal model")
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        invalidate_fresh_path=(req.board_ref is None),
    )
    raw = req.model_dump(
        mode="json",
        exclude_none=True,
        exclude_unset=True,
        exclude={
            "board_path",
            "board_ref",
            "board_token",
            "intent_path",
            "include_fields",
            "response_detail",
        },
    )
    if any(raw.get(k) for k in ("step_path", "obj_path", "kicad_3dmodel_dirs")):
        import tempfile

        from eprjphys.orchestration.thermal_inputs import validate_thermal_3d_paths

        allowed_roots = [source.board_path.parent, Path.cwd(), Path(tempfile.gettempdir())]
        if getattr(runtime, "workspace_root", None):
            allowed_roots.insert(0, Path(runtime.workspace_root))
        try:
            raw = validate_thermal_3d_paths(
                raw,
                allowed_roots=allowed_roots,
                base_dir=source.board_path.parent,
            )
        except ValueError as exc:
            raise McpToolError(str(exc), error_code="INVALID_PATH") from exc
    call_ctx.report_progress_sync(
        0.3,
        1.0,
        "Solving transient board thermal trajectories and checking energy balance"
        if req.mode == "transient"
        else "Solving board temperatures and checking heat balance",
    )
    out = run_power_thermal_solve(
        source.board_path,
        raw,
        intent_path=Path(req.intent_path) if req.intent_path else None,
        include_fields=req.include_fields,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board_name") or source.board_path.name),
    )
    call_ctx.report_progress_sync(1.0, 1.0, "Thermal solve complete")
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "ac_loss",
    request_model=PowerAcLossRequest,
    response_model=PowerAcLossResponse,
    lane="normal",
    read_only=True,
)
def handle_power_ac_loss(
    req: PowerAcLossRequest,
) -> dict[str, Any]:
    try:
        return run_power_ac_loss(
            width_mm=req.width_mm,
            thickness_mm=req.thickness_mm,
            gap_mm=req.gap_mm,
            partner_width_mm=req.partner_width_mm,
            partner_thickness_mm=req.partner_thickness_mm,
            partner_z_mm=req.partner_z_mm,
            undercut_mm=req.undercut_mm,
            current_a=req.current_a,
            current_polarity=req.current_polarity,
            conductors=(
                [c.model_dump(mode="json") for c in req.conductors]
                if req.conductors is not None
                else None
            ),
            frequencies_hz=req.frequencies_hz,
            temp_c=req.temp_c,
            roughness=req.roughness,
            roughness_model=req.roughness_model,
            rq_um=req.rq_um,
            boundary_mode=req.boundary_mode,
            element_order=req.element_order,
            min_skin_layers=req.min_skin_layers,
            include_fields=req.include_fields,
            surface="mcp",
        )
    except ImportError as exc:
        raise McpToolError(
            str(exc),
            error_code="MISSING_OPTIONAL_DEPENDENCY",
            recovery_hints=["Install the optional FEM extra with: pip install 'eprjphys[fem]'."],
        ) from exc


@router.tool(
    "probe_point",
    request_model=PowerProbePointRequest,
    response_model=PowerThermalSpatialResponse,
    lane="normal",
    read_only=True,
)
def handle_power_probe_point(
    req: PowerProbePointRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )
    out = run_power_probe_point(
        source.board_path,
        x_mm=req.x_mm,
        y_mm=req.y_mm,
        z_mm=req.z_mm,
        time_s=req.time_s,
        snapshot_index=req.snapshot_index,
        volume_key=req.volume_key,
        intent_path=Path(req.intent_path) if req.intent_path else None,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board_name") or source.board_path.name),
    )
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "line_profile",
    request_model=PowerLineProfileRequest,
    response_model=PowerThermalSpatialResponse,
    lane="normal",
    read_only=True,
)
def handle_power_line_profile(
    req: PowerLineProfileRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )
    out = run_power_line_profile(
        source.board_path,
        x0_mm=req.x0_mm,
        y0_mm=req.y0_mm,
        x1_mm=req.x1_mm,
        y1_mm=req.y1_mm,
        layer=req.layer,
        n_samples=req.n_samples,
        z_mm=req.z_mm,
        time_s=req.time_s,
        snapshot_index=req.snapshot_index,
        volume_key=req.volume_key,
        intent_path=Path(req.intent_path) if req.intent_path else None,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board_name") or source.board_path.name),
    )
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "cross_section",
    request_model=PowerCrossSectionRequest,
    response_model=PowerThermalSpatialResponse,
    lane="normal",
    read_only=True,
)
def handle_power_cross_section(
    req: PowerCrossSectionRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )
    out = run_power_cross_section(
        source.board_path,
        x0_mm=req.x0_mm,
        y0_mm=req.y0_mm,
        x1_mm=req.x1_mm,
        y1_mm=req.y1_mm,
        n_samples=req.n_samples,
        z_mm=req.z_mm,
        time_s=req.time_s,
        snapshot_index=req.snapshot_index,
        volume_key=req.volume_key,
        intent_path=Path(req.intent_path) if req.intent_path else None,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board_name") or source.board_path.name),
    )
    return {"ok": True, **out, "board_ref": board_ref}


__all__ = ["router"]


@router.tool(
    "via_3d",
    request_model=PowerVia3dRequest,
    response_model=PowerVia3dResponse,
    lane="normal",
    read_only=True,
)
def handle_power_via_3d(
    req: PowerVia3dRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )
    out = run_power_via_3d(
        source.board_path,
        via_index=req.via_index,
        net=req.net,
        assumed_plating_um=req.assumed_plating_um,
        assumed_barrel_s_m=req.assumed_barrel_s_m,
        assume_nominal_copper=req.assume_nominal_copper,
        current_a=req.current_a,
        levels=tuple(req.levels),
        unconnected_inner_pads=req.unconnected_inner_pads,
        coupled_thermal=req.coupled_thermal,
        ambient_temp_c=req.ambient_temp_c,
        h_conv_w_per_m2k=req.h_conv_w_per_m2k,
        fields=req.fields,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board_name") or source.board_path.name),
    )
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "thermal_volume",
    request_model=PowerThermalVolumeRequest,
    response_model=PowerThermalVolumeResponse,
    lane="normal",
    read_only=True,
)
def handle_power_thermal_volume(
    req: PowerThermalVolumeRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )
    out = run_power_thermal_volume(
        source.board_path,
        refdes=req.refdes,
        pins=req.pins,
        bounds_mm=req.bounds_mm,
        side_mm=req.side_mm,
        power_w=req.power_w,
        ambient_c=req.ambient_c,
        lateral_bc=req.lateral_bc,
        emissivity=req.emissivity,
        include_radiation=req.include_radiation,
        include_vias=req.include_vias,
        assume_nominal_materials=req.assume_nominal_materials,
        levels=tuple(req.levels),
        fields=req.fields,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board_name") or source.board_path.name),
    )
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "step_contact",
    request_model=PowerStepContactRequest,
    response_model=PowerStepContactResponse,
    lane="normal",
    read_only=True,
)
def handle_power_step_contact(
    req: PowerStepContactRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )
    solid_pins = (
        [(int(k), str(v)) for k, v in req.solid_pins.items()]
        if req.solid_pins is not None
        else None
    )
    try:
        out = run_power_step_contact(
            source.board_path,
            refdes=req.refdes,
            step_path=req.step_path,
            pins=req.pins,
            solid_pins=solid_pins,
            bond_material=req.bond_material,
            bond_thickness_um=req.bond_thickness_um,
            bond_k_w_mk=req.bond_k_w_mk,
            void_fraction=req.void_fraction,
            power_w=req.power_w,
            allow_partial_pins=req.allow_partial_pins,
            allow_curved_edges=req.allow_curved_edges,
            surface="mcp",
        )
    except OcpNotInstalledError as exc:
        raise McpToolError(
            str(exc),
            error_code="OCP_NOT_INSTALLED",
            recovery_hints=["Install optional OCP: pip install cadquery-ocp-novtk"],
        ) from exc
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board_name") or source.board_path.name),
    )
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "multiphysics",
    request_model=PowerMultiphysicsRequest,
    response_model=PowerMultiphysicsResponse,
    lane="normal",
    read_only=True,
)
def handle_power_multiphysics(
    req: PowerMultiphysicsRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    call_ctx.report_progress_sync(0.1, 1.0, "Preparing 3D voxel multiphysics case")
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )

    def _parse_json_field(raw: str | None, field_name: str) -> Any:
        if raw is None or not raw.strip():
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise McpToolError(
                f"Invalid JSON in `{field_name}`: {exc}",
                error_code="INVALID_ARGUMENT",
            ) from exc

    from eprjphys.solvers.worker_runner import current_cancel

    cancel_token = (
        current_cancel.set(call_ctx.cancel_event)
        if getattr(call_ctx, "cancel_event", None) is not None
        else None
    )
    try:
        try:
            if req.case_json and req.case_json.strip():
                raw_case = req.case_json.strip()
                case_src: Any = (
                    _parse_json_field(raw_case, "case_json")
                    if raw_case.startswith("{")
                    else Path(raw_case)
                )
                out = recompute_power_multiphysics_case(
                    source.board_path,
                    case_src,
                    surface="mcp",
                )
            else:
                heat_sources = _parse_json_field(req.heat_sources_json, "heat_sources_json")
                ports = _parse_json_field(req.ports_json, "ports_json")
                call_ctx.report_progress_sync(0.4, 1.0, "Solving 3D voxel multiphysics FVM")
                out = run_power_multiphysics(
                    source.board_path,
                    workflow=req.workflow,
                    component_powers_w=req.component_powers_w,
                    heat_sources=heat_sources,
                    demo_synthetic=req.demo_synthetic,
                    current_a=req.current_a,
                    ports=ports,
                    port_mode="auto_exploratory" if req.allow_auto_ports else "explicit",
                    allow_auto_ports=req.allow_auto_ports,
                    t_amb_c=req.t_amb_c,
                    t_init_c=req.t_init_c,
                    h_top_w_m2k=req.h_top_w_m2k,
                    h_bot_w_m2k=req.h_bot_w_m2k,
                    waveform=req.waveform,
                    t_end_s=req.t_end_s,
                    n_steps=req.n_steps,
                    time_scheme=req.time_scheme,
                    nx=req.nx,
                    ny=req.ny,
                    memory_budget_mb=req.memory_budget_mb,
                    low_precision_opt_in=req.low_precision_opt_in,
                    surface="mcp",
                )
        except InputValidationError as exc:
            raise McpToolError(
                str(exc),
                error_code=exc.error_code,
            ) from exc
        except MemoryBudgetExceededError as exc:
            raise McpToolError(
                str(exc),
                error_code="MEMORY_BUDGET_EXCEEDED",
            ) from exc
        except ValueError as exc:
            raise McpToolError(
                str(exc),
                error_code="INVALID_ARGUMENT",
            ) from exc
    finally:
        if cancel_token is not None:
            current_cancel.reset(cancel_token)

    if out.get("run_state") == "cancelled" or out.get("error_code") == "CANCELLED":
        return {**out, "board_ref": None}

    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board") or source.board_path.name),
    )
    call_ctx.report_progress_sync(1.0, 1.0, "3D voxel multiphysics complete")
    return {**out, "board_ref": board_ref}


__all__ = ["router"]
