"""Subprocess and in-process tests for the clean-slate MCP v2 standalone stdio server."""

from __future__ import annotations

import json
import os
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from conftest import McpSyncTestClient, parse_call_tool_dict
from eprjphys.services import (
    board_service,
    intent_service,
    kit_service,
    power_service,
    remedy_service,
)

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_connected_two_rail_eprj3(board_dir: Path) -> Path:
    """Create a connected 2-layer .eprj3 fixture with +3V3 and +5V rails for MCP stdio tests."""
    pcb_dir = board_dir / "PCB"
    fp_dir = board_dir / "FOOTPRINT"
    pcb_dir.mkdir(parents=True, exist_ok=True)
    fp_dir.mkdir(parents=True, exist_ok=True)

    fp_lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","uuid":"fp_pad"}|',
        '{"type":"PAD","ticket":2,"id":"p1"}||{"layerId":1,"num":"1","centerX":0,"centerY":0,'
        '"defaultPad":{"padType":"RECT","width":40,"height":40},"hole":null,"plated":true}|',
    ]
    (fp_dir / "fp_pad.efoo2").write_text("\n".join(fp_lines) + "\n", encoding="utf-8")

    pcb_lines = [
        '{"type":"DOCHEAD","ticket":10}||{"docType":"PCB","uuid":"pcb_stdio","editVersion":"4.1.126"}|',
        '{"type":"META","ticket":11,"id":"META"}||{"title":"stdio_two_rail_board"}|',
        '{"type":"LAYER","ticket":12,"id":"[\\"LAYER\\",1]"}||'
        '{"layerId":1,"layerType":"TOP","layerName":"TopLayer","use":true}|',
        '{"type":"LAYER","ticket":13,"id":"[\\"LAYER\\",2]"}||'
        '{"layerId":2,"layerType":"BOTTOM","layerName":"BottomLayer","use":true}|',
        '{"type":"LAYER","ticket":14,"id":"[\\"LAYER\\",11]"}||'
        '{"layerId":11,"layerType":"OUTLINE","layerName":"BoardOutline","use":true}|',
        '{"type":"LAYER_PHYS","ticket":20,"id":"[\\"LAYER_PHYS\\",1]"}||'
        '{"thickness":1.378,"material":"","permittivity":0,"zIndex":1000}|',
        '{"type":"LAYER_PHYS","ticket":21,"id":"[\\"LAYER_PHYS\\",361]"}||'
        '{"thickness":60.0,"material":"FR4","permittivity":4.5,"zIndex":1001}|',
        '{"type":"LAYER_PHYS","ticket":22,"id":"[\\"LAYER_PHYS\\",2]"}||'
        '{"thickness":1.378,"material":"","permittivity":0,"zIndex":1002}|',
        '{"type":"NET","ticket":30,"id":"[\\"NET\\",\\"+3V3\\"]"}||{}|',
        '{"type":"NET","ticket":31,"id":"[\\"NET\\",\\"+5V\\"]"}||{}|',
        '{"type":"NET","ticket":32,"id":"[\\"NET\\",\\"GND\\"]"}||{}|',
        '{"type":"NET","ticket":33,"id":"[\\"NET\\",\\"USB_DP\\"]"}||{}|',
        '{"type":"POLY","ticket":40,"id":"o1"}||'
        '{"layerId":11,"width":10,"polyType":"BOARD_OUTLINE","path":["R",0,600,1200,600,0,0]}|',
        # +3V3 rail: J1 -> U1 (narrower trace -> higher drop)
        '{"type":"COMPONENT","ticket":50,"id":"c_j1"}||{"layerId":1,"x":100,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":51,"id":"a1"}||{"parentId":"c_j1","key":"Designator","value":"J1"}|',
        '{"type":"ATTR","ticket":52,"id":"a2"}||{"parentId":"c_j1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"COMPONENT","ticket":53,"id":"c_u1"}||{"layerId":1,"x":1000,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":54,"id":"a3"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":55,"id":"a4"}||{"parentId":"c_u1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"PAD_NET","ticket":60,"id":"[\\"PAD_NET\\",\\"c_j1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"PAD_NET","ticket":61,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"LINE","ticket":70,"id":"l_3v3"}||'
        '{"netName":"+3V3","layerId":1,"startX":100,"startY":300,"endX":1000,"endY":300,"width":24}|',
        '{"type":"LINE","ticket":71,"id":"l_3v3_bot"}||'
        '{"netName":"+3V3","layerId":2,"startX":100,"startY":300,"endX":1000,"endY":300,"width":40}|',
        '{"type":"VIA","ticket":72,"id":"v_3v3"}||'
        '{"netName":"+3V3","centerX":120,"centerY":300,"holeDiameter":12,"viaDiameter":24,"viaType":"NORMAL"}|',
        # +5V rail: J2 -> U2 (wider trace -> lower drop)
        '{"type":"COMPONENT","ticket":56,"id":"c_j2"}||{"layerId":1,"x":100,"y":480,"angle":0}|',
        '{"type":"ATTR","ticket":57,"id":"a5"}||{"parentId":"c_j2","key":"Designator","value":"J2"}|',
        '{"type":"ATTR","ticket":58,"id":"a6"}||{"parentId":"c_j2","key":"Footprint","value":"fp_pad"}|',
        '{"type":"COMPONENT","ticket":59,"id":"c_u2"}||{"layerId":1,"x":1000,"y":480,"angle":0}|',
        '{"type":"ATTR","ticket":62,"id":"a7"}||{"parentId":"c_u2","key":"Designator","value":"U2"}|',
        '{"type":"ATTR","ticket":63,"id":"a8"}||{"parentId":"c_u2","key":"Footprint","value":"fp_pad"}|',
        '{"type":"PAD_NET","ticket":64,"id":"[\\"PAD_NET\\",\\"c_j2\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+5V"}|',
        '{"type":"PAD_NET","ticket":65,"id":"[\\"PAD_NET\\",\\"c_u2\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+5V"}|',
        '{"type":"LINE","ticket":73,"id":"l_5v"}||'
        '{"netName":"+5V","layerId":1,"startX":100,"startY":480,"endX":1000,"endY":480,"width":80}|',
        # High-speed crossing split GND pour
        '{"type":"LINE","ticket":74,"id":"l_hs"}||'
        '{"netName":"USB_DP","layerId":1,"startX":100,"startY":150,"endX":1000,"endY":150,"width":10}|',
        '{"type":"FILL","ticket":80,"id":"f_gnd1"}||'
        '{"netName":"GND","layerId":2,"fillStyle":"SOLID",'
        '"path":[[0,0,"L",450,0,450,240,0,240,0,0]]}|',
        '{"type":"FILL","ticket":81,"id":"f_gnd2"}||'
        '{"netName":"GND","layerId":2,"fillStyle":"SOLID",'
        '"path":[[650,0,"L",1200,0,1200,240,650,240,650,0]]}|',
    ]
    (pcb_dir / "board.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")
    return board_dir


