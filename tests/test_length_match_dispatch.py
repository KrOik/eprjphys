"""Length previews and live application share a gate and a single-use panel batch."""

import io
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import McpToolError
from eprjphys.services import intent_service, remedy_service, route_dispatch
from eprjphys.services import workbench_service as wb
from test_meander_planner import _make_diff_board

COMMIT = dict(ok=True, committed=True, rolledBack=False)
ROLLBACK = dict(ok=True, committed=False, rolledBack=True, newErrorSamples=[dict(x_mm=30, y_mm=25)])


@pytest.fixture
def panel(tmp_path, monkeypatch):
    path = tmp_path / "board.epro2"
    path.write_bytes(b"preview")
    board = _make_diff_board()
    monkeypatch.setattr(route_dispatch, "route_source", lambda *a: (board, "pcb"))
    runtime = McpRuntimeContext(log_stream=io.StringIO())
    bridge = runtime.bridge_server = Mock()
    peer = SimpleNamespace(client_id="panel", document_uuid="pcb")
    bridge.lease_manager.resolve_target.return_value = (peer, None, None)
    bridge.board_cache.latest.return_value = SimpleNamespace(
        board_token="snapshot", document_uuid="pcb", managed_board_path=str(path)
    )
    mailbox = bridge.panel_mailbox
    mailbox.peers.return_value = [dict(client_id="panel", document_uuid="pcb", board_token="snapshot")]
    mailbox.write_token.return_value = "snapshot"
    mailbox.ask.return_value = COMMIT
    monkeypatch.setattr(wb, "_require_bridge", lambda *a, **kw: bridge)
    args = dict(
        board_path=str(path),
        board_token="snapshot",
        target_client_id="panel",
        nets=["USB_DP", "USB_DM"],
        target_skew_ps=0,
    )

    def preview(**kw):
        return remedy_service.run_remedy_meander({**args, **kw}, runtime=runtime)

    return SimpleNamespace(
        path=path,
        runtime=runtime,
        args=args,
        peer=peer,
        mailbox=mailbox,
        preview=preview,
        apply=lambda **kw: wb.run_workbench_equalize(runtime, kw),
    )


@pytest.mark.parametrize("params", [{}, {"pair": "USB_DP/USB_DM", "nets": []}])
def test_single_leg_preserves_both_nets_and_polarity(panel, params):
    preview = panel.preview(**params)
    assert preview["execution"]["tool"] == "eprjphys_workbench_apply_length_match"
    assert preview["execution"]["reserved_nets"] == ["USB_DM", "USB_DP"]
    assert [p["net"] for p in preview["patches"]] == ["USB_DP"]
    assert "_length_batch" not in preview["patches"][0]
    refs = preview["patch_refs"]
    assert not wb.run_workbench_orchestrate(panel.runtime, {"patch_refs": refs})["ok"]
    assert not panel.apply(patch_refs=refs, include_esd_crystal_fixes=True)["ok"]
    assert panel.apply(patch_refs=refs)["ok"]
    panel.mailbox.ask.assert_called_once()
    _, action, sent = panel.mailbox.ask.call_args.args
    assert action == "equalize" and sent["diff_pairs"] == preview["diff_pairs"]
    assert sent["diff_pairs"][0]["positive"] == "USB_DP"
    assert sent["equal_groups"][0]["nets"] == ["USB_DP", "USB_DM"]
    assert sent["patches"][0]["meander_edits"][0]["original_mil"]


@pytest.mark.parametrize(
    "options,status,state",
    [
        ({"target_skew_ps": 100}, "already_matched", "no_changes"),
        ({"nets": ["USB_DP", "MISSING"]}, "blocked", "blocked"),
    ],
)
def test_no_write_decision_keeps_its_source_and_selected_nets(panel, options, status, state):
    result = panel.preview(**options)
    assert result["status"] == status
    assert not result["patch_refs"] and not result.get("edits")
    receipt = result["execution"]
    assert receipt["state"] == state and not receipt["committed"]
    assert "tool" not in receipt and "batch_id" not in receipt
    assert receipt["reserved_nets"] == sorted(options.get("nets", panel.args["nets"]))
    assert receipt["source_fingerprint"] == route_dispatch.snapshot_digest(panel.path)


def test_reject_mixed_partial_wrong_target_and_changed_source(panel, monkeypatch):
    def plan(*a, **kw):
        return (
            None,
            dict(
                status="planned",
                rule_check_passed=True,
                patches=[dict(kind="add_keepout_region"), dict(kind="meander_trace")],
            ),
            [],
        )

    monkeypatch.setattr(remedy_service, "_plan_meander_with_optional_esd_xtal_fixes", plan)
    preview = panel.preview(include_esd_crystal_fixes=True)
    refs = preview["patch_refs"]
    other = panel.preview(include_esd_crystal_fixes=True)["patch_refs"]
    legacy = intent_service.mint_runtime_patch_refs(
        panel.runtime, preview["board_ref"], [{"kind": "meander_trace"}], board_path=panel.path
    )
    for invalid in ([], refs[:1], refs[::-1], [refs[0], other[1]], refs[:1] * 2, legacy):
        assert not panel.apply(patch_refs=invalid)["ok"]
    panel.peer.client_id = "elsewhere"
    assert not panel.apply(patch_refs=refs)["ok"]
    panel.peer.client_id = "panel"
    panel.peer.document_uuid = "other"
    assert not panel.apply(patch_refs=refs)["ok"]
    panel.peer.document_uuid = "pcb"
    panel.mailbox.write_token.return_value = "changed"
    with pytest.raises(McpToolError, match="Synchronize and replan"):
        panel.apply(patch_refs=refs)
    panel.mailbox.write_token.return_value = "snapshot"
    panel.path.write_bytes(b"new")
    assert not panel.apply(patch_refs=refs)["ok"]
    panel.mailbox.ask.assert_not_called()


