"""Transport-agnostic Hardware VCS and implicit watermark services.

Zero module-level mutable singletons: all `board_ref` handle operations flow through
the caller's lifespan-scoped `McpRuntimeContext`.
"""

import contextlib
import json
import tempfile
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import eprjphys.core.build_info as _build_info_mod
from eprjphys.core.pagination import (
    decode_offset_cursor,
    encode_offset_cursor,
)
from eprjphys.core.payload import dumps_canonical, normalize_path_str, sanitize_error_text
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.core.vault_crypto import MAGIC_EPV1
from eprjphys.core.watermark import (
    SURFACE_CODES,
    ZIP_SIGNATURES,
    embed_html_watermark,
    embed_xml_watermark,
    encode_payload_seal,
    extract_watermark,
    extract_zip_watermarks,
    seal_structured_dict,
    weave_csv_watermark,
    weave_file_watermark,
    weave_text_watermark,
)
from eprjphys.core.watermark import (
    build_payload as build_watermark_payload,
)
from eprjphys.orchestration.handle_store import HandleRecord, HandleStoreError
from eprjphys.services.kit_service import resolve_runtime_handles
from eprjphys.services.output_paths import check_output_root, require_new_output
from eprjphys.services.runtime_contracts import (
    RuntimeContextProtocol as McpRuntimeContext,
)
from eprjphys.services.runtime_contracts import (
    ServiceError as McpToolError,
)
from eprjphys.vcs import (
    HardwareRepo,
    VcsError,
    attach_physics_diff,
    compute_semantic_diff,
    extract_board_snapshot,
    render_ecn_csv,
    render_ecn_markdown,
    render_visual_diff_html,
    to_ai_summary,
)

WATERMARK_OUTPUT_SUFFIXES: tuple[str, ...] = (
    ".png",
    ".html",
    ".htm",
    ".md",
    ".markdown",
    ".txt",
    ".csv",
    ".json",
    ".sarif",
    ".xml",
    ".junit",
    ".zip",
    ".eext",
)


def compute_board_snapshot_fingerprint(
    board_path: Path,
    *,
    refresh: bool = False,
) -> str | None:
    """Compute a deterministic geometry+BOM revision digest for `board_path`."""
    if not board_path.exists():
        return None
    if board_path.suffix.lower() in {".esch2", ".kicad_sch"}:
        from eprjphys.vcs.archive import compute_file_sha256

        return compute_file_sha256(board_path)
    from eprjphys.pipeline import compute_board_revision_fingerprint, load_board_cached

    return compute_board_revision_fingerprint(load_board_cached(board_path, force_refresh=refresh))


def mint_runtime_board_ref(
    runtime: McpRuntimeContext | None,
    board_path: Path | str,
    *,
    pcb_index: int | None = None,
    board_name: str = "",
    fingerprint: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    verify_loadable: bool = False,
) -> str:
    """Mint or deduplicate a `c_*` board snapshot handle on `runtime.handles`."""
    resolved = Path(board_path).resolve()
    fp = fingerprint
    if fp is None and verify_loadable:
        fp = compute_board_snapshot_fingerprint(resolved, refresh=True)
    eff_name = board_name or resolved.name
    meta: dict[str, Any] = {"board_name": eff_name}
    if fp is not None:
        meta["board_fingerprint"] = fp
    if metadata:
        meta.update(metadata)

    if runtime is not None and hasattr(runtime, "mint_board_ref"):
        return str(
            runtime.mint_board_ref(
                resolved,
                pcb_index=pcb_index,
                board_name=eff_name,
                fingerprint=None,
                metadata=meta,
            )
        )

    handles = resolve_runtime_handles(runtime)
    resolved_str = str(resolved)
    return handles.register(
        {"board_path": resolved_str, "pcb_index": pcb_index},
        prefix="c",
        payload={
            "board_path": resolved_str,
            "pcb_index": pcb_index,
            "board_name": eff_name,
        },
        fingerprint=None,
        metadata=meta,
    )


