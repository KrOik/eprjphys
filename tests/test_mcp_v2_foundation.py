"""Comprehensive in-memory unit tests for EprjPhys MCP v2 Wave 1 foundation."""

import ast
import io
import json
import pathlib
import sys
import threading
import time
import types as pytypes
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import anyio
import mcp.types as types
import pytest
from mcp import ClientSession
from mcp.shared.exceptions import MCPError
from mcp.shared.memory import create_client_server_memory_streams
from pydantic import Field

from eprjphys.core.ir import BoardGeometry, Pad, StackupLayer, TraceSegment, Via
from eprjphys.mcp.artifacts import (
    ArtifactNotFoundError,
    ArtifactResourceStore,
    ArtifactSliceError,
)
from eprjphys.mcp.context import (
    PCB_PROBES_PROFILE,
    STANDARD_PROFILE,
    McpRuntimeContext,
    session_scope,
)
from eprjphys.mcp.design_plan import DesignPlanError
from eprjphys.mcp.middleware import ToolCallContext, get_correlation_id
from eprjphys.mcp.resources import (
    ARTIFACT_CHUNK_TEMPLATE,
    ARTIFACT_SLICE_TEMPLATE,
    ARTIFACT_TEMPLATE,
    BOARD_NET_TEMPLATE,
    BOARD_SUMMARY_TEMPLATE,
    PEERS_ONLINE_URI,
    SYSTEM_STATUS_URI,
    TOOL_INPUT_TEMPLATE,
    cache_board_geometry_resources,
)
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas import (
    CursorPageRequest,
    McpOutputModel,
    McpRequestModel,
    TargetRoutingMixin,
    paginate_sequence,
)
from eprjphys.mcp.toolsets import (
    KIT_TOOLS_NAME,
    EprjPhysMcpServer,
    McpAppBuilder,
)
from eprjphys.server.broker_lease import BrokerLeaseManager, get_current_routing_target
from eprjphys.server.build_info import ABI_FINGERPRINT_ENV, get_abi_fingerprint, get_build_info
from eprjphys.server.jobs import Scheduler
from eprjphys.server.panel import PanelMailbox, current_bridge


class SampleProbeRequest(TargetRoutingMixin):
    rail: str = Field(default="VDD_3V3", description="Power rail name.")
    item_count: int = Field(default=3, ge=1, le=5000)


class SampleProbeResponse(McpOutputModel):
    ok: bool = True
    rail: str
    worker_thread: int
    correlation_id: str | None = None
    routed_client_id: str | None = None
    routed_doc_uuid: str | None = None
    bridge_attached: bool = False
    items: list[dict[str, Any]] = Field(default_factory=list)


class WritePatchRequest(TargetRoutingMixin):
    commit_message: str = Field(min_length=1)


class ErrorTriggerRequest(McpRequestModel):
    kind: str


