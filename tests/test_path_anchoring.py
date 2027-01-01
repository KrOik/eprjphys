"""Unit, schema-coverage, and cross-directory daemon tests for schema-driven path anchoring."""

from __future__ import annotations

import ast
import functools
import json
import subprocess
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
import pytest
from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.shared.message import SessionMessage
from mcp_types import JSONRPCRequest
from pydantic import Field

from conftest import parse_call_tool_dict
from eprjphys import naming
from eprjphys.cli import live_commands as live
from eprjphys.cli.main import build_parser
from eprjphys.composition.mcp_runtime import build_live_tool_catalog
from eprjphys.mcp.path_anchoring import (
    PATH_KIND_ARTIFACT_OR_PATH,
    PATH_KIND_ARTIFACT_OR_PATH_LIST,
    PATH_KIND_PATH,
    PATH_KIND_PATH_LIST,
    PATH_KIND_PLAN_STEPS,
    PATH_KIND_VCS_REF_OR_PATH,
    anchor_arguments_from_schema,
    anchor_tool_arguments,
    extract_path_spec_from_json_schema,
    extract_path_spec_from_model,
    get_tool_path_index,
    path_extra,
)
from eprjphys.mcp.schemas.common import McpRequestModel, build_tool_input_schema
from eprjphys.mcp.stdio_tunnel import _anchor_client_relative_paths, run_stdio_tunnel_async
from eprjphys.server.http_bridge import create_bridge_server

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_BOARD = Path(__file__).parent / "fixtures" / "public" / "mini_2layer.epro2"


def _anchor_rpc(name: str, arguments: dict[str, Any], client_cwd: Path) -> dict[str, Any]:
    req = JSONRPCRequest(
        jsonrpc="2.0",
        id=1,
        method="tools/call",
        params={"name": name, "arguments": arguments},
    )
    return _anchor_client_relative_paths(req, client_cwd).params["arguments"]


