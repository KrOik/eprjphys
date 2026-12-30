"""Declarative MCP v2 `DomainRouter` for the `board` domain.

IMPORTANT CYTHON RULE: Do NOT use postponed annotations (__future__.annotations) to this module
so runtime type annotations stay concrete classes after Cython `.pyd` compilation.
"""

import contextlib
import hashlib
import json
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import mcp.types as types

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.topology import DEFAULT_DECAP_PROXIMITY_MM
from eprjphys.mcp.artifacts import ArtifactNotFoundError
from eprjphys.mcp.context import PCB_PROBES_PROFILE, STANDARD_PROFILE, McpRuntimeContext
from eprjphys.mcp.handle_store import HandleRecord, HandleStore, HandleStoreError
from eprjphys.mcp.middleware import McpToolError, ToolCallContext
from eprjphys.mcp.project_cache import Project, read_project
from eprjphys.mcp.resources import cache_board_geometry_resources
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.board import (
    BoardAmpacityRequest,
    BoardAmpacityResponse,
    BoardContrastRequest,
    BoardContrastResponse,
    BoardHazardsRequest,
    BoardLayoutAuditRequest,
    BoardLayoutAuditResponse,
    BoardLayoutCopyRequest,
    BoardLayoutCopyResponse,
    BoardLayoutToolResponse,
    BoardNeighborhoodRequest,
    BoardNeighborhoodResponse,
    BoardPatternsRequest,
    BoardPinoutRequest,
    BoardPinoutResponse,
    BoardPlacementOptionsRequest,
    BoardReadinessRequest,
    BoardRouteStyleRequest,
    BoardSanityRequest,
    BoardSanityResponse,
    BoardStudyResponse,
    BoardTopologyRequest,
    BoardTopologyResponse,
)
from eprjphys.mcp.schemas.common import decode_offset_cursor, encode_offset_cursor
from eprjphys.services.board_selector import (  # noqa: F401
    FALLBACK_HANDLES_ATTR as _FALLBACK_HANDLES_ATTR,
)
from eprjphys.services.board_selector import (
    ResolvedBoardSource,
)
from eprjphys.services.board_selector import (
    get_runtime_handle_store as _get_runtime_handle_store,
)
from eprjphys.services.board_selector import (
    resolve_board_handle_record as _resolve_board_handle_record,
)
from eprjphys.services.board_selector import (
    resolve_board_source as _resolve_board_source,
)
from eprjphys.services.board_selector import (
    resolve_board_token_path as _resolve_board_token_path_impl,
)
from eprjphys.services.board_selector import (
    resolve_live_panel_board_path as _resolve_live_panel_board_path_impl,
)
from eprjphys.services.board_service import (
    compute_board_snapshot_fingerprint,
    load_board_for_scope,
    resolve_epcb2_file,
    run_board_contrast,
    run_board_hazards,
    run_board_neighborhood,
    run_board_pinout,
    run_board_readiness,
    run_board_sanity,
    run_board_topology,
    validate_output_path,
)

_ARTIFACT_URI_PREFIX: str = "eprjphys://artifacts/"


def get_runtime_handle_store(runtime: McpRuntimeContext) -> HandleStore:
    """Return `runtime.handles` (or an instance-scoped fallback on `runtime.artifacts`)."""
    return _get_runtime_handle_store(runtime)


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


def resolve_board_handle_record(
    runtime: McpRuntimeContext, board_ref: str, *, field_prefix: str = ""
) -> HandleRecord:
    """Resolve a `c_*` board handle on `runtime` into its `HandleRecord`."""
    return _resolve_board_handle_record(
        runtime,
        board_ref,
        field_prefix=field_prefix,
        verify_snapshot=False,
    )


def _resolve_board_token_path(
    runtime: McpRuntimeContext, board_token: str, *, field_prefix: str = ""
) -> Path:
    return _resolve_board_token_path_impl(runtime, board_token, field_prefix=field_prefix)


