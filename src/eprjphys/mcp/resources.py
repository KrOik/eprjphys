"""First-class MCP v2 Resources and URI Templates (`eprjphys://...`).

Registered resources & templates:
- `eprjphys://system/status`
- `eprjphys://peers/online`
- `eprjphys://boards/{board_ref}/summary`
- `eprjphys://boards/{board_ref}/nets/{net_name}`
- `eprjphys://artifacts/{artifact_id}`
- `eprjphys://artifacts/{artifact_id}/chunk/{offset}/{limit}`
- `eprjphys://artifacts/{artifact_id}/slice/{json_pointer}`
"""

import contextlib
import json
import re
import urllib.parse
from pathlib import Path
from typing import Any

import mcp.types as types
from mcp.shared.exceptions import MCPError

from eprjphys.core.ir import BoardGeometry
from eprjphys.mcp.artifacts import (
    MAX_SUMMARY_CACHED_NETS,
    ArtifactNotFoundError,
    ArtifactResourceStore,
    ArtifactSliceError,
    ArtifactStoreError,
)
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.server.build_info import get_abi_fingerprint, get_build_info
from eprjphys.services.runtime_contracts import register_board_resource_cacher

RESOURCE_SCHEME: str = "eprjphys"
JSON_MIME_TYPE: str = "application/json"

SYSTEM_STATUS_URI: str = "eprjphys://system/status"
PEERS_ONLINE_URI: str = "eprjphys://peers/online"

TOOL_INPUT_TEMPLATE: str = "eprjphys://schemas/{tool}/input"
BOARD_SUMMARY_TEMPLATE: str = "eprjphys://boards/{board_ref}/summary"
BOARD_NET_TEMPLATE: str = "eprjphys://boards/{board_ref}/nets/{net_name}"
ARTIFACT_TEMPLATE: str = "eprjphys://artifacts/{artifact_id}"
ARTIFACT_CHUNK_TEMPLATE = "eprjphys://artifacts/{artifact_id}/chunk/{offset}/{limit}"
ARTIFACT_SLICE_TEMPLATE: str = "eprjphys://artifacts/{artifact_id}/slice/{json_pointer}"


def cache_board_geometry_resources(
    store: ArtifactResourceStore,
    board_ref: str,
    board: BoardGeometry,
) -> dict[str, Any]:
    """Serialize a `BoardGeometry` into `store` for `eprjphys://boards/{board_ref}/...`."""
    copper_layers = [
        {
            "name": layer.name,
            "index": layer.index,
            "thickness_um": round(layer.thickness_m * 1e6, 3),
            "material": layer.material,
        }
        for layer in board.stackup
        if layer.kind == "copper"
    ]
    all_nets: set[str] = set(board.nets.keys())
    for pad in board.pads:
        if pad.net:
            all_nets.add(pad.net)
    for via in board.vias:
        if via.net:
            all_nets.add(via.net)
    for tr in board.traces:
        if tr.net:
            all_nets.add(tr.net)
    for poly in board.polygons:
        if poly.net:
            all_nets.add(poly.net)
    for pour in board.pours:
        if pour.net:
            all_nets.add(pour.net)

    sorted_nets = sorted(all_nets)
    valid_nets = frozenset(all_nets)
    summary: dict[str, Any] = {
        "board_ref": board_ref,
        "name": board.name,
        "source_eda": board.source_eda,
        "stackup_preset": board.stackup_preset,
        "counts": {
            "copper_layers": len(copper_layers),
            "total_layers": len(board.stackup),
            "nets": len(sorted_nets),
            "components": len(board.components),
            "pads": len(board.pads),
            "vias": len(board.vias),
            "traces": len(board.traces),
            "polygons": len(board.polygons),
            "pours": len(board.pours),
        },
        "copper_layers": copper_layers,
        "net_names_sample": sorted_nets[:MAX_SUMMARY_CACHED_NETS],
    }

    def _load_net(net_name: str) -> dict[str, Any] | None:
        if net_name not in valid_nets:
            return None
        return _serialize_board_net(board_ref, board, net_name)

    store.put_board_snapshot(
        board_ref,
        summary,
        nets=None,
        merge_nets=False,
        net_loader=_load_net,
    )
    return summary


