"""Model-facing attributes for MCP results. Never change stored domain records."""

from typing import Any

_DIGESTS = {
    "source_sha256",
    "canonical_sha256",
    "head_source_sha256",
    "head_canonical_sha256",
}
_WORKSPACE = {"eprjphys_workbench_sync", "eprjphys_workbench_workspace"}
_SESSION = {"eprjphys_workbench_current", "eprjphys_workbench_drc"}
_PEER_INTERNAL = {
    "connected_at",
    "last_seen_at",
    "last_pong_at",
    "build_stamp",
    "bridge_version",
}
_WAVEFORM_EYE_CURVES = {"traces_mv", "high_mv", "low_mv"}
_WAVEFORM_TDR_CURVES = {"time_ps", "rho", "z_ohm", "step"}
_WAVEFORM_EQ_CURVES = {"high_mv", "low_mv"}


def _waveform_eq_stage(stage: dict[str, Any]) -> dict[str, Any]:
    view = dict(stage)
    for key in ("pda", "statistical_eye"):
        sub = view.get(key)
        if isinstance(sub, dict):
            view[key] = {k: v for k, v in sub.items() if k not in _WAVEFORM_EQ_CURVES}
    return view


def _waveform_lane(lane: dict[str, Any], *, compact: bool) -> dict[str, Any]:
    view = dict(lane)
    eye = view.get("eye")
    if isinstance(eye, dict):
        skip_eye = _WAVEFORM_EYE_CURVES if compact else {"traces_mv"}
        view["eye"] = {k: v for k, v in eye.items() if k not in skip_eye}
    if compact:
        tdr = view.get("tdr")
        if isinstance(tdr, dict):
            view["tdr"] = {k: v for k, v in tdr.items() if k not in _WAVEFORM_TDR_CURVES}
        eq = view.get("equalization")
        if isinstance(eq, dict):
            eq_view = dict(eq)
            for stage_key in ("before", "after"):
                stage = eq_view.get(stage_key)
                if isinstance(stage, dict):
                    eq_view[stage_key] = _waveform_eq_stage(stage)
            view["equalization"] = eq_view
    return view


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
            skip.update(("project_uuid", "document_uuid"))
            if tool == "eprjphys_workbench_sync":
                skip.update(("repo_root", "board_path"))
        view = {k: v for k, v in payload.items() if k not in skip}
        if isinstance(payload.get("status"), dict):
            view["status"] = _revision(payload["status"], nested=True, compact=compact)
        return view
    if tool == "eprjphys_vcs_status":
        view = _revision(payload, nested=False, compact=compact)
        if isinstance(view.get("head_commit"), dict):
            view["head_commit"] = _commit(view["head_commit"], compact)
        return view
    if tool == "eprjphys_vcs_commit":
        return _commit(payload, compact)
    if tool == "eprjphys_vcs_log":
        return {**payload, "commits": [_commit(row, compact) for row in payload["commits"]]}
    if tool == "eprjphys_ci_run" and compact:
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
        return {k: v for k, v in payload.items() if k != "id"}
    if tool == "eprjphys_workbench_history" and compact:
        return {k: v for k, v in payload.items() if k != "geometry_hash"}
    if tool == "eprjphys_signal_waveform":
        lanes = payload.get("lanes")
        if not isinstance(lanes, list):
            return payload
        return {
            **payload,
            "lanes": [
                _waveform_lane(lane, compact=compact) if isinstance(lane, dict) else lane
                for lane in lanes
            ],
        }
    return payload
