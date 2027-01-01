"""MCP v2 `DomainRouter` for the `vcs` Hardware VCS domain.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations remain concrete classes after Cython `.pyd` compilation.
"""

from pathlib import Path
from typing import Any

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.revisions import (
    BranchRequest,
    CheckoutRequest,
    InitRequest,
    RevertRequest,
    RevisionResponse,
    TagRequest,
)
from eprjphys.mcp.schemas.vcs import (
    VcsCommitRequest,
    VcsCommitResponse,
    VcsDiffRequest,
    VcsDiffResponse,
    VcsLockRequest,
    VcsLockResponse,
    VcsLocksRequest,
    VcsLocksResponse,
    VcsLogRequest,
    VcsLogResponse,
    VcsStatusRequest,
    VcsStatusResponse,
    VcsUnlockRequest,
    VcsUnlockResponse,
)
from eprjphys.services.vcs_service import (
    run_mcp_vcs_commit,
    run_mcp_vcs_diff,
    run_mcp_vcs_lock,
    run_mcp_vcs_locks,
    run_mcp_vcs_log,
    run_mcp_vcs_status,
    run_mcp_vcs_unlock,
    validate_output_path,
)
from eprjphys.services.vcs_service import (
    wrap_vcs_error as _wrap_vcs_error,
)
from eprjphys.services.workbench_service import run_workbench_savepoint
from eprjphys.vcs.lifecycle import initialize
from eprjphys.vcs.store import HardwareRepo, VcsError

router = DomainRouter(domain="vcs", default_toolset="vcs")


