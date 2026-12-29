"""Workbench selection is capability-aware, scoped and separate from generic leases."""

from types import SimpleNamespace

import pytest

from eprjphys.mcp.context import ToolExecutionMeta
from eprjphys.mcp.middleware import _bind_routing_and_bridge_scope
from eprjphys.server.broker_lease import (
    PANEL_FRESH_SECONDS,
    BrokerLeaseManager,
    LeaseRoutingError,
    get_current_routing_target,
)
from eprjphys.server.panel import PanelMailbox


@pytest.fixture
def panels():
    now = [0.0]
    manager = BrokerLeaseManager(clock=lambda: now[0])
    mailbox = PanelMailbox()
    bridge = SimpleNamespace(lease_manager=manager, panel_mailbox=mailbox)
    runtime = SimpleNamespace(bridge_server=bridge)

    def connect(cid, doc="pcb", *, background=False, project="project"):
        peer, _ = manager.register_peer(
            cid, document_uuid=doc, metadata={"background": background}
        )
        mailbox.poll(peer, {"project_uuid": project})

    def route(name, **args):
        meta = ToolExecutionMeta(toolset="workbench", requires_live_eda=True)
        with _bind_routing_and_bridge_scope(runtime, meta, args, "eprjphys_workbench_" + name):
            return get_current_routing_target().target_client_id

    return now, manager, connect, route


@pytest.mark.parametrize("action", ["focus", "zoom", "rules", "apply_length_match", "apply_route"])
def test_host_is_not_an_interactive_panel(panels, action):
    _, manager, connect, route = panels
    connect("host", background=True)
    for read in ("current", "sync", "drc"):
        assert route(read) == "host"
    with pytest.raises(LeaseRoutingError) as error:
        route(action)
    assert error.value.code == "PANEL_REQUIRED"
    connect("panel")
    assert route(action) == "panel"
    assert route("sync") == "panel"
    with pytest.raises(LeaseRoutingError, match="visible"):
        route(action, target_client_id="host", target_document_uuid="pcb")
    with pytest.raises(LeaseRoutingError) as error:
        manager.begin_request("generic")
    assert error.value.code == "TARGET_CLIENT_REQUIRED"


def test_sync_can_select_a_later_tab_without_crossing_documents(panels):
    _, manager, connect, route = panels
    connect("first", doc="pcb-a")
    connect("second", doc="pcb-b")
    assert manager.status()["peer_count"] == 2
    assert route("sync", target_client_id="second", target_document_uuid="pcb-b") == "second"
    with pytest.raises(LeaseRoutingError) as error:
        route("sync", target_client_id="second", target_document_uuid="pcb-a")
    assert error.value.code == "TARGET_DOCUMENT_MISMATCH"


def test_stale_tab_not_implicitly_replaced_for_writes(panels):
    now, manager, connect, route = panels
    connect("old")
    now[0] += PANEL_FRESH_SECONDS + 1
    connect("live")
    assert route("current") == "live"
    assert manager.status()["peer_count"] == 2
    old, live = manager.panel_rows()
    assert old["stale"] and not old["is_ready"] and live["is_ready"]
    with pytest.raises(LeaseRoutingError) as error:
        route("apply_route")
    assert error.value.code == "TARGET_CLIENT_REQUIRED"
    with pytest.raises(LeaseRoutingError) as error:
        route("current", target_client_id="old", target_document_uuid="pcb")
    assert error.value.code == "TARGET_NOT_READY"
    manager.heartbeat("old")
    with pytest.raises(LeaseRoutingError) as error:
        route("current")
    assert error.value.code == "TARGET_CLIENT_REQUIRED"
    assert route("apply_route", target_client_id="live", target_document_uuid="pcb") == "live"


def test_different_projects_and_unpolled_clients(panels):
    _, manager, connect, route = panels
    manager.register_peer("other", document_uuid="pcb")
    connect("panel")
    assert route("current") == "panel"
    with pytest.raises(LeaseRoutingError) as error:
        route("current", target_client_id="other", target_document_uuid="pcb")
    assert error.value.code == "TARGET_CLIENT_NOT_FOUND"
    connect("host", background=True, project="different")
    with pytest.raises(LeaseRoutingError) as error:
        route("apply_length_match")
    assert error.value.code == "TARGET_CLIENT_REQUIRED"
    with pytest.raises(LeaseRoutingError) as error:
        route("focus", target_client_id="panel", target_document_uuid="wrong")
    assert error.value.code == "TARGET_DOCUMENT_MISMATCH"



