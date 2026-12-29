"""In-memory `mcp.ClientSession` tests for Wave 2B (`gate`, `remedy`, `intent`, `macro`).

Verifies canonical tools register with valid JSON Schemas & `ToolAnnotations`, and tests
`intent`, `gate`, `remedy` (`propose -> patch_refs -> whatif -> outcome`), and `macro` (`launch`
& `recover` + recursive macro denial) end-to-end on `eprjphys_demo.epro2`.
"""

import ast
import io
import json
import pathlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio
import pytest
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from eprjphys.mcp.context import STANDARD_PROFILE, McpRuntimeContext
from eprjphys.mcp.design_plan import DesignPlanRunner
from eprjphys.mcp.routers.gate import router as gate_router
from eprjphys.mcp.routers.intent import router as intent_router
from eprjphys.mcp.routers.macro import router as macro_router
from eprjphys.mcp.routers.remedy import router as remedy_router
from eprjphys.mcp.toolsets import EprjPhysMcpServer, McpAppBuilder
from eprjphys.vcs import HardwareRepo

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEMO_DIR = REPO_ROOT / "src" / "eprjphys" / "demo"
DEMO_BOARD = DEMO_DIR / "eprjphys_demo.epro2"
DEMO_INTENT = DEMO_DIR / "power-intent.yaml"

EXPECTED_GATE_TOOLS = {
    "eprjphys_ci_run": False,
    "eprjphys_ci_pads": True,
    "eprjphys_ci_dfm": True,
    "eprjphys_ci_collision": True,
    "eprjphys_ci_assertions": True,
    "eprjphys_ci_electrical": True,
    "eprjphys_ci_status": True,
    "eprjphys_ci_findings": True,
    "eprjphys_ci_diff": True,
}

EXPECTED_REMEDY_TOOLS = {
    "eprjphys_patch_propose": True,
    "eprjphys_patch_stitch": True,
    "eprjphys_patch_apply_proposal": False,
    "eprjphys_patch_apply_stitch": False,
    "eprjphys_patch_preview": True,
    "eprjphys_patch_compare": False,
    "eprjphys_patch_plan_length_match": True,
    "eprjphys_patch_plan_route": False,
}

EXPECTED_INTENT_TOOLS = {
    "eprjphys_intent_draft": False,
    "eprjphys_intent_import": False,
    "eprjphys_intent_read": True,
    "eprjphys_intent_update": False,
}

EXPECTED_MACRO_TOOLS = {
    "eprjphys_plan_run": False,
    "eprjphys_plan_resume": False,
}

EXPECTED_READ_ONLY = {
    **EXPECTED_GATE_TOOLS,
    **EXPECTED_REMEDY_TOOLS,
    **EXPECTED_INTENT_TOOLS,
    **EXPECTED_MACRO_TOOLS,
}


def _build_wave2b_server(tmp_path: pathlib.Path) -> tuple[EprjPhysMcpServer, McpRuntimeContext]:
    runtime = McpRuntimeContext(
        profile=STANDARD_PROFILE,
        enable_unsafe=False,
        plan_runner=DesignPlanRunner(run_dir=tmp_path / "plan_runs"),
        log_stream=io.StringIO(),
    )
    server = (
        McpAppBuilder()
        .include_routers([gate_router, remedy_router, intent_router, macro_router])
        .build(runtime)
    )
    return server, runtime


@asynccontextmanager
async def open_wave2b_session(server: EprjPhysMcpServer) -> AsyncIterator[ClientSession]:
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
                    validate_tool_results=True,
                ) as session:
                    await session.initialize()
                    yield session
            finally:
                await client_write.aclose()
                await server_write.aclose()


