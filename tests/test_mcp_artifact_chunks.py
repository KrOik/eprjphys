"""MCP artifact paging, budget enforcement and stale reference recovery."""

import json
from pathlib import Path

import pytest
from mcp.shared.exceptions import MCPError

from conftest import McpSyncTestClient
from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.mcp.artifacts import ArtifactNotFoundError, ArtifactResourceStore
from eprjphys.mcp.context import PCB_PROBES_PROFILE, McpRuntimeContext
from eprjphys.mcp.handle_store import HandleStore, HandleStoreError
from eprjphys.mcp.middleware import (
    McpToolError,
    apply_payload_budget_guardrail,
    map_exception_to_error_result,
)
from eprjphys.mcp.resources import read_eprjphys_resource
from eprjphys.orchestration.bridge_common import BridgeValidationError
from eprjphys.server.coordinator import CoordinatorError
from eprjphys.services.intent_service import raise_handle_tool_error

TOOL = "eprjphys_kit_artifact"


@pytest.mark.parametrize("budget", [512, 24000])
def test_resource_chunks_round_trip_unicode_without_full_reads(monkeypatch, budget):
    runtime = McpRuntimeContext(max_inline_chars=budget)
    raw = {
        "ok": True,
        "board_ref": "c_1234567890",
        "board_path": "audit-only",
        "summary": {"x" * 30000: True},
        "data": '铜🧭\n"\\' * 4000,
    }
    result, aid = apply_payload_budget_guardrail(runtime, "eprjphys_workbench_sync", raw)
    info = result.structured_content
    assert len(result.content[0].text) <= budget
    assert info == json.loads(result.content[0].text)
    assert TOOL in info["read_instructions"] and "/chunk/0/" in info["read_instructions"]
    assert info["summary"]["board_ref"] == raw["board_ref"]
    assert aid == info["artifact_id"]
    if budget == 24000:
        assert info["first_chunk_uri"] == info["resource_uri"] + "/chunk/0/4096"
    expected = json.dumps(raw, ensure_ascii=False, separators=(",", ":"))
    assert len(expected) == info["full_char_count"]
    monkeypatch.setattr(runtime.artifacts, "get", lambda *_: pytest.fail("full read"))
    uri = info["resource_uri"] + "/chunk/0/8192"
    offset = 0
    while uri:
        text = read_eprjphys_resource(uri, runtime=runtime).contents[0].text
        assert len(text) <= budget
        page = json.loads(text)
        assert page["offset"] == offset
        assert 0 < len(page["text"]) <= 8192
        end = offset + len(page["text"])
        assert page["text"] == expected[offset:end]
        assert page["next_offset"] == (end if end < len(expected) else None)
        offset = end
        uri = page["next_uri"]
    assert offset == len(expected)
    assert runtime.artifacts.stats()["artifact_count"] == 1


@pytest.mark.integration
def test_real_dynamic_tool_can_resume_at_character_offset():
    client = McpSyncTestClient(dynamic_toolsets=True)
    client.runtime.max_inline_chars = 512
    raw = {"data": '🧭"\\' * 400}
    record = client.runtime.artifacts.put(raw)
    args = {"artifact_id": record.artifact_id}
    first = client.call_tool(TOOL, args)
    assert not first.is_error and len(first.content[0].text) <= 512
    page = first.structured_content
    assert page["limit"] == 4096 and page["next_offset"] == len(page["text"])
    assert "truncated" not in page
    args["offset"] = page["next_offset"]
    second = client.call_tool(TOOL, args)
    assert second.structured_content == client.read_resource_json(page["next_uri"])
    assert (page["text"] + second.structured_content["text"]) == record.serialized_text[
        : second.structured_content["next_offset"]
    ]
    for invalid in ({"limit": 0}, {"limit": 8193}, {"offset": -1}, {"artifact_id": "a_../path"}):
        assert client.call_tool(TOOL, {**args, **invalid}).is_error
    error = client.call_tool(TOOL, {**args, "offset": page["full_char_count"] + 1})
    assert error.is_error and error.structured_content["error_code"] == "INVALID_ARTIFACT_CHUNK"


