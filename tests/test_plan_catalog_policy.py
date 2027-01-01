"""Catalog policy must survive plan compilation, journaling and recovery."""

import dataclasses
import json
import threading
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from conftest import parse_call_tool_dict
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.design_plan import (
    LOG_BYTE_LIMIT,
    DesignPlanError,
    DesignPlanRunner,
    PlanStepSpec,
)
from eprjphys.mcp.middleware import build_mcp_macro_execution_hooks
from eprjphys.mcp.router_base import DomainRouter, RegisteredTool
from eprjphys.mcp.routers.board import router as board_router
from eprjphys.mcp.schemas.common import EmptyToolRequest, TargetRoutingMixin
from eprjphys.mcp.toolsets import ToolsetCatalog
from eprjphys.server.http_bridge import BridgeServer
from eprjphys.services.macro_service import run_macro_launch, run_macro_recover


@pytest.fixture
def registry():
    calls = []
    router = DomainRouter("board")

    def write(args):
        calls.append("write")
        return {"ok": False, "retry_safe": True, "error_code": "BRIDGE_BUSY"}

    def read(args):
        calls.append("read")
        return {"ok": True}

    def routed(args):
        calls.append(args.target_document_uuid)
        return {"ok": True}

    router.add_tool("write", write, description="Write", read_only=False)
    router.add_tool(
        "read", read, description="Read", request_model=EmptyToolRequest, read_only=True
    )
    router.add_tool(
        "routed", routed, description="Routed", request_model=TargetRoutingMixin, read_only=True
    )
    catalog = ToolsetCatalog()
    catalog.register_router(router)
    return catalog, calls


def test_plan_catalog_injection_and_runtime_scope(tmp_path, registry):
    catalog, calls = registry
    runtime = McpRuntimeContext()
    steps = [{"id": "r", "tool": "eprjphys_board_read"}]
    log = tmp_path / "run.jsonl"
    with pytest.raises(DesignPlanError) as missing:
        run_macro_launch(steps, log_path=log, runtime=runtime)
    assert missing.value.error_code == "PLAN_CATALOG_REQUIRED"
    assert not log.exists()
    with pytest.raises(DesignPlanError) as missing:
        run_macro_recover(log, runtime=runtime)
    assert missing.value.error_code == "PLAN_CATALOG_REQUIRED"
    assert run_macro_launch(steps, log_path=log, runtime=runtime, catalog=catalog)["ok"]
    assert runtime.catalog is catalog
    with pytest.raises(DesignPlanError) as mismatch:
        run_macro_recover(log, runtime=runtime, catalog=ToolsetCatalog())
    assert mismatch.value.error_code == "PLAN_CATALOG_MISMATCH"
    with pytest.raises(DesignPlanError) as completed:
        run_macro_recover(log, runtime=runtime)
    assert completed.value.error_code == "PLAN_ALREADY_COMPLETED"
    assert calls == ["read"]


@pytest.mark.parametrize("flag", ["read_only", "readOnly", "retry_safe", "retrySafe"])
def test_plan_rejects_write_flag_before_first_step(tmp_path, registry, flag):
    catalog, calls = registry
    steps = [
        {"id": "first", "tool": "eprjphys_board_read"},
        {"id": "second", "tool": " eprjphys_board_write ", flag: True},
    ]
    log = tmp_path / "plan.jsonl"
    with pytest.raises(DesignPlanError) as refused:
        run_macro_launch(steps, log_path=log, catalog=catalog)
    assert refused.value.error_code == "STEP_UNSAFE_POLICY"
    assert calls == [] and not log.exists()


def test_plan_rejects_forged_header_with_matching_hash(tmp_path, registry):
    catalog, calls = registry
    step = PlanStepSpec("write", "eprjphys_board_write", {}, read_only=True)
    log = tmp_path / "plan.jsonl"
    DesignPlanRunner().run([step], lambda *_: {"ok": False}, log_path=log)
    with pytest.raises(DesignPlanError) as refused:
        run_macro_recover(log, catalog=catalog)
    assert refused.value.error_code == "STEP_UNSAFE_POLICY"
    assert not calls