def test_cython_no_future_annotations_in_wave2b_modules() -> None:
    """Guarantee Wave 2B schema and router modules omit `from __future__ import annotations`."""
    checked_paths = [
        REPO_ROOT / "src/eprjphys/mcp/schemas/gate.py",
        REPO_ROOT / "src/eprjphys/mcp/schemas/remedy.py",
        REPO_ROOT / "src/eprjphys/mcp/schemas/intent.py",
        REPO_ROOT / "src/eprjphys/mcp/schemas/macro.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/gate.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/remedy.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/intent.py",
        REPO_ROOT / "src/eprjphys/mcp/routers/macro.py",
    ]
    for path in checked_paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        future_imports = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
        ]
        assert not future_imports, f"Cython rule violated in {path}"


@pytest.mark.integration
@pytest.mark.anyio
async def test_all_tools_register_with_valid_schemas_and_annotations(
    tmp_path: pathlib.Path,
) -> None:
    server, _runtime = _build_wave2b_server(tmp_path)

    async with open_wave2b_session(server) as session:
        listed = await session.list_tools()
        by_name = {t.name: t for t in listed.tools}
        assert set(by_name.keys()) == set(EXPECTED_READ_ONLY.keys())

        for tool_name, expected_ro in EXPECTED_READ_ONLY.items():
            tool = by_name[tool_name]
            assert tool.description and len(tool.description) >= 12
            assert isinstance(tool.input_schema, dict)
            assert tool.input_schema.get("type") == "object"
            assert isinstance(tool.output_schema, dict)
            assert tool.output_schema.get("type") == "object"
            assert tool.annotations is not None
            assert tool.annotations.read_only_hint is expected_ro
            export_only = tool_name in {"eprjphys_patch_compare", "eprjphys_patch_plan_route"}
            assert tool.annotations.destructive_hint is (not expected_ro and not export_only)


@pytest.mark.integration
@pytest.mark.anyio
async def test_intent_glance_draft_and_amend_end_to_end(tmp_path: pathlib.Path) -> None:
    server, _runtime = _build_wave2b_server(tmp_path)
    drafted_yaml = tmp_path / "drafted-intent.yaml"
    amended_yaml = tmp_path / "amended-intent.yaml"

    async with open_wave2b_session(server) as session:
        glance_res = await session.call_tool(
            "eprjphys_intent_read",
            {"board_path": str(DEMO_BOARD)},
        )
        assert glance_res.is_error is False
        glance_sc = glance_res.structured_content
        assert isinstance(glance_sc, dict)
        assert glance_sc["ok"] is True
        assert str(glance_sc["board_ref"]).startswith("c_")
        assert isinstance(glance_sc["intent"].get("rails"), list)
        board_ref = glance_sc["board_ref"]

        draft_res = await session.call_tool(
            "eprjphys_intent_draft",
            {"board_path": str(DEMO_BOARD), "output_yaml": str(drafted_yaml)},
        )
        assert draft_res.is_error is False
        draft_sc = draft_res.structured_content
        assert isinstance(draft_sc, dict)
        assert draft_sc["ok"] is True
        assert drafted_yaml.is_file()
        assert draft_sc["rails_drafted"] >= 1

        # Amend using board_ref minted earlier and verify saved YAML via intent_glance.
        base_intent = dict(glance_sc["intent"])
        rails = list(base_intent.get("rails") or [])
        assert rails, "Expected at least one drafted power rail on demo board"
        first_rail = dict(rails[0])
        first_rail["max_current_a"] = 1.75
        base_intent["rails"] = [first_rail, *rails[1:]]

        amend_res = await session.call_tool(
            "eprjphys_intent_update",
            {
                "board_ref": board_ref,
                "output_yaml": str(amended_yaml),
                "intent": base_intent,
            },
        )
        assert amend_res.is_error is False
        amend_sc = amend_res.structured_content
        assert isinstance(amend_sc, dict)
        assert amend_sc["ok"] is True
        assert amended_yaml.is_file()
        assert amend_sc["rails_count"] >= 1

        reread_res = await session.call_tool(
            "eprjphys_intent_read",
            {"board_ref": board_ref, "intent_path": str(amended_yaml)},
        )
        assert reread_res.is_error is False
        reread_rails = reread_res.structured_content["intent"]["rails"]  # type: ignore[index]
        matching = next(r for r in reread_rails if r["net"] == first_rail["net"])
        assert float(matching["max_current_a"]) == pytest.approx(1.75)


