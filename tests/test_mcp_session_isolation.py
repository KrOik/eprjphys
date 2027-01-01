"""Session-scoped isolation tests for shared MCP ArtifactResourceStore and HandleStore."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
from mcp import ClientSession
from mcp.shared.exceptions import MCPError
from mcp.shared.memory import create_client_server_memory_streams
from mcp_types.version import LATEST_MODERN_VERSION
from starlette.requests import Request

from eprjphys.core.intent import PowerIntent
from eprjphys.core.ir import BoardGeometry, Pad, StackupLayer
from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.demo import demo_board_path
from eprjphys.mcp.artifacts import ArtifactNotFoundError, ArtifactResourceStore
from eprjphys.mcp.asgi_host import LoopbackOriginGuardMiddleware
from eprjphys.mcp.constants import CLIENT_BINDING_EXPLICIT_ID_CLAIM
from eprjphys.mcp.context import (
    DEFAULT_SESSION_ID,
    McpRuntimeContext,
    McpSessionState,
    current_session_id,
    session_scope,
)
from eprjphys.mcp.handle_store import HandleStore, HandleStoreError
from eprjphys.mcp.resources import (
    SYSTEM_STATUS_URI,
    _try_populate_from_bridge_board_cache,
    read_eprjphys_resource,
)
from eprjphys.mcp.server import create_mcp_server
from eprjphys.mcp.toolsets import EprjPhysMcpServer
from eprjphys.orchestration.bridge_cache import CachedBoardEntry
from eprjphys.server.http_bridge import create_bridge_server


@asynccontextmanager
async def _open_session(server: EprjPhysMcpServer):
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        c_read, c_write = client_streams
        s_read, s_write = server_streams
        init_opts = server.create_initialization_options()
        async with anyio.create_task_group() as tg:
            tg.start_soon(server.run, s_read, s_write, init_opts, True)
            try:
                async with ClientSession(c_read, c_write, validate_tool_results=True) as session:
                    await session.initialize()
                    yield session
            finally:
                await c_write.aclose()
                await s_write.aclose()


def test_session_scope_default_nesting_and_reset() -> None:
    assert current_session_id() == DEFAULT_SESSION_ID
    with session_scope("sess_a") as bound_a:
        assert bound_a == "sess_a"
        assert current_session_id() == "sess_a"
        with session_scope("sess_b") as bound_b:
            assert bound_b == "sess_b"
            assert current_session_id() == "sess_b"
        assert current_session_id() == "sess_a"
    assert current_session_id() == DEFAULT_SESSION_ID

    with pytest.raises(RuntimeError), session_scope("sess_err"):
        assert current_session_id() == "sess_err"
        raise RuntimeError("boom")
    assert current_session_id() == DEFAULT_SESSION_ID


def test_get_session_state_fail_closed_for_distinct_connections() -> None:
    rt = McpRuntimeContext()
    conn_a = SimpleNamespace(state={}, session_id=None)
    conn_b = SimpleNamespace(state={}, session_id=None)
    ctx_a = SimpleNamespace(session=SimpleNamespace(_connection=conn_a))
    ctx_b = SimpleNamespace(session=SimpleNamespace(_connection=conn_b))

    state_a1 = rt.get_session_state(ctx_a)
    state_a2 = rt.get_session_state(ctx_a)
    state_b = rt.get_session_state(ctx_b)

    assert state_a1 is state_a2
    assert state_a1.session_id != DEFAULT_SESSION_ID
    assert state_b.session_id != DEFAULT_SESSION_ID
    assert state_a1.session_id != state_b.session_id

    # Two opaque contexts without connections or session_ids also never collapse to "default".
    anon_1 = rt.get_session_state(SimpleNamespace())
    anon_2 = rt.get_session_state(SimpleNamespace())
    assert anon_1.session_id != DEFAULT_SESSION_ID
    assert anon_2.session_id != DEFAULT_SESSION_ID
    assert anon_1.session_id != anon_2.session_id


@pytest.mark.parametrize("prefix", ["c", "p"])
def test_handle_store_session_isolation_and_no_existence_disclosure(prefix: str) -> None:
    store = HandleStore()
    with session_scope("sess_a"):
        ref_a = store.register(
            {"board_path": "/tmp/design.epro2"},
            prefix=prefix,
            payload={"label": "A"},
            fingerprint="fp_a",
        )
        assert len(store) == 1
        assert store.stats()["entries"] == 1

    with session_scope("sess_b"):
        assert len(store) == 0
        assert store.stats()["entries"] == 0
        assert not store.invalidate(ref_a)

        # Cross-session resolve/expand always returns HANDLE_NOT_FOUND (never CONFLICT/EXPIRED).
        with pytest.raises(HandleStoreError) as exc:
            store.resolve(ref_a, expected_prefix="other", expected_fingerprint="wrong")
        assert exc.value.code == "HANDLE_NOT_FOUND"

        with pytest.raises(HandleStoreError) as exc:
            store.expand({"handle": ref_a}, expected_prefix=prefix)
        assert exc.value.code == "HANDLE_NOT_FOUND"

        # Registering the same key with a different fingerprint in Session B must not collide.
        ref_b = store.register(
            {"board_path": "/tmp/design.epro2"},
            prefix=prefix,
            payload={"label": "B"},
            fingerprint="fp_b",
        )
        assert ref_b != ref_a
        assert len(store) == 1
        store.clear()
        assert len(store) == 0

    with session_scope("sess_a"):
        # Session B's clear must not affect Session A.
        assert store.resolve(ref_a).payload == {"label": "A"}
        assert store.invalidate(ref_a)
        with pytest.raises(HandleStoreError) as exc:
            store.resolve(ref_a)
        assert exc.value.code == "HANDLE_EXPIRED"

    with session_scope("sess_b"):
        # Even after Session A invalidates ref_a, Session B must get HANDLE_NOT_FOUND, not EXPIRED.
        assert store.stats()["expired_tracked"] == 0
        with pytest.raises(HandleStoreError) as exc:
            store.resolve(ref_a)
        assert exc.value.code == "HANDLE_NOT_FOUND"


def test_artifact_store_session_isolation_and_global_capacity_bounds() -> None:
    store = ArtifactResourceStore(max_entries=2, max_total_bytes=4096, max_boards=2)
    handles = HandleStore(max_entries=2)

    with session_scope("sess_a"):
        rec_a = store.put({"owner": "A"}, artifact_id="a_same")
        store.put_board_snapshot("c_same", {"owner": "A"}, nets={"VCC": {"v": 3.3}})
        h_a = handles.register("board_1")
        assert store.get_payload("a_same") == {"owner": "A"}
        assert store.stats()["hits"] == 1

    with session_scope("sess_b"):
        assert store.list_artifacts() == []
        assert store.list_board_refs() == []
        assert store.get("a_same") is None
        assert store.get_board_summary("c_same") is None
        assert store.get_board_net("c_same", "VCC") is None
        with pytest.raises(ArtifactNotFoundError):
            store.get_chunk("a_same", 0, 10, budget=512)
        assert store.stats()["artifact_count"] == 0
        assert store.stats()["board_count"] == 0
        assert store.stats()["total_bytes"] == 0
        assert store.stats()["hits"] == 0
        assert store.stats()["misses"] == 2  # get() + get_chunk()

        store.put({"owner": "B"}, artifact_id="a_same")
        store.put_board_snapshot("c_same", {"owner": "B"}, nets={"GND": {"v": 0.0}})
        handles.register("board_2")

    # Opening a third session must still respect the global single-store capacity bounds.
    with session_scope("sess_c"):
        store.put({"owner": "C"}, artifact_id="a_c")
        store.put_board_snapshot("c_c", {"owner": "C"})
        handles.register("board_3")

    assert len(store._entries) <= 2
    assert store._total_bytes <= 4096
    assert len(store._boards) <= 2
    assert len(handles._by_handle) <= 2

    # Session A's oldest entry was evicted by global LRU; Session A sees HANDLE_EXPIRED for h_a,
    # while Session B still sees HANDLE_NOT_FOUND for h_a.
    with session_scope("sess_a"):
        assert store.get(rec_a.artifact_id) is None
        with pytest.raises(HandleStoreError) as exc:
            handles.resolve(h_a)
        assert exc.value.code == "HANDLE_EXPIRED"

    with session_scope("sess_b"):
        with pytest.raises(HandleStoreError) as exc:
            handles.resolve(h_a)
        assert exc.value.code == "HANDLE_NOT_FOUND"


def test_bridge_board_cache_fallback_rejects_c_handles() -> None:
    board = BoardGeometry(
        name="secret_board",
        source_eda="test",
        stackup=[StackupLayer(name="F.Cu", index=0, kind="copper", thickness_m=35e-6)],
        pads=[
            Pad(
                refdes="U1",
                pin="1",
                net="VCC",
                layer="F.Cu",
                x_mm=1.0,
                y_mm=2.0,
                width_mm=1.0,
                height_mm=1.0,
            )
        ],
    )
    entries = {"c_0123456789": SimpleNamespace(board=board)}
    fake_bridge = SimpleNamespace(board_cache=SimpleNamespace(get=entries.get))
    runtime = McpRuntimeContext(bridge_server=fake_bridge)

    with session_scope("sess_b"):
        assert not _try_populate_from_bridge_board_cache(runtime, "c_0123456789")
        with pytest.raises(MCPError) as exc:
            read_eprjphys_resource("eprjphys://boards/c_0123456789/summary", runtime=runtime)
        assert exc.value.data["error_code"] == "BOARD_NOT_FOUND"


@pytest.mark.integration
def test_bridge_server_board_cache_fallback_reads_summary_and_net_with_vault_isolation(
    tmp_path: Path,
) -> None:
    board = BoardGeometry(
        name="bridge_cached_board",
        source_eda="test",
        stackup=[StackupLayer(name="F.Cu", index=0, kind="copper", thickness_m=35e-6)],
        pads=[
            Pad(
                refdes="U1",
                pin="1",
                net="VCC",
                layer="F.Cu",
                x_mm=1.0,
                y_mm=2.0,
                width_mm=1.0,
                height_mm=1.0,
            )
        ],
        nets={"VCC": []},
    )
    vault_a = b"a" * 32
    vault_b = b"b" * 32
    board_token = "tok_demo_12345"

    bridge = create_bridge_server("127.0.0.1", 0, cache_dir=tmp_path / "cache", quiet=True)
    try:
        with vault_key_scope(vault_a):
            bridge.board_cache.put(
                CachedBoardEntry(board_token, "bridge_cached_board.epro2", board, PowerIntent())
            )

        # Reading summary on a fresh runtime populates from BridgeServer.board_cache.
        with vault_key_scope(vault_a):
            runtime_summary = McpRuntimeContext(bridge_server=bridge)
            summary_res = read_eprjphys_resource(
                f"eprjphys://boards/{board_token}/summary", runtime=runtime_summary
            )
            summary = json.loads(summary_res.contents[0].text)
            assert summary["board_ref"] == board_token
            assert summary["name"] == "bridge_cached_board"

            net_res = read_eprjphys_resource(
                f"eprjphys://boards/{board_token}/nets/VCC", runtime=runtime_summary
            )
            net_payload = json.loads(net_res.contents[0].text)
            assert net_payload["board_ref"] == board_token
            assert net_payload["net_name"] == "VCC"
            assert net_payload["counts"]["pads"] == 1

            # Reading a net URI first (before summary) also populates via board_cache fallback.
            runtime_net_first = McpRuntimeContext(bridge_server=bridge)
            net_first_res = read_eprjphys_resource(
                f"eprjphys://boards/{board_token}/nets/VCC", runtime=runtime_net_first
            )
            net_first_payload = json.loads(net_first_res.contents[0].text)
            assert net_first_payload["board_ref"] == board_token
            assert net_first_payload["net_name"] == "VCC"
            assert net_first_payload["counts"]["pads"] == 1

        # A mismatched vault_key_scope must suppress VaultAccessDeniedError and return not found.
        with vault_key_scope(vault_b):
            runtime_other_vault = McpRuntimeContext(bridge_server=bridge)
            assert not _try_populate_from_bridge_board_cache(runtime_other_vault, board_token)
            with pytest.raises(MCPError) as summary_exc:
                read_eprjphys_resource(
                    f"eprjphys://boards/{board_token}/summary", runtime=runtime_other_vault
                )
            assert summary_exc.value.data["error_code"] == "BOARD_NOT_FOUND"

            with pytest.raises(MCPError) as net_exc:
                read_eprjphys_resource(
                    f"eprjphys://boards/{board_token}/nets/VCC", runtime=runtime_other_vault
                )
            assert net_exc.value.data["error_code"] == "BOARD_NET_NOT_FOUND"
    finally:
        bridge.server_close()

    # Edge cases: missing bridge_server, missing board_cache, or non-BoardGeometry entry.
    assert not _try_populate_from_bridge_board_cache(McpRuntimeContext(bridge_server=None), board_token)
    assert not _try_populate_from_bridge_board_cache(
        McpRuntimeContext(bridge_server=SimpleNamespace(board_cache=None)), board_token
    )
    bad_cache = SimpleNamespace(get=lambda _tok: SimpleNamespace(board="not-a-board"))
    assert not _try_populate_from_bridge_board_cache(
        McpRuntimeContext(bridge_server=SimpleNamespace(board_cache=bad_cache)), board_token
    )


@pytest.mark.integration
@pytest.mark.anyio
async def test_two_sessions_full_isolation_on_demo_board() -> None:
    """End-to-end two-session isolation on create_mcp_server with eprjphys_demo.epro2."""
    runtime = McpRuntimeContext(max_inline_chars=1200)
    server = create_mcp_server(runtime=runtime, dynamic_toolsets=False)
    demo_path = str(demo_board_path())

    async with _open_session(server) as session_a, _open_session(server) as session_b:
        # Session A validates the demo board and runs eprjphys_ci_dfm to mint bref_a and aid_a.
        val_a = await session_a.call_tool(
            "eprjphys_board_validate",
            {"board_path": demo_path, "include_image": False},
        )
        assert not val_a.is_error and val_a.structured_content
        bref_a = str(val_a.structured_content["board_ref"])
        assert bref_a.startswith("c_")

        dfm_a = await session_a.call_tool(
            "eprjphys_ci_dfm",
            {"board_ref": bref_a, "response_detail": "full"},
        )
        assert not dfm_a.is_error and dfm_a.structured_content
        assert dfm_a.structured_content.get("truncated") is True
        aid_a = str(dfm_a.structured_content["artifact_id"])
        assert aid_a.startswith("a_")

        # Session B lists resources: zero URIs containing bref_a or aid_a.
        listed_b = [str(r.uri) for r in (await session_b.list_resources()).resources]
        assert not any(bref_a in uri or aid_a in uri for uri in listed_b)

        # Session B reads Session A's artifact, chunk, slice, and board summary -> MCPError.
        expected_errors = [
            (f"eprjphys://artifacts/{aid_a}", "ARTIFACT_NOT_FOUND"),
            (f"eprjphys://artifacts/{aid_a}/chunk/0/120", "ARTIFACT_NOT_FOUND"),
            (f"eprjphys://artifacts/{aid_a}/slice/", "ARTIFACT_NOT_FOUND"),
            (f"eprjphys://boards/{bref_a}/summary", "BOARD_NOT_FOUND"),
        ]
        for uri, expected_code in expected_errors:
            with pytest.raises(MCPError) as exc:
                await session_b.read_resource(uri)
            assert exc.value.data["error_code"] == expected_code

        # Session B reads chunks via eprjphys_kit_artifact -> is_error=True, ARTIFACT_NOT_FOUND.
        chunk_b = await session_b.call_tool(
            "eprjphys_kit_artifact",
            {"artifact_id": aid_a, "offset": 0, "limit": 120},
        )
        assert chunk_b.is_error is True
        assert chunk_b.structured_content is not None
        assert chunk_b.structured_content["error_code"] == "ARTIFACT_NOT_FOUND"

        # Session B inspects Session A's board_ref -> ok=False, HANDLE_NOT_FOUND.
        inspect_b = await session_b.call_tool(
            "eprjphys_board_inspect",
            {"board_ref": bref_a, "view": "nets"},
        )
        assert inspect_b.is_error is True
        assert inspect_b.structured_content is not None
        assert inspect_b.structured_content["ok"] is False
        assert inspect_b.structured_content["error_code"] == "HANDLE_NOT_FOUND"

        # Session B system/status reports only Session B's store counts (not Session A's).
        status_b_res = await session_b.read_resource(SYSTEM_STATUS_URI)
        status_b = json.loads(status_b_res.contents[0].text)
        assert status_b["artifact_store"]["artifact_count"] == 0
        assert status_b["artifact_store"]["board_count"] == 0
        assert status_b["artifact_store"]["total_bytes"] == 0
        assert status_b["artifact_store"]["hits"] == 0

        # Session A continues to list and read its own board summary, artifact, chunk, and slice.
        listed_a = {str(r.uri) for r in (await session_a.list_resources()).resources}
        assert f"eprjphys://boards/{bref_a}/summary" in listed_a
        assert f"eprjphys://artifacts/{aid_a}" in listed_a

        summary_a = json.loads(
            (await session_a.read_resource(f"eprjphys://boards/{bref_a}/summary")).contents[0].text
        )
        assert summary_a["board_ref"] == bref_a

        chunk_a = await session_a.call_tool(
            "eprjphys_kit_artifact",
            {"artifact_id": aid_a, "offset": 0, "limit": 120},
        )
        assert not chunk_a.is_error and chunk_a.structured_content
        assert chunk_a.structured_content["artifact_id"] == aid_a
        assert len(chunk_a.structured_content["text"]) > 0

        slice_a = json.loads(
            (await session_a.read_resource(f"eprjphys://artifacts/{aid_a}/slice/")).contents[0].text
        )
        assert isinstance(slice_a, dict)

        status_a_res = await session_a.read_resource(SYSTEM_STATUS_URI)
        status_a = json.loads(status_a_res.contents[0].text)
        assert status_a["artifact_store"]["artifact_count"] >= 1
        assert status_a["artifact_store"]["board_count"] >= 1
        assert status_a["artifact_store"]["hits"] >= 1
        assert status_a["artifact_store"]["misses"] == 0

        # Session B can register its own handle for the same board_path without HANDLE_CONFLICT.
        val_b = await session_b.call_tool(
            "eprjphys_board_validate",
            {"board_path": demo_path, "include_image": False},
        )
        assert not val_b.is_error and val_b.structured_content
        bref_b = str(val_b.structured_content["board_ref"])
        assert bref_b.startswith("c_")
        assert bref_b != bref_a

        # Session B can inspect its own bref_b, while Session A cannot use bref_b.
        own_b = await session_b.call_tool(
            "eprjphys_board_inspect",
            {"board_ref": bref_b, "view": "nets"},
        )
        assert not own_b.is_error and own_b.structured_content
        assert own_b.structured_content["ok"] is True

        cross_a = await session_a.call_tool(
            "eprjphys_board_inspect",
            {"board_ref": bref_b, "view": "nets"},
        )
        assert cross_a.is_error is True
        assert cross_a.structured_content is not None
        assert cross_a.structured_content["error_code"] == "HANDLE_NOT_FOUND"


@pytest.mark.integration
@pytest.mark.anyio
async def test_dynamic_schema_spill_is_session_scoped() -> None:
    """Schema spills in _on_call_tool (arguments=None) must be scoped to the calling session."""
    runtime = McpRuntimeContext(dynamic_toolsets=True, max_inline_chars=512)
    server = create_mcp_server(runtime=runtime, dynamic_toolsets=True)

    async with _open_session(server) as session_a, _open_session(server) as session_b:
        res_a = await session_a.call_tool(
            "eprjphys_kit_read",
            {"name": "eprjphys_ci_dfm"},
        )
        assert not res_a.is_error and res_a.structured_content
        assert res_a.structured_content.get("truncated") is True
        aid_a = str(res_a.structured_content["artifact_id"])

        # Session A can read its spilled schema artifact.
        chunk_a = await session_a.call_tool(
            "eprjphys_kit_artifact",
            {"artifact_id": aid_a, "offset": 0, "limit": 120},
        )
        assert not chunk_a.is_error

        # Session B cannot list or read Session A's spilled schema artifact.
        listed_b = [str(r.uri) for r in (await session_b.list_resources()).resources]
        assert not any(aid_a in uri for uri in listed_b)
        chunk_b = await session_b.call_tool(
            "eprjphys_kit_artifact",
            {"artifact_id": aid_a, "offset": 0, "limit": 120},
        )
        assert chunk_b.is_error is True
        assert chunk_b.structured_content is not None
        assert chunk_b.structured_content["error_code"] == "ARTIFACT_NOT_FOUND"


@pytest.mark.integration
def test_modern_http_session_binding_resolution_and_fail_closed_isolation() -> None:
    """Modern HTTP requests resolve cached session state only with a verified explicit client ID."""
    rt = McpRuntimeContext()

    async def _guard_request(
        *,
        path: str = "/mcp",
        client_id: str | None = None,
        origin: str | None = None,
        peer: tuple[str, int] = ("127.0.0.1", 50000),
    ) -> Request:
        captured: list[dict] = []

        async def _inner(scope, _receive, _send) -> None:
            captured.append(scope)

        headers: list[tuple[bytes, bytes]] = []
        if client_id is not None:
            headers.append((b"x-eprjphys-client-id", client_id.encode("latin-1")))
        if origin is not None:
            headers.append((b"origin", origin.encode("latin-1")))
        scope = {"type": "http", "path": path, "client": peer, "headers": headers}
        await LoopbackOriginGuardMiddleware(_inner)(scope, None, None)
        assert len(captured) == 1
        return Request(captured[0])

    def _modern_ctx(req: Request, *, lifespan_context: object = None) -> SimpleNamespace:
        conn = SimpleNamespace(state={}, session_id=None)
        return SimpleNamespace(
            protocol_version=LATEST_MODERN_VERSION,
            lifespan_context=lifespan_context,
            request=req,
            session=SimpleNamespace(_connection=conn),
        )

    vault_a = b"a" * 32
    vault_b = b"b" * 32

    with vault_key_scope(vault_a):
        req_a1 = anyio.run(lambda: _guard_request(client_id="client-alpha"))
        req_a2 = anyio.run(lambda: _guard_request(client_id="client-alpha"))
        req_other_id = anyio.run(lambda: _guard_request(client_id="client-beta"))
        req_other_path = anyio.run(lambda: _guard_request(path="/mcp/static", client_id="client-alpha"))
        req_other_origin = anyio.run(
            lambda: _guard_request(client_id="client-alpha", origin="http://localhost:3000")
        )
        req_anon_1 = anyio.run(lambda: _guard_request())
        req_anon_2 = anyio.run(lambda: _guard_request())

    with vault_key_scope(vault_b):
        req_other_vault = anyio.run(lambda: _guard_request(client_id="client-alpha"))

    assert req_a1.scope["user"].access_token.claims[CLIENT_BINDING_EXPLICIT_ID_CLAIM] is True
    assert req_anon_1.scope["user"].access_token.claims[CLIENT_BINDING_EXPLICIT_ID_CLAIM] is False

    # Same explicit client binding resolves the exact same cached McpSessionState.
    state_a1 = rt.get_session_state(_modern_ctx(req_a1))
    state_a2 = rt.get_session_state(_modern_ctx(req_a2))
    assert state_a1 is state_a2
    assert state_a1.session_id == req_a1.scope["user"].access_token.client_id

    # Changing client ID, route path, origin, or vault key produces distinct isolated sessions.
    for other_req in (req_other_id, req_other_path, req_other_origin, req_other_vault):
        other_state = rt.get_session_state(_modern_ctx(other_req))
        assert other_state is not state_a1
        assert other_state.session_id != state_a1.session_id

    # Anonymous modern HTTP requests (no X-EprjPhys-Client-Id) fail closed to distinct conn_<hex> IDs.
    anon_1 = rt.get_session_state(_modern_ctx(req_anon_1))
    anon_2 = rt.get_session_state(_modern_ctx(req_anon_2))
    assert anon_1.session_id.startswith("conn_")
    assert anon_2.session_id.startswith("conn_")
    assert anon_1.session_id != anon_2.session_id
    assert anon_1.session_id != state_a1.session_id

    # A Starlette Request without scope["user"] also fails closed without raising AssertionError.
    raw_req = Request({"type": "http", "path": "/mcp", "headers": []})
    raw_state = rt.get_session_state(_modern_ctx(raw_req))
    assert raw_state.session_id.startswith("conn_")

    # Standalone stdio lifespan_context keeps precedence over HTTP request bindings.
    stdio_state = McpSessionState("stdio_stream_1")
    assert rt.get_session_state(_modern_ctx(req_a1, lifespan_context=stdio_state)) is stdio_state

    # Legacy 2025-* stateful HTTP sessions keep connection.session_id precedence.
    legacy_conn = SimpleNamespace(state={}, session_id="legacy-http-session")
    legacy_ctx = SimpleNamespace(
        protocol_version="2025-11-25",
        lifespan_context=None,
        request=req_a1,
        session=SimpleNamespace(_connection=legacy_conn),
    )
    legacy_state = rt.get_session_state(legacy_ctx)
    assert legacy_state.session_id == "legacy-http-session"
    assert legacy_state is not state_a1

