"""Regression coverage for local daemon, tool-handle, board and CLI boundaries."""

import asyncio
import io
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from eprjphys.cli import shared_engine
from eprjphys.mcp.handle_store import HandleStore, HandleStoreError
from eprjphys.server.bridge.handler import BridgeValidationError, _BridgeRequestHandler
from eprjphys.server.broker_lease import BrokerLeaseManager, LeaseRoutingError
from eprjphys.server.progressive_jobs import ProgressiveJobRegistry, StageSpec
from eprjphys.services import board_snapshot, output_paths


def test_panel_snapshot_keeps_document_from_selected_inventory():
    # A tab switch after routing must never silently substitute the second document.
    def rows(doc):
        return [dict(client_id="panel", project_uuid="project", document_uuid=doc, board_token=doc)]

    mailbox = Mock()
    mailbox.peers.side_effect = [rows("original"), rows("new")]
    manager = BrokerLeaseManager()
    manager.register_peer("panel", document_uuid="original")
    cache = Mock()
    cache.latest.side_effect = lambda **selection: selection["document_uuid"]
    runtime = SimpleNamespace(bridge_server=SimpleNamespace(
        panel_mailbox=mailbox, lease_manager=manager, board_cache=cache,
    ))
    assert board_snapshot.bound_live_snapshot(
        runtime, target_client_id="panel", target_document_uuid="original",
    ) == ("panel", "original")


def test_conflict_diagnostics_do_not_mutate_fenced_handle():
    store = HandleStore()
    handle = store.register("board", payload={"selection": {"layers": [1]}})
    with pytest.raises(HandleStoreError) as error:
        store.resolve(handle, expected_fields={"selection": {"layers": [2]}})
    details = error.value.to_dict()["details"]
    details["mismatches"]["selection"]["handle_value"]["layers"].append(3)
    assert store.resolve(handle).payload["selection"] == {"layers": [1]}
    assert error.value.details["mismatches"]["selection"]["handle_value"]["layers"] == [1]


def test_export_copy_failure_leaves_no_visible_partial(tmp_path, monkeypatch):
    dest = tmp_path / "result"
    def broken_copy(source, target):
        target.write(source.read(2))
        target.flush()
        raise OSError("storage full")

    monkeypatch.setattr(output_paths.shutil, "copyfileobj", broken_copy)
    with pytest.raises(OSError, match="storage full"), output_paths.staged_output(dest) as stage:
        stage.write_bytes(b"complete")
    assert list(tmp_path.iterdir()) == []


def test_export_file_created_by_other_writer_is_preserved(tmp_path):
    dest = tmp_path / "result"
    with pytest.raises(FileExistsError), output_paths.staged_output(dest) as stage:
        stage.write_bytes(b"second")
        dest.write_bytes(b"first")
    assert dest.read_bytes() == b"first"
    assert list(tmp_path.iterdir()) == [dest]


def test_lease_stays_fenced_until_every_timed_out_request_is_resolved():
    manager = BrokerLeaseManager()
    manager.register_peer("panel", document_uuid="board")
    first = manager.begin_request("first", allow_concurrent=True)
    second = manager.begin_request("second", allow_concurrent=True)
    assert manager.mark_uncertain(first.request_id)
    assert manager.mark_uncertain(second.request_id)
    late = manager.complete_request("second", client_id="panel", lease_term=second.lease_term)
    assert late.accepted
    assert manager.status()["has_uncertain"]
    with pytest.raises(LeaseRoutingError):
        manager.begin_request("third")
    assert manager.clear_uncertain("panel", request_id="first")
    assert not manager.status()["has_uncertain"]
    assert manager.begin_request("third").client_id == "panel"



def test_uncertain_request_id_is_reserved_even_when_next_request_targets_another_peer():
    manager = BrokerLeaseManager()
    manager.register_peer("first", document_uuid="a")
    manager.register_peer("second", document_uuid="b")
    manager.begin_request("same-id", target_client_id="first", target_document_uuid="a")
    assert manager.mark_uncertain("same-id")
    with pytest.raises(LeaseRoutingError) as error:
        manager.begin_request("same-id", target_client_id="second", target_document_uuid="b")
    assert error.value.code == "DUPLICATE_REQUEST_ID"
    assert not manager.clear_uncertain("second", request_id="same-id")
    assert manager.clear_uncertain("first", request_id="same-id")