@pytest.mark.integration
@pytest.mark.anyio
async def test_gate_padcheck_dfm_assertions_and_ci_archive_queries(
    tmp_path: pathlib.Path,
) -> None:
    server, _runtime = _build_wave2b_server(tmp_path)

    async with open_wave2b_session(server) as session:
        pad_res = await session.call_tool(
            "eprjphys_ci_pads",
            {"board_path": str(DEMO_BOARD)},
        )
        assert pad_res.is_error is False
        pad_sc = pad_res.structured_content
        assert isinstance(pad_sc, dict)
        if pad_sc.get("truncated") is True:
            board_ref = pad_sc["summary"]["board_ref"]
            full_pad_read = await session.read_resource(pad_sc["resource_uri"])
            full_pad_doc = json.loads(full_pad_read.contents[0].text)  # type: ignore[union-attr]
            assert "summary" in full_pad_doc
            assert full_pad_doc["board_ref"] == board_ref
        else:
            board_ref = pad_sc["board_ref"]
            assert "summary" in pad_sc
        assert str(board_ref).startswith("c_")

        # Reuse board_ref for gate_dfm and gate_assertions.
        dfm_res = await session.call_tool(
            "eprjphys_ci_dfm",
            {"board_ref": board_ref},
        )
        assert dfm_res.is_error is False
        dfm_sc = dfm_res.structured_content
        assert isinstance(dfm_sc, dict)
        if dfm_sc.get("truncated") is True:
            full_dfm_read = await session.read_resource(dfm_sc["resource_uri"])
            full_dfm_doc = json.loads(full_dfm_read.contents[0].text)  # type: ignore[union-attr]
            assert "summary" in full_dfm_doc
        else:
            assert "summary" in dfm_sc

        assert_res = await session.call_tool(
            "eprjphys_ci_assertions",
            {
                "board_ref": board_ref,
                "placement_review": {"rows": []},
                "strict": False,
            },
        )
        assert assert_res.is_error is False
        assert assert_res.structured_content["ok"] is True  # type: ignore[index]
        assert assert_res.structured_content["passed"] is True  # type: ignore[index]

        elec_res = await session.call_tool(
            "eprjphys_ci_electrical",
            {"board_ref": board_ref, "include_audit_bundle": False},
        )
        assert elec_res.is_error is False
        elec_sc = elec_res.structured_content
        assert isinstance(elec_sc, dict)
        assert "verdict" in elec_sc or elec_sc.get("truncated") is True

        # Test HardwareRepo CI verdict -> scorecard -> findings -> regression.
        repo_dir = tmp_path / "hw_repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        hw_repo = HardwareRepo(repo_dir)
        hw_repo.init()
        c1 = hw_repo.commit(DEMO_BOARD, "initial demo commit", author="qa")
        c2 = hw_repo.commit(DEMO_BOARD, "second demo commit", author="qa")

        v1 = await session.call_tool(
            "eprjphys_ci_run",
            {
                "board_ref": board_ref,
                "repo_root": str(repo_dir),
                "commit_id": c1["commit_id"],
                "target": "pr-fast",
                "write_pr_comment": True,
            },
        )
        assert v1.is_error is False
        v1_sc = v1.structured_content
        assert isinstance(v1_sc, dict)
        assert v1_sc["ok"] is True
        if v1_sc.get("truncated") is True:
            assert "pr_comment_md" in v1_sc["top_level_keys"]
            md_slice = await session.read_resource(f"{v1_sc['resource_uri']}/slice/pr_comment_md")
            md_doc = json.loads(md_slice.contents[0].text)  # type: ignore[union-attr]
            assert isinstance(md_doc["value"], str) and len(md_doc["value"]) > 10
        else:
            assert "pr_comment_md" in v1_sc

        v2 = await session.call_tool(
            "eprjphys_ci_run",
            {
                "board_ref": board_ref,
                "repo_root": str(repo_dir),
                "commit_id": c2["commit_id"],
                "base_ref": c1["commit_id"],
                "target": "pr-fast",
            },
        )
        assert v2.is_error is False

        sc_res = await session.call_tool(
            "eprjphys_ci_status",
            {"repo_root": str(repo_dir), "commit_id": c2["commit_id"]},
        )
        assert sc_res.is_error is False
        assert sc_res.structured_content["commit_id"] == c2["commit_id"]  # type: ignore[index]

        findings_res = await session.call_tool(
            "eprjphys_ci_findings",
            {"repo_root": str(repo_dir), "commit_id": c2["commit_id"], "limit": 2},
        )
        assert findings_res.is_error is False
        f_sc = findings_res.structured_content
        assert isinstance(f_sc, dict)
        assert isinstance(f_sc["items"], list)
        if f_sc.get("nextCursor"):
            findings_p2 = await session.call_tool(
                "eprjphys_ci_findings",
                {
                    "repo_root": str(repo_dir),
                    "commit_id": c2["commit_id"],
                    "limit": 2,
                    "cursor": f_sc["nextCursor"],
                },
            )
            assert findings_p2.is_error is False
            assert findings_p2.structured_content["offset"] == 2  # type: ignore[index]

        reg_res = await session.call_tool(
            "eprjphys_ci_diff",
            {
                "repo_root": str(repo_dir),
                "commit_id": c2["commit_id"],
                "base_ref": c1["commit_id"],
            },
        )
        assert reg_res.is_error is False
        assert reg_res.structured_content["ok"] is True  # type: ignore[index]


