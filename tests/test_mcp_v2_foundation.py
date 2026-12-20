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
    cache_board_geometry_resources(runtime.artifacts, "c_demo01", sample_board)

    app = McpAppBuilder().include_routers(_build_sample_routers()).build(runtime)

    async with open_test_session(app) as session:
        # 600 items * ~70 chars > 40 KB -> triggers >24 KB payload budget spill!
        res = await session.call_tool(
            "eprjphys_board_validate",
            {"rail": "VDD_3V3", "item_count": 600},
        )
        assert res.is_error is False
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


@pytest.mark.anyio
async def test_dynamic_toolsets_per_session_isolation_and_list_changed() -> None:
    log_buf = io.StringIO()
    runtime = McpRuntimeContext(
        profile=STANDARD_PROFILE,
        enable_unsafe=False,
        dynamic_toolsets=True,
        log_stream=log_buf,
    )
    app = McpAppBuilder().include_routers(_build_sample_routers()).build(runtime)

    notifications_a: list[types.ServerNotification] = []
    notifications_b: list[types.ServerNotification] = []

    async with (
        open_test_session(app, notifications=notifications_a) as session_a,
        open_test_session(app, notifications=notifications_b) as session_b,
    ):
        initial_a = {t.name for t in (await session_a.list_tools()).tools}
        assert KIT_TOOLS_NAME in initial_a
        assert "eprjphys_board_validate" in initial_a  # core discovery entry tool
        assert "eprjphys_power_solve" not in initial_a
        assert "eprjphys_vcs_commit" not in initial_a

        # Calling a locked domain tool before enabling its toolset fails gracefully.
        locked_call = await session_a.call_tool("eprjphys_power_solve", {"kind": "ok"})
        assert locked_call.is_error is True
        assert locked_call.structured_content["error_code"] == "TOOLSET_NOT_ENABLED"  # type: ignore[index]

        # Inspect available toolsets.
        list_res = await session_a.call_tool(KIT_TOOLS_NAME, {})
        assert list_res.is_error is False
        listed_toolsets = {
            item["toolset"]: item
            for item in list_res.structured_content["toolsets"]  # type: ignore[index]
        }
        assert "power" in listed_toolsets
        assert listed_toolsets["power"]["enabled"] is False
        assert "unsafe" not in listed_toolsets  # enable_unsafe=False

        # Attempt to unlock 'unsafe' when enable_unsafe=False is rejected cleanly.
        denied_unsafe = await session_a.call_tool(
            KIT_TOOLS_NAME,
            {"action": "enable", "toolsets": ["unsafe"]},
        )
        assert denied_unsafe.is_error is True
        assert denied_unsafe.structured_content["error_code"] == "UNSAFE_TOOLSET_DISABLED"  # type: ignore[index]

        # Unlock 'power' on session A ONLY.
        enable_res = await session_a.call_tool(
            KIT_TOOLS_NAME,
            {"action": "enable", "toolsets": ["power"]},
        )
        assert enable_res.is_error is False
        assert enable_res.structured_content["newly_enabled"] == ["power"]  # type: ignore[index]
        assert enable_res.structured_content["list_changed_notified"] is True  # type: ignore[index]

        # Allow notification task delivery checkpoint.
        await anyio.sleep(0.02)
        methods_a = [n.method for n in notifications_a]
        assert "notifications/tools/list_changed" in methods_a
        assert notifications_b == []

        # Session A now sees power tools and can invoke them.
        after_a = {t.name for t in (await session_a.list_tools()).tools}
        assert "eprjphys_power_solve" in after_a
        assert "eprjphys_power_resistance" in after_a
        ok_power = await session_a.call_tool("eprjphys_power_solve", {"kind": "ok"})
        assert ok_power.is_error is False

        # Session B remains isolated (power toolset still locked!).
        after_b = {t.name for t in (await session_b.list_tools()).tools}
        assert "eprjphys_power_solve" not in after_b

        # Repeating an operation and rejecting a mixed batch must not affect visibility.
        repeated = await session_a.call_tool(
            KIT_TOOLS_NAME, {"action": "enable", "toolsets": ["POWER", "power"]}
        )
        assert repeated.structured_content is not None
        assert repeated.structured_content["list_changed"] is False
        assert repeated.structured_content["list_changed_notified"] is False
        assert repeated.structured_content["visible_tool_count"] == len(after_a)
        invalid = await session_a.call_tool(
            KIT_TOOLS_NAME, {"action": "enable", "toolsets": ["vcs", "missing"]}
        )
        assert invalid.is_error
        assert {t.name for t in (await session_a.list_tools()).tools} == after_a
        disabled = await session_a.call_tool(
            KIT_TOOLS_NAME, {"action": "disable", "toolsets": ["power"]}
        )
        assert disabled.structured_content is not None
        assert disabled.structured_content["list_changed_notified"] is True
        assert {t.name for t in (await session_a.list_tools()).tools} == initial_a
        blocked = await session_a.call_tool("eprjphys_power_solve", {"kind": "ok"})
        assert blocked.is_error
        reset = await session_a.call_tool(KIT_TOOLS_NAME, {"action": "reset"})
        assert reset.structured_content is not None
        assert reset.structured_content["list_changed_notified"] is False
        await anyio.sleep(0.02)
        assert [n.method for n in notifications_a] == ["notifications/tools/list_changed"] * 2
        assert notifications_b == []