def _subprocess_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    src_dir = str(REPO_ROOT / "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing}" if existing else src_dir
    env["DO_NOT_TRACK"] = "1"
    if extra:
        env.update(extra)
    return env


@pytest.mark.asyncio
async def test_subprocess_mcp_stdio_ndjson_full_workflow_and_errors(tmp_path: Path) -> None:
    board_dir = _write_connected_two_rail_eprj3(tmp_path / "two_rail.eprj3")
    out_intent = tmp_path / "power-intent.yaml"
    out_html = tmp_path / "comparison.html"

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "eprjphys.mcp.server", "--dynamic-toolsets", "false"],
        env=_subprocess_env({"EPRJPHYS_MCP_OUTPUT_ROOT": str(tmp_path)}),
    )
    async with (
        stdio_client(params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream, validate_tool_results=True) as session,
    ):
        init_res = await session.initialize()
        assert init_res.server_info.name == "eprjphys"
        assert init_res.capabilities.tools is not None
        assert init_res.capabilities.tools.list_changed is False
        assert "eprjphys://" in (init_res.instructions or "")

        await session.send_ping()

        # tools/list (semantic tools present, unsafe tools hidden by default)
        listed = await session.list_tools()
        tool_names = {t.name for t in listed.tools}
        expected_semantic = {
            "eprjphys_kit_doctor",
            "eprjphys_kit_benchmark",
            "eprjphys_board_validate",
            "eprjphys_intent_draft",
            "eprjphys_power_solve",
            "eprjphys_patch_propose",
            "eprjphys_power_heatmap",
            "eprjphys_power_scan",
            "eprjphys_patch_preview",
            "eprjphys_patch_compare",
            "eprjphys_intent_read",
            "eprjphys_intent_update",
            "eprjphys_plan_run",
            "eprjphys_plan_resume",
            "eprjphys_engine_metrics",
        }
        assert expected_semantic.issubset(tool_names)
        assert "eprjphys_unsafe_check_eda_api" not in tool_names
        assert "eprjphys_unsafe_run_solver" not in tool_names

        # eprjphys_kit_doctor
        doc_res = await session.call_tool("eprjphys_kit_doctor", {})
        assert doc_res.is_error is False
        assert parse_call_tool_dict(doc_res)["ok"] is True

        # eprjphys_power_scan on connected two-rail board
        scan_res = await session.call_tool(
            "eprjphys_power_scan",
            {"board_path": str(board_dir), "dx_mm": 0.5},
        )
        assert scan_res.is_error is False
        scan_sc = parse_call_tool_dict(scan_res)
        assert scan_sc["ok"] is True
        assert scan_sc["scanned_count"] == 2
        assert scan_sc["rails"][0]["net"] == "+3V3"
        assert scan_sc["rails"][0]["rank"] == 1
        board_ref = scan_sc["board_ref"]
        assert isinstance(board_ref, str) and board_ref.startswith("c_")

        # eprjphys_patch_propose using board_ref handle
        patch_res = await session.call_tool(
            "eprjphys_patch_propose",
            {
                "board_ref": board_ref,
                "net": "+3V3",
                "dx_mm": 0.5,
                "skip_return_path": True,
            },
        )
        assert patch_res.is_error is False
        patch_sc = parse_call_tool_dict(patch_res)
        assert patch_sc["ok"] is True
        assert patch_sc["dry_run"] is True

        for tool, obsolete, replacement in (
            ("eprjphys_patch_preview", {"patches": []}, "candidate_patches"),
            ("eprjphys_patch_compare", {"board_ref": board_ref}, "before_board_ref"),
        ):
            rejected = await session.call_tool(tool, obsolete)
            assert rejected.is_error
            failure = parse_call_tool_dict(rejected)
            assert failure["error_code"] == "INVALID_ARGUMENT"
            assert replacement in failure["message"]
            assert any(replacement in hint for hint in failure["recovery_hints"])

        # eprjphys_patch_preview injecting a parallel via near load U1 reduces drop
        wi_res = await session.call_tool(
            "eprjphys_patch_preview",
            {
                "board_ref": board_ref,
                "net": "+3V3",
                "dx_mm": 0.5,
                "candidate_vias": [{"x_mm": 25.0, "y_mm": 7.62, "drill_mm": 0.3}],
            },
        )
        assert wi_res.is_error is False
        wi_sc = parse_call_tool_dict(wi_res)
        assert wi_sc["ok"] is True
        assert wi_sc["injected_vias_count"] == 1
        assert wi_sc["after"]["max_drop_mv"] < wi_sc["before"]["max_drop_mv"]
        assert wi_sc["delta"]["max_drop_mv"] < 0.0

        # eprjphys_intent_read -> eprjphys_intent_update -> write YAML
        ig_res = await session.call_tool("eprjphys_intent_read", {"board_ref": board_ref})
        assert ig_res.is_error is False
        ig_sc = parse_call_tool_dict(ig_res)
        assert ig_sc["ok"] is True
        assert ig_sc["source"] == "draft"
        assert "intent" in ig_sc

        intent_payload = dict(ig_sc["intent"])
        intent_payload["devices"] = [{"refdes": "U1", "dissipation_w": 1.25, "confirmed": True}]
        is_res = await session.call_tool(
            "eprjphys_intent_update",
            {"output_yaml": str(out_intent), "intent": intent_payload},
        )
        assert is_res.is_error is False
        is_sc = parse_call_tool_dict(is_res)
        assert is_sc["ok"] is True
        assert out_intent.is_file()
        assert is_sc["devices_count"] == 1

        # eprjphys_patch_compare + offline HTML comparison report
        cmp_res = await session.call_tool(
            "eprjphys_patch_compare",
            {
                "before_board_path": str(board_dir),
                "after_board_path": str(board_dir),
                "net": "+3V3",
                "dx_mm": 0.5,
                "skip_return_path": True,
                "output_html": str(out_html),
            },
        )
        assert cmp_res.is_error is False
        cmp_sc = parse_call_tool_dict(cmp_res)
        assert cmp_sc["ok"] is True
        assert cmp_sc["delta"]["max_drop_mv"] == 0.0
        assert out_html.is_file()

        # resources/read: eprjphys://system/status
        sys_res = await session.read_resource("eprjphys://system/status")
        sys_doc = json.loads(sys_res.contents[0].text)
        assert sys_doc["ok"] is True

        # Disabled unsafe tool call returns structured CallToolResult(isError=True)
        err_unsafe = await session.call_tool("eprjphys_unsafe_check_eda_api", {"api_path": "eda.x"})
        assert err_unsafe.is_error is True
        assert parse_call_tool_dict(err_unsafe)["error_code"] == "UNSAFE_TOOLSET_DISABLED"