@pytest.mark.integration
@pytest.mark.anyio
async def test_remedy_propose_patch_refs_whatif_and_outcome_flow(
    tmp_path: pathlib.Path,
) -> None:
    server, _runtime = _build_wave2b_server(tmp_path)

    async with open_wave2b_session(server) as session:
        propose_res = await session.call_tool(
            "eprjphys_patch_propose",
            {
                "board_path": str(DEMO_BOARD),
                "intent_path": str(DEMO_INTENT),
                "current_a": 4.0,
                "dx_mm": 0.8,
                "dry_run": True,
            },
        )
        assert propose_res.is_error is False
        prop_sc = propose_res.structured_content
        assert isinstance(prop_sc, dict)
        assert prop_sc["ok"] is True
        board_ref = prop_sc["board_ref"]
        assert str(board_ref).startswith("c_")
        patch_refs = prop_sc["patch_refs"]
        assert isinstance(patch_refs, list)
        target_net = prop_sc["target_net"]

        if patch_refs:
            assert all(str(r).startswith("p_") for r in patch_refs)
            whatif_args: dict[str, Any] = {
                "patch_refs": patch_refs[:2],
                "intent_path": str(DEMO_INTENT),
                "current_a": 4.0,
                "dx_mm": 0.8,
            }
        else:
            whatif_args = {
                "board_ref": board_ref,
                "net": target_net,
                "intent_path": str(DEMO_INTENT),
                "current_a": 4.0,
                "dx_mm": 0.8,
                "candidate_vias": [{"x_mm": 10.0, "y_mm": 10.0, "net": target_net}],
            }

        whatif_res = await session.call_tool("eprjphys_patch_preview", whatif_args)
        assert whatif_res.is_error is False
        wi_sc = whatif_res.structured_content
        assert isinstance(wi_sc, dict)
        assert wi_sc["ok"] is True
        assert wi_sc["mode"] == "virtual_preview"
        artifact_id = wi_sc["whatif_artifact_id"]
        resource_uri = wi_sc["resource_uri"]
        assert str(artifact_id).startswith("a_")
        assert resource_uri == f"eprjphys://artifacts/{artifact_id}"

        # Confirm the stored what-if artifact is also readable via standard MCP resources/read.
        res_read = await session.read_resource(resource_uri)
        stored_doc = json.loads(res_read.contents[0].text)  # type: ignore[union-attr]
        assert stored_doc["mode"] == "virtual_preview"

        # Verify remedy_outcome resolves expected_whatif_ref from runtime.artifacts!
        outcome_res = await session.call_tool(
            "eprjphys_patch_compare",
            {
                "before_board_ref": board_ref,
                "after_board_path": str(DEMO_BOARD),
                "expected_whatif_ref": artifact_id,
                "intent_path": str(DEMO_INTENT),
                "current_a": 4.0,
                "dx_mm": 0.8,
            },
        )
        assert outcome_res.is_error is False
        out_sc = outcome_res.structured_content
        assert isinstance(out_sc, dict)
        assert out_sc["ok"] is True
        assert out_sc["mode"] == "board_comparison"
        assert "prediction_vs_actual" in out_sc

        # Also test passing full resource_uri as expected_whatif_ref.
        outcome_uri_res = await session.call_tool(
            "eprjphys_patch_compare",
            {
                "before_board_path": str(DEMO_BOARD),
                "after_board_path": str(DEMO_BOARD),
                "expected_whatif_ref": resource_uri,
                "intent_path": str(DEMO_INTENT),
                "current_a": 4.0,
                "dx_mm": 0.8,
            },
        )
        assert outcome_uri_res.is_error is False
        assert outcome_uri_res.structured_content["ok"] is True  # type: ignore[index]

        # Test remedy_stitch, remedy_meander, and remedy_anchors using minted board_ref.
        stitch_res = await session.call_tool(
            "eprjphys_patch_stitch",
            {"board_ref": board_ref, "steps": ["ground"], "pixel_mm": 0.5, "apply": False},
        )
        assert stitch_res.is_error is False
        assert stitch_res.structured_content["ok"] is True  # type: ignore[index]

        meander_res = await session.call_tool(
            "eprjphys_patch_plan_length_match",
            {"board_ref": board_ref},
        )
        assert meander_res.is_error is False
        assert meander_res.structured_content["ok"] is True  # type: ignore[index]
        assert str(meander_res.structured_content["board_ref"]).startswith("c_")  # type: ignore[index]

        anchors_res = await session.call_tool(
            "eprjphys_patch_plan_route",
            {"board_ref": board_ref},
        )
        assert anchors_res.is_error is False
        assert anchors_res.structured_content["ok"] is True  # type: ignore[index]
        assert str(anchors_res.structured_content["board_ref"]).startswith("c_")  # type: ignore[index]