def _resolve_live_bound_board_path(
    runtime: McpRuntimeContext,
    *,
    target_client_id: str | None,
    target_document_uuid: str | None,
) -> Path | None:
    return _resolve_live_panel_board_path_impl(
        runtime,
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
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
    field_prefix: Literal["", "before_", "after_"] = "",
) -> ResolvedBoardSource:
    """Resolve `(board_path, pcb_index, project)` from handle, path, or vault token."""
    source = _resolve_board_source(
        runtime,
        board_path=board_path,
        board_ref=board_ref,
        board_token=board_token,
        pcb_index=pcb_index,
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
        indexed=indexed,
        supports_pcb_index=supports_pcb_index,
        allow_live_panel=allow_live_bound,
        invalidate_fresh_path=invalidate_fresh_path,
        resolve_explicit_path=False,
        verify_snapshot=True,
        required=True,
        field_prefix=field_prefix,
    )
    assert source is not None
    return source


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
                    "Re-run `eprjphys_patch_preview` or pass `expected_delta` directly.",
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
    "validate",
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
    from eprjphys.mcp.board_image import attach_board_sanity_layout

    return attach_board_sanity_layout(
        payload,
        board_obj,
        include_image=req.include_image,
        valid_parse=bool(out.get("valid_parse")),
    )


@router.tool(
    "readiness",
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
    )
    out = run_board_readiness(
        source.board_path,
        intent_path=req.intent_path,
        config=req.config.model_dump(mode="json", by_alias=True, exclude_none=True)
        if req.config
        else None,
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
    )
    out = run_board_hazards(
        source.board_path,
        intent_path=req.intent_path,
        config=req.config.model_dump(mode="json", by_alias=True, exclude_none=True)
        if req.config
        else None,
        surface="mcp",
    )
    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        board_name=str(out.get("board") or source.board_path.name),
    )
    return {**out, "board_ref": board_ref}


@router.tool(
    "diff",
    request_model=BoardContrastRequest,
    response_model=BoardContrastResponse,
    lane="write",
    read_only=False,
    destructive=False,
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
        board_ref=req.before_board_ref,
        board_token=req.before_board_token,
        field_prefix="before_",
    )
    after_src = resolve_request_board_source(
        runtime,
        board_path=req.after_board_path,
        board_ref=req.after_board_ref,
        field_prefix="after_",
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
        top_n=req.limit,
        out_markdown=validated_md,
    )
    call_ctx.report_progress_sync(1.0, 1.0, "Board revision contrast complete")
    return {"ok": True, **out, "mode": "board_comparison"}