def resolve_runtime_board_record(
    runtime: McpRuntimeContext | None,
    board_ref: str,
) -> HandleRecord:
    """Resolve a `c_*` handle against `runtime.handles`, converting errors to `McpToolError`."""
    try:
        if runtime is not None and hasattr(runtime, "resolve_board_ref"):
            rec: HandleRecord = runtime.resolve_board_ref(board_ref)
        else:
            rec = resolve_runtime_handles(runtime).resolve(board_ref, expected_prefix="c")
    except HandleStoreError as exc:
        raise McpToolError(
            exc.message,
            error_code=exc.code,
            recovery_hints=[
                "Re-read or synchronize the board via `eprjphys_workbench_sync` or "
                "`eprjphys_board_validate` to obtain a fresh `board_ref`.",
            ],
            retry_safe=False,
            details={"handle": exc.handle, **exc.details},
        ) from exc

    expected_fp = rec.metadata.get("board_fingerprint") or rec.fingerprint
    raw_path = rec.payload.get("board_path")
    if expected_fp is not None and isinstance(raw_path, str) and raw_path:
        try:
            current_fp = compute_board_snapshot_fingerprint(Path(raw_path), refresh=False)
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            raise McpToolError(
                "Board snapshot cannot be reloaded.",
                error_code="HANDLE_CONFLICT",
                recovery_hints=["Re-synchronize or re-open the board file to mint a new handle."],
                retry_safe=False,
                details={"handle": board_ref, "reason": "stale_board_snapshot"},
            ) from exc
        if current_fp is not None and current_fp != expected_fp:
            raise McpToolError(
                "Board geometry or BOM changed since `board_ref` was minted.",
                error_code="HANDLE_CONFLICT",
                recovery_hints=["Refresh the board handle and regenerate any dependent patches."],
                retry_safe=False,
                details={"handle": board_ref, "reason": "stale_board_snapshot"},
            )
    return rec


def resolve_board_path_from_selectors(
    runtime: McpRuntimeContext | None,
    *,
    board_path: str | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    required: bool = True,
) -> Path | None:
    """Resolve `board_path`, `board_ref`, or `board_token` into a filesystem `Path`."""
    resolved_from_ref: Path | None = None
    if board_ref is not None and board_ref.strip():
        rec = resolve_runtime_board_record(runtime, board_ref.strip())
        ref_path_str = rec.payload.get("board_path")
        if not isinstance(ref_path_str, str) or not ref_path_str.strip():
            raise McpToolError(
                f"Handle {board_ref!r} does not carry a valid board_path.",
                error_code="HANDLE_CONFLICT",
                retry_safe=False,
            )
        resolved_from_ref = Path(ref_path_str).resolve()

    if board_path is not None and board_path.strip():
        explicit_path = Path(board_path.strip()).resolve()
        if resolved_from_ref is not None and explicit_path != resolved_from_ref:
            raise McpToolError(
                f"Explicit `board_path` conflicts with `board_ref` '{board_ref}'.",
                error_code="HANDLE_CONFLICT",
                recovery_hints=["Pass either `board_ref` or `board_path`, or ensure they match."],
                retry_safe=False,
                details={
                    "handle": board_ref,
                    "handle_board_path": str(resolved_from_ref),
                    "provided_board_path": str(explicit_path),
                },
            )
        return explicit_path

    if resolved_from_ref is not None:
        return resolved_from_ref

    if board_token is not None and board_token.strip() and runtime is not None:
        bridge = runtime.bridge_server
        board_cache = getattr(bridge, "board_cache", None) if bridge is not None else None
        if board_cache is not None and hasattr(board_cache, "latest"):
            entry = board_cache.latest(
                board_token=board_token.strip(),
                project_uuid=None,
                document_uuid=None,
            )
            managed = getattr(entry, "managed_board_path", None) if entry is not None else None
            if isinstance(managed, str) and managed.strip():
                return Path(managed).resolve()

    if required:
        raise McpToolError(
            "Provide `board_path` or `board_ref` to identify the target board.",
            error_code="INVALID_ARGUMENT",
            recovery_hints=[
                "Pass `board_path` to a local PCB project or `board_ref` (`c_*`) from a prior "
                "query or `eprjphys_workbench_sync`.",
            ],
        )
    return None


def resolve_effective_repo_root(
    board_path: Path | None,
    explicit_repo_root: str | None,
) -> str:
    """Resolve `repo_root`, guarding managed `EPV1` vault workspaces against root mismatches."""
    clean_explicit = (
        explicit_repo_root.strip()
        if isinstance(explicit_repo_root, str) and explicit_repo_root.strip()
        else None
    )
    if board_path is not None:
        managed = board_path.resolve()
        if (managed.parent / ".eprjphys/config.json").is_file() and managed.is_file():
            with managed.open("rb") as stream:
                is_epv1 = stream.read(4) == MAGIC_EPV1
            if is_epv1:
                if clean_explicit is not None and Path(clean_explicit).resolve() != managed.parent:
                    raise McpToolError(
                        "The encrypted PCB belongs to a different workspace vault than the "
                        "specified repository. Use the PCB’s original workspace as repo_root.",
                        error_code="WORKSPACE_MISMATCH",
                        recovery_hints=[
                            "Omit `repo_root` or set it to the managed workspace returned by "
                            "`eprjphys_workbench_sync` / `eprjphys_workbench_workspace`.",
                        ],
                        retry_safe=False,
                    )
                return str(managed.parent)
    return clean_explicit if clean_explicit is not None else "."


