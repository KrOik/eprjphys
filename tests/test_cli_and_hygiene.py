"""Smoke tests for CLI, thin MCP dispatcher, offline HTML report, and hygiene guard."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from eprjphys.adapters.jlc_eprj3 import parse_version_tuple
from eprjphys.cli.main import main as cli_main
from eprjphys.mcp.server import TOOL_MANIFEST, dispatch_tool
from eprjphys.report.summary import HotspotSummary, render_offline_html_summary


def _load_hygiene_module() -> object:
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "check_repo_hygiene.py"
    spec = importlib.util.spec_from_file_location("check_repo_hygiene", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_bench_and_draft_intent(tmp_path: Path, capsys: object) -> None:
    assert cli_main(["bench"]) == 0
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    bench_data = json.loads(captured.out)
    assert bench_data["relative_error_pct"] < 1e-4
    assert bench_data["electro_thermal_converged"] is True

    net_json = tmp_path / "netlist.json"
    net_json.write_text(json.dumps({"GND": ["U1"], "VCC_5V": ["J1", "U1"]}), encoding="utf-8")
    out_yaml = tmp_path / "power-intent.yaml"
    assert cli_main(["draft-intent", str(net_json), "-o", str(out_yaml)]) == 0
    assert out_yaml.is_file()


def test_mcp_dispatcher_and_html_report(tmp_path: Path) -> None:
    assert len(TOOL_MANIFEST) >= 2
    res = dispatch_tool("eprjphys_self_benchmark")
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
        ],
    )
    joined = "\n".join(violations)
    assert "[FORBIDDEN_DIR]" in joined
    assert "[PRIVATE_EDA]" in joined
    assert "[SENSITIVE_CONTENT]" in joined
    assert "tests/fixtures/public/sample.eprj3" not in joined
