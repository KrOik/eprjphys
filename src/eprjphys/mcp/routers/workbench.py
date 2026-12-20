"""MCP v2 `DomainRouter` for the `workbench` domain (12 canonical tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.gate_intent import resolve_gate_intent
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.workbench import (
    WorkbenchActivityRequest,
    WorkbenchActivityResponse,
    WorkbenchApplyPatchesResponse,
    WorkbenchDirectoryResponse,
    WorkbenchEqualizeRequest,
    WorkbenchFocusRequest,
    WorkbenchLivePanelRequest,
    WorkbenchMirrorRequest,
    WorkbenchOrchestrateRequest,
    WorkbenchPanelActionResponse,
    WorkbenchPeersRequest,
    WorkbenchPeersResponse,
    WorkbenchSavedBoardRequest,
    WorkbenchSavepointRequest,
    WorkbenchSavepointResponse,
    WorkbenchThresholdsRequest,
    WorkbenchThresholdsResponse,
    WorkbenchZoomRequest,
)
from eprjphys.services.workbench_service import (
    run_workbench_activity,
    run_workbench_current,
    run_workbench_directory,
    run_workbench_equalize,
    run_workbench_focus,
    run_workbench_mirror,
    run_workbench_native,
    run_workbench_orchestrate,
    run_workbench_peers,
    run_workbench_savepoint,
    run_workbench_thresholds,
    run_workbench_zoom,
)

router = DomainRouter(domain="workbench", default_toolset="workbench")


@router.tool(
    "transaction",
    destructive=True,
    timeout_s=600,
    request_model=WorkbenchSavepointRequest,
    response_model=WorkbenchSavepointResponse,
    lane="write",
    read_only=False,
)
def handle_workbench_savepoint(
    req: WorkbenchSavepointRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    payload = req.model_dump(mode="json", exclude_none=True, by_alias=True)
    return run_workbench_savepoint(
        runtime,
        message=req.message or "restore",
        action=req.action,
        ref=req.ref,
        expected_head=req.expected_head,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        repo_root=req.repo_root,
        target=req.target,
        author=req.author,
        refresh=req.refresh,
        intent=resolve_gate_intent(req.intent, req.intent_path),
        rule_overrides=payload.get("rule_overrides"),
        layout_limits=payload.get("layout_limits"),
        host_drc=payload.get("host_drc"),
        review=payload.get("review"),
    )


@router.tool(
    "drc",
    request_model=WorkbenchLivePanelRequest,
    response_model=WorkbenchPanelActionResponse,
    requires_live_eda=True,
    lane="normal",
    read_only=True,
)
def handle_workbench_native(
    req: WorkbenchLivePanelRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_workbench_native(
        runtime,
        project_uuid=req.project_uuid,
        target_client_id=req.target_client_id,
        target_document_uuid=req.target_document_uuid,
    )


@router.tool(
    "peers",
    request_model=WorkbenchPeersRequest,
    response_model=WorkbenchPeersResponse,
    lane="normal",
    read_only=True,
)
def handle_workbench_peers(
    _req: WorkbenchPeersRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_workbench_peers(runtime)


@router.tool(
    "current",
    request_model=WorkbenchLivePanelRequest,
    response_model=WorkbenchPanelActionResponse,
    requires_live_eda=True,
    lane="normal",
    read_only=True,
)
def handle_workbench_current(
    req: WorkbenchLivePanelRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_workbench_current(
        runtime,
        project_uuid=req.project_uuid,
        target_client_id=req.target_client_id,
        target_document_uuid=req.target_document_uuid,
    )


@router.tool(
    "sync",
    request_model=WorkbenchMirrorRequest,
    response_model=WorkbenchDirectoryResponse,
    requires_live_eda=True,
    offline_if_present="gateway_export",
    lane="write",
    read_only=False,
    destructive=True,
)
def handle_workbench_mirror(
    req: WorkbenchMirrorRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_workbench_mirror(
        runtime,
        gateway_export=req.gateway_export,
        project_uuid=req.project_uuid,
        document_uuid=req.document_uuid,
        target_client_id=req.target_client_id,
        target_document_uuid=req.target_document_uuid,
    )


@router.tool(
    "workspace",
    request_model=WorkbenchSavedBoardRequest,
    response_model=WorkbenchDirectoryResponse,
    lane="normal",
    read_only=True,
)
def handle_workbench_directory(
    req: WorkbenchSavedBoardRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_workbench_directory(
        runtime,
        board_ref=req.board_ref,
        board_token=req.board_token,
        project_uuid=req.project_uuid,
        document_uuid=req.document_uuid,
    )


@router.tool(
    "zoom",
    request_model=WorkbenchZoomRequest,
    response_model=WorkbenchPanelActionResponse,
    requires_live_eda=True,
    lane="normal",
    read_only=False,
)
def handle_workbench_zoom(
    req: WorkbenchZoomRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_workbench_zoom(
        runtime,
        x_mm=req.x_mm,
        y_mm=req.y_mm,
        project_uuid=req.project_uuid,
        target_client_id=req.target_client_id,
        target_document_uuid=req.target_document_uuid,
    )


@router.tool(
    "focus",
    request_model=WorkbenchFocusRequest,
    response_model=WorkbenchPanelActionResponse,
    requires_live_eda=True,
    lane="normal",
    read_only=False,
)
def handle_workbench_focus(
    req: WorkbenchFocusRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_workbench_focus(
        runtime,
        workspace=req.workspace,
        project_uuid=req.project_uuid,
        target_client_id=req.target_client_id,
        target_document_uuid=req.target_document_uuid,
    )


@router.tool(
    "rules",
    request_model=WorkbenchThresholdsRequest,
    response_model=WorkbenchThresholdsResponse,
    requires_live_eda=True,
    offline_if_present="repo_root",
    lane="normal",
    read_only=True,
)
def handle_workbench_thresholds(
    req: WorkbenchThresholdsRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_workbench_thresholds(
        runtime,
        repo_root=req.repo_root,
        project_uuid=req.project_uuid,
        target_client_id=req.target_client_id,
        target_document_uuid=req.target_document_uuid,
    )


@router.tool(
    "history",
    request_model=WorkbenchActivityRequest,
    response_model=WorkbenchActivityResponse,
    lane="normal",
    read_only=True,
)
def handle_workbench_activity(
    req: WorkbenchActivityRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_workbench_activity(
        runtime,
        board_ref=req.board_ref,
        board_token=req.board_token,
        project_uuid=req.project_uuid,
        document_uuid=req.document_uuid,
        cursor=req.cursor,
        offset=req.offset,
        limit=req.limit,
    )


@router.tool(
    "apply_length_match",
    request_model=WorkbenchEqualizeRequest,
    response_model=WorkbenchApplyPatchesResponse,
    requires_live_eda=True,
    lane="write",
    read_only=False,
    destructive=True,
)
def handle_workbench_equalize(
    req: WorkbenchEqualizeRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_workbench_equalize(
        runtime,
        req.model_dump(mode="json", exclude_none=True),
    )


@router.tool(
    "apply_route",
    request_model=WorkbenchOrchestrateRequest,
    response_model=WorkbenchApplyPatchesResponse,
    requires_live_eda=True,
    lane="write",
    read_only=False,
    destructive=True,
)
def handle_workbench_orchestrate(
    req: WorkbenchOrchestrateRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_workbench_orchestrate(
        runtime,
        req.model_dump(mode="json", exclude_none=True),
    )


__all__ = ["router"]
