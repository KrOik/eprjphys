"""Shared panel selection and immutable PCB cache lookup for preview and application."""

from collections.abc import Mapping
from typing import Any

from eprjphys.services.runtime_contracts import (
    RuntimeContextProtocol as McpRuntimeContext,
)
from eprjphys.services.runtime_contracts import (
    ServiceError as McpToolError,
)
from eprjphys.services.runtime_contracts import (
    current_bridge,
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
                "on `http://127.0.0.1:49620/mcp`) with the EprjPhys extension enabled "
                "and the target PCB active.",
            ],
            retry_safe=True,
        )
    return bridge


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
                "Synchronize the PCB first with `eprjphys_workbench_sync`.",
            ],
        )
    return entry


def bound_live_snapshot(
    runtime: McpRuntimeContext | None,
    *,
    target_client_id: str | None,
    target_document_uuid: str | None,
    bridge: Any = None,
) -> tuple[str, Any]:
    """Keep the resolved panel identity and token together when selecting a live source."""
    active_bridge = bridge if bridge is not None else _require_bridge(runtime, action="bound_board")
    # Resolve identity and token from the same mailbox snapshot: a panel may
    # have navigated to a different PCB by the time a second read returns.
    panels = active_bridge.panel_mailbox.peers(active_bridge.lease_manager)
    peer, _, _ = active_bridge.lease_manager.resolve_target(
        panel_rows=panels,
        target_client_id=target_client_id,
        target_document_uuid=target_document_uuid,
    )
    for panel in panels:
        if isinstance(panel, Mapping) and panel.get("client_id") == peer.client_id:
            tok = panel.get("board_token")
            if isinstance(tok, str) and tok.strip():
                entry = _cached_board_entry(
                    active_bridge,
                    board_token=tok.strip(),
                    project_uuid=panel.get("project_uuid"),
                    document_uuid=panel.get("document_uuid"),
                )
                return peer.client_id, entry
    raise McpToolError(
        "Synchronize the selected PCB with `eprjphys_workbench_sync` first.",
        error_code="BOARD_NOT_SYNCHRONIZED",
        recovery_hints=[
            "Run `eprjphys_workbench_sync` on the active JLC EDA tab before planning or "
            "applying live routing patches.",
        ],
        retry_safe=False,
    )