def validate_output_path(
    raw_path: Any,
    *,
    allowed_suffixes: tuple[str, ...],
    allowed_roots: tuple[Path, ...] | None = None,
) -> Path:
    """Validate an MCP output file path against traversal, metadata writes, and allowed roots."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("Output path must be a non-empty string.")
    cleaned = raw_path.strip()
    candidate = Path(cleaned)
    safe_raw = sanitize_error_text(cleaned)
    if ".." in candidate.parts:
        raise ValueError(f"Path traversal ('..') is forbidden in MCP output path: {safe_raw!r}")

    resolved = candidate.resolve()
    if resolved.suffix.lower() not in allowed_suffixes:
        raise ValueError(
            f"MCP output path {safe_raw!r} must have one of extensions {allowed_suffixes}."
        )
    if any(part.casefold() in {".git", ".eprjphys"} for part in resolved.parts):
        raise ValueError(
            f"Writing inside .git or .eprjphys directory is forbidden: {safe_raw!r}"
        )

    return check_output_root(resolved, allowed_roots)


def _compact_commit_record(
    commit: Mapping[str, Any],
    *,
    tags_by_commit: Mapping[str, list[str]] | None = None,
) -> dict[str, Any]:
    cid = str(commit.get("commit_id") or "")
    checks_raw = commit.get("checks") or {}
    checks_compact: dict[str, str] = {}
    if isinstance(checks_raw, Mapping):
        for check_name, check_val in sorted(checks_raw.items()):
            if isinstance(check_val, Mapping):
                checks_compact[str(check_name)] = str(check_val.get("status") or "unknown")
            else:
                checks_compact[str(check_name)] = str(check_val)
    return {
        "commit_id": cid,
        "parent_ids": list(commit.get("parent_ids") or []),
        "branch": commit.get("branch"),
        "timestamp_utc": commit.get("timestamp_utc"),
        "author": commit.get("author"),
        "message": commit.get("message"),
        "board_relpath": commit.get("board_relpath"),
        "source_sha256": commit.get("source_sha256"),
        "canonical_sha256": commit.get("canonical_sha256"),
        "summary": dict(commit.get("summary") or {}),
        "checks": checks_compact,
        "tags": list((tags_by_commit or {}).get(cid, [])),
    }


def _is_board_artifact_path(path: Path) -> bool:
    """Return True if *path* is an existing file or `.eprj3` board directory."""
    return path.is_file() or (path.is_dir() and path.suffix.lower() == ".eprj3")


def _safe_checkout_filename(relpath: Any, *, fallback: str) -> str:
    raw = str(relpath or "").strip().replace("\\", "/")
    name = Path(raw).name if raw else ""
    if name in {"", ".", ".."}:
        return fallback
    return name


def _resolve_vcs_diff_endpoint(
    token: str,
    repo: HardwareRepo | None,
    *,
    side: str,
    checkout_root: Path | None,
) -> tuple[dict[str, Any], Path | None, str]:
    """Resolve a diff endpoint token as either a local board path or a `HardwareRepo` ref."""
    cleaned = token.strip()
    if not cleaned:
        raise ValueError(f"Diff {side} endpoint must be a non-empty board path or VCS ref.")

    candidate = Path(cleaned)
    if repo is not None and not candidate.is_absolute() and ".." not in candidate.parts:
        repo_cand = (repo.root_dir / candidate).resolve()
        if repo_cand.is_relative_to(repo.root_dir) and _is_board_artifact_path(repo_cand):
            snap = extract_board_snapshot(repo_cand)
            return snap, repo_cand, repo_cand.name

    if _is_board_artifact_path(candidate):
        snap = extract_board_snapshot(candidate)
        return snap, candidate, candidate.name

    if repo is not None and repo.is_initialized():
        commit = repo.get_commit(cleaned)
        snap = repo.load_snapshot(cleaned)
        checked_out_path: Path | None = None
        if checkout_root is not None:
            rel_name = _safe_checkout_filename(
                commit.get("board_relpath"),
                fallback=f"{side}.epro2",
            )
            dest = checkout_root / side / rel_name
            repo.checkout(cleaned, dest)
            checked_out_path = dest
        label = f"{cleaned} ({str(commit.get('commit_id') or '')[:8]})"
        return snap, checked_out_path, label

    raise FileNotFoundError(
        f"Diff {side} endpoint {cleaned!r} is neither an existing board path nor a resolvable "
        "VCS ref in an initialized repository."
    )


def _wrap_vcs_error(exc: VcsError) -> McpToolError:
    if exc.error_code == "VCS_VAULT_LOCKED":
        return McpToolError(
            "The repository vault could not authenticate the encrypted board.",
            error_code=exc.error_code,
            recovery_hints=[
                "Check that repo_root points to the original workspace and that the "
                "active local vault key matches the key used to save this board."
            ],
            retry_safe=False,
        )
    return McpToolError(
        sanitize_error_text(str(exc)),
        error_code=exc.error_code,
        recovery_hints=[
            "Inspect `eprjphys_vcs_status` or `eprjphys_vcs_locks` to resolve "
            "repository initialization, ref names, or active lock leases.",
        ],
        retry_safe=False,
        details=exc.details or None,
    )


def run_vcs_status(
    *,
    repo_root: str | Path = ".",
    board_path: str | Path | None = None,
    include_expired_locks: bool = False,
) -> dict[str, Any]:
    """Inspect Hardware VCS status, active locks, and optional working board state."""
    try:
        repo = HardwareRepo(repo_root)
        if not repo.is_initialized():
            return {
                "initialized": False,
                "repo_root": normalize_path_str(repo.root_dir),
                "branch": None,
                "head_commit_id": None,
                "state": "uninitialized",
                "active_locks": [],
            }

        from eprjphys.vcs.lifecycle import read_fence

        pending = read_fence(repo)
        editor = (
            {
                "editor_sync": "pending",
                "editor_pending": True,
                "pending_transaction_id": pending["transaction_id"],
            }
            if pending
            else {}
        )
        locks = repo.list_locks(include_expired=include_expired_locks)
        branches = repo.list_branches()
        tags = repo.list_tags()

        if board_path is not None:
            bp = Path(board_path)
            if not bp.is_absolute() and ".." not in bp.parts:
                repo_bp = (repo.root_dir / bp).resolve()
                if repo_bp.is_relative_to(repo.root_dir) and repo_bp.exists():
                    bp = repo_bp
            st = repo.status(bp)
            return {
                **st,
                **editor,
                "repo_root": normalize_path_str(repo.root_dir),
                "all_locks": locks,
                "branches_count": len(branches),
                "tags_count": len(tags),
            }

        head_commits = repo.log(limit=1)
        head_commit = _compact_commit_record(head_commits[0]) if head_commits else None
        return {
            **editor,
            "initialized": True,
            "repo_root": normalize_path_str(repo.root_dir),
            "branch": repo.current_branch(),
            "head_commit_id": head_commit["commit_id"] if head_commit else None,
            "head_commit": head_commit,
            "state": "clean" if head_commit else "empty",
            "active_locks": locks,
            "branches_count": len(branches),
            "tags_count": len(tags),
        }
    except VcsError as exc:
        raise _wrap_vcs_error(exc) from exc


def run_vcs_commit(
    board_path: str | Path,
    message: str,
    *,
    repo_root: str | Path = ".",
    author: str = "agent",
    owner: str | None = None,
    lock_token: str | None = None,
    require_lock: bool = False,
    auto_init: bool = False,
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Snapshot and commit a board revision into the Hardware VCS store."""
    try:
        repo = HardwareRepo(repo_root)
        if auto_init and not repo.is_initialized():
            repo.init()
        record = repo.commit(
            board_path,
            message,
            author=author,
            owner=owner,
            lock_token=lock_token,
            require_lock=require_lock,
            metadata=dict(metadata) if metadata is not None else None,
        )
        return _compact_commit_record(record)
    except VcsError as exc:
        raise _wrap_vcs_error(exc) from exc


