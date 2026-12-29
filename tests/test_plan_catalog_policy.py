"""Catalog policy must survive plan compilation, journaling and recovery."""

import json

import pytest

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.design_plan import DesignPlanError, DesignPlanRunner, PlanStepSpec
from eprjphys.mcp.router_base import DomainRouter
from eprjphys.mcp.schemas.common import EmptyToolRequest, TargetRoutingMixin
from eprjphys.mcp.toolsets import ToolsetCatalog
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