@pytest.mark.integration
def test_probe_profile_has_working_resource_only():
    client = McpSyncTestClient(profile=PCB_PROBES_PROFILE)
    result, _ = apply_payload_budget_guardrail(client.runtime, "probe", {"data": "a" * 25000})
    info = result.structured_content
    first_uri = info["resource_uri"] + "/chunk/0/4096"
    assert first_uri in info["read_instructions"] and TOOL not in info["read_instructions"]
    assert client.read_resource_json(first_uri)["next_offset"] == 4096


@pytest.mark.integration
def test_tools_only_client_can_select_and_resume_just_one_subtree():
    client = McpSyncTestClient(dynamic_toolsets=True)
    client.runtime.max_inline_chars = 512
    subtree = {"net": "电源", "samples": '💡"\\' * 200}
    record = client.runtime.artifacts.put(
        {"other": "unrelated" * 5000, "findings": [{"rail/1": subtree}, {"id": 2}]}
    )
    args = {"artifact_id": record.artifact_id, "pointer": "/findings/0/rail~11"}
    parts = []
    while True:
        response = client.call_tool(TOOL, args)
        assert not response.is_error and len(response.content[0].text) <= 512
        page = response.structured_content
        assert page["next_uri"] is None
        assert "unrelated" not in page["text"]
        parts.append(page["text"])
        if page["next_offset"] is None:
            break
        assert page["next_offset"] == sum(map(len, parts))
        args["offset"] = page["next_offset"]
    assert len(parts) > 1
    assert json.loads("".join(parts)) == subtree
    assert client.runtime.artifacts.stats()["artifact_count"] == 1
    args.update(offset=0, pointer="/findings/1/id")
    assert client.call_tool(TOOL, args).structured_content["text"] == "2"
    for pointer, code in [
        ("/__proto__", "FORBIDDEN_JSON_POINTER"),
        ("/findings/2", "SLICE_NOT_FOUND"),
        ("/findings/~8", "INVALID_JSON_POINTER"),
    ]:
        args.update(pointer=pointer)
        response = client.call_tool(TOOL, args)
        assert response.is_error and response.structured_content["error_code"] == code


@pytest.mark.parametrize(
    "suffix", ["-1/1", "0/0", "0/9999", "1/2/3", "0/1?x=2", "0/1#x", "0/%2F", "0/.."]
)
def test_invalid_chunk_uri_rejected(suffix):
    rt = McpRuntimeContext()
    uri = rt.artifacts.put({"ok": True}).resource_uri
    with pytest.raises(MCPError):
        read_eprjphys_resource(f"{uri}/chunk/{suffix}", runtime=rt)


def test_chunks_respect_vault_and_expiry():
    now = 0
    store = ArtifactResourceStore(ttl_seconds=10, clock=lambda: now)
    with vault_key_scope(b"a" * 32):
        aid = store.put({"label": "private"}).artifact_id
    with vault_key_scope(b"b" * 32), pytest.raises(ArtifactNotFoundError):
        store.get_chunk(aid, 0, 20, budget=512)
    now = 20
    with vault_key_scope(b"a" * 32), pytest.raises(ArtifactNotFoundError):
        store.get_chunk(aid, 0, 20, budget=512)


@pytest.mark.parametrize(
    "prefix,expected", [("c", "eprjphys_workbench_sync"), ("p", "eprjphys_patch_propose")]
)
def test_expired_reference_does_not_rebind(prefix, expected):
    store = HandleStore()
    ref = store.register("old", prefix=prefix)
    store.invalidate(ref)
    replacement = store.register("new", prefix=prefix)
    with pytest.raises(HandleStoreError) as caught:
        store.resolve(ref)
    error, code, _ = map_exception_to_error_result(
        raise_handle_tool_error(caught.value), tool_name="sample", correlation_id="test"
    )
    assert code == "HANDLE_EXPIRED"
    assert error.structured_content["retry_safe"] is False
    assert expected in error.structured_content["recovery_hints"][0]
    assert replacement not in error.content[0].text


