"""Model-facing attributes for MCP results. Never change stored domain records."""

from typing import Any

_DIGESTS = {
    "source_sha256",
    "canonical_sha256",
    "head_source_sha256",
    "head_canonical_sha256",
}
_WORKSPACE = {"eprjphys_workbench_mirror", "eprjphys_workbench_directory"}
_SESSION = {"eprjphys_workbench_current", "eprjphys_workbench_native"}
_PEER_INTERNAL = {
    "connected_at",
    "last_seen_at",
    "last_pong_at",
    "build_stamp",
    "bridge_version",
}


def _revision(status: dict[str, Any], *, nested: bool, compact: bool) -> dict[str, Any]:
    skip = set(_DIGESTS)
    if nested:
        skip.add("repo_root")
        if compact:
            skip.update(("board_relpath", "branches_count", "tags_count"))
            if status.get("initialized") is True:
                skip.add("initialized")
    if compact and status.get("state") in {
        "clean",
        "metadata_only_change",
        "modified",
        "untracked",
    }:
        skip.update(("raw_changed", "canonical_changed"))
    if not status.get("active_locks"):
        skip.add("active_locks")
    if not status.get("all_locks") or status.get("all_locks") == status.get("active_locks"):
        skip.add("all_locks")
    return {key: value for key, value in status.items() if key not in skip}


def _commit(row: dict[str, Any], compact: bool) -> dict[str, Any]:
    return {
        k: v
        for k, v in row.items()
        if k not in _DIGESTS and not (compact and k in {"tags", "checks", "summary"} and not v)
    }


def result_view(tool: str, payload: dict[str, Any], detail: str) -> dict[str, Any]:
    """Remove known transport/audit fields only, retaining unknown evidence and warnings."""
    if detail not in ("compact", "standard") or payload.get("ok") is not True:
        return payload
    compact = detail == "compact"
    if tool in _WORKSPACE:
        skip = {"geometry_hash"}
        if compact and payload.get("board_ref"):
            skip.update(("board_token", "project_uuid", "document_uuid"))
            if tool == "eprjphys_workbench_mirror":
                skip.update(("repo_root", "board_path"))
        view = {k: v for k, v in payload.items() if k not in skip}
        if isinstance(payload.get("status"), dict):
            view["status"] = _revision(payload["status"], nested=True, compact=compact)
        return view
    if tool == "eprjphys_chronicle_overview":
        view = _revision(payload, nested=False, compact=compact)
        if isinstance(view.get("head_commit"), dict):
            view["head_commit"] = _commit(view["head_commit"], compact)
        return view
    if tool == "eprjphys_chronicle_snapshot":
        return _commit(payload, compact)
    if tool == "eprjphys_chronicle_timeline":
        return {**payload, "commits": [_commit(row, compact) for row in payload["commits"]]}
    if tool == "eprjphys_gate_verdict" and compact:
        skip = {"duration_ms", "schema_version"}
        if payload.get("source_integrity_verified") is True:
            skip.add("source_sha256")
        return {k: v for k, v in payload.items() if k not in skip and v is not None}
    if tool == "eprjphys_workbench_peers" and compact:
        view = dict(payload)
        view["peers"] = [
            {k: v for k, v in row.items() if k not in _PEER_INTERNAL and v is not None}
            for row in payload.get("peers", [])
        ]
        view["cached_boards"] = [
            {k: v for k, v in row.items() if k != "geometry_hash" and v is not None}
            for row in payload.get("cached_boards", [])
        ]
        return view
    if tool in _SESSION and compact:
        return {k: v for k, v in payload.items() if k not in {"id", "board_token"}}
    if tool == "eprjphys_workbench_activity" and compact:
        return {k: v for k, v in payload.items() if k not in {"geometry_hash", "board_token"}}
    return payload
