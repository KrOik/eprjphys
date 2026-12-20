"""Declarative MCP v2 `DomainRouter` for the `signal` domain (10 canonical tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from pathlib import Path
from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import ToolCallContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.routers.board import mint_and_cache_board_ref, resolve_request_board_source
from eprjphys.mcp.schemas.signal import (
    SignalCoverageRequest,
    SignalCoverageResponse,
    SignalFieldStudyResponse,
    SignalGndnoiseRequest,
    SignalGndnoiseResponse,
    SignalImpedanceRequest,
    SignalImpedanceResponse,
    SignalLoopstudyRequest,
    SignalStudyRequest,
    SignalStudyResponse,
)
from eprjphys.services.signal_service import (
    run_signal_coverage,
    run_signal_exposure,
    run_signal_fabband,
    run_signal_gndnoise,
    run_signal_impedance,
    run_signal_loopstudy,
    run_signal_netlist,
    run_signal_tradeoff,
    run_signal_waveform,
    run_signal_xtalk,
)

router = DomainRouter(domain="signal", default_toolset="signal")


@router.tool(
    "coverage",
    description="Compute geodesic return-path and ground-pour stitching coverage across a PCB.",
    request_model=SignalCoverageRequest,
    response_model=SignalCoverageResponse,
    lane="normal",
    read_only=True,
)
def handle_signal_coverage(
    req: SignalCoverageRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
    )
    out = run_signal_coverage(
        source.board_path,
        scope=req.scope,
        nets=req.nets,
        ground_nets=req.ground_nets,
        pixel_mm=req.pixel_mm,
        target_distance_mm=req.target_distance_mm,
        ground_mm=req.ground_mm,
        power_mm=req.power_mm,
        f_max_mhz=req.f_max_mhz,
        rise_time_ns=req.rise_time_ns,
        include_fields=req.include_fields,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board") or source.board_path.name),
    )
    return {**out, "board_ref": board_ref}


@router.tool(
    "fabband",
    description="Compare PCB fabrication impedance tolerances and cross-section 2D fields.",
    request_model=SignalStudyRequest,
    response_model=SignalStudyResponse,
    lane="normal",
    read_only=True,
)
def handle_signal_fabband(
    req: SignalStudyRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
    )
    out = run_signal_fabband(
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
    "waveform",
    description=(
        "Analyze routed high-speed channels, synthetic TDR impedance profiles, and PRBS7 eyes."
    ),
    request_model=SignalStudyRequest,
    response_model=SignalStudyResponse,
    lane="normal",
    read_only=True,
)
def handle_signal_waveform(
    req: SignalStudyRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
    )
    out = run_signal_waveform(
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
    "xtalk",
    description="Scan edge-coupled and broadside NEXT/FEXT crosstalk across routed PCB nets.",
    request_model=SignalStudyRequest,
    response_model=SignalStudyResponse,
    lane="normal",
    read_only=True,
)
def handle_signal_xtalk(
    req: SignalStudyRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
    )
    out = run_signal_xtalk(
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
    "exposure",
    description=(
        "Rank EMI and switching-noise interference exposure around clock and aggressor nets."
    ),
    request_model=SignalStudyRequest,
    response_model=SignalStudyResponse,
    lane="normal",
    read_only=True,
)
def handle_signal_exposure(
    req: SignalStudyRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
    )
    out = run_signal_exposure(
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
    "tradeoff",
    description=(
        "Batch-compare candidate differential trace width/gap cross-sections (read-only preview)."
    ),
    request_model=SignalStudyRequest,
    response_model=SignalStudyResponse,
    lane="normal",
    read_only=True,
)
def handle_signal_tradeoff(
    req: SignalStudyRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
    )
    out = run_signal_tradeoff(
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
    "netlist",
    description="Export Touchstone S-parameters and passive SPICE netlists as a ZIP archive.",
    request_model=SignalStudyRequest,
    response_model=SignalStudyResponse,
    lane="normal",
    read_only=True,
)
def handle_signal_netlist(
    req: SignalStudyRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
    )
    out = run_signal_netlist(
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
    "impedance",
    description=(
        "Run quasi-static single-ended (Z0), impedance-step, and differential-pair (Zdiff / skew) "
        "screening across a PCB, or run the standalone JLCPCB impedance calculator."
    ),
    request_model=SignalImpedanceRequest,
    response_model=SignalImpedanceResponse,
    lane="normal",
    read_only=True,
)
def handle_signal_impedance(
    req: SignalImpedanceRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    if req.calc_width_mm is not None or req.solve_width:
        call_ctx.report_progress_sync(0.2, 1.0, "Running standalone JLCPCB impedance calculator")
        calc_out = run_signal_impedance(
            None,
            se_target_ohm=req.se_target_ohm,
            stackup_preset=req.stackup_preset,
            include_soldermask=req.include_soldermask,
            calc_width_mm=req.calc_width_mm,
            solve_width=req.solve_width,
            differential=req.differential,
            spacing_mm=req.spacing_mm,
            coplanar_gap_mm=req.coplanar_gap_mm,
            signal_layer=req.signal_layer,
            topology=req.topology,
        )
        call_ctx.report_progress_sync(1.0, 1.0, "Impedance calculation complete")
        return calc_out

    call_ctx.report_progress_sync(0.1, 1.0, "Loading PCB stackup and trace segments")
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
    )
    call_ctx.report_progress_sync(0.4, 1.0, "Scanning Z0, Zdiff, and differential skew")
    out = run_signal_impedance(
        source.board_path,
        nets=req.nets,
        default_er=req.default_er,
        se_target_ohm=req.se_target_ohm,
        tolerance_pct=req.tolerance_pct,
        max_skew_ps=req.max_skew_ps,
        top_n=req.top_n,
        stackup_preset=req.stackup_preset,
        auto_detect_stackup=req.auto_detect_stackup,
        include_soldermask=req.include_soldermask,
        detect_cpwg=req.detect_cpwg,
        solver=req.solver,
        include_fab_band=req.include_fab_band,
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board_name") or out.get("board") or source.board_path.name),
    )
    call_ctx.report_progress_sync(1.0, 1.0, "Board impedance scan complete")
    return {**out, "board_ref": board_ref}


@router.tool(
    "loopstudy",
    description=(
        "Compare ground return-loop and transfer impedance after virtual via/copper edits or run "
        "joint DC/AC/PDN synthesis trials."
    ),
    request_model=SignalLoopstudyRequest,
    response_model=SignalFieldStudyResponse,
    lane="normal",
    read_only=True,
)
def handle_signal_loopstudy(
    req: SignalLoopstudyRequest,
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
    out = run_signal_loopstudy(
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
    "gndnoise",
    description=(
        "Run 2.5D copper GND return-current, plane-resonance (DC~300 MHz), automatic "
        "aggressor/victim identification, and multi-curve noise coupling scan."
    ),
    request_model=SignalGndnoiseRequest,
    response_model=SignalGndnoiseResponse,
    lane="normal",
    read_only=True,
)
def handle_signal_gndnoise(
    req: SignalGndnoiseRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    call_ctx.report_progress_sync(0.1, 1.0, "Preparing 2.5D GND plane return-noise setup")
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
    )
    scan_cfg: dict[str, Any] = {
        "f_min_hz": req.f_min_hz,
        "f_max_hz": req.f_max_hz,
        "n_points": req.n_points,
        "dx_mm": req.dx_mm,
        "ambient_temp_c": req.ambient_temp_c,
        "include_skin_effect": req.include_skin_effect,
        "include_inductance": req.include_inductance,
        "include_plane_capacitance": req.include_plane_capacitance,
        "include_decaps": req.include_decaps,
        "include_trace_mutual": req.include_trace_mutual,
    }
    if req.gnd_net is not None:
        scan_cfg["gnd_net"] = req.gnd_net
    if req.max_ac_cells is not None:
        scan_cfg["max_ac_cells"] = req.max_ac_cells
    if req.sweep_solver is not None:
        scan_cfg["sweep_solver"] = req.sweep_solver
    if req.max_refinement_points is not None:
        scan_cfg["max_refinement_points"] = req.max_refinement_points
    if req.aggressors is not None:
        scan_cfg["aggressors"] = req.aggressors
    if req.victims is not None:
        scan_cfg["victims"] = req.victims

    call_ctx.report_progress_sync(
        0.3,
        1.0,
        "Identifying GND ports" if req.identify_only else "Sweeping 2.5D GND plane impedance",
    )
    out = run_signal_gndnoise(
        source.board_path,
        identify_only=req.identify_only,
        intent_path=Path(req.intent_path) if req.intent_path else None,
        surface="mcp",
        config=scan_cfg,
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board_name") or source.board_path.name),
    )
    call_ctx.report_progress_sync(1.0, 1.0, "GND noise analysis complete")
    return {"ok": True, **out, "board_ref": board_ref}


__all__ = ["router"]
