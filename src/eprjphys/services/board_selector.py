"""Canonical board selector resolution shared across MCP routers and domain services.

Single source of truth for:
- lifespan-scoped `HandleStore` lookup (zero module-level mutable singletons),
- `c_*` `board_ref` resolution and stale snapshot fingerprint validation,
- `.eprj3` file-to-parent-directory path equivalence,
- `board_token` resolution via the active `BridgeServer`,
- race-free live JLC EDA panel resolution via `bound_live_snapshot`.
"""

from __future__ import annotations

import contextlib
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from eprjphys import pipeline
from eprjphys.orchestration.handle_store import HandleRecord, HandleStore, HandleStoreError
from eprjphys.orchestration.project_cache import Project, read_project
from eprjphys.services.board_service import compute_board_snapshot_fingerprint
from eprjphys.services.board_snapshot import (
    _cached_board_entry,
    _require_bridge,
    bound_live_snapshot,
)
from eprjphys.services.runtime_contracts import (
    RuntimeContextProtocol as McpRuntimeContext,
)
from eprjphys.services.runtime_contracts import (
    ServiceError as McpToolError,
)

FALLBACK_HANDLES_ATTR: str = "_eprjphys_fallback_handle_store"
_FALLBACK_HANDLES_ATTR: str = FALLBACK_HANDLES_ATTR


@dataclass(slots=True)
class ResolvedBoardSource:
    """Resolved board filesystem path, optional multi-PCB index, and cached `Project`."""

    board_path: Path
    pcb_index: int | None = None
    project: Project | None = None
    from_handle: str | None = None


def get_runtime_handle_store(runtime: McpRuntimeContext | None) -> HandleStore:
    """Return the lifespan-scoped `HandleStore` attached to `runtime` (zero module globals)."""
    if runtime is None:
        return HandleStore()
    handles = getattr(runtime, "handles", None)
    if isinstance(handles, HandleStore):
        return handles
    carrier: Any = getattr(runtime, "artifacts", None)
    if carrier is None:
        carrier = runtime
    existing = getattr(carrier, _FALLBACK_HANDLES_ATTR, None)
    if isinstance(existing, HandleStore):
        return existing
    created = HandleStore()
    with contextlib.suppress(AttributeError, TypeError):
        setattr(carrier, _FALLBACK_HANDLES_ATTR, created)
    return created


def paths_match_board_handle(explicit_path: Path, handle_path: Path) -> bool:
    """Return True if `explicit_path` matches `handle_path` or is a `.eprj3` file inside it."""
    given_resolved = explicit_path.resolve()
    rec_resolved = handle_path.resolve()
    if given_resolved == rec_resolved:
        return True
    return (
        given_resolved.is_file()
        and given_resolved.suffix.lower() == ".eprj3"
        and given_resolved.parent == rec_resolved
    )


def validate_board_handle_snapshot(
    record: HandleRecord,
    board_path: Path,
    *,
    handle_ref: str,
    pcb_index: int | None = None,
    indexed: bool = False,
    field_prefix: str = "",
    refresh: bool = True,
) -> Project | None:
    """Verify that the board snapshot bound to `record` still matches disk contents."""
    path_field = f"`{field_prefix}board_path`"
    ref_field = f"`{field_prefix}board_ref`"
    metadata = record.metadata if isinstance(record.metadata, Mapping) else {}
    expected_fp = record.fingerprint or metadata.get("board_fingerprint")
    loaded_proj: Project | None = None
    if not indexed and expected_fp is None:
        return None

    try:
        if indexed:
            loaded_proj = read_project(board_path, pcb_index)
            current_fp: str | None = loaded_proj.handle_revision
            alt_fp: str | None = current_fp
            if expected_fp is not None and expected_fp != current_fp:
                with contextlib.suppress(OSError, ValueError, zipfile.BadZipFile):
                    alt_fp = compute_board_snapshot_fingerprint(
                        board_path,
                        pcb_index=pcb_index,
                        refresh=refresh,
                    )
        else:
            if not board_path.exists():
                raise FileNotFoundError(board_path)
            current_fp = compute_board_snapshot_fingerprint(
                board_path,
                pcb_index=pcb_index,
                refresh=refresh,
            )
            if current_fp is None:
                raise FileNotFoundError(board_path)
            alt_fp = current_fp
            if expected_fp is not None and expected_fp != current_fp:
                with contextlib.suppress(OSError, ValueError, zipfile.BadZipFile):
                    alt_fp = read_project(board_path, pcb_index).handle_revision
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise McpToolError(
            f"Board snapshot bound to {ref_field} can no longer be loaded from disk.",
            error_code="HANDLE_CONFLICT",
            recovery_hints=[f"Re-run with {path_field} pointing to the saved board."],
            retry_safe=False,
            details={"handle": handle_ref, "reason": "stale_board_snapshot"},
        ) from exc

    if expected_fp is not None and expected_fp not in (current_fp, alt_fp):
        raise McpToolError(
            f"Board geometry or BOM changed on disk since {ref_field} was issued.",
            error_code="HANDLE_CONFLICT",
            recovery_hints=[
                f"Re-read the updated board using {path_field} instead of {ref_field}.",
            ],
            retry_safe=False,
            details={"handle": handle_ref, "reason": "stale_board_snapshot"},
        )
    return loaded_proj