class BridgeValidationError(ValueError):
    """Lightweight stand-in matching `eprjphys.server.http_bridge.BridgeValidationError`."""

    def __init__(
        self, message: str, *, error_code: str = "INVALID_PARAM", hints: list[str] | None = None
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.hints = hints or []


@dataclass
class FakeTelemetryTracker:
    events: list[dict[str, Any]] = field(default_factory=list)

    def track(
        self,
        event: str,
        *,
        surface: str,
        properties: dict[str, Any] | None = None,
        duration_ms: float | None = None,
        status: str | None = None,
        error_code: str | None = None,
    ) -> None:
        self.events.append(
            {
                "event": event,
                "surface": surface,
                "properties": dict(properties or {}),
                "duration_ms": duration_ms,
                "status": status,
                "error_code": error_code,
            }
        )


@dataclass
class FakeBridgeServer:
    scheduler: Scheduler = field(default_factory=lambda: Scheduler(capacity=2))
    lease_manager: BrokerLeaseManager = field(default_factory=BrokerLeaseManager)
    panel_mailbox: PanelMailbox = field(default_factory=PanelMailbox)


def _build_sample_routers(loop_thread_box: list[int] | None = None) -> list[DomainRouter]:
    board_router = DomainRouter(domain="board", default_toolset="board")
    power_router = DomainRouter(domain="power", default_toolset="power")
    vcs_router = DomainRouter(domain="vcs", default_toolset="vcs")
    unsafe_router = DomainRouter(domain="unsafe", default_toolset="unsafe")

    @board_router.tool(
        "validate",
        description="Validate board stackup and structure.",
        request_model=SampleProbeRequest,
        response_model=SampleProbeResponse,
        lane="normal",
        read_only=True,
    )
    def handle_board_sanity(
        req: SampleProbeRequest,
        _runtime: McpRuntimeContext,
        call_ctx: ToolCallContext,
    ) -> dict[str, Any]:
        call_ctx.report_progress_sync(1.0, 2.0, "Scanning stackup")
        target = get_current_routing_target()
        items = [
            {"idx": idx, "label": f"{req.rail}_seg_{idx:04d}", "payload": "x" * 24}
            for idx in range(req.item_count)
        ]
        call_ctx.report_progress_sync(2.0, 2.0, "Done")
        return {
            "ok": True,
            "rail": req.rail,
            "worker_thread": threading.get_ident(),
            "correlation_id": get_correlation_id(),
            "routed_client_id": target.target_client_id if target else None,
            "routed_doc_uuid": target.target_document_uuid if target else None,
            "bridge_attached": current_bridge() is not None,
            "items": items,
        }

    @board_router.tool(
        "inspect",
        description="Inspect pad neighborhood on saved or mirrored PCB.",
        request_model=SampleProbeRequest,
        lane="normal",
        read_only=True,
    )
    def handle_board_neighborhood(req: SampleProbeRequest) -> dict[str, Any]:
        return {"ok": True, "probe": "neighborhood", "rail": req.rail}

    @board_router.tool(
        "pinout",
        description="Inspect schematic/PCB pinout parity.",
        request_model=SampleProbeRequest,
        lane="normal",
        read_only=True,
    )
    def handle_board_pinout(req: SampleProbeRequest) -> dict[str, Any]:
        return {"ok": True, "probe": "pinout", "rail": req.rail}

    @power_router.tool(
        "resistance",
        description="Solve fixed-port DC copper resistance.",
        request_model=SampleProbeRequest,
        lane="normal",
        read_only=True,
    )
    def handle_power_resistance(req: SampleProbeRequest) -> dict[str, Any]:
        return {"ok": True, "probe": "resistance", "rail": req.rail}

    @power_router.tool(
        "solve",
        description="Solve full-board DC IR and electro-thermal field.",
        request_model=ErrorTriggerRequest,
        lane="normal",
        timeout_s=0.15,
        requires_live_eda=False,
    )
    def handle_power_solve(req: ErrorTriggerRequest) -> dict[str, Any]:
        if req.kind == "bridge_validation":
            raise BridgeValidationError(
                "Rail current must be positive.",
                error_code="NEGATIVE_CURRENT",
                hints=["Supply current_a > 0 in power-intent.yaml."],
            )
        if req.kind == "design_plan":
            raise DesignPlanError("Cycle detected in step graph.", error_code="PLAN_CYCLE")
        if req.kind == "value_error":
            raise ValueError("Invalid net selector '???'.")
        if req.kind == "file_not_found":
            raise FileNotFoundError("Missing board file demo.epro2")
        if req.kind == "slow_timeout":
            time.sleep(1.0)
            return {"ok": True}
        return {"ok": True, "kind": req.kind}

    @vcs_router.tool(
        "commit",
        description="Commit a hardware revision snapshot (write lane).",
        request_model=WritePatchRequest,
        lane="write",
        requires_live_eda=True,
    )
    def handle_vcs_commit(req: WritePatchRequest) -> dict[str, Any]:
        target = get_current_routing_target()
        return {
            "ok": True,
            "committed": req.commit_message,
            "client_id": target.target_client_id if target else None,
            "document_uuid": target.target_document_uuid if target else None,
        }

    @unsafe_router.tool(
        "invoke",
        description="Gated raw live-EDA API escape hatch.",
        request_model=SampleProbeRequest,
        lane="write",
        unsafe=True,
    )
    def handle_unsafe_invoke(req: SampleProbeRequest) -> dict[str, Any]:
        return {"ok": True, "invoked": req.rail}

    if loop_thread_box is not None:
        loop_thread_box.append(threading.get_ident())

    return [board_router, power_router, vcs_router, unsafe_router]


@asynccontextmanager
async def open_test_session(
    server: EprjPhysMcpServer,
    *,
    notifications: list[types.ServerNotification] | None = None,
) -> AsyncIterator[ClientSession]:
    """Connect an official `mcp.ClientSession` to `server` over in-memory AnyIO streams."""

    async def _on_message(msg: Any) -> None:
        if notifications is not None and isinstance(msg, types.ServerNotification):
            notifications.append(msg)

    async with create_client_server_memory_streams() as (client_streams, server_streams):
        client_read, client_write = client_streams
        server_read, server_write = server_streams
        init_opts = server.create_initialization_options()

        async with anyio.create_task_group() as tg:
            tg.start_soon(server.run, server_read, server_write, init_opts, True)
            try:
                async with ClientSession(
                    client_read,
                    client_write,
                    message_handler=_on_message,
                    validate_tool_results=True,
                ) as session:
                    await session.initialize()
                    yield session
            finally:
                await client_write.aclose()
                await server_write.aclose()


def test_cython_concrete_annotations_rule() -> None:
    """Ensure Wave 1 MCP schema/router modules omit `from __future__ import annotations`."""
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    checked_files = [
        repo_root / "src/eprjphys/mcp/schemas/__init__.py",
        repo_root / "src/eprjphys/mcp/schemas/common.py",
        repo_root / "src/eprjphys/mcp/router_base.py",
        repo_root / "src/eprjphys/mcp/toolsets.py",
        repo_root / "src/eprjphys/mcp/resources.py",
        repo_root / "src/eprjphys/mcp/middleware.py",
        repo_root / "src/eprjphys/mcp/context.py",
        repo_root / "src/eprjphys/mcp/artifacts.py",
    ]
    for path in checked_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        future_imports = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
        ]
        assert not future_imports, (
            f"Cython rule violated in {path}: must not use postponed string annotations"
        )


def test_server_json_registry_descriptor() -> None:
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    descriptor = json.loads((repo_root / "server.json").read_text(encoding="utf-8"))
    assert "eprjphys" in descriptor["name"]
    transports = {pkg["transport"]["type"] for pkg in descriptor["packages"]}
    assert transports == {"stdio", "streamable-http"}


def test_build_info_abi_fingerprint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ABI_FINGERPRINT_ENV, raising=False)
    info = get_build_info()
    assert "version" in info and "build_stamp" in info and "git_commit" in info

    fp1 = get_abi_fingerprint(tool_catalog_hash="cat_a")
    fp2 = get_abi_fingerprint(tool_catalog_hash="cat_a")
    fp3 = get_abi_fingerprint(tool_catalog_hash="cat_b")
    assert fp1.startswith("abi1-")
    assert fp1 == fp2
    assert fp1 != fp3

    # Simulate baked compiled wheel metadata (`eprjphys.server._compiled_build_info`).
    fake_mod = pytypes.ModuleType("eprjphys.server._compiled_build_info")
    fake_mod.WHEEL_TREE_SHA256 = "deadbeef" * 8  # type: ignore[attr-defined]
    fake_mod.GIT_COMMIT = "1234abc"  # type: ignore[attr-defined]
    fake_mod.BUILD_TIMESTAMP_UTC = "2026-12-20T00:00:00Z"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "eprjphys.server._compiled_build_info", fake_mod)

    compiled_fp = get_abi_fingerprint(tool_catalog_hash="cat_a")
    assert compiled_fp.startswith("abi1-")
    assert compiled_fp != fp1