@router.tool(
    "topology",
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
    if req.decap_proximity_mm != DEFAULT_DECAP_PROXIMITY_MM:
        scope += f":{req.decap_proximity_mm}"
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
        decap_proximity_mm=req.decap_proximity_mm,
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
    request_model=BoardPinoutRequest,
    response_model=BoardPinoutResponse,
    lane="write",
    read_only=False,
    destructive=False,
    profiles=(STANDARD_PROFILE, PCB_PROBES_PROFILE),
)
def handle_board_pinout(
    req: BoardPinoutRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    enforce_pcb_probes_profile_guards(runtime, out_path=req.out_path)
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
    "inspect",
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
            "view",
            "board_path",
            "board_ref",
            "board_token",
            "pcb_index",
            "refs",
            "layer",
            "nets",
            "bbox_mm",
            "response_detail",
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
            runtime,
            source.board_path,
            pcb_index=project.pcb_index,
            board_name=board.name,
            board=board,
            fingerprint=project.handle_revision,
        )
        return illustrated_result(
            {"ok": True, "board_ref": ref, "board_name": board.name},
            board,
            refs=req.refs,
            bbox_mm=req.bbox_mm,
            layer=req.layer,
            nets=req.nets,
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


def _resolve_audit_board_file(path: Path, *, pcb_index: int | None) -> Path:
    from eprjphys.adapters.kicad_project import resolve_source_path as _resolve_source_path

    if pcb_index is None and (
        path.suffix.lower() in {".kicad_pcb", ".kicad_pro"}
        or (path.is_dir() and any(path.glob("*.kicad_pcb")))
    ):
        return _resolve_source_path(path)
    return path


def _load_local_kicad_sheet_ratings(
    board: BoardGeometry,
    base_path: Path,
    sheet_name: str | None,
) -> dict[str, str]:
    from eprjphys.solvers import ampacity as ampacity_mod

    if not sheet_name:
        return {}
    if Path(sheet_name).name != sheet_name:
        raise ValueError("sheet must be a local .kicad_sch basename")
    parent_dir = base_path if base_path.is_dir() else base_path.parent
    sheet = parent_dir / sheet_name
    if (
        sheet.name != sheet_name
        or sheet.suffix.lower() != ".kicad_sch"
        or sheet.resolve().parent != parent_dir.resolve()
        or sheet.is_symlink()
    ):
        raise ValueError("sheet must be a local .kicad_sch basename")
    return ampacity_mod._sheet_ratings(board, sheet)


def _resolve_layout_audit_reference(
    runtime: McpRuntimeContext,
    raw_ref: str,
) -> tuple[dict[str, Any], str, Path | None]:
    from eprjphys.solvers import layout_gate, native_audit

    clean = raw_ref.strip()
    candidate_path = Path(clean)
    if not clean.startswith(_ARTIFACT_URI_PREFIX) and candidate_path.is_file():
        digest = native_audit.sha256(candidate_path)
        doc = json.loads(candidate_path.read_text(encoding="utf-8-sig"))
        if not isinstance(doc, Mapping):
            raise ValueError(f"Expected JSON object in layout-audit report {clean!r}.")
        return dict(doc), digest, candidate_path

    art_id = clean
    if art_id.startswith(_ARTIFACT_URI_PREFIX):
        art_id = art_id[len(_ARTIFACT_URI_PREFIX) :].split("/", 1)[0]
    if art_id.startswith("a_"):
        try:
            stored = runtime.artifacts.get_payload(art_id)
        except ArtifactNotFoundError as exc:
            raise McpToolError(
                f"Layout-audit artifact {art_id!r} was not found or has expired.",
                error_code="ARTIFACT_NOT_FOUND",
                recovery_hints=[
                    "Re-run `eprjphys_board_layout_audit` or pass a saved JSON report file path.",
                ],
            ) from exc
        if not isinstance(stored, Mapping):
            raise ValueError(f"Artifact {art_id!r} is not a layout-audit JSON object.")
        doc = dict(stored)
        return doc, layout_gate.fingerprint(doc), None

    # Fall through to regular file open so missing paths raise standard FileNotFoundError.
    digest = native_audit.sha256(candidate_path)
    doc = json.loads(candidate_path.read_text(encoding="utf-8-sig"))
    if not isinstance(doc, Mapping):
        raise ValueError(f"Expected JSON object in layout-audit report {clean!r}.")
    return dict(doc), digest, candidate_path


@router.tool(
    "ampacity",
    request_model=BoardAmpacityRequest,
    response_model=BoardAmpacityResponse,
    lane="normal",
    read_only=True,
)
def handle_board_ampacity(
    req: BoardAmpacityRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    from eprjphys.adapters.jlc_schematic import extract_project_pinout
    from eprjphys.solvers.ampacity import positive_float as _positive
    from eprjphys.solvers.ampacity import screen_board

    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        supports_pcb_index=True,
        invalidate_fresh_path=(req.board_ref is None),
    )
    src_path = _resolve_audit_board_file(source.board_path, pcb_index=source.pcb_index)
    digest = hashlib.sha256(src_path.read_bytes()).hexdigest() if src_path.is_file() else None
    board_obj = load_board_for_scope(src_path, pcb_index=source.pcb_index)
    if board_obj is None:
        raise ValueError("Selected source does not contain a PCB layout.")

    descriptions = _load_local_kicad_sheet_ratings(board_obj, src_path, req.sheet)
    pinout = extract_project_pinout(src_path, board=board_obj)
    ratings = {k: _positive(v) for k, v in (req.ratings or {}).items()}
    loads = {k: _positive(v) for k, v in (req.loads or {}).items()}
    layer_um = {k: _positive(v) for k, v in (req.layer_um or {}).items()}
    paths = [(a, b, _positive(i)) for a, b, i in (req.paths or ())]

    report = screen_board(
        board_obj,
        ratings=ratings,
        loads=loads,
        paths=paths,
        rise_c=_positive(req.rise_c),
        copper_um=_positive(req.copper_um) if req.copper_um is not None else None,
        layer_um=layer_um,
        plating_um=_positive(req.plating_um) if req.plating_um is not None else None,
        pinout=pinout,
        descriptions=descriptions,
        heating=req.local_heating,
    )
    if digest is not None:
        if hashlib.sha256(src_path.read_bytes()).hexdigest() != digest:
            raise ValueError("board changed during ampacity screen")
        report["board_sha256"] = digest

    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        pcb_index=source.pcb_index,
        board_name=board_obj.name,
        board=board_obj,
    )
    status_code = {"pass": 0, "fail": 1, "unknown": 2}[report["status"]]
    exit_code = status_code if req.strict else 0
    passed = (exit_code == 0) if req.strict else (report["status"] == "pass")
    return {
        "ok": True,
        **report,
        "passed": passed,
        "exit_code": exit_code,
        "board_ref": board_ref,
    }


