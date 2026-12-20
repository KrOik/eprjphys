"""MCP v2 `DomainRouter` for the `workbench` domain (12 canonical tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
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
    "savepoint",
    description=(
        "Commit a synchronized revision and CI settings, run gates, and compare parent. "
        "Use after each saved layout change (`expected_head` is a commit ID or 'unborn')."
    ),
    request_model=WorkbenchSavepointRequest,
    response_model=WorkbenchSavepointResponse,
    lane="write",
    read_only=False,
)
def handle_workbench_savepoint(
    req: WorkbenchSavepointRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_workbench_savepoint(
        runtime,
        message=req.message,
        expected_head=req.expected_head,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        repo_root=req.repo_root,
        target=req.target,
        author=req.author,
        refresh=req.refresh,
        intent=req.intent,
        rule_overrides=req.rule_overrides,
        layout_limits=req.layout_limits,
        host_drc=req.host_drc,
        review=req.review,
    )


@router.tool(
    "native",
    description="Run native host DRC on the selected PCB and return `host_drc` for gate verdict.",
    request_model=WorkbenchLivePanelRequest,
    response_model=WorkbenchPanelActionResponse,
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
    description=(
        "List auto-connected PCB review sessions, visible panels and cached boards. "
        "Check is_ready and background actions."
    ),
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
    description="Read active project and PCB identity without implicitly exporting or committing.",
    request_model=WorkbenchLivePanelRequest,
    response_model=WorkbenchPanelActionResponse,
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
    "mirror",
    description=(
        "Synchronize the selected live PCB (or local `.epro2` gateway export) to its private "
        "workspace without committing, minting a `board_ref` (`c_*`) handle. "
        "Use board_ref for follow-up calls. For paths and tokens use response_detail=standard, "
        "or full for audit hashes."
    ),
    request_model=WorkbenchMirrorRequest,
    response_model=WorkbenchDirectoryResponse,
    lane="write",
    read_only=False,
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
    "directory",
    description="Resolve a synchronized board, its private workspace, revision, and lock state.",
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
    description="Focus the selected PCB canvas at `(x_mm, y_mm)` without editing geometry.",
    request_model=WorkbenchZoomRequest,
    response_model=WorkbenchPanelActionResponse,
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
    description="Reveal a workspace view in the connected EprjPhys JLC EDA panel.",
    request_model=WorkbenchFocusRequest,
    response_model=WorkbenchPanelActionResponse,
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
    "thresholds",
    description="Read saved CI rules or current live panel overrides and limits.",
    request_model=WorkbenchThresholdsRequest,
    response_model=WorkbenchThresholdsResponse,
    lane="write",
    read_only=False,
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
    "activity",
    description="Page through recent physics analysis summaries for the synchronized board.",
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
    "equalize",
    description=(
        "Apply length-matching meander patches and sync diff/equal-length rules in live JLC EDA."
    ),
    request_model=WorkbenchEqualizeRequest,
    response_model=WorkbenchApplyPatchesResponse,
    lane="write",
    read_only=False,
)
def handle_workbench_equalize(
    req: WorkbenchEqualizeRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_workbench_equalize(
        runtime,
        req.model_dump(exclude_none=True),
    )


@router.tool(
    "orchestrate",
    description=(
        "Panel writer for one ready_for_panel plan. Supply its board_ref and full ordered "
        "patch_refs from eprjphys_remedy_anchors. Never pass a Gateway batch here."
    ),
    request_model=WorkbenchOrchestrateRequest,
    response_model=WorkbenchApplyPatchesResponse,
    lane="write",
    read_only=False,
)
def handle_workbench_orchestrate(
    req: WorkbenchOrchestrateRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_workbench_orchestrate(
        runtime,
        req.model_dump(exclude_none=True),
    )


__all__ = ["router"]