def test_artifact_store_ttl_lru_and_json_pointer_slices() -> None:
    now = [100.0]
    store = ArtifactResourceStore(
        max_entries=2,
        max_total_bytes=64 * 1024,
        ttl_seconds=10.0,
        clock=lambda: now[0],
    )

    r1 = store.put({"nets": [{"name": "VDD/1", "drop~mv": 12.5}, {"name": "GND"}]})
    assert store.get_slice(r1.artifact_id, "/nets/0/name") == "VDD/1"
    # RFC 6901 ~0 -> ~ and URL-encoded %2F -> /
    assert store.get_slice(r1.artifact_id, "%2Fnets%2F0%2Fdrop~0mv") == 12.5

    with pytest.raises(ArtifactSliceError) as exc_forbidden:
        store.get_slice(r1.artifact_id, "/__proto__/polluted")
    assert exc_forbidden.value.error_code == "FORBIDDEN_JSON_POINTER"

    with pytest.raises(ArtifactSliceError) as exc_oob:
        store.get_slice(r1.artifact_id, "/nets/9")
    assert exc_oob.value.error_code == "SLICE_NOT_FOUND"

    # LRU eviction when max_entries=2 is exceeded.
    r2 = store.put({"k": 2})
    _ = store.get(r1.artifact_id)  # Touch r1 so r2 is LRU victim.
    r3 = store.put({"k": 3})
    assert store.get(r1.artifact_id) is not None
    assert store.get(r2.artifact_id) is None
    assert store.get(r3.artifact_id) is not None

    # TTL expiry.
    now[0] += 15.0
    with pytest.raises(ArtifactNotFoundError):
        store.get_payload(r1.artifact_id)


def test_cursor_pagination_helpers() -> None:
    rows = list(range(12))
    p1, c1 = paginate_sequence(rows, cursor=None, limit=5, scope="findings")
    assert p1 == [0, 1, 2, 3, 4]
    assert c1 is not None

    req2 = CursorPageRequest(cursor=c1, limit=5)
    p2, c2 = paginate_sequence(rows, cursor=req2.cursor, limit=req2.limit, scope="findings")
    assert p2 == [5, 6, 7, 8, 9]
    assert c2 is not None

    p3, c3 = paginate_sequence(rows, cursor=c2, limit=5, scope="findings")
    assert p3 == [10, 11]
    assert c3 is None

    with pytest.raises(ValueError, match="different query scope"):
        paginate_sequence(rows, cursor=c1, limit=5, scope="other")


@pytest.mark.integration
@pytest.mark.anyio
async def test_router_annotations_lanes_progress_and_zero_stdout(
    capsys: pytest.CaptureFixture[str],
    tmp_path: pathlib.Path,
) -> None:
    log_buf = io.StringIO()
    log_file = tmp_path / "logs" / "daemon.jsonl"
    bridge = FakeBridgeServer()
    bridge.lease_manager.register_peer(
        "eda-tab-1",
        document_uuid="doc-pcb-1",
        document_type="pcb",
        is_ready=True,
    )
    telemetry = FakeTelemetryTracker()
    runtime = McpRuntimeContext(
        profile=STANDARD_PROFILE,
        enable_unsafe=False,
        bridge_server=bridge,
        telemetry_tracker=telemetry,
        log_stream=log_buf,
        log_file_path=log_file,
    )
    app = McpAppBuilder().include_routers(_build_sample_routers()).build(runtime)

    # Verify Streamable HTTP ASGI factory builds cleanly on the server instance.
    starlette_app = app.streamable_http_app()
    assert starlette_app is not None

    progress_updates: list[tuple[float, float | None, str | None]] = []

    async def _on_progress(progress: float, total: float | None, message: str | None) -> None:
        progress_updates.append((progress, total, message))

    event_loop_tid = threading.get_ident()

    async with open_test_session(app) as session:
        tools_res = await session.list_tools()
        by_name = {t.name: t for t in tools_res.tools}

        assert "eprjphys_board_validate" in by_name
        assert "eprjphys_vcs_commit" in by_name
        assert "eprjphys_unsafe_invoke" not in by_name  # hidden when enable_unsafe=False

        sanity_tool = by_name["eprjphys_board_validate"]
        assert sanity_tool.annotations is not None
        assert sanity_tool.annotations.read_only_hint is True
        assert sanity_tool.annotations.destructive_hint is False
        assert sanity_tool.output_schema is not None

        write_tool = by_name["eprjphys_vcs_commit"]
        assert write_tool.annotations is not None
        assert write_tool.annotations.read_only_hint is False

        call_res = await session.call_tool(
            "eprjphys_board_validate",
            {
                "rail": "VCC_CORE",
                "item_count": 2,
                "target_client_id": "eda-tab-1",
                "target_document_uuid": "doc-pcb-1",
            },
            progress_callback=_on_progress,
        )
        assert call_res.is_error is False
        sc = call_res.structured_content
        assert isinstance(sc, dict)
        assert sc["rail"] == "VCC_CORE"
        assert sc["bridge_attached"] is True
        assert sc["routed_client_id"] == "eda-tab-1"
        assert sc["routed_doc_uuid"] == "doc-pcb-1"
        assert sc["worker_thread"] != event_loop_tid
        assert str(sc["correlation_id"]).startswith("corr_")
        assert len(progress_updates) >= 1

        write_res = await session.call_tool(
            "eprjphys_vcs_commit",
            {"commit_message": "route usb diff pair"},
        )
        assert write_res.is_error is False
        assert write_res.structured_content == {
            "ok": True,
            "committed": "route usb diff pair",
            "client_id": "eda-tab-1",
            "document_uuid": "doc-pcb-1",
        }

    # Verify scheduler dispatched exact normal and write lanes.
    lanes_seen = {entry["label"]: entry["lane"] for entry in bridge.scheduler.recent}
    assert lanes_seen["eprjphys_board_validate"] == "normal"
    assert lanes_seen["eprjphys_vcs_commit"] == "write"

    # Verify RED metrics & TelemetryTracker hook.
    metrics = runtime.metrics.snapshot()
    assert metrics["total_calls"] == 2
    assert metrics["total_errors"] == 0
    assert metrics["tools"]["eprjphys_board_validate"]["calls_total"] == 1
    assert len(telemetry.events) == 2
    assert telemetry.events[0]["surface"] == "mcp"

    # Verify structured JSONL logs went to stderr/file and ZERO bytes leaked to stdout!
    captured = capsys.readouterr()
    assert captured.out == ""
    log_lines = [json.loads(line) for line in log_buf.getvalue().splitlines() if line.strip()]
    assert len(log_lines) == 2
    assert {entry["tool"] for entry in log_lines} == {
        "eprjphys_board_validate",
        "eprjphys_vcs_commit",
    }
    assert log_file.is_file()
    assert len(log_file.read_text(encoding="utf-8").splitlines()) == 2