def resolve_board_handle_record(
    runtime: McpRuntimeContext | None,
    board_ref: str,
    *,
    field_prefix: str = "",
    verify_snapshot: bool = False,
    pcb_index: int | None = None,
    refresh: bool = True,
) -> HandleRecord:
    """Resolve a `c_*` board handle on `runtime` into its `HandleRecord`."""
    clean_ref = (board_ref or "").strip()
    resolver = getattr(runtime, "resolve_board_ref", None) if runtime is not None else None
    try:
        if callable(resolver):
            record: HandleRecord = resolver(clean_ref)
        else:
            record = get_runtime_handle_store(runtime).resolve(clean_ref, expected_prefix="c")
    except HandleStoreError as exc:
        details: dict[str, Any] = dict(exc.details)
        if exc.handle is not None:
            details["handle"] = exc.handle
        raise McpToolError(
            exc.message,
            error_code=exc.code,
            recovery_hints=[
                f"Pass `{field_prefix}board_path` or use `eprjphys_board_validate` to get "
                f"a fresh handle for `{field_prefix}board_ref`.",
            ],
            retry_safe=False,
            details=details or None,
        ) from exc

    if verify_snapshot:
        raw_path = record.payload.get("board_path")
        if isinstance(raw_path, (str, Path)) and str(raw_path).strip():
            eff_pcb = pcb_index if pcb_index is not None else record.payload.get("pcb_index")
            validate_board_handle_snapshot(
                record,
                Path(raw_path).resolve(),
                handle_ref=clean_ref,
                pcb_index=eff_pcb if isinstance(eff_pcb, int) else None,
                indexed=False,
                field_prefix=field_prefix,
                refresh=refresh,
            )
    return record


def _extract_managed_board_path(entry: Any, *, board_token: str | None = None) -> Path:
    managed_path = getattr(entry, "managed_board_path", None)
    if isinstance(managed_path, (str, Path)) and str(managed_path).strip():
        resolved = Path(managed_path).resolve()
        if resolved.exists():
            return resolved
    label = f" {board_token!r}" if board_token else ""
    raise McpToolError(
        f"Synchronized board{label} has no managed workspace file on disk.",
        error_code="BOARD_NOT_FOUND",
        recovery_hints=[
            "Re-synchronize the board with `eprjphys_workbench_sync`.",
        ],
    )


def resolve_board_token_path(
    runtime: McpRuntimeContext | None,
    board_token: str,
    *,
    field_prefix: str = "",
) -> Path:
    """Resolve a synchronized `board_token` to its managed board file on disk."""
    clean_tok = (board_token or "").strip()
    bridge = _require_bridge(runtime, action=f"{field_prefix}board_token")
    board_cache = getattr(bridge, "board_cache", None)
    entry: Any = None
    if board_cache is not None and callable(getattr(board_cache, "latest", None)):
        entry = _cached_board_entry(bridge, board_token=clean_tok)
    else:
        if board_cache is not None and callable(getattr(board_cache, "get", None)):
            entry = board_cache.get(clean_tok)
        if entry is None:
            raw_map = getattr(bridge, "_board_cache", None)
            if isinstance(raw_map, Mapping):
                entry = raw_map.get(clean_tok)
        if entry is None:
            raise McpToolError(
                f"No synchronized PCB found for {field_prefix}board_token {clean_tok!r}.",
                error_code="BOARD_NOT_FOUND",
                recovery_hints=[
                    "Call `eprjphys_workbench_sync` to synchronize the active PCB first.",
                ],
            )
    return _extract_managed_board_path(entry, board_token=clean_tok)


def resolve_live_panel_board_path(
    runtime: McpRuntimeContext | None,
    *,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
) -> Path | None:
    """Resolve a live JLC EDA panel target via one atomic `panel_mailbox.peers` snapshot."""
    bridge = _require_bridge(runtime, action="bound_board")
    if (
        getattr(bridge, "lease_manager", None) is None
        or getattr(bridge, "panel_mailbox", None) is None
    ):
        return None
    _, entry = bound_live_snapshot(
        runtime,
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
    )
    return _extract_managed_board_path(entry, board_token=getattr(entry, "board_token", None))


