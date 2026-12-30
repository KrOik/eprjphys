"""Dispatch real synthetic routing previews only to their original live snapshot."""

import io
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import McpToolError
from eprjphys.services import remedy_service, route_dispatch
from eprjphys.services import workbench_service as wb
from test_anchor_tuning_policy import _config
from test_anchor_tuning_policy import board as board

COMMIT = dict(ok=True, committed=True, rolledBack=False)
ROLLBACK = dict(ok=True, committed=False, rolledBack=True, newErrorSamples=[dict(x_mm=35, y_mm=25)])


@pytest.fixture
def panel(board, tmp_path, monkeypatch):
    path = tmp_path / "route.epro2"
    path.write_bytes(b"unchanged")
    monkeypatch.setattr(route_dispatch, "route_source", lambda *a: (board, "pcb"))
    runtime = McpRuntimeContext(log_stream=io.StringIO())
    bridge = runtime.bridge_server = Mock()
    peer = SimpleNamespace(client_id="panel", document_uuid="pcb")
    bridge.lease_manager.resolve_target.return_value = (peer, None, None)
    bridge.board_cache.latest.return_value = SimpleNamespace(
        board_token="old", document_uuid="pcb", managed_board_path=str(path)
    )
    mailbox = bridge.panel_mailbox
    mailbox.peers.return_value = [dict(client_id="panel", document_uuid="pcb", board_token="old")]
    mailbox.write_token.return_value = "old"
    mailbox.ask.return_value = COMMIT
    monkeypatch.setattr(wb, "_require_bridge", lambda *a, **kw: bridge)
    args = dict(style="45deg", spans=[asdict(span) for span in _config().spans])

    def preview(**kwargs):
        reply = remedy_service.run_remedy_anchors({**args, **kwargs}, runtime=runtime)
        assert reply["status"] == "planned" and len(reply["patch_refs"]) == 2
        return reply["patch_refs"]

    return SimpleNamespace(
        preview=preview,
        apply=lambda **kwargs: wb.run_workbench_orchestrate(runtime, kwargs),
        mailbox=mailbox,
        peer=peer,
        path=path,
        args=args,
        runtime=runtime,
    )


@pytest.mark.parametrize(
    "selector",
    [dict(board_token="old", target_client_id="panel"), dict(target_document_uuid="pcb")],
)
def test_live_preview_rejects_changed_token_client_document_and_source(panel, selector):
    refs = panel.preview(**selector)
    panel.mailbox.write_token.return_value = "new"
    with pytest.raises(McpToolError, match="Synchronize and replan"):
        panel.apply(patch_refs=refs)
    panel.mailbox.write_token.return_value = "old"
    panel.peer.client_id = "another"
    assert not panel.apply(patch_refs=refs)["ok"]
    panel.peer.client_id = "panel"
    panel.peer.document_uuid = "other"
    assert not panel.apply(patch_refs=refs)["ok"]
    panel.peer.document_uuid = "pcb"
    other = panel.path.with_name("copy.epro2")
    other.write_bytes(panel.path.read_bytes())
    assert not panel.apply(patch_refs=refs, board_path=str(other))["ok"]
    panel.mailbox.ask.assert_not_called()
    assert panel.apply(patch_refs=refs)["ok"]
    panel.mailbox.ask.assert_called_once()


@pytest.mark.parametrize(
    "reply",
    [
        {**ROLLBACK, "committed": None},
        {**ROLLBACK, "committed": True},
        {**ROLLBACK, "drcIncomplete": True},
        {**ROLLBACK, "newErrorSamples": [dict(x_mm=None, y_mm=1)]},
        {**ROLLBACK, "newErrorSamples": [dict(x_mm="nan", y_mm=1)]},
        {**ROLLBACK, "error_code": "EXECUTION_UNCERTAIN"},
        {**COMMIT, "ok": False},
        {**COMMIT, "cancelled": True},
        {**COMMIT, "appliedCount": 1, "skippedCount": 1},
        {**COMMIT, "drcIncomplete": True},
        dict(ok=False, error_code="EXECUTION_UNCERTAIN"),
    ],
)
def test_uncertain_route_neither_retries_nor_reports_success(panel, reply):
    refs = panel.preview(board_token="old")
    panel.mailbox.ask.return_value = reply
    result = panel.apply(patch_refs=refs)
    assert not result["ok"] and result["attempts"] == 1
    with pytest.raises(McpToolError, match="already dispatched"):
        panel.apply(patch_refs=refs)
    panel.mailbox.ask.assert_called_once()