@pytest.mark.integration
@pytest.mark.anyio
async def test_artifact_spill_over_24kb_and_mcp_resources_read() -> None:
    log_buf = io.StringIO()
    bridge = FakeBridgeServer()
    bridge.lease_manager.register_peer("eda-main", document_uuid="doc-42", is_ready=True)
    runtime = McpRuntimeContext(
        bridge_server=bridge,
        log_stream=log_buf,
    )

    sample_board = BoardGeometry(
        name="demo_buck",
        stackup=[
            StackupLayer(name="F.Cu", index=0, kind="copper", thickness_m=35e-6),
            StackupLayer(name="B.Cu", index=1, kind="copper", thickness_m=35e-6),
        ],
        pads=[
            Pad(
                refdes="U1",
                pin="1",
                net="VDD_3V3",
                layer="F.Cu",
                x_mm=10.0,
                y_mm=12.0,
                width_mm=1.2,
                height_mm=0.8,
            )
        ],
        vias=[
            Via(
                net="VDD_3V3",
                x_mm=11.0,
                y_mm=12.0,
                drill_mm=0.3,
                pad_mm=0.6,
                start_layer="F.Cu",
                end_layer="B.Cu",
            )
        ],
        traces=[
            TraceSegment(
                net="VDD_3V3",
                layer="F.Cu",
                start_mm=(10.0, 12.0),
                end_mm=(11.0, 12.0),
                width_mm=0.4,
            )
        ],
    )
    app = McpAppBuilder().include_routers(_build_sample_routers()).build(runtime)

    async with open_test_session(app) as session:
        # 600 items * ~70 chars > 40 KB -> triggers >24 KB payload budget spill!
        res = await session.call_tool(
            "eprjphys_board_validate",
            {"rail": "VDD_3V3", "item_count": 600},
        )
        assert res.is_error is False
        session_id = json.loads(log_buf.getvalue().splitlines()[-1])["session_id"]
        with session_scope(session_id):
            cache_board_geometry_resources(runtime.artifacts, "c_demo01", sample_board)
        text_block = res.content[0]
        assert isinstance(text_block, types.TextContent)
        assert len(text_block.text) < 24_000

        spilled = res.structured_content
        assert isinstance(spilled, dict)
        assert spilled["truncated"] is True
        artifact_id = spilled["artifact_id"]
        uri = spilled["resource_uri"]
        assert uri == f"eprjphys://artifacts/{artifact_id}"
        assert spilled["artifact_uri"] == uri
        assert spilled["full_char_count"] > 24_000

        # Verify resources/list and resources/templates/list.
        listed_res = await session.list_resources()
        listed_uris = {str(r.uri) for r in listed_res.resources}
        assert SYSTEM_STATUS_URI in listed_uris
        assert PEERS_ONLINE_URI in listed_uris
        assert uri in listed_uris
        assert "eprjphys://boards/c_demo01/summary" in listed_uris

        templates_res = await session.list_resource_templates()
        template_uris = {t.uri_template for t in templates_res.resource_templates}
        assert template_uris == {
            BOARD_SUMMARY_TEMPLATE,
            BOARD_NET_TEMPLATE,
            ARTIFACT_TEMPLATE,
            ARTIFACT_CHUNK_TEMPLATE,
            ARTIFACT_SLICE_TEMPLATE,
            TOOL_INPUT_TEMPLATE,
        }

        # Read full spilled artifact via resources/read.
        full_read = await session.read_resource(uri)
        full_doc = json.loads(full_read.contents[0].text)  # type: ignore[union-attr]
        assert len(full_doc["items"]) == 600
        assert full_doc["items"][42]["label"] == "VDD_3V3_seg_0042"

        # Read JSON-pointer slice of spilled artifact via resources/read.
        slice_read = await session.read_resource(f"{uri}/slice/items/42/label")
        slice_doc = json.loads(slice_read.contents[0].text)  # type: ignore[union-attr]
        assert slice_doc["value"] == "VDD_3V3_seg_0042"

        # Read system/status, peers/online, board summary, and board net geometry.
        status_read = await session.read_resource(SYSTEM_STATUS_URI)
        status_doc = json.loads(status_read.contents[0].text)  # type: ignore[union-attr]
        assert status_doc["ok"] is True
        assert status_doc["abi_fingerprint"].startswith("abi1-")
        assert status_doc["online_peer_count"] == 1

        peers_read = await session.read_resource(PEERS_ONLINE_URI)
        peers_doc = json.loads(peers_read.contents[0].text)  # type: ignore[union-attr]
        assert peers_doc["online"] is True
        assert peers_doc["active_client_id"] == "eda-main"

        board_read = await session.read_resource("eprjphys://boards/c_demo01/summary")
        board_doc = json.loads(board_read.contents[0].text)  # type: ignore[union-attr]
        assert board_doc["name"] == "demo_buck"
        assert board_doc["counts"]["pads"] == 1

        net_read = await session.read_resource("eprjphys://boards/c_demo01/nets/VDD_3V3")
        net_doc = json.loads(net_read.contents[0].text)  # type: ignore[union-attr]
        assert net_doc["net_name"] == "VDD_3V3"
        assert net_doc["counts"]["vias"] == 1
        assert len(net_doc["traces"]) == 1

        with pytest.raises(MCPError):
            await session.read_resource("eprjphys://artifacts/a_does_not_exist")


