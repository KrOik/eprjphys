"""Transport-agnostic domain service for the `workbench` domain (12 canonical tools).

Extracted from `src/eprjphys/mcp/workbench.py` with zero global mutable singletons:
all `board_ref` (`c_*`) and `patch_refs` (`p_*`) resolution and minting flow through
the caller's `McpRuntimeContext` (`runtime.handles`), and live panel interactions
route through `runtime.bridge_server` (or active `current_bridge()` scope).
"""

import contextlib
import inspect
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys.core.ir import BoardGeometry
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.handle_store import HandleStoreError
from eprjphys.mcp.middleware import McpToolError
from eprjphys.mcp.resources import cache_board_geometry_resources
from eprjphys.mcp.schemas.common import decode_offset_cursor, encode_offset_cursor
from eprjphys.server.panel import current_bridge
from eprjphys.services.kit_service import resolve_runtime_handles
from eprjphys.services.vcs_service import (
    mint_runtime_board_ref,
    resolve_board_path_from_selectors,
    resolve_effective_repo_root,
    resolve_runtime_board_record,
    run_vcs_status,
)
from eprjphys.vcs.archive import read_board_bytes
from eprjphys.vcs.manifest import default_manifest, load_manifest, validate_manifest
from eprjphys.vcs.savepoint import savepoint

WORKBENCH_WORKSPACES: tuple[str, ...] = (
    "physics",
    "review",
    "signoff",
    "versions",
    "analytics",
)

NO_ONLINE_PANEL_NEXT_STEP: str = (
    "No live EprjPhys EDA extension panel is connected. Before PCB routing, "
    "ask the user to open the EprjPhys panel in JLC EDA Pro so online mirror, "
    "eprjphys_workbench_orchestrate, and eprjphys_workbench_equalize are available; "
    "otherwise export a single-board .epro2 archive and run "
    "eprjphys_workbench_mirror(gateway_export=...) + physics gates after every edit "
    "instead of relying on native EDA DRC alone."
)


def _resolve_active_bridge(runtime: McpRuntimeContext | None) -> Any:
    if runtime is not None and runtime.bridge_server is not None:
        return runtime.bridge_server
    return current_bridge()


def _require_bridge(runtime: McpRuntimeContext | None, *, action: str) -> Any:
    bridge = _resolve_active_bridge(runtime)
    if bridge is None:
        raise McpToolError(
            f"Workbench action '{action}' requires an attached local daemon BridgeServer.",
            error_code="BRIDGE_OFFLINE",
            recovery_hints=[
                "Connect through the shared local daemon (`eprjphys mcp stdio` or Streamable HTTP "
                "on `http://127.0.0.1:49620/mcp`) and open the EprjPhys panel in JLC EDA Pro.",
            ],
            retry_safe=True,
        )
    return bridge


def _identity(entry: Any) -> dict[str, Any]:
    return {
        "board_token": entry.board_token,
        "document_uuid": entry.document_uuid,
        "project_uuid": entry.project_uuid,
        "filename": entry.filename,
        "geometry_hash": entry.geometry_hash,
    }


def _cached_board_entry(
    bridge: Any,
    *,
    board_token: str | None = None,
    project_uuid: str | None = None,
    document_uuid: str | None = None,
) -> Any:
    if not board_token and not (project_uuid and document_uuid):
        raise McpToolError(
            "Supply `board_token` or both `project_uuid` and `document_uuid`.",
            error_code="INVALID_ARGUMENT",
            recovery_hints=[
                "Call `eprjphys_workbench_peers` to inspect synchronized `board_token`, "
                "`project_uuid`, and `document_uuid` values.",
            ],
        )
    board_cache = getattr(bridge, "board_cache", None)
    if board_cache is None or not hasattr(board_cache, "latest"):
        raise McpToolError(
            "Active bridge does not expose a board cache.",
            error_code="BOARD_NOT_FOUND",
        )
    entry = board_cache.latest(
        board_token=board_token,
        project_uuid=project_uuid,
        document_uuid=document_uuid,
    )
    if entry is None:
        raise McpToolError(
            "No synchronized PCB matches this selection.",
            error_code="BOARD_NOT_FOUND",
            recovery_hints=[
                "Synchronize the PCB first with `eprjphys_workbench_mirror`.",
            ],
        )
    return entry


