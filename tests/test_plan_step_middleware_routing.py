"""Unit and integration tests for per-step plan middleware, routing, and live sync."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from conftest import parse_call_tool_dict
from eprjphys.core.envelope import unpack_envelope
from eprjphys.mcp.constants import KIT_WRITE_NAME
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.dispatch import dispatch_name
from eprjphys.mcp.middleware import ToolCallContext, get_current_tool_context
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.routers.macro import (
    handle_macro_launch,
    handle_macro_recover,
)
from eprjphys.mcp.routers.macro import (
    router as macro_router,
)
from eprjphys.mcp.schemas.common import EmptyToolRequest, TargetRoutingMixin
from eprjphys.mcp.schemas.macro import MacroLaunchRequest, MacroRecoverRequest
from eprjphys.mcp.toolsets import ToolsetCatalog
from eprjphys.server.broker_lease import BrokerLeaseManager, get_current_routing_target
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.server.jobs import Scheduler
from eprjphys.server.panel import PanelMailbox
from eprjphys.services.macro_service import run_macro_launch

ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "tests/fixtures/public/mini_2layer.epro2"


def _post(server, path: str, payload: dict[str, Any]) -> dict[str, Any]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{server.server_port}{path}",
        json.dumps(payload).encode(),
        {"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=12) as stream:
        return unpack_envelope(json.load(stream))


def _rpc(server, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    url = f"http://127.0.0.1:{server.server_port}/mcp/static"

    async def _call() -> dict[str, Any]:
        async with (
            streamable_http_client(url) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream, validate_tool_results=True) as session,
        ):
            await session.initialize()
            res = await session.call_tool(tool_name, arguments)
            return parse_call_tool_dict(res)

    return anyio.run(_call)


class _RecordingLeaseManager(BrokerLeaseManager):
    """BrokerLeaseManager subclass that records every resolve_target invocation."""

    def __init__(self) -> None:
        super().__init__()
        self.resolve_calls: list[dict[str, Any]] = []

    def resolve_target(
        self,
        *,
        target_client_id: str | None = None,
        target_document_uuid: str | None = None,
        require_ready: bool = True,
        promote_if_standby: bool = True,
        panel_rows: list[dict[str, Any]] | None = None,
        panel_action: str = "current",
    ):
        self.resolve_calls.append(
            {
                "target_client_id": target_client_id,
                "target_document_uuid": target_document_uuid,
                "panel_rows_is_none": panel_rows is None,
                "panel_row_count": len(panel_rows) if panel_rows is not None else 0,
                "panel_action": panel_action,
            }
        )
        return super().resolve_target(
            target_client_id=target_client_id,
            target_document_uuid=target_document_uuid,
            require_ready=require_ready,
            promote_if_standby=promote_if_standby,
            panel_rows=panel_rows,
            panel_action=panel_action,
        )


def _make_multitab_runtime():
    lease_mgr = _RecordingLeaseManager()
    mailbox = PanelMailbox()
    scheduler = Scheduler()
    for cid, doc in (("tab-a", "doc-a"), ("tab-b", "doc-b")):
        peer, _ = lease_mgr.register_peer(cid, document_uuid=doc, metadata={"background": False})
        mailbox.poll(peer, {"project_uuid": "proj-1"})
    bridge = SimpleNamespace(
        lease_manager=lease_mgr,
        panel_mailbox=mailbox,
        scheduler=scheduler,
    )
    runtime = McpRuntimeContext(bridge_server=bridge)
    return runtime, lease_mgr, mailbox, scheduler


def test_multitab_launch_and_resume_with_new_client_id(tmp_path):
    runtime, lease_mgr, mailbox, _ = _make_multitab_runtime()
    observed: list[tuple[str, str | None, str | None]] = []

    board_router = DomainRouter("board")

    def plain(_req: EmptyToolRequest):
        observed.append(("plain", None, None))
        return {"ok": True}

    def routed(req: TargetRoutingMixin):
        tgt = get_current_routing_target()
        observed.append(
            (
                "routed",
                tgt.target_client_id if tgt else req.target_client_id,
                tgt.target_document_uuid if tgt else req.target_document_uuid,
            )
        )
        return {"ok": True, "client": req.target_client_id, "doc": req.target_document_uuid}

    board_router.add_tool("plain", plain, request_model=EmptyToolRequest, read_only=True)
    board_router.add_tool("routed", routed, request_model=TargetRoutingMixin, read_only=True)

    catalog = ToolsetCatalog()
    catalog.register_router(board_router)
    runtime.catalog = catalog

    log_path = tmp_path / "multitab.jsonl"
    launch_req = MacroLaunchRequest(
        plan={
            "steps": [
                {"id": "s1", "tool": "eprjphys_board_plain"},
                {"id": "s2", "tool": "eprjphys_board_routed", "depends_on": ["s1"]},
            ]
        },
        log_path=str(log_path),
        target_client_id="tab-b",
        target_document_uuid="doc-b",
    )
    outer_ctx = ToolCallContext(
        tool_name="eprjphys_plan_run",
        correlation_id="corr_launch",
        session_id="sess_test",
        cancel_event=threading.Event(),
    )
    res = handle_macro_launch(launch_req, runtime, outer_ctx)
    assert res["ok"] is True
    assert observed == [("plain", None, None), ("routed", "tab-b", "doc-b")]
    assert lease_mgr.resolve_calls == [
        {
            "target_client_id": "tab-b",
            "target_document_uuid": "doc-b",
            "panel_rows_is_none": True,
            "panel_row_count": 0,
            "panel_action": "current",
        }
    ]

    # Truncate journal so step s2 is unfinished, reconnect a new browser tab for doc-b.
    lines = log_path.read_text(encoding="utf-8").splitlines()
    log_path.write_text("\n".join(lines[:-3]) + "\n", encoding="utf-8")

    new_peer, _ = lease_mgr.register_peer(
        "tab-b-reconnected", document_uuid="doc-b", metadata={"background": False}
    )
    mailbox.poll(new_peer, {"project_uuid": "proj-1"})
    lease_mgr.resolve_calls.clear()
    observed.clear()

    recover_req = MacroRecoverRequest(
        log_path=str(log_path),
        target_client_id="tab-b-reconnected",
        target_document_uuid="doc-b",
    )
    recover_ctx = ToolCallContext(
        tool_name="eprjphys_plan_resume",
        correlation_id="corr_resume",
        session_id="sess_test",
        cancel_event=threading.Event(),
    )
    resumed = handle_macro_recover(recover_req, runtime, recover_ctx)
    assert resumed["ok"] is True
    assert resumed["plan_hash"] == res["plan_hash"]
    assert observed == [("routed", "tab-b-reconnected", "doc-b")]
    assert lease_mgr.resolve_calls == [
        {
            "target_client_id": "tab-b-reconnected",
            "target_document_uuid": "doc-b",
            "panel_rows_is_none": True,
            "panel_row_count": 0,
            "panel_action": "current",
        }
    ]


def test_workbench_steps_pass_panel_action_and_live_panel_rows(tmp_path):
    runtime, lease_mgr, _, _ = _make_multitab_runtime()
    wb_router = DomainRouter("workbench")
    seen_contexts: list[tuple[str, bool]] = []

    def fake_drc(_req: TargetRoutingMixin):
        ctx = get_current_tool_context()
        seen_contexts.append(
            (
                ctx.tool_name if ctx else "",
                ctx.schedule_mirror_commit is not None if ctx else False,
            )
        )
        return {"ok": True}

    def fake_sync(_req: TargetRoutingMixin):
        ctx = get_current_tool_context()
        seen_contexts.append(
            (
                ctx.tool_name if ctx else "",
                ctx.schedule_mirror_commit is not None if ctx else False,
            )
        )
        return {"ok": True}

    wb_router.add_tool(
        "drc",
        fake_drc,
        request_model=TargetRoutingMixin,
        requires_live_eda=True,
        lane="normal",
        read_only=True,
    )
    wb_router.add_tool(
        "sync",
        fake_sync,
        request_model=TargetRoutingMixin,
        requires_live_eda=True,
        lane="write",
        read_only=False,
    )

    catalog = ToolsetCatalog()
    catalog.register_router(wb_router)
    runtime.catalog = catalog

    req = MacroLaunchRequest(
        plan={
            "steps": [
                {"id": "sync", "tool": "eprjphys_workbench_sync"},
                {"id": "drc", "tool": "eprjphys_workbench_drc", "depends_on": ["sync"]},
            ]
        },
        log_path=str(tmp_path / "wb.jsonl"),
        target_client_id="tab-b",
        target_document_uuid="doc-b",
    )
    outer_ctx = ToolCallContext(
        tool_name="eprjphys_plan_run",
        correlation_id="corr_wb",
        session_id="sess_wb",
        cancel_event=threading.Event(),
    )
    result = handle_macro_launch(req, runtime, outer_ctx)
    assert result["ok"] is True
    assert seen_contexts == [
        ("eprjphys_workbench_sync", True),
        ("eprjphys_workbench_drc", False),
    ]
    assert lease_mgr.resolve_calls == [
        {
            "target_client_id": "tab-b",
            "target_document_uuid": "doc-b",
            "panel_rows_is_none": False,
            "panel_row_count": 2,
            "panel_action": "mirror",
        },
        {
            "target_client_id": "tab-b",
            "target_document_uuid": "doc-b",
            "panel_rows_is_none": False,
            "panel_row_count": 2,
            "panel_action": "native",
        },
    ]


def test_step_conflicting_target_client_id_is_rejected(tmp_path):
    runtime, _, _, _ = _make_multitab_runtime()
    calls: list[str] = []
    board_router = DomainRouter("board")

    def routed(req: TargetRoutingMixin):
        calls.append(str(req.target_client_id))
        return {"ok": True}

    board_router.add_tool("routed", routed, request_model=TargetRoutingMixin, read_only=True)
    catalog = ToolsetCatalog()
    catalog.register_router(board_router)
    runtime.catalog = catalog

    # Conflicting target_client_id on a step must be rejected without executing the tool.
    conflict_res = run_macro_launch(
        [{"id": "s1", "tool": "eprjphys_board_routed", "arguments": {"target_client_id": "tab-a"}}],
        target_client_id="tab-b",
        target_document_uuid="doc-b",
        log_path=tmp_path / "conflict.jsonl",
        runtime=runtime,
    )
    assert conflict_res["ok"] is False
    assert conflict_res["steps"]["s1"]["status"] == "failed"
    assert conflict_res["steps"]["s1"]["error_code"] == "PLAN_CLIENT_CONFLICT"
    assert calls == []

    # Matching explicit target_client_id succeeds.
    match_res = run_macro_launch(
        [{"id": "s1", "tool": "eprjphys_board_routed", "arguments": {"target_client_id": "tab-b"}}],
        target_client_id="tab-b",
        target_document_uuid="doc-b",
        log_path=tmp_path / "match.jsonl",
        runtime=runtime,
    )
    assert match_res["ok"] is True
    assert calls == ["tab-b"]


@pytest.mark.integration
def test_live_workbench_sync_inside_plan_does_not_block_parse_and_commits_in_write_lane(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "private"))
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "vault.key"))
    server = create_bridge_server(port=0, quiet=True)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        # Pre-seed board cache via offline sync so we have a valid board_token for the panel reply.
        identity = {"project_uuid": "project1", "document_uuid": "pcb_mini2"}
        seeded = _rpc(
            server,
            "eprjphys_workbench_sync",
            {
                "gateway_export": str(BOARD),
                "response_detail": "full",
                **identity,
            },
        )
        assert seeded["ok"], seeded

        # Register TWO tabs on the bridge to verify multi-tab routing.
        tab1 = {
            "project_uuid": "project1",
            "document_uuid": "pcb_other",
            "client_id": "tab1",
            "is_ready": True,
            "document_type": "pcb",
            "workbench_protocol": 1,
        }
        tab2 = {
            **identity,
            "client_id": "tab2",
            "is_ready": True,
            "document_type": "pcb",
            "board_token": seeded["board_token"],
            "workbench_protocol": 1,
        }
        for sess in (tab1, tab2):
            _post(server, "/api/v1/sessions/register", sess)
            _post(server, "/api/v1/sessions/heartbeat", sess)

        # Spy on scheduler.run to record (label, lane, resource) for every scheduled job.
        scheduled_jobs: list[tuple[str, str, str]] = []
        orig_run = server.scheduler.run

        def spy_run(owner, label, fn, lane="normal", key=None, **kwargs):
            scheduled_jobs.append((label, lane, kwargs.get("resource", "solve")))
            return orig_run(owner, label, fn, lane=lane, key=key, **kwargs)

        monkeypatch.setattr(server.scheduler, "run", spy_run)

        plan_args = {
            "target_client_id": "tab2",
            "target_document_uuid": "pcb_mini2",
            "log_path": str(tmp_path / "live_sync_plan.jsonl"),
            "plan": {
                "steps": [
                    {"id": "sync", "tool": "eprjphys_workbench_sync", "arguments": {}},
                    {
                        "id": "validate",
                        "tool": "eprjphys_board_validate",
                        "depends_on": ["sync"],
                        "arguments": {},
                    },
                ]
            },
        }

        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(_rpc, server, "eprjphys_plan_run", plan_args)
            command = None
            for _ in range(80):
                # Tab 1 must never receive the command meant for tab 2.
                tab1_poll = _post(server, "/api/v1/sessions/heartbeat", tab1)
                assert not tab1_poll.get("workbench_command")
                command = _post(server, "/api/v1/sessions/heartbeat", tab2).get(
                    "workbench_command"
                )
                if command or future.done():
                    break
                time.sleep(0.025)

            assert command is not None and command["action"] == "mirror"

            # While eprjphys_workbench_sync is awaiting the panel reply:
            # 1. No write-lane barrier may be held on the scheduler.
            # 2. A /inspect parse job must execute immediately without deadlocking.
            assert not any(j.lane == "write" for j in server.scheduler.active.values())
            parse_done = server.scheduler.run(
                "tab2",
                "/inspect",
                lambda: "parsed_ok",
                lane="normal",
                resource="parse",
            )
            assert parse_done == "parsed_ok"

            # Reply from tab2 so commit_mirror runs and acquires the write barrier.
            _post(
                server,
                "/api/v1/sessions/heartbeat",
                {
                    **tab2,
                    "workbench_result": {
                        **identity,
                        "id": command["id"],
                        "ok": True,
                        "board_token": seeded["board_token"],
                    },
                },
            )
            plan_result = future.result(timeout=15)

        assert plan_result["ok"] is True, plan_result
        assert plan_result["status"] == "completed"
        assert plan_result["steps"]["sync"]["status"] == "succeeded"
        assert plan_result["steps"]["validate"]["status"] == "succeeded"

        # Plan orchestrator itself did not run on the scheduler; sync committed on write lane
        # AFTER the /inspect parse job completed, and board_validate ran on normal lane.
        labels = [item[0] for item in scheduled_jobs]
        assert "eprjphys_plan_run" not in labels
        assert ("/inspect", "normal", "parse") in scheduled_jobs
        assert ("eprjphys_workbench_sync", "write", "solve") in scheduled_jobs
        assert ("eprjphys_board_validate", "normal", "solve") in scheduled_jobs
        assert scheduled_jobs.index(("/inspect", "normal", "parse")) < scheduled_jobs.index(
            ("eprjphys_workbench_sync", "write", "solve")
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_outer_cancel_and_timeout_budget_propagate_to_plan_steps(tmp_path):
    runtime, _, _, scheduler = _make_multitab_runtime()
    started = threading.Event()
    router = DomainRouter("board")

    def slow(_req: EmptyToolRequest):
        started.set()
        ctx = get_current_tool_context()
        assert ctx is not None
        ctx.cancel_event.wait(timeout=5.0)
        return {"ok": True}

    router.add_tool("slow", slow, request_model=EmptyToolRequest, read_only=True)
    catalog = ToolsetCatalog()
    catalog.register_router(router)
    runtime.catalog = catalog

    # 1. Outer cancel_event cancels an active step job cleanly.
    cancel_ev = threading.Event()
    outer_ctx = ToolCallContext(
        tool_name="eprjphys_plan_run",
        correlation_id="corr_cancel",
        session_id="sess_cancel",
        cancel_event=cancel_ev,
        deadline_monotonic=time.monotonic() + 30.0,
    )
    req = MacroLaunchRequest(
        plan={"steps": [{"id": "s1", "tool": "eprjphys_board_slow"}]},
        log_path=str(tmp_path / "cancel.jsonl"),
    )

    def _trigger_cancel():
        assert started.wait(timeout=5.0)
        cancel_ev.set()

    canceller = threading.Thread(target=_trigger_cancel, daemon=True)
    canceller.start()
    res = handle_macro_launch(req, runtime, outer_ctx)
    canceller.join(timeout=5.0)
    assert res["ok"] is False
    assert res["steps"]["s1"]["status"] == "failed"
    assert res["steps"]["s1"]["error_code"] == "JOB_CANCELLED"
    assert not scheduler.active

    # 2. Exhausted outer deadline_monotonic rejects before invoking the step.
    started.clear()
    expired_ctx = ToolCallContext(
        tool_name="eprjphys_plan_run",
        correlation_id="corr_timeout",
        session_id="sess_timeout",
        cancel_event=threading.Event(),
        deadline_monotonic=time.monotonic() - 1.0,
    )
    timeout_req = MacroLaunchRequest(
        plan={"steps": [{"id": "s1", "tool": "eprjphys_board_slow"}]},
        log_path=str(tmp_path / "timeout.jsonl"),
    )
    res_timeout = handle_macro_launch(timeout_req, runtime, expired_ctx)
    assert res_timeout["ok"] is False
    assert res_timeout["steps"]["s1"]["status"] == "failed"
    assert not started.is_set()
    assert expired_ctx.cancel_event.is_set()


def test_plan_tools_metadata_and_cython_annotation_guardrails():
    by_name = {tool.name: tool for tool in macro_router.tools}
    for name in ("eprjphys_plan_run", "eprjphys_plan_resume"):
        tool = by_name[name]
        assert tool.meta.lane == "normal"
        assert tool.meta.annotations.read_only_hint is False
        assert tool.meta.annotations.destructive_hint is True
        assert dispatch_name(tool) == KIT_WRITE_NAME

    for rel in ("src/eprjphys/mcp/routers/macro.py", "src/eprjphys/mcp/schemas/macro.py"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "from __future__ import annotations" not in text