def run_vcs_log(
    *,
    repo_root: str | Path = ".",
    ref: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
    include_ledger: bool = False,
    ledger_limit: int = 20,
) -> dict[str, Any]:
    """Return compact Hardware VCS commit history with tags, check badges, and optional ledger."""
    try:
        repo = HardwareRepo(repo_root)
        tags_list = repo.list_tags()
        tags_by_commit: dict[str, list[str]] = {}
        for tag in tags_list:
            cid = str(tag.get("commit_id") or "")
            if cid:
                tags_by_commit.setdefault(cid, []).append(str(tag.get("name") or ""))

        if ref is not None:
            if not isinstance(ref, str) or not ref.strip():
                raise McpToolError(
                    "Parameter `ref` must be a non-empty VCS ref when provided.",
                    error_code="INVALID_ARGUMENT",
                )
            ref = ref.strip()
        if limit < 1:
            raise McpToolError(
                "Parameter `limit` must be at least 1.",
                error_code="INVALID_ARGUMENT",
            )
        offset = decode_offset_cursor(cursor, expected_scope="vcs_log")
        commits_raw = repo.log(ref=ref, limit=offset + limit + 1)
        head_id = str(commits_raw[0].get("commit_id") or "") if commits_raw else None
        page_raw = commits_raw[offset : offset + limit]
        has_more = len(commits_raw) > (offset + limit)
        commits = [
            _compact_commit_record(c, tags_by_commit=tags_by_commit) for c in page_raw
        ]
        next_cursor = (
            encode_offset_cursor(offset + len(commits), scope="vcs_log")
            if has_more
            else None
        )

        out: dict[str, Any] = {
            "repo_root": normalize_path_str(repo.root_dir),
            "branch": repo.current_branch(),
            "head_commit_id": head_id,
            "total_returned": len(commits),
            "commits": commits,
            "tags": tags_list,
        }
        if next_cursor is not None:
            out["nextCursor"] = next_cursor
        if include_ledger:
            out["ledger"] = repo.read_ledger(limit=ledger_limit)
        return out
    except VcsError as exc:
        raise _wrap_vcs_error(exc) from exc