@pytest.mark.integration
@pytest.mark.anyio
async def test_error_boundary_maps_domain_and_routing_errors_to_is_error() -> None:
    log_buf = io.StringIO()
    bridge = FakeBridgeServer()
    # Register TWO online EDA tabs so omitting target_client_id triggers LeaseRoutingError!
    bridge.lease_manager.register_peer("tab-a", document_uuid="doc-a", is_ready=True)
    bridge.lease_manager.register_peer("tab-b", document_uuid="doc-b", is_ready=True)

    runtime = McpRuntimeContext(bridge_server=bridge, log_stream=log_buf)
    app = McpAppBuilder().include_routers(_build_sample_routers()).build(runtime)

    async with open_test_session(app) as session:
        cases = [
            ("bridge_validation", "NEGATIVE_CURRENT"),
            ("design_plan", "PLAN_CYCLE"),
            ("value_error", "INVALID_VALUE"),
            ("file_not_found", "FILE_NOT_FOUND"),
            ("slow_timeout", "TOOL_TIMEOUT"),
        ]
        for trigger, expected_code in cases:
            res = await session.call_tool("eprjphys_power_solve", {"kind": trigger})
            assert res.is_error is True, f"Expected isError=True for {trigger}"
            err = res.structured_content
            assert isinstance(err, dict)
            assert err["ok"] is False
            assert err["error_code"] == expected_code
            assert isinstance(err["recovery_hints"], list) and len(err["recovery_hints"]) >= 1

        # Pydantic validation failure (unknown extra argument) -> INVALID_ARGUMENT.
        bad_arg_res = await session.call_tool(
            "eprjphys_power_solve",
            {"kind": "ok", "unexpected_extra": 123},
        )
        assert bad_arg_res.is_error is True
        assert bad_arg_res.structured_content["error_code"] == "INVALID_ARGUMENT"  # type: ignore[index]

        # Multi-tab live EDA ambiguity -> TARGET_CLIENT_REQUIRED.
        ambig_res = await session.call_tool(
            "eprjphys_vcs_commit",
            {"commit_message": "ambiguous write"},
        )
        assert ambig_res.is_error is True
        assert ambig_res.structured_content["error_code"] == "TARGET_CLIENT_REQUIRED"  # type: ignore[index]


@pytest.mark.integration
@pytest.mark.anyio
async def test_pcb_probes_profile_and_enable_unsafe_gate() -> None:
    log_buf = io.StringIO()
    probes_runtime = McpRuntimeContext(
        profile=PCB_PROBES_PROFILE,
        enable_unsafe=False,
        dynamic_toolsets=True,
        log_stream=log_buf,
    )
    probes_app = McpAppBuilder().include_routers(_build_sample_routers()).build(probes_runtime)

    async with open_test_session(probes_app) as session:
        listed = await session.list_tools()
        names = {t.name for t in listed.tools}
        assert names == {
            "eprjphys_board_inspect",
            "eprjphys_board_pinout",
            "eprjphys_power_resistance",
        }
        blocked = await session.call_tool("eprjphys_power_solve", {"kind": "ok"})
        assert blocked.is_error is True
        assert blocked.structured_content["error_code"] == "TOOL_DISABLED_IN_PROFILE"  # type: ignore[index]
        assert blocked.structured_content["retry_safe"] is False  # type: ignore[index]

        restricted = await session.call_tool("eprjphys_board_pinout", {"out_path": "out.json"})
        assert restricted.is_error is True
        assert restricted.structured_content["error_code"] == "PROFILE_RESTRICTED"  # type: ignore[index]
        assert restricted.structured_content["retry_safe"] is False  # type: ignore[index]

        # Resource reading still works under --profile pcb-probes.
        status_read = await session.read_resource(SYSTEM_STATUS_URI)
        status_doc = json.loads(status_read.contents[0].text)  # type: ignore[union-attr]
        assert status_doc["profile"] == PCB_PROBES_PROFILE
        assert status_doc["dynamic_toolsets"] is False

    # Verify --enable-unsafe unlocks unsafe toolset on standard profile.
    unsafe_runtime = McpRuntimeContext(
        profile=STANDARD_PROFILE,
        enable_unsafe=True,
        log_stream=log_buf,
    )
    unsafe_app = McpAppBuilder().include_routers(_build_sample_routers()).build(unsafe_runtime)
    async with open_test_session(unsafe_app) as session:
        listed = await session.list_tools()
        by_name = {t.name: t for t in listed.tools}
        assert "eprjphys_unsafe_invoke" in by_name
        assert by_name["eprjphys_unsafe_invoke"].annotations.destructive_hint is True  # type: ignore[union-attr]
        ok_res = await session.call_tool("eprjphys_unsafe_invoke", {"rail": "RAW_PING"})
        assert ok_res.is_error is False


@pytest.mark.integration
@pytest.mark.anyio
async def test_fixed_catalog_never_grows_across_sessions() -> None:
    runtime = McpRuntimeContext(dynamic_toolsets=True, log_stream=io.StringIO())
    app = McpAppBuilder().include_routers(_build_sample_routers()).build(runtime)
    notifications = []
    async with (
        open_test_session(app, notifications=notifications) as a,
        open_test_session(app) as b,
    ):
        initial = (await a.list_tools()).tools
        assert initial == (await b.list_tools()).tools
        listing = await a.call_tool(KIT_TOOLS_NAME, {})
        assert listing.structured_content["visible_tool_count"] == len(initial)
        assert "unsafe" not in {x["toolset"] for x in listing.structured_content["toolsets"]}
        for action in ("enable", "disable", "reset"):
            old = await a.call_tool(KIT_TOOLS_NAME, {"action": action, "toolsets": ["power"]})
            assert old.is_error and old.structured_content["error_code"] == "INVALID_ARGUMENT"
        for session in (a, b):
            direct = await session.call_tool("eprjphys_power_solve", {"kind": "ok"})
            assert direct.structured_content["error_code"] == "TOOL_NOT_LISTED"
            assert direct.structured_content["retry_safe"] is False
            result = await session.call_tool(
                "eprjphys_kit_read", {"name": "eprjphys_power_solve", "arguments": {"kind": "ok"}}
            )
            assert not result.is_error
            assert initial == (await session.list_tools()).tools
        assert not notifications