@router.tool(
    "status",
    request_model=VcsStatusRequest,
    response_model=VcsStatusResponse,
    lane="normal",
    read_only=True,
)
def handle_vcs_status(
    req: VcsStatusRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_mcp_vcs_status(
        runtime,
        repo_root=req.repo_root,
        board_path=req.board_path,
        board_ref=req.board_ref,
        include_expired_locks=req.include_expired_locks,
    )


@router.tool(
    "commit",
    request_model=VcsCommitRequest,
    response_model=VcsCommitResponse,
    lane="write",
    read_only=False,
)
def handle_vcs_commit(
    req: VcsCommitRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    return run_mcp_vcs_commit(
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
    "log",
    request_model=VcsLogRequest,
    response_model=VcsLogResponse,
    lane="normal",
    read_only=True,
)
def handle_vcs_log(req: VcsLogRequest) -> dict[str, Any]:
    return run_mcp_vcs_log(
        repo_root=req.repo_root,
        ref=req.ref,
        limit=req.limit,
        cursor=req.cursor,
        include_ledger=req.include_ledger,
        ledger_limit=req.ledger_limit,
    )


@router.tool(
    "diff",
    request_model=VcsDiffRequest,
    response_model=VcsDiffResponse,
    lane="write",
    read_only=False,
    destructive=False,
)
def handle_vcs_diff(req: VcsDiffRequest) -> dict[str, Any]:
    return run_mcp_vcs_diff(
        base=req.base,
        head=req.head,
        repo_root=req.repo_root,
        top_k=req.limit,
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
    "lock",
    request_model=VcsLockRequest,
    response_model=VcsLockResponse,
    lane="write",
    read_only=False,
)
def handle_vcs_lock(req: VcsLockRequest) -> dict[str, Any]:
    return run_mcp_vcs_lock(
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
    "unlock",
    request_model=VcsUnlockRequest,
    response_model=VcsUnlockResponse,
    lane="write",
    read_only=False,
    destructive=True,
)
def handle_vcs_unlock(req: VcsUnlockRequest) -> dict[str, Any]:
    return run_mcp_vcs_unlock(
        repo_root=req.repo_root,
        target=req.target,
        owner=req.owner,
        lock_id=req.lock_id,
        force=req.force,
    )


@router.tool(
    "locks",
    request_model=VcsLocksRequest,
    response_model=VcsLocksResponse,
    lane="normal",
    read_only=True,
)
def handle_vcs_locks(req: VcsLocksRequest) -> dict[str, Any]:
    return run_mcp_vcs_locks(
        repo_root=req.repo_root,
        include_expired=req.include_expired,
    )


@router.tool(
    "init",
    request_model=InitRequest,
    response_model=RevisionResponse,
    lane="write",
    read_only=False,
    idempotent=True,
)
def handle_init(req: InitRequest) -> dict[str, Any]:
    try:
        return {"ok": True, **initialize(HardwareRepo(req.repo_root), req.branch)}
    except VcsError as exc:
        raise _wrap_vcs_error(exc) from exc


@router.tool(
    "branch",
    request_model=BranchRequest,
    response_model=RevisionResponse,
    lane="write",
    read_only=False,
    destructive=True,
)
def handle_branch(req: BranchRequest) -> dict[str, Any]:
    try:
        repo = HardwareRepo(req.repo_root)
        if req.action == "list":
            return {"ok": True, "branches": repo.list_branches()}
        if req.action == "create":
            data = repo.create_branch(req.name, start_ref=req.start_ref)
        elif req.action == "switch":
            data = repo.switch_branch(req.name)
        else:
            data = repo.delete_branch(req.name)
        return {"ok": True, **data}
    except VcsError as exc:
        raise _wrap_vcs_error(exc) from exc


@router.tool(
    "tag", request_model=TagRequest, response_model=RevisionResponse, lane="write", read_only=False
)
def handle_tag(req: TagRequest) -> dict[str, Any]:
    try:
        repo = HardwareRepo(req.repo_root)
        if req.action == "list":
            return {"ok": True, "tags": repo.list_tags()}
        waiver = (
            {
                "reason": req.waiver_reason,
                "approved_by": req.approved_by,
                "expires_on": req.waiver_expires,
            }
            if req.waiver_reason
            else None
        )
        return {
            "ok": True,
            **repo.create_tag(
                req.name,
                req.ref,
                require_checks_passed=req.require_checks,
                required_checks=req.required_checks,
                waiver=waiver,
            ),
        }
    except VcsError as exc:
        raise _wrap_vcs_error(exc) from exc


@router.tool(
    "checkout",
    request_model=CheckoutRequest,
    response_model=RevisionResponse,
    lane="write",
    read_only=False,
)
def handle_checkout(req: CheckoutRequest) -> dict[str, Any]:
    try:
        repo = HardwareRepo(req.repo_root)
        record = repo.get_commit(req.ref)
        raw_kind = (record.get("summary") or {}).get("raw_kind")
        relpath = str(record["board_relpath"])
        suffix = ".tar.gz" if relpath.lower().endswith(".tar.gz") else Path(relpath).suffix.lower()
        if raw_kind != "file" or suffix not in {
            ".epcb",
            ".epcb2",
            ".epro",
            ".epro2",
            ".epru",
            ".kicad_pcb",
            ".json",
            ".eprj3",
            ".xml",
            ".cvg",
            ".tgz",
            ".tar.gz",
            ".zip",
        }:
            raise ValueError("Only a supported PCB file can be extracted")
        clean_out = req.output_path.strip()
        if not clean_out:
            raise ValueError("Output path must be a non-empty string.")
        dest = validate_output_path(
            str(repo.root_dir / clean_out), allowed_suffixes=(suffix,), allowed_roots=None
        )
        if not dest.is_relative_to(repo.root_dir):
            raise ValueError("Extract under repo_root")
        if ".eprjphys" in (part.casefold() for part in dest.relative_to(repo.root_dir).parts):
            raise ValueError("Cannot extract into repository metadata")
        if dest == (repo.root_dir / record["board_relpath"]).resolve() or dest.exists():
            raise ValueError("Use a new file for checkout. To replace the PCB use vcs revert.")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb"):
            pass
        try:
            return {
                "ok": True,
                **repo.checkout(record["commit_id"], dest),
                "encrypted": bool(repo._encryption_key()),
            }
        except Exception:
            dest.unlink(missing_ok=True)
            raise
    except VcsError as exc:
        raise _wrap_vcs_error(exc) from exc


@router.tool(
    "revert",
    request_model=RevertRequest,
    response_model=RevisionResponse,
    lane="write",
    read_only=False,
    destructive=True,
    timeout_s=600,
)
def handle_revert(req: RevertRequest, runtime: McpRuntimeContext) -> dict[str, Any]:
    return run_workbench_savepoint(runtime, action="revert", **req.model_dump(exclude_none=True))


__all__ = ["router"]