def test_inline_character_boundary_includes_json_envelope():
    runtime = McpRuntimeContext()
    raw = {"data": ""}
    raw["data"] = "板" * (24000 - len(json.dumps(raw, separators=(",", ":"))))
    inline, aid = apply_payload_budget_guardrail(runtime, "probe", raw)
    assert aid is None and len(inline.content[0].text) == 24000
    raw["data"] += "🧭"
    spill, aid = apply_payload_budget_guardrail(runtime, "probe", raw)
    assert aid and spill.structured_content["full_char_count"] == 24001
    last = runtime.artifacts.get_chunk(aid, 23998, 3, budget=512)
    assert last["text"] == '🧭"}'
    assert last["next_offset"] is last["next_uri"] is None


def test_dispatched_route_is_never_suggested_for_replay():
    store = HandleStore()
    ref = store.register("batch", prefix="p")
    store.invalidate(ref, reason="route_dispatched")
    with pytest.raises(HandleStoreError) as caught:
        store.resolve(ref)
    error, code, _ = map_exception_to_error_result(
        caught.value, tool_name="sample", correlation_id="test"
    )
    assert code == "HANDLE_EXPIRED"
    assert not error.structured_content["retry_safe"]
    assert "Do not replay" in error.structured_content["recovery_hints"][0]
    assert "plan_route" not in error.content[0].text


_MAC_USER = "/Use" + "rs/alice"
_WIN_USER = "C:\\Use" + "rs\\alice"


def test_map_exception_redacts_pii_in_mcp_tool_error_hints_and_details():
    class _LeakyObj:
        def __str__(self) -> str:
            return f"token Bearer supersecrettoken123 at {_MAC_USER}/project.eprj3"

    raw_details = {
        "board_path": Path(f"{_MAC_USER}/secret/board.eprj3"),
        "/home/bob/config.json": "contact alice@example.com with Bearer abcdefgh12345678",
        "nested": {
            "items": [
                f"file://{_MAC_USER}/board.epro2",
                {"win": f"{_WIN_USER}\\board.eprj3", "count": 42, "ratio": 0.5, "ok": True},
            ],
            "tuple_vals": ("/tmp/work/out.log", None, False),
            "set_vals": {"/var/log/eprjphys.log"},
            "obj": _LeakyObj(),
        },
        "retry_after_ms": 250,
        "handle": "c_1234567890",
    }
    raw_hints = [
        f"Inspect {_MAC_USER}/secret/board.eprj3 or email ops@example.com",
        "Avoid header Bearer tokensecret999999",
        "Check schema at eprjphys://schemas/sample_tool/input.",
    ]
    exc = McpToolError(
        f"Failed to open {_MAC_USER}/secret/board.eprj3 for alice@example.com",
        error_code="LOAD_FAILED",
        recovery_hints=raw_hints,
        retry_safe=False,
        details=raw_details,
    )

    result, code, status = map_exception_to_error_result(
        exc, tool_name="sample_tool", correlation_id="corr_123"
    )
    assert code == "LOAD_FAILED"
    assert status == "error"

    structured = result.structured_content
    text = result.content[0].text
    assert structured == json.loads(text)

    for leaked in (
        _MAC_USER,
        "/home/bob",
        "/tmp/work",
        "/var/log",
        _WIN_USER,
        "alice@example.com",
        "ops@example.com",
        "abcdefgh12345678",
        "tokensecret999999",
        "supersecrettoken123",
    ):
        assert leaked not in text

    assert structured["correlation_id"] == "corr_123"
    assert structured["retry_safe"] is False
    assert structured["recovery_hints"][2] == "Check schema at eprjphys://schemas/sample_tool/input."
    assert "<redacted_path>" in structured["recovery_hints"][0]
    assert "<redacted_email>" in structured["recovery_hints"][0]
    assert "Bearer <redacted>" in structured["recovery_hints"][1]

    details = structured["details"]
    assert details["board_path"] == "<redacted_path>"
    assert "<redacted_path>" in details
    assert details["<redacted_path>"] == "contact <redacted_email> with Bearer <redacted>"
    assert details["retry_after_ms"] == 250
    assert details["handle"] == "c_1234567890"
    assert details["nested"]["items"][0] == "<redacted_path>"
    assert details["nested"]["items"][1] == {
        "win": "<redacted_path>",
        "count": 42,
        "ratio": 0.5,
        "ok": True,
    }
    assert details["nested"]["tuple_vals"] == ["<redacted_path>", None, False]
    assert details["nested"]["set_vals"] == ["<redacted_path>"]
    assert details["nested"]["obj"] == "token Bearer <redacted> at <redacted_path>"

    # Original exception details and hints must not be mutated in place.
    assert exc.details["board_path"] == Path(f"{_MAC_USER}/secret/board.eprj3")
    assert "/home/bob/config.json" in exc.details
    assert exc.recovery_hints[0] == (
        f"Inspect {_MAC_USER}/secret/board.eprj3 or email ops@example.com"
    )