@pytest.mark.integration
@pytest.mark.anyio
async def test_cached_discovery_dispatch_preserves_permissions_and_target_scheduler() -> None:
    bridge = FakeBridgeServer()
    bridge.lease_manager.register_peer(
        "eda-tab-1", document_uuid="doc-pcb-1", document_type="pcb", is_ready=True
    )
    runtime = McpRuntimeContext(
        dynamic_toolsets=True, bridge_server=bridge, log_stream=io.StringIO()
    )
    app = McpAppBuilder().include_routers(_build_sample_routers()).build(runtime)
    notifications = []
    read, write = "eprjphys_kit_read", "eprjphys_kit_write"
    target = "eprjphys_vcs_commit"
    commit = {"name": target, "arguments": {"commit_message": "routing"}}
    async with open_test_session(app, notifications=notifications) as session:
        initial = {tool.name: tool for tool in (await session.list_tools()).tools}
        assert initial[read].annotations.read_only_hint
        assert not initial[write].annotations.read_only_hint
        assert initial[write].annotations.destructive_hint
        assert initial[write].input_schema["properties"]["name"]["enum"] == [target]
        assert initial[read].input_schema["properties"]["arguments"]["type"] == ["object", "null"]
        assert initial[write].input_schema["properties"]["arguments"]["type"] == ["object", "null"]
        assert target not in initial[read].input_schema["properties"]["name"]["enum"]
        assert target not in initial
        schema = await session.read_resource(f"eprjphys://schemas/{read}/input")
        assert json.loads(schema.contents[0].text) == initial[read].input_schema

        # Omitted or null arguments inspects even a write target; no handler runs.
        for via, args, target_name in (
            (write, {"name": target}, target),
            (write, {**commit, "arguments": None}, target),
            (read, {"name": "eprjphys_power_solve", "arguments": None}, "eprjphys_power_solve"),
        ):
            inspected = await session.call_tool(via, args)
            assert not inspected.is_error
            assert (
                inspected.structured_content["input_schema"]
                == app.catalog.get(target_name).input_schema
            )
        assert not bridge.scheduler.recent
        for via, args, code in (
            (read, commit, "INVALID_DISPATCH_TARGET"),
            (write, {"name": "eprjphys_power_solve"}, "INVALID_DISPATCH_TARGET"),
            (write, {"name": KIT_TOOLS_NAME}, "INVALID_DISPATCH_TARGET"),
            (write, {"name": "eprjphys_unsafe_invoke"}, "UNSAFE_TOOLSET_DISABLED"),
            (read, {"name": read}, "UNKNOWN_TOOL"),
            (write, {"name": "vcs commit"}, "UNKNOWN_TOOL"),
            (write, {**commit, "arguments": []}, "INVALID_ARGUMENT"),
            (write, {**commit, "extra": True}, "INVALID_ARGUMENT"),
        ):
            rejected = await session.call_tool(via, args)
            assert rejected.is_error
            assert rejected.structured_content["error_code"] == code
            assert rejected.structured_content["retry_safe"] is False
        assert not bridge.scheduler.recent
        bad = await session.call_tool(write, {"name": target, "arguments": {}})
        assert bad.is_error and bad.structured_content["error_code"] == "INVALID_ARGUMENT"
        done = await session.call_tool(write, commit)
        assert not done.is_error and done.structured_content["committed"] == "routing"
        assert done.structured_content["client_id"] == "eda-tab-1"
        assert [(r["label"], r["lane"]) for r in bridge.scheduler.recent] == [(target, "write")]
        assert {tool.name: tool for tool in (await session.list_tools()).tools} == initial
        assert not notifications


@pytest.mark.integration
@pytest.mark.anyio
async def test_static_toolset_catalog_rejects_session_mutations() -> None:
    from eprjphys.mcp.routers.kit import router

    runtime = McpRuntimeContext(log_stream=io.StringIO())
    app = McpAppBuilder().include_router(router).build(runtime)
    async with open_test_session(app) as session:
        listed = await session.call_tool(KIT_TOOLS_NAME, {})
        assert listed.structured_content is not None
        assert listed.structured_content["action"] == "list"
        assert {entry["toolset"] for entry in listed.structured_content["toolsets"]} == {
            "core",
            "kit",
        }
        assert listed.structured_content["visible_tool_count"] == len(router.tools)
        rejected = await session.call_tool(
            "eprjphys_kit_read", {"name": "eprjphys_kit_benchmark", "arguments": {}}
        )
        assert rejected.is_error and rejected.structured_content["error_code"] == "UNKNOWN_TOOL"
        attempt = await session.call_tool(
            KIT_TOOLS_NAME, {"action": "disable", "toolsets": ["kit"]}
        )
        assert attempt.is_error
        assert attempt.structured_content is not None
        assert attempt.structured_content["error_code"] == "INVALID_ARGUMENT"


@pytest.mark.integration
@pytest.mark.anyio
@pytest.mark.parametrize("compact", [True, False])
async def test_macro_steps_resolve_permitted_targets(tmp_path: pathlib.Path, compact) -> None:
    from eprjphys.mcp.routers.macro import router

    runtime = McpRuntimeContext(dynamic_toolsets=compact, log_stream=io.StringIO())
    app = (
        McpAppBuilder()
        .include_routers(_build_sample_routers())
        .include_router(router)
        .build(runtime)
    )
    async with open_test_session(app) as session:
        arguments = {
            "log_path": str(tmp_path / "steps.jsonl"),
            "plan": {
                "plan_id": "test-steps",
                "steps": [
                    {
                        "id": "probe",
                        "tool": "eprjphys_power_resistance",
                        "arguments": {"rail": "VDD"},
                    }
                ],
            },
        }
        if compact:
            launched = await session.call_tool(
                "eprjphys_kit_write", {"name": "eprjphys_plan_run", "arguments": arguments}
            )
        else:
            launched = await session.call_tool("eprjphys_plan_run", arguments)
        assert launched.structured_content["steps"]["probe"]["status"] == "succeeded"


def test_catalog_hash_tracks_live_routing_requirements() -> None:
    from eprjphys.mcp.toolsets import ToolsetCatalog

    def fingerprint(live: bool, offline_fields: tuple[str, ...]) -> str:
        router = DomainRouter(domain="board")
        router.add_tool(
            "probe",
            lambda: {"ok": True},
            description="Probe.",
            request_model=SampleProbeRequest,
            requires_live_eda=live,
            offline_if_present=offline_fields,
        )
        return ToolsetCatalog(router.tools).tool_catalog_hash()

    assert len({fingerprint(False, ()), fingerprint(True, ()), fingerprint(True, ("rail",))}) == 3