@pytest.mark.parametrize("passed", [False, True])
def test_retry_stays_with_original_plan_and_requires_rule_approval(panel, monkeypatch, passed):
    refs = panel.preview(board_token="old", waive_esd_unrouted=False)
    panel.mailbox.ask.side_effect = [ROLLBACK, COMMIT]
    original = remedy_service._plan_anchor_routes_with_optional_dsn

    def replan(board, request, **kwargs):
        assert request["spans"] == panel.args["spans"] and not request.get("nets")
        assert kwargs["extra_keepouts_mm"] == [(35, 25, 0.5)]
        plan, out = original(board, request, **kwargs)
        assert out["rule_check_passed"]
        if not passed:
            out["rule_check_passed"] = False
        return plan, out

    monkeypatch.setattr(remedy_service, "_plan_anchor_routes_with_optional_dsn", replan)
    result = panel.apply(patch_refs=refs)
    assert result["ok"] is passed
    assert result["attempts"] == panel.mailbox.ask.call_count == (2 if passed else 1)
    assert not panel.mailbox.ask.call_args.args[2]["waive_esd_unrouted"]
    if not passed:
        assert result["status"] == "blocked" and result["error"] and not result["plan"]["patches"]


def test_direct_panel_plan_without_handles_still_works(panel):
    assert panel.apply(board_path=str(panel.path), **panel.args)["ok"]
    panel.mailbox.ask.assert_called_once()


def test_real_drc_fingerprint_coordinates():
    samples = ['["Clearance","Line | pad","1","A","100","200"]']
    assert wb._extract_conflict_keepouts_mm(samples) == [(2.54, 5.08, 0.5)]


def _legacy_route_patch(net: str = "USB_P") -> dict:
    return {
        "kind": "route_anchor_span",
        "params": {
            "tracks_mm": [
                {
                    "net": net,
                    "width_mm": 0.2,
                    "layer": "Top Layer",
                    "lines_mm": [[0.0, 0.0, 1.0, 0.0]],
                }
            ]
        },
    }


def test_legacy_route_patch_ref_consumed_on_first_dispatch(panel, monkeypatch):
    from eprjphys.services import intent_service

    board_ref = panel.runtime.mint_board_ref(panel.path, metadata={"workspace_token": "old"})
    legacy_refs = intent_service.mint_runtime_patch_refs(
        panel.runtime, board_ref, [_legacy_route_patch()], board_path=panel.path
    )
    assert len(legacy_refs) == 1

    first = panel.apply(patch_refs=legacy_refs)
    assert first["ok"] is True
    panel.mailbox.ask.assert_called_once()

    with pytest.raises(McpToolError, match="already dispatched"):
        panel.apply(patch_refs=legacy_refs)
    panel.mailbox.ask.assert_called_once()

    # Even if a concurrent caller already resolved the handle before invalidation,
    # the invalidation loop blocks dispatch with "Route already dispatched."
    monkeypatch.setattr(
        wb, "_resolve_patch_handles", lambda *a: ([_legacy_route_patch()], str(panel.path))
    )
    replay = panel.apply(patch_refs=legacy_refs)
    assert replay == {"ok": False, "status": "blocked", "error": "Route already dispatched."}
    panel.mailbox.ask.assert_called_once()