@pytest.mark.parametrize("tamper", ["retry", "reset", "blocked", "reference"])
def test_plan_never_replays_invoked_write(tmp_path, registry, tamper):
    catalog, calls = registry
    log = tmp_path / "plan.jsonl"
    run = run_macro_launch(
        [{"id": "w", "tool": "eprjphys_board_write"}],
        log_path=log,
        catalog=catalog,
    )
    assert not run["ok"] and not run["steps"]["w"]["retry_safe"]
    events = [json.loads(line) for line in log.read_text(encoding="utf8").splitlines()]
    if tamper == "reset":
        events.append({"event": "plan_resumed", "reset_steps": ["w"]})
    elif tamper == "blocked":
        events.append({"event": "step_blocked", "step_id": "w"})
    else:
        event = next(e for e in events if e["event"] == "step_finished")
        event["retry_safe"] = True
        if tamper == "reference":
            event["error_code"] = "STEP_REFERENCE_FAILED"
    log.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf8")
    with pytest.raises(DesignPlanError) as refused:
        run_macro_recover(log, catalog=catalog)
    assert refused.value.error_code == "PLAN_RECONCILE_REQUIRED"
    assert calls == ["write"]


def test_plan_routes_only_steps_that_accept_target_and_preserves_it_on_resume(tmp_path, registry):
    catalog, calls = registry
    log = tmp_path / "plan.jsonl"
    steps = [
        {"id": "file", "tool": "eprjphys_board_read"},
        {"id": "panel", "tool": "eprjphys_board_routed"},
    ]
    run = run_macro_launch(steps, target_document_uuid="pcb", log_path=log, catalog=catalog)
    assert run["ok"] and calls == ["read", "pcb"]
    lines = log.read_text(encoding="utf8").splitlines()
    log.write_text("\n".join(lines[:-2]) + "\n", encoding="utf8")
    with pytest.raises(DesignPlanError) as refused:
        run_macro_recover(log, catalog=catalog, target_document_uuid="other")
    assert refused.value.error_code == "PLAN_DOCUMENT_CONFLICT"
    assert run_macro_recover(log, catalog=catalog, target_document_uuid="pcb")["ok"]
    assert calls == ["read", "pcb", "pcb"]


@pytest.mark.parametrize("location", ["plan", "arguments"])
def test_plan_rejects_conflicting_document(tmp_path, registry, location):
    catalog, calls = registry
    args = {}
    plan = {"steps": [{"id": "r", "tool": "eprjphys_board_read", "arguments": args}]}
    target = plan if location == "plan" else args
    target["target_document_uuid"] = "other"
    with pytest.raises(DesignPlanError) as refused:
        run_macro_launch(
            plan, target_document_uuid="pcb", log_path=tmp_path / "run.jsonl", catalog=catalog
        )
    assert refused.value.error_code == "PLAN_DOCUMENT_CONFLICT"
    assert not calls


def test_plan_run_rejects_metadata_dirs_json_suffix_and_existing_files(
    tmp_path, monkeypatch, registry
):
    catalog, calls = registry
    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(tmp_path))
    steps = [{"id": "r", "tool": "eprjphys_board_read"}]

    meta_dir = tmp_path / ".eprjphys"
    meta_dir.mkdir()
    locks_json = meta_dir / "locks.json"
    locks_json.write_text('{"canary":"locks"}\n', encoding="utf-8")
    locks_jsonl = meta_dir / "locks.jsonl"
    locks_jsonl.write_text('{"canary":"locks-jsonl"}\n', encoding="utf-8")
    canary_json = tmp_path / "existing-canary.json"
    canary_json.write_text('{"canary":"json"}\n', encoding="utf-8")
    existing_jsonl = tmp_path / "existing-run.jsonl"
    existing_jsonl.write_text('{"canary":"jsonl"}\n', encoding="utf-8")

    # String paths: .json suffix, .eprjphys metadata dir, and existing .jsonl are all rejected.
    with pytest.raises(ValueError, match="extensions"):
        run_macro_launch(steps, log_path=str(locks_json), catalog=catalog)
    with pytest.raises(ValueError, match=r"\.git|\.eprjphys"):
        run_macro_launch(steps, log_path=str(locks_jsonl), catalog=catalog)
    with pytest.raises(ValueError, match="extensions"):
        run_macro_launch(steps, log_path=str(canary_json), catalog=catalog)
    with pytest.raises(ValueError, match="already exists"):
        run_macro_launch(steps, log_path=str(existing_jsonl), catalog=catalog)

    # Path objects pointing to existing files are also rejected by run_macro_launch and runner.run.
    with pytest.raises(ValueError, match="already exists"):
        run_macro_launch(steps, log_path=existing_jsonl, catalog=catalog)
    with pytest.raises(DesignPlanError) as exists_err:
        DesignPlanRunner().run(
            [PlanStepSpec("r", "eprjphys_board_read", {}, read_only=True)],
            lambda *_: {"ok": True},
            log_path=existing_jsonl,
        )
    assert exists_err.value.error_code == "PLAN_LOG_EXISTS"

    assert locks_json.read_text(encoding="utf-8") == '{"canary":"locks"}\n'
    assert locks_jsonl.read_text(encoding="utf-8") == '{"canary":"locks-jsonl"}\n'
    assert canary_json.read_text(encoding="utf-8") == '{"canary":"json"}\n'
    assert existing_jsonl.read_text(encoding="utf-8") == '{"canary":"jsonl"}\n'
    assert calls == []

    # Fresh .jsonl path still succeeds.
    fresh = tmp_path / "fresh-run.jsonl"
    result = run_macro_launch(steps, log_path=str(fresh), catalog=catalog)
    assert result["ok"] is True
    assert fresh.is_file()
    assert calls == ["read"]


