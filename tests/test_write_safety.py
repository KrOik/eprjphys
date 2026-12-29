"""Metadata-driven write safety across MCP middleware, payload spills, and design plans."""

from __future__ import annotations

import json
from dataclasses import replace

import anyio
import pytest
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.design_plan import (
    DesignPlanError,
    DesignPlanRunner,
    _classify_result_outcome,
    compile_plan,
)
from eprjphys.mcp.middleware import (
    apply_payload_budget_guardrail,
    execute_tool_pipeline,
    map_exception_to_error_result,
)
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.common import ArtifactSpillEnvelope, EmptyToolRequest
from eprjphys.mcp.server import create_mcp_server
from eprjphys.mcp.toolsets import ToolsetCatalog
from eprjphys.server.jobs import JobRejectedError
from eprjphys.services.macro_service import run_macro_launch, run_macro_recover
from eprjphys.services.runtime_contracts import MacroExecutionHooks, _default_map_exception


class _StrictSampleModel(BaseModel):
    required_net: str


def _make_validation_error() -> PydanticValidationError:
    try:
        _StrictSampleModel.model_validate({})
    except PydanticValidationError as exc:
        return exc
    raise AssertionError("expected PydanticValidationError")


def _all_catalog_tools():
    return create_mcp_server().runtime.catalog.all_tools


@pytest.mark.integration
def test_all_destructive_non_idempotent_tools_uncertain_on_timeout_and_oserror():
    tools = _all_catalog_tools()
    destructive_non_idem = [
        t
        for t in tools
        if not t.meta.annotations.read_only_hint
        and t.meta.annotations.destructive_hint
        and not t.meta.annotations.idempotent_hint
    ]
    assert len(destructive_non_idem) >= 17

    for reg in destructive_non_idem:
        for exc, expected_code, expect_timeout in (
            (TimeoutError("bridge timed out"), "TOOL_TIMEOUT", True),
            (OSError("socket broken"), "INTERNAL_TOOL_ERROR", False),
            (JobRejectedError("CANCELLED"), "JOB_CANCELLED", False),
        ):
            res, code, _ = map_exception_to_error_result(
                exc,
                tool_name=reg.name,
                correlation_id="corr_test",
                meta=reg.meta,
                execution_started=True,
            )
            payload = res.structured_content
            assert code == expected_code
            assert payload["retry_safe"] is False, f"{reg.name} on {type(exc).__name__}"
            assert payload["execution_state"] == "uncertain", f"{reg.name} on {type(exc).__name__}"
            assert any("before retrying" in h for h in payload["recovery_hints"])
            if expect_timeout:
                assert payload["timeout"] is True
            else:
                assert "timeout" not in payload

            # Unknown execution state (execution_started=None) must default to unsafe/uncertain.
            unknown_res, _, _ = map_exception_to_error_result(
                exc,
                tool_name=reg.name,
                correlation_id="corr_unknown",
                meta=reg.meta,
            )
            assert unknown_res.structured_content["retry_safe"] is False
            assert unknown_res.structured_content["execution_state"] == "uncertain"


@pytest.mark.integration
@pytest.mark.anyio
async def test_execute_tool_pipeline_marks_all_destructive_tools_uncertain_on_timeout_and_oserror():
    tools = _all_catalog_tools()
    destructive_non_idem = [
        t
        for t in tools
        if not t.meta.annotations.read_only_hint
        and t.meta.annotations.destructive_hint
        and not t.meta.annotations.idempotent_hint
    ]
    runtime = McpRuntimeContext()

    for reg in destructive_non_idem:
        fast_meta = replace(reg.meta, timeout_s=0.05, requires_live_eda=False)

        async def _hang():
            await anyio.sleep(5.0)

        timeout_res = await execute_tool_pipeline(
            tool_name=reg.name,
            meta=fast_meta,
            runtime=runtime,
            request_ctx=None,
            raw_arguments={},
            validate_and_prepare=lambda _args, _ctx, fn=_hang: (fn, True),
        )
        assert timeout_res.is_error
        t_payload = timeout_res.structured_content
        assert t_payload["error_code"] == "TOOL_TIMEOUT"
        assert t_payload["retry_safe"] is False
        assert t_payload["execution_state"] == "uncertain"
        assert t_payload["timeout"] is True

        def _crash():
            raise OSError("write stream dropped")

        crash_res = await execute_tool_pipeline(
            tool_name=reg.name,
            meta=fast_meta,
            runtime=runtime,
            request_ctx=None,
            raw_arguments={},
            validate_and_prepare=lambda _args, _ctx, fn=_crash: (fn, False),
        )
        assert crash_res.is_error
        c_payload = crash_res.structured_content
        assert c_payload["error_code"] == "INTERNAL_TOOL_ERROR"
        assert c_payload["retry_safe"] is False
        assert c_payload["execution_state"] == "uncertain"


