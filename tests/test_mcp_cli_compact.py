"""Tests for KV-cache stability, compact canonical MCP/CLI serialization, and adapter hygiene."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from conftest import STANDARD_TOOL_NAMES, McpSyncTestClient, parse_call_tool_dict
from eprjphys.adapters.base import DrcIssue, DrcReport
from eprjphys.adapters.jlc_eprj3 import inspect_lceda_cli
from eprjphys.adapters.lceda_cli import (
    FormatProblem,
    FormatValidationResult,
    LcedaCliClient,
    LcedaCliTimeoutError,
    LcedaResponse,
    TransactionalPatchResult,
    diff_drc_reports,
)
from eprjphys.cli.main import main as cli_main
from eprjphys.core.payload import dumps_canonical
from eprjphys.mcp.server import create_mcp_server


def _write_connected_eprj3(board_dir: Path) -> Path:
    """Create a tiny connected 2-layer .eprj3 fixture for CLI/MCP determinism tests."""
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
        # A real two-plane transition keeps the top-N truncation case meaningful.
        '{"type":"FILL","ticket":82,"id":"top_gnd"}||'
        '{"netName":"GND","layerId":1,"fillStyle":"SOLID",'
        '"path":[[150,360,"L",430,360,430,550,150,550,150,360]]}|',
        '{"type":"VIA","ticket":83,"id":"v_usb"}||'
        '{"netName":"USB_DP","centerX":300,"centerY":450,'
        '"holeDiameter":12,"viaDiameter":24,"viaType":"NORMAL"}|',
        # A second isolated plane pair needs its own stitching via. Two
        # transitions on the same pair can share a single verified repair.
        '{"type":"FILL","ticket":84,"id":"top_gnd_right"}||'
        '{"netName":"GND","layerId":1,"fillStyle":"SOLID",'
        '"path":[[750,360,"L",1030,360,1030,550,750,550,750,360]]}|',
        '{"type":"VIA","ticket":85,"id":"v_usb2"}||'
        '{"netName":"USB_DP","centerX":900,"centerY":450,'
        '"holeDiameter":12,"viaDiameter":24,"viaType":"NORMAL"}|',
    ]
    (pcb_dir / "board.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")
    return board_dir


def _proc(stdout: str, stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["lceda-pro"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


@pytest.mark.integration
def test_mcp_manifest_is_deep_frozen_canonical_and_bounded() -> None:
    srv1 = create_mcp_server()
    srv2 = create_mcp_server()
    assert srv1.catalog.tool_catalog_hash() == srv2.catalog.tool_catalog_hash()

    client = McpSyncTestClient()
    tools1 = client.list_tools()
    tools2 = client.list_tools()
    assert {t.name for t in tools1} == STANDARD_TOOL_NAMES
    assert len(tools2) == len(STANDARD_TOOL_NAMES)

    # Canonical serialization is single-line, compact, sorted, and byte-identical across calls.
    raw1 = dumps_canonical(
        [t.model_dump(by_alias=True, exclude_none=True) for t in tools1]
    )
    raw2 = dumps_canonical(
        [t.model_dump(by_alias=True, exclude_none=True) for t in tools2]
    )
    assert raw1 == raw2
    assert "\n" not in raw1
    parsed = json.loads(raw1)
    assert len(parsed) == len(STANDARD_TOOL_NAMES)

    # Mutating a serialized copy never alters the registered catalog schemas.
    parsed[0]["name"] = "mutated_copy"
    assert client.list_tools()[0].name != "mutated_copy"

    by_name = {entry["name"]: entry for entry in parsed}
    for tool_name in ("eprjphys_power_solve", "eprjphys_patch_propose", "eprjphys_power_heatmap"):
        props = by_name[tool_name]["inputSchema"]["properties"]
        assert "limit" in props
        assert "skip_return_path" in props
        assert list(props.keys()) == sorted(props.keys())
        assert "outputSchema" in by_name[tool_name]


@pytest.mark.integration
def test_mcp_error_envelopes_do_not_leak_host_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board_dir = _write_connected_eprj3(tmp_path / "board.eprj3")
    outside_root = tmp_path / "allowed"
    outside_root.mkdir()
    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(outside_root))
    escaped = tmp_path / "other" / "report.html"

    client = McpSyncTestClient()
    res = client.call_tool(
        "eprjphys_power_heatmap",
        {"board_path": str(board_dir), "output_html": str(escaped)},
    )
    assert res.is_error is True
    payload = parse_call_tool_dict(res)
    assert payload["ok"] is False
    assert payload["error_code"] == "INVALID_VALUE"
    assert str(outside_root) not in payload["message"]
    assert str(tmp_path) not in payload["message"]

    bad_res = client.call_tool("eprjphys_nonexistent", {})
    assert bad_res.is_error is True
    raw_json = bad_res.content[0].text  # type: ignore[union-attr]
    assert "\n" not in raw_json
    err_obj = json.loads(raw_json)
    assert err_obj["ok"] is False
    assert err_obj["error_code"] == "UNKNOWN_TOOL"


@pytest.mark.usefixtures("enable_trace_widening")
def test_cli_compact_default_pretty_opt_in_and_determinism(
    tmp_path: Path,
    capsys: Any,
) -> None:
    fixture = _write_connected_eprj3(tmp_path / "connected.eprj3")

    # Compact default (single-line JSON, sorted keys, R1 == R2 byte-identical).
    assert cli_main(["kit", "benchmark"]) == 0
    b1 = capsys.readouterr().out
    assert cli_main(["kit", "benchmark"]) == 0
    b2 = capsys.readouterr().out
    assert b1 == b2
    assert len(b1.strip().splitlines()) == 1
    assert list(json.loads(b1).keys()) == sorted(json.loads(b1).keys())

    # --pretty works both before and after subcommand.
    assert cli_main(["--pretty", "kit", "benchmark"]) == 0
    p1 = capsys.readouterr().out
    assert cli_main(["kit", "benchmark", "--pretty"]) == 0
    p2 = capsys.readouterr().out
    assert p1 == p2
    assert len(p1.strip().splitlines()) > 1

    # validate omits cli_format_validation when --with-cli is off.
    assert cli_main(["board", "validate", str(fixture)]) == 0
    val_raw = capsys.readouterr().out
    assert len(val_raw.strip().splitlines()) == 1
    val_obj = json.loads(val_raw)
    assert "cli_format_validation" not in val_obj
    assert val_obj["valid_parse"] is True

    # analyze: compact, R1 == R2, gated residual_norm, no dy_mm when square, no rank in lists.
    ana_args = [
        "power", "solve",
        str(fixture),
        "--engine", "local",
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
        "--limit",
        "3",
    ]
    assert cli_main(ana_args) == 0
    a1 = capsys.readouterr().out
    assert cli_main(ana_args) == 0
    a2 = capsys.readouterr().out
    assert a1 == a2
    assert len(a1.strip().splitlines()) == 1
    ana = json.loads(a1)
    assert "residual_norm" not in ana
    assert "dy_mm" not in ana
    assert "skipped_sinks" not in ana
    assert "island_count" not in ana
    crossings = {c["kind"]: c for c in ana["return_path"]["top_crossings"]}
    assert crossings["split_crossing"]["suggested_stitching_via_mm"] is None
    transitions = [
        c for c in ana["return_path"]["top_crossings"] if c["kind"] == "layer_transition"
    ]
    assert len(transitions) == 2
    for transition in transitions:
        assert transition["suggested_stitching_via_mm"]
        assert "after" not in transition.get("local_return", {})
    assert len(ana["top_hotspots"]) <= 3
    for hs in ana["top_hotspots"]:
        assert "rank" not in hs
    for th in ana["electro_thermal"]["top_thermal_hotspots"]:
        assert "rank" not in th

    # report: compact headline KPIs only (no duplicated top_hotspots / top_crossings arrays).
    out_html = tmp_path / "rep.html"
    rep_args = [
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
    assert cli_main(rep_args) == 0
    r1 = capsys.readouterr().out
    assert cli_main(rep_args) == 0
    r2 = capsys.readouterr().out
    assert r1 == r2
    rep = json.loads(r1)
    assert "top_hotspots" not in rep
    assert "top_crossings" not in rep
    assert rep["max_ir_drop_mv"] > 0
    assert Path(rep["output_html"]).is_file()

    # patch --limit bounds patches and emits patches_omitted when truncated.
    patch_args = [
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
        "--limit",
        "1",
    ]
    assert cli_main(patch_args) == 0
    pt1 = capsys.readouterr().out
    assert cli_main(patch_args) == 0
    pt2 = capsys.readouterr().out
    assert pt1 == pt2
    pt = json.loads(pt1)
    assert pt["dry_run"] is True
    assert pt["applied"] is False
    assert pt["apply_status"] == "dry_run_only"
    assert pt["proposed_count"] >= 2
    assert len(pt["patches"]) == 1
    assert pt["patches_omitted"] == pt["proposed_count"] - 1
    (repair,) = pt["patches"]
    assert repair["kind"] == "add_stitching_via"
    assert cli_main([*patch_args[:-1], "10"]) == 0
    full = json.loads(capsys.readouterr().out)
    assert full["patches"][:1] == pt["patches"]
    assert sorted(
        [p["params"][k] for k in ("x_mm", "y_mm")]
        for p in full["patches"] if p["kind"] == "add_stitching_via"
    ) == sorted(c["suggested_stitching_via_mm"] for c in transitions)

    # CLI error envelope is compact single-line JSON and sanitizes temp prefix.
    rc = cli_main(["board", "validate", str(tmp_path / "missing_board.eprj3")])
    assert rc == 1
    err_raw = capsys.readouterr().err
    assert len(err_raw.strip().splitlines()) == 1
    err = json.loads(err_raw)
    assert err["ok"] is False
    assert str(tmp_path) not in err["error"]


def test_validate_with_cli_uses_fmt_ok_and_bounds_problems(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    fixture = _write_connected_eprj3(tmp_path / "cli_val.eprj3")
    captured_max_problems: list[int | None] = []

    def fake_validate_format(
        self: LcedaCliClient,
        file_path: Path,
        *,
        lenient: bool = False,
        no_schema: bool = False,
        max_problems: int | None = None,
    ) -> FormatValidationResult:
        captured_max_problems.append(max_problems)
        return FormatValidationResult(
            ok=False,
            file_path=file_path,
            error_count=12,
            warning_count=1,
            problems=[
                FormatProblem(
                    severity="error",
                    code=f"E{i:02d}",
                    message=f"Problem {i}",
                    file_line=i + 1,
                )
                for i in range(12)
            ],
        )

    monkeypatch.setattr(LcedaCliClient, "validate_format", fake_validate_format)
    rc = cli_main(["board", "validate", str(fixture), "--with-cli"])
    assert rc == 1
    assert captured_max_problems == [10]
    out = json.loads(capsys.readouterr().out)
    cli_val = out["cli_format_validation"]
    assert cli_val["ok"] is False
    assert cli_val["error_count"] == 12
    assert len(cli_val["problems"]) == 10
    assert cli_val["problems_omitted"] == 2


def test_inspect_lceda_cli_handles_41126_help_and_ignores_json_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("eprjphys.adapters.jlc_eprj3.shutil.which", lambda _: "/usr/bin/lceda-pro")

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[1] == "--help":
            return _proc("JLCEDA Pro 4.1.126.e878aa07\n\nUsage:\n  lceda-pro <command>\n")
        return _proc('{"ok":false,"error":{"code":"UNKNOWN_FLAG","message":"bad"}}', returncode=1)

    monkeypatch.setattr("eprjphys.adapters.jlc_eprj3.subprocess.run", fake_run)
    status = inspect_lceda_cli()
    assert status.available is True
    assert status.version_text == "4.1.126"
    assert status.meets_minimum is True
    assert status.note == "ready"


def test_lceda_cli_canonical_drc_sorting_quantization_and_compact_dicts(tmp_path: Path) -> None:
    recorded_cmds: list[list[str]] = []

    def fake_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded_cmds.append(list(cmd))
        return _proc(
            json.dumps(
                {
                    "ok": True,
                    "value": {
                        "state": "failed",
                        "failedItems": 0,
                        "violations": [
                            {
                                "ruleName": "Width",
                                "layerIds": [15, 1],
                                "position": {"x": 100.0, "y": 200.0},
                                "explanation": "Trace too thin",
                            },
                            {
                                "ruleName": "Clearance",
                                "layerIds": [2, 1],
                                "position": {"x": 50.0, "y": 60.0},
                                "explanation": "Pad too close",
                            },
                        ],
                    },
                    "durationMs": 87.5,
                    "logs": ["ok"],
                }
            )
        )

    client = LcedaCliClient(runner=fake_runner)
    drc = client.run_detailed_drc("sess-1")
    # Sorted canonically by rule/layer/coords; layerIds sorted numerically; coords quantized 6 dec.
    assert [i.rule for i in drc.issues] == ["Clearance", "Width"]
    assert drc.issues[0].layer == "1,2"
    assert drc.issues[1].layer == "1,15"
    assert drc.issues[0].x_mm == 1.27
    assert drc.issues[0].y_mm == 1.524

    # invoke() serializes --args compactly with sorted keys.
    client.invoke("sess-1", "test.api", args={"z": 1, "a": 2})
    args_idx = recorded_cmds[-1].index("--args")
    assert recorded_cmds[-1][args_idx + 1] == '{"a":2,"z":1}'

    # diff_drc_reports returns deterministically sorted new_issues.
    base = DrcReport(passed=True, issues=[])
    after = DrcReport(
        passed=False,
        issues=[
            DrcIssue(rule="ZRule", severity="error", message="b", x_mm=2.0, y_mm=2.0, layer="1"),
            DrcIssue(rule="ARule", severity="error", message="a", x_mm=1.0, y_mm=1.0, layer="1"),
        ],
    )
    diff = diff_drc_reports(base, after)
    assert [i.rule for i in diff] == ["ARule", "ZRule"]

    # LcedaResponse.to_compact_dict excludes volatile duration_ms and raw_stdout.
    resp = LcedaResponse(
        ok=True,
        value={"count": 2, "durationMs": 99.1},
        duration_ms=42.3,
        raw_stdout='{"huge": "blob"}',
    )
    c_resp = resp.to_compact_dict()
    assert "duration_ms" not in c_resp
    assert "raw_stdout" not in c_resp
    assert "durationMs" not in c_resp["value"]

    # TransactionalPatchResult.to_compact_dict bounds new_drc_issues and drops default zeros.
    tx = TransactionalPatchResult(
        patch_id="p1",
        status="rolled_back",
        baseline_drc_errors=0,
        after_drc_errors=3,
        new_drc_issues=[
            DrcIssue(rule=f"R{i}", severity="error", message=f"m{i}", x_mm=float(i), y_mm=0.0)
            for i in range(3)
        ],
        rollback_verified=True,
        message=f"Failed at {tmp_path}/board.epcb2",
    )
    c_tx = tx.to_compact_dict(top_n=2)
    assert len(c_tx["new_drc_issues"]) == 2
    assert c_tx["new_drc_issues_omitted"] == 1
    assert "baseline_drc_errors" not in c_tx
    assert str(tmp_path) not in c_tx["message"]

    # Timeout error sanitizes random temp lceda_invoke_*.js paths.
    def timeout_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=1.0)

    long_code = "return 1; " * 900
    with pytest.raises(LcedaCliTimeoutError) as exc_info:
        LcedaCliClient(runner=timeout_runner, timeout_s=1.0).invoke("s1", "x", code=long_code)
    assert "lceda_invoke_<tmp>.js" in str(exc_info.value)


def test_skill_md_is_concise_and_covers_all_surfaces() -> None:
    skill_path = Path(__file__).resolve().parents[1] / "skills" / "eprjphys" / "SKILL.md"
    text = skill_path.read_text(encoding="utf-8")
    # Concise, high-signal agent skill reference (< 3000 approx tokens).
    assert len(text) / 4.0 < 3000.0
    for token in (
        "kit info",
        "kit doctor",
        "kit benchmark",
        "board validate",
        "intent draft",
        "power scan",
        "power solve",
        "patch propose",
        "--dry-run",
        "--apply",
        "power heatmap",
        "daemon run",
        "daemon start",
        "eprjphys mcp stdio",
        "eprjphys mcp standalone",
        "eprjphys mcp serve-http",
        "plan run",
        "kit timing",
        "eprjphys_power_scan",
        "eprjphys_power_solve",
        "eprjphys_patch_preview",
        "eprjphys_patch_propose",
        "eprjphys_patch_compare",
        "eprjphys_intent_read",
        "eprjphys_intent_update",
        "eprjphys://artifacts/{artifact_id}",
        "resources/read",
        "power-intent.yaml",
        "source_refs",
        "sink_currents",
        "sink_weights",
        "dissipation_w",
        "include_loop_gnd",
        "roi_zoom",
        "--limit",
        "--pretty",
        "PatchGate",
    ):
        assert token in text, f"Missing expected token in SKILL.md: {token}"