@pytest.mark.asyncio
async def test_subprocess_cli_mcp_standalone_enable_unsafe_and_dynamic_toolsets() -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "eprjphys", "mcp", "standalone", "--enable-unsafe"],
        env=_subprocess_env(),
    )
    async with (
        stdio_client(params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream, validate_tool_results=True) as session,
    ):
        await session.initialize()
        initial_names = {t.name for t in (await session.list_tools()).tools}
        assert "eprjphys_kit_tools" in initial_names
        assert "eprjphys_unsafe_check_eda_api" not in initial_names

        for target in ("eprjphys_unsafe_check_eda_api","eprjphys_unsafe_run_solver"):
            schema = await session.call_tool("eprjphys_kit_write", {"name":target})
            assert not schema.is_error
        assert initial_names == {t.name for t in (await session.list_tools()).tools}


def test_mcp_services_delegate_to_eprjphys_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class _ToDictObj:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def to_dict(self) -> dict[str, Any]:
            return dict(self._payload)

    def _record(name: str, ret: Any) -> Any:
        def _fn(*args: Any, **kwargs: Any) -> Any:
            calls.append((name, {"args": args, "kwargs": kwargs}))
            return ret

        return _fn

    import eprjphys.pipeline as real_pipeline
    from eprjphys.core.intent import PowerIntent

    fake_intent = PowerIntent(ground_nets=["GND"])
    overrides: dict[str, Any] = {
        "run_doctor": _record("run_doctor", {"version": "0.4.0", "from": "pipeline"}),
        "run_bench": _record("run_bench", {"benchmark": "mock", "from": "pipeline"}),
        "run_validate": _record("run_validate", {"board_name": "b", "valid_parse": True}),
        "run_draft_intent": _record("run_draft_intent", {"rails_drafted": 1}),
        "run_analyze": _record("run_analyze", {"board_name": "b", "target_net": "+3V3"}),
        "run_report": _record("run_report", {"board_name": "b", "target_net": "+3V3"}),
        "run_patch": _record(
            "run_patch",
            {"board_name": "b", "target_net": "+3V3", "patches": []},
        ),
        "scan_all_rails": _record(
            "scan_all_rails",
            _ToDictObj({"board_name": "b", "scanned_count": 1, "rails": []}),
        ),
        "run_what_if": _record(
            "run_what_if",
            _ToDictObj({"board_name": "b", "target_net": "+3V3", "injected_vias_count": 1}),
        ),
        "load_or_draft_intent": _record("load_or_draft_intent", (fake_intent, "file")),
        "save_intent": _record("save_intent", fake_intent),
        "run_board_analysis": _record(
            "run_board_analysis",
            types.SimpleNamespace(
                board=types.SimpleNamespace(name="b"),
                target_net="+3V3",
                source_refs=["J1"],
                sink_refs=["U1"],
                voltage_v=3.3,
                current_a=1.0,
            ),
        ),
        "run_recheck": _record(
            "run_recheck",
            _ToDictObj({"before": {}, "after": {}, "delta": {}}),
        ),
    }

    for attr_name, stub_fn in overrides.items():
        monkeypatch.setattr(real_pipeline, attr_name, stub_fn)
        for svc_mod in (kit_service, board_service, intent_service, power_service, remedy_service):
            if hasattr(svc_mod, attr_name):
                monkeypatch.setattr(svc_mod, attr_name, stub_fn)

    board_dir = _write_connected_two_rail_eprj3(tmp_path / "b.eprj3")
    after_dir = _write_connected_two_rail_eprj3(tmp_path / "after.eprj3")
    intent_yaml = tmp_path / "i.yaml"
    intent_yaml.write_text("ground_nets:\n  - GND\n", encoding="utf-8")

    client = McpSyncTestClient()
    assert client.call_dict("eprjphys_kit_doctor", {})["from"] == "pipeline"
    assert client.call_dict("eprjphys_kit_benchmark", {})["from"] == "pipeline"
    assert (
        client.call_dict("eprjphys_board_validate", {"board_path": str(board_dir)})["valid_parse"]
        is True
    )
    assert (
        client.call_dict(
            "eprjphys_intent_draft",
            {"board_path": str(board_dir), "output_yaml": str(tmp_path / "out.yaml")},
        )["rails_drafted"]
        == 1
    )
    assert (
        client.call_dict(
            "eprjphys_power_solve",
            {
                "board_path": str(board_dir),
                "include_loop_gnd": True,
                "roi_zoom": True,
                "sink_currents": {"U1": 1.5},
                "device_powers_w": {"U1": 2.0},
            },
        )["target_net"]
        == "+3V3"
    )
    assert (
        client.call_dict(
            "eprjphys_power_heatmap",
            {"board_path": str(board_dir), "output_html": str(tmp_path / "r.html")},
        )["target_net"]
        == "+3V3"
    )
    assert (
        client.call_dict(
            "eprjphys_patch_apply_proposal",
            {"board_path": str(board_dir), "dry_run": False},
        )["target_net"]
        == "+3V3"
    )
    assert (
        client.call_dict("eprjphys_power_scan", {"board_path": str(board_dir)})["scanned_count"]
        == 1
    )
    wi_out = client.call_dict(
        "eprjphys_patch_preview",
        {
            "board_path": str(board_dir),
            "candidate_vias": [{"x_mm": 1.0, "y_mm": 2.0}],
        },
    )
    assert wi_out["injected_vias_count"] == 1
    assert (
        client.call_dict("eprjphys_intent_read", {"intent_path": str(intent_yaml)})["source"]
        == "file"
    )
    assert (
        client.call_dict(
            "eprjphys_intent_update",
            {"intent": {"ground_nets": ["GND"]}, "output_yaml": str(tmp_path / "saved.yaml")},
        )["rails_count"]
        == 0
    )
    assert (
        client.call_dict(
            "eprjphys_patch_compare",
            {"before_board_path": str(board_dir), "after_board_path": str(after_dir)},
        )["target_net"]
        == "+3V3"
    )

    called_names = [name for name, _ in calls]
    for expected in (
        "run_doctor",
        "run_bench",
        "run_validate",
        "run_draft_intent",
        "run_analyze",
        "run_report",
        "run_patch",
        "scan_all_rails",
        "run_what_if",
        "load_or_draft_intent",
        "save_intent",
        "run_recheck",
    ):
        assert expected in called_names


