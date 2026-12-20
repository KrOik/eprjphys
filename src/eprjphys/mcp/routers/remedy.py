"""Declarative MCP v2 `DomainRouter` for `remedy` (6 canonical `eprjphys_remedy_*` tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import ToolCallContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.remedy import (
    RemedyAnchorsRequest,
    RemedyAnchorsResponse,
    RemedyMeanderRequest,
    RemedyMeanderResponse,
    RemedyOutcomeRequest,
    RemedyOutcomeResponse,
    RemedyProposeRequest,
    RemedyProposeResponse,
    RemedyStitchRequest,
    RemedyStitchResponse,
    RemedyWhatifRequest,
    RemedyWhatifResponse,
)
from eprjphys.services.remedy_service import (
    run_remedy_anchors,
    run_remedy_meander,
    run_remedy_outcome,
    run_remedy_propose,
    run_remedy_stitch,
    run_remedy_whatif,
)

router = DomainRouter(domain="remedy", default_toolset="remedy")


@router.tool(
    "propose",
    title="Propose DRC-Gated Copper & Via Patches",
    description=(
        "Propose copper/via edits with rationale and snapshot-bound `patch_refs`. Keep "
        "`dry_run=true` for recommendations and preview refs with `eprjphys_remedy_whatif`."
    ),
    request_model=RemedyProposeRequest,
    response_model=RemedyProposeResponse,
    lane="write",
    read_only=False,
    destructive=False,
)
def handle_remedy_propose(
    req: RemedyProposeRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    return run_remedy_propose(
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        patch_ref=req.patch_ref,
        dry_run=req.dry_run,
        stackup_preset=req.stackup_preset,
        net=req.net,
        intent_path=req.intent_path,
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
        top_n=req.top_n,
        runtime=runtime,
        call_ctx=call_ctx,
    )


@router.tool(
    "stitch",
    title="Plan Four-Step Return & Pour Stitching",
    description="Plan four-step pad fanout and DRC-gated power/return/ground stitching vias.",
    request_model=RemedyStitchRequest,
    response_model=RemedyStitchResponse,
    lane="write",
    read_only=False,
    destructive=False,
)
def handle_remedy_stitch(
    req: RemedyStitchRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_remedy_stitch(
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        scope=req.scope,
        nets=req.nets,
        ground_nets=req.ground_nets,
        pixel_mm=req.pixel_mm,
        target_distance_mm=req.target_distance_mm,
        ground_mm=req.ground_mm,
        power_mm=req.power_mm,
        f_max_mhz=req.f_max_mhz,
        rise_time_ns=req.rise_time_ns,
        steps=list(req.steps) if req.steps is not None else None,
        with_physics=req.with_physics,
        apply=req.apply,
        intent_path=req.intent_path,
        runtime=runtime,
    )


@router.tool(
    "whatif",
    title="Virtual Patch What-If Preview",
    description=(
        "Re-solve a virtual in-memory board with `patch_refs`, inline `patches`, "
        "`candidate_patches`, or `candidate_vias`, and persist `whatif_artifact_id` / "
        "`resource_uri` for `eprjphys_remedy_outcome`."
    ),
    request_model=RemedyWhatifRequest,
    response_model=RemedyWhatifResponse,
    lane="normal",
    read_only=True,
)
def handle_remedy_whatif(
    req: RemedyWhatifRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    return run_remedy_whatif(
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        patch_refs=req.patch_refs,
        patches=req.patches,
        candidate_patches=req.candidate_patches,
        candidate_vias=req.candidate_vias,
        catalog=req.catalog,
        include_pdn_preview=req.include_pdn_preview,
        pdn=req.pdn,
        stackup_preset=req.stackup_preset,
        net=req.net,
        intent_path=req.intent_path,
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
        top_n=req.top_n,
        runtime=runtime,
        call_ctx=call_ctx,
    )


@router.tool(
    "outcome",
    title="Before/After Remedy Outcome Comparison",
    description=(
        "Re-solve before/after saved PCB revisions and verify actual improvement against a prior "
        "`expected_whatif_ref` artifact or `expected_delta`."
    ),
    request_model=RemedyOutcomeRequest,
    response_model=RemedyOutcomeResponse,
    lane="normal",
    read_only=True,
)
def handle_remedy_outcome(
    req: RemedyOutcomeRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_remedy_outcome(
        before_board_path=req.before_board_path,
        before_board_ref=req.before_board_ref,
        board_ref=req.board_ref,
        after_board_path=req.after_board_path,
        after_board_ref=req.after_board_ref,
        expected_whatif_ref=req.expected_whatif_ref,
        expected_delta=req.expected_delta,
        output_html=req.output_html,
        applied_patches=req.applied_patches,
        stackup_preset=req.stackup_preset,
        net=req.net,
        intent_path=req.intent_path,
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
        top_n=req.top_n,
        runtime=runtime,
    )


@router.tool(
    "meander",
    title="Plan Length-Matching Meander Trombones",
    description=(
        "Plan residual length matching on existing tracks before workbench_equalize. "
        "Use arc style for differential pairs."
    ),
    request_model=RemedyMeanderRequest,
    response_model=RemedyMeanderResponse,
    lane="normal",
    read_only=True,
)
def handle_remedy_meander(
    req: RemedyMeanderRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_remedy_meander(req.model_dump(exclude_none=True), runtime=runtime)


@router.tool(
    "anchors",
    title="Plan Controlled Routes for Panel or Gateway",
    description=(
        "Plan differential routes and interval meanders in one bounded search. Specify endpoints "
        "and target impedance, omit unfixed width/gap. Do not sweep parameters externally. "
        "Use REF.P,REF.N for explicit pins. On blocked inspect search.stop_reason and "
        "search.recommendations. Choose one authorized writer. For Gateway-only use "
        "writer=gateway and forward ready_for_gateway execution.actions exactly once to eda_pcb. "
        "Otherwise use ready_for_panel patch_refs with orchestrate. Never mix or auto-fallback."
    ),
    request_model=RemedyAnchorsRequest,
    response_model=RemedyAnchorsResponse,
    lane="normal",
    read_only=True,
)
def handle_remedy_anchors(
    req: RemedyAnchorsRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_remedy_anchors(
        req.model_dump(exclude_none=True, exclude_unset=True), runtime=runtime
    )


__all__ = ["router"]