def _run_physics_board_diff(
    base_file: Path,
    head_file: Path,
    *,
    intent_path: Path | None,
    dx_mm: float,
    coupled: bool,
) -> dict[str, Any]:
    from eprjphys.pipeline import run_board_diff

    res = run_board_diff(
        base_file,
        head_file,
        intent_path=intent_path,
        dx_mm=dx_mm,
        coupled=coupled,
    )
    return res.to_compact_dict(top_n=20) if hasattr(res, "to_compact_dict") else dict(res)


def run_vcs_diff(
    base: str,
    head: str,
    *,
    repo_root: str | Path | None = None,
    top_k: int = 20,
    move_tolerance_mm: float = 0.05,
    include_physics: bool = False,
    dx_mm: float = 0.5,
    coupled: bool = False,
    intent_path: Path | None = None,
    out_html: Path | None = None,
    out_md: Path | None = None,
    out_csv: Path | None = None,
    title: str | None = None,
    overwrite: bool = True,
) -> dict[str, Any]:
    """Compute semantic PCB diff (with optional physics attribution & offline 2D HTML export)."""
    if not overwrite:
        for destination in (out_html, out_md, out_csv):
            require_new_output(destination)

    def export(path: Path, content: str) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w" if overwrite else "x", encoding="utf-8", newline="\n") as target:
            target.write(content)
        return normalize_path_str(path)

    try:
        effective_root: str | Path = "."
        if isinstance(repo_root, Path):
            effective_root = repo_root
        elif isinstance(repo_root, str) and repo_root.strip():
            effective_root = repo_root.strip()
        repo = HardwareRepo(effective_root)
        active_repo = repo if repo.is_initialized() else None

        with tempfile.TemporaryDirectory(prefix="eprjphys_vcs_diff_") as tmpdir:
            checkout_root = Path(tmpdir) if include_physics else None
            base_snap, base_file, base_label = _resolve_vcs_diff_endpoint(
                base, active_repo, side="base", checkout_root=checkout_root
            )
            head_snap, head_file, head_label = _resolve_vcs_diff_endpoint(
                head, active_repo, side="head", checkout_root=checkout_root
            )

            diff_result = compute_semantic_diff(
                base_snap,
                head_snap,
                move_tolerance_mm=move_tolerance_mm,
            )

            physics_summary: dict[str, Any] | None = None
            if include_physics:
                if base_file is None or head_file is None:
                    raise ValueError(
                        "Physics attribution requires resolvable board files or committed VCS refs."
                    )
                physics_diff = _run_physics_board_diff(
                    base_file,
                    head_file,
                    intent_path=intent_path,
                    dx_mm=dx_mm,
                    coupled=coupled,
                )
                diff_result = attach_physics_diff(diff_result, physics_diff)
                physics_summary = {
                    "verdict": physics_diff.get("verdict"),
                    "regressed": bool(physics_diff.get("regressed")),
                    "summary_deltas": list(physics_diff.get("summary_deltas") or [])[:10],
                }

            artifacts: dict[str, str] = {}
            if out_html is not None:
                ledger_rows = active_repo.read_ledger(limit=30) if active_repo is not None else None
                html_str = render_visual_diff_html(
                    diff_result,
                    title=title or f"EprjPhys Visual PCB Diff — {base_label} -> {head_label}",
                    base_label=base_label,
                    head_label=head_label,
                    history_ledger=ledger_rows,
                )
                artifacts["visual_diff_html"] = export(out_html, html_str)

            if out_md is not None:
                artifacts["ecn_markdown"] = export(out_md, render_ecn_markdown(diff_result))

            if out_csv is not None:
                artifacts["ecn_csv"] = export(out_csv, render_ecn_csv(diff_result))

        ai_summary = to_ai_summary(diff_result, top_k=top_k)
        out: dict[str, Any] = {
            "base": base,
            "head": head,
            "include_physics": include_physics,
            **ai_summary,
        }
        if physics_summary is not None:
            out["physics_summary"] = physics_summary
        if artifacts:
            out["artifacts"] = artifacts
            if "visual_diff_html" in artifacts:
                out["out_html"] = artifacts["visual_diff_html"]
            if "ecn_markdown" in artifacts:
                out["out_md"] = artifacts["ecn_markdown"]
            if "ecn_csv" in artifacts:
                out["out_csv"] = artifacts["ecn_csv"]
        return out
    except VcsError as exc:
        raise _wrap_vcs_error(exc) from exc


