"""Unit tests for the shared `services/board_selector.py` resolver and its three facades."""

from __future__ import annotations

import io
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from eprjphys.demo import demo_board_path
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.handle_store import HandleStore
from eprjphys.mcp.middleware import McpToolError
from eprjphys.mcp.routers import board as board_router
from eprjphys.services import intent_service, kit_service, vcs_service
from eprjphys.services.board_selector import (
    get_runtime_handle_store,
    paths_match_board_handle,
    resolve_board_handle_record,
    resolve_board_source,
    resolve_board_token_path,
    resolve_live_panel_board_path,
)
from eprjphys.services.board_service import compute_board_snapshot_fingerprint


def _call_facade(
    facade: str,
    runtime: McpRuntimeContext,
    *,
    board_path: str | None = None,
    board_ref: str | None = None,
    board_token: str | None = None,
    target_client_id: str | None = None,
    target_document_uuid: str | None = None,
) -> Path | None:
    if facade == "mcp":
        source = board_router.resolve_request_board_source(
            runtime,
            board_path=board_path,
            board_ref=board_ref,
            board_token=board_token,
            target_client_id=target_client_id,
            target_document_uuid=target_document_uuid,
            allow_live_bound=bool(target_client_id or target_document_uuid),
        )
        return source.board_path
    if facade == "intent":
        path, _ = intent_service.resolve_board_selector(
            runtime,
            board_path=board_path,
            board_ref=board_ref,
            board_token=board_token,
            target_client_id=target_client_id,
            target_document_uuid=target_document_uuid,
            allow_live_panel=bool(target_client_id or target_document_uuid),
        )
        return path
    if facade == "vcs":
        return vcs_service.resolve_board_path_from_selectors(
            runtime,
            board_path=board_path,
            board_ref=board_ref,
            board_token=board_token,
        )
    raise AssertionError(f"Unknown facade: {facade}")


def test_get_runtime_handle_store_is_lifespan_scoped_across_facades() -> None:
    rt_a = McpRuntimeContext(log_stream=io.StringIO())
    rt_b = McpRuntimeContext(log_stream=io.StringIO())
    assert get_runtime_handle_store(rt_a) is rt_a.handles
    assert board_router.get_runtime_handle_store(rt_a) is rt_a.handles
    assert intent_service.get_runtime_handle_store(rt_a) is rt_a.handles
    assert kit_service.resolve_runtime_handles(rt_a) is rt_a.handles
    assert get_runtime_handle_store(rt_a) is not get_runtime_handle_store(rt_b)

    # Fallback on minimal runtime without `.handles` is shared across facades and instance-scoped.
    fake_a = SimpleNamespace(artifacts=SimpleNamespace())
    fake_b = SimpleNamespace(artifacts=SimpleNamespace())
    store_a = board_router.get_runtime_handle_store(fake_a)  # type: ignore[arg-type]
    assert isinstance(store_a, HandleStore)
    assert intent_service.get_runtime_handle_store(fake_a) is store_a  # type: ignore[arg-type]
    assert kit_service.resolve_runtime_handles(fake_a) is store_a  # type: ignore[arg-type]
    assert get_runtime_handle_store(fake_b) is not store_a  # type: ignore[arg-type]
    assert isinstance(get_runtime_handle_store(None), HandleStore)


def test_paths_match_board_handle_accepts_eprj3_child_file(tmp_path: Path) -> None:
    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    eprj3_file = project_dir / "board.eprj3"
    eprj3_file.write_text("{}", encoding="utf-8")
    other_file = project_dir / "board.epro2"
    other_file.write_bytes(b"zip")
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    outside_eprj3 = other_dir / "board.eprj3"
    outside_eprj3.write_text("{}", encoding="utf-8")

    assert paths_match_board_handle(project_dir, project_dir) is True
    assert paths_match_board_handle(eprj3_file, project_dir) is True
    assert paths_match_board_handle(other_file, project_dir) is False
    assert paths_match_board_handle(outside_eprj3, project_dir) is False


