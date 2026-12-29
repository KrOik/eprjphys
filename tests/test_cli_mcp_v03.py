"""Tests for V0.3 CLI (`signal impedance`, `board diff`) & matching MCP tools."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import STANDARD_TOOL_NAMES, McpSyncTestClient, parse_call_tool_dict
from eprjphys import pipeline
from eprjphys.cli.main import main as cli_main
from eprjphys.services import board_service, signal_service


def _write_jlc_board(
    board_dir: Path,
    *,
    title: str = "v03_jlc_board",
    power_trace_width_mil: float = 40.0,
    usb_width_mil: float = 10.0,
    usb_gap_center_mil: float = 16.0,
) -> Path:
    """Create a self-contained 4-layer JLC .eprj3 board with +3V3 rail and USB diff pair."""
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

    usb_dm_y = 150.0 + usb_gap_center_mil
    pcb_lines = [
        '{"type":"DOCHEAD","ticket":10}||{"docType":"PCB","uuid":"pcb_v03","editVersion":"4.1.126"}|',
        f'{{"type":"META","ticket":11,"id":"META"}}||{{"title":"{title}"}}|',
        '{"type":"LAYER","ticket":12,"id":"[\\"LAYER\\",1]"}||'
        '{"layerId":1,"layerType":"TOP","layerName":"TopLayer","use":true}|',
        '{"type":"LAYER","ticket":13,"id":"[\\"LAYER\\",15]"}||'
        '{"layerId":15,"layerType":"INNER","layerName":"Inner1_GND","use":true}|',
        '{"type":"LAYER","ticket":14,"id":"[\\"LAYER\\",16]"}||'
        '{"layerId":16,"layerType":"INNER","layerName":"Inner2_PWR","use":true}|',
        '{"type":"LAYER","ticket":15,"id":"[\\"LAYER\\",2]"}||'
        '{"layerId":2,"layerType":"BOTTOM","layerName":"BottomLayer","use":true}|',
        '{"type":"LAYER","ticket":16,"id":"[\\"LAYER\\",11]"}||'
        '{"layerId":11,"layerType":"OUTLINE","layerName":"BoardOutline","use":true}|',
        '{"type":"LAYER_PHYS","ticket":20,"id":"[\\"LAYER_PHYS\\",1]"}||'
        '{"thickness":1.378,"material":"","permittivity":0,"zIndex":1000}|',
        '{"type":"LAYER_PHYS","ticket":21,"id":"[\\"LAYER_PHYS\\",361]"}||'
        '{"thickness":7.874,"material":"FR4","permittivity":4.4,"zIndex":1001}|',
        '{"type":"LAYER_PHYS","ticket":22,"id":"[\\"LAYER_PHYS\\",15]"}||'
        '{"thickness":0.689,"material":"","permittivity":0,"zIndex":1002}|',
        '{"type":"LAYER_PHYS","ticket":23,"id":"[\\"LAYER_PHYS\\",362]"}||'
        '{"thickness":42.0,"material":"FR4","permittivity":4.5,"zIndex":1003}|',
        '{"type":"LAYER_PHYS","ticket":24,"id":"[\\"LAYER_PHYS\\",16]"}||'
        '{"thickness":0.689,"material":"","permittivity":0,"zIndex":1004}|',
        '{"type":"LAYER_PHYS","ticket":25,"id":"[\\"LAYER_PHYS\\",363]"}||'
        '{"thickness":7.874,"material":"FR4","permittivity":4.4,"zIndex":1005}|',
        '{"type":"LAYER_PHYS","ticket":26,"id":"[\\"LAYER_PHYS\\",2]"}||'
        '{"thickness":1.378,"material":"","permittivity":0,"zIndex":1006}|',
        '{"type":"NET","ticket":30,"id":"[\\"NET\\",\\"+3V3\\"]"}||{}|',
        '{"type":"NET","ticket":31,"id":"[\\"NET\\",\\"GND\\"]"}||{}|',
        '{"type":"NET","ticket":32,"id":"[\\"NET\\",\\"USB_DP\\"]"}||{}|',
        '{"type":"NET","ticket":33,"id":"[\\"NET\\",\\"USB_DM\\"]"}||{}|',
        '{"type":"NET","ticket":34,"id":"[\\"NET\\",\\"SPI_CLK\\"]"}||{}|',
        '{"type":"POLY","ticket":40,"id":"o1"}||'
        '{"layerId":11,"width":10,"polyType":"BOARD_OUTLINE","path":["R",0,600,1200,600,0,0]}|',
        '{"type":"COMPONENT","ticket":50,"id":"c_j1"}||{"layerId":1,"x":100,"y":400,"angle":0}|',
        '{"type":"ATTR","ticket":51,"id":"a1"}||{"parentId":"c_j1","key":"Designator","value":"J1"}|',
        '{"type":"ATTR","ticket":52,"id":"a2"}||{"parentId":"c_j1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"COMPONENT","ticket":53,"id":"c_u1"}||{"layerId":1,"x":1000,"y":400,"angle":0}|',
        '{"type":"ATTR","ticket":54,"id":"a3"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":55,"id":"a4"}||{"parentId":"c_u1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"PAD_NET","ticket":60,"id":"[\\"PAD_NET\\",\\"c_j1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"PAD_NET","ticket":61,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"LINE","ticket":70,"id":"l_pwr"}||'
        f'{{"netName":"+3V3","layerId":1,"startX":100,"startY":400,'
        f'"endX":1000,"endY":400,"width":{power_trace_width_mil}}}|',
        '{"type":"LINE","ticket":71,"id":"l_dp"}||'
        f'{{"netName":"USB_DP","layerId":1,"startX":100,"startY":150,'
        f'"endX":1000,"endY":150,"width":{usb_width_mil}}}|',
        '{"type":"LINE","ticket":72,"id":"l_dm"}||'
        f'{{"netName":"USB_DM","layerId":1,"startX":100,"startY":{usb_dm_y},'
        f'"endX":1000,"endY":{usb_dm_y},"width":{usb_width_mil}}}|',
        '{"type":"LINE","ticket":73,"id":"l_clk"}||'
        '{"netName":"SPI_CLK","layerId":1,"startX":100,"startY":260,'
        '"endX":1000,"endY":260,"width":14}|',
        '{"type":"FILL","ticket":80,"id":"f_gnd"}||'
        '{"netName":"GND","layerId":15,"fillStyle":"SOLID",'
        '"path":[[0,0,"L",1200,0,1200,600,0,600,0,0]]}|',
    ]
    (pcb_dir / "board.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")
    return board_dir


def _write_kicad_board(
    path: Path,
    *,
    pwr_width_mm: float = 1.0,
    clk_width_mm: float = 0.35,
    dp_width_mm: float = 0.25,
    dp_pitch_mm: float = 0.45,
) -> Path:
    """Create a 4-layer KiCad .kicad_pcb fixture with +5V rail, SPI_CLK, and USB_DP/USB_DM."""
    dm_y = 6.0 + dp_pitch_mm
    text = f"""