def test_disconnect_discards_all_unresolved_requests():
    manager = BrokerLeaseManager()
    manager.register_peer("panel", document_uuid="board")
    first = manager.begin_request("first", allow_concurrent=True)
    manager.begin_request("second", allow_concurrent=True)
    assert manager.mark_uncertain("first")
    assert manager.mark_uncertain("second")
    manager.disconnect_peer("panel")
    late = manager.complete_request("first", client_id="panel", lease_term=first.lease_term)
    assert not late.accepted and late.reason == "UNKNOWN_REQUEST"


def test_job_polled_after_sweep_selection_is_not_cancelled(monkeypatch):
    now = [10.0]
    registry = ProgressiveJobRegistry(clock=lambda: now[0])
    job = registry.create_job("analyze", "vault", [StageSpec("a", "A", 1.0, 5.0)])
    now[0] += 70.0
    cancel = registry._cancel_job

    def poll_then_cancel(candidate, **kwargs):
        registry.poll(job.job_id, "vault")
        return cancel(candidate, **kwargs)

    monkeypatch.setattr(registry, "_cancel_job", poll_then_cancel)
    assert registry.cancel_abandoned() == []
    assert not job.cancel_event.is_set()


def test_cli_releases_possible_lease_after_registration_reply_is_lost(monkeypatch):
    requests = []

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def post(self, url, **kwargs):
            operation = url.rsplit("/", 1)[-1]
            requests.append(operation)
            if operation == "register":
                raise TimeoutError("registration reply lost")

    http = SimpleNamespace(AsyncClient=Client, Timeout=Mock())
    monkeypatch.setattr(shared_engine, "httpx2", http)
    for name in ("ClientSession", "streamable_http_client", "unpack_envelope"):
        monkeypatch.setattr(shared_engine, name, Mock())
    with pytest.raises(TimeoutError, match="registration reply lost"):
        asyncio.run(shared_engine._call_via_daemon_http(
            SimpleNamespace(base_url="http://localhost"), "instance", "read", {},
        ))
    assert requests == ["register", "release"]


def test_incomplete_chunk_trailers_reject_body_and_close_connection():
    handler = object.__new__(_BridgeRequestHandler)
    handler.headers = {"Transfer-Encoding": "chunked"}
    handler.rfile = io.BytesIO(b"2\r\n{}\r\n0\r\n")
    handler.server = SimpleNamespace(max_body_bytes=128)
    handler.close_connection = False
    with pytest.raises(BridgeValidationError):
        handler._read_body()
    assert handler.close_connection


def test_idle_pipe_reader_releases_its_thread_before_writer_closes(monkeypatch):
    import os
    import threading

    import anyio

    from eprjphys.mcp import stdio_tunnel

    read_fd, write_fd = os.pipe()
    reader_ready = threading.Event()
    readers = []
    is_set = threading.Event.is_set

    def observe_idle_check(event):
        # Signal once the reader has tested its stop flag and committed to
        # its first receive iteration, not merely after thread.start().
        value = is_set(event)
        thread = threading.current_thread()
        if not readers and thread.name == "eprjphys-mcp-stdio-stdin":
            readers.append(thread)
            reader_ready.set()
        return value

    monkeypatch.setattr(threading.Event, "is_set", observe_idle_check)
    monkeypatch.setattr(stdio_tunnel, "_stdin_fileno", lambda: read_fd)

    async def check():
        async with stdio_tunnel._cancellable_process_stdin(None):
            assert await anyio.to_thread.run_sync(reader_ready.wait, 3.0)
        # The parent keeps its writer open. Teardown must not depend on another line or EOF.
        await anyio.to_thread.run_sync(readers[0].join, 1.5)
        assert not readers[0].is_alive()

    try:
        anyio.run(check)
    finally:
        os.close(write_fd)
        os.close(read_fd)


def test_pipe_input_preserves_lines_and_flushes_trailing_text_at_eof(monkeypatch):
    import os

    import anyio

    from eprjphys.mcp import stdio_tunnel

    read_fd, write_fd = os.pipe()
    monkeypatch.setattr(stdio_tunnel, "_stdin_fileno", lambda: read_fd)
    os.write(write_fd, "first\r\n末行".encode())
    os.close(write_fd)

    async def check():
        async with stdio_tunnel._cancellable_process_stdin(None) as stream, stream:
            with anyio.fail_after(3):
                assert [line async for line in stream] == ["first\n", "末行"]

    try:
        anyio.run(check)
    finally:
        os.close(read_fd)