@pytest.mark.parametrize("facade", ["mcp", "intent", "vcs"])
def test_all_facades_enforce_stale_snapshot_checks(tmp_path: Path, facade: str) -> None:
    board_copy = tmp_path / "demo.epro2"
    shutil.copy2(demo_board_path(), board_copy)
    fp = compute_board_snapshot_fingerprint(board_copy, refresh=True)
    assert fp is not None

    runtime = McpRuntimeContext(log_stream=io.StringIO())
    ref = runtime.mint_board_ref(board_copy, fingerprint=fp)

    # Fresh handle resolves identically across all facades.
    assert _call_facade(facade, runtime, board_ref=ref) == board_copy.resolve()

    # Stale fingerprint -> HANDLE_CONFLICT with reason == stale_board_snapshot.
    stale_runtime = McpRuntimeContext(log_stream=io.StringIO())
    stale_ref = stale_runtime.mint_board_ref(board_copy, fingerprint="deadbeef_stale")
    with pytest.raises(McpToolError) as exc_info:
        _call_facade(facade, stale_runtime, board_ref=stale_ref)
    assert exc_info.value.error_code == "HANDLE_CONFLICT"
    assert exc_info.value.details is not None
    assert exc_info.value.details["reason"] == "stale_board_snapshot"

    # Deleted / unloadable board -> HANDLE_CONFLICT with reason == stale_board_snapshot.
    board_copy.unlink()
    with pytest.raises(McpToolError) as missing_exc:
        _call_facade(facade, runtime, board_ref=ref)
    assert missing_exc.value.error_code == "HANDLE_CONFLICT"
    assert missing_exc.value.details is not None
    assert missing_exc.value.details["reason"] == "stale_board_snapshot"


@pytest.mark.parametrize("facade", ["mcp", "intent", "vcs"])
def test_all_facades_accept_eprj3_parent_directory_equivalence(tmp_path: Path, facade: str) -> None:
    project_dir = tmp_path / "demo_proj"
    project_dir.mkdir()
    eprj3_file = project_dir / "board.eprj3"
    eprj3_file.write_text("{}", encoding="utf-8")

    runtime = McpRuntimeContext(log_stream=io.StringIO())
    ref = runtime.mint_board_ref(project_dir)

    resolved = _call_facade(facade, runtime, board_path=str(eprj3_file), board_ref=ref)
    assert resolved == project_dir.resolve()

    other_dir = tmp_path / "other_proj"
    other_dir.mkdir()
    other_eprj3 = other_dir / "board.eprj3"
    other_eprj3.write_text("{}", encoding="utf-8")
    with pytest.raises(McpToolError) as conflict_exc:
        _call_facade(facade, runtime, board_path=str(other_eprj3), board_ref=ref)
    assert conflict_exc.value.error_code == "HANDLE_CONFLICT"


@pytest.mark.parametrize("facade", ["mcp", "intent", "vcs"])
def test_all_facades_return_bridge_offline_and_board_not_found_for_tokens(facade: str) -> None:
    offline_rt = McpRuntimeContext(log_stream=io.StringIO())
    with pytest.raises(McpToolError) as offline_exc:
        _call_facade(facade, offline_rt, board_token="tok_abc")
    assert offline_exc.value.error_code == "BRIDGE_OFFLINE"

    online_rt = McpRuntimeContext(log_stream=io.StringIO())
    bridge = Mock()
    bridge.board_cache.latest.return_value = None
    online_rt.bridge_server = bridge
    with pytest.raises(McpToolError) as missing_exc:
        _call_facade(facade, online_rt, board_token="tok_missing")
    assert missing_exc.value.error_code == "BOARD_NOT_FOUND"


