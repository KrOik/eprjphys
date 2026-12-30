"""Transport-agnostic domain service for the `workbench` domain (12 canonical tools).

Extracted from `src/eprjphys/mcp/workbench.py` with zero global mutable singletons:
all `board_ref` (`c_*`) and `patch_refs` (`p_*`) resolution and minting flow through
the caller's `McpRuntimeContext` (`runtime.handles`), and live panel interactions
route through `runtime.bridge_server` (or active `current_bridge()` scope).
"""

import contextlib
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.pagination import decode_offset_cursor, encode_offset_cursor
from eprjphys.core.units import MIL_TO_MM, MM_TO_MIL
from eprjphys.orchestration.handle_store import HandleStoreError
from eprjphys.services.board_snapshot import (
    _cached_board_entry,
    _require_bridge,
    _resolve_active_bridge,
    bound_live_snapshot,
)
from eprjphys.services.kit_service import resolve_runtime_handles
from eprjphys.services.route_dispatch import layer_name_to_id as _layer_name_to_id
from eprjphys.services.runtime_contracts import (
    RuntimeContextProtocol as McpRuntimeContext,
)
from eprjphys.services.runtime_contracts import (
    ServiceError as McpToolError,
)
from eprjphys.services.runtime_contracts import (
    cache_board_geometry_resources,
)
from eprjphys.services.runtime_contracts import (
    get_current_call_context as get_current_tool_context,
)
from eprjphys.services.vcs_service import (
    mint_runtime_board_ref,
    resolve_board_path_from_selectors,
    resolve_effective_repo_root,
    resolve_runtime_board_record,
    run_vcs_status,
)
from eprjphys.vcs.archive import read_board_bytes
from eprjphys.vcs.lifecycle import capture_source, editor_source, workspace_lock_for
from eprjphys.vcs.manifest import default_manifest, load_manifest, validate_manifest
from eprjphys.vcs.savepoint import savepoint
from eprjphys.vcs.store import HardwareRepo

WORKBENCH_WORKSPACES: tuple[str, ...] = (
    "physics",
    "review",
    "signoff",
    "versions",
    "analytics",
)

NO_ONLINE_PANEL_NEXT_STEP: str = (
    "The EprjPhys background connection is not ready. Retry eprjphys_workbench_peers "
    "after 2 seconds and refresh target IDs. Check the active PCB, extension and local "
    "engine port if still offline. For an approved single-board .epro2 fallback run "
    "eprjphys_workbench_sync(gateway_export=...) + physics gates after every edit "
    "instead of relying on native EDA DRC alone."
)


def _identity(entry: Any) -> dict[str, Any]:
    return {
        "board_token": entry.board_token,
        "document_uuid": entry.document_uuid,
        "project_uuid": entry.project_uuid,
        "filename": entry.filename,
        "geometry_hash": entry.geometry_hash,
    }


def _resolve_directory_payload(
    runtime: McpRuntimeContext | None,
    entry: Any,
) -> dict[str, Any]:
    from eprjphys.orchestration.bridge_workspace import matches_managed_upload

    if not entry.managed_workspace_root or not entry.managed_board_path:
        raise McpToolError(
            str(entry.workspace_error or "No managed workspace available for this board."),
            error_code="WORKSPACE_UNAVAILABLE",
        )
    path = Path(entry.managed_board_path)
    if not matches_managed_upload(entry, read_board_bytes(path)):
        raise McpToolError(
            "The workspace has a newer PCB. Synchronize again.",
            error_code="STALE_BOARD",
            recovery_hints=[
                "Run `eprjphys_workbench_sync` again to refresh the workspace snapshot.",
            ],
            retry_safe=False,
        )
    status = run_vcs_status(repo_root=entry.managed_workspace_root, board_path=path)
    board_ref = mint_runtime_board_ref(
        runtime,
        path,
        board_name=str(entry.filename or path.name),
        metadata={"workspace_token": entry.board_token},
    )
    if runtime is not None and isinstance(getattr(entry, "board", None), BoardGeometry):
        with contextlib.suppress(Exception):
            cache_board_geometry_resources(runtime.artifacts, board_ref, entry.board)
    return {
        **_identity(entry),
        "board_path": str(path),
        "repo_root": entry.managed_workspace_root,
        "board_ref": board_ref,
        "status": status,
    }


def resolve_bound_live_board(
    runtime: McpRuntimeContext | None,
    *,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
) -> str:
    """Resolve the synchronized `board_path` bound to a live JLC EDA panel tab."""
    _, entry = bound_live_snapshot(
        runtime, target_client_id=target_client_id, target_document_uuid=target_document_uuid
    )
    return str(_resolve_directory_payload(runtime, entry)["board_path"])


