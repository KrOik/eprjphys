"""MCP v2 `DomainRouter` for the `chronicle` Hardware VCS domain (7 canonical tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.vcs import (
    ChronicleClaimRequest,
    ChronicleClaimResponse,
    ChronicleDivergenceRequest,
    ChronicleDivergenceResponse,
    ChronicleHoldersRequest,
    ChronicleHoldersResponse,
    ChronicleOverviewRequest,
    ChronicleOverviewResponse,
    ChronicleSnapshotRequest,
    ChronicleSnapshotResponse,
    ChronicleTimelineRequest,
    ChronicleTimelineResponse,
    ChronicleVacateRequest,
    ChronicleVacateResponse,
)
from eprjphys.services.vcs_service import (
    run_chronicle_claim,
    run_chronicle_divergence,
    run_chronicle_holders,
    run_chronicle_overview,
    run_chronicle_snapshot,
    run_chronicle_timeline,
    run_chronicle_vacate,
)

router = DomainRouter(domain="chronicle", default_toolset="chronicle")


@router.tool(
    "overview",
    description=(
        "Inspect Hardware VCS repository status: active branch, HEAD commit summary, "
        "active SVN-style binary locks, and optional working board dirty state."
    ),
    request_model=ChronicleOverviewRequest,
    response_model=ChronicleOverviewResponse,
    lane="normal",
    read_only=True,
)
def handle_chronicle_overview(
    req: ChronicleOverviewRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_chronicle_overview(
        runtime,
        repo_root=req.repo_root,
        board_path=req.board_path,
        board_ref=req.board_ref,
        include_expired_locks=req.include_expired_locks,
    )


@router.tool(
    "snapshot",
    description=(
        "Snapshot and commit a canonical + content-addressed board revision into the "
        "Hardware VCS with optional SVN lock token / owner verification."
    ),
    request_model=ChronicleSnapshotRequest,
    response_model=ChronicleSnapshotResponse,
    lane="write",
    read_only=False,
)
def handle_chronicle_snapshot(
    req: ChronicleSnapshotRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_chronicle_snapshot(
        runtime,
        message=req.message,
        board_path=req.board_path,
        board_ref=req.board_ref,
        repo_root=req.repo_root,
        author=req.author,
        owner=req.owner,
        lock_token=req.lock_token,
        require_lock=req.require_lock,
        auto_init=req.auto_init,
        metadata=req.metadata,
    )


@router.tool(
    "timeline",
    description=(
        "Return compact Hardware VCS commit timeline with CI check badges, release tags, "
        "and optional append-only QoR metric ledger tail."
    ),
    request_model=ChronicleTimelineRequest,
    response_model=ChronicleTimelineResponse,
    lane="normal",
    read_only=True,
)
def handle_chronicle_timeline(req: ChronicleTimelineRequest) -> dict[str, Any]:
    return run_chronicle_timeline(
        repo_root=req.repo_root,
        ref=req.ref,
        limit=req.limit,
        cursor=req.cursor,
        include_ledger=req.include_ledger,
        ledger_limit=req.ledger_limit,
    )


@router.tool(
    "divergence",
    description=(
        "Compute semantic PCB diff between two VCS refs or board files (BOM, placement, "
        "netlist, copper, 4-tier ECN risk), with optional physics attribution and offline "
        "2D interactive visual diff HTML export."
    ),
    request_model=ChronicleDivergenceRequest,
    response_model=ChronicleDivergenceResponse,
    lane="normal",
    read_only=True,
)
def handle_chronicle_divergence(req: ChronicleDivergenceRequest) -> dict[str, Any]:
    return run_chronicle_divergence(
        base=req.base,
        head=req.head,
        repo_root=req.repo_root,
        top_k=req.top_k,
        move_tolerance_mm=req.move_tolerance_mm,
        include_physics=req.include_physics,
        dx_mm=req.dx_mm,
        coupled=req.coupled,
        intent_path=req.intent_path,
        out_html=req.out_html,
        out_md=req.out_md,
        out_csv=req.out_csv,
        title=req.title,
    )


@router.tool(
    "claim",
    description=(
        "Acquire an SVN-style exclusive binary board lock lease so AI agents and human "
        "engineers safely coordinate PCB edits without silent overwrites."
    ),
    request_model=ChronicleClaimRequest,
    response_model=ChronicleClaimResponse,
    lane="write",
    read_only=False,
)
def handle_chronicle_claim(req: ChronicleClaimRequest) -> dict[str, Any]:
    return run_chronicle_claim(
        target=req.target,
        owner=req.owner,
        repo_root=req.repo_root,
        reason=req.reason,
        scope=req.scope,
        ttl_seconds=req.ttl_seconds,
        base_sha256=req.base_sha256,
        force=req.force,
    )


@router.tool(
    "vacate",
    description="Release an SVN-style binary board lock lease (by target/owner or lock_id).",
    request_model=ChronicleVacateRequest,
    response_model=ChronicleVacateResponse,
    lane="write",
    read_only=False,
)
def handle_chronicle_vacate(req: ChronicleVacateRequest) -> dict[str, Any]:
    return run_chronicle_vacate(
        repo_root=req.repo_root,
        target=req.target,
        owner=req.owner,
        lock_id=req.lock_id,
        force=req.force,
    )


@router.tool(
    "holders",
    description="List active (or expired) SVN-style binary board lock leases.",
    request_model=ChronicleHoldersRequest,
    response_model=ChronicleHoldersResponse,
    lane="normal",
    read_only=True,
)
def handle_chronicle_holders(req: ChronicleHoldersRequest) -> dict[str, Any]:
    return run_chronicle_holders(
        repo_root=req.repo_root,
        include_expired=req.include_expired,
    )


__all__ = ["router"]