@pytest.mark.anyio
async def test_static_toolset_catalog_rejects_session_mutations() -> None:
    from eprjphys.mcp.routers.kit import router

    runtime = McpRuntimeContext(log_stream=io.StringIO())
    app = McpAppBuilder().include_router(router).build(runtime)
    async with open_test_session(app) as session:
        listed = await session.call_tool(KIT_TOOLS_NAME, {})
        assert listed.structured_content is not None
        assert listed.structured_content["action"] == "list"
        assert listed.structured_content["enabled_toolsets"] == ["core", "kit"]
        assert listed.structured_content["visible_tool_count"] == len(router.tools)
        attempt = await session.call_tool(
            KIT_TOOLS_NAME, {"action": "disable", "toolsets": ["kit"]}
        )
        assert attempt.is_error
        assert attempt.structured_content is not None
        assert attempt.structured_content["error_code"] == "DYNAMIC_TOOLSETS_DISABLED"


@pytest.mark.anyio
async def test_macro_steps_follow_calling_session_tool_visibility(tmp_path: pathlib.Path) -> None:
    from eprjphys.mcp.routers.macro import router

    runtime = McpRuntimeContext(dynamic_toolsets=True, log_stream=io.StringIO())
    app = (
        McpAppBuilder()
        .include_routers(_build_sample_routers())
        .include_router(router)
        .build(runtime)
    )
    async with open_test_session(app) as session:
        for toolset in ("plan", "power"):
            enabled = await session.call_tool(
                KIT_TOOLS_NAME, {"action": "enable", "toolsets": [toolset]}
            )
            assert not enabled.is_error
            launched = await session.call_tool(
                "eprjphys_plan_run",
                {
                    "log_path": str(tmp_path / f"{toolset}.jsonl"),
                    "plan": {
                        "plan_id": f"test-{toolset}",
                        "steps": [
                            {
                                "id": "probe",
                                "tool": "eprjphys_power_resistance",
                                "arguments": {"rail": "VDD"},
                            }
                        ],
                    },
                },
            )
            assert launched.structured_content is not None
            step = launched.structured_content["steps"]["probe"]
            if toolset == "plan":
                assert step["error_code"] == "TOOLSET_NOT_ENABLED"
            else:
                assert step["status"] == "succeeded"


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

    assert (
        len({fingerprint(False, ()), fingerprint(True, ()), fingerprint(True, ("rail",))})
        == 3
    )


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
        for visible in (False, True):
            if visible:
                enabled = await session.call_tool(
                    KIT_TOOLS_NAME, {"action": "enable", "toolsets": ["power"]}
                )
                assert not enabled.is_error
            result = await session.call_tool(KIT_TOOLS_NAME, {"query": "power solve"})
            assert not result.is_error
            doc = result.structured_content
            assert doc is not None
            assert "toolsets" not in doc and "enabled_toolsets" not in doc
            assert doc["list_changed"] is False
            assert doc["matches"] == [
                {
                    "name": target,
                    "toolset": "power",
                    "enabled": visible,
                    "visible": visible,
                    "description": tool.description,
                    "input_schema_uri": f"eprjphys://schemas/{target}/input",
                    "read_only": tool.meta.annotations.read_only_hint,
                    "destructive": tool.meta.annotations.destructive_hint,
                }
            ]
            schema = await session.read_resource(doc["matches"][0]["input_schema_uri"])
            assert json.loads(schema.contents[0].text) == tool.input_schema
            if not visible:
                assert {t.name for t in (await session.list_tools()).tools} == initial

        denied = await session.call_tool(KIT_TOOLS_NAME, {"query": "unsafe check-eda-api"})
        assert denied.structured_content is not None
        assert all(m["toolset"] != "unsafe" for m in denied.structured_content["matches"])
        invalid = await session.call_tool(KIT_TOOLS_NAME, {"action": "reset", "query": "power"})
        assert invalid.is_error
        assert target in {t.name for t in (await session.list_tools()).tools}


def test_session_reset_restores_only_permitted_initial_toolsets() -> None:
    from eprjphys.services.kit_service import apply_session_toolset_action

    runtime = McpRuntimeContext(
        dynamic_toolsets=True, initial_dynamic_toolsets=("POWER", "unsafe", "absent")
    )
    app = McpAppBuilder().include_routers(_build_sample_routers()).build(runtime)
    first = pytypes.SimpleNamespace(session_id="first")
    second = pytypes.SimpleNamespace(session_id="second")
    disabled = apply_session_toolset_action(runtime, first, action="disable", toolsets=["power"])
    assert disabled["enabled_toolsets"] == ["core"]
    assert app.catalog.active_toolset_names(runtime, second) == ["core", "power"]
    reset = apply_session_toolset_action(runtime, first, action="reset")
    assert reset["newly_enabled"] == ["power"]
    assert reset["enabled_toolsets"] == ["core", "power"]
    assert reset["visible_tool_count"] == len(app.catalog.visible_tools(runtime, first))
    assert "eprjphys_unsafe_invoke" not in {
        tool.name for tool in app.catalog.visible_tools(runtime, first)
    }