@pytest.mark.integration
def test_read_only_and_idempotent_tools_preserve_retry_safe():
    tools = {t.name: t for t in _all_catalog_tools()}
    read_only_tool = next(t for t in tools.values() if t.meta.annotations.read_only_hint)
    idempotent_write_tools = [
        t
        for t in tools.values()
        if not t.meta.annotations.read_only_hint and t.meta.annotations.idempotent_hint
    ]
    assert idempotent_write_tools

    for reg in [read_only_tool, *idempotent_write_tools]:
        for exc in (TimeoutError("timed out"), OSError("transient io")):
            res, _, _ = map_exception_to_error_result(
                exc,
                tool_name=reg.name,
                correlation_id="corr_ro",
                meta=reg.meta,
                execution_started=True,
            )
            payload = res.structured_content
            assert payload["retry_safe"] is True
            assert "execution_state" not in payload


@pytest.mark.integration
@pytest.mark.anyio
async def test_pre_execution_validation_and_queue_full_not_uncertain():
    tools = {t.name: t for t in _all_catalog_tools()}
    route_meta = replace(
        tools["eprjphys_workbench_apply_route"].meta,
        requires_live_eda=False,
    )
    runtime = McpRuntimeContext()

    # 1. Pre-execution PydanticValidationError via execute_tool_pipeline.
    def _fail_validation(_args, _ctx):
        raise _make_validation_error()

    val_res = await execute_tool_pipeline(
        tool_name="eprjphys_workbench_apply_route",
        meta=route_meta,
        runtime=runtime,
        request_ctx=None,
        raw_arguments={},
        validate_and_prepare=_fail_validation,
    )
    val_payload = val_res.structured_content
    assert val_payload["error_code"] == "INVALID_ARGUMENT"
    assert val_payload["retry_safe"] is True
    assert val_payload["executed"] is False
    assert "execution_state" not in val_payload

    # 2. Pre-dispatch QUEUE_FULL via execute_tool_pipeline (even after entering scheduler call).
    def _reject_queue():
        raise JobRejectedError("QUEUE_FULL")

    q_res = await execute_tool_pipeline(
        tool_name="eprjphys_workbench_apply_route",
        meta=route_meta,
        runtime=runtime,
        request_ctx=None,
        raw_arguments={},
        validate_and_prepare=lambda _args, _ctx: (_reject_queue, False),
    )
    q_payload = q_res.structured_content
    assert q_payload["error_code"] == "QUEUE_FULL"
    assert q_payload["retry_safe"] is True
    assert q_payload["executed"] is False
    assert "execution_state" not in q_payload

    # 3. Direct map_exception_to_error_result on patch_apply with validation error
    #    must still report executed=False and never flag uncertain.
    patch_meta = tools["eprjphys_patch_apply_proposal"].meta
    patch_val_res, _, _ = map_exception_to_error_result(
        _make_validation_error(),
        tool_name="eprjphys_patch_apply_proposal",
        correlation_id="corr_pv",
        meta=patch_meta,
        execution_started=False,
    )
    assert patch_val_res.structured_content["executed"] is False
    assert "execution_state" not in patch_val_res.structured_content


@pytest.mark.integration
@pytest.mark.parametrize(
    "tool_name,payload",
    [
        (
            "eprjphys_patch_apply_proposal",
            {
                "ok": True,
                "applied": True,
                "apply_status": "applied",
                "applied_count": 3,
                "patches": ["x" * 30000],
            },
        ),
        (
            "eprjphys_patch_apply_stitch",
            {
                "ok": False,
                "applied": False,
                "transaction": {"status": "rolled_back", "rollback_verified": True},
                "patches": ["x" * 30000],
            },
        ),
        (
            "eprjphys_workbench_apply_route",
            {
                "ok": True,
                "status": "applied",
                "attempts": 1,
                "extra_keepouts_mm": [],
                "plan": {"routes": ["x" * 30000]},
            },
        ),
        (
            "eprjphys_workbench_apply_length_match",
            {
                "ok": True,
                "status": "applied",
                "attempts": 2,
                "plan": {"meanders": ["x" * 30000]},
            },
        ),
        (
            "eprjphys_workbench_transaction",
            {
                "ok": True,
                "passed": True,
                "created": True,
                "commit_id": "abc12345",
                "status": "committed",
                "release_review": {"blob": "x" * 30000},
            },
        ),
    ],
)
@pytest.mark.parametrize("budget", [512, 24000])
def test_spilled_write_responses_preserve_receipt_and_retry_instruction(tool_name, payload, budget):
    srv = create_mcp_server()
    reg = srv.runtime.catalog.get(tool_name)
    runtime = McpRuntimeContext(max_inline_chars=budget)

    res, artifact_id = apply_payload_budget_guardrail(runtime, tool_name, payload, meta=reg.meta)
    assert artifact_id is not None
    raw_text = res.content[0].text
    assert len(raw_text) <= budget
    envelope = ArtifactSpillEnvelope.model_validate_json(raw_text)
    assert envelope.summary, f"Empty summary for {tool_name} at budget {budget}"
    assert "Read resource_uri before any retry." in envelope.read_instructions


