"""Workbench selection is capability-aware, scoped and separate from generic leases."""

import shutil
import subprocess
from pathlib import Path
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


@pytest.mark.node
@pytest.mark.skipif(not shutil.which("node"), reason="Node required for extension host mock")
def test_remote_workbench_suspends_host():
    ext = Path(__file__).resolve().parents[1] / "jlc-extension"
    subprocess.run(
        ["node", "-"], cwd=ext, check=True, timeout=15, text=True, encoding="utf8",
        input=r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const local = 'http://127.0.0.1:49620', remote = 'https://solver.example';
const key = 'eprjphys_bridge_url', remember = key + '_remember_remote';
const store = new Map([[key, remote], [remember, remote]]);
let onPresence, pollHost, poll, close, origin = local;
const busListeners = new Map();
const window = {
  localStorage: {getItem:key=>store.get(key),removeItem:key=>store.delete(key)},
  addEventListener:(_,fn)=>{close=fn;}
};
const requests = [];
const eda = {
  sys_MessageBus: {
    subscribe:(topic,fn)=>{
      busListeners.set(topic, fn);
      if (topic === 'eprjphys_presence') onPresence = fn;
    },
    publish:(topic,msg)=>busListeners.get(topic)?.(msg)
  },
  dmt_SelectControl:{getCurrentDocumentInfo:async()=>({
    documentType:3,uuid:'pcb',parentProjectUuid:'project'
  })},
  sys_ClientUrl:{request:async url=>{
    requests.push(url);
    return {ok:true,service:'eprjphys-daemon'};
  }}
};
const timer = fn => {
  if (fn.name === 'pollHost') pollHost = fn;
  if (fn.name === 'poll') poll = fn;
};
const host = new Function('window','eda','setTimeout',
  fs.readFileSync('dist/index.js','utf8')+';return edaEsbuildExportName;')(window,eda,timer);
const panel = new Function('window','eda','setTimeout','getValidatedBridgeBase','bridgeRequest',
  "const CLIENT_ID='ui',BUILD_STAMP='test',DEFAULT_BRIDGE_URL='http://127.0.0.1:49620',"+
  "state={connected:true},hasEda=()=>true,isLoopbackEndpointUrl=s=>s===DEFAULT_BRIDGE_URL,"+
  "readEdaProjectContext=async()=>({hasOpenPcb:true,documentUuid:'pcb',projectUuid:'project'});"+
  fs.readFileSync('iframe/src/js/workbench_bridge.js','utf8')+';return WorkbenchBridge;')(
    window,eda,timer,()=>origin,async path=>{requests.push(origin+path);return {};});
(async()=>{
  host.activate();
  await pollHost();
  await host.sendBridgeHeartbeat();
  await host.sendBridgeHeartbeat(local);
  assert.deepEqual(requests,[]);
  store.clear();
  // Even a failed initial remote connection must suppress the local fallback.
  panel.beforeSwitch(remote);
  origin=remote;
  await pollHost();
  assert.deepEqual(requests,[]);
  panel.beforeSwitch(local);
  origin=local;
  await pollHost();
  assert(requests.some(url=>url.endsWith('/register')));
  panel.start();
  await poll();
  requests.length=0;
  panel.beforeSwitch(remote);
  origin=remote;
  await pollHost();
  await poll();
  await pollHost();
  assert.deepEqual(requests,Array(2).fill(local+'/api/v1/sessions/disconnect'));
  panel.beforeSwitch(local);
  origin=local;
  await poll();
  assert(requests.at(-1).endsWith('/heartbeat'));
  close();
  await host.deactivate();
  assert(requests.every(url=>url.startsWith(local+'/')));
  requests.length=0;
  eda.sys_MessageBus=undefined;
  eda.sys_IFrame={openIFrame:async()=>true};
  host.activate();
  await host.eprjphysWorkbenchReveal();
  assert(requests.every(url=>url===local+'/status'));
  requests.length=0;
  const now=Date.now();
  Date.now=()=>now+30000;
  await pollHost();
  await host.deactivate();
  assert.deepEqual(requests,[]);
})().catch(e=>{console.error(e);process.exitCode=1;});
""",
    )
