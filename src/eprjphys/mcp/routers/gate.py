"""Declarative MCP v2 `DomainRouter` for `gate` (9 canonical `eprjphys_ci_*` tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from pydantic import BaseModel

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.gate_intent import resolve_gate_intent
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

router = DomainRouter(domain="ci", default_toolset="ci")


def _options(value: BaseModel | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return value.model_dump(mode="json", by_alias=True, exclude_none=True)


@router.tool(
    "run",
    title="Hardware CI Pre-check Verdict",
    request_model=GateVerdictRequest,
    response_model=GateVerdictResponse,
    lane="write",
    timeout_s=300.0,
    read_only=False,
    destructive=True,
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
        pcb_index=req.pcb_index,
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
        host_drc=_options(req.host_drc),
        intent=resolve_gate_intent(req.intent, req.intent_path),
        rule_overrides=_options(req.rule_overrides),
        layout_limits=_options(req.layout_limits),
        require_full_signoff=req.require_full_signoff,
        top_n=req.limit,
        runtime=runtime,
        call_ctx=call_ctx,
    )


@router.tool(
    "pads",
    title="True-Polygon Pad & Solder-Mask Check",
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
        rules=_options(req.rules),
        runtime=runtime,
    )


@router.tool(
    "dfm",
    title="Copper DRC & JLCPCB DFM Precheck",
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
        rules=_options(req.rules),
        strict=req.strict,
        min_score=req.min_score,
        runtime=runtime,
    )


@router.tool(
    "collision",
    title="3D Component Mesh Collision Check",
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
        pcb_index=req.pcb_index,
        obj_path=req.obj_path,
        obj_zip_base64=req.obj_zip_base64,
        strict=req.strict,
        refresh_3d=req.refresh_3d,
        manifest_path=req.manifest_path,
        repo_root=req.repo_root,
        runtime=runtime,
    )


@router.tool(
    "assertions",
    title="Declarative Layout & Electrical Assertions",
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
        pcb_index=req.pcb_index,
        design_path=req.design_path,
        placement_review=_options(req.placement_review),
        design_intent=_options(req.design_intent),
        strict=req.strict,
        runtime=runtime,
    )


@router.tool(
    "electrical",
    title="Schematic ERC, Pin Parity & Layout Lint",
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
        pcb_index=req.pcb_index,
        design_path=req.design_path,
        design=_options(req.design),
        strict=req.strict,
        min_score=req.min_score,
        include_audit_bundle=req.include_audit_bundle,
        runtime=runtime,
    )


@router.tool(
    "status",
    title="CI Signoff Scorecard",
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
    "diff",
    title="CI Report Regression Diff",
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