@pytest.mark.parametrize(
    "reply",
    [
        dict(ok=False, error_code="EXECUTION_UNCERTAIN"),
        {**ROLLBACK, "committed": True},
        {**ROLLBACK, "committed": None},
        {**ROLLBACK, "drcIncomplete": True},
        {**ROLLBACK, "newErrorSamples": [dict(x_mm="nan", y_mm=1)]},
        {**COMMIT, "skippedCount": 1},
        {**COMMIT, "drcIncomplete": True},
        {**COMMIT, "appliedCount": 0},
    ],
)
def test_uncertain_or_conflicting_reply_cannot_replay(panel, reply):
    refs = panel.preview()["patch_refs"]
    panel.mailbox.ask.return_value = reply
    assert not panel.apply(patch_refs=refs)["ok"]
    with pytest.raises(McpToolError, match="already dispatched"):
        panel.apply(patch_refs=refs)
    panel.mailbox.ask.assert_called_once()


@pytest.mark.parametrize(
    "status,passed", [("already_matched", True), ("planned", False), ("blocked", False)]
)
def test_no_auxiliary_writes_without_approved_plan(panel, monkeypatch, status, passed):
    def plan(*a, **kw):
        return (
            None,
            dict(
                status=status,
                rule_check_passed=passed,
                esd_crystal_fix_count=1,
                patches=[dict(kind="add_keepout_region"), dict(kind="meander_trace")],
            ),
            [],
        )

    monkeypatch.setattr(remedy_service, "_plan_meander_with_optional_esd_xtal_fixes", plan)
    preview = panel.preview(include_esd_crystal_fixes=True)
    assert preview["patches"] == preview["patch_refs"] == []
    result = panel.apply(**panel.args, include_esd_crystal_fixes=True)
    assert result["ok"] is passed and result["attempts"] == 0
    assert result["status"] == preview["status"]
    panel.mailbox.ask.assert_not_called()


@pytest.mark.parametrize("passed", [True, False])
def test_only_checked_replan_after_confirmed_rollback(panel, monkeypatch, passed):
    refs = panel.preview()["patch_refs"]
    panel.mailbox.ask.side_effect = [ROLLBACK, COMMIT]
    original = remedy_service._plan_meander_with_optional_esd_xtal_fixes

    def retry(board, args, **kw):
        assert args["nets"] == panel.args["nets"] and args["target_skew_ps"] == 0
        assert kw["extra_keepouts_mm"][0][:2] == (30, 25)
        plan, out, fixes = original(board, args, **kw)
        out["rule_check_passed"] = passed
        return plan, out, fixes

    monkeypatch.setattr(remedy_service, "_plan_meander_with_optional_esd_xtal_fixes", retry)
    result = panel.apply(patch_refs=refs)
    assert result["ok"] is passed
    assert result["attempts"] == panel.mailbox.ask.call_count == (2 if passed else 1)
    if passed:
        assert not panel.mailbox.ask.call_args.args[2]["sync_rules"]
    else:
        assert result["plan"]["patches"] == []


def test_panel_selected_by_document_pins_snapshot_and_client(panel, monkeypatch):
    entry = SimpleNamespace(
        board_token="snapshot", document_uuid="pcb", managed_board_path=str(panel.path)
    )
    bridge = Mock()
    bridge.board_cache.latest.return_value = entry
    bridge.panel_mailbox.peers.return_value = [
        dict(client_id="panel", board_token="snapshot", document_uuid="pcb")
    ]
    bridge.lease_manager.resolve_target.return_value = (panel.peer, None, None)
    panel.runtime.bridge_server = bridge
    monkeypatch.setattr(wb, "_require_bridge", lambda *a, **k: bridge)
    refs = panel.preview(
        board_path=None, board_token=None, target_client_id=None, target_document_uuid="pcb"
    )["patch_refs"]
    bridge.panel_mailbox.write_token.return_value = "changed"
    with pytest.raises(McpToolError, match="Synchronize and replan"):
        panel.apply(patch_refs=refs)
    bridge.panel_mailbox.write_token.return_value = "snapshot"
    panel.peer.client_id = "other"
    assert not panel.apply(patch_refs=refs)["ok"]
    bridge.panel_mailbox.ask.assert_not_called()