@pytest.mark.integration
@pytest.mark.anyio
async def test_kit_tools_query_is_permission_filtered_and_never_enables_tools() -> None:
    from eprjphys.mcp.server import create_mcp_server

    app = create_mcp_server(dynamic_toolsets=True)
    async with open_test_session(app) as session:
        initial = {t.name for t in (await session.list_tools()).tools}
        target = "eprjphys_power_solve"
        tool = app.catalog.get(target)
        assert tool is not None
        assert target not in initial
        result = await session.call_tool(KIT_TOOLS_NAME, {"query": "power solve"})
        assert not result.is_error
        doc = result.structured_content
        assert doc is not None
        assert "toolsets" not in doc and "enabled_toolsets" not in doc
        assert doc["matches"] == [
            {
                "name": target,
                "toolset": "power",
                "visible": False,
                "description": tool.description,
                "input_schema_uri": f"eprjphys://schemas/{target}/input",
                "call_via": "eprjphys_kit_read",
                "input_schema": tool.input_schema,
                "read_only": tool.meta.annotations.read_only_hint,
                "destructive": tool.meta.annotations.destructive_hint,
            }
        ]
        schema = await session.read_resource(doc["matches"][0]["input_schema_uri"])
        assert json.loads(schema.contents[0].text) == tool.input_schema

        denied = await session.call_tool(KIT_TOOLS_NAME, {"query": "unsafe check-eda-api"})
        assert denied.structured_content is not None
        assert all(m["toolset"] != "unsafe" for m in denied.structured_content["matches"])
        multiple = await session.call_tool(KIT_TOOLS_NAME, {"query": "power"})
        choices = multiple.structured_content["matches"]
        assert len(choices) > 1 and all("input_schema" not in m for m in choices)
        assert all(m.get("call_via", m["name"]) in initial for m in choices)
        invalid = await session.call_tool(KIT_TOOLS_NAME, {"action": "reset", "query": "power"})
        assert invalid.is_error
        assert initial == {t.name for t in (await session.list_tools()).tools}