def _serialize_board_net(board_ref: str, board: BoardGeometry, net_name: str) -> dict[str, Any]:
    pads = [
        {
            "refdes": p.refdes,
            "pin": p.pin,
            "layer": p.layer,
            "x_mm": round(p.x_mm, 4),
            "y_mm": round(p.y_mm, 4),
            "width_mm": round(p.width_mm, 4),
            "height_mm": round(p.height_mm, 4),
            "drill_mm": round(p.drill_mm, 4),
        }
        for p in board.pads
        if p.net == net_name
    ]
    vias = [
        {
            "x_mm": round(v.x_mm, 4),
            "y_mm": round(v.y_mm, 4),
            "drill_mm": round(v.drill_mm, 4),
            "pad_mm": round(v.pad_mm, 4),
            "start_layer": v.start_layer,
            "end_layer": v.end_layer,
        }
        for v in board.vias
        if v.net == net_name
    ]
    traces = [
        {
            "layer": t.layer,
            "start_mm": [round(t.start_mm[0], 4), round(t.start_mm[1], 4)],
            "end_mm": [round(t.end_mm[0], 4), round(t.end_mm[1], 4)],
            "width_mm": round(t.width_mm, 4),
        }
        for t in board.traces
        if t.net == net_name
    ]
    polygon_count = sum(1 for poly in board.polygons if poly.net == net_name)
    pour_count = sum(1 for pour in board.pours if pour.net == net_name)
    return {
        "board_ref": board_ref,
        "net_name": net_name,
        "counts": {
            "pads": len(pads),
            "vias": len(vias),
            "traces": len(traces),
            "polygons": polygon_count,
            "pours": pour_count,
        },
        "pads": pads,
        "vias": vias,
        "traces": traces,
    }


def list_static_and_cached_resources(runtime: McpRuntimeContext) -> list[types.Resource]:
    """Build `resources/list` descriptors for static system endpoints and live cached artifacts."""
    resources: list[types.Resource] = [
        types.Resource(
            name="system_status",
            title="EprjPhys Daemon & Runtime Status",
            uri=SYSTEM_STATUS_URI,
            description=(
                "Build/ABI fingerprint, active profile, permitted toolsets, artifact cache stats, "
                "and RED telemetry summary."
            ),
            mimeType=JSON_MIME_TYPE,
        ),
        types.Resource(
            name="peers_online",
            title="Connected JLC EDA Pro Panels",
            uri=PEERS_ONLINE_URI,
            description=(
                "Currently registered JLC EDA Pro editor tabs, active lease holder, and "
                "active PCB document UUIDs."
            ),
            mimeType=JSON_MIME_TYPE,
        ),
    ]

    for board_ref in runtime.artifacts.list_board_refs()[:32]:
        resources.append(
            types.Resource(
                name=f"board_{board_ref}_summary",
                title=f"Board Summary ({board_ref})",
                uri=f"eprjphys://boards/{urllib.parse.quote(board_ref, safe='')}/summary",
                description=f"Cached stackup, net counts, and topology digest for {board_ref}.",
                mimeType=JSON_MIME_TYPE,
            )
        )

    for art in runtime.artifacts.list_artifacts()[:32]:
        aid = str(art["artifact_id"])
        tool = str(art.get("tool_name") or "tool")
        resources.append(
            types.Resource(
                name=f"artifact_{aid}",
                title=f"Tool Artifact {aid} ({tool})",
                uri=f"eprjphys://artifacts/{urllib.parse.quote(aid, safe='')}",
                description=(
                    f"Full structured output stored by {tool} ({art.get('size_bytes', 0)} bytes)."
                ),
                mimeType=JSON_MIME_TYPE,
                size=int(art["size_bytes"]) if isinstance(art.get("size_bytes"), int) else None,
            )
        )

    return resources