def _paths_match_token(token_path: Path, target_path: Path) -> bool:
    """Return True if `token_path` and `target_path` refer to the same board or `.eprj3` project."""
    return paths_match_board_handle(token_path, target_path) or paths_match_board_handle(
        target_path, token_path
    )


def _reconcile_board_token(
    runtime: McpRuntimeContext | None,
    clean_tok: str,
    target_path: Path,
    *,
    field_prefix: str = "",
    handle_ref: str | None = None,
    record: HandleRecord | None = None,
) -> None:
    """Verify that `clean_tok` resolves to `target_path` (and matches `workspace_token` metadata)."""
    path_field = f"`{field_prefix}board_path`"
    ref_field = f"`{field_prefix}board_ref`"
    token_field = f"`{field_prefix}board_token`"

    if record is not None and handle_ref is not None:
        metadata = record.metadata if isinstance(record.metadata, Mapping) else {}
        raw_ws_tok = metadata.get("workspace_token")
        rec_ws_tok = (
            raw_ws_tok.strip() if isinstance(raw_ws_tok, str) and raw_ws_tok.strip() else None
        )
        if rec_ws_tok is not None and clean_tok != rec_ws_tok:
            raise McpToolError(
                f"Explicit {token_field} {clean_tok!r} disagrees with {ref_field} {handle_ref!r}.",
                error_code="HANDLE_CONFLICT",
                recovery_hints=[
                    f"Pass {ref_field} alone or supply the matching {token_field}.",
                ],
                retry_safe=False,
                details={
                    "handle": handle_ref,
                    "reason": "board_token_conflict",
                    "handle_workspace_token": rec_ws_tok,
                    "provided_board_token": clean_tok,
                },
            )

    tok_path = resolve_board_token_path(runtime, clean_tok, field_prefix=field_prefix)
    if not _paths_match_token(tok_path, target_path):
        if handle_ref is not None:
            raise McpToolError(
                f"Explicit {token_field} {clean_tok!r} disagrees with {ref_field} {handle_ref!r}.",
                error_code="HANDLE_CONFLICT",
                recovery_hints=[
                    f"Pass {ref_field} alone or supply the matching {token_field}.",
                ],
                retry_safe=False,
                details={
                    "handle": handle_ref,
                    "reason": "board_token_conflict",
                    "handle_board_path": str(target_path.resolve()),
                    "token_board_path": str(tok_path),
                    "provided_board_token": clean_tok,
                },
            )
        raise McpToolError(
            f"Explicit {token_field} {clean_tok!r} disagrees with {path_field}.",
            error_code="HANDLE_CONFLICT",
            recovery_hints=[
                f"Pass {path_field} alone or supply the matching {token_field}.",
            ],
            retry_safe=False,
            details={
                "reason": "board_token_conflict",
                "provided_board_path": str(target_path.resolve()),
                "token_board_path": str(tok_path),
                "provided_board_token": clean_tok,
            },
        )