def test_skipped_auxiliary_fix_blocks_preview_and_apply(panel, monkeypatch):
    from eprjphys.patching import meander_planner, virtual_apply

    monkeypatch.setattr(meander_planner, "plan_esd_and_crystal_fixes", lambda board: [object()])
    monkeypatch.setattr(
        virtual_apply,
        "apply_patches_to_geometry",
        lambda board, patches: (board, SimpleNamespace(skipped_patches=[("fix", "invalid")])),
    )
    preview = panel.preview(include_esd_crystal_fixes=True)
    assert preview["status"] == "blocked" and not preview["patch_refs"]
    assert not panel.apply(**panel.args, include_esd_crystal_fixes=True)["ok"]
    panel.mailbox.ask.assert_not_called()


def test_route_batch_only_dispatches_to_route_tool(panel):
    patches = [
        dict(
            kind="route_anchor_span",
            params=dict(
                tracks_mm=[dict(net="A", layer="TopLayer", width_mm=0.2, lines_mm=[[0, 0, 1, 0]])]
            ),
        )
    ]
    board_ref = panel.runtime.mint_board_ref(panel.path, metadata={"workspace_token": "snapshot"})
    batch = route_dispatch.prepare_execution(
        dict(status="planned", rule_check_passed=True, patches=patches),
        dict(target_document_uuid="pcb", target_client_id="panel", board_token="snapshot"),
        board_ref,
        route_dispatch.snapshot_digest(panel.path),
    )
    refs = intent_service.mint_runtime_patch_refs(
        panel.runtime, board_ref, batch, board_path=panel.path
    )
    assert not panel.apply(patch_refs=refs)["ok"]
    assert wb.run_workbench_orchestrate(panel.runtime, dict(patch_refs=refs))["ok"]
    panel.mailbox.ask.assert_called_once()
    assert panel.mailbox.ask.call_args.args[1] == "orchestrate"


def test_equalize_rejects_offline_path_unpinned_handles_and_missing_document(
    panel, tmp_path, monkeypatch
):
    offline = tmp_path / "offline.kicad_pcb"
    offline.write_bytes(b"(kicad_pcb)")

    # Offline board_path is rejected before panel dispatch.
    res_offline = panel.apply(board_path=str(offline), nets=["USB_DP", "USB_DM"], target_skew_ps=0)
    assert not res_offline["ok"]
    assert res_offline["status"] == "blocked"
    assert res_offline["retry_safe"] is False
    assert "Synchronize and replan" in res_offline["error"]

    # Unpinned board_ref (no workspace_token) raises STALE_BOARD.
    unpinned_ref = panel.runtime.mint_board_ref(offline)
    with pytest.raises(McpToolError) as exc_info:
        panel.apply(board_ref=unpinned_ref, nets=["USB_DP", "USB_DM"], target_skew_ps=0)
    assert exc_info.value.error_code == "STALE_BOARD"
    assert exc_info.value.retry_safe is False

    # Unpinned patch_refs minted from an offline preview raise STALE_BOARD.
    offline_preview = remedy_service.run_remedy_meander(
        dict(board_path=str(offline), nets=["USB_DP", "USB_DM"], target_skew_ps=0),
        runtime=panel.runtime,
    )
    assert offline_preview["patch_refs"]
    with pytest.raises(McpToolError) as exc_info:
        panel.apply(patch_refs=offline_preview["patch_refs"])
    assert exc_info.value.error_code == "STALE_BOARD"
    assert exc_info.value.retry_safe is False

    # Missing source_document UUID is rejected even when board_path matches managed_board_path.
    board = _make_diff_board()
    monkeypatch.setattr(route_dispatch, "route_source", lambda *a: (board, None))
    res_missing_doc = panel.apply(
        board_path=str(panel.path), nets=["USB_DP", "USB_DM"], target_skew_ps=0
    )
    assert not res_missing_doc["ok"]
    assert res_missing_doc["status"] == "blocked"
    assert res_missing_doc["retry_safe"] is False
    assert "Synchronize and replan" in res_missing_doc["error"]

    # Missing managed_board_path on the active panel snapshot is rejected.
    monkeypatch.setattr(route_dispatch, "route_source", lambda *a: (board, "pcb"))
    panel.runtime.bridge_server.board_cache.latest.return_value = SimpleNamespace(
        board_token="snapshot", document_uuid="pcb", managed_board_path=None
    )
    res_no_managed = panel.apply(
        board_path=str(panel.path), nets=["USB_DP", "USB_DM"], target_skew_ps=0
    )
    assert not res_no_managed["ok"]
    assert res_no_managed["status"] == "blocked"
    assert res_no_managed["retry_safe"] is False

    panel.mailbox.ask.assert_not_called()

    # Valid synchronized board_ref succeeds once managed_board_path is present.
    panel.runtime.bridge_server.board_cache.latest.return_value = SimpleNamespace(
        board_token="snapshot", document_uuid="pcb", managed_board_path=str(panel.path)
    )
    pinned_ref = panel.runtime.mint_board_ref(panel.path, metadata={"workspace_token": "snapshot"})
    res_ok = panel.apply(board_ref=pinned_ref, nets=["USB_DP", "USB_DM"], target_skew_ps=0)
    assert res_ok["ok"]
    panel.mailbox.ask.assert_called_once()