def test_map_exception_redacts_pii_in_bridge_validation_and_handle_store_errors():
    bridge_exc = BridgeValidationError(
        f"Invalid path {_MAC_USER}/board.eprj3",
        error_code="INVALID_BOARD",
        user_message="User alice@example.com passed /home/alice/board.eprj3",
        hints=["Use Bearer mysecrettoken1234 or check /tmp/debug.log"],
    )
    bridge_res, bridge_code, _ = map_exception_to_error_result(
        bridge_exc, tool_name="sample_tool", correlation_id="corr_b"
    )
    assert bridge_code == "INVALID_BOARD"
    bridge_text = bridge_res.content[0].text
    assert bridge_res.structured_content == json.loads(bridge_text)
    for leaked in (
        _MAC_USER,
        "/home/alice",
        "/tmp/debug.log",
        "alice@example.com",
        "mysecrettoken1234",
    ):
        assert leaked not in bridge_text
    assert bridge_res.structured_content["details"]["user_message"] == (
        "User <redacted_email> passed <redacted_path>"
    )
    assert bridge_res.structured_content["recovery_hints"] == [
        "Use Bearer <redacted> or check <redacted_path>"
    ]

    handle_exc = HandleStoreError(
        "HANDLE_NOT_FOUND",
        f"Unknown handle c_deadbeef00 at {_MAC_USER}/board.eprj3",
        handle="c_deadbeef00",
        details={
            "source_path": Path(f"{_MAC_USER}/board.eprj3"),
            "owner": "owner@example.com",
            "auth": "Bearer secretvalue98765",
        },
    )
    handle_res, handle_code, _ = map_exception_to_error_result(
        handle_exc, tool_name="sample_tool", correlation_id="corr_h"
    )
    assert handle_code == "HANDLE_NOT_FOUND"
    handle_text = handle_res.content[0].text
    assert handle_res.structured_content == json.loads(handle_text)
    for leaked in (_MAC_USER, "owner@example.com", "secretvalue98765"):
        assert leaked not in handle_text
    assert handle_res.structured_content["details"]["handle"] == "c_deadbeef00"
    assert handle_res.structured_content["details"]["source_path"] == "<redacted_path>"
    assert handle_res.structured_content["details"]["owner"] == "<redacted_email>"
    assert handle_res.structured_content["details"]["auth"] == "Bearer <redacted>"


def test_map_exception_redacts_cyclic_and_deep_details_and_preserves_retry_after():
    cyclic: dict[str, object] = {"path": f"{_MAC_USER}/cyclic.eprj3"}
    cyclic["self"] = cyclic

    deep: dict[str, object] = {"leaf": f"{_MAC_USER}/deep.eprj3"}
    for _ in range(12):
        deep = {"next": deep}

    exc = McpToolError(
        "Deep error",
        error_code="DEEP_ERROR",
        details={"cyclic": cyclic, "deep": deep},
    )
    res, code, _ = map_exception_to_error_result(
        exc, tool_name="sample_tool", correlation_id="corr_c"
    )
    assert code == "DEEP_ERROR"
    text = res.content[0].text
    assert _MAC_USER not in text
    assert res.structured_content["details"]["cyclic"]["path"] == "<redacted_path>"
    assert res.structured_content["details"]["cyclic"]["self"] == "<cyclic>"
    assert "<truncated>" in text

    coord_res, coord_code, _ = map_exception_to_error_result(
        CoordinatorError("Busy", error_code="BUSY", retry_after_ms=500, retry_safe=True),
        tool_name="sample_tool",
        correlation_id="corr_r",
    )
    assert coord_code == "BUSY"
    assert coord_res.structured_content["details"] == {"retry_after_ms": 500}
    assert coord_res.structured_content["retry_safe"] is True