def resolve_board_source(
    runtime: McpRuntimeContext | None,
    *,
    board_path: str | Path | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    pcb_index: int | None = None,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
    indexed: bool = False,
    supports_pcb_index: bool = True,
    allow_live_panel: bool = False,
    invalidate_fresh_path: bool = False,
    resolve_explicit_path: bool = False,
    verify_snapshot: bool = True,
    required: bool = True,
    field_prefix: Literal["", "before_", "after_"] = "",
) -> ResolvedBoardSource | None:
    """Resolve `(board_path, pcb_index, project)` from handle, path, token, or live panel."""
    clean_path = (
        str(board_path).strip()
        if isinstance(board_path, (str, Path)) and str(board_path).strip()
        else None
    )
    clean_ref = board_ref.strip() if isinstance(board_ref, str) and board_ref.strip() else None
    clean_tok = (
        board_token.strip() if isinstance(board_token, str) and board_token.strip() else None
    )

    path_field = f"`{field_prefix}board_path`"
    ref_field = f"`{field_prefix}board_ref`"

    if clean_ref is not None:
        record = resolve_board_handle_record(
            runtime,
            clean_ref,
            field_prefix=field_prefix,
            verify_snapshot=False,
        )
        raw_rec_path = record.payload.get("board_path")
        if not isinstance(raw_rec_path, (str, Path)) or not str(raw_rec_path).strip():
            raise McpToolError(
                f"Handle {clean_ref!r} does not contain a valid board_path.",
                error_code="HANDLE_CONFLICT",
                retry_safe=False,
                details={"handle": clean_ref},
            )
        rec_path = Path(raw_rec_path).resolve()
        if clean_path is not None:
            given_resolved = Path(clean_path).resolve()
            if not paths_match_board_handle(given_resolved, rec_path):
                raise McpToolError(
                    f"Explicit {path_field} disagrees with {ref_field} {clean_ref!r}.",
                    error_code="HANDLE_CONFLICT",
                    recovery_hints=[
                        f"Pass {ref_field} alone or use {path_field} to load a new board.",
                    ],
                    retry_safe=False,
                    details={
                        "handle": clean_ref,
                        "handle_board_path": str(rec_path),
                        "provided_board_path": str(given_resolved),
                    },
                )
        if clean_tok is not None:
            _reconcile_board_token(
                runtime,
                clean_tok,
                rec_path,
                field_prefix=field_prefix,
                handle_ref=clean_ref,
                record=record,
            )

        rec_pcb_index = record.payload.get("pcb_index")
        if (
            pcb_index is not None
            and rec_pcb_index is not None
            and int(pcb_index) != int(rec_pcb_index)
        ):
            raise McpToolError(
                f"Explicit `pcb_index={pcb_index}` conflicts with {ref_field} {clean_ref!r} "
                f"(bound to pcb_index={rec_pcb_index}).",
                error_code="HANDLE_CONFLICT",
                retry_safe=False,
                details={"handle": clean_ref},
            )
        eff_pcb_index: int | None = (
            pcb_index
            if pcb_index is not None
            else (rec_pcb_index if isinstance(rec_pcb_index, int) else None)
        )

        if eff_pcb_index is not None and not supports_pcb_index:
            proj_check = read_project(rec_path, eff_pcb_index)
            if proj_check.pcb_index is not None:
                raise McpToolError(
                    "This tool requires a single-PCB export and cannot preserve a multi-PCB "
                    "`pcb_index` selection.",
                    error_code="HANDLE_CONFLICT",
                    recovery_hints=[
                        "Export the selected PCB as a standalone `.epro2` or `.epcb2` file.",
                    ],
                    retry_safe=False,
                    details={"handle": clean_ref, "reason": "unsupported_pcb_scope"},
                )
            eff_pcb_index = None

        loaded_proj: Project | None = None
        if indexed or verify_snapshot:
            loaded_proj = validate_board_handle_snapshot(
                record,
                rec_path,
                handle_ref=clean_ref,
                pcb_index=eff_pcb_index,
                indexed=indexed,
                field_prefix=field_prefix,
            )

        return ResolvedBoardSource(
            board_path=rec_path,
            pcb_index=eff_pcb_index,
            project=loaded_proj,
            from_handle=clean_ref,
        )

    if clean_path is not None:
        raw_p = Path(clean_path).resolve() if resolve_explicit_path else Path(clean_path)
        if clean_tok is not None:
            _reconcile_board_token(
                runtime,
                clean_tok,
                raw_p,
                field_prefix=field_prefix,
            )
        if invalidate_fresh_path and raw_p.exists():
            pipeline.invalidate_board_cache(raw_p)
        loaded_proj = read_project(raw_p, pcb_index) if indexed else None
        eff_pcb = loaded_proj.pcb_index if loaded_proj is not None else pcb_index
        return ResolvedBoardSource(
            board_path=raw_p,
            pcb_index=eff_pcb,
            project=loaded_proj,
        )

    if clean_tok is not None:
        tok_path = resolve_board_token_path(runtime, clean_tok, field_prefix=field_prefix)
        loaded_proj = read_project(tok_path, pcb_index) if indexed else None
        eff_pcb = loaded_proj.pcb_index if loaded_proj is not None else pcb_index
        return ResolvedBoardSource(
            board_path=tok_path,
            pcb_index=eff_pcb,
            project=loaded_proj,
        )

    if allow_live_panel and (target_client_id or target_document_uuid):
        live_path = resolve_live_panel_board_path(
            runtime,
            target_client_id=target_client_id,
            target_document_uuid=target_document_uuid,
        )
        if live_path is not None:
            loaded_proj = read_project(live_path, pcb_index) if indexed else None
            eff_pcb = loaded_proj.pcb_index if loaded_proj is not None else pcb_index
            return ResolvedBoardSource(
                board_path=live_path,
                pcb_index=eff_pcb,
                project=loaded_proj,
            )

    if not required:
        return None

    choices = [path_field, ref_field]
    if field_prefix != "after_":
        choices.append(f"`{field_prefix}board_token`")
    raise McpToolError(
        "Missing board input: provide one of " + ", ".join(choices) + ".",
        error_code="INVALID_ARGUMENT",
        recovery_hints=[
            f"Pass {path_field} to a saved .epro2, .eprj3 or project directory.",
            f"Or pass {ref_field} with a c_* handle from a prior tool call.",
        ],
    )


__all__ = [
    "FALLBACK_HANDLES_ATTR",
    "ResolvedBoardSource",
    "get_runtime_handle_store",
    "paths_match_board_handle",
    "resolve_board_handle_record",
    "resolve_board_source",
    "resolve_board_token_path",
    "resolve_live_panel_board_path",
    "validate_board_handle_snapshot",
]
