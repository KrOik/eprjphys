"""Declarative MCP v2 `DomainRouter` for `remedy`.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import ToolCallContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.routers.board import resolve_request_board_source
from eprjphys.mcp.schemas.remedy import (
    RemedyAnchorsRequest,
    RemedyAnchorsResponse,
    RemedyApplyProposalRequest,
    RemedyApplyProposalResponse,
    RemedyApplyStitchRequest,
    RemedyApplyStitchResponse,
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
    resolve_selected_patch_ref,
    run_remedy_anchors,
    run_remedy_meander,
    run_remedy_outcome,
    run_remedy_propose,
    run_remedy_stitch,
    run_remedy_whatif,
)

router = DomainRouter(domain="patch", default_toolset="patch")


def _write_source(
    req: RemedyApplyProposalRequest | RemedyApplyStitchRequest, runtime: McpRuntimeContext
) -> dict[str, Any]:
    """Validate the snapshot and pin the path for native writers that take no PCB ordinal."""
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        indexed=True,
    )
    if source.project is None or len(source.project.documents) > 1:
        raise ValueError(
            "Native writers cannot select a PCB by index. Export the selected PCB as a "
            "standalone .epcb2 or supply a single-PCB project."
        )
    return dict(board_path=str(source.board_path), board_ref=None, board_token=None, pcb_index=None)


@router.tool(
    "propose",
    title="Propose DRC-Gated Copper & Via Patches",
    request_model=RemedyProposeRequest,
    response_model=RemedyProposeResponse,
    read_only=True,
)
def handle_remedy_propose(
    req: RemedyProposeRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    return _proposal(req, runtime, call_ctx, dry_run=True, patch_ref=req.patch_ref)


@router.tool(
    "apply_proposal",
    title="Apply DRC-Gated Copper & Via Patches",
    request_model=RemedyApplyProposalRequest,
    response_model=RemedyApplyProposalResponse,
    toolset="patch_write",
    lane="write",
    read_only=False,
    destructive=True,
)
def handle_apply_proposal(
    req: RemedyApplyProposalRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    if req.dry_run is not False:
        raise ValueError("Explicit dry_run=false required to apply a proposal.")
    effective_req = req
    clean_patch_ref = (
        req.patch_ref.strip() if isinstance(req.patch_ref, str) and req.patch_ref.strip() else None
    )
    if clean_patch_ref is not None:
        (
            _,
            inferred_board_path,
            inferred_board_ref,
            inferred_pcb_index,
            inferred_net,
        ) = resolve_selected_patch_ref(
            runtime,
            clean_patch_ref,
            board_path=req.board_path,
            board_ref=req.board_ref,
            board_token=req.board_token,
            pcb_index=req.pcb_index,
            net=req.net,
        )
        effective_req = req.model_copy(
            update={
                "board_path": str(inferred_board_path) if inferred_board_path is not None else None,
                "board_ref": inferred_board_ref,
                "pcb_index": inferred_pcb_index,
                "net": inferred_net,
            }
        )
    pinned = effective_req.model_copy(update=_write_source(effective_req, runtime))
    return _proposal(pinned, runtime, call_ctx, dry_run=False, patch_ref=clean_patch_ref)


def _proposal(
    req: RemedyProposeRequest | RemedyApplyProposalRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
    *,
    dry_run: bool,
    patch_ref: str | None,
) -> dict[str, Any]:
    return run_remedy_propose(
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        patch_ref=patch_ref,
        dry_run=dry_run,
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
        top_n=req.limit,
        runtime=runtime,
        call_ctx=call_ctx,
    )


@router.tool(
    "stitch",
    title="Plan Four-Step Return & Pour Stitching",
    request_model=RemedyStitchRequest,
    response_model=RemedyStitchResponse,
    read_only=True,
)
def handle_remedy_stitch(
    req: RemedyStitchRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return _stitch(req, runtime, apply=False)


@router.tool(
    "apply_stitch",
    title="Apply Fanout & Stitching Vias",
    request_model=RemedyApplyStitchRequest,
    response_model=RemedyApplyStitchResponse,
    toolset="patch_write",
    lane="write",
    read_only=False,
    destructive=True,
)
def handle_apply_stitch(
    req: RemedyApplyStitchRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    if req.apply is not True:
        raise ValueError("Explicit apply=true required to apply stitching.")
    pinned = req.model_copy(update=_write_source(req, runtime))
    return _stitch(pinned, runtime, apply=True)


def _stitch(
    req: RemedyStitchRequest | RemedyApplyStitchRequest,
    runtime: McpRuntimeContext,
    *,
    apply: bool,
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
        apply=apply,
        intent_path=req.intent_path,
        runtime=runtime,
    )


@router.tool(
    "preview",
    title="Virtual Patch What-If Preview",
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
    payload = req.model_dump(mode="json", exclude_none=True, by_alias=True)
    return run_remedy_whatif(
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        patch_refs=req.patch_refs,
        candidate_patches=payload.get("candidate_patches"),
        candidate_vias=payload.get("candidate_vias"),
        catalog=payload.get("catalog"),
        include_pdn_preview=req.include_pdn_preview,
        pdn=payload.get("pdn"),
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
        top_n=req.limit,
        runtime=runtime,
        call_ctx=call_ctx,
    )


@router.tool(
    "compare",
    title="Before/After Remedy Outcome Comparison",
    request_model=RemedyOutcomeRequest,
    response_model=RemedyOutcomeResponse,
    lane="write",
    read_only=False,
    destructive=False,
)
def handle_remedy_outcome(
    req: RemedyOutcomeRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    payload = req.model_dump(mode="json", exclude_none=True, by_alias=True)
    return run_remedy_outcome(
        before_board_path=req.before_board_path,
        before_board_ref=req.before_board_ref,
        after_board_path=req.after_board_path,
        after_board_ref=req.after_board_ref,
        expected_whatif_ref=req.expected_whatif_ref,
        expected_delta=payload.get("expected_delta"),
        output_html=req.output_html,
        applied_patches=payload.get("applied_patches"),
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
        top_n=req.limit,
        runtime=runtime,
    )


@router.tool(
    "plan_length_match",
    title="Plan Length-Matching Meander Trombones",
    request_model=RemedyMeanderRequest,
    response_model=RemedyMeanderResponse,
    requires_live_eda=True,
    offline_if_present=("board_path", "board_ref", "board_token"),
    lane="normal",
    read_only=True,
)
def handle_remedy_meander(
    req: RemedyMeanderRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_remedy_meander(req.model_dump(mode="json", exclude_none=True), runtime=runtime)


@router.tool(
    "plan_route",
    title="Plan Controlled Routes for Panel or Gateway",
    request_model=RemedyAnchorsRequest,
    response_model=RemedyAnchorsResponse,
    requires_live_eda=True,
    offline_if_present=("board_path", "board_ref", "board_token"),
    lane="write",
    read_only=False,
    destructive=False,
)
def handle_remedy_anchors(
    req: RemedyAnchorsRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_remedy_anchors(
        req.model_dump(mode="json", exclude_none=True, exclude_unset=True), runtime=runtime
    )


__all__ = ["router"]
