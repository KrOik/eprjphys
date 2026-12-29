"""Read-only patch tools cannot switch to writes, even inside a design plan."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.design_plan import DesignPlanError
from eprjphys.mcp.middleware import McpToolError, apply_payload_budget_guardrail
from eprjphys.mcp.routers import board, remedy, vcs
from eprjphys.mcp.toolsets import ToolsetCatalog
from eprjphys.services import board_service, remedy_service, vcs_service
from eprjphys.services.macro_service import run_macro_launch
from eprjphys.services.output_paths import staged_output

DEMO = Path(__file__).resolve().parents[1] / "src/eprjphys/demo/eprjphys_demo.epro2"


@pytest.mark.integration
@pytest.mark.anyio
async def test_dynamic_patch_previews_do_not_enable_native_writers():
    from conftest import open_mcp_session

    async with open_mcp_session(dynamic_toolsets=True) as (session, _):
        writers = {"eprjphys_patch_apply_proposal", "eprjphys_patch_apply_stitch"}
        by_name = {t.name: t for t in (await session.list_tools()).tools}
        names = by_name["eprjphys_kit_read"].input_schema["properties"]["name"]["enum"]
        assert {"eprjphys_patch_propose", "eprjphys_patch_stitch"} <= set(names)
        assert not writers.intersection(names)
        for preview, field, value, writer in (
            ("propose", "dry_run", False, "apply_proposal"),
            ("stitch", "apply", True, "apply_stitch"),
        ):
            result = await session.call_tool(
                "eprjphys_kit_read",
                {
                    "name": f"eprjphys_patch_{preview}",
                    "arguments": {"board_path": str(DEMO), field: value},
                },
            )
            assert result.is_error
            assert f"eprjphys_patch_{writer}" in result.structured_content["message"]
        assert writers <= set(
            by_name["eprjphys_kit_write"].input_schema["properties"]["name"]["enum"]
        )
        for name in writers:
            result = await session.call_tool(
                "eprjphys_kit_write", {"name": name, "arguments": {"board_path": str(DEMO)}}
            )
            assert result.is_error and result.structured_content["error_code"] == "INVALID_ARGUMENT"
            assert not result.structured_content["retry_safe"]


@pytest.mark.parametrize(
    "preview,write,field,confirmation",
    [
        ("propose", "apply_proposal", "dry_run", False),
        ("stitch", "apply_stitch", "apply", True),
    ],
)
def test_patch_write_requires_separate_tool(
    tmp_path, monkeypatch, preview, write, field, confirmation
):
    calls = []

    def record(**kwargs):
        calls.append(kwargs[field])
        return {"ok": True}

    monkeypatch.setattr(remedy, f"run_remedy_{preview}", record)
    catalog = ToolsetCatalog()
    catalog.register_router(remedy.router)
    reader = catalog.get(f"eprjphys_patch_{preview}")
    writer = catalog.get(f"eprjphys_patch_{write}")
    assert reader.meta.annotations.read_only_hint
    assert writer.meta.toolset == "patch_write"
    assert writer.meta.annotations.destructive_hint
    assert not writer.meta.annotations.read_only_hint
    assert field in writer.input_schema["required"]
    assert reader.input_schema["properties"][field]["const"] is not confirmation
    assert writer.input_schema["properties"][field]["const"] is confirmation
    args = {"board_path": str(DEMO)}
    for tool, value in ((reader, confirmation), (writer, not confirmation)):
        for bad in (value, 0, 1, None, "true", "false"):
            with pytest.raises(ValidationError):
                tool.prepare_invocation({**args, field: bad}, None, None)
    with pytest.raises(ValidationError, match=writer.name):
        reader.prepare_invocation({**args, field: confirmation}, None, None)
    with pytest.raises(ValidationError):
        writer.prepare_invocation(args, None, None)
    write_args = {**args, field: confirmation}
    with pytest.raises(DesignPlanError) as denied:
        run_macro_launch(
            [{"id": "w", "tool": writer.name, "args": write_args, "read_only": True}],
            log_path=tmp_path / "blocked.jsonl",
            catalog=catalog,
        )
    assert denied.value.error_code == "STEP_UNSAFE_POLICY"
    result = run_macro_launch(
        [{"id": "r", "tool": reader.name, "args": write_args}],
        log_path=tmp_path / "preview.jsonl",
        catalog=catalog,
    )
    assert not result["ok"] and not calls
    for tool, params in (
        (reader, args),
        (reader, {**args, field: not confirmation}),
        (writer, write_args),
    ):
        bound, _ = tool.prepare_invocation(params, None, None)
        bound()
    assert calls == [not confirmation, not confirmation, confirmation]


@pytest.mark.parametrize("stitch", [False, True])
def test_native_patch_target_and_receipt(enable_trace_widening, tmp_path, monkeypatch, stitch):
    from eprjphys import pipeline
    from test_pipeline import _MockBoardAdapter, _write_minimal_epcb2

    source = _write_minimal_epcb2(tmp_path / "selected.epcb2")
    original = source.read_bytes()
    _write_minimal_epcb2(tmp_path / "other.epcb2")
    runtime = McpRuntimeContext()
    stale = runtime.mint_board_ref(source, fingerprint="stale")
    calls = []
    if stitch:
        writer = remedy.handle_apply_stitch
        request = remedy.RemedyApplyStitchRequest
        args = dict(apply=True, steps=["ground"], pixel_mm=0.5)
        ctx = ()
        run = pipeline.run_remedy_stitch

        def batch(patches):
            calls.append(len(patches))
            return {"status": "rolled_back", "rollback_verified": True}

        def apply_stitch(path, **kwargs):
            assert path == source
            return run(
                path, adapter=SimpleNamespace(apply_batch_patches_with_prune=batch), **kwargs
            )

        monkeypatch.setattr(pipeline, "run_remedy_stitch", apply_stitch)
    else:
        writer = remedy.handle_apply_proposal
        request = remedy.RemedyApplyProposalRequest
        args = dict(
            dry_run=False, net="+3V3", source_refs=["J1"], sink_refs=["U1"], current_a=2, limit=1
        )
        ctx = (None,)
        run = pipeline.run_patch

        def apply_proposal(path, **kwargs):
            assert path == source
            adapter = _MockBoardAdapter(fail_drc=False)
            result = run(path, adapter=adapter, **kwargs)
            calls.append(len(adapter.applied_patches))
            return result

        monkeypatch.setattr(pipeline, "run_patch", apply_proposal)
    with pytest.raises(McpToolError, match="changed on disk"):
        writer(request(board_ref=stale, **args), runtime, *ctx)
    with pytest.raises(ValueError, match="standalone .epcb2"):
        writer(request(board_path=str(tmp_path), pcb_index=2, **args), runtime, *ctx)
    assert not calls
    result = writer(request(board_path=str(source), **args), runtime, *ctx)
    assert "board_ref" not in result and "patch_refs" not in result
    assert not result["dry_run"] and not result["retry_safe"]
    assert result["ok"] is not stitch and result["applied"] is not stitch
    if stitch:
        assert result["transaction"]["rollback_verified"] and len(calls) == 1
    else:
        assert result["apply_status"] == "applied" and calls == [1]
    assert source.read_bytes() == original


def test_spilled_patch_write_keeps_receipts():
    for tool, fields in (
        ("apply_proposal", {"apply_status": "rolled_back", "rolled_back_count": 1}),
        ("apply_stitch", {"transaction": {"status": "rolled_back", "rollback_verified": True}}),
    ):
        payload = {"ok": False, "applied": False, **fields, "patches": ["x" * 30000]}
        result, artifact = apply_payload_budget_guardrail(
            McpRuntimeContext(), f"eprjphys_patch_{tool}", payload
        )
        assert artifact and result.structured_content["ok"] is False
        summary = result.structured_content["summary"]
        assert summary["applied"] is False
        small, _ = apply_payload_budget_guardrail(
            McpRuntimeContext(max_inline_chars=512), f"eprjphys_patch_{tool}", payload
        )
        assert len(small.content[0].text) <= 512
        assert "rolled_back" in small.content[0].text
        if "transaction" in fields:
            assert summary["transaction"]["status"] == "rolled_back"
            assert summary["transaction"]["rollback_verified"] is True
        else:
            assert summary["apply_status"] == "rolled_back"
            assert summary["rolled_back_count"] == 1


def test_report_exports_never_overwrite(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(tmp_path))
    tools = {t.name: t for r in (board.router, remedy.router, vcs.router) for t in r.tools}
    for name in ("board_pinout", "board_diff", "patch_compare", "patch_plan_route", "vcs_diff"):
        meta = tools["eprjphys_" + name].meta
        assert meta.lane == "write"
        assert not meta.annotations.read_only_hint
        assert not meta.annotations.destructive_hint
    for file, run in (
        ("pins.csv", lambda p: board_service.run_board_pinout(DEMO, out_path=p)),
        ("pins.json", lambda p: board_service.run_board_pinout(DEMO, out_path=p)),
        ("report.md", lambda p: board_service.run_board_contrast(DEMO, DEMO, out_markdown=p)),
        (
            "out.html",
            lambda p: remedy_service.run_remedy_outcome(
                before_board_path=DEMO, after_board_path=DEMO, output_html=str(p)
            ),
        ),
        (
            "vcs.csv",
            lambda p: vcs_service.run_mcp_vcs_diff(
                base="first", head="second", out_csv=str(p), out_html=str(tmp_path / "unused.html")
            ),
        ),
    ):
        path = tmp_path / file
        path.write_bytes(b"original")
        with pytest.raises(ValueError, match="already exists"):
            run(path)
        assert path.read_bytes() == b"original"
    assert not (tmp_path / "unused.html").exists()


def test_exclusive_publication_after_render(tmp_path):
    destination = tmp_path / "report.md"
    with pytest.raises(FileExistsError), staged_output(destination) as staged:
        staged.write_bytes(b"report")
        destination.write_bytes(b"another process")
    assert destination.read_bytes() == b"another process"


def test_route_exports_only_create_new_files(tmp_path, monkeypatch):
    from eprjphys.patching import anchor_router, dsn_orchestrator

    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(tmp_path))
    source = tmp_path / "source.dsn"
    source.write_text("input")
    compiled = tmp_path / "compiled.dsn"
    session = compiled.with_suffix(".ses")
    args = dict(dsn_input_path=str(source), dsn_output_path=str(compiled), run_freerouting=True)
    monkeypatch.setattr(remedy_service, "_build_anchor_route_config", lambda *a, **k: None)
    monkeypatch.setattr(remedy_service, "_extract_esd_pin_pairs_payload", lambda b: ([], []))
    monkeypatch.setattr(
        anchor_router,
        "plan_anchor_routes",
        lambda *a: {"status": "planned", "rule_check_passed": True},
    )
    monkeypatch.setattr(
        dsn_orchestrator, "compile_controlled_dsn", lambda text: SimpleNamespace(dsn_text="output")
    )
    monkeypatch.setattr(
        dsn_orchestrator, "parse_ses_to_patches", lambda text: SimpleNamespace(patches=[])
    )
    calls = []

    def run(dsn, ses):
        assert dsn == compiled and ses != session
        calls.append(ses)
        ses.write_text("routed")
        return SimpleNamespace(ok=True, ses_path=str(ses))

    monkeypatch.setattr(dsn_orchestrator, "run_freerouting_cli", run)
    plan = remedy_service._plan_anchor_routes_with_optional_dsn
    session.write_text("existing")
    with pytest.raises(ValueError, match="already exists"):
        plan(None, args, new_outputs_only=True)
    assert not calls and not compiled.exists() and session.read_text() == "existing"
    session.unlink()
    _, out = plan(None, args, new_outputs_only=True)
    assert out["dsn_orchestration"]["freerouting"]["ses_path"] == str(session)
    assert compiled.read_text() == "output" and session.read_text() == "routed"
    assert not calls[0].exists()
    with pytest.raises(ValueError, match="already exists"):
        plan(None, args, new_outputs_only=True)
    assert len(calls) == 1