@pytest.mark.integration
@pytest.mark.anyio
async def test_macro_launch_dag_execution_and_recursive_denial(
    tmp_path: pathlib.Path,
) -> None:
    server, _runtime = _build_wave2b_server(tmp_path)
    journal_path = tmp_path / "demo_macro.jsonl"

    async with open_wave2b_session(server) as session:
        launch_res = await session.call_tool(
            "eprjphys_plan_run",
            {
                "log_path": str(journal_path),
                "plan": {
                    "plan_id": "demo-gate-pipeline",
                    "steps": [
                        {
                            "id": "glance",
                            "tool": "eprjphys_intent_read",
                            "arguments": {"board_path": str(DEMO_BOARD)},
                        },
                        {
                            "id": "propose",
                            "tool": "eprjphys_patch_propose",
                            "arguments": {
                                "board_ref": "${steps.glance.board_ref}",
                                "intent_path": str(DEMO_INTENT),
                                "dx_mm": 0.8,
                                "dry_run": True,
                            },
                        },
                        {
                            "id": "assertions",
                            "tool": "eprjphys_ci_assertions",
                            "arguments": {
                                "board_ref": "${steps.glance.board_ref}",
                                "placement_review": {"rows": []},
                            },
                        },
                    ],
                },
            },
        )
        assert launch_res.is_error is False
        macro_sc = launch_res.structured_content
        assert isinstance(macro_sc, dict)
        if macro_sc.get("truncated") is True:
            full_macro_read = await session.read_resource(macro_sc["resource_uri"])
            macro_doc = json.loads(full_macro_read.contents[0].text)  # type: ignore[union-attr]
        else:
            macro_doc = macro_sc
        assert macro_doc["ok"] is True
        assert macro_doc["status"] == "completed"
        assert macro_doc["waves"] == [["glance"], ["propose", "assertions"]]
        assert macro_doc["steps"]["glance"]["status"] == "succeeded"
        assert macro_doc["steps"]["propose"]["status"] == "succeeded"
        assert macro_doc["steps"]["assertions"]["status"] == "succeeded"
        assert journal_path.is_file()

        # Simulate an interrupted read-only step at the end of a journal and test macro_recover.
        interrupted_journal = tmp_path / "interrupted_macro.jsonl"
        lines = journal_path.read_text(encoding="utf-8").splitlines()
        # Keep header + glance start/finish events from the completed journal.
        header_and_glance = [
            ln
            for ln in lines
            if '"event":"plan_started"' in ln or '"step_id":"glance"' in ln
        ]
        # Build a 2-step read-only journal interrupted mid-flight on step 2.
        ro_journal = tmp_path / "ro_interrupted.jsonl"
        ro_launch = await session.call_tool(
            "eprjphys_plan_run",
            {
                "log_path": str(ro_journal),
                "plan": {
                    "plan_id": "ro-recover-demo",
                    "steps": [
                        {
                            "id": "s1",
                            "tool": "eprjphys_intent_read",
                            "arguments": {"board_path": str(DEMO_BOARD)},
                        },
                        {
                            "id": "s2",
                            "tool": "eprjphys_ci_assertions",
                            "depends_on": ["s1"],
                            "arguments": {
                                "board_path": str(DEMO_BOARD),
                                "placement_review": {"rows": []},
                            },
                        },
                    ],
                },
            },
        )
        assert ro_launch.is_error is False
        assert len(header_and_glance) >= 3
        ro_lines = ro_journal.read_text(encoding="utf-8").splitlines()
        # Drop s2 step_finished and plan_finished to simulate process crash during read-only s2!
        crashed_lines = [
            ln
            for ln in ro_lines
            if not ('"event":"step_finished"' in ln and '"step_id":"s2"' in ln)
            and '"event":"plan_finished"' not in ln
        ]
        interrupted_journal.write_text("\n".join(crashed_lines) + "\n", encoding="utf-8")

        recovered_res = await session.call_tool(
            "eprjphys_plan_resume",
            {"log_path": str(interrupted_journal)},
        )
        assert recovered_res.is_error is False
        assert recovered_res.structured_content["ok"] is True  # type: ignore[index]
        assert recovered_res.structured_content["status"] == "completed"  # type: ignore[index]
        assert recovered_res.structured_content["steps"]["s2"]["status"] == "succeeded"  # type: ignore[index]

        # Re-recovering a completed run fails cleanly with PLAN_ALREADY_COMPLETED.
        completed_recover = await session.call_tool(
            "eprjphys_plan_resume",
            {"log_path": str(journal_path)},
        )
        assert completed_recover.is_error is True
        assert (
            completed_recover.structured_content["error_code"] == "PLAN_ALREADY_COMPLETED"  # type: ignore[index]
        )

        # Recursive macro call inside a plan is denied at compile/execution time.
        rec_res = await session.call_tool(
            "eprjphys_plan_run",
            {
                "plan": {
                    "plan_id": "recursive-macro",
                    "steps": [
                        {
                            "id": "bad",
                            "tool": "eprjphys_plan_run",
                            "arguments": {"plan": {"steps": []}},
                        }
                    ],
                }
            },
        )
        assert rec_res.is_error is True
        assert rec_res.structured_content["error_code"] in {  # type: ignore[index]
            "STEP_TOOL_DENIED",
            "PLAN_TOOL_DENIED",
        }
