"""End-to-end workbench sources, encrypted hardware CI, and host-free panel contracts."""

from __future__ import annotations

import contextlib
import json
import shutil
import subprocess
import threading
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import anyio
import anyio.from_thread
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from conftest import McpSyncTestClient, parse_call_tool_dict
from eprjphys.adapters.jlc_format_audit import audit_jlc_project_format
from eprjphys.cli.main import main
from eprjphys.core.envelope import unpack_envelope
from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.mcp.project_cache import read_project
from eprjphys.mcp.server import create_mcp_server
from eprjphys.pipeline import load_board_cached
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.services import gate_service, vcs_service
from eprjphys.services.workbench_service import _anchor_span_patch_to_native_mil
from eprjphys.vcs.store import HardwareRepo

ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "tests/fixtures/public/mini_2layer.epro2"
IDENTITY = {"project_uuid": "project1", "document_uuid": "pcb_mini2"}


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "private"))
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "vault.key"))
    server = create_bridge_server(port=0, quiet=True)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    sessions: dict[str, ClientSession] = {}
    with (
        anyio.from_thread.start_blocking_portal() as portal,
        contextlib.ExitStack() as stack,
    ):
        server._test_rpc_portal = portal
        server._test_rpc_sessions = sessions
        server._test_rpc_stack = stack
        server._test_rpc_lock = threading.Lock()
        try:
            yield server
        finally:
            stack.close()
            sessions.clear()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