def test_multi_handle_batch_blocks_when_non_first_handle_invalid(panel, monkeypatch):
    from eprjphys.services import intent_service

    board_ref = panel.runtime.mint_board_ref(panel.path, metadata={"workspace_token": "old"})
    patches = [_legacy_route_patch("USB1_P"), _legacy_route_patch("USB2_P")]
    refs = intent_service.mint_runtime_patch_refs(
        panel.runtime, board_ref, patches, board_path=panel.path
    )
    assert len(refs) == 2

    # Invalidate the second handle after resolution (simulating a race or partial consumption).
    assert panel.runtime.handles.invalidate(refs[1], reason="route_dispatched") is True
    monkeypatch.setattr(wb, "_resolve_patch_handles", lambda *a: (list(patches), str(panel.path)))

    result = panel.apply(patch_refs=refs)
    assert result == {"ok": False, "status": "blocked", "error": "Route already dispatched."}
    panel.mailbox.ask.assert_not_called()


@pytest.mark.parametrize("metadata", [{}, {"workspace_token": None}, {"workspace_token": "  "}])
def test_check_snapshot_fails_closed_when_workspace_token_missing(metadata):
    with pytest.raises(McpToolError) as exc_info:
        wb._check_snapshot(metadata, "live-token")
    assert exc_info.value.error_code == "STALE_BOARD"
    assert exc_info.value.retry_safe is False
    assert "Synchronize and replan" in str(exc_info.value)


def test_orchestrate_rejects_offline_path_unpinned_handles_and_missing_document(
    panel, board, tmp_path, monkeypatch
):
    offline = tmp_path / "offline.kicad_pcb"
    offline.write_bytes(b"(kicad_pcb)")

    # Offline .kicad_pcb path is rejected before panel dispatch.
    res_offline = panel.apply(board_path=str(offline), **panel.args)
    assert not res_offline["ok"]
    assert res_offline["status"] == "blocked"
    assert res_offline["retry_safe"] is False
    assert "Synchronize and replan" in res_offline["error"]

    # Unpinned board_ref raises STALE_BOARD.
    unpinned_ref = panel.runtime.mint_board_ref(offline)
    with pytest.raises(McpToolError) as exc_info:
        panel.apply(board_ref=unpinned_ref, **panel.args)
    assert exc_info.value.error_code == "STALE_BOARD"
    assert exc_info.value.retry_safe is False

    # Unpinned patch_refs minted from an offline preview raise STALE_BOARD.
    offline_refs = panel.preview(board_path=str(offline))
    with pytest.raises(McpToolError) as exc_info:
        panel.apply(patch_refs=offline_refs)
    assert exc_info.value.error_code == "STALE_BOARD"
    assert exc_info.value.retry_safe is False

    # Missing source_document UUID is rejected even on the managed path.
    monkeypatch.setattr(route_dispatch, "route_source", lambda *a: (board, None))
    res_missing_doc = panel.apply(board_path=str(panel.path), **panel.args)
    assert not res_missing_doc["ok"]
    assert res_missing_doc["status"] == "blocked"
    assert res_missing_doc["retry_safe"] is False
    assert "Synchronize and replan" in res_missing_doc["error"]

    # Missing managed_board_path on the live snapshot is rejected.
    monkeypatch.setattr(route_dispatch, "route_source", lambda *a: (board, "pcb"))
    panel.runtime.bridge_server.board_cache.latest.return_value = SimpleNamespace(
        board_token="old", document_uuid="pcb", managed_board_path=None
    )
    res_no_managed = panel.apply(board_path=str(panel.path), **panel.args)
    assert not res_no_managed["ok"]
    assert res_no_managed["status"] == "blocked"
    assert res_no_managed["retry_safe"] is False

    panel.mailbox.ask.assert_not_called()

    # Valid synchronized board_ref succeeds when managed_board_path is present.
    panel.runtime.bridge_server.board_cache.latest.return_value = SimpleNamespace(
        board_token="old", document_uuid="pcb", managed_board_path=str(panel.path)
    )
    pinned_ref = panel.runtime.mint_board_ref(panel.path, metadata={"workspace_token": "old"})
    assert panel.apply(board_ref=pinned_ref, **panel.args)["ok"]
    panel.mailbox.ask.assert_called_once()
