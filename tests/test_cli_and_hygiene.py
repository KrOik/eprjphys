"""Smoke tests for CLI, thin MCP dispatcher, offline HTML report, and hygiene guard."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from conftest import STANDARD_TOOL_NAMES, McpSyncTestClient, parse_call_tool_dict
from eprjphys.adapters.jlc_eprj3 import parse_version_tuple
from eprjphys.cli.main import main as cli_main
from eprjphys.report.summary import HotspotSummary, render_offline_html_summary


def _load_hygiene_module() -> object:
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "check_repo_hygiene.py"
    spec = importlib.util.spec_from_file_location("check_repo_hygiene", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_bench_and_draft_intent(tmp_path: Path, capsys: object) -> None:
    assert cli_main(["kit", "benchmark"]) == 0
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    bench_data = json.loads(captured.out)
    assert bench_data["relative_error_pct"] < 1e-4
    assert bench_data["electro_thermal_converged"] is True

    net_json = tmp_path / "netlist.json"
    net_json.write_text(json.dumps({"GND": ["U1"], "VCC_5V": ["J1", "U1"]}), encoding="utf-8")
    out_yaml = tmp_path / "power-intent.yaml"
    assert cli_main(["intent", "draft", str(net_json), "-o", str(out_yaml)]) == 0
    assert out_yaml.is_file()
    capsys.readouterr()  # type: ignore[attr-defined]

    # A hand-confirmed intent file is never silently replaced.
    out_yaml.write_text("# confirmed by hand\n", encoding="utf-8")
    assert cli_main(["intent", "draft", str(net_json), "-o", str(out_yaml)]) == 1
    err = json.loads(capsys.readouterr().err)  # type: ignore[attr-defined]
    assert err["error_type"] == "FileExistsError"
    assert out_yaml.read_text(encoding="utf-8") == "# confirmed by hand\n"
    assert cli_main(["intent", "draft", str(net_json), "-o", str(out_yaml), "--force"]) == 0
    assert out_yaml.read_text(encoding="utf-8") != "# confirmed by hand\n"


@pytest.mark.integration
def test_mcp_dispatcher_and_html_report(tmp_path: Path) -> None:
    client = McpSyncTestClient()
    tools = client.list_tools()
    assert {tool.name for tool in tools} == STANDARD_TOOL_NAMES
    res = client.call_dict("eprjphys_kit_benchmark")
    assert res["ok"] is True
    assert res["electro_thermal_converged"] is True
    assert parse_version_tuple("lceda-pro 4.1.126") == (4, 1, 126)

    summary = HotspotSummary(
        board_name="demo_board",
        max_ir_drop_mv=42.5,
        steady_temp_c=58.2,
        island_cell_count=2,
        return_path_crossings=1,
        top_findings=["VCC_3V3 neckdown near U1", "USB_DP crosses Inner1_GND split"],
    )
    compact = summary.to_compact_dict(max_findings=1)
    assert len(compact["top_findings"]) == 1

    html_file = render_offline_html_summary(summary, tmp_path / "summary.html")
    content = html_file.read_text(encoding="utf-8")
    assert "42.50 mV" in content
    assert "demo_board" in content


def test_hygiene_guard_blocks_private_and_license_leaks(tmp_path: Path) -> None:
    hygiene = _load_hygiene_module()

    (tmp_path / ".local").mkdir()
    (tmp_path / ".local" / "secret.txt").write_text("private", encoding="utf-8")
    (tmp_path / "board.eprj3").write_text("private board", encoding="utf-8")
    (tmp_path / "tests" / "fixtures" / "public").mkdir(parents=True)
    (tmp_path / "tests" / "fixtures" / "public" / "sample.eprj3").write_text("ok", encoding="utf-8")
    (tmp_path / "leak.py").write_text("env = 'LM_LICENSE_' + 'FILE'\n", encoding="utf-8")
    (tmp_path / "leak_real.txt").write_text("LM_LICENSE" + "_FILE=/opt/lic\n", encoding="utf-8")

    violations = hygiene.check_paths(  # type: ignore[attr-defined]
        tmp_path,
        [
            ".local/secret.txt",
            "board.eprj3",
            "tests/fixtures/public/sample.eprj3",
            "leak_real.txt",
            "jlc-extension/iframe/index.html",
        ],
    )
    joined = "\n".join(violations)
    assert "[FORBIDDEN_DIR]" in joined
    assert "[GENERATED_FILE]" in joined
    assert "[PRIVATE_EDA]" in joined
    assert "[SENSITIVE_CONTENT]" in joined
    assert "tests/fixtures/public/sample.eprj3" not in joined


def _write_connected_eprj3(board_dir: Path) -> Path:
    """Create a tiny connected 2-layer .eprj3 fixture for end-to-end CLI/MCP tests."""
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

    # Board: 1200 x 600 mil (30.48 x 15.24 mm), 2 copper layers + 1 FR4 dielectric.
    # Power net +3V3: J1 at (100, 300) -> 60 mil trace -> (1000, 300) U1.
    # High-speed net USB_DP on TopLayer crossing a split GND plane on BottomLayer.
    pcb_lines = [
        '{"type":"DOCHEAD","ticket":10}||{"docType":"PCB","uuid":"pcb_e2e","editVersion":"4.1.126"}|',
        '{"type":"META","ticket":11,"id":"META"}||{"title":"cli_e2e_board"}|',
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
        '{"type":"NET","ticket":31,"id":"[\\"NET\\",\\"GND\\"]"}||{}|',
        '{"type":"NET","ticket":32,"id":"[\\"NET\\",\\"USB_DP\\"]"}||{}|',
        '{"type":"POLY","ticket":40,"id":"o1"}||'
        '{"layerId":11,"width":10,"polyType":"BOARD_OUTLINE","path":["R",0,600,1200,600,0,0]}|',
        '{"type":"COMPONENT","ticket":50,"id":"c_j1"}||{"layerId":1,"x":100,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":51,"id":"a1"}||'
        '{"parentId":"c_j1","key":"Designator","value":"J1"}|',
        '{"type":"ATTR","ticket":52,"id":"a2"}||'
        '{"parentId":"c_j1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"COMPONENT","ticket":53,"id":"c_u1"}||{"layerId":1,"x":1000,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":54,"id":"a3"}||'
        '{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":55,"id":"a4"}||'
        '{"parentId":"c_u1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"PAD_NET","ticket":60,"id":"[\\"PAD_NET\\",\\"c_j1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"PAD_NET","ticket":61,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"LINE","ticket":70,"id":"l1"}||'
        '{"netName":"+3V3","layerId":1,"startX":100,"startY":300,'
        '"endX":1000,"endY":300,"width":60}|',
        '{"type":"LINE","ticket":71,"id":"l_hs"}||'
        '{"netName":"USB_DP","layerId":1,"startX":100,"startY":150,'
        '"endX":1000,"endY":150,"width":10}|',
        '{"type":"FILL","ticket":80,"id":"f_gnd1"}||'
        '{"netName":"GND","layerId":2,"fillStyle":"SOLID",'
        '"path":[[0,0,"L",450,0,450,600,0,600,0,0]]}|',
        '{"type":"FILL","ticket":81,"id":"f_gnd2"}||'
        '{"netName":"GND","layerId":2,"fillStyle":"SOLID",'
        '"path":[[650,0,"L",1200,0,1200,600,650,600,650,0]]}|',
    ]
    (pcb_dir / "board.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")
    return board_dir


@pytest.mark.integration
def test_cli_end_to_end_validate_analyze_patch_report_and_mcp(
    enable_trace_widening: object, tmp_path: Path, capsys: object
) -> None:
    pub_fixture = Path(__file__).resolve().parent / "fixtures" / "public" / "mini_4layer.eprj3"
    assert pub_fixture.is_dir()

    # 1. CLI validate on public 4-layer fixture
    assert cli_main(["board", "validate", str(pub_fixture)]) == 0
    val_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert val_out["valid_parse"] is True
    assert val_out["copper_layers"] == 4

    # 2. CLI draft-intent directly from .eprj3 board
    intent_yaml = tmp_path / "board-intent.yaml"
    assert cli_main(["intent", "draft", str(pub_fixture), "-o", str(intent_yaml)]) == 0
    draft_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert draft_out["source_kind"] == "jlc_board"
    assert draft_out["rails_drafted"] >= 1
    assert intent_yaml.is_file()

    # Build a tiny connected .eprj3 fixture for full physics + patch + HTML report E2E
    fixture = _write_connected_eprj3(tmp_path / "connected.eprj3")

    # 3. CLI analyze (coupled electro-thermal + return-path)
    out_json = tmp_path / "analysis.json"
    assert (
        cli_main(
            [
                "power", "solve",
                str(fixture),
                "--net",
                "+3V3",
                "--source-refs",
                "J1",
                "--sink-refs",
                "U1",
                "--current",
                "2.0",
                "--dx-mm",
                "0.5",
                "--coupled",
                "--out-json",
                str(out_json),
            ]
        )
        == 0
    )
    ana_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert ana_out["max_ir_drop_mv"] > 0.0
    assert ana_out["electro_thermal"]["converged"] is True
    assert ana_out["return_path"]["total_crossings"] >= 1
    assert out_json.is_file()

    # 4. CLI patch (dry-run default)
    assert (
        cli_main(
            [
                "patch", "propose",
                str(fixture),
                "--net",
                "+3V3",
                "--source-refs",
                "J1",
                "--sink-refs",
                "U1",
                "--current",
                "2.0",
                "--dx-mm",
                "0.5",
            ]
        )
        == 0
    )
    patch_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert patch_out["dry_run"] is True
    assert patch_out["applied"] is False
    assert patch_out["apply_status"] == "dry_run_only"
    assert patch_out["proposed_count"] >= 1

    # 5. CLI report (interactive single-file offline HTML; must not fabricate after=before delta)
    out_html = tmp_path / "interactive_report.html"
    assert (
        cli_main(
            [
                "power", "heatmap",
                str(fixture),
                "--net",
                "+3V3",
                "--source-refs",
                "J1",
                "--sink-refs",
                "U1",
                "--current",
                "2.0",
                "--dx-mm",
                "0.5",
                "--coupled",
                "-o",
                str(out_html),
            ]
        )
        == 0
    )
    rep_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert Path(rep_out["output_html"]).is_file()
    html_text = out_html.read_text(encoding="utf-8")
    assert "http://" not in html_text
    assert "https://" not in html_text
    assert 'href="#before-after-panel"' not in html_text
    assert 'id="before-after-panel"' not in html_text

    # 6. MCP v2 tool dispatch + security/error envelopes
    client = McpSyncTestClient()
    assert {tool.name for tool in client.list_tools()} == STANDARD_TOOL_NAMES
    mcp_val = client.call_dict("eprjphys_board_validate", {"board_path": str(pub_fixture)})
    assert mcp_val["ok"] is True
    assert mcp_val["copper_layers"] == 4
    mcp_ana = client.call_dict(
        "eprjphys_power_solve",
        {
            "board_path": str(fixture),
            "net": "+3V3",
            "source_refs": ["J1"],
            "sink_refs": ["U1"],
            "current_a": 2.0,
            "dx_mm": 0.5,
        },
    )
    assert mcp_ana["ok"] is True
    assert mcp_ana["active_cell_count"] > 0
    mcp_patch = client.call_dict(
        "eprjphys_patch_propose",
        {
            "board_path": str(fixture),
            "net": "+3V3",
            "source_refs": ["J1"],
            "sink_refs": ["U1"],
            "current_a": 2.0,
            "dx_mm": 0.5,
        },
    )
    assert mcp_patch["ok"] is True
    assert mcp_patch["dry_run"] is True
    assert mcp_patch["applied"] is False
    mcp_rep_path = tmp_path / "mcp_report.html"
    mcp_rep = client.call_dict(
        "eprjphys_power_heatmap",
        {
            "board_path": str(fixture),
            "output_html": str(mcp_rep_path),
            "net": "+3V3",
            "source_refs": ["J1"],
            "sink_refs": ["U1"],
            "current_a": 2.0,
            "dx_mm": 0.5,
        },
    )
    assert mcp_rep["ok"] is True
    assert Path(mcp_rep["output_html"]).is_file()

    # MCP security & structured error envelopes
    bad_trav_res = client.call_tool(
        "eprjphys_power_heatmap",
        {"board_path": str(fixture), "output_html": str(tmp_path / ".." / "escape.html")},
    )
    assert bad_trav_res.is_error is True
    bad_trav = parse_call_tool_dict(bad_trav_res)
    assert bad_trav["ok"] is False
    assert "traversal" in bad_trav["message"].lower()

    bad_ext_res = client.call_tool(
        "eprjphys_intent_draft",
        {"input_path": str(fixture), "output_yaml": str(tmp_path / "evil.py")},
    )
    assert bad_ext_res.is_error is True
    bad_ext = parse_call_tool_dict(bad_ext_res)
    assert bad_ext["ok"] is False

    bad_tool_res = client.call_tool("eprjphys_nonexistent", {})
    assert bad_tool_res.is_error is True
    bad_tool = parse_call_tool_dict(bad_tool_res)
    assert bad_tool["ok"] is False
    assert bad_tool["error_code"] == "UNKNOWN_TOOL"

    # CLI clean error envelope (non-zero exit, structured stderr JSON, no raw traceback)
    capsys.readouterr()  # type: ignore[attr-defined]
    rc = cli_main(["board", "validate", str(tmp_path / "does_not_exist.eprj3")])
    assert rc == 1
    err_json = json.loads(capsys.readouterr().err)  # type: ignore[attr-defined]
    assert err_json["ok"] is False


def test_cli_mcp_scan_rails_and_patch_apply_boundaries(
    enable_trace_widening: object, tmp_path: Path, capsys: object, monkeypatch: object
) -> None:
    import importlib

    import anyio

    cli_mod = importlib.import_module("eprjphys.cli.main")
    from eprjphys.mcp import server as mcp_server_mod

    fixture = _write_connected_eprj3(tmp_path / "cli_phase1.eprj3")

    # 1. `eprjphys scan-rails` returns ranked rail health summary.
    assert cli_main(["power", "scan", str(fixture), "--dx-mm", "0.5"]) == 0
    scan_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert scan_out["scanned_count"] >= 1
    assert scan_out["rails"][0]["rank"] == 1
    assert scan_out["rails"][0]["net"] == "+3V3"

    # 2. `eprjphys patch --dry-run` explicitly previews without applying.
    assert (
        cli_main(
            [
                "patch", "propose",
                str(fixture),
                "--net",
                "+3V3",
                "--source-refs",
                "J1",
                "--sink-refs",
                "U1",
                "--current",
                "2.0",
                "--dry-run",
            ]
        )
        == 0
    )
    dry_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert dry_out["dry_run"] is True
    assert dry_out["apply_status"] == "dry_run_only"

    # A missing editor must fail explicitly without contacting any installed editor.
    from types import SimpleNamespace

    offline_cli = lambda: SimpleNamespace(  # noqa: E731
        available=False, meets_minimum=False, note="editor offline"
    )
    monkeypatch.setattr("eprjphys.pipeline.inspect_lceda_cli", offline_cli)  # type: ignore[attr-defined]
    monkeypatch.setattr(  # type: ignore[attr-defined]
        "eprjphys.orchestration.patch_apply.inspect_lceda_cli", offline_cli
    )
    assert (
        cli_main(
            [
                "patch", "propose",
                str(fixture),
                "--net",
                "+3V3",
                "--source-refs",
                "J1",
                "--sink-refs",
                "U1",
                "--current",
                "2.0",
                "--apply",
            ]
        )
        == 1
    )
    apply_out = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert apply_out["dry_run"] is False
    assert apply_out["apply_status"] == "blocked_cli_unavailable"

    # 4. `eprjphys mcp standalone` dispatches to run_standalone_stdio with canonical v2 flags.
    called: list[dict[str, object]] = []

    def _fake_standalone_stdio(
        *,
        profile: str = "standard",
        enable_unsafe: bool = False,
        dynamic_toolsets: bool = False,
    ) -> int:
        called.append(
            {
                "profile": profile,
                "enable_unsafe": enable_unsafe,
                "dynamic_toolsets": dynamic_toolsets,
            }
        )
        return 0

    monkeypatch.setattr(  # type: ignore[attr-defined]
        cli_mod, "run_standalone_stdio", _fake_standalone_stdio
    )
    assert cli_main(["mcp", "standalone", "--enable-unsafe", "--dynamic-toolsets"]) == 0
    assert called == [
        {"profile": "standard", "enable_unsafe": True, "dynamic_toolsets": True}
    ]

    # 5. Standalone MCP v2 NDJSON stdio round-trip over `run_standalone_stdio_async`.
    req_lines = [
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "cli-smoke", "version": "1.0"},
                },
            }
        )
        + "\n",
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n",
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}) + "\n",
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}) + "\n",
    ]
    out_chunks: list[str] = []

    async def _drive_stdio() -> int:
        got_all = anyio.Event()

        class _AsyncStdin:
            def __aiter__(self) -> _AsyncStdin:
                self._idx = 0
                return self

            async def __anext__(self) -> str:
                if self._idx < len(req_lines):
                    line = req_lines[self._idx]
                    self._idx += 1
                    return line
                await got_all.wait()
                raise StopAsyncIteration

        class _AsyncStdout:
            async def write(self, data: str) -> int:
                out_chunks.append(data)
                joined = "".join(out_chunks)
                if sum(1 for ln in joined.splitlines() if ln.strip()) >= 3:
                    got_all.set()
                return len(data)

            async def flush(self) -> None:
                return None

        return await mcp_server_mod.run_standalone_stdio_async(
            dynamic_toolsets=False,
            stdin=_AsyncStdin(),  # type: ignore[arg-type]
            stdout=_AsyncStdout(),  # type: ignore[arg-type]
        )

    assert anyio.run(_drive_stdio) == 0
    lines = [ln for ln in "".join(out_chunks).splitlines() if ln.strip()]
    assert len(lines) == 3
    by_id = {obj["id"]: obj for obj in (json.loads(ln) for ln in lines)}
    assert "serverInfo" in by_id[1]["result"]
    assert by_id[2]["result"] == {}
    assert {tool["name"] for tool in by_id[3]["result"]["tools"]} == STANDARD_TOOL_NAMES