def list_resource_templates() -> list[types.ResourceTemplate]:
    """Build `resources/templates/list` RFC 6570 URI templates."""
    return [
        types.ResourceTemplate(
            name="tool_input",
            title="Documented Tool Input Schema",
            uriTemplate=TOOL_INPUT_TEMPLATE,
            description="Input fields, constraints and nested configuration help for one tool.",
            mimeType=JSON_MIME_TYPE,
        ),
        types.ResourceTemplate(
            name="board_summary",
            title="Cached Board Summary",
            uriTemplate=BOARD_SUMMARY_TEMPLATE,
            description=(
                "Stackup layers, component/pad/via/trace counts, and net digest for a board_ref."
            ),
            mimeType=JSON_MIME_TYPE,
        ),
        types.ResourceTemplate(
            name="board_net_geometry",
            title="Board Net Geometry Slice",
            uriTemplate=BOARD_NET_TEMPLATE,
            description="Pad, via, and trace segment geometry for a specific net on board_ref.",
            mimeType=JSON_MIME_TYPE,
        ),
        types.ResourceTemplate(
            name="tool_artifact",
            title="Stored Full Tool Output Artifact",
            uriTemplate=ARTIFACT_TEMPLATE,
            description=("Full JSON result for a response exceeding its inline character budget."),
            mimeType=JSON_MIME_TYPE,
        ),
        types.ResourceTemplate(
            name="tool_artifact_chunk",
            title="Stored Tool Result by Character Offset",
            uriTemplate=ARTIFACT_CHUNK_TEMPLATE,
            description=(
                "Start at offset 0 with limit 1..8192 Unicode characters. "
                "Follow next_uri only as needed. Join text chunks before parsing JSON."
            ),
            mimeType=JSON_MIME_TYPE,
        ),
        types.ResourceTemplate(
            name="tool_artifact_slice",
            title="JSON-Pointer Slice of Stored Tool Artifact",
            uriTemplate=ARTIFACT_SLICE_TEMPLATE,
            description=(
                "RFC 6901 JSON-pointer subtree extracted from a stored artifact "
                "(e.g. eprjphys://artifacts/a_123/slice/hotspots/0)."
            ),
            mimeType=JSON_MIME_TYPE,
        ),
    ]


def _build_system_status_payload(
    runtime: McpRuntimeContext,
    *,
    tool_catalog_hash: str,
) -> dict[str, Any]:
    build_info = get_build_info()
    bridge = runtime.bridge_server
    bridge_abi = getattr(bridge, "abi_fingerprint", None) if bridge is not None else None
    abi_fp = bridge_abi if isinstance(bridge_abi, str) and bridge_abi else get_abi_fingerprint()

    online_peer_count = 0
    scheduler_snapshot: dict[str, Any] | None = None
    if bridge is not None:
        lease_mgr = getattr(bridge, "lease_manager", None)
        if lease_mgr is not None:
            with contextlib.suppress(Exception):
                if hasattr(lease_mgr, "evict_expired"):
                    lease_mgr.evict_expired()
                status_dict = lease_mgr.status()
                peers = status_dict.get("peers")
                if isinstance(peers, list):
                    online_peer_count = len(peers)
        scheduler = getattr(bridge, "scheduler", None)
        if scheduler is not None and hasattr(scheduler, "snapshot"):
            with contextlib.suppress(Exception):
                scheduler_snapshot = scheduler.snapshot()

    active_toolsets = sorted(runtime.catalog.permitted_toolsets(runtime)) if runtime.catalog else []

    payload: dict[str, Any] = {
        "ok": True,
        "build": build_info,
        "abi_fingerprint": abi_fp,
        "tool_catalog_sha256": tool_catalog_hash,
        "profile": runtime.profile,
        "enable_unsafe": runtime.enable_unsafe,
        "dynamic_toolsets": runtime.dynamic_toolsets,
        "active_toolsets": active_toolsets,
        "bridge_attached": bridge is not None,
        "online_peer_count": online_peer_count,
        "artifact_store": runtime.artifacts.stats(),
        "metrics": runtime.metrics.snapshot(),
    }
    if scheduler_snapshot is not None:
        payload["scheduler"] = scheduler_snapshot
    return payload