@pytest.mark.parametrize("facade", ["mcp", "intent"])
def test_live_panel_facades_use_single_atomic_panel_snapshot(tmp_path: Path, facade: str) -> None:
    board_a = tmp_path / "board_a.epro2"
    board_b = tmp_path / "board_b.epro2"
    board_a.write_bytes(b"a")
    board_b.write_bytes(b"b")

    # Offline bridge -> BRIDGE_OFFLINE across both live-capable facades.
    offline_rt = McpRuntimeContext(log_stream=io.StringIO())
    with pytest.raises(McpToolError) as offline_exc:
        _call_facade(facade, offline_rt, target_client_id="panel-1")
    assert offline_exc.value.error_code == "BRIDGE_OFFLINE"

    # Unsynchronized panel -> BOARD_NOT_SYNCHRONIZED across both live-capable facades.
    unsync_rt = McpRuntimeContext(log_stream=io.StringIO())
    unsync_bridge = Mock()
    peer = SimpleNamespace(client_id="panel-1", document_uuid="doc-a")
    unsync_bridge.panel_mailbox.peers.return_value = [
        {"client_id": "panel-1", "document_uuid": "doc-a", "board_token": ""},
    ]
    unsync_bridge.lease_manager.resolve_target.return_value = (peer, None, None)
    unsync_rt.bridge_server = unsync_bridge
    with pytest.raises(McpToolError) as unsync_exc:
        _call_facade(facade, unsync_rt, target_client_id="panel-1")
    assert unsync_exc.value.error_code == "BOARD_NOT_SYNCHRONIZED"

    # Live panel navigation race: second `.peers()` call would return `tok_b`,
    # but the resolver must read `.peers()` once and pass `panel_rows` into `resolve_target`.
    runtime = McpRuntimeContext(log_stream=io.StringIO())
    bridge = Mock()
    first_snapshot = [
        {
            "client_id": "panel-1",
            "project_uuid": "proj-a",
            "document_uuid": "doc-a",
            "board_token": "tok_a",
        }
    ]
    second_snapshot = [
        {
            "client_id": "panel-1",
            "project_uuid": "proj-b",
            "document_uuid": "doc-b",
            "board_token": "tok_b",
        }
    ]
    bridge.panel_mailbox.peers.side_effect = [first_snapshot, second_snapshot]
    bridge.lease_manager.resolve_target.return_value = (peer, None, None)
    entries = {
        "tok_a": SimpleNamespace(board_token="tok_a", managed_board_path=str(board_a)),
        "tok_b": SimpleNamespace(board_token="tok_b", managed_board_path=str(board_b)),
    }
    bridge.board_cache.latest.side_effect = lambda *, board_token=None, **kw: entries.get(
        board_token or ""
    )
    runtime.bridge_server = bridge

    resolved = _call_facade(facade, runtime, target_client_id="panel-1")
    assert resolved == board_a.resolve()
    assert bridge.panel_mailbox.peers.call_count == 1
    bridge.lease_manager.resolve_target.assert_called_once_with(
        panel_rows=first_snapshot,
        target_client_id="panel-1",
        target_document_uuid=None,
    )


def test_direct_board_selector_helpers_smoke(tmp_path: Path) -> None:
    board_copy = tmp_path / "demo.epro2"
    shutil.copy2(demo_board_path(), board_copy)
    fp = compute_board_snapshot_fingerprint(board_copy, refresh=True)
    runtime = McpRuntimeContext(log_stream=io.StringIO())
    ref = runtime.mint_board_ref(board_copy, fingerprint=fp)

    rec = resolve_board_handle_record(runtime, ref, verify_snapshot=True)
    assert rec.handle == ref
    src = resolve_board_source(runtime, board_ref=ref)
    assert src is not None and src.board_path == board_copy.resolve()

    with pytest.raises(McpToolError) as tok_exc:
        resolve_board_token_path(runtime, "tok_offline")
    assert tok_exc.value.error_code == "BRIDGE_OFFLINE"

    with pytest.raises(McpToolError) as live_exc:
        resolve_live_panel_board_path(runtime, target_document_uuid="doc-1")
    assert live_exc.value.error_code == "BRIDGE_OFFLINE"


def _make_bridge_with_tokens(token_paths: dict[str, Path]) -> Mock:
    bridge = Mock()
    entries = {
        tok: SimpleNamespace(board_token=tok, managed_board_path=str(path))
        for tok, path in token_paths.items()
    }
    bridge.board_cache.latest.side_effect = lambda *, board_token=None, **kw: entries.get(
        board_token or ""
    )
    return bridge


@pytest.mark.parametrize("facade", ["mcp", "intent", "vcs"])
def test_all_facades_accept_matching_board_token_with_path_or_ref(
    tmp_path: Path, facade: str
) -> None:
    board_a = tmp_path / "board_a.epro2"
    shutil.copy2(demo_board_path(), board_a)
    fp = compute_board_snapshot_fingerprint(board_a, refresh=True)
    assert fp is not None

    runtime = McpRuntimeContext(log_stream=io.StringIO())
    runtime.bridge_server = _make_bridge_with_tokens({"tok_a": board_a})
    ref_a = runtime.mint_board_ref(board_a, fingerprint=fp, metadata={"workspace_token": "tok_a"})

    assert _call_facade(facade, runtime, board_path=str(board_a), board_token="tok_a") == board_a.resolve()
    assert _call_facade(facade, runtime, board_ref=ref_a, board_token="tok_a") == board_a.resolve()
    assert (
        _call_facade(
            facade,
            runtime,
            board_path=str(board_a),
            board_ref=ref_a,
            board_token="tok_a",
        )
        == board_a.resolve()
    )

    # Preserve .eprj3 file-to-parent-directory equivalence for board_token reconciliation.
    project_dir = tmp_path / "eprj3_proj"
    project_dir.mkdir()
    eprj3_file = project_dir / "board.eprj3"
    eprj3_file.write_text("{}", encoding="utf-8")
    runtime_eprj3 = McpRuntimeContext(log_stream=io.StringIO())
    runtime_eprj3.bridge_server = _make_bridge_with_tokens({"tok_dir": project_dir})
    ref_dir = runtime_eprj3.mint_board_ref(project_dir, metadata={"workspace_token": "tok_dir"})

    assert (
        _call_facade(facade, runtime_eprj3, board_path=str(eprj3_file), board_token="tok_dir")
        == (eprj3_file.resolve() if facade != "mcp" else eprj3_file)
    )
    assert (
        _call_facade(facade, runtime_eprj3, board_ref=ref_dir, board_token="tok_dir")
        == project_dir.resolve()
    )