@pytest.mark.asyncio
async def test_subprocess_mcp_stdio_plan_run_blocks_vcs_metadata_and_overwrites(
    tmp_path: Path,
) -> None:
    ws_dir = tmp_path / "ws"
    meta_dir = ws_dir / ".eprjphys"
    meta_dir.mkdir(parents=True)
    locks_json = meta_dir / "locks.json"
    locks_json.write_text('{"locks":["board"]}\n', encoding="utf-8")
    locks_jsonl = meta_dir / "locks.jsonl"
    locks_jsonl.write_text('{"event":"canary"}\n', encoding="utf-8")
    canary_json = ws_dir / "existing-canary.json"
    canary_json.write_text('{"canary":true}\n', encoding="utf-8")
    existing_jsonl = ws_dir / "existing-journal.jsonl"
    existing_jsonl.write_text('{"event":"existing"}\n', encoding="utf-8")

    minimal_plan = {"steps": [{"id": "s1", "tool": "eprjphys_kit_doctor"}]}

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "eprjphys.mcp.server", "--dynamic-toolsets", "false"],
        cwd=str(ws_dir),
        env=_subprocess_env(),
    )
    async with (
        stdio_client(params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream, validate_tool_results=True) as session,
    ):
        await session.initialize()

        for bad_path in (
            ".eprjphys/locks.json",
            ".eprjphys/locks.jsonl",
            "existing-canary.json",
            "existing-journal.jsonl",
        ):
            res = await session.call_tool(
                "eprjphys_plan_run",
                {"log_path": bad_path, "plan": minimal_plan},
            )
            assert res.is_error is True, f"Expected rejection for {bad_path!r}"

        ok_res = await session.call_tool(
            "eprjphys_plan_run",
            {"log_path": "fresh-run.jsonl", "plan": minimal_plan},
        )
        assert ok_res.is_error is False
        assert parse_call_tool_dict(ok_res)["ok"] is True

    assert locks_json.read_text(encoding="utf-8") == '{"locks":["board"]}\n'
    assert locks_jsonl.read_text(encoding="utf-8") == '{"event":"canary"}\n'
    assert canary_json.read_text(encoding="utf-8") == '{"canary":true}\n'
    assert existing_jsonl.read_text(encoding="utf-8") == '{"event":"existing"}\n'
    assert (ws_dir / "fresh-run.jsonl").is_file()