(kicad_pcb (version 20240108) (generator "pcbnew") (generator_version "8.0")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (1 "In1.Cu" power)
    (2 "In2.Cu" power)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "prepreg") (thickness 0.2) (material "FR4") (epsilon_r 4.4))
      (layer "In1.Cu" (type "copper") (thickness 0.0175))
      (layer "dielectric 2" (type "core") (thickness 1.065) (material "FR4") (epsilon_r 4.5))
      (layer "In2.Cu" (type "copper") (thickness 0.0175))
      (layer "dielectric 3" (type "prepreg") (thickness 0.2) (material "FR4") (epsilon_r 4.4))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "+5V")
  (net 2 "GND")
  (net 3 "USB_DP")
  (net 4 "USB_DM")
  (net 5 "SPI_CLK")
  (footprint "Connector:Pad_2x2" (layer "F.Cu") (at 2 14)
    (property "Reference" "J1")
    (property "Value" "PWR_IN")
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu" "F.Mask") (net 1 "+5V"))
  )
  (footprint "Package:Load_2x2" (layer "F.Cu") (at 28 14)
    (property "Reference" "U1")
    (property "Value" "LOAD")
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu" "F.Mask") (net 1 "+5V"))
  )
  (segment (start 2 14) (end 28 14) (width {pwr_width_mm}) (layer "F.Cu") (net 1))
  (segment (start 2 6) (end 28 6) (width {dp_width_mm}) (layer "F.Cu") (net 3))
  (segment (start 2 {dm_y}) (end 28 {dm_y}) (width {dp_width_mm}) (layer "F.Cu") (net 4))
  (segment (start 2 10) (end 28 10) (width {clk_width_mm}) (layer "F.Cu") (net 5))
  (zone (net 2) (net_name "GND") (layer "In1.Cu")
    (polygon (pts (xy 0 0) (xy 30 0) (xy 30 20) (xy 0 20)))
    (filled_polygon (layer "In1.Cu")
      (pts (xy 0.2 0.2) (xy 29.8 0.2) (xy 29.8 19.8) (xy 0.2 19.8)))
  )
  (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts") (width 0.1))
)
"""
    path.write_text(text.strip() + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 1. CLI `impedance` (JLC + KiCad)
# ---------------------------------------------------------------------------


def test_cli_impedance_jlc_and_kicad(tmp_path: Path, capsys: Any) -> None:
    jlc_board = _write_jlc_board(tmp_path / "jlc_imp.eprj3")
    out_json = tmp_path / "imp_jlc.json"

    rc = cli_main(
        [
            "signal", "impedance",
            str(jlc_board),
            "--er",
            "4.2",
            "--target-ohm",
            "50.0",
            "--tol-pct",
            "10.0",
            "--max-skew-ps",
            "15.0",
            "--limit",
            "10",
            "--out-json",
            str(out_json),
        ]
    )
    assert rc == 0
    raw = capsys.readouterr().out
    assert len(raw.strip().splitlines()) == 1
    payload = json.loads(raw)
    assert payload["scanned_nets_count"] >= 3
    assert any(d["pair_name"] == "USB" for d in payload["diff_pairs"])
    assert any(s["net"] == "SPI_CLK" for s in payload["single_ended"])
    assert out_json.is_file()
    assert json.loads(out_json.read_text(encoding="utf-8"))["scanned_nets_count"] >= 3

    # Explicit --nets filter + --pretty on KiCad board.
    kicad_board = _write_kicad_board(tmp_path / "demo.kicad_pcb")
    rc_k = cli_main(
        [
            "signal", "impedance",
            str(kicad_board),
            "--nets",
            "USB_DP,USB_DM,SPI_CLK",
            "--pretty",
        ]
    )
    assert rc_k == 0
    raw_k = capsys.readouterr().out
    assert len(raw_k.strip().splitlines()) > 1
    payload_k = json.loads(raw_k)
    assert payload_k["board"] == "demo"
    assert payload_k["scanned_nets_count"] == 3
    assert len(payload_k["diff_pairs"]) == 1
    assert payload_k["diff_pairs"][0]["target_z_diff_ohm"] == 90.0


# ---------------------------------------------------------------------------
# 2. CLI `diff` (improved vs regressed, --out-md, --fail-on-regression)
# ---------------------------------------------------------------------------


def test_cli_diff_improved_vs_regressed_and_exit_codes(tmp_path: Path, capsys: Any) -> None:
    base_board = _write_jlc_board(
        tmp_path / "rev_base.eprj3", title="rev_base", power_trace_width_mil=30.0
    )
    improved_board = _write_jlc_board(
        tmp_path / "rev_better.eprj3", title="rev_better", power_trace_width_mil=80.0
    )
    regressed_board = _write_jlc_board(
        tmp_path / "rev_worse.eprj3", title="rev_worse", power_trace_width_mil=12.0
    )

    # Improved revision with --fail-on-regression -> exit 0 + valid GFM markdown.
    out_md = tmp_path / "diff_improved.md"
    out_json = tmp_path / "diff_improved.json"
    rc_imp = cli_main(
        [
            "board", "diff",
            str(base_board),
            str(improved_board),
            "--dx-mm",
            "0.5",
            "--drop-tol-mv",
            "0.5",
            "--out-md",
            str(out_md),
            "--out-json",
            str(out_json),
            "--fail-on-regression",
        ]
    )
    assert rc_imp == 0
    imp_data = json.loads(capsys.readouterr().out)
    assert imp_data["regressed"] is False
    assert imp_data["verdict"] == "improved"
    assert imp_data["counts"]["improved"] >= 1
    assert out_md.is_file()
    md_text = out_md.read_text(encoding="utf-8")
    assert "## Board Revision Diff:" in md_text
    assert "CI gate: PASS" in md_text
    assert out_json.is_file()

    # Regressed revision with --fail-on-regression -> exit 1.
    out_md_reg = tmp_path / "diff_regressed.md"
    rc_reg = cli_main(
        [
            "board", "diff",
            str(base_board),
            str(regressed_board),
            "--dx-mm",
            "0.5",
            "--drop-tol-mv",
            "0.5",
            "--out-md",
            str(out_md_reg),
            "--fail-on-regression",
        ]
    )
    assert rc_reg == 1
    reg_data = json.loads(capsys.readouterr().out)
    assert reg_data["regressed"] is True
    assert reg_data["verdict"] == "regressed"
    assert "CI gate: FAIL" in out_md_reg.read_text(encoding="utf-8")

    # Same regressed revision WITHOUT --fail-on-regression -> exit 0.
    rc_no_fail = cli_main(
        [
            "board", "diff",
            str(base_board),
            str(regressed_board),
            "--dx-mm",
            "0.5",
            "--drop-tol-mv",
            "0.5",
            "--skip-return-path",
            "--skip-impedance",
        ]
    )
    assert rc_no_fail == 0
    no_fail_data = json.loads(capsys.readouterr().out)
    assert no_fail_data["regressed"] is True


def test_cli_diff_on_kicad_revisions(tmp_path: Path, capsys: Any) -> None:
    before_k = _write_kicad_board(tmp_path / "rev_a.kicad_pcb", pwr_width_mm=2.0)
    after_k = _write_kicad_board(tmp_path / "rev_b.kicad_pcb", pwr_width_mm=0.4)

    rc = cli_main(
        [
            "board", "diff",
            str(before_k),
            str(after_k),
            "--dx-mm",
            "0.5",
            "--drop-tol-mv",
            "0.5",
            "--fail-on-regression",
        ]
    )
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert data["regressed"] is True
    assert data["before_board"] == "rev_a"
    assert data["after_board"] == "rev_b"


# ---------------------------------------------------------------------------
# 3. MCP `eprjphys_signal_impedance` & `eprjphys_board_diff`
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_mcp_manifest_preserved_and_new_semantic_tools_exposed() -> None:
    client = McpSyncTestClient()
    tools = client.list_tools()
    assert {t.name for t in tools} == STANDARD_TOOL_NAMES
    names = {t.name for t in tools}
    assert "eprjphys_signal_impedance" in names
    assert "eprjphys_board_diff" in names
    assert "eprjphys_unsafe_check_eda_api" not in names


@pytest.mark.integration
def test_mcp_impedance_with_board_ref_reuse_and_compaction(tmp_path: Path) -> None:
    client = McpSyncTestClient()
    jlc_board = _write_jlc_board(tmp_path / "mcp_imp.eprj3")

    # Mint board_ref via eprjphys_board_validate and reuse it in eprjphys_signal_impedance.
    val = client.call_dict("eprjphys_board_validate", {"board_path": str(jlc_board)})
    assert val["ok"] is True
    board_ref = val["board_ref"]
    assert board_ref.startswith("c_")

    imp = client.call_dict(
        "eprjphys_signal_impedance",
        {"board_ref": board_ref, "se_target_ohm": 50.0, "tolerance_pct": 10.0, "limit": 10},
    )
    assert imp["ok"] is True
    assert imp["board_ref"] == board_ref
    assert imp["scanned_nets_count"] >= 3
    assert len(imp["diff_pairs"]) == 1

    # Low inline character budget triggers ArtifactResourceStore spill + JSON Pointer slicing.
    client.runtime.max_inline_chars = 512
    compact = client.call_dict(
        "eprjphys_signal_impedance",
        {"board_ref": board_ref},
        resolve_spill=False,
    )
    assert compact["ok"] is True
    assert compact["truncated"] is True
    assert compact["artifact_id"].startswith("a_")
    assert compact["resource_uri"].startswith("eprjphys://artifacts/a_")

    full_doc = client.read_resource_json(compact["resource_uri"])
    assert "passed" in full_doc
    assert "violations_count" in full_doc
    pair_slice = client.read_resource_json(f"{compact['resource_uri']}/slice/diff_pairs/0")
    assert pair_slice["pair_name"] == "USB"


@pytest.mark.integration
def test_mcp_board_diff_success_board_ref_and_path_traversal_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = McpSyncTestClient()
    before_b = _write_jlc_board(
        tmp_path / "before.eprj3", title="before", power_trace_width_mil=20.0
    )
    after_b = _write_jlc_board(
        tmp_path / "after.eprj3", title="after", power_trace_width_mil=70.0
    )
    allowed_root = tmp_path / "allowed"
    allowed_root.mkdir()
    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(allowed_root))
    out_md = allowed_root / "diff_report.md"

    # Reuse board_ref as baseline board selector.
    val = client.call_dict("eprjphys_board_validate", {"board_path": str(before_b)})
    assert val["ok"] is True

    res = client.call_dict(
        "eprjphys_board_diff",
        {
            "before_board_ref": val["board_ref"],
            "after_board_path": str(after_b),
            "dx_mm": 0.5,
            "drop_regression_tol_mv": 0.5,
            "out_markdown": str(out_md),
        },
    )
    assert res["ok"] is True
    assert res["regressed"] is False
    assert res["verdict"] == "improved"
    assert out_md.is_file()
    assert "## Board Revision Diff:" in out_md.read_text(encoding="utf-8")

    # 1. Reject path traversal ('..') on out_markdown.
    trav_raw = client.call_tool(
        "eprjphys_board_diff",
        {
            "before_board_path": str(before_b),
            "after_board_path": str(after_b),
            "out_markdown": str(allowed_root / ".." / "escape.md"),
        },
    )
    assert trav_raw.is_error is True
    trav_res = parse_call_tool_dict(trav_raw)
    assert trav_res["ok"] is False
    assert trav_res["error_code"] == "INVALID_VALUE"
    assert "traversal" in trav_res["message"].lower()

    # 2. Reject writing into .git directory.
    git_raw = client.call_tool(
        "eprjphys_board_diff",
        {
            "before_board_path": str(before_b),
            "after_board_path": str(after_b),
            "out_markdown": str(allowed_root / ".git" / "diff.md"),
        },
    )
    assert git_raw.is_error is True
    git_res = parse_call_tool_dict(git_raw)
    assert git_res["ok"] is False
    assert ".git" in git_res["message"]

    # 3. Reject disallowed file extension (.txt).
    ext_raw = client.call_tool(
        "eprjphys_board_diff",
        {
            "before_board_path": str(before_b),
            "after_board_path": str(after_b),
            "out_markdown": str(allowed_root / "diff.txt"),
        },
    )
    assert ext_raw.is_error is True
    ext_res = parse_call_tool_dict(ext_raw)
    assert ext_res["ok"] is False

    # 4. Reject output path outside allowed roots without leaking host paths.
    outside_md = tmp_path / "outside.md"
    outside_raw = client.call_tool(
        "eprjphys_board_diff",
        {
            "before_board_path": str(before_b),
            "after_board_path": str(after_b),
            "out_markdown": str(outside_md),
        },
    )
    assert outside_raw.is_error is True
    outside_res = parse_call_tool_dict(outside_raw)
    assert outside_res["ok"] is False
    assert str(allowed_root) not in outside_res["message"]
    assert not outside_md.exists()


def test_mcp_delegates_to_pipeline_hooks_when_available(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_imp(board_path: Path, **kwargs: Any) -> dict[str, Any]:
        calls.append(("impedance", {"board_path": board_path, **kwargs}))
        return {
            "board": "stub_board",
            "passed": True,
            "violations_count": 0,
            "scanned_nets_count": 1,
            "single_ended": [],
            "diff_pairs": [],
        }

    def fake_diff(before_board_path: Path, after_board_path: Path, **kwargs: Any) -> dict[str, Any]:
        calls.append(
            (
                "diff",
                {
                    "before_board_path": before_board_path,
                    "after_board_path": after_board_path,
                    **kwargs,
                },
            )
        )
        return {
            "before_board": "b1",
            "after_board": "b2",
            "verdict": "unchanged",
            "regressed": False,
            "counts": {
                "matched": 1,
                "added": 0,
                "removed": 0,
                "improved": 0,
                "regressed": 0,
                "unchanged": 1,
            },
        }

    monkeypatch.setattr(pipeline, "run_impedance_scan", fake_imp, raising=False)
    monkeypatch.setattr(pipeline, "run_board_diff", fake_diff, raising=False)

    b1 = tmp_path / "b1.eprj3"
    b2 = tmp_path / "b2.eprj3"
    imp_res = signal_service.run_impedance(b1, nets=["USB_DP"], default_er=4.5, top_n=5)
    assert imp_res["board"] == "stub_board"

    diff_res = board_service.run_board_diff(b1, b2, include_impedance=False, top_n=8)
    assert diff_res["verdict"] == "unchanged"
    assert [c[0] for c in calls] == ["impedance", "diff"]
    assert calls[0][1]["nets"] == ["USB_DP"]
    assert calls[1][1]["include_impedance"] is False


@pytest.mark.integration
def test_mcp_jsonrpc_tools_call_impedance_kicad_and_schema_error(tmp_path: Path) -> None:
    client = McpSyncTestClient()
    kicad_board = _write_kicad_board(tmp_path / "rpc_demo.kicad_pcb")

    ok_resp = client.call_tool(
        "eprjphys_signal_impedance",
        {"board_path": str(kicad_board), "limit": 5},
    )
    assert ok_resp.is_error is False
    sc = parse_call_tool_dict(ok_resp)
    assert sc["ok"] is True
    assert sc["board"] == "rpc_demo"
    assert sc["board_ref"].startswith("c_")

    # Invalid unknown argument is rejected by strict Pydantic schema validation (extra='forbid').
    bad_resp = client.call_tool(
        "eprjphys_board_diff",
        {
            "before_board_path": str(kicad_board),
            "after_board_path": str(kicad_board),
            "unexpected_flag": True,
        },
    )
    assert bad_resp.is_error is True
    err_payload = parse_call_tool_dict(bad_resp)
    assert err_payload["ok"] is False
    assert err_payload["error_code"] == "INVALID_ARGUMENT"
    assert "unexpected_flag" in err_payload["message"]