@pytest.mark.parametrize("facade", ["mcp", "intent", "vcs"])
def test_all_facades_reject_conflicting_unknown_and_offline_board_token_with_path_or_ref(
    tmp_path: Path, facade: str
) -> None:
    board_a = tmp_path / "board_a.epro2"
    board_b = tmp_path / "board_b.epro2"
    shutil.copy2(demo_board_path(), board_a)
    shutil.copy2(demo_board_path(), board_b)
    fp_a = compute_board_snapshot_fingerprint(board_a, refresh=True)
    assert fp_a is not None

    # 1. Offline bridge with board_token + board_path or board_ref -> BRIDGE_OFFLINE.
    offline_rt = McpRuntimeContext(log_stream=io.StringIO())
    offline_ref_a = offline_rt.mint_board_ref(board_a, fingerprint=fp_a)
    with pytest.raises(McpToolError) as off_path_exc:
        _call_facade(facade, offline_rt, board_path=str(board_a), board_token="tok_a")
    assert off_path_exc.value.error_code == "BRIDGE_OFFLINE"

    with pytest.raises(McpToolError) as off_ref_exc:
        _call_facade(facade, offline_rt, board_ref=offline_ref_a, board_token="tok_a")
    assert off_ref_exc.value.error_code == "BRIDGE_OFFLINE"

    # 2. Online bridge with unknown/evicted token -> BOARD_NOT_FOUND.
    online_rt = McpRuntimeContext(log_stream=io.StringIO())
    online_rt.bridge_server = _make_bridge_with_tokens({"tok_a": board_a, "tok_b": board_b})
    ref_a = online_rt.mint_board_ref(board_a, fingerprint=fp_a)

    with pytest.raises(McpToolError) as miss_path_exc:
        _call_facade(
            facade,
            online_rt,
            board_path=str(board_a),
            board_token="tok_completely_different_board",
        )
    assert miss_path_exc.value.error_code == "BOARD_NOT_FOUND"

    with pytest.raises(McpToolError) as miss_ref_exc:
        _call_facade(
            facade,
            online_rt,
            board_ref=ref_a,
            board_token="tok_completely_different_board",
        )
    assert miss_ref_exc.value.error_code == "BOARD_NOT_FOUND"

    # 3. Online bridge with valid token for board_b alongside board_a path or ref -> HANDLE_CONFLICT.
    with pytest.raises(McpToolError) as conflict_path_exc:
        _call_facade(facade, online_rt, board_path=str(board_a), board_token="tok_b")
    assert conflict_path_exc.value.error_code == "HANDLE_CONFLICT"
    assert conflict_path_exc.value.retry_safe is False
    assert (conflict_path_exc.value.details or {}).get("reason") == "board_token_conflict"

    with pytest.raises(McpToolError) as conflict_ref_exc:
        _call_facade(facade, online_rt, board_ref=ref_a, board_token="tok_b")
    assert conflict_ref_exc.value.error_code == "HANDLE_CONFLICT"
    assert conflict_ref_exc.value.retry_safe is False
    assert (conflict_ref_exc.value.details or {}).get("reason") == "board_token_conflict"

    # 4. HandleRecord.metadata["workspace_token"] mismatch -> HANDLE_CONFLICT even if token path matches.
    ws_rt = McpRuntimeContext(log_stream=io.StringIO())
    ws_rt.bridge_server = _make_bridge_with_tokens({"tok_a": board_a, "tok_other_alias": board_a})
    ws_ref_a = ws_rt.mint_board_ref(board_a, fingerprint=fp_a, metadata={"workspace_token": "tok_a"})
    with pytest.raises(McpToolError) as ws_exc:
        _call_facade(facade, ws_rt, board_ref=ws_ref_a, board_token="tok_other_alias")
    assert ws_exc.value.error_code == "HANDLE_CONFLICT"
    assert ws_exc.value.retry_safe is False
    assert (ws_exc.value.details or {}).get("reason") == "board_token_conflict"

