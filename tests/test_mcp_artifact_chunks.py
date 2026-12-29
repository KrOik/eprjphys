"""MCP artifact paging, budget enforcement and stale reference recovery."""

import json

import pytest
from mcp.shared.exceptions import MCPError

from conftest import McpSyncTestClient
from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.mcp.artifacts import ArtifactNotFoundError, ArtifactResourceStore
from eprjphys.mcp.context import PCB_PROBES_PROFILE, McpRuntimeContext
from eprjphys.mcp.handle_store import HandleStore, HandleStoreError
from eprjphys.mcp.middleware import apply_payload_budget_guardrail, map_exception_to_error_result
from eprjphys.mcp.resources import read_eprjphys_resource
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