def _write_interrupted_read_journal(log_path: Path, *, tool: str = "eprjphys_board_read") -> int:
    """Create a valid v1 journal interrupted mid-read so resume_run would execute and append."""
    runner = DesignPlanRunner(read_only_tools=frozenset({tool}))
    runner.run([{"id": "r", "tool": tool}], lambda *_: {"ok": True}, log_path=log_path)
    lines = log_path.read_text(encoding="utf-8").splitlines()
    interrupted = [
        ln
        for ln in lines
        if '"event":"step_finished"' not in ln and '"event":"plan_finished"' not in ln
    ]
    log_path.write_text("\n".join(interrupted) + "\n", encoding="utf-8")
    return len(interrupted)


def test_plan_recover_validates_log_path_policy(tmp_path, monkeypatch, registry):
    catalog, calls = registry
    allowed_root = tmp_path / "allowed"
    outside_root = tmp_path / "outside"
    allowed_root.mkdir()
    outside_root.mkdir()

    outside_jsonl = outside_root / "canary.jsonl"
    outside_lines = _write_interrupted_read_journal(outside_jsonl)
    outside_txt = outside_root / "canary.txt"
    outside_txt.write_text("not-json\n", encoding="utf-8")

    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(allowed_root))

    # Traversal segments are rejected before any filesystem existence check.
    for bad_traversal in (
        f"{allowed_root}/../outside/canary.jsonl",
        f"{allowed_root}/../outside/does-not-exist.jsonl",
    ):
        with pytest.raises(ValueError, match="Path traversal"):
            run_macro_recover(bad_traversal, catalog=catalog)

    # Disallowed extensions are rejected before load_run.
    inside_txt = allowed_root / "notes.txt"
    inside_txt.write_text("plain text\n", encoding="utf-8")
    with pytest.raises(ValueError, match="extensions"):
        run_macro_recover(str(inside_txt), catalog=catalog)

    # .git paths are rejected.
    with pytest.raises(ValueError, match=r"\.git"):
        run_macro_recover(str(allowed_root / ".git" / "plan.jsonl"), catalog=catalog)

    # Paths outside EPRJPHYS_MCP_OUTPUT_ROOT are rejected for both str and Path callers.
    with pytest.raises(ValueError, match="EPRJPHYS_MCP_OUTPUT_ROOT"):
        run_macro_recover(str(outside_jsonl), catalog=catalog)
    with pytest.raises(ValueError, match="EPRJPHYS_MCP_OUTPUT_ROOT"):
        run_macro_recover(outside_jsonl, catalog=catalog)
    assert len(outside_jsonl.read_text(encoding="utf-8").splitlines()) == outside_lines

    # Explicit allowed_output_roots overrides env and enforces confinement for str and Path.
    other_root = tmp_path / "other_allowed"
    other_root.mkdir()
    valid_log = allowed_root / "valid.jsonl"
    _write_interrupted_read_journal(valid_log)
    with pytest.raises(ValueError, match="outside allowed output roots"):
        run_macro_recover(str(valid_log), catalog=catalog, allowed_output_roots=(other_root,))
    with pytest.raises(ValueError, match="outside allowed output roots"):
        run_macro_recover(valid_log, catalog=catalog, allowed_output_roots=(other_root,))

    # Valid journals inside allowed_root continue to resume normally for allowed suffixes.
    assert run_macro_recover(str(valid_log), catalog=catalog)["ok"] is True
    assert calls == ["read"]

    for suffix in (".log", ".json"):
        alt_log = allowed_root / f"resume{suffix}"
        _write_interrupted_read_journal(alt_log)
        assert run_macro_recover(str(alt_log), catalog=catalog)["ok"] is True
    assert calls == ["read", "read", "read"]