@pytest.mark.integration
@pytest.mark.anyio
async def test_kit_tools_ranked_pagination_synonyms_and_dispatch_adapters() -> None:
    from eprjphys.mcp.server import create_mcp_server

    app = create_mcp_server(dynamic_toolsets=True)
    async with open_test_session(app) as session:
        listed = (await session.list_tools()).tools
        wire_bytes = len(
            json.dumps(
                [t.model_dump(by_alias=True, exclude_none=True) for t in listed],
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        )
        assert wire_bytes < 11_000, f"Dynamic tools/list exceeded 11,000 B budget: {wire_bytes}"

        # 1. Broad domain queries surface primary tools on page 1 with accurate truncation metadata.
        domain_expectations = {
            "power": {"eprjphys_power_solve", "eprjphys_power_thermal_solve", "eprjphys_power_scan"},
            "board": {"eprjphys_board_validate", "eprjphys_board_inspect", "eprjphys_board_diff"},
            "signal": {"eprjphys_signal_impedance", "eprjphys_signal_waveform", "eprjphys_signal_crosstalk"},
            "vcs": {"eprjphys_vcs_status", "eprjphys_vcs_commit", "eprjphys_vcs_diff"},
            "ci": {"eprjphys_ci_run", "eprjphys_ci_status", "eprjphys_ci_findings"},
            "workbench": {"eprjphys_workbench_current", "eprjphys_workbench_peers", "eprjphys_workbench_drc"},
        }
        for domain, expected in domain_expectations.items():
            res = await session.call_tool(KIT_TOOLS_NAME, {"query": domain})
            assert not res.is_error
            doc = res.structured_content
            assert doc is not None
            names = [m["name"] for m in doc["matches"]]
            assert len(names) == 8
            assert expected <= set(names)
            assert doc["total_matches"] > 8
            assert doc["truncated"] is True
            assert doc["next_offset"] == 8
            assert all(m["toolset"] != "unsafe" for m in doc["matches"])

        # 2. Paginating through all pages of "power" yields no duplicates and ends cleanly.
        seen: list[str] = []
        offset = 0
        expected_total: int | None = None
        while True:
            page_res = await session.call_tool(
                KIT_TOOLS_NAME, {"query": "power", "limit": 8, "offset": offset}
            )
            assert not page_res.is_error
            page_doc = page_res.structured_content
            assert page_doc is not None
            if expected_total is None:
                expected_total = page_doc["total_matches"]
            else:
                assert page_doc["total_matches"] == expected_total
            seen.extend(m["name"] for m in page_doc["matches"])
            if not page_doc["truncated"]:
                assert page_doc.get("next_offset") is None
                break
            offset = page_doc["next_offset"]
        assert len(seen) == expected_total
        assert len(set(seen)) == len(seen)

        # 3. Common engineering terms return permitted relevant tools.
        for term in ("hotspot", "fem", "fvm", "skin", "gate", "core"):
            term_res = await session.call_tool(KIT_TOOLS_NAME, {"query": term})
            assert not term_res.is_error
            term_doc = term_res.structured_content
            assert term_doc is not None
            assert term_doc["total_matches"] >= 1
            assert len(term_doc["matches"]) >= 1
            assert all(m["toolset"] != "unsafe" for m in term_doc["matches"])

        # 4. Exact dispatch adapter lookup returns visible adapter instead of intent_read.
        for adapter, expected_ro in (("eprjphys_kit_read", True), ("eprjphys_kit_write", False)):
            ad_res = await session.call_tool(KIT_TOOLS_NAME, {"query": adapter})
            assert not ad_res.is_error
            ad_doc = ad_res.structured_content
            assert ad_doc is not None
            assert ad_doc["total_matches"] == 1
            assert ad_doc["truncated"] is False
            assert ad_doc.get("next_offset") is None
            (match,) = ad_doc["matches"]
            assert match["name"] == adapter
            assert match["toolset"] == "core"
            assert match["visible"] is True
            assert match["read_only"] is expected_ro
            assert "call_via" not in match

        # 5. Bounds validation on limit and offset.
        for bad_args in (
            {"query": "power", "limit": 0},
            {"query": "power", "limit": 26},
            {"query": "power", "offset": -1},
        ):
            bad_res = await session.call_tool(KIT_TOOLS_NAME, bad_args)
            assert bad_res.is_error


@pytest.mark.integration
@pytest.mark.anyio
async def test_large_schema_keeps_the_route_available_without_resources() -> None:
    from eprjphys.mcp.server import create_mcp_server

    app = create_mcp_server(dynamic_toolsets=True)
    app.runtime.max_inline_chars = 2048
    async with open_test_session(app) as session:
        target = "eprjphys_intent_update"
        found = await session.call_tool(KIT_TOOLS_NAME, {"query": target})
        (choice,) = found.structured_content["matches"]
        assert choice["call_via"] == "eprjphys_kit_write" and "input_schema" not in choice
        schema = await session.call_tool(choice["call_via"], {"name": target})
        assert schema.structured_content["truncated"] is True
        page = await session.call_tool(
            "eprjphys_kit_artifact",
            {
                "artifact_id": schema.structured_content["artifact_id"],
                "pointer": "/input_schema/type",
            },
        )
        assert json.loads(page.structured_content["text"]) == "object"


def test_put_board_snapshot_overwrite_summary_and_middleware_protection() -> None:
    from eprjphys.mcp.middleware import _maybe_cache_board_metadata

    store = ArtifactResourceStore()

    # 1. Empty cache entry: overwrite_summary=False populates the summary.
    store.put_board_snapshot(
        "c_empty",
        {"board_ref": "c_empty", "name": "empty_first", "counts": {"pads": 2}},
        overwrite_summary=False,
    )
    assert store.get_board_summary("c_empty") == {
        "board_ref": "c_empty",
        "name": "empty_first",
        "counts": {"pads": 2},
    }

    # 2. Existing empty summary `{}` (e.g. from nets-only snapshot):
    #    overwrite_summary=False populates it.
    store.put_board_snapshot("c_blank", {}, nets={"GND": {"vias": 1}})
    store.put_board_snapshot(
        "c_blank",
        {"board_ref": "c_blank", "name": "filled_blank"},
        overwrite_summary=False,
    )
    blank_summary = store.get_board_summary("c_blank")
    assert blank_summary is not None
    assert blank_summary["name"] == "filled_blank"
    assert blank_summary["cached_nets"] == ["GND"]

    # 3. Placeholder summary created by put_board_net (`{"board_ref": ...}`):
    #    overwrite_summary=False populates it while keeping cached nets.
    store.put_board_net("c_placeholder", "VCC", {"pads": 3})
    store.put_board_snapshot(
        "c_placeholder",
        {"board_ref": "c_placeholder", "name": "from_placeholder", "counts": {"nets": 1}},
        overwrite_summary=False,
    )
    ph_summary = store.get_board_summary("c_placeholder")
    assert ph_summary is not None
    assert ph_summary["name"] == "from_placeholder"
    assert ph_summary["counts"] == {"nets": 1}
    assert ph_summary["cached_nets"] == ["VCC"]

    # 4. Populated summary: overwrite_summary=False preserves existing summary while merging nets.
    canonical = {
        "board_ref": "c_populated",
        "name": "canonical_board",
        "source_eda": "easyeda_pro",
        "counts": {"pads": 10, "vias": 4},
    }
    store.put_board_snapshot("c_populated", canonical, nets={"GND": {"pads": 4}})
    store.put_board_snapshot(
        "c_populated",
        {"board_ref": "c_populated", "name": "lossy_overwrite", "counts": {"hazards": 2}},
        nets={"3V3": {"pads": 2}},
        overwrite_summary=False,
    )
    pop_summary = store.get_board_summary("c_populated")
    assert pop_summary is not None
    assert pop_summary["name"] == "canonical_board"
    assert pop_summary["source_eda"] == "easyeda_pro"
    assert pop_summary["counts"] == {"pads": 10, "vias": 4}
    assert pop_summary["cached_nets"] == ["3V3", "GND"]

    # Empty incoming summary preserves existing populated summary even with overwrite_summary=True.
    store.put_board_snapshot("c_populated", {}, nets={"5V": {"pads": 1}})
    pop_after_empty = store.get_board_summary("c_populated")
    assert pop_after_empty is not None
    assert pop_after_empty["name"] == "canonical_board"
    assert pop_after_empty["cached_nets"] == ["3V3", "5V", "GND"]

    # Default overwrite_summary=True still replaces a populated summary when non-empty.
    refreshed = {**canonical, "name": "reloaded_board"}
    store.put_board_snapshot("c_populated", refreshed)
    assert store.get_board_summary("c_populated")["name"] == "reloaded_board"  # type: ignore[index]

    # 5. Middleware `_maybe_cache_board_metadata` ignores `counts`/`stackup`/`layers` payloads
    #    and never overwrites a populated summary, while still caching explicit `board_summary`
    #    for missing entries and merging `nets_by_name`.
    runtime = McpRuntimeContext(artifacts=store, log_stream=io.StringIO())
    _maybe_cache_board_metadata(
        runtime,
        {
            "board_ref": "c_populated",
            "counts": {"hazards": 7},
            "stackup": [{"name": "F.Cu"}],
            "layers": ["F.Cu", "B.Cu"],
            "nets_by_name": {"USB_DP": {"traces": 2}},
        },
    )
    after_mw = store.get_board_summary("c_populated")
    assert after_mw is not None
    assert after_mw["name"] == "reloaded_board"
    assert after_mw["counts"] == {"pads": 10, "vias": 4}
    assert "USB_DP" in after_mw["cached_nets"]

    # Explicit board_summary does not overwrite populated entry, but populates a missing one.
    _maybe_cache_board_metadata(
        runtime,
        {
            "board_ref": "c_populated",
            "board_summary": {"board_ref": "c_populated", "name": "bridge_summary"},
        },
    )
    assert store.get_board_summary("c_populated")["name"] == "reloaded_board"  # type: ignore[index]

    _maybe_cache_board_metadata(
        runtime,
        {
            "board_ref": "c_new_from_bridge",
            "board_summary": {"board_ref": "c_new_from_bridge", "name": "bridge_only"},
        },
    )
    assert store.get_board_summary("c_new_from_bridge") == {
        "board_ref": "c_new_from_bridge",
        "name": "bridge_only",
    }

    # Payload with only counts/stackup/layers on an uncached board does not create a lossy summary.
    _maybe_cache_board_metadata(
        runtime,
        {"board_ref": "c_lossy_only", "counts": {"hazards": 3}, "layers": ["F.Cu"]},
    )
    assert store.get_board_summary("c_lossy_only") is None