def run_vcs_lock(
    action: str,
    *,
    repo_root: str | Path = ".",
    target: str | None = None,
    owner: str | None = None,
    reason: str = "",
    scope: str = "board",
    ttl_seconds: int = 3600,
    base_sha256: str | None = None,
    lock_id: str | None = None,
    force: bool = False,
    include_expired: bool = False,
) -> dict[str, Any]:
    """Manage SVN-style exclusive binary board lock leases in `HardwareRepo`."""
    try:
        repo = HardwareRepo(repo_root)
        norm_action = action.strip().lower()
        if norm_action == "list":
            locks = repo.list_locks(include_expired=include_expired)
            return {
                "action": "list",
                "repo_root": normalize_path_str(repo.root_dir),
                "count": len(locks),
                "locks": locks,
            }
        if norm_action == "acquire":
            if not target or not target.strip():
                raise McpToolError(
                    "Field `target` is required when claiming a board lock.",
                    error_code="INVALID_ARGUMENT",
                )
            if not owner or not owner.strip():
                raise McpToolError(
                    "Field `owner` is required when claiming a board lock.",
                    error_code="INVALID_ARGUMENT",
                )
            lock = repo.acquire_lock(
                target.strip(),
                owner.strip(),
                scope=scope,
                base_sha256=base_sha256,
                reason=reason,
                ttl_seconds=ttl_seconds,
                force=force,
            )
            return {"action": "acquire", "lock": lock}
        if norm_action == "release":
            effective_target = (
                target.strip() if isinstance(target, str) and target.strip() else ""
            )
            clean_lock_id = (
                lock_id.strip() if isinstance(lock_id, str) and lock_id.strip() else None
            )
            if not effective_target and clean_lock_id is None:
                raise McpToolError(
                    "Provide `target` or `lock_id` to release a board lock.",
                    error_code="INVALID_ARGUMENT",
                    recovery_hints=[
                        "Call `eprjphys_vcs_locks` to inspect active lock targets and IDs.",
                    ],
                )
            if not effective_target and clean_lock_id is not None:
                matched_lock = next(
                    (
                        lk
                        for lk in repo.list_locks(include_expired=True)
                        if lk.get("lock_id") == clean_lock_id
                    ),
                    None,
                )
                if matched_lock is None or not matched_lock.get("target"):
                    return {
                        "action": "release",
                        "released": False,
                        "lock": None,
                    }
                effective_target = str(matched_lock["target"])
            released = repo.release_lock(
                effective_target,
                owner=owner,
                lock_id=clean_lock_id,
                force=force,
            )
            return {
                "action": "release",
                "released": released is not None,
                "lock": released,
            }
        raise McpToolError(
            f"Unsupported lock action {action!r}; expected 'list', 'acquire', or 'release'.",
            error_code="INVALID_ARGUMENT",
        )
    except VcsError as exc:
        raise _wrap_vcs_error(exc) from exc


def run_mcp_vcs_status(
    runtime: McpRuntimeContext | None = None,
    *,
    repo_root: str | None = None,
    board_path: str | None = None,
    board_ref: str | None = None,
    include_expired_locks: bool = False,
) -> dict[str, Any]:
    """Execute `eprjphys_vcs_status`."""
    resolved_board = resolve_board_path_from_selectors(
        runtime,
        board_path=board_path,
        board_ref=board_ref,
        required=False,
    )
    eff_repo_root = resolve_effective_repo_root(resolved_board, repo_root)
    out = run_vcs_status(
        repo_root=eff_repo_root,
        board_path=resolved_board,
        include_expired_locks=include_expired_locks,
    )
    if resolved_board is not None and resolved_board.exists():
        out["board_ref"] = mint_runtime_board_ref(
            runtime,
            resolved_board,
            board_name=resolved_board.stem,
        )
    return {"ok": True, **out}


