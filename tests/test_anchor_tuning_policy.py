"""A routing batch is not by itself a length-matching group."""

from dataclasses import replace
from unittest.mock import Mock

import pytest

from eprjphys.core.ir import BoardGeometry, BoardOutline, NetInfo, Pad, StackupLayer
from eprjphys.patching import anchor_router as ar
from eprjphys.services import workbench_service as wb
from eprjphys.services.route_dispatch import prepare_execution


@pytest.fixture
def board():
    return BoardGeometry(
        name="links",
        outline=BoardOutline(((0, 0), (40, 0), (40, 30), (0, 30))),
        stackup=[
            StackupLayer("TopLayer", 0, "copper", 35e-6),
            StackupLayer("FR4", 1, "dielectric", 0.0002, permittivity=4.2),
            StackupLayer("BottomLayer", 2, "copper", 35e-6),
        ],
        pads=[
            Pad(ref, str(pin), net, "TopLayer", x, y, 0.4, 0.4)
            for ref, x in [("U1", 5), ("U2", 30)]
            for pin, net, y in [(1, "A", 12), (2, "B", 14)]
        ],
        nets={net: NetInfo(net) for net in ("A", "B")},
    )


def _config(*, bus=False, tune=True):
    groups = [("A", "B")] if bus else [("A",), ("B",)]
    return ar.AnchorRouteConfig(
        style="45deg",
        spans=tuple(
            ar.SpanSpec(
                span_id=str(i),
                start_endpoint="U1" if bus else f"U1.{i}",
                end_endpoint="U2" if bus else f"U2.{i}",
                nets=nets,
                constraints=ar.SpanConstraint(width_mm=0.2, tune_allowed=tune),
            )
            for i, nets in enumerate(groups, 1)
        ),
    )


@pytest.mark.parametrize(("bus", "tune"), [(False, True), (False, False), (True, False)])
def test_unrelated_or_disabled_spans_do_not_invoke_tuning(board, monkeypatch, bus, tune):
    tuner = Mock(side_effect=AssertionError("unexpected tuning"))
    monkeypatch.setattr(ar, "plan_multi_pair_meanders", tuner)
    plan = ar.plan_anchor_routes(board, _config(bus=bus, tune=tune))
    assert plan.status == "planned" and plan.patches
    assert not plan.equal_groups and plan.meander_plan is None
    tuner.assert_not_called()


@pytest.mark.parametrize("blocked", [True, False])
def test_explicit_bus_tuning_failure_is_atomic(board, monkeypatch, blocked):
    run = ar.plan_multi_pair_meanders

    def reject(board, configs):
        assert len(configs) == 1 and configs[0].mode == "bus_group"
        (plan,) = run(board, configs)
        if not blocked:
            return [replace(plan, status="planned", rule_check_passed=False)]
        return [replace(plan, status="blocked", blocked_reason="insufficient straight length")]

    monkeypatch.setattr(ar, "plan_multi_pair_meanders", reject)
    plan = ar.plan_anchor_routes(board, _config(bus=True))
    assert plan.status == ("blocked" if blocked else "planned")
    assert not plan.rule_check_passed
    assert not plan.patches and not plan.equal_groups
    assert plan.blocked_reason and not plan.meander_plan
    if blocked:
        assert plan.blocked_reason == "insufficient straight length"
    out = plan.to_compact_dict()
    assert prepare_execution(out, {}, "c_test", None) == []
    assert out["execution"]["state"] == "blocked" and not out.get("patch_refs")
    assert any(
        r["rule_id"] == "BUS_TUNING" and r["nets"] == ["A", "B"] for r in plan.rule_check_findings
    )


@pytest.mark.parametrize(
    "groups", [None, [], [{"name": "bus", "nets": ["A", "B"], "tolerance_mm": 0.123}]]
)
def test_panel_uses_only_preview_groups_and_strips_internal_metadata(
    board, tmp_path, monkeypatch, groups
):
    from types import SimpleNamespace

    from eprjphys.services import route_dispatch

    path = tmp_path / "board.epro2"
    path.write_bytes(b"v1")
    monkeypatch.setattr(route_dispatch, "route_source", lambda *a: (board, "pcb"))
    bridge = Mock()
    peer = SimpleNamespace(client_id="panel", document_uuid="pcb")
    bridge.lease_manager.resolve_target.return_value = (peer, None, None)
    bridge.board_cache.latest.return_value = SimpleNamespace(
        board_token="tok", document_uuid="pcb", managed_board_path=str(path)
    )
    bridge.panel_mailbox.peers.return_value = [
        dict(client_id="panel", document_uuid="pcb", board_token="tok")
    ]
    bridge.panel_mailbox.write_token.return_value = "tok"
    bridge.panel_mailbox.ask.return_value = {"ok": True, "committed": True}
    monkeypatch.setattr(wb, "resolve_runtime_handles", lambda *a: Mock())
    monkeypatch.setattr(wb, "_require_bridge", lambda *a, **kw: bridge)
    monkeypatch.setattr(wb, "resolve_board_path_from_selectors", lambda *a, **kw: None)
    patches = [
        dict(
            kind="route_anchor_span",
            params=dict(
                tracks_mm=[
                    dict(net=net, layer="TopLayer", width_mm=0.2, lines_mm=[[0, y, 1, y]])
                    for y, net in enumerate(("A", "B"))
                ]
            ),
        )
    ]
    if groups is not None:
        out = dict(status="planned", rule_check_passed=True, patches=patches, equal_groups=groups)
        patches = prepare_execution(
            out,
            {"target_document_uuid": "pcb", "target_client_id": "panel", "board_token": "tok"},
            "c_test",
            route_dispatch.snapshot_digest(path),
        )
    monkeypatch.setattr(wb, "_resolve_patch_handles", lambda *a: (patches, str(path)))
    assert wb.run_workbench_orchestrate(None, {"patch_refs": ["p_test"]})["ok"]
    sent = bridge.panel_mailbox.ask.call_args.args[2]
    assert sent["equal_groups"] == (groups or [])
    assert all("_route_batch" not in patch for patch in sent["patches"])