def _build_peers_online_payload(runtime: McpRuntimeContext) -> dict[str, Any]:
    bridge = runtime.bridge_server
    if bridge is None:
        return {
            "ok": True,
            "bridge_attached": False,
            "online": False,
            "active_client_id": None,
            "lease_term": 0,
            "peers": [],
            "panels": [],
        }

    lease_mgr = getattr(bridge, "lease_manager", None)
    if lease_mgr is None:
        return {
            "ok": True,
            "bridge_attached": True,
            "online": False,
            "active_client_id": None,
            "lease_term": 0,
            "peers": [],
            "panels": [],
        }

    if hasattr(lease_mgr, "evict_expired"):
        lease_mgr.evict_expired()
    status_dict = lease_mgr.status() if hasattr(lease_mgr, "status") else {}
    peers = list(status_dict.get("peers") or [])

    panels: list[Any] = []
    mailbox = getattr(bridge, "panel_mailbox", None)
    if mailbox is not None and hasattr(mailbox, "peers"):
        with contextlib.suppress(Exception):
            panels = list(mailbox.peers(lease_mgr))

    return {
        "ok": True,
        "bridge_attached": True,
        "online": len(peers) > 0,
        "active_client_id": status_dict.get("active_client_id"),
        "lease_term": status_dict.get("lease_term", 0),
        "peers": peers,
        "panels": panels,
    }


def _try_populate_from_bridge_board_cache(runtime: McpRuntimeContext, board_ref: str) -> bool:
    """Fallback lookup from `BridgeServer` board cache when `board_ref` is a `board_token`."""
    if board_ref.startswith("c_"):
        return False
    bridge = runtime.bridge_server
    if bridge is None:
        return False
    getter = getattr(bridge, "get_cached_board", None) or getattr(bridge, "_get_cached_board", None)
    entry: Any = None
    if callable(getter):
        with contextlib.suppress(Exception):
            entry = getter(board_ref)
    if entry is None:
        cache_map = getattr(bridge, "_board_cache", None)
        if isinstance(cache_map, dict):
            entry = cache_map.get(board_ref)
    board = getattr(entry, "board", None)
    if isinstance(board, BoardGeometry):
        cache_board_geometry_resources(runtime.artifacts, board_ref, board)
        return True
    return False


def _try_populate_from_handle_store(runtime: McpRuntimeContext, board_ref: str) -> bool:
    """Fallback lookup from vault-scoped `runtime.handles` for handle-backed boards."""
    handles = getattr(runtime, "handles", None)
    if handles is None:
        return False
    try:
        record = handles.resolve(board_ref, expected_prefix="c")
    except Exception:
        return False
    payload = getattr(record, "payload", None)
    if not isinstance(payload, dict):
        return False
    board_path = payload.get("board_path")
    if not isinstance(board_path, str) or not board_path.strip():
        return False
    pcb_index = payload.get("pcb_index")
    try:
        from eprjphys.services.board_service import load_board_for_scope

        board = load_board_for_scope(Path(board_path), pcb_index=pcb_index)
    except Exception:
        return False
    if isinstance(board, BoardGeometry):
        cache_board_geometry_resources(runtime.artifacts, board_ref, board)
        return True
    return False


def _try_populate_board_snapshot(runtime: McpRuntimeContext, board_ref: str) -> bool:
    """Populate a board snapshot from bridge cache or vault-scoped handle store."""
    return _try_populate_from_bridge_board_cache(
        runtime, board_ref
    ) or _try_populate_from_handle_store(runtime, board_ref)


