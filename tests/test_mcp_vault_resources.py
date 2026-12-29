"""A shared MCP runtime keeps board, patch and artifact lookups vault-local."""

import threading

import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError

from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.demo import demo_board_path
from eprjphys.mcp.artifacts import ArtifactResourceStore
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.handle_store import HandleStore, HandleStoreError
from eprjphys.mcp.resources import list_static_and_cached_resources, read_eprjphys_resource
from eprjphys.server.http_bridge import BridgeServer

A, B = b"a" * 32, b"b" * 32


@pytest.mark.parametrize("prefix", ["c", "p"])
def test_handle_dedup_and_invalidation_are_vault_local(prefix):
    store = HandleStore()
    with vault_key_scope(A):
        ref = store.register(
            "same-key", prefix=prefix, payload={"label": "first"}, fingerprint="first"
        )
    with vault_key_scope(B):
        assert len(store) == store.stats()["entries"] == 0
        assert not store.invalidate(ref)
        with pytest.raises(HandleStoreError) as exc:
            store.expand({"handle": ref}, expected_prefix=prefix)
        assert exc.value.code == "HANDLE_NOT_FOUND"
        other = store.register(
            "same-key", prefix=prefix, payload={"label": "second"}, fingerprint="second"
        )
        assert other != ref
        store.clear()
    with vault_key_scope(A):
        assert store.register("same-key", prefix=prefix) == ref
        assert store.resolve(ref).payload == {"label": "first"}
        assert store.invalidate(ref)
    with vault_key_scope(B):
        assert store.stats()["expired_tracked"] == 0
        with pytest.raises(HandleStoreError) as exc:
            store.resolve(ref)
        assert exc.value.code == "HANDLE_NOT_FOUND"


def test_shared_runtime_artifacts_and_board_snapshot_isolation():
    rt = McpRuntimeContext()
    data = rt.artifacts
    with vault_key_scope(A):
        a = data.put({"label": "first"}, artifact_id="a_shared")
        data.put_board_snapshot("c_shared", {"label": "first"}, nets={"VCC": {"private": 1}})
    with vault_key_scope(B):
        assert (
            data.stats()["artifact_count"]
            == data.stats()["board_count"]
            == data.stats()["total_bytes"]
            == 0
        )
        assert not data.list_artifacts() and not data.list_board_refs()
        assert not any("shared" in str(r.uri) for r in list_static_and_cached_resources(rt))
        for uri in (
            a.resource_uri,
            a.resource_uri + "/slice/label",
            "eprjphys://boards/c_shared/summary",
            "eprjphys://boards/c_shared/nets/VCC",
        ):
            with pytest.raises(MCPError):
                read_eprjphys_resource(uri, runtime=rt)
        data.put({"label": "second"}, artifact_id="a_shared")
        data.put_board_net("c_shared", "GND", {"public": 1})
        data.put_board_snapshot("c_shared", {"label": "second"})
        assert data.get_board_net("c_shared", "VCC") is None
        assert data.get_payload("a_shared") == {"label": "second"}
    with vault_key_scope(A):
        assert data.stats()["misses"] == 0
        assert data.get_board_summary("c_shared")["cached_nets"] == ["VCC"]
        assert data.get_board_net("c_shared", "GND") is None
        assert data.get_slice("a_shared", "/label") == "first"


def test_vault_rotation_does_not_multiply_capacity():
    store = HandleStore(max_entries=1)
    artifacts = ArtifactResourceStore(max_entries=1, max_boards=1)
    with vault_key_scope(A):
        first = store.register("first")
        artifacts.put({"a": 1})
        artifacts.put_board_net("c_first", "VCC", {})
    with vault_key_scope(B):
        store.register("second")
        artifacts.put({"b": 2})
        artifacts.put_board_net("c_second", "VCC", {})
        assert artifacts.stats()["evictions"] == 0
    with vault_key_scope(A):
        assert not artifacts.list_artifacts()
        assert not artifacts.list_board_refs()
        with pytest.raises(HandleStoreError) as exc:
            store.resolve(first)
        assert exc.value.code == "HANDLE_EXPIRED"


@pytest.mark.integration
@pytest.mark.anyio
async def test_bridge_resources_follow_request_vault_across_connections(tmp_path):
    bridge = BridgeServer("127.0.0.1", 0, cache_dir=tmp_path / "cache", quiet=True)
    thread = threading.Thread(
        target=bridge.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        host = bridge.mcp_host
        for app, path in (
            (host.server, host.mcp_path),
            (host.dynamic_server, host.dynamic_path),
            (host.probes_server, host.probes_path),
        ):
            # An artifact stored outside any MCP session ("default") must not leak to HTTP sessions.
            with vault_key_scope(bridge.ephemeral_vault_key):
                unbound_record = app.runtime.artifacts.put({"label": "local"})
            ref_from_first_session = None
            for headers in ({}, {"X-EprjPhys-Vault-Key": B.hex()}, {}):
                async with (
                    httpx2.AsyncClient(headers=headers, trust_env=False) as http,
                    streamable_http_client(
                        f"http://127.0.0.1:{bridge.port}{path}", http_client=http
                    ) as streams,
                    ClientSession(*streams) as session,
                ):
                    if path == host.dynamic_path:
                        await session.discover()
                    else:
                        await session.initialize()
                    if path == host.mcp_path:
                        if ref_from_first_session is None:
                            # Session 1 mints a board_ref and can reuse it within the same session.
                            first = await session.call_tool(
                                "eprjphys_board_validate",
                                {"board_path": str(demo_board_path()), "include_image": False},
                            )
                            assert not first.is_error and first.structured_content
                            ref_from_first_session = first.structured_content["board_ref"]
                            again = await session.call_tool(
                                "eprjphys_board_validate",
                                {"board_ref": ref_from_first_session, "include_image": False},
                            )
                            assert not again.is_error and again.structured_content
                            assert again.structured_content["board_ref"] == ref_from_first_session
                            listed = (await session.list_resources()).resources
                            listed_uris = {str(r.uri) for r in listed}
                            assert (
                                f"eprjphys://boards/{ref_from_first_session}/summary" in listed_uris
                            )
                        else:
                            # Both a different vault and a distinct HTTP session on the same vault
                            # must reject Session 1's handle with HANDLE_NOT_FOUND.
                            foreign = await session.call_tool(
                                "eprjphys_board_validate",
                                {"board_ref": ref_from_first_session, "include_image": False},
                            )
                            assert foreign.is_error and foreign.structured_content
                            assert foreign.structured_content["error_code"] == "HANDLE_NOT_FOUND"
                            listed = (await session.list_resources()).resources
                            listed_uris = {str(r.uri) for r in listed}
                            assert (
                                f"eprjphys://boards/{ref_from_first_session}/summary"
                                not in listed_uris
                            )
                    resources = (await session.list_resources()).resources
                    assert unbound_record.resource_uri not in {str(r.uri) for r in resources}
                    chunk_uri = unbound_record.resource_uri + "/chunk/0/10"
                    for uri in (unbound_record.resource_uri, chunk_uri):
                        with pytest.raises(MCPError):
                            await session.read_resource(uri)
    finally:
        bridge.shutdown()
        bridge.server_close()
        thread.join(timeout=5)
