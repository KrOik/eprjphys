"""Declarative MCP v2 `DomainRouter` for the `board` domain (7 canonical tools).

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

import contextlib
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mcp.types as types

from eprjphys import pipeline
from eprjphys.core.ir import BoardGeometry
from eprjphys.mcp.artifacts import ArtifactNotFoundError
from eprjphys.mcp.context import PCB_PROBES_PROFILE, STANDARD_PROFILE, McpRuntimeContext
from eprjphys.mcp.handle_store import HandleRecord, HandleStore, HandleStoreError
from eprjphys.mcp.middleware import McpToolError, ToolCallContext
from eprjphys.mcp.project_cache import Project, read_project
from eprjphys.mcp.resources import cache_board_geometry_resources
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.board import (
    BoardContrastRequest,
    BoardContrastResponse,
    BoardHazardsRequest,
    BoardNeighborhoodRequest,
    BoardNeighborhoodResponse,
    BoardPinoutRequest,
    BoardPinoutResponse,
    BoardReadinessRequest,
    BoardSanityRequest,
    BoardSanityResponse,
    BoardStudyResponse,
    BoardTopologyRequest,
    BoardTopologyResponse,
)
from eprjphys.mcp.schemas.common import decode_offset_cursor, encode_offset_cursor
from eprjphys.services.board_service import (
    compute_board_snapshot_fingerprint,
    load_board_for_scope,
    run_board_contrast,
    run_board_hazards,
    run_board_neighborhood,
    run_board_pinout,
    run_board_readiness,
    run_board_sanity,
    run_board_topology,
    validate_output_path,
)

_FALLBACK_HANDLES_ATTR: str = "_eprjphys_fallback_handle_store"
_ARTIFACT_URI_PREFIX: str = "eprjphys://artifacts/"


@dataclass(slots=True)
class ResolvedBoardSource:
    """Resolved board filesystem path, optional multi-PCB index, and cached `Project`."""

    board_path: Path
    pcb_index: int | None = None
    project: Project | None = None
    from_handle: str | None = None


def get_runtime_handle_store(runtime: McpRuntimeContext) -> HandleStore:
    """Return `runtime.handles` (or an instance-scoped fallback on `runtime.artifacts`)."""
    handles = getattr(runtime, "handles", None)
    if isinstance(handles, HandleStore):
        return handles
    existing = getattr(runtime.artifacts, _FALLBACK_HANDLES_ATTR, None)
    if isinstance(existing, HandleStore):
        return existing
    created = HandleStore()
    setattr(runtime.artifacts, _FALLBACK_HANDLES_ATTR, created)
    return created


def enforce_pcb_probes_profile_guards(
    runtime: McpRuntimeContext,
    *,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
    out_path: str | None = None,
) -> None:
    """Enforce read-only offline restrictions when `--profile pcb-probes` is active."""
    if runtime.profile != PCB_PROBES_PROFILE:
        return
    forbidden: list[str] = []
    if out_path is not None:
        forbidden.append("out_path")
    if target_client_id is not None:
        forbidden.append("target_client_id")
    if target_document_uuid is not None:
        forbidden.append("target_document_uuid")
    if forbidden:
        raise McpToolError(
            f"Parameter(s) {', '.join(forbidden)} are disabled in the read-only "
            f"'{PCB_PROBES_PROFILE}' profile.",
            error_code="PROFILE_RESTRICTED",
            recovery_hints=[
                "Omit export/live-target fields in pcb-probes mode, or connect to the standard "
                "/mcp profile.",
            ],
        )


def resolve_board_handle_record(runtime: McpRuntimeContext, board_ref: str) -> HandleRecord:
    """Resolve a `c_*` board handle on `runtime` into its `HandleRecord`."""
    clean_ref = (board_ref or "").strip()
    resolver = getattr(runtime, "resolve_board_ref", None)
    try:
        if callable(resolver):
            return resolver(clean_ref)
        return get_runtime_handle_store(runtime).resolve(clean_ref, expected_prefix="c")
    except HandleStoreError as exc:
        raise McpToolError(
            exc.message,
            error_code=exc.code,
            recovery_hints=[
                "Pass `board_path` or run `eprjphys_board_sanity` to obtain a fresh `board_ref`.",
            ],
            details={"handle": exc.handle, **exc.details},
        ) from exc


def _resolve_board_token_path(runtime: McpRuntimeContext, board_token: str) -> Path:
    bridge = runtime.bridge_server
    if bridge is None:
        raise McpToolError(
            "`board_token` resolution requires an attached BridgeServer daemon.",
            error_code="BRIDGE_OFFLINE",
            recovery_hints=[
                "Pass `board_path` in standalone mode, or connect via `eprjphys mcp stdio`.",
            ],
        )
    board_cache = getattr(bridge, "board_cache", None)
    entry: Any = None
    if board_cache is not None:
        getter = getattr(board_cache, "latest", None)
        if callable(getter):
            entry = getter(board_token=board_token)
        elif callable(getattr(board_cache, "get", None)):
            entry = board_cache.get(board_token)
    if entry is None:
        raw_map = getattr(bridge, "_board_cache", None)
        if isinstance(raw_map, Mapping):
            entry = raw_map.get(board_token)
    if entry is None:
        raise McpToolError(
            f"No synchronized PCB found for board_token {board_token!r}.",
            error_code="BOARD_NOT_FOUND",
            recovery_hints=[
                "Call `eprjphys_workbench_mirror` to synchronize the active PCB first.",
            ],
        )
    managed_path = getattr(entry, "managed_board_path", None)
    if isinstance(managed_path, (str, Path)) and str(managed_path).strip():
        resolved = Path(managed_path)
        if resolved.exists():
            return resolved
    raise McpToolError(
        f"Synchronized board {board_token!r} has no managed workspace file on disk.",
        error_code="BOARD_NOT_FOUND",
        recovery_hints=[
            "Re-synchronize the board with `eprjphys_workbench_mirror`.",
        ],
    )


def _resolve_live_bound_board_path(
    runtime: McpRuntimeContext,
    *,
    target_client_id: str | None,
    target_document_uuid: str | None,
) -> Path | None:
    bridge = runtime.bridge_server
    if bridge is None:
        raise McpToolError(
            "Live panel target selectors require an attached BridgeServer daemon.",
            error_code="BRIDGE_OFFLINE",
            recovery_hints=[
                "Pass `board_path` for offline analysis or connect through the shared daemon.",
            ],
        )
    lease_mgr = getattr(bridge, "lease_manager", None)
    mailbox = getattr(bridge, "panel_mailbox", None)
    if lease_mgr is None or mailbox is None:
        return None
    peer, _, _ = lease_mgr.resolve_target(
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
    )
    for panel in mailbox.peers(lease_mgr):
        if isinstance(panel, Mapping) and panel.get("client_id") == peer.client_id:
            tok = panel.get("board_token")
            if isinstance(tok, str) and tok.strip():
                return _resolve_board_token_path(runtime, tok.strip())
    raise McpToolError(
        "Selected JLC EDA panel has not been synchronized yet.",
        error_code="BOARD_NOT_SYNCHRONIZED",
        recovery_hints=[
            "Synchronize the selected PCB with `eprjphys_workbench_mirror` first.",
        ],
    )


def resolve_request_board_source(
    runtime: McpRuntimeContext,
    *,
    board_path: str | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    pcb_index: int | None = None,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
    indexed: bool = False,
    supports_pcb_index: bool = False,
    allow_live_bound: bool = False,
    invalidate_fresh_path: bool = False,
) -> ResolvedBoardSource:
    """Resolve `(board_path, pcb_index, project)` from handle, path, or vault token."""
    clean_path = board_path.strip() if isinstance(board_path, str) and board_path.strip() else None
    clean_ref = board_ref.strip() if isinstance(board_ref, str) and board_ref.strip() else None
    clean_tok = (
        board_token.strip() if isinstance(board_token, str) and board_token.strip() else None
    )

    if clean_ref is not None:
        record = resolve_board_handle_record(runtime, clean_ref)
        raw_rec_path = record.payload.get("board_path")
        if not isinstance(raw_rec_path, str) or not raw_rec_path.strip():
            raise McpToolError(
                f"Handle {clean_ref!r} does not contain a valid board_path.",
                error_code="HANDLE_CONFLICT",
                details={"handle": clean_ref},
            )
        rec_path = Path(raw_rec_path).resolve()
        if clean_path is not None:
            given_resolved = Path(clean_path).resolve()
            if given_resolved != rec_path and not (
                given_resolved.is_file()
                and given_resolved.suffix.lower() == ".eprj3"
                and given_resolved.parent == rec_path
            ):
                raise McpToolError(
                    f"Explicit `board_path` disagrees with `board_ref` {clean_ref!r}.",
                    error_code="HANDLE_CONFLICT",
                    recovery_hints=[
                        "Pass `board_ref` alone, or pass `board_path` alone to load a new board.",
                    ],
                    details={"handle": clean_ref},
                )

        rec_pcb_index = record.payload.get("pcb_index")
        if pcb_index is not None and rec_pcb_index is not None and pcb_index != rec_pcb_index:
            raise McpToolError(
                f"Explicit `pcb_index={pcb_index}` conflicts with `board_ref` {clean_ref!r} "
                f"(bound to pcb_index={rec_pcb_index}).",
                error_code="HANDLE_CONFLICT",
                details={"handle": clean_ref},
            )
        eff_pcb_index = pcb_index if pcb_index is not None else rec_pcb_index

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
                    details={"handle": clean_ref, "reason": "unsupported_pcb_scope"},
                )
            eff_pcb_index = None

        expected_fp = record.fingerprint or record.metadata.get("board_fingerprint")
        loaded_proj: Project | None = None
        if indexed or expected_fp is not None:
            try:
                if indexed:
                    loaded_proj = read_project(rec_path, eff_pcb_index)
                    current_fp = loaded_proj.handle_revision
                    alt_fp = current_fp
                    if expected_fp is not None and expected_fp != current_fp:
                        with contextlib.suppress(ValueError, FileNotFoundError):
                            alt_fp = compute_board_snapshot_fingerprint(rec_path, refresh=True)
                else:
                    current_fp = compute_board_snapshot_fingerprint(
                        rec_path,
                        pcb_index=eff_pcb_index,
                        refresh=True,
                    )
                    alt_fp = (
                        read_project(rec_path, eff_pcb_index).handle_revision
                        if expected_fp is not None and expected_fp != current_fp
                        else current_fp
                    )
            except (OSError, ValueError, zipfile.BadZipFile) as exc:
                raise McpToolError(
                    "Board snapshot bound to `board_ref` can no longer be loaded from disk.",
                    error_code="HANDLE_CONFLICT",
                    recovery_hints=["Re-run with `board_path` pointing to the saved board."],
                    details={"handle": clean_ref, "reason": "stale_board_snapshot"},
                ) from exc

            if expected_fp is not None and expected_fp not in (current_fp, alt_fp):
                raise McpToolError(
                    "Board geometry or BOM changed on disk since `board_ref` was issued.",
                    error_code="HANDLE_CONFLICT",
                    recovery_hints=[
                        "Re-read the updated board by passing `board_path` instead of the stale "
                        "`board_ref`.",
                    ],
                    details={"handle": clean_ref, "reason": "stale_board_snapshot"},
                )

        return ResolvedBoardSource(
            board_path=rec_path,
            pcb_index=eff_pcb_index,
            project=loaded_proj,
            from_handle=clean_ref,
        )

    if clean_path is not None:
        raw_p = Path(clean_path)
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
        tok_path = _resolve_board_token_path(runtime, clean_tok)
        loaded_proj = read_project(tok_path, pcb_index) if indexed else None
        eff_pcb = loaded_proj.pcb_index if loaded_proj is not None else pcb_index
        return ResolvedBoardSource(
            board_path=tok_path,
            pcb_index=eff_pcb,
            project=loaded_proj,
        )

    if allow_live_bound and (target_client_id or target_document_uuid):
        live_path = _resolve_live_bound_board_path(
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

    raise McpToolError(
        "Missing board input: provide one of `board_path`, `board_ref`, or `board_token`.",
        error_code="INVALID_ARGUMENT",
        recovery_hints=[
            "Pass `board_path` to a saved `.epro2`, `.eprj3`, directory, or `.kicad_pcb`.",
            "Or pass `board_ref` (`c_*`) returned by a prior tool call.",
        ],
    )


def resolve_after_board_project(
    runtime: McpRuntimeContext,
    *,
    after_board_path: str | None,
    after_board_ref: str | None,
    after_pcb_index: int | None,
) -> Project | None:
    """Resolve optional `after_board_ref` or `after_board_path` for differential probes."""
    clean_after_ref = (
        after_board_ref.strip()
        if isinstance(after_board_ref, str) and after_board_ref.strip()
        else None
    )
    clean_after_path = (
        after_board_path.strip()
        if isinstance(after_board_path, str) and after_board_path.strip()
        else None
    )
    if clean_after_ref is None:
        return None
    if clean_after_path is not None or after_pcb_index is not None:
        raise McpToolError(
            "Use `after_board_ref` alone without `after_board_path` or `after_pcb_index`.",
            error_code="HANDLE_CONFLICT",
            details={"handle": clean_after_ref, "reason": "multiple_after_selectors"},
        )
    resolved = resolve_request_board_source(
        runtime,
        board_ref=clean_after_ref,
        indexed=True,
        supports_pcb_index=True,
    )
    return resolved.project or read_project(resolved.board_path, resolved.pcb_index)


def mint_and_cache_board_ref(
    runtime: McpRuntimeContext,
    board_path: Path,
    *,
    pcb_index: int | None = None,
    board_name: str = "",
    board: BoardGeometry | None = None,
    fingerprint: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    force_cache: bool = False,
) -> str:
    """Mint or reuse a `c_*` `board_ref` and populate `eprjphys://boards/{board_ref}/...`."""
    resolved = board_path.resolve()
    eff_name = board_name or (board.name if board is not None else resolved.name)
    fp = fingerprint
    if fp is None:
        with contextlib.suppress(Exception):
            fp = compute_board_snapshot_fingerprint(resolved, pcb_index=pcb_index)

    meta: dict[str, Any] = {"board_name": eff_name}
    if fp is not None:
        meta["board_fingerprint"] = fp
    if metadata:
        meta.update(metadata)

    minter = getattr(runtime, "mint_board_ref", None)
    handles = get_runtime_handle_store(runtime)
    resolved_str = str(resolved)
    key = {"board_path": resolved_str, "pcb_index": pcb_index}
    payload = {
        "board_path": resolved_str,
        "pcb_index": pcb_index,
        "board_name": eff_name,
    }

    try:
        if callable(minter):
            board_ref = minter(
                resolved,
                pcb_index=pcb_index,
                board_name=eff_name,
                fingerprint=fp,
                metadata=meta,
            )
        else:
            board_ref = handles.register(
                key,
                prefix="c",
                payload=payload,
                fingerprint=fp,
                metadata=meta,
            )
    except HandleStoreError as exc:
        if exc.code == "HANDLE_CONFLICT" and exc.handle:
            handles.invalidate(exc.handle, reason="board_refreshed")
            if callable(minter):
                board_ref = minter(
                    resolved,
                    pcb_index=pcb_index,
                    board_name=eff_name,
                    fingerprint=fp,
                    metadata=meta,
                )
            else:
                board_ref = handles.register(
                    key,
                    prefix="c",
                    payload=payload,
                    fingerprint=fp,
                    metadata=meta,
                )
        else:
            raise

    if force_cache or runtime.artifacts.get_board_summary(board_ref) is None:
        target_board = board
        if target_board is None:
            with contextlib.suppress(Exception):
                target_board = load_board_for_scope(resolved, pcb_index=pcb_index)
        if isinstance(target_board, BoardGeometry):
            cache_board_geometry_resources(runtime.artifacts, board_ref, target_board)

    return board_ref


def resolve_cursor_offset(
    cursor: str | None,
    offset: int | None,
    *,
    scope: str,
) -> int:
    """Resolve 0-based page offset from opaque MCP `cursor` or explicit `offset`."""
    if cursor is not None and cursor.strip():
        decoded = decode_offset_cursor(cursor, expected_scope=scope)
        if offset is not None and offset != decoded:
            raise McpToolError(
                f"Conflicting `cursor` (offset={decoded}) and `offset={offset}` parameters.",
                error_code="INVALID_ARGUMENT",
                recovery_hints=["Pass either `cursor` (from `nextCursor`) or `offset`, not both."],
            )
        return decoded
    return int(offset or 0)


def attach_next_cursor(result: dict[str, Any], *, scope: str) -> dict[str, Any]:
    """Attach standard MCP `nextCursor` whenever `result['page']['next_offset']` is present."""
    page = result.get("page") or result.get("page_info")
    if isinstance(page, Mapping):
        next_offset = page.get("next_offset")
        if isinstance(next_offset, int) and not isinstance(next_offset, bool) and next_offset >= 0:
            result["nextCursor"] = encode_offset_cursor(next_offset, scope=scope)
    return result


def _resolve_expected_prediction(
    runtime: McpRuntimeContext,
    req: BoardContrastRequest,
) -> dict[str, Any] | None:
    if req.expected_whatif_ref is not None and req.expected_delta is not None:
        raise ValueError("Specify either expected_whatif_ref or expected_delta, not both.")
    if req.expected_whatif_ref is not None:
        raw_ref = req.expected_whatif_ref.strip()
        if raw_ref.startswith(_ARTIFACT_URI_PREFIX):
            raw_ref = raw_ref[len(_ARTIFACT_URI_PREFIX) :].split("/", 1)[0]
        try:
            stored = runtime.artifacts.get_payload(raw_ref)
        except ArtifactNotFoundError as exc:
            raise McpToolError(
                f"Expected preview artifact {raw_ref!r} was not found or has expired.",
                error_code="ARTIFACT_NOT_FOUND",
                recovery_hints=[
                    "Re-run `eprjphys_remedy_whatif` or pass `expected_delta` directly.",
                ],
            ) from exc
        if not isinstance(stored, Mapping) or stored.get("mode") not in {
            "virtual_preview",
            "joint_synthesis",
            "dc_via_study",
        }:
            raise ValueError(
                "expected_whatif_ref must reference a virtual_preview, joint_synthesis, or "
                "dc_via_study result."
            )
        return dict(stored)
    if req.expected_delta is not None:
        return req.expected_delta.model_dump(exclude_none=True)
    return None


router = DomainRouter(domain="board", default_toolset="board")


@router.tool(
    "sanity",
    description=(
        "Validate JLC .eprj3/.epro2/.epcb2 or KiCad PCB geometry and stackup, or list built-in "
        "JLCPCB stackup presets. Returns a labeled PCB image and mm positions by default. "
        "Set include_image=false for numeric checks only."
    ),
    request_model=BoardSanityRequest,
    response_model=BoardSanityResponse,
    lane="normal",
    read_only=True,
)
def handle_board_sanity(
    req: BoardSanityRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any] | types.CallToolResult:
    if req.list_stackup_presets:
        out = run_board_sanity(
            None,
            list_presets=True,
            layer_count=req.layer_count,
        )
        return {"ok": True, **out}

    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        target_client_id=req.target_client_id,
        target_document_uuid=req.target_document_uuid,
        allow_live_bound=True,
        invalidate_fresh_path=(req.board_ref is None),
    )
    out = run_board_sanity(
        source.board_path,
        with_cli=req.with_cli,
        stackup_preset=req.stackup_preset,
    )
    board_obj = load_board_for_scope(source.board_path, pcb_index=source.pcb_index)
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        pcb_index=source.pcb_index,
        board_name=str(out.get("board_name") or source.board_path.name),
        board=board_obj,
        force_cache=True,
    )
    payload = {"ok": True, **out, "board_ref": board_ref}
    if req.include_image and board_obj is not None and out.get("valid_parse"):
        try:
            from eprjphys.mcp.board_image import illustrated_result

            return illustrated_result(payload, board_obj)
        except Exception:
            # A missing drawing backend or unsupported geometry cannot invalidate numeric checks.
            payload["layout_unavailable"] = "Request view=layout for rendering diagnostics."
    return payload


@router.tool(
    "readiness",
    description="Audit missing stackup, high-speed interface, and power-intent inputs on a PCB.",
    request_model=BoardReadinessRequest,
    response_model=BoardStudyResponse,
    lane="normal",
    read_only=True,
)
def handle_board_readiness(
    req: BoardReadinessRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
    )
    out = run_board_readiness(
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
    "hazards",
    description=(
        "Inspect copper pour necks, thin remnants, isolated islands, and same-net component "
        "bridges."
    ),
    request_model=BoardHazardsRequest,
    response_model=BoardStudyResponse,
    lane="normal",
    read_only=True,
)
def handle_board_hazards(
    req: BoardHazardsRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
    )
    out = run_board_hazards(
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
    "contrast",
    description=(
        "Recompute and compare two saved PCB revisions across power rails, return paths, and "
        "impedance."
    ),
    request_model=BoardContrastRequest,
    response_model=BoardContrastResponse,
    lane="normal",
    read_only=True,
)
def handle_board_contrast(
    req: BoardContrastRequest,
    runtime: McpRuntimeContext,
    call_ctx: ToolCallContext,
) -> dict[str, Any]:
    call_ctx.report_progress_sync(0.1, 1.0, "Resolving baseline and revised board snapshots")
    before_src = resolve_request_board_source(
        runtime,
        board_path=req.before_board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
    )
    after_src = resolve_request_board_source(
        runtime,
        board_path=req.after_board_path,
        board_ref=req.after_board_ref,
    )
    validated_md = (
        validate_output_path(
            req.out_markdown,
            allowed_suffixes=(".md", ".markdown"),
        )
        if req.out_markdown is not None
        else None
    )
    expected_pred = _resolve_expected_prediction(runtime, req)

    call_ctx.report_progress_sync(0.4, 1.0, "Comparing rails, return paths, and impedance")
    out = run_board_contrast(
        before_src.board_path,
        after_src.board_path,
        expected_prediction=expected_pred,
        intent_path=Path(req.intent_path) if req.intent_path else None,
        dx_mm=req.dx_mm,
        coupled=req.coupled,
        ambient_temp_c=req.ambient_temp_c,
        include_loop_gnd=req.include_loop_gnd,
        include_return_path=req.include_return_path,
        include_impedance=req.include_impedance,
        max_rails=req.max_rails,
        drop_regression_tol_mv=req.drop_regression_tol_mv,
        temp_regression_tol_c=req.temp_regression_tol_c,
        top_n=req.top_n,
        out_markdown=validated_md,
    )
    call_ctx.report_progress_sync(1.0, 1.0, "Board revision contrast complete")
    return {"ok": True, **out, "mode": "board_comparison"}


@router.tool(
    "topology",
    description=(
        "Inspect power trees, clock trees, and data-flow pathways across devices, rails, clocks, "
        "edges, or multi-hop paths."
    ),
    request_model=BoardTopologyRequest,
    response_model=BoardTopologyResponse,
    lane="normal",
    read_only=True,
)
def handle_board_topology(
    req: BoardTopologyRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    scope = f"board.topology:{req.view or 'summary'}:{req.domain or 'all'}"
    offset = resolve_cursor_offset(req.cursor, req.offset, scope=scope)
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        indexed=True,
        supports_pcb_index=True,
    )
    result, project, board = run_board_topology(
        source.board_path,
        pcb_index=source.pcb_index,
        project=source.project,
        columns=req.columns,
        domain=req.domain,
        view=req.view,
        offset=offset,
        from_ref=req.from_ref,
        to_ref=req.to_ref,
        net_filter=req.net_filter,
        max_hops=req.max_hops,
        limit=req.limit,
        include_power_in_query=req.include_power_in_query,
        response_detail=req.response_detail,
    )
    if board is not None:
        result["board_ref"] = mint_and_cache_board_ref(
            runtime,
            source.board_path,
            pcb_index=project.pcb_index,
            board_name=board.name,
            board=board,
            fingerprint=project.handle_revision,
        )
    return attach_next_cursor(result, scope=scope)


@router.tool(
    "pinout",
    description=(
        "Query schematic/PCB page, part, net, or pin directories with PCB parity checking and "
        "cursor/offset pagination."
    ),
    request_model=BoardPinoutRequest,
    response_model=BoardPinoutResponse,
    lane="normal",
    read_only=True,
    profiles=(STANDARD_PROFILE, PCB_PROBES_PROFILE),
)
def handle_board_pinout(
    req: BoardPinoutRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    enforce_pcb_probes_profile_guards(
        runtime,
        target_client_id=req.target_client_id,
        target_document_uuid=req.target_document_uuid,
        out_path=req.out_path,
    )
    scope = f"board.pinout:{req.view or 'pins'}:{req.format}"
    offset = resolve_cursor_offset(req.cursor, req.offset, scope=scope)
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        indexed=True,
        supports_pcb_index=True,
    )
    result, project = run_board_pinout(
        source.board_path,
        pcb_index=source.pcb_index,
        project=source.project,
        columns=req.columns,
        designators=req.designators,
        nets=req.nets,
        net_class=req.net_class,
        pages=req.pages,
        view=req.view,
        search=req.search,
        fmt=req.format,
        offset=offset,
        limit=req.limit,
        include_unconnected=req.include_unconnected,
        include_pcb_parity=req.include_pcb_parity,
        out_path=req.out_path,
        response_detail=req.response_detail,
    )
    board_obj: BoardGeometry | None = None
    if project.pcb_index is not None or len(project.documents) == 1:
        with contextlib.suppress(Exception):
            board_obj = project.board
    if board_obj is not None or source.board_path.exists():
        result["board_ref"] = mint_and_cache_board_ref(
            runtime,
            source.board_path,
            pcb_index=project.pcb_index,
            board_name=(board_obj.name if board_obj is not None else source.board_path.name),
            board=board_obj,
            fingerprint=project.handle_revision,
        )
    return attach_next_cursor(result, scope=scope)


@router.tool(
    "neighborhood",
    description=(
        "Inspect saved PCB part catalogs, physical pads, spatial features, pad-pair distances, "
        "and virtual move/pose trials on frozen copper. Use view=layout for a labeled PCB PNG "
        "and mm coordinates, optionally with refs, bbox_mm, layer or nets."
    ),
    request_model=BoardNeighborhoodRequest,
    response_model=BoardNeighborhoodResponse,
    lane="normal",
    read_only=True,
    profiles=(STANDARD_PROFILE, PCB_PROBES_PROFILE),
)
def handle_board_neighborhood(
    req: BoardNeighborhoodRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any] | types.CallToolResult:
    enforce_pcb_probes_profile_guards(
        runtime,
        target_client_id=req.target_client_id,
        target_document_uuid=req.target_document_uuid,
    )
    if req.response_detail == "changes" and not (
        req.after_board_ref or req.after_board_path or req.moves
    ):
        raise McpToolError(
            "A single saved board without `moves` has no delta; omit `response_detail` for "
            "absolute values.",
            error_code="INVALID_ARGUMENT",
            recovery_hints=[
                "Compare with `after_board_ref` / `after_board_path` or pass `moves` for a "
                "virtual trial.",
            ],
        )

    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        indexed=True,
        supports_pcb_index=True,
    )
    if req.view == "layout":
        from eprjphys.mcp.board_image import illustrated_result

        allowed = {
            "view", "board_path", "board_ref", "board_token", "pcb_index", "refs",
            "layer", "nets", "bbox_mm", "response_detail", "target_client_id",
            "target_document_uuid",
        }
        extra = set(req.model_dump(exclude_none=True)) - allowed
        if extra:
            raise McpToolError(
                "Layout shows saved geometry only. Unsupported fields: " + ", ".join(sorted(extra)),
                error_code="INVALID_ARGUMENT",
            )
        project = source.project or read_project(source.board_path, source.pcb_index)
        project.require_single()
        board = project.board
        ref = mint_and_cache_board_ref(
            runtime, source.board_path, pcb_index=project.pcb_index,
            board_name=board.name, board=board, fingerprint=project.handle_revision,
        )
        return illustrated_result(
            {"ok": True, "board_ref": ref, "board_name": board.name}, board,
            refs=req.refs, bbox_mm=req.bbox_mm, layer=req.layer, nets=req.nets,
        )

    after_project = resolve_after_board_project(
        runtime,
        after_board_path=req.after_board_path,
        after_board_ref=req.after_board_ref,
        after_pcb_index=req.after_pcb_index,
    )

    scope = f"board.neighborhood:{req.view or 'auto'}"
    options: dict[str, Any] = {}
    if source.pcb_index is not None:
        options["pcb_index"] = source.pcb_index
    if req.after_board_path is not None:
        options["after_board_path"] = req.after_board_path
    if req.after_pcb_index is not None:
        options["after_pcb_index"] = req.after_pcb_index
    if req.view is not None:
        options["view"] = req.view
    if req.columns is not None:
        options["columns"] = list(req.columns)
    if req.pad_names is not None:
        options["pad_names"] = list(req.pad_names)
    if req.nets is not None:
        options["nets"] = list(req.nets)
    if req.kinds is not None:
        options["kinds"] = list(req.kinds)
    if req.layer is not None:
        options["layer"] = req.layer
    if req.search is not None:
        options["search"] = req.search
    if req.bbox_mm is not None:
        options["bbox_mm"] = list(req.bbox_mm)
    if req.tile_mm is not None:
        options["tile_mm"] = req.tile_mm
    if req.include_feature_counts is not None:
        options["include_feature_counts"] = req.include_feature_counts
    if req.cursor is not None or req.offset is not None:
        options["offset"] = resolve_cursor_offset(req.cursor, req.offset, scope=scope)
    if req.page_size is not None:
        options["page_size"] = req.page_size
    if req.refs is not None:
        options["refs"] = list(req.refs)
    if req.moves is not None:
        options["moves"] = [m.model_dump(exclude_none=True) for m in req.moves]
    if req.pairs is not None:
        options["pairs"] = [p.model_dump() for p in req.pairs]
    if req.radius_mm is not None:
        options["radius_mm"] = req.radius_mm
    if req.clearance_mm is not None:
        options["clearance_mm"] = req.clearance_mm
    if req.limit is not None:
        options["limit"] = req.limit
    if req.include_routes is not None:
        options["include_routes"] = req.include_routes

    out, project = run_board_neighborhood(
        source.board_path,
        options,
        project=source.project,
        after_project=after_project,
        response_detail=req.response_detail,
        compact_comparisons=True,
    )
    if out.get("evaluation_kind") != "pcb_documents":
        out["board_ref"] = mint_and_cache_board_ref(
            runtime,
            source.board_path,
            pcb_index=project.pcb_index,
            board_name=project.board.name,
            board=project.board,
            fingerprint=project.handle_revision,
        )
    return attach_next_cursor(out, scope=scope)


__all__ = [
    "ResolvedBoardSource",
    "attach_next_cursor",
    "enforce_pcb_probes_profile_guards",
    "get_runtime_handle_store",
    "mint_and_cache_board_ref",
    "resolve_after_board_project",
    "resolve_board_handle_record",
    "resolve_cursor_offset",
    "resolve_request_board_source",
    "router",
]