def test_plan_load_and_recover_reject_oversized_journal(tmp_path, registry):
    catalog, calls = registry
    oversized = tmp_path / "huge.jsonl"
    with oversized.open("wb") as fh:
        fh.truncate(LOG_BYTE_LIMIT + 1)

    with pytest.raises(DesignPlanError) as load_err:
        DesignPlanRunner().load_run(oversized)
    assert load_err.value.error_code == "PLAN_LOG_TOO_LARGE"

    with pytest.raises(DesignPlanError) as recover_err:
        run_macro_recover(str(oversized), catalog=catalog, allowed_output_roots=(tmp_path,))
    assert recover_err.value.error_code == "PLAN_LOG_TOO_LARGE"
    assert calls == []


@pytest.mark.integration
def test_plan_resume_mcp_bridge_blocks_traversal_and_outside_root_writes(tmp_path, monkeypatch):
    allowed_root = tmp_path / "allowed_root"
    outside_root = tmp_path / "outside"
    allowed_root.mkdir()
    outside_root.mkdir()

    canary_txt = outside_root / "canary-marker.txt"
    canary_txt.write_text("canary-not-jsonl\n", encoding="utf-8")
    canary_jsonl = outside_root / "canary-plan.jsonl"
    initial_line_count = _write_interrupted_read_journal(canary_jsonl, tool="eprjphys_kit_doctor")

    valid_jsonl = allowed_root / "valid-plan.jsonl"
    _write_interrupted_read_journal(valid_jsonl, tool="eprjphys_kit_doctor")

    oversized_jsonl = allowed_root / "oversized-plan.jsonl"
    with oversized_jsonl.open("wb") as fh:
        fh.truncate(LOG_BYTE_LIMIT + 1)

    traversal_txt = f"{allowed_root}/../outside/canary-marker.txt"
    traversal_jsonl = f"{allowed_root}/../outside/canary-plan.jsonl"

    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(allowed_root))

    srv = BridgeServer(("127.0.0.1", 0), quiet=True)
    port = int(srv.server_address[1])
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:

        def _extract_text(res) -> str:
            return "\n".join(getattr(block, "text", "") for block in res.content)

        async def _exercise() -> None:
            url = f"http://127.0.0.1:{port}/mcp/static"
            async with (
                streamable_http_client(url) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream, validate_tool_results=True) as session,
            ):
                await session.initialize()

                txt_res = await session.call_tool(
                    "eprjphys_plan_resume", {"log_path": traversal_txt}
                )
                assert txt_res.is_error is True
                assert "PLAN_LOG_CORRUPT" not in _extract_text(txt_res)
                assert parse_call_tool_dict(txt_res)["error_code"] == "INVALID_VALUE"

                jsonl_res = await session.call_tool(
                    "eprjphys_plan_resume", {"log_path": traversal_jsonl}
                )
                assert jsonl_res.is_error is True
                assert parse_call_tool_dict(jsonl_res)["error_code"] == "INVALID_VALUE"

                direct_outside = await session.call_tool(
                    "eprjphys_plan_resume", {"log_path": str(canary_jsonl)}
                )
                assert direct_outside.is_error is True
                assert parse_call_tool_dict(direct_outside)["error_code"] == "INVALID_VALUE"

                disallowed_ext = await session.call_tool(
                    "eprjphys_plan_resume", {"log_path": str(allowed_root / "bad.txt")}
                )
                assert disallowed_ext.is_error is True
                assert parse_call_tool_dict(disallowed_ext)["error_code"] == "INVALID_VALUE"

                git_res = await session.call_tool(
                    "eprjphys_plan_resume", {"log_path": str(allowed_root / ".git" / "plan.jsonl")}
                )
                assert git_res.is_error is True
                assert parse_call_tool_dict(git_res)["error_code"] == "INVALID_VALUE"

                oversized_res = await session.call_tool(
                    "eprjphys_plan_resume", {"log_path": str(oversized_jsonl)}
                )
                assert oversized_res.is_error is True
                assert parse_call_tool_dict(oversized_res)["error_code"] == "PLAN_LOG_TOO_LARGE"

                assert len(canary_jsonl.read_text(encoding="utf-8").splitlines()) == (
                    initial_line_count
                )

                valid_res = await session.call_tool(
                    "eprjphys_plan_resume", {"log_path": str(valid_jsonl)}
                )
                assert valid_res.is_error is False
                valid_payload = parse_call_tool_dict(valid_res)
                assert valid_payload["ok"] is True
                assert valid_payload["status"] == "completed"

        anyio.run(_exercise)
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def test_plan_pre_dispatch_board_source_error_marks_failed_not_uncertain(tmp_path):
    catalog = ToolsetCatalog()
    catalog.register_router(board_router)

    base_hooks = build_mcp_macro_execution_hooks()
    executed_tools: list[str] = []

    def _spy_execute_step(**kwargs):
        executed_tools.append(kwargs["tool_name"])
        return base_hooks.execute_step(**kwargs)

    hooks = dataclasses.replace(base_hooks, execute_step=_spy_execute_step)
    run = run_macro_launch(
        [{"id": "pinout", "tool": "eprjphys_board_pinout", "arguments": {}}],
        log_path=tmp_path / "pinout.jsonl",
        catalog=catalog,
        hooks=hooks,
    )

    assert run["ok"] is False
    assert run["status"] == "failed"
    step = run["steps"]["pinout"]
    assert step["status"] == "failed"
    assert step["error_code"] == "INVALID_ARGUMENT"
    assert step["retry_safe"] is False
    assert executed_tools == []