def _drawing_report(req, runtime, analyze, **options):
    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        indexed=True,
        supports_pcb_index=True,
    )
    project = source.project or read_project(source.board_path, source.pcb_index)
    report = analyze(project, **options)
    ref = mint_and_cache_board_ref(
        runtime,
        project.path,
        pcb_index=project.pcb_index,
        board=project.board,
        fingerprint=project.handle_revision,
    )
    return {"ok": True, "board_ref": ref, **report}


@router.tool(
    "patterns",
    request_model=BoardPatternsRequest,
    response_model=BoardLayoutToolResponse,
    lane="normal",
    read_only=True,
)
def handle_board_patterns(req: BoardPatternsRequest, runtime: McpRuntimeContext) -> dict[str, Any]:
    from eprjphys.services.layout_tools import patterns

    return _drawing_report(
        req,
        runtime,
        patterns,
        recipe_path=req.recipe_path,
        limit=req.limit,
        before_board_path=req.before_board_path,
    )


@router.tool(
    "layout_copy",
    request_model=BoardLayoutCopyRequest,
    response_model=BoardLayoutCopyResponse,
    toolset="patch_write",
    lane="write",
    read_only=False,
    destructive=False,
)
def handle_board_layout_copy(req: BoardLayoutCopyRequest) -> dict[str, Any]:
    from eprjphys.services.layout_tools import layout_copy

    if Path(req.output_path).is_symlink():
        raise ValueError("Choose a new regular file for the layout copy.")
    output = validate_output_path(req.output_path, allowed_suffixes=(".epro2",))
    return layout_copy(Path(req.board_path), Path(req.plan_path), output)


@router.tool(
    "route_style",
    request_model=BoardRouteStyleRequest,
    response_model=BoardLayoutToolResponse,
    lane="normal",
    read_only=True,
)
def handle_board_route_style(
    req: BoardRouteStyleRequest, runtime: McpRuntimeContext
) -> dict[str, Any]:
    from eprjphys.services.layout_tools import route_style

    return _drawing_report(
        req,
        runtime,
        route_style,
        limit=req.limit,
        fragment_mm=req.fragment_mm,
        diagonal_mm=req.diagonal_mm,
        before_board_path=req.before_board_path,
        before_pcb_index=req.before_pcb_index,
    )


@router.tool(
    "placement_options",
    request_model=BoardPlacementOptionsRequest,
    response_model=BoardLayoutToolResponse,
    lane="normal",
    read_only=True,
)
def handle_board_placement_options(
    req: BoardPlacementOptionsRequest, runtime: McpRuntimeContext
) -> dict[str, Any]:
    from eprjphys.services.layout_tools import placement_options

    return _drawing_report(
        req,
        runtime,
        placement_options,
        ref=req.ref,
        center_mm=req.center_mm,
        gap_mm=req.gap_mm,
        pairs=[pair.model_dump() for pair in req.pairs] if req.pairs else None,
    )