def run_workbench_savepoint(
    runtime: McpRuntimeContext | None,
    *,
    message: str,
    expected_head: str,
    action: str = "commit",
    ref: str | None = None,
    board_path: str | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    repo_root: str | None = None,
    target: str = "pr-fast",
    author: str = "agent",
    refresh: bool = False,
    intent: Mapping[str, Any] | None = None,
    rule_overrides: Mapping[str, Any] | None = None,
    layout_limits: Mapping[str, Any] | None = None,
    host_drc: Mapping[str, Any] | None = None,
    review: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Commit a synchronized revision and CI settings, run gates, and compare parent."""
    resolved_board = resolve_board_path_from_selectors(
        runtime,
        board_path=board_path,
        board_ref=board_ref,
        board_token=board_token,
        required=True,
    )
    assert resolved_board is not None
    eff_repo_root = resolve_effective_repo_root(resolved_board, repo_root)
    if (not eff_repo_root or (eff_repo_root == "." and repo_root is None)) and not (
        Path(".").resolve() / ".eprjphys" / "config.json"
    ).is_file():
        raise McpToolError(
            "Specify `repo_root` (or pass a managed `board_ref` from `workbench_mirror`).",
            error_code="INVALID_ARGUMENT",
        )

    savepoint_args: dict[str, Any] = {
        "board_path": str(resolved_board),
        "repo_root": eff_repo_root,
        "message": message,
        "expected_head": expected_head,
        "action": action,
        "ref": ref,
        "target": target,
        "author": author,
        "refresh": bool(refresh),
    }
    if intent is not None:
        savepoint_args["intent"] = dict(intent)
    if rule_overrides is not None:
        savepoint_args["rule_overrides"] = dict(rule_overrides)
    if layout_limits is not None:
        savepoint_args["layout_limits"] = dict(layout_limits)
    if host_drc is not None:
        savepoint_args["host_drc"] = dict(host_drc)
    if review is not None:
        savepoint_args["review"] = dict(review)

    bridge = _resolve_active_bridge(runtime)
    cache = getattr(bridge, "board_cache", None)
    if cache and hasattr(cache, "workbench_entries"):
        entries = [
            entry
            for entry in cache.workbench_entries()
            if getattr(entry, "managed_board_path", None)
            and Path(entry.managed_board_path).resolve() == resolved_board
            and entry.project_uuid
            and entry.document_uuid
        ]
        if board_token:
            entries = [entry for entry in entries if entry.board_token == board_token]
        bindings = {(entry.project_uuid, entry.document_uuid) for entry in entries}
        if len(bindings) == 1:
            project, document = next(iter(bindings))

            def restore_editor(repo, board, fence):
                peers = [
                    p
                    for p in bridge.panel_mailbox.peers(bridge.lease_manager)
                    if p.get("project_uuid") == project
                    and p.get("document_uuid") == document
                    and not p.get("background")
                    and p.get("board_token")
                    and any(e.board_token == p["board_token"] for e in entries)
                ]
                if len(peers) != 1:
                    raise ValueError("Reconnect exactly one synchronized foreground PCB panel")
                reply = _ask_live_panel(
                    runtime,
                    "restore",
                    project_uuid=project,
                    target_document_uuid=document,
                    target_client_id=peers[0]["client_id"],
                    extra_args={
                        "board_token": peers[0]["board_token"],
                        "transaction_id": fence["transaction_id"],
                        "expected_source": editor_source(
                            repo,
                            fence["from_sha"],
                            document_uuid=document,
                            blob=fence.get("from_editor_blob"),
                        ),
                        "restore_source": editor_source(
                            repo,
                            fence["to_sha"],
                            document_uuid=document,
                            blob=fence.get("to_editor_blob"),
                        ),
                    },
                )
                if not reply.get("ok") or not reply.get("source_verified"):
                    raise ValueError(reply.get("error") or "Panel did not verify restored source")

            savepoint_args["editor_restore"] = restore_editor

    result = dict(savepoint(savepoint_args))
    if result.get("ok") and resolved_board.is_file():
        result.setdefault(
            "board_ref",
            mint_runtime_board_ref(runtime, resolved_board, board_name=resolved_board.name),
        )
    return result


def run_workbench_peers(runtime: McpRuntimeContext | None) -> dict[str, Any]:
    """List connected JLC EDA panels and cached boards in this vault."""
    bridge = _resolve_active_bridge(runtime)
    if bridge is None:
        return {
            "ok": True,
            "bridge_attached": False,
            "peers": [],
            "cached_boards": [],
            "connection_status": "no_online_panel",
            "next_step": NO_ONLINE_PANEL_NEXT_STEP,
        }

    lease_mgr = getattr(bridge, "lease_manager", None)
    if lease_mgr is not None and hasattr(lease_mgr, "evict_expired"):
        lease_mgr.evict_expired()

    mailbox = getattr(bridge, "panel_mailbox", None)
    peers = (
        list(mailbox.peers(lease_mgr)) if mailbox is not None and hasattr(mailbox, "peers") else []
    )
    board_cache = getattr(bridge, "board_cache", None)
    cached_boards = (
        [_identity(e) for e in board_cache.workbench_entries()]
        if board_cache is not None and hasattr(board_cache, "workbench_entries")
        else []
    )
    out: dict[str, Any] = {
        "ok": True,
        "bridge_attached": True,
        "peers": peers,
        "cached_boards": cached_boards,
    }
    if peers and not any(row.get("is_ready", True) for row in peers):
        out["connection_status"] = "connecting"
        out["next_step"] = NO_ONLINE_PANEL_NEXT_STEP
    if not peers:
        out["connection_status"] = "no_online_panel"
        out["next_step"] = NO_ONLINE_PANEL_NEXT_STEP
    return out


def _ask_live_panel(
    runtime: McpRuntimeContext | None,
    action: str,
    *,
    project_uuid: str | None = None,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
    extra_args: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    bridge = _require_bridge(runtime, action=action)
    peer, _, _ = bridge.lease_manager.resolve_target(
        panel_rows=bridge.panel_mailbox.peers(bridge.lease_manager),
        panel_action=action,
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
    )
    ask_payload: dict[str, Any] = {}
    if project_uuid is not None:
        ask_payload["project_uuid"] = project_uuid
    if target_client_id is not None:
        ask_payload["target_client_id"] = target_client_id
    if target_document_uuid is not None:
        ask_payload["target_document_uuid"] = target_document_uuid
    if extra_args:
        for k, v in extra_args.items():
            if v is not None:
                ask_payload[k] = v
    reply = bridge.panel_mailbox.ask(peer, action, ask_payload)
    out = dict(reply) if isinstance(reply, Mapping) else {"ok": True, "result": reply}
    out.setdefault("ok", True)
    return out


def run_workbench_native(
    runtime: McpRuntimeContext | None,
    *,
    project_uuid: str | None = None,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
) -> dict[str, Any]:
    """Run native JLC EDA host DRC on the selected live PCB."""
    return _ask_live_panel(
        runtime,
        "native",
        project_uuid=project_uuid,
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
    )


def run_workbench_current(
    runtime: McpRuntimeContext | None,
    *,
    project_uuid: str | None = None,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
) -> dict[str, Any]:
    """Read active project and PCB identity on the selected live panel without exporting."""
    return _ask_live_panel(
        runtime,
        "current",
        project_uuid=project_uuid,
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
    )


def run_workbench_mirror(
    runtime: McpRuntimeContext | None,
    *,
    gateway_export: str | None = None,
    project_uuid: str | None = None,
    document_uuid: str | None = None,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
) -> dict[str, Any]:
    """Synchronize a live PCB or local `.epro2` gateway export into its private workspace."""
    bridge = _require_bridge(runtime, action="mirror")
    if gateway_export is not None and gateway_export.strip():
        from eprjphys.orchestration.bridge_inspect import inspect_board_bytes

        if not getattr(bridge, "is_loopback_bound", True) or not project_uuid or not document_uuid:
            raise McpToolError(
                "Local gateway export requires `project_uuid` and `document_uuid` on a "
                "loopback-bound bridge.",
                error_code="INVALID_ARGUMENT",
            )
        if target_client_id or target_document_uuid:
            raise McpToolError(
                "Do not mix a saved `gateway_export` with live panel selectors.",
                error_code="INVALID_ARGUMENT",
            )
        path = Path(gateway_export.strip())
        if not path.is_absolute() or path.suffix.lower() != ".epro2" or not path.is_file():
            raise McpToolError(
                "Use an absolute path to an existing single-PCB `.epro2` export.",
                error_code="INVALID_ARGUMENT",
            )
        max_bytes = getattr(bridge, "max_body_bytes", 128 * 1024 * 1024)
        if path.stat().st_size > max_bytes:
            raise McpToolError(
                "Export exceeds the bridge maximum upload size limit.",
                error_code="PAYLOAD_TOO_LARGE",
            )
        inspected = inspect_board_bytes(
            bridge.board_cache,
            path.read_bytes(),
            path.name,
            project_uuid=project_uuid,
            document_uuid=document_uuid,
            defer_baseline=True,
            verify_document=True,
        )
        entry = _cached_board_entry(bridge, board_token=inspected["board_token"])
        return {"ok": True, **_resolve_directory_payload(runtime, entry)}

    if document_uuid:
        raise McpToolError(
            "For a live panel mirror, specify `target_document_uuid` instead of `document_uuid`.",
            error_code="INVALID_ARGUMENT",
        )

    reply = _ask_live_panel(
        runtime,
        "mirror",
        project_uuid=project_uuid,
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
    )
    if not reply.get("ok"):
        return reply

    def commit_mirror() -> dict[str, Any]:
        if not reply.get("board_token"):
            raise McpToolError(
                "Panel returned no synchronized `board_token`.",
                error_code="PANEL_SYNC_FAILED",
            )
        entry = _cached_board_entry(
            bridge,
            board_token=reply.get("board_token"),
            project_uuid=reply.get("project_uuid"),
            document_uuid=reply.get("document_uuid"),
        )
        if not entry.managed_workspace_root:
            raise McpToolError(
                str(entry.workspace_error or "No managed workspace available for this board."),
                error_code="WORKSPACE_UNAVAILABLE",
            )
        with workspace_lock_for(entry.managed_workspace_root):
            result = {"ok": True, **_resolve_directory_payload(runtime, entry)}
            if reply.get("document_source"):
                from eprjphys.orchestration.bridge_workspace import canonical_upload_digest

                board_p = Path(result["board_path"])
                capture_source(
                    HardwareRepo(result["repo_root"]),
                    board_p,
                    reply["document_source"],
                    canonical_digest=canonical_upload_digest(read_board_bytes(board_p)),
                )
        return result

    ctx = get_current_tool_context()
    if ctx is not None and ctx.schedule_mirror_commit is not None:
        return ctx.schedule_mirror_commit(commit_mirror)
    return commit_mirror()


def _workspace_token(
    runtime: McpRuntimeContext | None, board_ref: str | None, board_token: str | None
) -> str | None:
    if not board_ref:
        return board_token
    record = resolve_runtime_board_record(runtime, board_ref)
    token = record.metadata.get("workspace_token")
    if not token:
        raise McpToolError(
            "This board_ref has no synchronized workspace. Run workbench_mirror first.",
            error_code="BOARD_NOT_FOUND",
        )
    if board_token and board_token != token:
        raise McpToolError("board_ref and board_token disagree.", error_code="INVALID_ARGUMENT")
    return str(token)


def run_workbench_directory(
    runtime: McpRuntimeContext | None,
    *,
    board_ref: str | None = None,
    board_token: str | None = None,
    project_uuid: str | None = None,
    document_uuid: str | None = None,
) -> dict[str, Any]:
    """Resolve a synchronized board, its private workspace, revision, and lock state."""
    bridge = _require_bridge(runtime, action="directory")
    entry = _cached_board_entry(
        bridge,
        board_token=_workspace_token(runtime, board_ref, board_token),
        project_uuid=project_uuid,
        document_uuid=document_uuid,
    )
    return {"ok": True, **_resolve_directory_payload(runtime, entry)}


def run_workbench_zoom(
    runtime: McpRuntimeContext | None,
    *,
    x_mm: float,
    y_mm: float,
    project_uuid: str | None = None,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
) -> dict[str, Any]:
    """Focus the selected PCB canvas at `(x_mm, y_mm)` without editing geometry."""
    return _ask_live_panel(
        runtime,
        "zoom",
        project_uuid=project_uuid,
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
        extra_args={"x_mm": float(x_mm), "y_mm": float(y_mm)},
    )


def run_workbench_focus(
    runtime: McpRuntimeContext | None,
    *,
    workspace: str,
    project_uuid: str | None = None,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
) -> dict[str, Any]:
    """Reveal a workspace view in the connected EprjPhys JLC EDA panel."""
    if workspace not in WORKBENCH_WORKSPACES:
        raise McpToolError(
            f"Unsupported workspace {workspace!r}; expected one of {list(WORKBENCH_WORKSPACES)}.",
            error_code="INVALID_ARGUMENT",
        )
    return _ask_live_panel(
        runtime,
        "focus",
        project_uuid=project_uuid,
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
        extra_args={"workspace": workspace},
    )


def run_workbench_thresholds(
    runtime: McpRuntimeContext | None,
    *,
    repo_root: str | None = None,
    project_uuid: str | None = None,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
) -> dict[str, Any]:
    """Read saved CI rules from `repo_root` or current live panel overrides and limits."""
    if repo_root is not None and repo_root.strip():
        if project_uuid or target_client_id or target_document_uuid:
            raise McpToolError(
                "Choose a saved repository (`repo_root`) or a live panel selector, not both.",
                error_code="INVALID_ARGUMENT",
            )
        root = Path(repo_root.strip()).resolve(strict=True)
        manifest_path = next(
            (root / name for name in ("eprjphys.yaml", "eprjphys.yml") if (root / name).is_file()),
            None,
        )
        manifest = load_manifest(manifest_path) if manifest_path else default_manifest()
        return {
            "ok": True,
            "source": str(manifest_path) if manifest_path else "defaults",
            "manifest": manifest.to_dict(),
            "validation_errors": validate_manifest(manifest),
        }

    return _ask_live_panel(
        runtime,
        "thresholds",
        project_uuid=project_uuid,
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
    )


def run_workbench_activity(
    runtime: McpRuntimeContext | None,
    *,
    board_ref: str | None = None,
    board_token: str | None = None,
    project_uuid: str | None = None,
    document_uuid: str | None = None,
    cursor: str | None = None,
    offset: int | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Page through recent physics analysis summaries for a synchronized board."""
    bridge = _require_bridge(runtime, action="activity")
    entry = _cached_board_entry(
        bridge,
        board_token=_workspace_token(runtime, board_ref, board_token),
        project_uuid=project_uuid,
        document_uuid=document_uuid,
    )
    with entry._rail_cache_lock:
        history = list(reversed(entry.analysis_history))

    eff_offset = (
        decode_offset_cursor(cursor, expected_scope="workbench_activity")
        if cursor is not None and cursor.strip()
        else int(offset or 0)
    )
    eff_limit = max(1, min(100, int(limit)))
    items = history[eff_offset : eff_offset + eff_limit]
    total = len(history)
    has_more = (eff_offset + len(items)) < total
    next_cursor = (
        encode_offset_cursor(eff_offset + len(items), scope="workbench_activity")
        if has_more
        else None
    )
    out: dict[str, Any] = {
        "ok": True,
        **_identity(entry),
        "scope": "cached_board",
        "total": total,
        "offset": eff_offset,
        "limit": eff_limit,
        "has_more": has_more,
        "items": items,
    }
    if next_cursor is not None:
        out["nextCursor"] = next_cursor
    return out


def _routing_flag(args: Mapping[str, Any], key: str) -> bool:
    value = args.get(key)
    if value is None:
        return True
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean.")
    return value


def _check_snapshot(metadata: Mapping[str, Any], token: str) -> None:
    expected = metadata.get("workspace_token")
    if (
        not isinstance(token, str)
        or not token.strip()
        or not isinstance(expected, str)
        or not expected.strip()
        or expected != token
    ):
        raise McpToolError(
            "The preview belongs to another PCB snapshot. Synchronize and replan.",
            error_code="STALE_BOARD",
            recovery_hints=[
                "Run `eprjphys_workbench_sync` on the active PCB and replan before applying.",
            ],
            retry_safe=False,
        )


def _resolve_live_managed_board(
    runtime: McpRuntimeContext | None,
    *,
    bridge: Any,
    target_client_id: str | None,
    target_document_uuid: str | None,
) -> tuple[str, Any, Path | None]:
    live_client, entry = bound_live_snapshot(
        runtime,
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
        bridge=bridge,
    )
    raw_managed = getattr(entry, "managed_board_path", None)
    if not isinstance(raw_managed, (str, Path)) or not str(raw_managed).strip():
        return live_client, entry, None
    managed = Path(raw_managed).resolve()
    if not managed.exists():
        return live_client, entry, None
    return live_client, entry, managed


def _resolve_patch_handles(
    runtime: McpRuntimeContext | None,
    patch_refs: Sequence[str],
    token: str,
) -> tuple[list[dict[str, Any]], str | None]:
    handles = resolve_runtime_handles(runtime)
    patch_dicts: list[dict[str, Any]] = []
    inferred_board_path: str | None = None

    for raw_ref in patch_refs:
        ref = str(raw_ref).strip()
        try:
            rec = handles.resolve(ref, expected_prefix="p")
        except HandleStoreError as exc:
            if exc.details.get("reason") in {"route_dispatched", "length_dispatched"}:
                raise McpToolError(
                    "This routing batch was already dispatched. Do not replay it.",
                    error_code=exc.code,
                    recovery_hints=["Read back the target PCB and verify the actual copper first."],
                    retry_safe=False,
                    details={"handle": exc.handle, **exc.details},
                ) from exc
            raise McpToolError(
                exc.message,
                error_code=exc.code,
                recovery_hints=[
                    "Re-run `eprjphys_patch_plan_length_match` or `eprjphys_patch_plan_route` "
                    "to mint fresh `patch_refs`.",
                ],
                retry_safe=False,
                details={"handle": exc.handle, **exc.details},
            ) from exc

        _check_snapshot(rec.metadata, token)
        patch_obj = rec.payload.get("patch")
        if not isinstance(patch_obj, Mapping):
            raise McpToolError(
                f"Patch handle '{ref}' does not carry a valid patch payload.",
                error_code="HANDLE_CONFLICT",
                retry_safe=False,
            )
        patch_dicts.append(dict(patch_obj))

        if inferred_board_path is None:
            raw_bp = rec.payload.get("board_path")
            if isinstance(raw_bp, str) and raw_bp.strip():
                inferred_board_path = raw_bp.strip()
            else:
                raw_bref = rec.payload.get("board_ref")
                if isinstance(raw_bref, str) and raw_bref.strip():
                    brec = resolve_runtime_board_record(runtime, raw_bref.strip())
                    bp = brec.payload.get("board_path")
                    if isinstance(bp, str) and bp.strip():
                        inferred_board_path = bp.strip()

    return patch_dicts, inferred_board_path


def _build_meander_config(args: Mapping[str, Any], *, extra_keepouts_mm: Sequence[Any] = ()) -> Any:
    from eprjphys.services.remedy_service import build_meander_config_from_args

    return build_meander_config_from_args(args, extra_keepouts_mm=extra_keepouts_mm)


def _meander_patch_to_native_mil(patch_dict: Mapping[str, Any]) -> dict[str, Any]:
    kind = str(patch_dict.get("kind") or "meander_trace").strip().lower()
    params = patch_dict.get("params") if isinstance(patch_dict.get("params"), dict) else {}
    mm_to_mil = MM_TO_MIL

    if kind == "move_stitching_via":
        from_mm = patch_dict.get("from_mm") or params.get("from_mm")
        to_mm = patch_dict.get("to_mm") if "to_mm" in patch_dict else params.get("to_mm")
        drill_mm = (
            patch_dict.get("drill_mm")
            if patch_dict.get("drill_mm") is not None
            else params.get("drill_mm")
        )
        pad_mm = (
            patch_dict.get("pad_mm")
            if patch_dict.get("pad_mm") is not None
            else params.get("pad_mm")
        )
        out: dict[str, Any] = {
            "patch_id": patch_dict.get("patch_id"),
            "kind": kind,
            "net": patch_dict.get("net") or params.get("net") or "GND",
            "layer": patch_dict.get("layer"),
            "action": (
                patch_dict.get("action") or params.get("action") or ("move" if to_mm else "delete")
            ),
        }
        if patch_dict.get("from_mil") is not None:
            out["from_mil"] = list(patch_dict["from_mil"])
        elif from_mm is not None:
            out["from_mil"] = [round(float(v) * mm_to_mil, 4) for v in from_mm[:2]]
        if patch_dict.get("to_mil") is not None:
            out["to_mil"] = list(patch_dict["to_mil"])
        elif to_mm is not None:
            out["to_mil"] = [round(float(v) * mm_to_mil, 4) for v in to_mm[:2]]
        else:
            out["to_mil"] = None
        if drill_mm is not None:
            out["hole_mil"] = round(float(drill_mm) * mm_to_mil, 4)
        if pad_mm is not None:
            out["diameter_mil"] = round(float(pad_mm) * mm_to_mil, 4)
        return out

    if kind == "add_keepout_region":
        poly_mm = patch_dict.get("polygon_mm") or params.get("polygon_mm") or []
        rm_vias_mm = patch_dict.get("remove_vias_mm") or params.get("remove_vias_mm") or []
        return {
            "patch_id": patch_dict.get("patch_id"),
            "kind": kind,
            "net": patch_dict.get("net") or "",
            "layer": patch_dict.get("layer"),
            "refdes": patch_dict.get("refdes") or params.get("refdes") or "",
            "layers": list(patch_dict.get("layers") or params.get("layers") or []),
            "prohibit_types": list(
                patch_dict.get("prohibit_types")
                or params.get("prohibit_types")
                or ["copper_pour", "via"]
            ),
            "polygon_mil": (
                [list(pt) for pt in patch_dict["polygon_mil"]]
                if patch_dict.get("polygon_mil")
                else [
                    [round(float(pt[0]) * mm_to_mil, 4), round(float(pt[1]) * mm_to_mil, 4)]
                    for pt in poly_mm
                ]
            ),
            "remove_vias_mil": (
                [list(pt) for pt in patch_dict["remove_vias_mil"]]
                if patch_dict.get("remove_vias_mil")
                else [
                    [round(float(pt[0]) * mm_to_mil, 4), round(float(pt[1]) * mm_to_mil, 4)]
                    for pt in rm_vias_mm
                ]
            ),
        }

    if kind == "split_esd_bypass":
        segs_mm = patch_dict.get("segments_mm") or params.get("segments_mm") or []
        return {
            "patch_id": patch_dict.get("patch_id"),
            "kind": kind,
            "net": patch_dict.get("net") or params.get("net") or "",
            "layer": patch_dict.get("layer") or params.get("layer"),
            "refdes": patch_dict.get("refdes") or params.get("refdes") or "",
            "segments_mil": (
                [list(s) for s in patch_dict["segments_mil"]]
                if patch_dict.get("segments_mil")
                else [[round(float(v) * mm_to_mil, 4) for v in seg] for seg in segs_mm]
            ),
        }

    if kind == "add_teardrop_pour":
        poly_mm = patch_dict.get("polygon_mm") or params.get("polygon_mm") or []
        lines_mm = patch_dict.get("lines_mm") or params.get("lines_mm") or []
        return {
            "patch_id": patch_dict.get("patch_id"),
            "kind": kind,
            "net": patch_dict.get("net") or params.get("net") or "",
            "layer": patch_dict.get("layer") or params.get("layer"),
            "pad_ref": patch_dict.get("pad_ref") or params.get("pad_ref") or "",
            "polygon_mil": (
                [list(pt) for pt in patch_dict["polygon_mil"]]
                if patch_dict.get("polygon_mil")
                else [
                    [round(float(pt[0]) * mm_to_mil, 4), round(float(pt[1]) * mm_to_mil, 4)]
                    for pt in poly_mm
                ]
            ),
            "lines_mil": (
                [list(seg) for seg in patch_dict["lines_mil"]]
                if patch_dict.get("lines_mil")
                else [[round(float(v) * mm_to_mil, 4) for v in seg] for seg in lines_mm]
            ),
        }

    if kind == "route_anchor_span":
        return _anchor_span_patch_to_native_mil(patch_dict)

    if kind != "meander_trace":
        return dict(patch_dict)

    raw_edits = patch_dict.get("meander_edits") or params.get("meander_edits") or []
    mil_edits: list[dict[str, Any]] = []
    for edit in raw_edits:
        if not isinstance(edit, dict):
            continue
        if "original_mil" in edit:
            orig_mil = list(edit["original_mil"])
        elif "original_mm" in edit:
            orig_mil = [round(float(v) * mm_to_mil, 4) for v in edit["original_mm"]]
        else:
            continue
        if "lines_mil" in edit:
            lines_mil = [list(seg) for seg in edit["lines_mil"]]
        else:
            lines_mil = [
                [round(float(v) * mm_to_mil, 4) for v in seg] for seg in edit.get("lines_mm", [])
            ]
        if "arcs_mil" in edit:
            arcs_mil = [list(arc) for arc in edit["arcs_mil"]]
        else:
            arcs_mil = [
                [
                    round(float(arc[0]) * mm_to_mil, 4),
                    round(float(arc[1]) * mm_to_mil, 4),
                    round(float(arc[2]) * mm_to_mil, 4),
                    round(float(arc[3]) * mm_to_mil, 4),
                    float(arc[4]),
                    round(float(arc[5]) * mm_to_mil, 4),
                ]
                for arc in edit.get("arcs_mm", [])
            ]
        mil_edits.append(
            {
                "net": edit.get("net") or patch_dict.get("net"),
                "layer": edit.get("layer") or patch_dict.get("layer"),
                "original_mil": orig_mil,
                "lines_mil": lines_mil,
                "arcs_mil": arcs_mil,
            }
        )
    out = {
        "patch_id": patch_dict.get("patch_id"),
        "kind": "meander_trace",
        "net": patch_dict.get("net"),
        "layer": patch_dict.get("layer"),
        "meander_edits": mil_edits,
    }
    raw_lock = patch_dict.get("lock") if "lock" in patch_dict else params.get("lock")
    if raw_lock is not None:
        out["lock"] = bool(raw_lock)
    if len(mil_edits) == 1:
        out["original_mil"] = mil_edits[0]["original_mil"]
        out["lines_mil"] = mil_edits[0]["lines_mil"]
        out["arcs_mil"] = mil_edits[0]["arcs_mil"]
    return out


def _anchor_span_patch_to_native_mil(patch_dict: Mapping[str, Any]) -> dict[str, Any]:
    kind = str(patch_dict.get("kind") or "route_anchor_span").strip().lower()
    if kind != "route_anchor_span":
        return _meander_patch_to_native_mil(patch_dict)

    params = patch_dict.get("params") if isinstance(patch_dict.get("params"), dict) else {}
    mm_to_mil = MM_TO_MIL

    raw_lock = patch_dict.get("lock") if "lock" in patch_dict else params.get("lock")
    lock = True if raw_lock is None else bool(raw_lock)
    raw_replace = (
        patch_dict.get("replace_existing_span")
        if "replace_existing_span" in patch_dict
        else params.get("replace_existing_span")
    )
    replace_existing = bool(raw_replace) if raw_replace is not None else False

    span_id = str(patch_dict.get("span_id") or params.get("span_id") or "")
    role = str(patch_dict.get("role") or params.get("role") or "trunk")

    old_segs_mil = patch_dict.get("old_segments_mil") or params.get("old_segments_mil")
    if old_segs_mil is not None:
        old_segments_mil = [list(seg) for seg in old_segs_mil]
    else:
        old_segs_mm = patch_dict.get("old_segments_mm") or params.get("old_segments_mm") or []
        old_segments_mil = [
            [round(float(v) * mm_to_mil, 4) for v in seg[:4]]
            for seg in old_segs_mm
            if isinstance(seg, (list, tuple)) and len(seg) >= 4
        ]

    raw_tracks_mil = patch_dict.get("tracks_mil") or params.get("tracks_mil")
    raw_tracks_mm = patch_dict.get("tracks_mm") or params.get("tracks_mm") or []
    tracks_mil: list[dict[str, Any]] = []
    if raw_tracks_mil is not None:
        for tr in raw_tracks_mil:
            if not isinstance(tr, dict):
                continue
            item = dict(tr)
            if "layerId" not in item and item.get("layer") is not None:
                lid = _layer_name_to_id(item.get("layer"))
                if lid is not None:
                    item["layerId"] = lid
            tracks_mil.append(item)
    else:
        for tr in raw_tracks_mm:
            if not isinstance(tr, dict):
                continue
            layer = tr.get("layer") or patch_dict.get("layer") or "TopLayer"
            lid = tr.get("layerId") if tr.get("layerId") is not None else tr.get("layer_id")
            if lid is None:
                lid = _layer_name_to_id(layer)
            width_mil = (
                round(float(tr["width_mil"]), 4)
                if tr.get("width_mil") is not None
                else round(float(tr.get("width_mm", 0.2)) * mm_to_mil, 4)
            )
            lines_mil = (
                [list(seg) for seg in tr["lines_mil"]]
                if tr.get("lines_mil") is not None
                else [
                    [round(float(v) * mm_to_mil, 4) for v in seg[:4]]
                    for seg in tr.get("lines_mm", [])
                    if isinstance(seg, (list, tuple)) and len(seg) >= 4
                ]
            )
            if tr.get("arcs_mil") is not None:
                arcs_mil = [list(arc) for arc in tr["arcs_mil"]]
            else:
                arcs_mil = []
                for arc in tr.get("arcs_mm", []):
                    if not isinstance(arc, (list, tuple)) or len(arc) < 5:
                        continue
                    conv: list[float] = [
                        round(float(arc[0]) * mm_to_mil, 4),
                        round(float(arc[1]) * mm_to_mil, 4),
                        round(float(arc[2]) * mm_to_mil, 4),
                        round(float(arc[3]) * mm_to_mil, 4),
                        float(arc[4]),
                    ]
                    if len(arc) >= 6:
                        conv.append(round(float(arc[5]) * mm_to_mil, 4))
                    arcs_mil.append(conv)
            entry_tr: dict[str, Any] = {
                "net": str(tr.get("net") or patch_dict.get("net") or ""),
                "layer": layer,
                "width_mil": width_mil,
                "lines_mil": lines_mil,
                "arcs_mil": arcs_mil,
            }
            if lid is not None:
                entry_tr["layerId"] = int(lid)
            tracks_mil.append(entry_tr)

    raw_vias_mil = patch_dict.get("vias_mil") or params.get("vias_mil")
    raw_vias_mm = patch_dict.get("vias_mm") or params.get("vias_mm") or []
    vias_mil: list[dict[str, Any]] = []
    if raw_vias_mil is not None:
        for via in raw_vias_mil:
            if not isinstance(via, dict):
                continue
            item = dict(via)
            if "startLayerId" not in item and item.get("start_layer") is not None:
                slid = _layer_name_to_id(item.get("start_layer"))
                if slid is not None:
                    item["startLayerId"] = slid
            if "endLayerId" not in item and item.get("end_layer") is not None:
                elid = _layer_name_to_id(item.get("end_layer"))
                if elid is not None:
                    item["endLayerId"] = elid
            vias_mil.append(item)
    else:
        for via in raw_vias_mm:
            if not isinstance(via, dict):
                continue
            start_layer = via.get("start_layer") or "TopLayer"
            end_layer = via.get("end_layer") or "BottomLayer"
            slid = (
                via.get("startLayerId")
                if via.get("startLayerId") is not None
                else via.get("start_layer_id")
            )
            if slid is None:
                slid = _layer_name_to_id(start_layer)
            elid = (
                via.get("endLayerId")
                if via.get("endLayerId") is not None
                else via.get("end_layer_id")
            )
            if elid is None:
                elid = _layer_name_to_id(end_layer)
            entry_via: dict[str, Any] = {
                "net": str(via.get("net") or patch_dict.get("net") or ""),
                "x_mil": round(float(via["x_mm"]) * mm_to_mil, 4),
                "y_mil": round(float(via["y_mm"]) * mm_to_mil, 4),
                "drill_mil": round(float(via.get("drill_mm", 0.3)) * mm_to_mil, 4),
                "pad_mil": round(float(via.get("pad_mm", 0.6)) * mm_to_mil, 4),
                "start_layer": start_layer,
                "end_layer": end_layer,
            }
            if slid is not None:
                entry_via["startLayerId"] = int(slid)
            if elid is not None:
                entry_via["endLayerId"] = int(elid)
            vias_mil.append(entry_via)

    out: dict[str, Any] = {
        "patch_id": patch_dict.get("patch_id"),
        "kind": "route_anchor_span",
        "span_id": span_id,
        "role": role,
        "net": patch_dict.get("net") or params.get("net"),
        "layer": patch_dict.get("layer") or params.get("layer"),
        "lock": lock,
        "replace_existing_span": replace_existing,
        "tracks_mil": tracks_mil,
        "vias_mil": vias_mil,
    }
    if old_segments_mil:
        out["old_segments_mil"] = old_segments_mil
    return out


def _extract_conflict_keepouts_mm(
    samples: Any,
    *,
    radius_mm: float = 0.5,
) -> list[tuple[float, float, float]]:
    """Accept host DRC fingerprints and legacy coordinate samples as one complete set."""
    if not isinstance(samples, (list, tuple)):
        return []
    keepouts: list[tuple[float, float, float]] = []
    for sample in samples:
        scale = MIL_TO_MM
        try:
            if isinstance(sample, dict):
                if "x_mm" in sample or "y_mm" in sample:
                    x, y, scale = sample["x_mm"], sample["y_mm"], 1.0
                elif "x_mil" in sample or "y_mil" in sample:
                    x, y = sample["x_mil"], sample["y_mil"]
                else:
                    x, y = sample["x"], sample["y"]
            elif isinstance(sample, str):
                # task_module.buildDrcFingerprint serializes six fields, ending in mil.
                if sample.lstrip().startswith("["):
                    fields = json.loads(sample)
                    if not isinstance(fields, list) or len(fields) != 6:
                        return []
                else:
                    fields = sample.split("|")
                    if len(fields) < 5:
                        return []
                x, y = fields[-2:]
            else:
                return []
            if isinstance(x, bool) or isinstance(y, bool):
                return []
            x_mm, y_mm = float(x) * scale, float(y) * scale
        except (KeyError, TypeError, ValueError, OverflowError):
            return []
        if not math.isfinite(x_mm) or not math.isfinite(y_mm):
            return []
        keepouts.append((round(x_mm, 4), round(y_mm, 4), float(radius_mm)))
    return keepouts


def _routing_receipt(
    reply: Mapping[str, Any], patches: Sequence[Mapping[str, Any]]
) -> tuple[bool, list[tuple[float, float, float]]]:
    """Return confirmed commit or retry coordinates. Uncertain replies authorize neither."""
    if (
        reply.get("ok") is not True
        or reply.get("drcIncomplete", False) is not False
        or reply.get("drcComplete", True) is not True
        or any(reply.get(k) for k in ("error", "error_code", "tx_error", "cancelled", "uncertain"))
    ):
        return False, []
    # Older panels sent only transaction flags. Check all supplied counts and
    # per-patch identities, including attempts undone by a confirmed DRC rollback.
    for key in ("skippedCount", "prunedCount", "appliedCount", "newErrors"):
        if key in reply and (type(reply[key]) is not int or reply[key] < 0):
            return False, []
    if reply.get("skippedCount") or reply.get("prunedCount"):
        return False, []
    if "results" in reply:
        results = reply["results"]
        if not isinstance(results, list) or len(results) != len(patches):
            return False, []
        for i, (item, patch) in enumerate(zip(results, patches, strict=True)):
            if (
                not isinstance(item, dict)
                or item.get("status") != "applied"
                or item.get("error")
                or type(item.get("index")) is not int
                or item["index"] != i
                or item.get("kind") != patch.get("kind")
                or (patch.get("patch_id") and item.get("patchId") != patch["patch_id"])
            ):
                return False, []
    if (
        reply.get("committed") is True
        and reply.get("rolledBack", False) is False
        and reply.get("appliedCount", len(patches)) == len(patches)
        and not reply.get("newErrors")
        and not reply.get("newErrorSamples")
    ):
        return True, []
    if (
        reply.get("committed") is False
        and reply.get("rolledBack") is True
        and not reply.get("appliedCount")
        and reply.get("newErrors", 1) > 0
    ):
        return False, _extract_conflict_keepouts_mm(reply.get("newErrorSamples"))
    return False, []


def _extract_esd_pin_pairs_payload(board: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    from eprjphys.services.remedy_service import _extract_esd_pin_pairs_payload as extract

    return extract(board)


def run_workbench_equalize(
    runtime: McpRuntimeContext | None,
    args: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply length-matching meander patches and sync diff/equal-length rules in live JLC EDA."""
    from eprjphys.services.remedy_service import checked_length_plan
    from eprjphys.services.route_dispatch import panel_batch_error, route_source, snapshot_digest

    def blocked(reason: str) -> dict[str, Any]:
        return {"ok": False, "status": "blocked", "error": reason, "retry_safe": False}

    refs = args.get("patch_refs")
    if args.get("writer", "panel") != "panel" or (
        refs is not None and (not isinstance(refs, (list, tuple)) or not refs)
    ):
        return blocked("Supply a complete panel length-matching plan.")

    bridge = _require_bridge(runtime, action="equalize")
    peer, _, _ = bridge.lease_manager.resolve_target(
        panel_rows=bridge.panel_mailbox.peers(bridge.lease_manager),
        panel_action="equalize",
        target_client_id=args.get("target_client_id"),
        target_document_uuid=args.get("target_document_uuid"),
    )
    token = bridge.panel_mailbox.write_token(peer, args.get("board_token"))
    sync_rules = _routing_flag(args, "sync_rules")
    max_retries = int(args["max_retries"]) if args.get("max_retries") is not None else 1
    waive_esd_unrouted = _routing_flag(args, "waive_esd_unrouted")

    path = resolve_board_path_from_selectors(
        runtime,
        board_path=args.get("board_path"),
        board_ref=args.get("board_ref"),
        required=False,
    )
    request = dict(args)
    document = getattr(peer, "document_uuid", None) or args.get("target_document_uuid")
    client = getattr(peer, "client_id", None) or args.get("target_client_id")
    if not 0 <= max_retries <= 3:
        return blocked("Expected zero to three retries.")
    plan: dict[str, Any] | None = None
    if refs:
        patches, source = _resolve_patch_handles(runtime, refs, token)
        if not source or not patches or any(not p.get("_length_batch") for p in patches):
            return blocked("Use fresh patch_refs from eprjphys_patch_plan_length_match.")
        if path and path.resolve() != Path(source).resolve():
            return blocked("Length preview belongs to another PCB.")
        path = Path(source)
        tags = [p.pop("_length_batch") for p in patches]
        error = panel_batch_error(
            [{"_route_batch": tag} for tag in tags],
            dict(args, target_document_uuid=document, target_client_id=client),
            str(path),
        )
        if error:
            return blocked(error)
        first = tags[0]
        request = first["request"]
        digest = first["digest"]
        _check_snapshot({"workspace_token": request.get("board_token")}, token)
        if args.get("include_esd_crystal_fixes") and not request.get("include_esd_crystal_fixes"):
            return blocked("Preview the auxiliary fixes before applying them.")
        if any(args.get(k) and args[k] != request.get(k) for k in ("pair", "nets", "project_uuid")):
            return blocked("Length-matching targets changed. Refresh the preview.")
        waive_esd_unrouted &= _routing_flag(request, "waive_esd_unrouted")
        diff_pairs = first["diff_pairs"]
        equal_groups = first["equal_groups"]
    if args.get("board_ref"):
        record = resolve_runtime_board_record(runtime, args["board_ref"])
        _check_snapshot(record.metadata, token)
        if not refs:
            request["pcb_index"] = record.payload.get("pcb_index")

    _, live_entry, managed_path = _resolve_live_managed_board(
        runtime,
        bridge=bridge,
        target_client_id=client,
        target_document_uuid=document,
    )
    if managed_path is None:
        return blocked(
            "No synchronized workspace PCB is available for the active panel. "
            "Synchronize and replan."
        )
    live_token = getattr(live_entry, "board_token", None)
    if live_token is not None:
        _check_snapshot({"workspace_token": live_token}, token)
    live_doc = getattr(live_entry, "document_uuid", None)
    if document and live_doc and document != live_doc:
        return blocked(
            "Active panel document does not match the synchronized snapshot. "
            "Synchronize and replan."
        )
    if not document and live_doc:
        document = live_doc
    if path is not None:
        if path.resolve() != managed_path:
            return blocked(
                "Selected PCB path does not match the active synchronized panel snapshot. "
                "Synchronize and replan."
            )
    else:
        path = managed_path
    if not refs:
        digest = snapshot_digest(path)

    if not digest:
        return blocked("Missing PCB snapshot. Synchronize and replan.")
    board, source_document = route_source(path, request.get("pcb_index"))
    if document and (not source_document or document != source_document):
        return blocked(
            "Source PCB document UUID is missing or does not match the active panel. "
            "Synchronize and replan."
        )
    _, esd_pin_pairs_mil = _extract_esd_pin_pairs_payload(board) if waive_esd_unrouted else ([], [])
    extra_keepouts: list[tuple[float, float, float]] = []
    reply: dict[str, Any] = {}
    for attempt in range(max_retries + 1):
        if not refs or attempt:
            plan = checked_length_plan(board, request, extra_keepouts_mm=extra_keepouts)
            if plan["status"] != "planned":
                matched = plan["status"] == "already_matched"
                return {
                    **reply,
                    "ok": matched,
                    "status": plan["status"],
                    "committed": False,
                    "attempts": attempt,
                    "extra_keepouts_mm": [list(k) for k in extra_keepouts],
                    "plan": plan,
                    **({} if matched else {"error": plan["blocked_reason"]}),
                }
            patches = plan["patches"]
            diff_pairs = plan.get("diff_pairs", [])
            equal_groups = plan.get("equal_groups", [])
        ask_args = {
            "board_token": token,
            "patches": [_meander_patch_to_native_mil(p) for p in patches],
            "sync_rules": sync_rules and attempt == 0,
            "diff_pairs": diff_pairs,
            "equal_groups": equal_groups,
            "waive_esd_unrouted": waive_esd_unrouted,
            "esd_pin_pairs_mil": esd_pin_pairs_mil,
        }
        if request.get("project_uuid"):
            ask_args["project_uuid"] = request["project_uuid"]
        if snapshot_digest(path) != digest:
            return blocked("Source changed. Refresh the PCB.")
        if refs and not attempt:
            # Claim the ordered batch before sending. A lost reply can hide a successful edit.
            handles = resolve_runtime_handles(runtime)
            for ref in refs:
                if not handles.invalidate(str(ref).strip(), reason="length_dispatched"):
                    return blocked("Length match already dispatched.")
        reply = dict(bridge.panel_mailbox.ask(peer, "equalize", ask_args))
        committed, conflicts = _routing_receipt(reply, ask_args["patches"])
        if not conflicts or attempt == max_retries:
            break
        extra_keepouts.extend(conflicts)

    result = {
        **reply,
        "ok": committed,
        "attempts": attempt + 1,
        "extra_keepouts_mm": [list(k) for k in extra_keepouts],
    }
    if plan is not None:
        result["plan"] = plan
    return result


def _infer_nets_from_patches(patch_dicts: Sequence[Mapping[str, Any]]) -> list[str]:
    nets: set[str] = set()
    for p in patch_dicts or ():
        if not isinstance(p, Mapping):
            continue
        kind = str(p.get("kind") or "").strip().lower()
        params = p.get("params") if isinstance(p.get("params"), dict) else {}
        if kind == "route_anchor_span":
            for tr in p.get("tracks_mm") or params.get("tracks_mm") or p.get("tracks_mil") or ():
                if isinstance(tr, dict) and tr.get("net"):
                    nets.add(str(tr["net"]))
        elif kind == "meander_trace" and p.get("net"):
            nets.add(str(p["net"]))
    return sorted(nets)


def run_workbench_orchestrate(
    runtime: McpRuntimeContext | None,
    args: Mapping[str, Any],
) -> dict[str, Any]:
    """Atomically apply locked anchor-span routes and interval meanders in live JLC EDA."""
    from eprjphys.services.remedy_service import _plan_anchor_routes_with_optional_dsn
    from eprjphys.services.route_dispatch import panel_batch_error, route_source, snapshot_digest

    def blocked(reason: str) -> dict[str, Any]:
        return {"ok": False, "status": "blocked", "error": reason, "retry_safe": False}

    raw_patch_refs = args.get("patch_refs")
    if args.get("writer", "panel") != "panel" or (
        raw_patch_refs is not None
        and (not isinstance(raw_patch_refs, (list, tuple)) or not raw_patch_refs)
    ):
        return blocked("Missing a panel routing plan.")
    preview_request = None
    preview_digest = None
    bridge = _require_bridge(runtime, action="orchestrate")
    peer, _, _ = bridge.lease_manager.resolve_target(
        panel_rows=bridge.panel_mailbox.peers(bridge.lease_manager),
        panel_action="orchestrate",
        target_client_id=args.get("target_client_id"),
        target_document_uuid=args.get("target_document_uuid"),
    )
    token = bridge.panel_mailbox.write_token(peer, args.get("board_token"))
    document = getattr(peer, "document_uuid", None) or args.get("target_document_uuid")
    client = getattr(peer, "client_id", None) or args.get("target_client_id")
    sync_rules = _routing_flag(args, "sync_rules")
    max_retries = int(args["max_retries"]) if args.get("max_retries") is not None else 1
    if not 0 <= max_retries <= 3:
        return blocked("Expected zero to three retries.")
    waive_esd_unrouted = _routing_flag(args, "waive_esd_unrouted")

    resolved_board_obj = resolve_board_path_from_selectors(
        runtime,
        board_path=args.get("board_path"),
        board_ref=args.get("board_ref"),
        required=False,
    )
    board_path = str(resolved_board_obj) if resolved_board_obj is not None else None
    board: Any = None
    patch_dicts: list[dict[str, Any]] = []
    diff_pairs: list[dict[str, Any]] = []
    equal_groups: list[dict[str, Any]] = []
    plan_dict: dict[str, Any] | None = None
    extra_keepouts: list[tuple[float, float, float]] = []

    if raw_patch_refs:
        patch_dicts, inferred_bp = _resolve_patch_handles(runtime, raw_patch_refs, token)
        if any("_length_batch" in p for p in patch_dicts) or not any(
            p.get("kind") == "route_anchor_span" for p in patch_dicts
        ):
            return blocked("Supply a route preview.")
        if board_path and inferred_bp and Path(board_path).resolve() != Path(inferred_bp).resolve():
            return blocked("Route belongs to another PCB. Synchronize and replan.")
        board_path = board_path or inferred_bp
        selected = dict(args, target_document_uuid=document, target_client_id=client)
        error = panel_batch_error(patch_dicts, selected, board_path)
        if error:
            return blocked(error)

    pcb_index = None
    if args.get("board_ref"):
        record = resolve_runtime_board_record(runtime, args["board_ref"])
        _check_snapshot(record.metadata, token)
        pcb_index = record.payload.get("pcb_index")

    _, live_entry, managed_path = _resolve_live_managed_board(
        runtime,
        bridge=bridge,
        target_client_id=client,
        target_document_uuid=document,
    )
    if managed_path is None:
        return blocked(
            "No synchronized workspace PCB is available for the active panel. "
            "Synchronize and replan."
        )
    live_token = getattr(live_entry, "board_token", None)
    if live_token is not None:
        _check_snapshot({"workspace_token": live_token}, token)
    live_doc = getattr(live_entry, "document_uuid", None)
    if document and live_doc and document != live_doc:
        return blocked(
            "Active panel document does not match the synchronized snapshot. "
            "Synchronize and replan."
        )
    if not document and live_doc:
        document = live_doc

    if raw_patch_refs:
        if not board_path or Path(board_path).resolve() != managed_path:
            return blocked(
                "Selected PCB path does not match the active synchronized panel snapshot. "
                "Synchronize and replan."
            )
        tag = patch_dicts[0].get("_route_batch") or {}
        preview_request = tag.get("request")
        preview_digest = tag.get("digest")
        if preview_request is not None:
            _check_snapshot({"workspace_token": preview_request.get("board_token")}, token)
            waive_esd_unrouted &= _routing_flag(preview_request, "waive_esd_unrouted")
            if any(
                args.get(k) and args[k] != preview_request.get(k)
                for k in ("pair", "nets", "project_uuid")
            ):
                return blocked("Route targets changed. Synchronize and replan.")
        for patch in patch_dicts:
            patch.pop("_route_batch", None)
        board, source_document = route_source(
            Path(board_path), (preview_request or {}).get("pcb_index")
        )
        if document and (not source_document or source_document != document):
            return blocked(
                "Source PCB document UUID is missing or does not match the active panel. "
                "Synchronize and replan."
            )
        nets_in_patches = _infer_nets_from_patches(patch_dicts)
        # Sorted net names put USB_N before USB_P. Preserve the planner's polarity.
        by_pair = {}
        for patch in patch_dicts:
            meta = (patch.get("params") or {}).get("diff_pair")
            if isinstance(meta, dict) and meta.get("pair"):
                by_pair[meta["pair"]] = meta
        if by_pair:
            diff_pairs = list(by_pair.values())
        elif preview_request is None and args.get("pair") and len(nets_in_patches) == 2:
            from eprjphys.solvers.impedance import detect_differential_pairs

            detected = detect_differential_pairs(nets_in_patches)
            if detected:
                _, positive, negative = detected[0]
                diff_pairs = [
                    {"name": str(args["pair"]), "positive_net": positive, "negative_net": negative}
                ]
        if "equal_groups" in tag:
            equal_groups = list(tag["equal_groups"])
        elif by_pair:
            # Legacy handles only carry pair metadata. Never combine unrelated nets.
            equal_groups = [
                {"name": pair["pair"], "nets": [pair["pos_net"], pair["neg_net"]]}
                for pair in diff_pairs
            ]
        elif diff_pairs:
            equal_groups = [
                {
                    "name": str(args.get("pair") or "EPRJPHYS_ORCH"),
                    "nets": nets_in_patches,
                }
            ]
    else:
        if board_path:
            if Path(board_path).resolve() != managed_path:
                return blocked(
                    "Selected PCB path does not match the active synchronized panel snapshot. "
                    "Synchronize and replan."
                )
        else:
            board_path = str(managed_path)
        preview_digest = snapshot_digest(Path(board_path))
        if not preview_digest:
            return blocked("Missing PCB snapshot. Synchronize and replan.")
        board, source_document = route_source(Path(board_path), pcb_index)
        if document and (not source_document or source_document != document):
            return blocked(
                "Source PCB document UUID is missing or does not match the active panel. "
                "Synchronize and replan."
            )
        plan, plan_dict = _plan_anchor_routes_with_optional_dsn(board, args)
        diff_pairs = list(getattr(plan, "diff_pairs", ()) or ())
        equal_groups = list(getattr(plan, "equal_groups", ()) or ())
        patch_dicts = list(plan_dict.get("patches", []))
        if (
            not patch_dicts
            or plan_dict.get("status") != "planned"
            or plan_dict.get("rule_check_passed") is not True
        ):
            return {
                "ok": False,
                "status": "blocked",
                "error": getattr(plan, "blocked_reason", None) or "Anchor-span routing blocked.",
                "retry_safe": False,
                "plan": plan_dict,
            }

    esd_pin_pairs_mm, esd_pin_pairs_mil = (
        _extract_esd_pin_pairs_payload(board)
        if (board is not None and waive_esd_unrouted)
        else ([], [])
    )

    request = preview_request if preview_request is not None else args
    reply: dict[str, Any] = {}
    committed = False
    attempts = 0
    for attempt in range(max_retries + 1):
        attempts = attempt + 1
        native_patches = [_anchor_span_patch_to_native_mil(p) for p in patch_dicts]
        ask_args = {
            "board_token": token,
            "patches": native_patches,
            "sync_rules": sync_rules and attempt == 0,
            "diff_pairs": diff_pairs,
            "equal_groups": equal_groups,
            "waive_esd_unrouted": waive_esd_unrouted,
            "esd_pin_pairs_mm": esd_pin_pairs_mm,
            "esd_pin_pairs_mil": esd_pin_pairs_mil,
        }
        if request.get("project_uuid"):
            ask_args["project_uuid"] = request["project_uuid"]
        if preview_digest and (
            not board_path or snapshot_digest(Path(board_path)) != preview_digest
        ):
            return {"ok": False, "status": "blocked", "error": "Source changed. Refresh the PCB."}
        if attempt == 0 and raw_patch_refs and runtime is not None:
            # Consume every handle under the store lock before contacting the host.
            # A timeout may follow a successful write. Never replay that batch.
            handles = resolve_runtime_handles(runtime)
            for ref in raw_patch_refs:
                if not handles.invalidate(str(ref).strip(), reason="route_dispatched"):
                    return {"ok": False, "status": "blocked", "error": "Route already dispatched."}
        reply = dict(bridge.panel_mailbox.ask(peer, "orchestrate", ask_args))
        committed, new_keepouts = _routing_receipt(reply, native_patches)
        if (
            not new_keepouts
            or attempt == max_retries
            or board is None
            or (raw_patch_refs and preview_request is None)
        ):
            break
        # A retry must not replay exports or import a changed external session.
        if any(request.get(k) for k in ("dsn_input_path", "ses_input_path", "run_freerouting")):
            reply["error"] = "Refresh the external routing inputs and replan."
            break
        extra_keepouts.extend(new_keepouts)
        plan, plan_dict = _plan_anchor_routes_with_optional_dsn(
            board, request, extra_keepouts_mm=extra_keepouts
        )
        if (
            not plan_dict.get("patches")
            or plan_dict.get("status") != "planned"
            or plan_dict.get("rule_check_passed") is not True
        ):
            plan_dict["patches"] = []
            reply.update(
                status="blocked", error=plan_dict.get("blocked_reason") or "Route replan failed."
            )
            break
        diff_pairs = list(getattr(plan, "diff_pairs", ()) or ())
        equal_groups = list(getattr(plan, "equal_groups", ()) or ())
        patch_dicts = list(plan_dict["patches"])

    final_reply = reply or {"ok": False, "error": "No reply from panel."}
    result: dict[str, Any] = {
        **final_reply,
        "ok": committed,
        "attempts": attempts,
        "extra_keepouts_mm": [list(k) for k in extra_keepouts],
    }
    result.pop("gateway_ops", None)
    if plan_dict is not None:
        result["plan"] = plan_dict
    return result


__all__ = [
    "NO_ONLINE_PANEL_NEXT_STEP",
    "WORKBENCH_WORKSPACES",
    "resolve_bound_live_board",
    "run_workbench_activity",
    "run_workbench_current",
    "run_workbench_directory",
    "run_workbench_equalize",
    "run_workbench_focus",
    "run_workbench_mirror",
    "run_workbench_native",
    "run_workbench_orchestrate",
    "run_workbench_peers",
    "run_workbench_savepoint",
    "run_workbench_thresholds",
    "run_workbench_zoom",
]