def _resolve_directory_payload(
    runtime: McpRuntimeContext | None,
    entry: Any,
) -> dict[str, Any]:
    from eprjphys.server.http_bridge import _canonical_upload_digest

    if not entry.managed_workspace_root or not entry.managed_board_path:
        raise McpToolError(
            str(entry.workspace_error or "No managed workspace available for this board."),
            error_code="WORKSPACE_UNAVAILABLE",
        )
    path = Path(entry.managed_board_path)
    content = entry.raw_bytes
    if not content or _canonical_upload_digest(read_board_bytes(path)) != _canonical_upload_digest(
        content
    ):
        raise McpToolError(
            "The workspace has a newer PCB. Synchronize again.",
            error_code="STALE_BOARD",
            recovery_hints=[
                "Run `eprjphys_workbench_mirror` again to refresh the workspace snapshot.",
            ],
        )
    status = run_vcs_status(repo_root=entry.managed_workspace_root, board_path=path)
    board_ref = mint_runtime_board_ref(
        runtime,
        path,
        board_name=str(entry.filename or path.name),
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
    bridge = _require_bridge(runtime, action="bound_board")
    peer, _, _ = bridge.lease_manager.resolve_target(
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
    )
    for panel in bridge.panel_mailbox.peers(bridge.lease_manager):
        if panel.get("client_id") == peer.client_id and panel.get("board_token"):
            entry = _cached_board_entry(
                bridge,
                board_token=panel.get("board_token"),
                project_uuid=panel.get("project_uuid"),
                document_uuid=panel.get("document_uuid"),
            )
            return str(_resolve_directory_payload(runtime, entry)["board_path"])
    raise McpToolError(
        "Synchronize the selected PCB with `eprjphys_workbench_mirror` first.",
        error_code="BOARD_NOT_SYNCHRONIZED",
        recovery_hints=[
            "Run `eprjphys_workbench_mirror` on the active JLC EDA tab before planning or "
            "applying live routing patches.",
        ],
    )


def run_workbench_savepoint(
    runtime: McpRuntimeContext | None,
    *,
    message: str,
    expected_head: str,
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
    if (
        not eff_repo_root or (eff_repo_root == "." and repo_root is None)
    ) and not (Path(".").resolve() / ".eprjphys" / "config.json").is_file():
        raise McpToolError(
            "Specify `repo_root` (or pass a managed `board_ref` from `workbench_mirror`).",
            error_code="INVALID_ARGUMENT",
        )

    savepoint_args: dict[str, Any] = {
        "board_path": str(resolved_board),
        "repo_root": eff_repo_root,
        "message": message,
        "expected_head": expected_head,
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
        list(mailbox.peers(lease_mgr))
        if mailbox is not None and hasattr(mailbox, "peers")
        else []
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
        from eprjphys.server.http_bridge import _inspect_board_bytes

        if (
            not getattr(bridge, "is_loopback_bound", True)
            or not project_uuid
            or not document_uuid
        ):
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
        inspected = _inspect_board_bytes(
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
    if reply.get("ok"):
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
        return {"ok": True, **_resolve_directory_payload(runtime, entry)}
    return reply


def run_workbench_directory(
    runtime: McpRuntimeContext | None,
    *,
    board_token: str | None = None,
    project_uuid: str | None = None,
    document_uuid: str | None = None,
) -> dict[str, Any]:
    """Resolve a synchronized board, its private workspace, revision, and lock state."""
    bridge = _require_bridge(runtime, action="directory")
    entry = _cached_board_entry(
        bridge,
        board_token=board_token,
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
        board_token=board_token,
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


def _resolve_patch_handles(
    runtime: McpRuntimeContext | None,
    patch_refs: Sequence[str],
) -> tuple[list[dict[str, Any]], str | None]:
    handles = resolve_runtime_handles(runtime)
    patch_dicts: list[dict[str, Any]] = []
    inferred_board_path: str | None = None

    for raw_ref in patch_refs:
        ref = str(raw_ref).strip()
        try:
            rec = handles.resolve(ref, expected_prefix="p")
        except HandleStoreError as exc:
            raise McpToolError(
                exc.message,
                error_code=exc.code,
                recovery_hints=[
                    "Re-run `eprjphys_remedy_meander` or `eprjphys_remedy_anchors` to mint fresh "
                    "`patch_refs`.",
                ],
                retry_safe=False,
                details={"handle": exc.handle, **exc.details},
            ) from exc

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
    from eprjphys.patching.meander_planner import MeanderConfig

    region_raw = args.get("preferred_region_mm")
    region = tuple(float(v) for v in region_raw) if region_raw is not None else None
    nets_raw = args.get("nets")
    nets = tuple(str(n) for n in nets_raw) if nets_raw else ()
    avoid_raw = args.get("avoid_nodes_mm") or ()
    avoid_nodes = tuple((float(n[0]), float(n[1]), float(n[2])) for n in avoid_raw)
    cfg_kwargs: dict[str, Any] = {
        "nets": nets,
        "pair": args.get("pair"),
        "mode": args.get("mode") or "intra_pair_bump",
        "style": args.get("style") or "arc",
        "spacing_ratio": (
            float(args["spacing_ratio"]) if args.get("spacing_ratio") is not None else 3.5
        ),
        "spacing_mm": float(args["spacing_mm"]) if args.get("spacing_mm") is not None else None,
        "min_amplitude_mm": (
            float(args["min_amplitude_mm"]) if args.get("min_amplitude_mm") is not None else 0.127
        ),
        "max_amplitude_mm": (
            float(args["max_amplitude_mm"]) if args.get("max_amplitude_mm") is not None else None
        ),
        "preferred_amplitude_mm": (
            float(args["preferred_amplitude_mm"])
            if args.get("preferred_amplitude_mm") is not None
            else None
        ),
        "arc_angle_deg": (
            float(args["arc_angle_deg"]) if args.get("arc_angle_deg") is not None else 90.0
        ),
        "arc_segments": int(args["arc_segments"]) if args.get("arc_segments") is not None else 8,
        "target_skew_ps": (
            float(args["target_skew_ps"]) if args.get("target_skew_ps") is not None else None
        ),
        "target_delta_mm": (
            float(args["target_delta_mm"]) if args.get("target_delta_mm") is not None else None
        ),
        "acceptable_tolerance_mm": (
            float(args["acceptable_tolerance_mm"])
            if args.get("acceptable_tolerance_mm") is not None
            else 0.254
        ),
        "preferred_region_mm": region,
        "extra_keepouts_mm": tuple(extra_keepouts_mm),
        "max_edits_per_net": (
            int(args["max_edits_per_net"]) if args.get("max_edits_per_net") is not None else 1
        ),
        "relocate_gnd_vias": (
            bool(args["relocate_gnd_vias"]) if args.get("relocate_gnd_vias") is not None else True
        ),
        "allow_via_between_pads": (
            bool(args["allow_via_between_pads"])
            if args.get("allow_via_between_pads") is not None
            else True
        ),
        "avoid_nodes_mm": avoid_nodes,
    }
    accepted = set(inspect.signature(MeanderConfig).parameters)
    return MeanderConfig(**{k: v for k, v in cfg_kwargs.items() if k in accepted})


def _layer_name_to_id(layer: Any) -> int | None:
    if layer is None:
        return None
    if isinstance(layer, (int, float)) and not isinstance(layer, bool):
        return int(layer)
    low = str(layer).strip().lower()
    if not low:
        return None
    if low.isdigit():
        return int(low)
    if low in {"top", "toplayer", "top_layer", "f.cu"}:
        return 1
    if low in {"bottom", "bottomlayer", "bottom_layer", "b.cu"}:
        return 2
    if low in {"top_silk", "top_silkscreen", "topsilk", "topsilkscreen", "f.silks", "f.silkscreen"}:
        return 3
    if low in {
        "bottom_silk",
        "bottom_silkscreen",
        "bottomsilk",
        "bottomsilkscreen",
        "b.silks",
        "b.silkscreen",
    }:
        return 4
    match = re.search(r"inner\s*_?(\d+)", low)
    if match:
        return 14 + int(match.group(1))
    return None


def _meander_patch_to_native_mil(patch_dict: Mapping[str, Any]) -> dict[str, Any]:
    kind = str(patch_dict.get("kind") or "meander_trace").strip().lower()
    params = patch_dict.get("params") if isinstance(patch_dict.get("params"), dict) else {}
    mm_to_mil = 1.0 / 0.0254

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
                patch_dict.get("action")
                or params.get("action")
                or ("move" if to_mm else "delete")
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
                [round(float(v) * mm_to_mil, 4) for v in seg]
                for seg in edit.get("lines_mm", [])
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
    mm_to_mil = 1.0 / 0.0254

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
    keepouts: list[tuple[float, float, float]] = []
    for sample in samples or ():
        x_mm: float | None = None
        y_mm: float | None = None
        if isinstance(sample, dict):
            if "x_mm" in sample and "y_mm" in sample:
                x_mm, y_mm = float(sample["x_mm"]), float(sample["y_mm"])
            elif "x_mil" in sample and "y_mil" in sample:
                x_mm, y_mm = float(sample["x_mil"]) * 0.0254, float(sample["y_mil"]) * 0.0254
            elif "x" in sample and "y" in sample:
                x_mm, y_mm = float(sample["x"]) * 0.0254, float(sample["y"]) * 0.0254
        elif isinstance(sample, str):
            parts = sample.split("|")
            if len(parts) >= 5:
                try:
                    x_mm = float(parts[-2]) * 0.0254
                    y_mm = float(parts[-1]) * 0.0254
                except ValueError:
                    x_mm = y_mm = None
        if x_mm is not None and y_mm is not None:
            keepouts.append((round(x_mm, 4), round(y_mm, 4), float(radius_mm)))
    return keepouts


def _extract_esd_pin_pairs_payload(board: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    pairs: list[Any] = []
    try:
        from eprjphys.solvers import diff_geometry_rules as dgr

        if hasattr(dgr, "detect_flow_through_esd_pairs"):
            pairs = list(dgr.detect_flow_through_esd_pairs(board) or ())
    except Exception:
        pairs = []
    if not pairs:
        try:
            from eprjphys.patching import meander_planner as mp

            if hasattr(mp, "_detect_esd_pin_pairs"):
                pairs = list(mp._detect_esd_pin_pairs(board) or ())
        except Exception:
            pairs = []
    mm_to_mil = 1.0 / 0.0254
    mm_items: list[dict[str, Any]] = []
    mil_items: list[dict[str, Any]] = []
    for ep in pairs:
        refdes = str(getattr(ep, "refdes", "") or "")
        net = str(getattr(ep, "net", "") or "")
        pin_a = str(getattr(ep, "pin_a", "") or "")
        pin_b = str(getattr(ep, "pin_b", "") or "")
        pad_a = tuple(float(v) for v in getattr(ep, "pad_a_mm", (0.0, 0.0)))
        pad_b = tuple(float(v) for v in getattr(ep, "pad_b_mm", (0.0, 0.0)))
        bbox = tuple(
            float(v)
            for v in (
                getattr(ep, "bbox_mm", None)
                or (
                    min(pad_a[0], pad_b[0]),
                    min(pad_a[1], pad_b[1]),
                    max(pad_a[0], pad_b[0]),
                    max(pad_a[1], pad_b[1]),
                )
            )
        )
        mm_items.append(
            {
                "refdes": refdes,
                "net": net,
                "pin_a": pin_a,
                "pin_b": pin_b,
                "pad_a_mm": [round(pad_a[0], 4), round(pad_a[1], 4)],
                "pad_b_mm": [round(pad_b[0], 4), round(pad_b[1], 4)],
                "bbox_mm": [round(v, 4) for v in bbox],
            }
        )
        mil_items.append(
            {
                "refdes": refdes,
                "net": net,
                "pin_a": pin_a,
                "pin_b": pin_b,
                "pad_a_mil": [round(pad_a[0] * mm_to_mil, 4), round(pad_a[1] * mm_to_mil, 4)],
                "pad_b_mil": [round(pad_b[0] * mm_to_mil, 4), round(pad_b[1] * mm_to_mil, 4)],
                "bbox_mil": [round(v * mm_to_mil, 4) for v in bbox],
            }
        )
    return mm_items, mil_items


def _plan_with_optional_esd_xtal_fixes(
    board: Any,
    args: Mapping[str, Any],
    *,
    extra_keepouts_mm: Sequence[Any] = (),
) -> tuple[Any, dict[str, Any], list[Any]]:
    from eprjphys.patching import meander_planner as mp
    from eprjphys.patching.virtual_apply import apply_patches_to_geometry

    include_fixes = bool(args.get("include_esd_crystal_fixes", False))
    fix_patches: list[Any] = []
    planning_board = board
    if include_fixes and hasattr(mp, "plan_esd_and_crystal_fixes"):
        fix_patches = list(mp.plan_esd_and_crystal_fixes(board) or ())
        if fix_patches:
            applied_res = apply_patches_to_geometry(board, fix_patches)
            planning_board = applied_res[0] if isinstance(applied_res, tuple) else applied_res
    plan = mp.plan_meander(
        planning_board,
        _build_meander_config(args, extra_keepouts_mm=extra_keepouts_mm),
    )
    out = dict(plan.to_compact_dict())
    if fix_patches:
        fix_dicts = [p.to_compact_dict() for p in fix_patches]
        existing_ids = {p.get("patch_id") for p in fix_dicts if p.get("patch_id")}
        merged = fix_dicts + [
            p for p in out.get("patches", []) if p.get("patch_id") not in existing_ids
        ]
        out["patches"] = merged
        out["esd_crystal_fix_count"] = len(fix_dicts)
    return plan, out, fix_patches


def run_workbench_equalize(
    runtime: McpRuntimeContext | None,
    args: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply length-matching meander patches and sync diff/equal-length rules in live JLC EDA."""
    from eprjphys.pipeline import load_board_cached

    bridge = _require_bridge(runtime, action="equalize")
    peer, _, _ = bridge.lease_manager.resolve_target(
        target_client_id=args.get("target_client_id"),
        target_document_uuid=args.get("target_document_uuid"),
    )
    sync_rules = args.get("sync_rules") if args.get("sync_rules") is not None else True
    max_retries = int(args["max_retries"]) if args.get("max_retries") is not None else 1
    waive_esd_unrouted = (
        bool(args["waive_esd_unrouted"]) if args.get("waive_esd_unrouted") is not None else True
    )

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

    raw_patch_refs = args.get("patch_refs")
    has_patch_refs = (
        isinstance(raw_patch_refs, Sequence)
        and not isinstance(raw_patch_refs, str)
        and bool(raw_patch_refs)
    )
    if has_patch_refs:
        assert isinstance(raw_patch_refs, Sequence)
        patch_dicts, inferred_bp = _resolve_patch_handles(runtime, raw_patch_refs)
        if not board_path and inferred_bp:
            board_path = inferred_bp
        if board_path and Path(board_path).is_file():
            board = load_board_cached(Path(board_path))
            if args.get("include_esd_crystal_fixes"):
                from eprjphys.patching import meander_planner as mp

                if hasattr(mp, "plan_esd_and_crystal_fixes"):
                    fix_dicts = [
                        p.to_compact_dict() for p in (mp.plan_esd_and_crystal_fixes(board) or ())
                    ]
                    seen_ids = {p.get("patch_id") for p in patch_dicts if p.get("patch_id")}
                    patch_dicts = [
                        p for p in fix_dicts if p.get("patch_id") not in seen_ids
                    ] + patch_dicts
        nets_in_patches = sorted(
            {
                str(p.get("net"))
                for p in patch_dicts
                if p.get("net") and str(p.get("kind") or "meander_trace") == "meander_trace"
            }
        )
        if args.get("pair") and len(nets_in_patches) == 2:
            diff_pairs = [
                {
                    "name": str(args["pair"]),
                    "positive_net": nets_in_patches[0],
                    "negative_net": nets_in_patches[1],
                }
            ]
        if len(nets_in_patches) >= 2:
            equal_groups = [
                {
                    "name": str(args.get("pair") or "EPRJPHYS_EQ"),
                    "nets": nets_in_patches,
                }
            ]
    else:
        if not board_path:
            board_path = resolve_bound_live_board(
                runtime,
                target_client_id=args.get("target_client_id"),
                target_document_uuid=args.get("target_document_uuid"),
            )
        board = load_board_cached(Path(board_path))
        plan, plan_dict, fix_patches = _plan_with_optional_esd_xtal_fixes(board, args)
        diff_pairs = list(plan.diff_pairs)
        equal_groups = list(plan.equal_groups)
        patch_dicts = list(plan_dict.get("patches", []))
        if plan.status == "blocked" and not fix_patches:
            return {
                "ok": False,
                "status": "blocked",
                "error": plan.blocked_reason or "Meander planning blocked.",
                "plan": plan_dict,
            }

    _, esd_pin_pairs_mil = (
        _extract_esd_pin_pairs_payload(board)
        if (board is not None and waive_esd_unrouted)
        else ([], [])
    )

    clean_args = {k: v for k, v in args.items() if v is not None}
    reply: dict[str, Any] | None = None
    attempts = 0
    for attempt in range(max_retries + 1):
        attempts = attempt + 1
        native_patches = [_meander_patch_to_native_mil(p) for p in patch_dicts]
        ask_args = {
            **clean_args,
            "patches": native_patches,
            "sync_rules": bool(sync_rules) if attempt == 0 else False,
            "diff_pairs": diff_pairs,
            "equal_groups": equal_groups,
            "waive_esd_unrouted": waive_esd_unrouted,
            "esd_pin_pairs_mil": esd_pin_pairs_mil,
        }
        reply = dict(bridge.panel_mailbox.ask(peer, "equalize", ask_args))
        if not reply.get("ok"):
            break
        if (
            reply.get("rolledBack")
            and reply.get("newErrorSamples")
            and attempt < max_retries
            and board_path
        ):
            new_keepouts = _extract_conflict_keepouts_mm(reply.get("newErrorSamples"))
            if new_keepouts:
                extra_keepouts.extend(new_keepouts)
                board = load_board_cached(Path(board_path))
                retry_args = dict(clean_args)
                if not retry_args.get("pair") and not retry_args.get("nets") and patch_dicts:
                    retry_nets = sorted(
                        {
                            str(p.get("net"))
                            for p in patch_dicts
                            if p.get("net")
                            and str(p.get("kind") or "meander_trace") == "meander_trace"
                        }
                    )
                    if retry_nets:
                        retry_args["nets"] = retry_nets
                plan, plan_dict, fix_patches = _plan_with_optional_esd_xtal_fixes(
                    board,
                    retry_args,
                    extra_keepouts_mm=extra_keepouts,
                )
                if plan.patches or fix_patches:
                    patch_dicts = list(plan_dict.get("patches", []))
                    continue
        break

    final_reply = reply or {"ok": False, "error": "No reply from panel."}
    ok = bool(final_reply.get("committed")) if patch_dicts else bool(final_reply.get("ok"))
    result: dict[str, Any] = {
        **final_reply,
        "ok": ok,
        "attempts": attempts,
        "extra_keepouts_mm": [list(k) for k in extra_keepouts],
    }
    if plan_dict is not None:
        result["plan"] = plan_dict
    return result


def _build_anchor_route_config(
    args: Mapping[str, Any],
    *,
    extra_keepouts_mm: Sequence[Any] = (),
) -> Any:
    from eprjphys.patching import anchor_router as ar

    payload = {k: v for k, v in args.items() if v is not None}
    if extra_keepouts_mm:
        existing = list(payload.get("extra_keepouts_mm") or ())
        payload["extra_keepouts_mm"] = existing + [list(k) for k in extra_keepouts_mm]
    if hasattr(ar, "anchor_route_config_from_dict"):
        return ar.anchor_route_config_from_dict(payload)

    anchor_fields = set(inspect.signature(ar.AnchorNode).parameters)
    constraint_fields = set(inspect.signature(ar.SpanConstraint).parameters)
    span_fields = set(inspect.signature(ar.SpanSpec).parameters)
    cfg_fields = set(inspect.signature(ar.AnchorRouteConfig).parameters)

    anchors = tuple(
        ar.AnchorNode(**{k: v for k, v in a.items() if k in anchor_fields and v is not None})
        for a in (payload.get("anchors") or ())
        if isinstance(a, dict)
    )
    spans = []
    for sp in payload.get("spans") or ():
        if not isinstance(sp, dict):
            continue
        sp_copy = {k: v for k, v in sp.items() if v is not None}
        raw_c = sp_copy.get("constraints")
        if isinstance(raw_c, dict):
            sp_copy["constraints"] = ar.SpanConstraint(
                **{k: v for k, v in raw_c.items() if k in constraint_fields and v is not None}
            )
        if "via_anchors" in sp_copy and isinstance(sp_copy["via_anchors"], list):
            sp_copy["via_anchors"] = tuple(str(v) for v in sp_copy["via_anchors"])
        if "nets" in sp_copy and isinstance(sp_copy["nets"], list):
            sp_copy["nets"] = tuple(str(v) for v in sp_copy["nets"])
        spans.append(ar.SpanSpec(**{k: v for k, v in sp_copy.items() if k in span_fields}))

    cfg_kwargs: dict[str, Any] = {
        "anchors": anchors,
        "spans": tuple(spans),
        "pair": payload.get("pair"),
        "nets": tuple(str(n) for n in (payload.get("nets") or ())),
        "match_scope": payload.get("match_scope") or "path_cumulative",
        "style": payload.get("style") or "arc",
        "spacing_ratio": (
            float(payload["spacing_ratio"]) if payload.get("spacing_ratio") is not None else 3.5
        ),
        "min_amplitude_mm": (
            float(payload["min_amplitude_mm"])
            if payload.get("min_amplitude_mm") is not None
            else 0.127
        ),
        "acceptable_tolerance_mm": (
            float(payload["acceptable_tolerance_mm"])
            if payload.get("acceptable_tolerance_mm") is not None
            else 0.254
        ),
        "relocate_gnd_vias": (
            bool(payload["relocate_gnd_vias"])
            if payload.get("relocate_gnd_vias") is not None
            else True
        ),
        "allow_via_between_pads": (
            bool(payload["allow_via_between_pads"])
            if payload.get("allow_via_between_pads") is not None
            else True
        ),
        "avoid_nodes_mm": tuple(
            (float(n[0]), float(n[1]), float(n[2])) for n in (payload.get("avoid_nodes_mm") or ())
        ),
        "include_esd_crystal_fixes": bool(payload.get("include_esd_crystal_fixes", False)),
        "extra_keepouts_mm": tuple(
            (float(k[0]), float(k[1]), float(k[2]))
            for k in (payload.get("extra_keepouts_mm") or ())
        ),
    }
    return ar.AnchorRouteConfig(**{k: v for k, v in cfg_kwargs.items() if k in cfg_fields})


def _collect_locked_copper_from_patches(
    patch_dicts: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    locked_tracks: list[dict[str, Any]] = []
    locked_vias: list[dict[str, Any]] = []
    routed_nets: set[str] = set()
    for p in patch_dicts or ():
        if not isinstance(p, Mapping):
            continue
        if str(p.get("kind") or "").strip().lower() != "route_anchor_span":
            continue
        params = p.get("params") if isinstance(p.get("params"), dict) else {}
        raw_lock = p.get("lock") if "lock" in p else params.get("lock")
        if raw_lock is False:
            continue
        for tr in p.get("tracks_mm") or params.get("tracks_mm") or ():
            if isinstance(tr, dict):
                locked_tracks.append(dict(tr))
                if tr.get("net"):
                    routed_nets.add(str(tr["net"]))
        for via in p.get("vias_mm") or params.get("vias_mm") or ():
            if isinstance(via, dict):
                locked_vias.append(dict(via))
                if via.get("net"):
                    routed_nets.add(str(via["net"]))
    return locked_tracks, locked_vias, sorted(routed_nets)


def _plan_anchor_routes_with_optional_dsn(
    board: Any,
    args: Mapping[str, Any],
    *,
    extra_keepouts_mm: Sequence[Any] = (),
) -> tuple[Any, dict[str, Any]]:
    from eprjphys.patching import anchor_router as ar

    cfg = _build_anchor_route_config(args, extra_keepouts_mm=extra_keepouts_mm)
    plan = ar.plan_anchor_routes(board, cfg)
    out = dict(plan.to_compact_dict()) if hasattr(plan, "to_compact_dict") else dict(plan)
    out.pop("gateway_ops", None)

    patches = list(out.get("patches", []))
    dsn_in = args.get("dsn_input_path")
    dsn_out = args.get("dsn_output_path")
    ses_in = args.get("ses_input_path")
    run_fr = bool(args.get("run_freerouting", False))

    if dsn_in or ses_in or run_fr:
        from eprjphys.patching import dsn_orchestrator as dsn_mod

        dsn_summary: dict[str, Any] = {}
        split_net_map = None
        virtual_pad_ids: tuple[Any, ...] = ()
        compiled_dsn_path: Path | None = None

        if dsn_in:
            dsn_path = Path(dsn_in)
            if not dsn_path.is_file():
                raise McpToolError(
                    f"DSN input file not found: {dsn_path}",
                    error_code="FILE_NOT_FOUND",
                )
            dsn_text = dsn_path.read_text(encoding="utf-8", errors="replace")
            locked_tracks, locked_vias, routed_nets = _collect_locked_copper_from_patches(patches)
            esd_mm, _ = _extract_esd_pin_pairs_payload(board)
            exclude_nets = sorted(
                set(routed_nets) | {item["net"] for item in esd_mm if item.get("net")}
            )
            virtual_anchors = [
                a
                for a in (args.get("anchors") or ())
                if isinstance(a, dict) and a.get("kind") in {"junction", "portal"}
            ]
            split_spans = [
                s
                for s in (args.get("spans") or ())
                if isinstance(s, dict) and not s.get("pair")
            ]
            compile_sig = set(inspect.signature(dsn_mod.compile_controlled_dsn).parameters)
            compile_kwargs = {
                "locked_tracks": locked_tracks,
                "locked_vias": locked_vias,
                "exclude_nets": exclude_nets,
                "virtual_anchors": virtual_anchors,
                "split_spans": split_spans,
                "exclude_gnd": True,
            }
            compiled = dsn_mod.compile_controlled_dsn(
                dsn_text,
                **{k: v for k, v in compile_kwargs.items() if k in compile_sig},
            )
            split_net_map = getattr(compiled, "split_net_map", None)
            virtual_pad_ids = tuple(getattr(compiled, "virtual_pad_ids", ()) or ())
            compiled_text = getattr(compiled, "dsn_text", None) or getattr(compiled, "text", "")
            if dsn_out:
                out_path = Path(dsn_out)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(compiled_text, encoding="utf-8")
                compiled_dsn_path = out_path
            dsn_summary["compiled"] = True
            dsn_summary["excluded_nets"] = exclude_nets
            dsn_summary["locked_track_count"] = len(locked_tracks)
            dsn_summary["locked_via_count"] = len(locked_vias)
            if compiled_dsn_path is not None:
                dsn_summary["dsn_output_path"] = str(compiled_dsn_path)

        effective_ses_path = Path(ses_in) if ses_in else None
        if run_fr:
            target_dsn = compiled_dsn_path or (Path(dsn_in) if dsn_in else None)
            if target_dsn is None or not target_dsn.is_file():
                raise McpToolError(
                    "`run_freerouting` requires `dsn_input_path` (or `dsn_output_path`).",
                    error_code="INVALID_ARGUMENT",
                )
            target_ses = effective_ses_path or target_dsn.with_suffix(".ses")
            fr_res = dsn_mod.run_freerouting_cli(target_dsn, target_ses)
            dsn_summary["freerouting"] = (
                fr_res.to_compact_dict()
                if hasattr(fr_res, "to_compact_dict")
                else {
                    "ok": bool(getattr(fr_res, "ok", False)),
                    "ses_path": str(getattr(fr_res, "ses_path", target_ses)),
                    "error": getattr(fr_res, "error", None),
                }
            )
            if getattr(fr_res, "ok", False) and Path(target_ses).is_file():
                effective_ses_path = Path(target_ses)

        if effective_ses_path is not None and effective_ses_path.is_file():
            ses_text = effective_ses_path.read_text(encoding="utf-8", errors="replace")
            parse_sig = set(inspect.signature(dsn_mod.parse_ses_to_patches).parameters)
            parse_kwargs = {
                "split_net_map": split_net_map,
                "virtual_pad_ids": virtual_pad_ids,
                "lock": False,
            }
            ses_res = dsn_mod.parse_ses_to_patches(
                ses_text,
                **{k: v for k, v in parse_kwargs.items() if k in parse_sig},
            )
            ses_patches = [
                p.to_compact_dict() if hasattr(p, "to_compact_dict") else dict(p)
                for p in (getattr(ses_res, "patches", ()) or ())
            ]
            patches.extend(ses_patches)
            dsn_summary["ses_imported"] = True
            dsn_summary["ses_patch_count"] = len(ses_patches)

        out["patches"] = patches
        out["dsn_orchestration"] = dsn_summary

    return plan, out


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
    from eprjphys.pipeline import load_board_cached

    bridge = _require_bridge(runtime, action="orchestrate")
    peer, _, _ = bridge.lease_manager.resolve_target(
        target_client_id=args.get("target_client_id"),
        target_document_uuid=args.get("target_document_uuid"),
    )
    sync_rules = args.get("sync_rules") if args.get("sync_rules") is not None else True
    max_retries = int(args["max_retries"]) if args.get("max_retries") is not None else 1
    waive_esd_unrouted = (
        bool(args["waive_esd_unrouted"]) if args.get("waive_esd_unrouted") is not None else True
    )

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

    raw_patch_refs = args.get("patch_refs")
    has_patch_refs = (
        isinstance(raw_patch_refs, Sequence)
        and not isinstance(raw_patch_refs, str)
        and bool(raw_patch_refs)
    )
    if has_patch_refs:
        assert isinstance(raw_patch_refs, Sequence)
        patch_dicts, inferred_bp = _resolve_patch_handles(runtime, raw_patch_refs)
        if not board_path and inferred_bp:
            board_path = inferred_bp
        if board_path and Path(board_path).is_file():
            board = load_board_cached(Path(board_path))
        nets_in_patches = _infer_nets_from_patches(patch_dicts)
        if args.get("pair") and len(nets_in_patches) == 2:
            diff_pairs = [
                {
                    "name": str(args["pair"]),
                    "positive_net": nets_in_patches[0],
                    "negative_net": nets_in_patches[1],
                }
            ]
        if len(nets_in_patches) >= 2:
            equal_groups = [
                {
                    "name": str(args.get("pair") or "EPRJPHYS_ORCH"),
                    "nets": nets_in_patches,
                }
            ]
    else:
        if not board_path:
            board_path = resolve_bound_live_board(
                runtime,
                target_client_id=args.get("target_client_id"),
                target_document_uuid=args.get("target_document_uuid"),
            )
        board = load_board_cached(Path(board_path))
        plan, plan_dict = _plan_anchor_routes_with_optional_dsn(board, args)
        diff_pairs = list(getattr(plan, "diff_pairs", ()) or ())
        equal_groups = list(getattr(plan, "equal_groups", ()) or ())
        patch_dicts = list(plan_dict.get("patches", []))
        if getattr(plan, "status", None) == "blocked" and not patch_dicts:
            return {
                "ok": False,
                "status": "blocked",
                "error": getattr(plan, "blocked_reason", None) or "Anchor-span routing blocked.",
                "plan": plan_dict,
            }

    esd_pin_pairs_mm, esd_pin_pairs_mil = (
        _extract_esd_pin_pairs_payload(board)
        if (board is not None and waive_esd_unrouted)
        else ([], [])
    )

    clean_args = {k: v for k, v in args.items() if v is not None and k != "gateway_ops"}
    reply: dict[str, Any] | None = None
    attempts = 0
    for attempt in range(max_retries + 1):
        attempts = attempt + 1
        native_patches = [_anchor_span_patch_to_native_mil(p) for p in patch_dicts]
        ask_args = {
            **clean_args,
            "patches": native_patches,
            "sync_rules": bool(sync_rules) if attempt == 0 else False,
            "diff_pairs": diff_pairs,
            "equal_groups": equal_groups,
            "waive_esd_unrouted": waive_esd_unrouted,
            "esd_pin_pairs_mm": esd_pin_pairs_mm,
            "esd_pin_pairs_mil": esd_pin_pairs_mil,
        }
        reply = dict(bridge.panel_mailbox.ask(peer, "orchestrate", ask_args))
        if not reply.get("ok"):
            break
        if (
            reply.get("rolledBack")
            and reply.get("newErrorSamples")
            and attempt < max_retries
            and board_path
        ):
            new_keepouts = _extract_conflict_keepouts_mm(reply.get("newErrorSamples"))
            if new_keepouts:
                extra_keepouts.extend(new_keepouts)
                board = load_board_cached(Path(board_path))
                retry_args = dict(clean_args)
                retry_args.pop("patch_refs", None)
                if not retry_args.get("pair") and not retry_args.get("nets") and patch_dicts:
                    retry_nets = _infer_nets_from_patches(patch_dicts)
                    if retry_nets:
                        retry_args["nets"] = retry_nets
                plan, plan_dict = _plan_anchor_routes_with_optional_dsn(
                    board,
                    retry_args,
                    extra_keepouts_mm=extra_keepouts,
                )
                if plan_dict.get("patches"):
                    patch_dicts = list(plan_dict.get("patches", []))
                    continue
        break

    final_reply = reply or {"ok": False, "error": "No reply from panel."}
    ok = bool(final_reply.get("committed")) if patch_dicts else bool(final_reply.get("ok"))
    result: dict[str, Any] = {
        **final_reply,
        "ok": ok,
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