@pytest.mark.integration
def test_spilled_receipts_cover_all_non_read_only_tools_at_512_chars():
    tools = [t for t in _all_catalog_tools() if not t.meta.annotations.read_only_hint]
    assert len(tools) >= 30

    for reg in tools:
        runtime = McpRuntimeContext(max_inline_chars=512)
        payload = {"ok": True, "status": "applied", "blob": "x" * 5000}
        res, artifact_id = apply_payload_budget_guardrail(
            runtime, reg.name, payload, meta=reg.meta
        )
        assert artifact_id is not None
        raw_text = res.content[0].text
        assert len(raw_text) <= 512, f"{reg.name} exceeded 512 chars ({len(raw_text)})"
        envelope = ArtifactSpillEnvelope.model_validate_json(raw_text)
        assert envelope.summary
        assert envelope.read_instructions == "Read resource_uri before any retry."


@pytest.mark.parametrize(
    "error_code",
    ["TOOL_TIMEOUT", "JOB_CANCELLED", "INTERNAL_TOOL_ERROR", "EXECUTION_UNCERTAIN"],
)
def test_classify_result_outcome_marks_non_read_only_errors_uncertain(error_code):
    plan = compile_plan(
        [{"id": "w1", "tool": "eprjphys_watermark_embed"}],
        read_only_tools=frozenset(),
    )
    step = plan.steps[0]
    status, retry_safe, err_msg, code = _classify_result_outcome(
        step,
        {"ok": False, "error_code": error_code, "message": "boom"},
    )
    assert status == "uncertain"
    assert retry_safe is False
    assert code == error_code
    assert err_msg == "boom"


@pytest.mark.parametrize("exc_factory", [lambda: TimeoutError("timed out"), lambda: OSError("io")])
def test_design_plan_write_timeout_or_crash_marks_uncertain_and_blocks_resume(
    tmp_path, exc_factory
):
    calls: list[str] = []
    router = DomainRouter("watermark")

    def embed(_args):
        calls.append("embed")
        raise exc_factory()

    router.add_tool(
        "embed",
        embed,
        description="Embed watermark",
        request_model=EmptyToolRequest,
        lane="write",
        read_only=False,
        destructive=True,
    )
    catalog = ToolsetCatalog()
    catalog.register_router(router)

    log_path = tmp_path / "watermark-plan.jsonl"
    run = run_macro_launch(
        [{"id": "step_embed", "tool": "eprjphys_watermark_embed"}],
        log_path=log_path,
        catalog=catalog,
    )
    assert run["ok"] is False
    assert run["status"] == "uncertain"
    step_rec = run["steps"]["step_embed"]
    assert step_rec["status"] == "uncertain"
    assert step_rec["retry_safe"] is False
    assert calls == ["embed"]

    # Journal format remains valid JSONL with uncertain status persisted.
    events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    finished = [e for e in events if e["event"] == "step_finished"]
    assert finished[-1]["status"] == "uncertain"
    assert finished[-1]["retry_safe"] is False
    assert events[-1]["event"] == "plan_finished"
    assert events[-1]["status"] == "uncertain"

    # Calling resume_run / run_macro_recover must refuse automatic replay.
    with pytest.raises(DesignPlanError) as refused:
        run_macro_recover(log_path, catalog=catalog)
    assert refused.value.error_code == "PLAN_RECONCILE_REQUIRED"
    assert calls == ["embed"]

    # Direct DesignPlanRunner.resume_run also refuses automatic replay.
    runner = DesignPlanRunner(read_only_tools=frozenset())
    with pytest.raises(DesignPlanError) as runner_refused:
        runner.resume_run(log_path, lambda *_a: {"ok": True})
    assert runner_refused.value.error_code == "PLAN_RECONCILE_REQUIRED"


def test_design_plan_default_hooks_without_mcp_also_mark_write_timeout_uncertain(tmp_path):
    router = DomainRouter("watermark")

    def embed(_args):
        raise TimeoutError("timed out without mcp hooks")

    router.add_tool(
        "embed",
        embed,
        description="Embed watermark",
        request_model=EmptyToolRequest,
        lane="write",
        read_only=False,
        destructive=True,
    )
    catalog = ToolsetCatalog()
    catalog.register_router(router)
    default_hooks = MacroExecutionHooks(map_exception_to_error_payload=_default_map_exception)

    log_path = tmp_path / "default-hooks-plan.jsonl"
    run = run_macro_launch(
        [{"id": "step_embed", "tool": "eprjphys_watermark_embed"}],
        log_path=log_path,
        catalog=catalog,
        hooks=default_hooks,
    )
    assert run["status"] == "uncertain"
    assert run["steps"]["step_embed"]["status"] == "uncertain"
    assert run["steps"]["step_embed"]["retry_safe"] is False