@router.tool(
    "layout_audit",
    request_model=BoardLayoutAuditRequest,
    response_model=BoardLayoutAuditResponse,
    lane="normal",
    read_only=True,
)
def handle_board_layout_audit(
    req: BoardLayoutAuditRequest,
    runtime: McpRuntimeContext,
) -> dict[str, Any]:
    import math

    from eprjphys.solvers import ampacity as ampacity_mod
    from eprjphys.solvers import layout_choice, layout_gate, native_audit
    from eprjphys.solvers.assembly_check import check_assembly, read_root
    from eprjphys.solvers.copper_loops import check_loops
    from eprjphys.solvers.layout_audit import SCHEMA as LAYOUT_AUDIT_SCHEMA
    from eprjphys.solvers.layout_audit import audit

    def _default_clearance(board_path: Path) -> float | None:
        pro = board_path.with_suffix(".kicad_pro")
        if board_path.suffix.lower() != ".kicad_pcb" or not pro.is_file() or pro.is_symlink():
            return None
        try:
            config = json.loads(pro.read_text(encoding="utf-8-sig"))
            rules = config.get("board", {}).get("design_settings", {}).get("rules", {})
            values = [
                rules.get("min_clearance"),
                *(
                    r.get("clearance")
                    for r in config.get("net_settings", {}).get("classes", [])
                    if r.get("name") == "Default"
                ),
            ]
            return max(
                (n for n in values if type(n) in (float, int) and math.isfinite(n) and n > 0),
                default=None,
            )
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    source = resolve_request_board_source(
        runtime,
        board_path=req.board_path,
        board_ref=req.board_ref,
        board_token=req.board_token,
        pcb_index=req.pcb_index,
        supports_pcb_index=True,
        invalidate_fresh_path=(req.board_ref is None),
    )

    board_obj: BoardGeometry | None = None

    def _run_report() -> dict[str, Any]:
        nonlocal board_obj
        path = _resolve_audit_board_file(source.board_path, pcb_index=source.pcb_index)
        is_kicad = path.suffix.lower() == ".kicad_pcb"
        if req.sheet and Path(req.sheet).name != req.sheet:
            raise ValueError("expected a local schematic basename")

        def _compute_digest() -> str:
            if path.is_file():
                return native_audit.sha256(path)
            epcb = resolve_epcb2_file(path)
            if epcb is not None and epcb.is_file():
                return native_audit.sha256(epcb)
            return (
                compute_board_snapshot_fingerprint(
                    path,
                    pcb_index=source.pcb_index,
                    refresh=True,
                )
                or ""
            )

        digest = _compute_digest()
        inputs = (
            layout_gate.project_hashes(path, req.sheet)
            if (req.gate and path.is_file())
            else ({path.name: digest} if req.gate else {})
        )

        raw_refs = ([req.baseline] if req.baseline else []) + list(req.candidates or [])
        if len(raw_refs) > 32:
            raise ValueError("at most 32 other candidates")
        resolved_refs = [_resolve_layout_audit_reference(runtime, item) for item in raw_refs]
        hashes = {f"candidate/{i}": h for i, (_, h, _) in enumerate(resolved_refs, 1)}
        reports = [doc for doc, _, _ in resolved_refs]

        board_obj = load_board_for_scope(path, pcb_index=source.pcb_index)
        if board_obj is None:
            raise ValueError("Selected source does not contain a PCB layout.")

        bodies: dict[str, Any] = {}
        root = None
        placement: dict[str, Any] = {}
        if is_kicad:
            root = read_root(path)
            assembly, bodies = check_assembly(
                root,
                board_obj,
                fab_gap=req.fab_gap_mm,
                courtyard_gap=req.courtyard_gap_mm,
                placement=placement,
            )
        else:
            assembly = dict(
                status="unchecked",
                findings=[],
                coverage={},
                unknown=["no supported nominal fabrication and courtyard source"],
            )
        loops = check_loops(board_obj, root)
        descriptions = _load_local_kicad_sheet_ratings(board_obj, path, req.sheet)

        ratings = {k: ampacity_mod._positive(v) for k, v in (req.ratings or {}).items()}
        loads = {k: ampacity_mod._positive(v) for k, v in (req.loads or {}).items()}
        layer_um = {k: ampacity_mod._positive(v) for k, v in (req.layer_um or {}).items()}
        metal = dict(
            copper_um=ampacity_mod._positive(req.copper_um) if req.copper_um is not None else None,
            layer_um=layer_um,
            plating_um=(
                ampacity_mod._positive(req.plating_um) if req.plating_um is not None else None
            ),
        )
        routing = dict(
            pairs=[list(p) for p in (req.signal_pairs or ())],
            trunks=[list(t) for t in (req.trunks or ())],
            returns=[list(r) for r in (req.return_paths or ())],
            gap=req.pair_gap_mm,
            unpaired=req.unpaired_mm,
            stub=req.stub_mm,
            return_gap=req.return_gap_mm,
            balanced_vias=req.balanced_vias,
            max_vias=req.pair_max_vias,
            max_skew=req.pair_max_skew_mm,
            search_clearance=(
                req.search_clearance_mm
                if req.search_clearance_mm is not None
                else _default_clearance(path)
            ),
        )
        result = audit(
            board_obj,
            bodies=bodies,
            sensitive=list(req.sensitive or ()),
            emitters=list(req.emitters or ()),
            ratings=ratings,
            loads=loads,
            rise_c=ampacity_mod._positive(req.rise_c),
            descriptions=descriptions,
            assembly=assembly,
            copper_loops=loops,
            placement=placement,
            heating=req.local_heating,
            paths=[(a, b, ampacity_mod._positive(i)) for a, b, i in (req.paths or ())],
            metal=metal,
            routing=routing,
            space_options=dict(
                keep_clear=[list(p) for p in (req.keep_clear or ())],
                isolate=[[a, b, ampacity_mod._positive(n)] for a, b, n in (req.isolate or ())],
                isolation_mm=req.isolation_mm,
            ),
            loop_options=dict(
                loops=list(req.functional_loops or ()),
                max_length=req.loop_max_length_mm,
                max_area=req.loop_max_area_mm2,
                max_stretch=req.loop_max_stretch,
            ),
            decap_escape_max_mm=req.decap_escape_max_mm,
            baseline=reports[0] if req.baseline else None,
        )
        result["board_sha256"] = digest
        if req.gate:
            if result["ampacity"] is None:
                result["ampacity"] = ampacity_mod.screen_board(
                    board_obj,
                    rise_c=req.rise_c,
                    heating=req.local_heating,
                    descriptions=descriptions,
                    **metal,
                )
            try:
                if root is None:
                    raise ValueError("native cross-check requires KiCad PCB")
                result["native_drc"] = native_audit.native_check(path, root, assembly)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                result["native_drc"] = dict(status="unchecked", failure=str(exc))
        else:
            result["native_drc"] = dict(status="unchecked")

        if reports:
            result["selection"] = layout_choice.select(result, reports)
            rechecked_hashes = {
                f"candidate/{i}": (native_audit.sha256(p) if p is not None else h)
                for i, (_, h, p) in enumerate(resolved_refs, 1)
            }
            if rechecked_hashes != hashes:
                raise ValueError("candidate changed during audit")

        if req.gate:
            res_path = Path(req.resolutions_path) if req.resolutions_path else None
            result["gate"] = layout_gate.evaluate(
                result,
                inputs | hashes,
                resolutions=res_path,
            )
            result["status"] = result["gate"]["status"]
        else:
            result["gate"] = dict(status="unchecked", reason="run --gate before handoff")

        if reports or req.drc_counts is not None:
            from eprjphys.solvers.layout_recovery import review_iteration

            result["recovery"] = review_iteration(
                result, reports[0] if req.baseline else None, drc_counts=req.drc_counts
            )
        if _compute_digest() != digest or (
            req.gate and path.is_file() and inputs != layout_gate.project_hashes(path, req.sheet)
        ):
            raise ValueError("board or project changed during audit")
        return result

    try:
        result = _run_report()
    except Exception as exc:
        if not req.gate:
            raise
        result = dict(
            schema=LAYOUT_AUDIT_SCHEMA,
            status="unchecked",
            gate=dict(
                schema=layout_gate.SCHEMA,
                status="unchecked",
                exit_code=2,
                failure=f"{type(exc).__name__}: {exc}",
            ),
        )

    if req.gate:
        exit_code = int(result["gate"]["exit_code"])
    elif req.strict:
        decision = result.get("comparison", {}).get("decision")
        choice = result.get("selection", {})
        if (
            result.get("findings")
            or decision in {"keep_baseline", "review_tradeoff", "unsafe_regression"}
            or (choice and (choice["recommended_index"] != 0 or choice["status"] != "selected"))
        ):
            exit_code = 1
        elif result.get("unknown") or decision == "incomplete":
            exit_code = 2
        else:
            exit_code = 0
    else:
        exit_code = 0

    board_ref = mint_and_cache_board_ref(
        runtime,
        source.board_path,
        pcb_index=source.pcb_index,
        board_name=(board_obj.name if board_obj is not None else source.board_path.name),
        board=board_obj,
    )
    return {
        "ok": True,
        **result,
        "passed": exit_code == 0,
        "exit_code": exit_code,
        "board_ref": board_ref,
    }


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