def run_mcp_vcs_commit(
    runtime: McpRuntimeContext | None = None,
    *,
    message: str,
    board_path: str | None = None,
    board_ref: str | None = None,
    repo_root: str | None = None,
    author: str = "agent",
    owner: str | None = None,
    lock_token: str | None = None,
    require_lock: bool = False,
    auto_init: bool = False,
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute `eprjphys_vcs_commit`."""
    resolved_board = resolve_board_path_from_selectors(
        runtime,
        board_path=board_path,
        board_ref=board_ref,
        required=True,
    )
    assert resolved_board is not None
    eff_repo_root = resolve_effective_repo_root(resolved_board, repo_root)
    minted_ref = mint_runtime_board_ref(
        runtime,
        resolved_board,
        board_name=resolved_board.name,
        verify_loadable=True,
    )
    out = run_vcs_commit(
        resolved_board,
        message,
        repo_root=eff_repo_root,
        author=author,
        owner=owner,
        lock_token=lock_token,
        require_lock=require_lock,
        auto_init=auto_init,
        metadata=metadata,
    )
    return {"ok": True, **out, "board_ref": minted_ref}


def run_mcp_vcs_log(
    *,
    repo_root: str = ".",
    ref: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
    include_ledger: bool = False,
    ledger_limit: int = 20,
) -> dict[str, Any]:
    """Execute `eprjphys_vcs_log`."""
    out = run_vcs_log(
        repo_root=repo_root,
        ref=ref,
        limit=limit,
        cursor=cursor,
        include_ledger=include_ledger,
        ledger_limit=ledger_limit,
    )
    return {"ok": True, **out}


def run_mcp_vcs_diff(
    *,
    base: str,
    head: str,
    repo_root: str | None = None,
    top_k: int = 20,
    move_tolerance_mm: float = 0.05,
    include_physics: bool = False,
    dx_mm: float = 0.5,
    coupled: bool = False,
    intent_path: str | None = None,
    out_html: str | None = None,
    out_md: str | None = None,
    out_csv: str | None = None,
    title: str | None = None,
    allowed_output_roots: tuple[Path, ...] | None = None,
) -> dict[str, Any]:
    """Execute `eprjphys_vcs_diff`."""
    validated_html = (
        validate_output_path(
            out_html,
            allowed_suffixes=(".html", ".htm"),
            allowed_roots=allowed_output_roots,
        )
        if out_html is not None
        else None
    )
    validated_md = (
        validate_output_path(
            out_md,
            allowed_suffixes=(".md", ".markdown"),
            allowed_roots=allowed_output_roots,
        )
        if out_md is not None
        else None
    )
    validated_csv = (
        validate_output_path(
            out_csv,
            allowed_suffixes=(".csv",),
            allowed_roots=allowed_output_roots,
        )
        if out_csv is not None
        else None
    )
    out = run_vcs_diff(
        base,
        head,
        repo_root=repo_root,
        top_k=top_k,
        move_tolerance_mm=move_tolerance_mm,
        include_physics=include_physics,
        dx_mm=dx_mm,
        coupled=coupled,
        intent_path=Path(intent_path) if intent_path else None,
        out_html=validated_html,
        out_md=validated_md,
        out_csv=validated_csv,
        title=title,
        overwrite=False,
    )
    return {"ok": True, **out}


def run_mcp_vcs_lock(
    *,
    target: str,
    owner: str,
    repo_root: str = ".",
    reason: str = "",
    scope: str = "board",
    ttl_seconds: int = 3600,
    base_sha256: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Execute `eprjphys_vcs_lock`."""
    out = run_vcs_lock(
        "acquire",
        repo_root=repo_root,
        target=target,
        owner=owner,
        reason=reason,
        scope=scope,
        ttl_seconds=ttl_seconds,
        base_sha256=base_sha256,
        force=force,
    )
    return {"ok": True, **out}


def run_mcp_vcs_unlock(
    *,
    repo_root: str = ".",
    target: str | None = None,
    owner: str | None = None,
    lock_id: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Execute `eprjphys_vcs_unlock`."""
    out = run_vcs_lock(
        "release",
        repo_root=repo_root,
        target=target,
        owner=owner,
        lock_id=lock_id,
        force=force,
    )
    return {"ok": True, **out}


def run_mcp_vcs_locks(
    *,
    repo_root: str = ".",
    include_expired: bool = False,
) -> dict[str, Any]:
    """Execute `eprjphys_vcs_locks`."""
    out = run_vcs_lock(
        "list",
        repo_root=repo_root,
        include_expired=include_expired,
    )
    return {"ok": True, **out}


def run_watermark_embed(
    *,
    src_path: Path | str | None = None,
    dst_path: Path | str | None = None,
    text: str | None = None,
    surface: str = "mcp",
    mode: str = "auto",
    channel: str = "",
    install_fp: str | None = None,
    key: str | bytes | None = None,
    validate_dst: bool = False,
    allowed_output_roots: tuple[Path, ...] | None = None,
) -> dict[str, Any]:
    """Weave an `EPWM v1` watermark into a file or inline text string."""
    if src_path is not None and text is not None:
        raise ValueError("Provide either 'src_path' or 'text', not both.")
    if src_path is None and text is None:
        raise ValueError("Provide either 'src_path' or 'text' to weave a watermark.")

    tracker = get_telemetry_tracker()
    resolved_install_fp = (
        install_fp.strip()
        if isinstance(install_fp, str) and install_fp.strip()
        else tracker.config.install_fp
    )
    build = _build_info_mod.get_build_info()
    build_stamp = str(build.get("build_stamp") or "")
    resolved_surface = str(surface or "mcp").strip()
    if resolved_surface not in SURFACE_CODES:
        raise ValueError(
            f"Unsupported watermark surface {resolved_surface!r}; expected one of "
            f"{sorted(SURFACE_CODES.keys())}."
        )
    resolved_mode = str(mode or "auto").strip().lower()
    resolved_channel = str(channel or "").strip()

    wm_payload = build_watermark_payload(
        surface=resolved_surface,
        carrier="struct_seal",
        install_fp=resolved_install_fp,
        build_stamp=build_stamp,
        channel=resolved_channel,
    )

    if src_path is not None:
        src = Path(src_path)
        if not src.is_file():
            raise FileNotFoundError(f"Watermark source file not found: {src}")
        eff_dst: Path | str | None = dst_path
        if validate_dst:
            dst_candidate = str(dst_path) if dst_path is not None else str(src_path)
            eff_dst = validate_output_path(
                dst_candidate,
                allowed_suffixes=WATERMARK_OUTPUT_SUFFIXES,
                allowed_roots=allowed_output_roots,
            )
        return weave_file_watermark(
            src,
            eff_dst,
            wm_payload,
            key=key,
            mode=resolved_mode,
        )

    assert text is not None
    if resolved_mode in ("auto", "unicode_zw"):
        effective = wm_payload.with_carrier("unicode_zw")
        watermarked_text = weave_text_watermark(text, effective, key=key)
        actual_mode = "unicode_zw"
    elif resolved_mode == "csv":
        effective = wm_payload.with_carrier("unicode_zw")
        watermarked_text = weave_csv_watermark(text, effective, key=key)
        actual_mode = "csv"
    elif resolved_mode == "html":
        effective = wm_payload.with_carrier("struct_seal")
        watermarked_text = embed_html_watermark(text, wm_payload, key=key)
        actual_mode = "html"
    elif resolved_mode == "xml":
        effective = wm_payload.with_carrier("struct_seal")
        watermarked_text = embed_xml_watermark(text, effective, key=key)
        actual_mode = "xml"
    elif resolved_mode == "struct_seal":
        effective = wm_payload.with_carrier("struct_seal")
        parsed = json.loads(text)
        if not isinstance(parsed, Mapping):
            raise ValueError("Structured JSON watermark requires a top-level JSON object.")
        watermarked_text = dumps_canonical(
            seal_structured_dict(parsed, effective, key=key),
            pretty=True,
        )
        actual_mode = "struct_seal"
    else:
        raise ValueError(
            f"Mode {mode!r} requires a binary file ('src_path'); inline 'text' supports "
            "auto, unicode_zw, csv, html, xml, or struct_seal."
        )

    return {
        "ok": True,
        "mode": actual_mode,
        "carrier": effective.carrier,
        "seal": encode_payload_seal(effective, key=key),
        "payload": effective.to_dict(),
        "watermarked_text": watermarked_text,
    }


def run_watermark_extract(
    *,
    path: Path | str | None = None,
    text: str | None = None,
    require_valid_mac: bool = True,
    key: str | bytes | None = None,
) -> dict[str, Any]:
    """Blindly detect, decode, and verify an `EPWM v1` watermark from a file or inline text."""
    if path is not None and text is not None:
        raise ValueError("Provide either 'path' or 'text', not both.")
    if path is None and text is None:
        raise ValueError("Provide either 'path' or 'text' to extract a watermark.")

    detail: dict[str, Any]
    if path is not None:
        target_path = Path(path)
        if not target_path.is_file():
            raise FileNotFoundError(f"Watermark target file not found: {target_path}")
        raw_head = target_path.read_bytes()[:8]
        wm = extract_watermark(target_path, key=key, require_valid_mac=require_valid_mac)
        detail = {
            "source": "file",
            "suffix": target_path.suffix.lower(),
        }
        if raw_head.startswith(ZIP_SIGNATURES) or target_path.suffix.lower() in (".zip", ".eext"):
            with contextlib.suppress(Exception):
                layers = extract_zip_watermarks(
                    target_path, key=key, require_valid_mac=require_valid_mac
                )
                detail["layers"] = {k: v.to_dict() for k, v in layers.items()}
    else:
        assert text is not None
        wm = extract_watermark(
            text.encode("utf-8"),
            key=key,
            require_valid_mac=require_valid_mac,
        )
        detail = {
            "source": "text",
            "chars": len(text),
        }

    found = wm is not None
    verified = bool(wm is not None and wm.mac_valid)
    if wm is not None:
        detail["carrier"] = wm.carrier
        detail["surface"] = wm.surface
        detail["mac_valid"] = wm.mac_valid

    return {
        "ok": True,
        "found": found,
        "verified": verified,
        "payload": wm.to_dict() if wm is not None else None,
        "detail": detail,
    }


__all__ = [
    "WATERMARK_OUTPUT_SUFFIXES",
    "compute_board_snapshot_fingerprint",
    "mint_runtime_board_ref",
    "resolve_board_path_from_selectors",
    "resolve_effective_repo_root",
    "resolve_runtime_board_record",
    "run_mcp_vcs_commit",
    "run_mcp_vcs_diff",
    "run_mcp_vcs_lock",
    "run_mcp_vcs_locks",
    "run_mcp_vcs_log",
    "run_mcp_vcs_status",
    "run_mcp_vcs_unlock",
    "run_vcs_commit",
    "run_vcs_diff",
    "run_vcs_lock",
    "run_vcs_log",
    "run_vcs_status",
    "run_watermark_embed",
    "run_watermark_extract",
    "validate_output_path",
]