def test_plan_pre_dispatch_board_source_on_failure_continue_runs_independent_step(tmp_path):
    catalog = ToolsetCatalog()
    catalog.register_router(board_router)
    calls: list[str] = []
    demo_router = DomainRouter("demo")

    def _read(_args):
        calls.append("read")
        return {"ok": True}

    demo_router.add_tool(
        "read",
        _read,
        description="Read",
        request_model=EmptyToolRequest,
        read_only=True,
    )
    catalog.register_router(demo_router)

    base_hooks = build_mcp_macro_execution_hooks()
    executed_tools: list[str] = []

    def _spy_execute_step(**kwargs):
        executed_tools.append(kwargs["tool_name"])
        return base_hooks.execute_step(**kwargs)

    hooks = dataclasses.replace(base_hooks, execute_step=_spy_execute_step)
    run = run_macro_launch(
        [
            {
                "id": "hazards",
                "tool": "eprjphys_board_hazards",
                "arguments": {},
                "on_failure": "continue",
            },
            {
                "id": "independent",
                "tool": "eprjphys_demo_read",
                "arguments": {},
            },
        ],
        log_path=tmp_path / "continue.jsonl",
        catalog=catalog,
        hooks=hooks,
    )

    assert run["ok"] is False
    assert run["status"] == "failed"
    assert run["steps"]["hazards"]["status"] == "failed"
    assert run["steps"]["hazards"]["error_code"] == "INVALID_ARGUMENT"
    assert run["steps"]["hazards"]["retry_safe"] is False
    assert run["steps"]["independent"]["status"] == "succeeded"
    assert executed_tools == ["eprjphys_demo_read"]
    assert calls == ["read"]


def test_plan_pre_dispatch_unexpected_runtime_error_remains_uncertain(tmp_path):
    handler_calls: list[str] = []
    demo_router = DomainRouter("demo")

    def _write(_args):
        handler_calls.append("write")
        return {"ok": True}

    base_tool = demo_router.add_tool("boom", _write, description="Boom", read_only=False)

    class _ExplodingPrepareTool(RegisteredTool):
        def prepare_invocation(self, raw_arguments, runtime, call_ctx):
            raise RuntimeError("unexpected prepare failure")

    exploding_tool = _ExplodingPrepareTool(
        name=base_tool.name,
        domain=base_tool.domain,
        action=base_tool.action,
        description=base_tool.description,
        meta=base_tool.meta,
        handler=base_tool.handler,
        request_model=base_tool.request_model,
        response_model=base_tool.response_model,
        input_schema=base_tool.input_schema,
        output_schema=base_tool.output_schema,
        catalog_schema=base_tool.catalog_schema,
        title=base_tool.title,
        is_async=base_tool.is_async,
        handler_arity=base_tool.handler_arity,
        handler_has_varargs=base_tool.handler_has_varargs,
    )
    catalog = ToolsetCatalog()
    catalog.register(exploding_tool)

    base_hooks = build_mcp_macro_execution_hooks()
    executed_tools: list[str] = []

    def _spy_execute_step(**kwargs):
        executed_tools.append(kwargs["tool_name"])
        return base_hooks.execute_step(**kwargs)

    hooks = dataclasses.replace(base_hooks, execute_step=_spy_execute_step)
    run = run_macro_launch(
        [{"id": "boom", "tool": "eprjphys_demo_boom", "arguments": {}}],
        log_path=tmp_path / "boom.jsonl",
        catalog=catalog,
        hooks=hooks,
    )

    assert run["ok"] is False
    assert run["status"] == "uncertain"
    step = run["steps"]["boom"]
    assert step["status"] == "uncertain"
    assert step["error_code"] == "INTERNAL_TOOL_ERROR"
    assert step["retry_safe"] is False
    assert executed_tools == []
    assert handler_calls == []