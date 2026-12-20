"""Declarative MCP v2 `DomainRouter` for `gate` (9 canonical `eprjphys_gate_*` tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import ToolCallContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.gate import (
    GateAssertionsRequest,
    GateAssertionsResponse,
    GateCollisionRequest,
    GateCollisionResponse,
    GateDfmRequest,
    GateDfmResponse,
    GateElectricalRequest,
    GateElectricalResponse,
    GateFindingsRequest,
    GateFindingsResponse,
    GatePadcheckRequest,
    GatePadcheckResponse,
    GateRegressionRequest,
    GateRegressionResponse,
    GateScorecardRequest,
    GateScorecardResponse,
    GateVerdictRequest,
    GateVerdictResponse,
)
from eprjphys.services.gate_service import (
    run_gate_assertions,
    run_gate_collision,
    run_gate_dfm,
    run_gate_electrical,
    run_gate_findings,
    run_gate_padcheck,
    run_gate_regression,
    run_gate_scorecard,
    run_gate_verdict,
)

router = DomainRouter(domain="gate", default_toolset="gate")


@router.tool(
    "verdict",
    title="Hardware CI Signoff Verdict",
    description=(
        "Run declarative multi-stage Hardware CI/CD signoff (integrity, BOM/netlist, semantic "
        "ECN diff, physics QoR gates, assertions, optional native DRC) and emit SARIF 2.1.0, "
        "JUnit XML, PR comment, and offline 2D visual diff."
    ),
    request_model=GateVerdictRequest,
    response_model=GateVerdictResponse,
    lane="write",
    timeout_s=300.0,
    read_only=False,
    destructive=False,
)
def handle_gate_verdict(
    req: GateVerdictRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    return run_gate_verdict(
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        manifest_path=req.manifest_path,
        target=req.target,
        base_board=req.base_board,
        repo_root=req.repo_root,
        base_ref=req.base_ref,
        commit_id=req.commit_id,
        out_dir=req.out_dir,
        write_visual_diff=req.write_visual_diff,
        write_sarif=req.write_sarif,
        write_junit=req.write_junit,
        write_pr_comment=req.write_pr_comment,
        host_drc=req.host_drc,
        intent=req.intent,
        rule_overrides=req.rule_overrides,
        layout_limits=req.layout_limits,
        require_full_signoff=req.require_full_signoff,
        top_n=req.top_n,
        runtime=runtime,
        call_ctx=call_ctx,
    )


@router.tool(
    "padcheck",
    title="True-Polygon Pad & Solder-Mask Check",
    description=(
        "Run true-polygon pad, solder-mask dam, internal cutout, and Layer 48 body clearance "
        "checks."
    ),
    request_model=GatePadcheckRequest,
    response_model=GatePadcheckResponse,
    lane="normal",
    read_only=True,
)
def handle_gate_padcheck(
    req: GatePadcheckRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_gate_padcheck(
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        strict=req.strict,
        rules=req.rules,
        runtime=runtime,
    )


@router.tool(
    "dfm",
    title="Copper DRC & JLCPCB DFM Precheck",
    description=(
        "Run local copper DRC and JLCPCB DFM prechecks (D001-D014) with filled-pour connectivity "
        "verification."
    ),
    request_model=GateDfmRequest,
    response_model=GateDfmResponse,
    lane="normal",
    read_only=True,
)
def handle_gate_dfm(
    req: GateDfmRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_gate_dfm(
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        design_path=req.design_path,
        design=req.design,
        rules=req.rules,
        strict=req.strict,
        min_score=req.min_score,
        runtime=runtime,
    )


@router.tool(
    "collision",
    title="3D Component Mesh Collision Check",
    description=(
        "Run local 3D component-body OBJ mesh collision, float/sink height, and 3D model coverage "
        "checks."
    ),
    request_model=GateCollisionRequest,
    response_model=GateCollisionResponse,
    lane="normal",
    read_only=True,
)
def handle_gate_collision(
    req: GateCollisionRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_gate_collision(
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        obj_path=req.obj_path,
        obj_zip_base64=req.obj_zip_base64,
        strict=req.strict,
        refresh_3d=req.refresh_3d,
        runtime=runtime,
    )


@router.tool(
    "assertions",
    title="Declarative Layout & Electrical Assertions",
    description=(
        "Verify declarative placement/routing assertions (pcb.review R001-R104) and electrical "
        "design intents (I001-I008)."
    ),
    request_model=GateAssertionsRequest,
    response_model=GateAssertionsResponse,
    lane="normal",
    read_only=True,
)
def handle_gate_assertions(
    req: GateAssertionsRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_gate_assertions(
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        design_path=req.design_path,
        design=req.design,
        placement_review=req.placement_review,
        design_intent=req.design_intent,
        strict=req.strict,
        runtime=runtime,
    )


@router.tool(
    "electrical",
    title="Schematic ERC, Pin Parity & Layout Lint",
    description=(
        "Run schematic ERC (E001-E008, W001-W003), schematic-to-PCB pin parity netcheck, layout "
        "lint (L001-L010), and netlist audit bundle."
    ),
    request_model=GateElectricalRequest,
    response_model=GateElectricalResponse,
    lane="normal",
    read_only=True,
)
def handle_gate_electrical(
    req: GateElectricalRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_gate_electrical(
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        design_path=req.design_path,
        design=req.design,
        strict=req.strict,
        min_score=req.min_score,
        include_audit_bundle=req.include_audit_bundle,
        runtime=runtime,
    )


@router.tool(
    "scorecard",
    title="CI Signoff Scorecard",
    description="Read CI signoff status by commit, target, report_id, or active job_id.",
    request_model=GateScorecardRequest,
    response_model=GateScorecardResponse,
    lane="normal",
    read_only=True,
)
def handle_gate_scorecard(
    req: GateScorecardRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_gate_scorecard(
        repo_root=req.repo_root,
        commit_id=req.commit_id,
        report_id=req.report_id,
        target=req.target,
        job_id=req.job_id,
        runtime=runtime,
    )


@router.tool(
    "findings",
    title="Paged CI Signoff Findings",
    description=(
        "Page through archived or active CI findings with stage, severity, and blocking filters."
    ),
    request_model=GateFindingsRequest,
    response_model=GateFindingsResponse,
    lane="normal",
    read_only=True,
)
def handle_gate_findings(
    req: GateFindingsRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_gate_findings(
        repo_root=req.repo_root,
        commit_id=req.commit_id,
        report_id=req.report_id,
        target=req.target,
        job_id=req.job_id,
        cursor=req.cursor,
        offset=req.offset,
        limit=req.limit,
        stage=req.stage,
        severity=req.severity,
        blocking=req.blocking,
        waived=req.waived,
        runtime=runtime,
    )


@router.tool(
    "regression",
    title="CI Report Regression Diff",
    description="Compare two archived CI reports, finding changes, and quality metric differences.",
    request_model=GateRegressionRequest,
    response_model=GateRegressionResponse,
    lane="normal",
    read_only=True,
)
def handle_gate_regression(req: GateRegressionRequest) -> dict[str, Any]:
    return run_gate_regression(
        repo_root=req.repo_root,
        commit_id=req.commit_id,
        report_id=req.report_id,
        target=req.target,
        base_ref=req.base_ref,
        base_report_id=req.base_report_id,
        base_repo_root=req.base_repo_root,
        cursor=req.cursor,
        offset=req.offset,
        limit=req.limit,
    )


__all__ = ["router"]
