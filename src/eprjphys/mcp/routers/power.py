"""Declarative MCP v2 `DomainRouter` for the `power` domain (9 canonical tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from pathlib import Path
from typing import Any

from eprjphys.mcp.context import PCB_PROBES_PROFILE, STANDARD_PROFILE, McpRuntimeContext
from eprjphys.mcp.middleware import McpToolError, ToolCallContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.routers.board import (
    enforce_pcb_probes_profile_guards,
    mint_and_cache_board_ref,
    resolve_after_board_project,
    resolve_request_board_source,
)
from eprjphys.mcp.schemas.power import (
    PowerFieldStudyResponse,
    PowerHeatmapRequest,
    PowerHeatmapResponse,
    PowerIntegrityRequest,
    PowerIntegrityResponse,
    PowerPdntargetRequest,
    PowerResistanceRequest,
    PowerResistanceResponse,
    PowerSolveRequest,
    PowerSolveResponse,
    PowerTriageRequest,
    PowerTriageResponse,
    PowerViastudyRequest,
)
from eprjphys.services.power_service import (
    run_power_crosstalk,
    run_power_heatmap,
    run_power_margins,
    run_power_pdntarget,
    run_power_resistance,
    run_power_solve,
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
    description=(
        "Solve 2.5D DC IR drop, via current sharing, coupled electro-thermal heating, and "
        "return-path risks on a power rail."
    ),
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
        pcb_index=req.pcb_index,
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
        skip_return_path=req.skip_return_path,
        include_loop_gnd=req.include_loop_gnd,
        gnd_net=req.gnd_net,
        roi_zoom=req.roi_zoom,
        roi_bc_mode=req.roi_bc_mode,
        calibrate_vias=req.calibrate_vias,
        port_radius_mm=req.port_radius_mm,
        roi_dx_mm=req.roi_dx_mm,
        stackup_preset=req.stackup_preset,
        top_n=req.top_n,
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
    description=(
        "Render an offline interactive HTML IR-drop & thermal heatmap report and return KPIs."
    ),
    request_model=PowerHeatmapRequest,
    response_model=PowerHeatmapResponse,
    lane="normal",
    read_only=False,
    destructive=False,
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
        pcb_index=req.pcb_index,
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
        calibrate_vias=req.calibrate_vias,
        port_radius_mm=req.port_radius_mm,
        roi_dx_mm=req.roi_dx_mm,
        stackup_preset=req.stackup_preset,
        top_n=req.top_n,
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
    "pdntarget",
    description=(
        "Compare each load's frequency-domain PDN impedance against its target impedance mask."
    ),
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
        pcb_index=req.pcb_index,
    )
    out = run_power_pdntarget(
        source.board_path,
        intent_path=req.intent_path,
        nets=req.nets,
        config=req.config,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board") or source.board_path.name),
    )
    return {**out, "board_ref": board_ref}


@router.tool(
    "zprofile",
    description="Sweep differential PDN impedance Z(f) and transient load-step voltage droop.",
    request_model=PowerIntegrityRequest,
    response_model=PowerIntegrityResponse,
    lane="normal",
    read_only=True,
)
def handle_power_zprofile(
    req: PowerIntegrityRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
    )
    out = run_power_zprofile(
        source.board_path,
        intent_path=req.intent_path,
        config=req.config,
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=source.board_path.name,
    )
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "margins",
    description="Check two-sided DC + AC ripple voltage tolerance budgets across power rails.",
    request_model=PowerIntegrityRequest,
    response_model=PowerIntegrityResponse,
    lane="normal",
    read_only=True,
)
def handle_power_margins(
    req: PowerIntegrityRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
    )
    out = run_power_margins(
        source.board_path,
        intent_path=req.intent_path,
        config=req.config,
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=source.board_path.name,
    )
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "crosstalk",
    description="Analyze switching power-converter noise coupling into sensitive signal receivers.",
    request_model=PowerIntegrityRequest,
    response_model=PowerIntegrityResponse,
    lane="normal",
    read_only=True,
)
def handle_power_crosstalk(
    req: PowerIntegrityRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
    )
    out = run_power_crosstalk(
        source.board_path,
        intent_path=req.intent_path,
        config=req.config,
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=source.board_path.name,
    )
    return {"ok": True, **out, "board_ref": board_ref}


@router.tool(
    "triage",
    description=(
        "Scan all candidate power rails on a board and rank them worst-first by IR-drop "
        "violation, temperature rise, and via utilization."
    ),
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
        pcb_index=req.pcb_index,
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
    "viastudy",
    description=(
        "Compare DC drop, Joule loss, and via current sharing after virtual via, trace-width, or "
        "copper-cell edits, or rank joint synthesis trials."
    ),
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
        pcb_index=req.pcb_index,
        invalidate_fresh_path=(req.board_ref is None),
    )
    out = run_power_viastudy(
        source.board_path,
        config=req.config or {},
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
    description=(
        "Solve fixed-pad DC copper resistance and voltage drop on saved PCB copper for explicit "
        "REF.PIN pairs or simultaneous sources and sinks."
    ),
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
    enforce_pcb_probes_profile_guards(
        runtime,
        target_client_id=req.target_client_id,
        target_document_uuid=req.target_document_uuid,
    )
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


__all__ = ["router"]