def read_eprjphys_resource(
    uri: Any,
    *,
    runtime: McpRuntimeContext,
    tool_catalog_hash: str = "",
) -> types.ReadResourceResult:
    """Resolve an `eprjphys://...` URI and return `mcp.types.ReadResourceResult`."""
    uri_str = str(uri).strip()
    parsed = urllib.parse.urlsplit(uri_str)
    if parsed.scheme.lower() != RESOURCE_SCHEME:
        raise MCPError(
            code=types.INVALID_PARAMS,
            message=f"Unsupported resource URI scheme in {uri_str!r}; expected 'eprjphys://'.",
            data={"uri": uri_str, "error_code": "UNSUPPORTED_RESOURCE_SCHEME"},
        )

    authority = parsed.netloc.lower()
    raw_path = parsed.path.lstrip("/")

    payload: Any
    if authority == "system" and raw_path.rstrip("/") == "status":
        payload = _build_system_status_payload(
            runtime,
            tool_catalog_hash=tool_catalog_hash,
        )
    elif authority == "peers" and raw_path.rstrip("/") == "online":
        payload = _build_peers_online_payload(runtime)
    elif authority == "schemas":
        name, _, kind = raw_path.partition("/")
        catalog = runtime.catalog
        tool = catalog.get(name) if catalog is not None and kind == "input" else None
        dynamic = runtime.dynamic_toolsets
        if catalog and dynamic and kind == "input" and name in catalog.dispatch_tools:
            payload = catalog.dispatch_tools[name].input_schema
        elif (
            tool is not None
            and catalog is not None
            and catalog.is_permitted_by_runtime(tool, runtime)
        ):
            payload = tool.public_input_schema(runtime.profile)
        else:
            raise MCPError(
                code=types.INVALID_PARAMS,
                message="Input schema not available in this profile.",
                data={"uri": uri_str, "error_code": "SCHEMA_NOT_FOUND"},
            )
    elif authority == "boards":
        segments = raw_path.split("/", 2)
        if len(segments) == 2 and segments[1] == "summary" and segments[0]:
            board_ref = urllib.parse.unquote(segments[0]).strip()
            summary = runtime.artifacts.get_board_summary(board_ref)
            if summary is None and _try_populate_board_snapshot(runtime, board_ref):
                summary = runtime.artifacts.get_board_summary(board_ref)
            if summary is None:
                raise MCPError(
                    code=types.INVALID_PARAMS,
                    message=(
                        f"Board summary for {board_ref!r} is not cached or has expired. "
                        f"Run a board inspection tool first."
                    ),
                    data={"uri": uri_str, "error_code": "BOARD_NOT_FOUND", "board_ref": board_ref},
                )
            payload = summary
        elif len(segments) == 3 and segments[1] == "nets" and segments[0] and segments[2]:
            board_ref = urllib.parse.unquote(segments[0]).strip()
            net_name = urllib.parse.unquote(segments[2]).strip()
            net_slice = runtime.artifacts.get_board_net(board_ref, net_name)
            if (
                net_slice is None
                and not runtime.artifacts.has_board_net_loader(board_ref)
                and _try_populate_board_snapshot(runtime, board_ref)
            ):
                net_slice = runtime.artifacts.get_board_net(board_ref, net_name)
            if net_slice is None:
                raise MCPError(
                    code=types.INVALID_PARAMS,
                    message=(
                        f"Net {net_name!r} on board {board_ref!r} was not found in the active "
                        f"board resource cache."
                    ),
                    data={
                        "uri": uri_str,
                        "error_code": "BOARD_NET_NOT_FOUND",
                        "board_ref": board_ref,
                        "net_name": net_name,
                    },
                )
            payload = net_slice
        else:
            raise MCPError(
                code=types.INVALID_PARAMS,
                message=(
                    f"Unrecognized board resource path in {uri_str!r}. Expected "
                    f"'{BOARD_SUMMARY_TEMPLATE}' or '{BOARD_NET_TEMPLATE}'."
                ),
                data={"uri": uri_str, "error_code": "INVALID_RESOURCE_URI"},
            )
    elif authority == "artifacts":
        segments = raw_path.split("/", 2)
        if len(segments) == 1 and segments[0]:
            artifact_id = urllib.parse.unquote(segments[0]).strip()
            try:
                payload = runtime.artifacts.get_payload(artifact_id)
            except ArtifactNotFoundError as exc:
                raise MCPError(
                    code=types.INVALID_PARAMS,
                    message=str(exc),
                    data={
                        "uri": uri_str,
                        "error_code": exc.error_code,
                        "artifact_id": artifact_id,
                    },
                ) from exc
        elif len(segments) == 3 and segments[1] == "chunk":
            artifact_id = segments[0]
            match = re.fullmatch(r"([0-9]{1,18})/([0-9]{1,4})", segments[2])
            if not match or parsed.query or parsed.fragment or parsed.path != "/" + raw_path:
                raise MCPError(
                    code=types.INVALID_PARAMS,
                    message=f"Expected {ARTIFACT_CHUNK_TEMPLATE}.",
                    data={"error_code": "INVALID_ARTIFACT_CHUNK"},
                )
            try:
                payload = runtime.artifacts.get_chunk(
                    artifact_id, int(match[1]), int(match[2]), budget=runtime.max_inline_chars
                )
            except ArtifactStoreError as exc:
                raise MCPError(
                    code=types.INVALID_PARAMS,
                    message=str(exc),
                    data={"error_code": exc.error_code, "artifact_id": artifact_id},
                ) from exc
        elif len(segments) >= 2 and segments[1] == "slice" and segments[0]:
            artifact_id = urllib.parse.unquote(segments[0]).strip()
            raw_pointer = segments[2] if len(segments) == 3 else ""
            try:
                sliced_value = runtime.artifacts.get_slice(artifact_id, raw_pointer)
            except (ArtifactNotFoundError, ArtifactSliceError, ArtifactStoreError) as exc:
                raise MCPError(
                    code=types.INVALID_PARAMS,
                    message=str(exc),
                    data={
                        "uri": uri_str,
                        "error_code": exc.error_code,
                        "artifact_id": artifact_id,
                        "pointer": raw_pointer,
                    },
                ) from exc
            payload = (
                sliced_value
                if isinstance(sliced_value, dict)
                else {
                    "artifact_id": artifact_id,
                    "pointer": urllib.parse.unquote(raw_pointer),
                    "value": sliced_value,
                }
            )
        else:
            raise MCPError(
                code=types.INVALID_PARAMS,
                message=(
                    f"Unrecognized artifact resource path in {uri_str!r}. Expected "
                    f"'{ARTIFACT_TEMPLATE}', '{ARTIFACT_CHUNK_TEMPLATE}' "
                    f"or '{ARTIFACT_SLICE_TEMPLATE}'."
                ),
                data={"uri": uri_str, "error_code": "INVALID_RESOURCE_URI"},
            )
    else:
        raise MCPError(
            code=types.INVALID_PARAMS,
            message=f"Unknown EprjPhys resource {uri_str!r}.",
            data={"uri": uri_str, "error_code": "RESOURCE_NOT_FOUND"},
        )

    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    return types.ReadResourceResult(
        contents=[
            types.TextResourceContents(
                uri=uri_str,
                mimeType=JSON_MIME_TYPE,
                text=serialized,
            )
        ]
    )


register_board_resource_cacher(cache_board_geometry_resources)

__all__ = [
    "ARTIFACT_CHUNK_TEMPLATE",
    "ARTIFACT_SLICE_TEMPLATE",
    "ARTIFACT_TEMPLATE",
    "BOARD_NET_TEMPLATE",
    "BOARD_SUMMARY_TEMPLATE",
    "JSON_MIME_TYPE",
    "PEERS_ONLINE_URI",
    "RESOURCE_SCHEME",
    "SYSTEM_STATUS_URI",
    "TOOL_INPUT_TEMPLATE",
    "cache_board_geometry_resources",
    "list_resource_templates",
    "list_static_and_cached_resources",
    "read_eprjphys_resource",
]