def post(server, path, payload):
    req = urllib.request.Request(
        f"http://127.0.0.1:{server.server_port}{path}",
        json.dumps(payload).encode(),
        {"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=12) as stream:
        return unpack_envelope(json.load(stream))


def rpc(server, tool, *, dynamic=False, **args):
    endpoint = "/mcp/dynamic" if dynamic else "/mcp/static"
    url = f"http://127.0.0.1:{server.server_port}{endpoint}"
    portal = getattr(server, "_test_rpc_portal", None)
    sessions = getattr(server, "_test_rpc_sessions", None)
    stack = getattr(server, "_test_rpc_stack", None)
    lock = getattr(server, "_test_rpc_lock", None)

    async def _call_on_session(session: ClientSession):
        name = "eprjphys_" + tool
        if dynamic:
            found = await session.call_tool("eprjphys_kit_tools", {"query": name})
            via = found.structured_content["matches"][0].get("call_via")
            if via:
                name, args_for_call = via, {"name": name, "arguments": args}
            else:
                args_for_call = args
        else:
            args_for_call = args
        res = await session.call_tool(name, args_for_call)
        payload = parse_call_tool_dict(res)
        spill_uri = payload.get("artifact_uri") or payload.get("resource_uri")
        if not res.is_error and payload.get("truncated") is True and isinstance(spill_uri, str):
            art = await session.read_resource(spill_uri)
            if art.contents:
                raw = getattr(art.contents[0], "text", "")
                if raw:
                    doc = json.loads(raw)
                    if isinstance(doc, dict):
                        return doc
        return payload

    if portal is not None and sessions is not None and stack is not None and lock is not None:
        with lock:
            session = sessions.get(endpoint)
            if session is None:
                read_stream, write_stream = stack.enter_context(
                    portal.wrap_async_context_manager(streamable_http_client(url))
                )
                session = stack.enter_context(
                    portal.wrap_async_context_manager(
                        ClientSession(read_stream, write_stream, validate_tool_results=True)
                    )
                )
                portal.call(session.initialize)
                sessions[endpoint] = session
        return portal.call(_call_on_session, session)

    async def _call():
        async with (
            streamable_http_client(url) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream, validate_tool_results=True) as session,
        ):
            await session.initialize()
            return await _call_on_session(session)

    return anyio.run(_call)


def _wait_for_unsent_command(server, client_id, future, *, timeout=5.0):
    mailbox = server.panel_mailbox

    def _wake(_fut):
        with mailbox._state_cond:
            mailbox._state_cond.notify_all()

    future.add_done_callback(_wake)
    with mailbox._state_cond:
        return mailbox._state_cond.wait_for(
            lambda: future.done()
            or any(
                key[1] == client_id and not req.sent and req.result is None
                for key, req in mailbox._pending.items()
            ),
            timeout=timeout,
        )


def _wait_for_panel_heartbeat(server, client_id, proc, *, timeout=5.0):
    mailbox = server.panel_mailbox

    def _watch_exit():
        proc.wait()
        with mailbox._state_cond:
            mailbox._state_cond.notify_all()

    threading.Thread(target=_watch_exit, daemon=True).start()
    with mailbox._state_cond:
        return mailbox._state_cond.wait_for(
            lambda: proc.poll() is not None
            or any(key[1] == client_id for key in mailbox._panels),
            timeout=timeout,
        )


def saved(server):
    data = rpc(
        server, "workbench_sync", gateway_export=str(BOARD), response_detail="full", **IDENTITY
    )
    assert data["ok"], data
    return data


@pytest.mark.integration
def test_encrypted_savepoint_and_review_probes(bridge):
    data = saved(bridge)
    selector = dict(board_ref=data["board_ref"], repo_root=data["repo_root"])
    first = rpc(
        bridge,
        "workbench_transaction",
        **selector,
        expected_head="unborn",
        message="round 1",
        review={"rise_ps": 480},
    )
    assert first["ok"] and first["created"] and first["report_id"], first
    second = rpc(
        bridge,
        "workbench_transaction",
        **selector,
        expected_head=first["commit_id"],
        message="repeat",
        review={"rise_ps": 480},
    )
    assert second["reused"] and second["commit_id"] == first["commit_id"]
    for action in ("signal_exposure", "board_hazards"):
        report = rpc(bridge, action, board_ref=data["board_ref"], config={"limit": 2})
        assert report["ok"], report


@pytest.mark.integration
def test_managed_revision_and_evidence(bridge, capsys):
    # A stale export must never overwrite another board.
    bad = rpc(
        bridge,
        "workbench_sync",
        gateway_export=str(BOARD),
        project_uuid="project1",
        document_uuid="wrong",
    )
    assert not bad["ok"]
    data = saved(bridge)
    assert data["status"]["head_commit_id"] is None
    root = data["repo_root"]
    path = Path(data["board_path"])
    assert path.read_bytes().startswith(b"EPV1")
    assert rpc(bridge, "board_validate", board_ref=data["board_ref"])["valid_parse"]
    assert rpc(bridge, "board_inspect", board_path=str(path), view="boards")["ok"]
    assert main(["workbench", "peers", "--port", str(bridge.server_port)]) == 0
    peers = json.loads(capsys.readouterr().out)
    assert peers["peers"] == []
    assert peers["cached_boards"][0]["board_token"] == data["board_token"]
    mismatch = rpc(
        bridge, "workbench_workspace", project_uuid="bad", board_token=data["board_token"]
    )
    assert not mismatch["ok"]
    assert rpc(bridge, "workbench_workspace", **IDENTITY)["ok"]
    with vault_key_scope(b"z" * 32), pytest.raises(ValueError):
        load_board_cached(path)
    with vault_key_scope(b"z" * 32), pytest.raises(ValueError):
        _ = read_project(path).board
    commit = rpc(bridge, "vcs_commit", board_ref=data["board_ref"], message="managed board")
    assert commit["ok"], commit
    assert main(["vcs", "status", "--repo-root", root]) == 0
    assert commit["commit_id"] in capsys.readouterr().out
    selection = {"repo_root": root, "commit_id": commit["commit_id"]}
    check = rpc(bridge, "ci_run", board_path=str(path), response_detail="full", **selection)
    assert check["ok"] and check.get("report_id"), check
    assert not check.get("recording_error")
    digest = check["report_id"]
    assert (
        (Path(root) / ".eprjphys/objects/sha256" / digest[:2] / digest[2:])
        .read_bytes()
        .startswith(b"EPV1")
    )
    report = rpc(bridge, "ci_status", response_detail="full", **selection)
    assert report["report_id"] == digest
    findings = rpc(bridge, "ci_findings", limit=1, **selection)
    assert findings["total"] == check["finding_count"]
    compared = rpc(bridge, "ci_diff", base_report_id=digest, **selection)
    assert compared["total"] == 0
    assert main(["ci", "findings", "--repo-root", root, "--report-id", digest]) == 0
    assert json.loads(capsys.readouterr().out)["total"] == findings["total"]


@pytest.mark.integration
def test_routed_panel(bridge):
    data = saved(bridge)
    session = {
        **IDENTITY,
        "client_id": "panel1",
        "is_ready": True,
        "document_type": "pcb",
        "board_token": data["board_token"],
        "workbench_protocol": 1,
    }
    post(bridge, "/api/v1/sessions/register", session)
    beat = "/api/v1/sessions/heartbeat"
    post(bridge, beat, session)
    target = {"target_client_id": "panel1", "target_document_uuid": "pcb_mini2"}
    peers = rpc(bridge, "workbench_peers")
    assert peers["peers"][0]["project_uuid"] == IDENTITY["project_uuid"]
    assert rpc(bridge, "board_validate", **target)["valid_parse"]
    with ThreadPoolExecutor(1) as pool:
        for name, action in [("workbench_current", "current"), ("workbench_sync", "mirror")]:
            future = pool.submit(rpc, bridge, name, response_detail="full", **target)
            assert _wait_for_unsent_command(bridge, "panel1", future)
            command = post(bridge, beat, session)["workbench_command"]
            assert command and command["action"] == action
            assert not post(bridge, beat, session)["workbench_command"]
            result = {
                **IDENTITY,
                "id": command["id"],
                "ok": True,
                "board_token": data["board_token"],
            }
            post(bridge, beat, {**session, "workbench_result": result})
            reply = future.result(timeout=5)
            assert reply["board_token"] == data["board_token"]
    post(bridge, "/api/v1/sessions/disconnect", session)
    assert rpc(bridge, "workbench_peers")["peers"] == []


@pytest.mark.integration
def test_preflight_precedes_all_writes(monkeypatch):
    calls = []

    def fail(*a, **kw):
        raise ValueError("cannot load board")

    monkeypatch.setattr(vcs_service, "mint_runtime_board_ref", fail)
    monkeypatch.setattr(gate_service, "mint_runtime_board_ref", fail)
    monkeypatch.setattr(vcs_service, "run_vcs_commit", lambda *a, **k: calls.append("commit"))
    monkeypatch.setattr(gate_service, "run_ci_pipeline", lambda *a, **k: calls.append("ci"))
    client = McpSyncTestClient()
    for tool, extra in [("vcs_commit", {"message": "x"}), ("ci_run", {})]:
        result = client.call_dict("eprjphys_" + tool, {"board_path": str(BOARD), **extra})
        assert not result["ok"]
    assert calls == []


@pytest.mark.integration
def test_new_profile_and_legacy_ledger(tmp_path, capsys):
    assert main(["kit", "info", "--mcp-config", "stdio", "--profile", "standard"]) == 0
    args = json.loads(capsys.readouterr().out)["mcpServers"]["eprjphys"]["args"]
    assert args[-3:] == ["mcp", "stdio", "--dynamic-toolsets"]
    repo = HardwareRepo(tmp_path)
    repo.init()
    repo.append_ledger({"target": "physics-full", "exit_code": 0, "status": "pass"})
    client = McpSyncTestClient()
    reply = client.call_dict("eprjphys_ci_findings", {"repo_root": str(tmp_path)})
    assert reply["error_code"] == "REPORT_NOT_ARCHIVED"


@pytest.mark.parametrize("kind", ["Footprint", "Symbol"])
def test_self_title_exemption_is_narrow(tmp_path, kind):
    path = tmp_path / "lib.epro2"
    records = [
        ("DOCHEAD", {"docType": kind.upper(), "uuid": "123456789abcdef0"}),
        ("ATTR", {"key": kind, "value": "SOIC", "parentId": ""}),
        ("META", {"title": "SOIC"}),
        ("ATTR", {"key": kind, "value": "missing", "parentId": ""}),
        ("ATTR", {"key": kind, "value": "SOIC", "parentId": "123456789abcdef0"}),
    ]
    content = "".join(
        json.dumps({"type": t, "id": str(i), "ticket": i}) + "||" + json.dumps(body) + "|\n"
        for i, (t, body) in enumerate(records, 1)
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("lib.epru", content)
    findings = audit_jlc_project_format(path).findings
    assert [f.record_id for f in findings if f.code == "MISSING_" + kind.upper() + "_REF"] == [
        "4",
        "5",
    ]


@pytest.mark.node
@pytest.mark.skipif(not shutil.which("node"), reason="Node required for EDA host mock")
def test_native_panel_contract():
    source = (ROOT / "jlc-extension/iframe/src/js/workbench_bridge.js").read_text(encoding="utf8")
    harness = """
    const assert = require('node:assert/strict');
    const window = {};
    const state = {
      loadedDocumentUuid:'doc',loadedBoardIdentity:{projectUuid:'project'},boardToken:'token'};
    const MIL_PER_MM = 1/0.0254;
    const Router = {order:['versions'],navigate(ws){this.ws=ws},current(){return this.ws}};
    const eda = {dmt_EditorControl:{zoomTo(x,y,z){assert.equal(Math.round(x),100);return true}}};
    const readEdaProjectContext=async()=>({
      documentUuid:'doc',projectUuid:'project',hasOpenPcb:true});
    const collectHostDrcForSignoff=async()=>({ok:true,count:2});
    const buildRuleOverridesPayload=()=>({rule:1});
    const ManifestRulesEditor={getLayoutLimitsPayload:()=>({limit:42})};
    const handleReadCurrentPcb=async()=>({board_token:'token'});
    (async()=>{
      const params={document_uuid:'doc',project_uuid:'project',
        workspace:'versions',x_mm:2.54,y_mm:0};
      for (const action of ['current','mirror','native','thresholds','focus','zoom']){
        const reply=await WorkbenchBridge.execute({...params,action});
        assert.equal(reply.ok,true,reply.error);
      }
      const wrong={...params,action:'zoom',document_uuid:'other'};
      assert.equal((await WorkbenchBridge.execute(wrong)).ok,false);
      assert.equal((await WorkbenchBridge.execute({...params,action:'eval'})).ok,false);
    })().catch(err=>{ console.error(err);process.exitCode=1 });
    """
    subprocess.run(["node", "-"], input=source + harness, text=True, encoding="utf8", check=True)


@pytest.mark.integration
def test_compare_separate_repositories_and_filters(tmp_path):
    def archive(name, findings, losses):
        repo = HardwareRepo(tmp_path / name)
        repo.init(encrypted=True)
        row = {
            "commit_id": name,
            "target": "physics-full",
            "exit_code": 0,
            "source_sha256": name,
            "conditions_hash": "test",
            "metrics": {"loss": losses},
        }
        report = {**row, "findings": findings}
        row["report_id"] = repo.put_blob(json.dumps(report).encode())
        repo.append_ledger(row)
        return str(repo.root_dir), row["report_id"]

    finding = {
        "rule_id": "LAYOUT",
        "stage": "S3:physics",
        "severity": "warning",
        "blocks_signoff": False,
        "x_mm": 1.25,
        "y_mm": 0.3,
    }
    blocked = {**finding, "severity": "error", "blocks_signoff": True}
    left, a = archive("left", [finding, finding], 3)
    right, b = archive("right", [blocked, finding], 4)
    client = McpSyncTestClient()
    compare = client.call_dict(
        "eprjphys_ci_diff",
        {
            "base_repo_root": left,
            "repo_root": right,
            "base_report_id": a,
            "report_id": b,
            "limit": 1,
        },
    )
    assert compare["added"] == compare["removed"] == 1
    assert compare["metric_changes"]["loss"]["delta"] == 1
    assert compare["next_offset"] == 1
    for condition, item in [(True, blocked), (False, finding)]:
        page = client.call_dict(
            "eprjphys_ci_findings",
            {"repo_root": right, "blocking": condition, "stage": "S3:physics"},
        )
        assert page["items"] == [item]


@pytest.mark.integration
def test_live_job_visibility(bridge):
    from eprjphys.core.vault_crypto import vault_key_fingerprint

    job = {
        "vault": vault_key_fingerprint(bridge.ephemeral_vault_key),
        "status": "running",
        "progress": {"findings": [{"x_mm": 0.5, "blocks_signoff": True}]},
    }
    with bridge._ci_jobs_lock:
        bridge.ci_jobs["one"] = job
        bridge.ci_jobs["two"] = {**job, "vault": "unrelated"}
    try:
        assert rpc(bridge, "ci_status", job_id="one")["complete"] is False
        assert rpc(bridge, "ci_findings", job_id="one", blocking=True)["total"] == 1
        assert not rpc(bridge, "ci_findings", job_id="two")["ok"]
    finally:
        with bridge._ci_jobs_lock:
            bridge.ci_jobs.clear()


@pytest.mark.integration
@pytest.mark.node
@pytest.mark.skipif(not shutil.which("node"), reason="Node required for EDA panel contract")
def test_panel_heartbeat_to_shared_engine(bridge):
    # Exercise the actual panel polling code with a host stub and the real HTTP/MCP handlers.
    source = (ROOT / "jlc-extension/iframe/src/js/workbench_bridge.js").read_text(encoding="utf8")
    harness = """
    const state={connected:true}, CLIENT_ID="testPanel", BUILD_STAMP="test";
    const hasEda=()=>true, isLoopbackEndpointUrl=()=>true;
    const window={addEventListener:()=>{}};
    const getValidatedBridgeBase=()=>"http://127.0.0.1:"+process.argv[2];
    const readEdaProjectContext=async()=>({hasOpenPcb:true,projectUuid:"p",documentUuid:"d"});
    const bridgeRequest=async(path,method,payload)=>{
      const res=await fetch(getValidatedBridgeBase()+path, {
        method,headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)
      });
      const data=await res.json();
      if (!res.ok) { console.error(data);process.exit(1); }
      return data.envelope_json ? JSON.parse(data.envelope_json) : data;
    };
    WorkbenchBridge.start();
    """
    with subprocess.Popen(
        ["node", "-", str(bridge.server_port)], stdin=subprocess.PIPE, text=True, encoding="utf-8"
    ) as proc:
        try:
            proc.stdin.write(source + harness)
            proc.stdin.close()
            if not _wait_for_panel_heartbeat(bridge, "testPanel", proc, timeout=5.0):
                pytest.fail("No panel heartbeat")
            assert proc.poll() is None
            assert rpc(bridge, "workbench_peers")["peers"]
            current = rpc(
                bridge,
                "workbench_current",
                target_client_id="testPanel",
                target_document_uuid="d",
                project_uuid="p",
            )
            assert current["ok"] and current["project_uuid"] == "p"
        finally:
            if proc.poll() is None:
                proc.terminate()


def test_library_symbol_defaults_resolve_only_to_embedded_footprints():
    path = ROOT / "src/eprjphys/demo/eprjphys_demo.epro2"
    assert audit_jlc_project_format(path).error_count == 0


@pytest.mark.integration
def test_anchor_span_patch_to_native_mil_conversion_and_lock_defaults():
    catalog = create_mcp_server().catalog
    anchors_tool = catalog.get("eprjphys_patch_plan_route")
    orch_tool = catalog.get("eprjphys_workbench_apply_route")
    assert anchors_tool is not None and anchors_tool.meta.annotations.read_only_hint is False
    assert orch_tool is not None and orch_tool.meta.annotations.read_only_hint is False

    patch = {
        "patch_id": "p_span_1",
        "kind": "route_anchor_span",
        "net": "USB_DP",
        "layer": "TopLayer",
        "params": {
            "span_id": "usb_trunk",
            "role": "trunk",
            "replace_existing_span": True,
            "old_segments_mm": [[2.54, 5.08, 7.62, 5.08]],
            "tracks_mm": [
                {
                    "net": "USB_DP",
                    "layer": "TopLayer",
                    "width_mm": 0.254,
                    "lines_mm": [[0.0, 0.0, 2.54, 0.0]],
                    "arcs_mm": [[2.54, 0.0, 5.08, 2.54, 90.0]],
                }
            ],
            "vias_mm": [
                {
                    "net": "USB_DP",
                    "x_mm": 5.08,
                    "y_mm": 2.54,
                    "drill_mm": 0.254,
                    "pad_mm": 0.508,
                    "start_layer": "TopLayer",
                    "end_layer": "BottomLayer",
                }
            ],
        },
    }
    native = _anchor_span_patch_to_native_mil(patch)
    assert native["kind"] == "route_anchor_span"
    assert native["span_id"] == "usb_trunk"
    assert native["lock"] is True
    assert native["replace_existing_span"] is True
    assert native["old_segments_mil"] == [[100.0, 200.0, 300.0, 200.0]]
    assert len(native["tracks_mil"]) == 1
    tr = native["tracks_mil"][0]
    assert tr["layerId"] == 1
    assert tr["width_mil"] == pytest.approx(10.0, abs=1e-3)
    assert tr["lines_mil"] == [[0.0, 0.0, 100.0, 0.0]]
    assert tr["arcs_mil"] == [[100.0, 0.0, 200.0, 100.0, 90.0]]
    assert len(native["vias_mil"]) == 1
    via = native["vias_mil"][0]
    assert via["x_mil"] == pytest.approx(200.0, abs=1e-3)
    assert via["y_mil"] == pytest.approx(100.0, abs=1e-3)
    assert via["drill_mil"] == pytest.approx(10.0, abs=1e-3)
    assert via["pad_mil"] == pytest.approx(20.0, abs=1e-3)
    assert via["startLayerId"] == 1
    assert via["endLayerId"] == 2
    assert "gateway_ops" not in native

    meander = _anchor_span_patch_to_native_mil(
        {
            "patch_id": "p_m_1",
            "kind": "meander_trace",
            "net": "USB_DM",
            "layer": "TopLayer",
            "lock": True,
            "meander_edits": [
                {
                    "net": "USB_DM",
                    "layer": "TopLayer",
                    "original_mm": [0.0, 0.0, 2.54, 0.0],
                    "lines_mm": [[0.0, 0.0, 1.27, 0.0]],
                    "arcs_mm": [],
                }
            ],
        }
    )
    assert meander["kind"] == "meander_trace"
    assert meander["lock"] is True
    assert meander["original_mil"] == [0.0, 0.0, 100.0, 0.0]


@pytest.mark.integration
def test_remedy_anchors_and_workbench_orchestrate_drc_retry(bridge, monkeypatch):
    from eprjphys.patching import anchor_router as real_ar

    calls = []

    class _FakePlan:
        def __init__(self, extra_keepouts):
            self.status = "planned"
            self.blocked_reason = None
            self.diff_pairs = [{"name": "USB", "positive_net": "USB_DP", "negative_net": "USB_DM"}]
            self.equal_groups = [{"name": "USB", "nets": ["USB_DP", "USB_DM"]}]
            self._extra_keepouts = extra_keepouts

        def to_compact_dict(self):
            shift = 0.5 if self._extra_keepouts else 0.0
            return {
                "rule_check_passed": True,
                "status": "planned",
                "patches": [
                    {
                        "patch_id": f"span_{len(self._extra_keepouts)}",
                        "kind": "route_anchor_span",
                        "net": "USB_DP",
                        "layer": "TopLayer",
                        "params": {
                            "span_id": "usb_trunk",
                            "role": "trunk",
                            "lock": True,
                            "tracks_mm": [
                                {
                                    "net": "USB_DP",
                                    "layer": "TopLayer",
                                    "width_mm": 0.254,
                                    "lines_mm": [[0.0, shift, 2.54, shift]],
                                    "arcs_mm": [],
                                }
                            ],
                            "vias_mm": [],
                        },
                    }
                ],
                "spans": [{"span_id": "usb_trunk", "status": "routed"}],
            }

    def _fake_cfg_from_dict(data):
        return dict(data)

    def _fake_plan_anchor_routes(board, cfg):
        keepouts = list(cfg.get("extra_keepouts_mm") or ())
        assert cfg["spans"][0]["end_endpoint"] == "J1.1"
        assert cfg["anchors"][0]["node_id"] == "a1"
        calls.append(keepouts)
        return _FakePlan(keepouts)

    monkeypatch.setattr(real_ar, "anchor_route_config_from_dict", _fake_cfg_from_dict)
    monkeypatch.setattr(real_ar, "plan_anchor_routes", _fake_plan_anchor_routes)

    data = saved(bridge)
    session = {
        **IDENTITY,
        "client_id": "panel_orch",
        "is_ready": True,
        "document_type": "pcb",
        "board_token": data["board_token"],
        "workbench_protocol": 1,
    }
    post(bridge, "/api/v1/sessions/register", session)
    beat = "/api/v1/sessions/heartbeat"
    post(bridge, beat, session)
    planned = rpc(
        bridge,
        "patch_plan_route",
        board_ref=data["board_ref"],
        pair="USB",
        anchors=[
            {"node_id": "a1", "x_mm": 2.54, "y_mm": 0.0, "layer": "TopLayer", "kind": "portal"}
        ],
        spans=[
            {
                "span_id": "usb_trunk",
                "role": "trunk",
                "start_endpoint": "U1.1",
                "end_endpoint": "J1.1",
                "via_anchors": ["a1"],
                "pair": "USB",
            }
        ],
        match_scope="path_cumulative",
    )
    assert planned["ok"], planned
    assert planned["patch_refs"], planned
    assert "gateway_ops" not in planned
    target = {"target_client_id": "panel_orch", "target_document_uuid": "pcb_mini2"}

    received_commands = []
    stale = rpc(
        bridge,
        "workbench_apply_route",
        board_token="expired",
        board_ref=data["board_ref"],
        patch_refs=planned["patch_refs"],
        **target,
    )
    assert not stale["ok"]
    assert post(bridge, beat, session)["workbench_command"] is None
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(
            rpc,
            bridge,
            "workbench_apply_route",
            board_ref=data["board_ref"],
            waive_esd_unrouted=False,
            patch_refs=planned["patch_refs"],
            pair="USB",
            max_retries=1,
            **target,
        )
        for attempt_idx in range(2):
            assert _wait_for_unsent_command(bridge, "panel_orch", future)
            command = post(bridge, beat, session)["workbench_command"]
            assert command and command["action"] == "orchestrate"
            assert command["board_token"] == data["board_token"]
            assert command["waive_esd_unrouted"] is False
            assert command["esd_pin_pairs_mm"] == command["esd_pin_pairs_mil"] == []
            received_commands.append(command)
            if attempt_idx == 0:
                reply_payload = {
                    **IDENTITY,
                    "id": command["id"],
                    "ok": True,
                    "committed": False,
                    "rolledBack": True,
                    "newErrorSamples": [{"x_mil": 100.0, "y_mil": 200.0}],
                }
            else:
                reply_payload = {
                    **IDENTITY,
                    "id": command["id"],
                    "ok": True,
                    "committed": True,
                    "rolledBack": False,
                }
            post(bridge, beat, {**session, "workbench_result": reply_payload})
        result = future.result(timeout=5)

    assert result["ok"] is True, result
    assert result["committed"] is True
    assert result["attempts"] == 2
    assert result["extra_keepouts_mm"] == [[2.54, 5.08, 0.5]]
    assert "gateway_ops" not in result
    assert len(received_commands) == 2
    first_patch = received_commands[0]["patches"][0]
    assert first_patch["kind"] == "route_anchor_span"
    assert first_patch["lock"] is True
    assert first_patch["tracks_mil"][0]["lines_mil"] == [[0.0, 0.0, 100.0, 0.0]]
    assert "gateway_ops" not in received_commands[0]
    second_patch = received_commands[1]["patches"][0]
    assert second_patch["tracks_mil"][0]["lines_mil"] == [
        [0.0, pytest.approx(19.685, abs=1e-2), 100.0, pytest.approx(19.685, abs=1e-2)]
    ]
    replay = rpc(
        bridge,
        "workbench_apply_route",
        board_ref=data["board_ref"],
        patch_refs=planned["patch_refs"],
        **target,
    )
    assert replay["error_code"] == "HANDLE_EXPIRED", replay
    assert "already dispatched" in replay["message"]
    assert not post(bridge, beat, session)["workbench_command"]
    post(bridge, "/api/v1/sessions/disconnect", session)


@pytest.mark.node
@pytest.mark.skipif(not shutil.which("node"), reason="Node required to exercise real panel parser")
def test_panel_reads_jlc_spaced_layer_names_from_mm_and_native_patches():
    patch = {
        "kind": "route_anchor_span",
        "params": {
            "tracks_mm": [
                {"net": "USB_P", "layer": layer, "width_mm": 0.2, "lines_mm": [[0, 0, 1, 0]]}
                for layer in ("Top Layer", "Bottom Layer", "Inner Layer 1")
            ]
        },
    }
    native = _anchor_span_patch_to_native_mil(patch)
    assert [t["layerId"] for t in native["tracks_mil"]] == [1, 2, 15]
    # Expose the parser in a disposable Node context, without an EDA or panel connection.
    script = r"""
    const fs=require('fs'),vm=require('vm');
    const code=fs.readFileSync('jlc-extension/task_module.js','utf8')
      .replace(/syncDiffRules,\s*handlers,\s*};\s*}\)\(\);/,
               'syncDiffRules, parseAnchorSpanTracksMil, handlers, };})();');
    const mod=vm.runInNewContext(code+';eprjphysTaskModule');
    for (const patch of JSON.parse(fs.readFileSync(0,'utf8'))) {
      const parsed=mod.parseAnchorSpanTracksMil(patch,patch.params || {});
      console.log(JSON.stringify(parsed.map(t=>t.layerId)));
    }
    """
    out = subprocess.run(
        ["node", "-e", script],
        cwd=ROOT,
        input=json.dumps([patch, native]),
        text=True,
        capture_output=True,
        check=True,
    )
    assert [json.loads(line) for line in out.stdout.splitlines()] == [[1, 2, 15]] * 2


@pytest.mark.integration
def test_blocked_search_no_handles_or_panel_calls(monkeypatch):
    from unittest.mock import Mock

    from eprjphys.services import remedy_service, workbench_service

    board = load_board_cached(BOARD)
    layer = board.copper_layers()[0].name
    args = dict(
        pair="USB",
        nets=["USB_P", "USB_N"],
        board_path=str(BOARD),
        spans=[
            dict(
                span_id="up",
                start_endpoint="missing",
                end_endpoint="B",
                constraints={"tune_allowed": False},
            )
        ],
        anchors=[dict(node_id="B", layer=layer, x_mm=5, y_mm=5)],
    )
    monkeypatch.setattr(remedy_service, "resolve_board_selector", lambda *a, **kw: (BOARD, None))
    monkeypatch.setattr(remedy_service, "mint_runtime_board_ref", lambda *a, **kw: "c_test")

    def mint(runtime, ref, patches, **kw):
        assert not patches
        return []

    monkeypatch.setattr(remedy_service, "mint_runtime_patch_refs", mint)
    preview = remedy_service.run_remedy_anchors(args)
    assert preview["status"] == "blocked" and preview["patch_refs"] == []
    from types import SimpleNamespace

    bridge = Mock()
    peer = SimpleNamespace(client_id="panel", document_uuid="pcb_mini2")
    bridge.lease_manager.resolve_target.return_value = (peer, None, None)
    bridge.board_cache.latest.return_value = SimpleNamespace(
        board_token="tok", document_uuid="pcb_mini2", managed_board_path=str(BOARD)
    )
    bridge.panel_mailbox.peers.return_value = [
        dict(client_id="panel", document_uuid="pcb_mini2", board_token="tok")
    ]
    bridge.panel_mailbox.write_token.return_value = "tok"
    monkeypatch.setattr(workbench_service, "_require_bridge", lambda *a, **kw: bridge)
    monkeypatch.setattr(
        workbench_service, "resolve_board_path_from_selectors", lambda *a, **kw: BOARD
    )
    reply = workbench_service.run_workbench_orchestrate(None, args)
    assert not reply["ok"] and reply["status"] == "blocked"
    bridge.panel_mailbox.ask.assert_not_called()


@pytest.mark.integration
def test_patch_refs_keep_polarity_and_grouping_across_ports(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from eprjphys.services import route_dispatch
    from eprjphys.services import workbench_service as wb

    path = tmp_path / "board.epro2"
    path.write_bytes(b"v1")
    monkeypatch.setattr(route_dispatch, "route_source", lambda *a: (None, "pcb"))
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
    monkeypatch.setattr(wb, "_require_bridge", lambda *a, **kw: bridge)
    monkeypatch.setattr(wb, "resolve_board_path_from_selectors", lambda *a, **kw: None)
    patches = []
    for name in ("USB1", "USB2"):
        pos, neg = name + "_P", name + "_N"
        patches.append(
            {
                "kind": "route_anchor_span",
                "params": {
                    "diff_pair": {"pair": name, "pos_net": pos, "neg_net": neg},
                    "tracks_mm": [
                        {
                            "net": n,
                            "width_mm": 0.2,
                            "layer": "Top Layer",
                            "lines_mm": [[0, y, 1, y]],
                        }
                        for n, y in ((neg, 0), (pos, 1))
                    ],
                },
            }
        )
    monkeypatch.setattr(wb, "_resolve_patch_handles", lambda *a: (patches, str(path)))
    reply = wb.run_workbench_orchestrate(None, {"patch_refs": ["p_a", "p_b"]})
    assert reply["ok"]
    sent = bridge.panel_mailbox.ask.call_args.args[2]
    assert [p["pos_net"] for p in sent["diff_pairs"]] == ["USB1_P", "USB2_P"]
    assert [g["nets"] for g in sent["equal_groups"]] == [["USB1_P", "USB1_N"], ["USB2_P", "USB2_N"]]


@pytest.mark.integration
@pytest.mark.node
@pytest.mark.skipif(not shutil.which("node"), reason="Node required for EDA host mock")
def test_background_pcb_review_without_panel(bridge, tmp_path):
    """Run the real extension entry against an isolated daemon and fixture PCB."""
    js = tmp_path / "host.cjs"
    js.write_text(
        """
const fs = require('node:fs');
const assert = require('node:assert/strict');
const [entry, board, endpoint] = process.argv.slice(2);
let exportsRead = 0, failOnce = true;
const eda = {
  dmt_SelectControl: {getCurrentDocumentInfo: async () =>
    ({documentType:3, uuid:'pcb_mini2', parentProjectUuid:'project1'})},
  dmt_Pcb: {getCurrentPcbInfo: async () => ({uuid:'pcb_mini2', name:'PCB1'})},
  sys_FileManager: {getDocumentFile: async () => {
    exportsRead++;
    return new Blob([fs.readFileSync(board)]);
  }},
  sys_ClientUrl: {request: async (url, method, body, {headers}) => {
    assert(url.startsWith(endpoint + '/'));
    if (failOnce) {failOnce = false; throw Error('cold start');}
    return fetch(url, {method, headers, body});
  }},
};
const source = fs.readFileSync(entry, 'utf8').replace('http://127.0.0.1:49620', endpoint);
const host = new Function('eda',source+';return edaEsbuildExportName;')(eda);
host.activate();
host.activate();
process.stdin.once('data',async () => {
  await host.deactivate();
  console.log(exportsRead);
  process.exit(0);
});
""",
        encoding="utf8",
    )
    ext = ROOT / "jlc-extension"
    manifest = json.loads((ext / "extension.json").read_text("utf8"))
    assert manifest["activationEvents"]["onStartupFinished"]
    with subprocess.Popen(
        [
            "node",
            str(js),
            str(ext / "dist/index.js"),
            str(BOARD),
            f"http://127.0.0.1:{bridge.server_port}",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as child:
        try:
            peers = rpc(bridge, "workbench_peers")["peers"]
            if not peers:
                peers = rpc(bridge, "workbench_peers")["peers"]
            assert len(peers) == 1 and peers[0]["is_ready"], peers
            peer = peers[0]
            assert peer["background"] and "mirror" in peer["actions"]
            target = dict(
                target_client_id=peer["client_id"],
                target_document_uuid="pcb_mini2",
                project_uuid="project1",
            )
            identity = rpc(bridge, "workbench_current", **target)
            assert identity["ok"] and identity["document_uuid"] == "pcb_mini2", identity
            blocked = rpc(bridge, "workbench_rules", dynamic=True, **target)
            assert blocked["error_code"] == "PANEL_REQUIRED", blocked
            data = rpc(bridge, "workbench_sync", dynamic=True, **target)
            assert data["ok"] and data["board_ref"] and data["board_token"], data
            validation = rpc(bridge, "board_validate", dynamic=True, board_ref=data["board_ref"])
            assert validation["valid_parse"], validation
        finally:
            out, err = child.communicate(input=b"stop\n", timeout=15)
            assert child.returncode == 0, err
        assert out.strip() == b"1", (out, err)
        assert not bridge.lease_manager.status()["peers"]


@pytest.mark.integration
def test_review_waits_for_heartbeat_without_replaying_commands(bridge, monkeypatch):
    session = dict(
        IDENTITY, client_id="warming", document_type="pcb", is_ready=False, workbench_protocol=1
    )
    post(bridge, "/api/v1/sessions/register", session)
    beat = "/api/v1/sessions/heartbeat"
    post(bridge, beat, session)
    saw_warming = threading.Event()
    orig_peers = bridge.panel_mailbox.peers

    def _tracked_peers(manager):
        rows = orig_peers(manager)
        if any(row.get("client_id") == "warming" and not row.get("is_ready") for row in rows):
            saw_warming.set()
        return rows

    monkeypatch.setattr(bridge.panel_mailbox, "peers", _tracked_peers)
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(
            rpc,
            bridge,
            "workbench_current",
            target_client_id="warming",
            target_document_uuid=IDENTITY["document_uuid"],
        )
        assert saw_warming.wait(timeout=5.0)
        assert not task.done()
        session["is_ready"] = True
        post(bridge, beat, session)
        assert _wait_for_unsent_command(bridge, "warming", task)
        command = post(bridge, beat, session)["workbench_command"]
        assert command and command["action"] == "current"
        assert not post(bridge, beat, session)["workbench_command"]
        reply = dict(IDENTITY, id=command["id"], ok=True)
        post(bridge, beat, dict(session, workbench_result=reply))
        assert task.result(timeout=5)["ok"]


@pytest.mark.node
@pytest.mark.skipif(not shutil.which("node"), reason="Node required for EDA host mock")
def test_host_handoff_switch_and_reconnect(tmp_path):
    js = tmp_path / "handoff.cjs"
    js.write_text(
        """
const assert = require('node:assert/strict');
const source = require('node:fs').readFileSync(process.argv[2], 'utf8');
let tick, presence, close, command, exported=0, uploaded=0, reply;
let doc = {documentType: 3, uuid:'A', parentProjectUuid:'P'};
const live = new Set();
const eda = {
  dmt_SelectControl: { getCurrentDocumentInfo: async () => doc },
  sys_FileManager: {getDocumentFile: async () => {
    exported++;
    doc = {...doc, uuid:'B'};
    return new Blob(['old']);
  }},
  sys_IFrame: {openIFrame: async (...args) => {close=args.at(-1).buttonCallbackFn; return true;}},
  sys_MessageBus: {subscribe: (_, callback) => {presence=callback;}},
  sys_ClientUrl: {request: async (url, method, body) => {
    const req = JSON.parse(body || '{}');
    if (url.endsWith('/status')) return {service:'eprjphys-daemon'};
    if (url.endsWith('/register')) live.add(req.document_uuid);
    if (url.endsWith('/disconnect')) live.clear();
    if (url.endsWith('/inspect')) uploaded++;
    if (url.endsWith('/heartbeat')) {
      if (req.workbench_result) reply=req.workbench_result;
      const next = command; command=null;
      return {ok:true,workbench_command:next};
    }
    return {ok:true};
  }}
};
const timer = (fn, ms) => {if (fn.name==='pollHost') tick=fn; return 1;};
const host = new Function('eda','setTimeout','clearTimeout',source+
  ';return edaEsbuildExportName;')(eda,timer,()=>{});
(async()=>{
  host.activate();
  await tick();
  assert.deepEqual([...live],['A']);
  assert.equal(close,undefined);
  command={action:'mirror',id:'m',project_uuid:'P',document_uuid:'A'};
  await tick();
  assert.equal(exported,1);
  assert.equal(uploaded,0);
  assert.equal(reply.ok,false);
  await tick();
  assert.deepEqual([...live],['B']);
  await host.eprjphysWorkbenchReveal();
  presence('online');
  await tick();
  assert.equal(live.size,0);
  close('close');
  await tick();
  assert.deepEqual([...live],['B']);
  doc={...doc,documentType:1};
  await tick();
  assert.equal(live.size,0);
  await host.deactivate();
})().catch(e=>{console.error(e);process.exitCode=1;});
""",
        encoding="utf8",
    )
    subprocess.run(
        ["node", str(js), str(ROOT / "jlc-extension/dist/index.js")],
        check=True,
        timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


@pytest.mark.integration
def test_compact_mirror_preserves_followup_and_audit_access(bridge):
    data = rpc(bridge, "workbench_sync", gateway_export=str(BOARD), **IDENTITY)
    assert set(data) == {"ok", "filename", "status", "board_ref", "board_token"}, data
    assert data["status"]["head_commit_id"] is None
    assert data["status"]["state"] == "untracked"
    ref = data["board_ref"]
    tok = data["board_token"]
    assert rpc(bridge, "board_validate", board_ref=ref)["valid_parse"]
    assert rpc(bridge, "workbench_history", board_ref=ref)["board_token"] == tok
    compact = rpc(bridge, "workbench_workspace", board_ref=ref)
    assert compact["board_path"] and compact["repo_root"] and compact["board_token"] == tok
    full = rpc(bridge, "workbench_workspace", board_ref=ref, response_detail="full")
    assert full["board_ref"] == ref and full["board_token"] and full["geometry_hash"]
    assert full["status"]["source_sha256"] and full["status"]["canonical_sha256"]
    assert not rpc(bridge, "workbench_workspace", board_ref=ref, board_token="wrong")["ok"]
    assert not rpc(bridge, "workbench_workspace", board_ref=ref, project_uuid="wrong")["ok"]
    saved_result = rpc(
        bridge, "workbench_transaction", board_ref=ref, expected_head="unborn", message="first"
    )
    assert saved_result["ok"] and saved_result["created"], saved_result
    again = rpc(bridge, "workbench_workspace", board_ref=ref)
    assert again["status"]["head_commit_id"] == saved_result["commit_id"]


def test_revision_detail_does_not_hide_risks_or_change_domain_record():
    from eprjphys.mcp.result_detail import result_view

    tool = "eprjphys_workbench_sync"
    locks = [{"owner": "another editor", "target": "PCB1.epro2"}]
    status = dict(
        state="metadata_only_change",
        head_commit_id="abc",
        branch="main",
        active_locks=locks,
        all_locks=locks,
        initialized=True,
        canonical_changed=False,
        raw_changed=True,
        source_sha256="x" * 64,
        warning="review required",
    )
    raw = dict(
        ok=True,
        board_ref="c_123",
        filename="PCB1.epro2",
        status=status,
        repo_root="private",
        board_token="t" * 64,
        geometry_hash="g" * 64,
    )
    brief = result_view(tool, raw, "compact")
    assert brief["status"] == dict(
        state="metadata_only_change",
        head_commit_id="abc",
        branch="main",
        active_locks=locks,
        warning="review required",
    )
    assert "source_sha256" in status and "all_locks" in status
    assert result_view(tool, raw, "full") is raw
    error = dict(raw, ok=False, error_code="STALE_BOARD")
    assert result_view(tool, error, "compact") is error
    assert result_view("unrelated", raw, "compact") is raw