@pytest.mark.unit
def test_schema_metadata_coverage_and_cython_annotation_rules(tmp_path: Path) -> None:
    """Every path-annotated field across all 102 MCP tools and LIVE_COMMANDS is covered."""
    schemas_dir = REPO_ROOT / "src" / "eprjphys" / "mcp" / "schemas"
    for py_file in sorted(schemas_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                imported = {alias.name for alias in node.names}
                assert "annotations" not in imported, (
                    f"Cython rule violation: {py_file.name} imports __future__.annotations"
                )

    catalog = build_live_tool_catalog()
    tools = list(catalog.all_tools)
    assert len(tools) == 102

    index = get_tool_path_index()
    assert len(index) == len(tools)

    covered_fields = 0
    for tool in tools:
        schema = tool.input_schema
        Draft202012Validator.check_schema(schema)

        spec_from_model = extract_path_spec_from_model(tool.request_model)
        spec_from_schema = extract_path_spec_from_json_schema(schema)
        assert spec_from_model == spec_from_schema, tool.name
        assert index[tool.name] == spec_from_model, tool.name

        for field_name, kind in spec_from_schema.fields.items():
            covered_fields += 1
            if kind == PATH_KIND_PATH:
                raw = {field_name: "rel/file.dat"}
                expected = str(tmp_path / "rel/file.dat")
                assert anchor_tool_arguments(tool.name, raw, tmp_path)[field_name] == expected
                assert anchor_arguments_from_schema(schema, raw, tmp_path)[field_name] == expected
            elif kind == PATH_KIND_PATH_LIST:
                raw = {field_name: ["rel/a.lib", "rel/b.s2p"]}
                expected = [str(tmp_path / "rel/a.lib"), str(tmp_path / "rel/b.s2p")]
                assert anchor_tool_arguments(tool.name, raw, tmp_path)[field_name] == expected
            elif kind == PATH_KIND_ARTIFACT_OR_PATH:
                raw = {field_name: "rel/audit.json"}
                expected = str(tmp_path / "rel/audit.json")
                assert anchor_tool_arguments(tool.name, raw, tmp_path)[field_name] == expected
                assert (
                    anchor_tool_arguments(tool.name, {field_name: "a_1234"}, tmp_path)[field_name]
                    == "a_1234"
                )
            elif kind == PATH_KIND_ARTIFACT_OR_PATH_LIST:
                raw = {field_name: ["rel/cand.json", "a_9999"]}
                expected = [str(tmp_path / "rel/cand.json"), "a_9999"]
                assert anchor_tool_arguments(tool.name, raw, tmp_path)[field_name] == expected
            elif kind == PATH_KIND_VCS_REF_OR_PATH:
                raw = {field_name: "rel/board.epro2"}
                expected = str(tmp_path / "rel/board.epro2")
                assert anchor_tool_arguments(tool.name, raw, tmp_path)[field_name] == expected
            elif kind == PATH_KIND_PLAN_STEPS:
                raw = {
                    field_name: [
                        {
                            "id": "s1",
                            "tool": "eprjphys_board_patterns",
                            "arguments": {"recipe_path": "rel/recipe.json"},
                        }
                    ]
                }
                anchored = anchor_tool_arguments(tool.name, raw, tmp_path)[field_name]
                assert anchored[0]["arguments"]["recipe_path"] == str(tmp_path / "rel/recipe.json")

        for nested_name, nested_spec in spec_from_schema.nested.items():
            for child_field, child_kind in nested_spec.fields.items():
                covered_fields += 1
                assert child_kind == PATH_KIND_PATH
                raw = {nested_name: {child_field: "rel/nested.yaml"}}
                anchored = anchor_tool_arguments(tool.name, raw, tmp_path)
                assert anchored[nested_name][child_field] == str(tmp_path / "rel/nested.yaml")

    assert covered_fields > 0

    for cmd in naming.LIVE_COMMANDS:
        reg = catalog.get(cmd.mcp)
        assert reg is not None, cmd.mcp
        spec = extract_path_spec_from_json_schema(reg.input_schema)
        if cmd.mcp == "eprjphys_workbench_transaction":
            assert "intent_path" in spec.fields
            assert "board_path" in spec.fields
            assert "repo_root" in spec.fields


@pytest.mark.unit
def test_new_schema_gains_anchoring_automatically_and_startup_is_lightweight(tmp_path: Path) -> None:
    """New schemas declaring path_extra work automatically without editing tunnel or CLI."""

    class SyntheticToolRequest(McpRequestModel):
        custom_recipe: str = Field(
            description="Custom recipe.",
            json_schema_extra=path_extra(PATH_KIND_PATH),
        )
        extra_files: list[str] = Field(
            default_factory=list,
            description="Extra files.",
            json_schema_extra=path_extra(PATH_KIND_PATH_LIST),
        )

    schema = build_tool_input_schema(SyntheticToolRequest)
    anchored = anchor_arguments_from_schema(
        schema,
        {"custom_recipe": "recipes/a.json", "extra_files": ["x.yaml", "y.yaml"]},
        tmp_path,
    )
    assert anchored == {
        "custom_recipe": str(tmp_path / "recipes/a.json"),
        "extra_files": [str(tmp_path / "x.yaml"), str(tmp_path / "y.yaml")],
    }

    # Importing stdio_tunnel must not eagerly import routers or solver runtimes.
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, eprjphys.mcp.stdio_tunnel as st; "
                "assert not hasattr(st, '_CLIENT_RELATIVE_PATH_KEYS'); "
                "bad = [m for m in sys.modules if m.startswith(('eprjphys.mcp.routers', 'eprjphys.solvers'))]; "
                "assert not bad, bad"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.integration
def test_stdio_tunnel_anchors_patterns_audit_and_plan_steps(tmp_path: Path) -> None:
    """Verify board_patterns, board_layout_audit, plan_run, and kit dispatch anchoring."""
    # 1. eprjphys_board_patterns
    pat = _anchor_rpc(
        "eprjphys_board_patterns",
        {
            "board_path": "boards/cur.epro2",
            "before_board_path": "boards/prev.epro2",
            "recipe_path": "recipes/bus.json",
        },
        tmp_path,
    )
    assert pat == {
        "board_path": str(tmp_path / "boards/cur.epro2"),
        "before_board_path": str(tmp_path / "boards/prev.epro2"),
        "recipe_path": str(tmp_path / "recipes/bus.json"),
    }

    # 2. eprjphys_board_layout_audit (mix of relative paths, absolute paths, a_* IDs, artifact:// URIs)
    abs_baseline = str((tmp_path / "abs_base.json").resolve())
    local_a_file = tmp_path / "a_local.json"
    local_a_file.write_text("{}", encoding="utf-8")

    audit = _anchor_rpc(
        "eprjphys_board_layout_audit",
        {
            "board_path": "boards/cur.epro2",
            "resolutions_path": "reviews/resolutions.json",
            "baseline": "audits/base.json",
            "candidates": [
                "audits/cand1.json",
                "a_cached_123",
                "artifact://a_cached_456/payload",
                abs_baseline,
                "a_local.json",
            ],
        },
        tmp_path,
    )
    assert audit["board_path"] == str(tmp_path / "boards/cur.epro2")
    assert audit["resolutions_path"] == str(tmp_path / "reviews/resolutions.json")
    assert audit["baseline"] == str(tmp_path / "audits/base.json")
    assert audit["candidates"] == [
        str(tmp_path / "audits/cand1.json"),
        "a_cached_123",
        "artifact://a_cached_456/payload",
        abs_baseline,
        str(tmp_path / "a_local.json"),
    ]

    audit_art = _anchor_rpc(
        "eprjphys_board_layout_audit",
        {"baseline": "a_987654", "candidates": ["artifact://a_111"]},
        tmp_path,
    )
    assert audit_art == {"baseline": "a_987654", "candidates": ["artifact://a_111"]}

    # 3. eprjphys_plan_run with MacroPlan dict AND list[MacroStep], preserving ${steps.<id>.path}
    steps = [
        {
            "id": "pat",
            "tool": "eprjphys_board_patterns",
            "arguments": {
                "board_path": "boards/cur.epro2",
                "recipe_path": "recipes/bus.json",
            },
        },
        {
            "id": "audit",
            "tool": "eprjphys_board_layout_audit",
            "arguments": {
                "board_ref": "${steps.pat.board_ref}",
                "baseline": "${steps.prev.artifact_id}",
                "candidates": ["audits/c1.json", "a_keep", "${steps.prev.artifact_id}"],
                "resolutions_path": "reviews/res.json",
            },
        },
        {
            "id": "via",
            "tool": "eprjphys_power_via_study",
            "arguments": {
                "board_path": "${steps.pat.board_path}",
                "config": {"intent_path": "power-intent.yaml"},
            },
        },
    ]

    plan_obj = _anchor_rpc(
        "eprjphys_plan_run",
        {
            "log_path": "logs/run.jsonl",
            "plan": {"plan_id": "multi", "steps": steps},
        },
        tmp_path,
    )
    assert plan_obj["log_path"] == str(tmp_path / "logs/run.jsonl")
    s0, s1, s2 = plan_obj["plan"]["steps"]
    assert s0["arguments"] == {
        "board_path": str(tmp_path / "boards/cur.epro2"),
        "recipe_path": str(tmp_path / "recipes/bus.json"),
    }
    assert s1["arguments"] == {
        "board_ref": "${steps.pat.board_ref}",
        "baseline": "${steps.prev.artifact_id}",
        "candidates": [str(tmp_path / "audits/c1.json"), "a_keep", "${steps.prev.artifact_id}"],
        "resolutions_path": str(tmp_path / "reviews/res.json"),
    }
    assert s2["arguments"] == {
        "board_path": "${steps.pat.board_path}",
        "config": {"intent_path": str(tmp_path / "power-intent.yaml")},
    }

    plan_list = _anchor_rpc(
        "eprjphys_plan_run",
        {"plan": steps},
        tmp_path,
    )
    assert plan_list["plan"] == plan_obj["plan"]["steps"]

    # 4. Dynamic dispatch via eprjphys_kit_read / eprjphys_kit_write
    dispatched = _anchor_rpc(
        "eprjphys_kit_read",
        {
            "name": "eprjphys_board_patterns",
            "arguments": {"board_path": "b.epro2", "recipe_path": "r.json"},
        },
        tmp_path,
    )
    assert dispatched == {
        "name": "eprjphys_board_patterns",
        "arguments": {
            "board_path": str(tmp_path / "b.epro2"),
            "recipe_path": str(tmp_path / "r.json"),
        },
    }


@pytest.mark.unit
def test_anchor_tool_arguments_covers_gate_collision_and_spatial_thermal_paths(
    tmp_path: Path,
) -> None:
    """Gate collision, spatial thermal, step contact, and IBIS path fields are anchored."""
    abs_manifest = str((tmp_path / "abs" / "manifest.yaml").resolve())

    # 1. eprjphys_ci_collision: manifest_path and repo_root
    collision = anchor_tool_arguments(
        "eprjphys_ci_collision",
        {
            "obj_path": "mech/board.obj",
            "manifest_path": "ci/manifest.yaml",
            "repo_root": "hw-repo",
        },
        tmp_path,
    )
    assert collision == {
        "obj_path": str(tmp_path / "mech/board.obj"),
        "manifest_path": str(tmp_path / "ci/manifest.yaml"),
        "repo_root": str(tmp_path / "hw-repo"),
    }

    # Existing absolute paths, None values, and macro refs remain untouched.
    collision_preserved = anchor_tool_arguments(
        "eprjphys_ci_collision",
        {
            "manifest_path": abs_manifest,
            "repo_root": None,
            "obj_path": "${steps.export.obj_path}",
        },
        tmp_path,
        preserve_macro_refs=True,
    )
    assert collision_preserved == {
        "manifest_path": abs_manifest,
        "repo_root": None,
        "obj_path": "${steps.export.obj_path}",
    }

    # 2. Spatial thermal query tools: intent_path
    for tool_name in (
        "eprjphys_power_probe_point",
        "eprjphys_power_line_profile",
        "eprjphys_power_cross_section",
    ):
        anchored = anchor_tool_arguments(
            tool_name,
            {"board_path": "boards/cur.epro2", "intent_path": "intent/power.yaml"},
            tmp_path,
        )
        assert anchored["board_path"] == str(tmp_path / "boards/cur.epro2"), tool_name
        assert anchored["intent_path"] == str(tmp_path / "intent/power.yaml"), tool_name

    # 3. Additional filesystem path tools: step_path and ibis_path
    step_anchored = anchor_tool_arguments(
        "eprjphys_power_step_contact",
        {"board_path": "boards/cur.epro2", "step_path": "cad/u1.step"},
        tmp_path,
    )
    assert step_anchored["step_path"] == str(tmp_path / "cad/u1.step")

    ibis_anchored = anchor_tool_arguments(
        "eprjphys_signal_ibis_boundary",
        {"ibis_path": "models/driver.ibs"},
        tmp_path,
    )
    assert ibis_anchored["ibis_path"] == str(tmp_path / "models/driver.ibs")


@pytest.mark.unit
def test_live_cli_anchors_intent_path_and_keeps_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """run_live_cli_command resolves intent_path via schema metadata and keeps CLI guards."""
    parser = build_parser()
    monkeypatch.chdir(tmp_path)
    calls: list[tuple[Any, str, dict[str, Any]]] = []

    def fake_daemon(cfg: Any, name: str, fields: dict[str, Any]) -> dict[str, Any]:
        calls.append((cfg, name, fields))
        return {"ok": True}

    monkeypatch.setattr(live, "run_daemon", fake_daemon)

    args = parser.parse_args(
        [
            "workbench",
            "transaction",
            "--repo-root",
            "./repo",
            "--board-path",
            "./board.epro2",
            "--intent-path",
            "./power-intent.yaml",
            "--expected-head",
            "unborn",
            "--message",
            "savepoint",
            "--host",
            "127.0.0.1",
            "--port",
            "12455",
        ]
    )
    assert live.run_live_cli_command(args) == {"ok": True}
    ((_, tool_name, fields),) = calls
    assert tool_name == "eprjphys_workbench_transaction"
    assert fields["repo_root"] == str((tmp_path / "repo").resolve())
    assert fields["board_path"] == str((tmp_path / "board.epro2").resolve())
    assert fields["intent_path"] == str((tmp_path / "power-intent.yaml").resolve())

    # Empty path rejection preserved
    bad_empty = parser.parse_args(
        [
            "workbench",
            "transaction",
            "--intent-path",
            "   ",
            "--expected-head",
            "unborn",
            "--message",
            "savepoint",
            "--port",
            "12455",
        ]
    )
    with pytest.raises(ValueError, match="--intent-path requires a non-empty path"):
        live.run_live_cli_command(bad_empty)

    # '..' rejection on --dsn-output-path preserved
    bad_dsn = parser.parse_args(
        [
            "patch",
            "plan-route",
            "--board-path",
            "board.epro2",
            "--dsn-input-path",
            "in.dsn",
            "--dsn-output-path",
            "../out.dsn",
            "--port",
            "12455",
        ]
    )
    with pytest.raises(ValueError, match="--dsn-output-path cannot contain"):
        live.run_live_cli_command(bad_dsn)


@pytest.mark.integration
def test_cross_directory_daemon_calls_anchor_all_repro_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end verification with daemon cwd != client cwd for all four repro cases."""
    daemon_dir = tmp_path / "daemon_cwd"
    client_dir = tmp_path / "client_workspace"
    daemon_dir.mkdir()
    client_dir.mkdir()

    # Copy fixture board into client workspace ONLY (not present in daemon_dir).
    board_rel = Path("boards/mini.epro2")
    (client_dir / board_rel).parent.mkdir(parents=True, exist_ok=True)
    (client_dir / board_rel).write_bytes(FIXTURE_BOARD.read_bytes())

    # Recipe file for eprjphys_board_patterns
    recipe_rel = Path("recipes/empty_recipe.json")
    (client_dir / recipe_rel).parent.mkdir(parents=True, exist_ok=True)
    (client_dir / recipe_rel).write_text(
        json.dumps({"schema": "eprjphys.layout_recipe.v1", "groups": []}),
        encoding="utf-8",
    )

    # Resolutions file for eprjphys_board_layout_audit
    resolutions_rel = Path("reviews/resolutions.json")
    (client_dir / resolutions_rel).parent.mkdir(parents=True, exist_ok=True)
    (client_dir / resolutions_rel).write_text(
        json.dumps({"schema": "eprjphys.layout_review.v1", "resolutions": []}),
        encoding="utf-8",
    )

    # Power-intent file for eprjphys workbench transaction
    intent_rel = Path("power-intent.yaml")
    (client_dir / intent_rel).write_text(
        "ambient_temp_c: 25.0\nground_nets:\n  - GND\nrails: []\ndevices: []\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("EPRJPHYS_ABI_FINGERPRINT", "test-path-anchoring-cross-dir")
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(daemon_dir / "vault.key"))
    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(client_dir))

    # Start daemon while real process cwd stays at daemon_dir (empty of client files).
    monkeypatch.chdir(daemon_dir)
    server = create_bridge_server(port=0, quiet=True)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()

    class _ClientPath(type(Path())):
        @classmethod
        def cwd(cls) -> Path:
            return client_dir

    try:
        from eprjphys.mcp import stdio_tunnel

        monkeypatch.setattr(stdio_tunnel, "Path", _ClientPath)
        monkeypatch.setattr(live, "Path", _ClientPath)

        async def _exercise_stdio_tunnel() -> None:
            c2s_send, c2s_recv = anyio.create_memory_object_stream[SessionMessage | Exception](32)
            s2c_send, s2c_recv = anyio.create_memory_object_stream[SessionMessage](32)

            @asynccontextmanager
            async def _mem_stdio(*_args: Any, **_kwargs: Any):
                yield c2s_recv, s2c_send

            monkeypatch.setattr(stdio_tunnel, "stdio_server", _mem_stdio)

            async with anyio.create_task_group() as tg:
                tg.start_soon(
                    functools.partial(
                        run_stdio_tunnel_async,
                        host="127.0.0.1",
                        port=server.server_port,
                        profile="standard",
                        dynamic_toolsets=False,
                        ensure_running=False,
                        expected_abi=server.abi_fingerprint,
                    )
                )
                async with ClientSession(s2c_recv, c2s_send) as session:
                    await session.initialize()

                    # 1. eprjphys_board_patterns with relative board_path & recipe_path
                    pat_res = await session.call_tool(
                        "eprjphys_board_patterns",
                        {
                            "board_path": str(board_rel),
                            "recipe_path": str(recipe_rel),
                        },
                    )
                    pat_data = parse_call_tool_dict(pat_res)
                    # Should read client_dir/recipes/empty_recipe.json (not FileNotFoundError)
                    assert pat_data.get("error_code") != "FILE_NOT_FOUND"
                    assert "No such file" not in str(pat_data.get("message", ""))

                    # 2. eprjphys_board_layout_audit: produce baseline JSON, then audit with
                    #    relative baseline, relative candidates + a_* ID, and relative resolutions_path
                    base_res = await session.call_tool(
                        "eprjphys_board_layout_audit",
                        {"board_path": str(board_rel)},
                    )
                    assert base_res.is_error is False
                    base_data = parse_call_tool_dict(base_res)
                    assert base_data["ok"] is True

                    base_json_rel = Path("audits/baseline.json")
                    (client_dir / base_json_rel).parent.mkdir(parents=True, exist_ok=True)
                    (client_dir / base_json_rel).write_text(
                        json.dumps(base_data),
                        encoding="utf-8",
                    )

                    audit_res = await session.call_tool(
                        "eprjphys_board_layout_audit",
                        {
                            "board_path": str(board_rel),
                            "baseline": str(base_json_rel),
                            "candidates": [str(base_json_rel)],
                            "gate": True,
                            "resolutions_path": str(resolutions_rel),
                        },
                    )
                    audit_data = parse_call_tool_dict(audit_res)
                    assert audit_res.is_error is False, audit_data
                    assert audit_data["ok"] is True

                    # 3. eprjphys_plan_run with relative log_path and nested step paths
                    plan_res = await session.call_tool(
                        "eprjphys_plan_run",
                        {
                            "log_path": "logs/plan.jsonl",
                            "plan": {
                                "plan_id": "cross_dir_plan",
                                "steps": [
                                    {
                                        "id": "validate",
                                        "tool": "eprjphys_board_validate",
                                        "arguments": {"board_path": str(board_rel)},
                                    },
                                    {
                                        "id": "audit",
                                        "tool": "eprjphys_board_layout_audit",
                                        "arguments": {
                                            "board_ref": "${steps.validate.board_ref}",
                                            "baseline": str(base_json_rel),
                                        },
                                    },
                                ],
                            },
                        },
                    )
                    plan_data = parse_call_tool_dict(plan_res)
                    assert plan_res.is_error is False, plan_data
                    assert plan_data["ok"] is True
                    assert (client_dir / "logs/plan.jsonl").is_file()

                await c2s_send.aclose()
                await s2c_recv.aclose()

        anyio.run(_exercise_stdio_tunnel)

        # 4. Live CLI eprjphys workbench transaction with relative --intent-path
        parser = build_parser()
        repo_rel = Path("vcs_repo")
        (client_dir / repo_rel).mkdir()
        tx_args = parser.parse_args(
            [
                "workbench",
                "transaction",
                "--repo-root",
                str(repo_rel),
                "--board-path",
                str(board_rel),
                "--intent-path",
                str(intent_rel),
                "--expected-head",
                "unborn",
                "--message",
                "initial commit",
                "--host",
                "127.0.0.1",
                "--port",
                str(server.server_port),
            ]
        )
        tx_out = live.run_live_cli_command(tx_args)
        assert tx_out.get("error_code") != "FILE_NOT_FOUND", tx_out
        assert "No such file" not in str(tx_out.get("message", "")), tx_out
    finally:
        server.shutdown()
        thread.join(5)
