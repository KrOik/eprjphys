"""v0.3 tests: offline HTML report SI/parse-warning sections & JLC panel impedance/widen UX."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from eprjphys.report.html_report import (
    DiffPairTableRow,
    HtmlReportData,
    ImpedanceTableRow,
    render_interactive_html_report,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
IFRAME_HTML = REPO_ROOT / "jlc-extension" / "iframe" / "index.html"

XSS = "<script>alert(1)</script>"


def _si_report_data(*, reverse: bool = False) -> HtmlReportData:
    se_rows = [
        ImpedanceTableRow(
            net="CLK_100M",
            layer="TopLayer",
            topology="microstrip",
            width_mm=0.2,
            z0_ohm=50.6,
            target_z0_ohm=50.0,
            deviation_pct=1.2,
            length_mm=42.5,
            delay_ps=245.3,
            passed=True,
        ),
        ImpedanceTableRow(
            net=f"DDR_DQ0{XSS}",
            layer="Inner1",
            topology="stripline",
            width_mm=0.1,
            z0_ohm=61.0,
            target_z0_ohm=50.0,
            deviation_pct=22.0,
            length_mm=18.0,
            delay_ps=120.0,
            passed=False,
            max_step_ohm=9.5,
            note=f"neck-down {XSS}",
        ),
    ]
    dp_rows = [
        DiffPairTableRow(
            pair_name="USB_D",
            pos_net="USB_DP",
            neg_net="USB_DM",
            layer="TopLayer",
            width_mm=0.15,
            gap_mm=0.15,
            z_diff_ohm=91.0,
            target_z_diff_ohm=90.0,
            deviation_pct=1.1,
            length_skew_mm=0.12,
            delay_skew_ps=0.8,
        ),
        DiffPairTableRow(
            pair_name=f"PCIE_TX{XSS}",
            pos_net="PCIE_TX_P",
            neg_net="PCIE_TX_N",
            layer="BottomLayer",
            width_mm=0.12,
            gap_mm=0.2,
            z_diff_ohm=112.0,
            target_z_diff_ohm=85.0,
            deviation_pct=31.8,
            length_skew_mm=4.0,
            delay_skew_ps=24.0,
            max_skew_ps=5.0,
            passed=False,
            note="skew exceeds budget",
        ),
    ]
    if reverse:
        se_rows.reverse()
        dp_rows.reverse()
    return HtmlReportData(
        board_name="si_board",
        impedance_rows=se_rows,
        diff_pair_rows=dp_rows,
        parse_warnings=[
            "Pour region 'GND' has ambiguous units (mil vs mm); assumed mil.",
            f"KiCad zone unfilled: {XSS}",
        ],
    )


def test_report_si_section_and_parse_warnings_render() -> None:
    doc = render_interactive_html_report(_si_report_data())

    assert '<html lang="zh-CN" data-theme="dark"' in doc
    assert 'id="si-impedance-panel"' in doc
    assert "高速阻抗与差分等长预检" in doc
    assert "SI Impedance &amp; Diff-Pair Skew" not in doc
    assert 'id="si-impedance-table"' in doc
    assert 'id="si-diffpair-table"' in doc
    assert 'id="parse-warnings-panel"' in doc
    assert "<strong>解析告警</strong>" in doc
    assert "Parse Warnings" not in doc
    assert '<span class="badge warn">2</span>' in doc

    # Z0 / Zdiff vs target, deviation, skew
    assert "<strong>50.6</strong> / 50.0 &Omega;" in doc
    assert "<strong>112.0</strong> / 85.0 &Omega;" in doc
    assert '<span class="badge bad">+22.0%</span>' in doc
    assert '<span class="badge good">+1.2%</span>' in doc
    assert "245.3 ps" in doc
    assert "4.000 mm" in doc
    assert '<span class="badge bad">24.0 ps</span>' in doc
    assert '<span class="badge good">0.8 ps</span>' in doc
    assert "单端：1/2 通过" in doc
    assert "差分对：1/2 通过" in doc
    assert doc.count('<span class="badge good">通过</span>') == 2
    assert doc.count('<span class="badge bad">超差</span>') == 2

    # Parse warning banner sits above the heatmap panel
    assert doc.index('id="parse-warnings-panel"') < doc.index('id="heatmap-panel"')

    # XSS: every user-supplied string is escaped
    assert XSS not in doc
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in doc
    assert len(re.findall(r"<script\b", doc)) == 2  # embedded JSON + inline app script only

    # Strict offline guarantee
    assert "http://" not in doc.lower()
    assert "https://" not in doc.lower()


@pytest.mark.node
def test_report_si_rendering_is_deterministic_and_js_valid() -> None:
    doc_a = render_interactive_html_report(_si_report_data())
    doc_b = render_interactive_html_report(_si_report_data(reverse=True))
    assert doc_a == doc_b, "SI report must be byte-identical regardless of input order"
    # Failing rows are listed first for fast scanning
    assert doc_a.index("DDR_DQ0") < doc_a.index("CLK_100M")
    assert doc_a.index("PCIE_TX") < doc_a.index("USB_D</strong>")

    if shutil.which("node"):
        scripts = re.findall(r"<script>(.*?)</script>", doc_a, flags=re.S)
        assert len(scripts) == 1
        proc = subprocess.run(
            ["node", "-e", "new Function(require('fs').readFileSync(0, 'utf8'));"],
            input=scripts[0],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
        assert proc.returncode == 0, f"Generated report JS syntax error: {proc.stderr}"


def test_report_non_finite_si_values_render_na() -> None:
    row = ImpedanceTableRow(
        net="N",
        layer="TopLayer",
        topology="microstrip",
        width_mm=0.2,
        z0_ohm=float("nan"),
        target_z0_ohm=50.0,
        deviation_pct=float("inf"),
        length_mm=1.0,
        delay_ps=2.0,
        passed=False,
    )
    doc = render_interactive_html_report(HtmlReportData(board_name="b", impedance_rows=[row]))
    assert "<strong>N/A</strong> / 50.0 &Omega;" in doc
    assert "N/A%" in doc
    assert "未检测到差分对。" in doc
    assert "nan" not in doc.split('id="si-impedance-panel"')[1].split("</section>")[0].lower()


def test_report_si_topology_labels_and_empty_subtable_tools() -> None:
    expected_labels = [
        ("microstrip", "微带线"),
        ("coated_microstrip", "涂覆微带线"),
        ("stripline", "带状线"),
        ("asymmetric_stripline", "非对称带状线"),
        ("cpwg", "共面波导 (CPWG)"),
        ("embedded_cpwg", "嵌入式共面波导"),
        ("CUSTOM_TOPO<script>", "CUSTOM_TOPO&lt;script&gt;"),
    ]
    se_rows = [
        ImpedanceTableRow(
            net=f"NET_{i}",
            layer="TopLayer",
            topology=topo,
            width_mm=0.2,
            z0_ohm=50.0,
            target_z0_ohm=50.0,
            deviation_pct=0.0,
            length_mm=10.0,
            delay_ps=60.0,
            passed=True,
        )
        for i, (topo, _) in enumerate(expected_labels)
    ]
    doc_se_only = render_interactive_html_report(
        HtmlReportData(board_name="si_topo", impedance_rows=se_rows, diff_pair_rows=[])
    )
    si_section = doc_se_only.split('id="si-impedance-panel"', 1)[1].split("</section>", 1)[0]
    for raw_topo, label in expected_labels:
        assert f"<td>{label}</td>" in si_section
        if raw_topo != "CUSTOM_TOPO<script>":
            assert f"<td>{raw_topo}</td>" not in si_section
    assert "<script>" not in si_section
    assert 'data-filter-table="si-impedance-table"' in si_section
    assert 'data-filter-table="si-diffpair-table"' not in si_section

    dp_only = render_interactive_html_report(
        HtmlReportData(
            board_name="si_dp_only",
            impedance_rows=[],
            diff_pair_rows=_si_report_data().diff_pair_rows,
        )
    )
    dp_section = dp_only.split('id="si-impedance-panel"', 1)[1].split("</section>", 1)[0]
    assert 'data-filter-table="si-impedance-table"' not in dp_section
    assert 'data-filter-table="si-diffpair-table"' in dp_section


def test_report_backward_compatible_without_v03_fields() -> None:
    doc = render_interactive_html_report(HtmlReportData(board_name="legacy"))
    assert 'id="si-impedance-panel"' not in doc
    assert 'id="parse-warnings-panel"' not in doc
    assert "解析告警" not in doc
    assert 'id="heatmap-panel"' in doc
    assert 'id="modeling-boundary-disclaimer"' in doc
    # Blank warnings are ignored
    doc_blank = render_interactive_html_report(
        HtmlReportData(board_name="legacy", parse_warnings=["", "   "])
    )
    assert 'id="parse-warnings-panel"' not in doc_blank
    # Dataclass defaults
    dp = DiffPairTableRow("p", "a", "b", "L", 0.1, 0.1, 90.0, 90.0, 0.0, 0.0, 0.0)
    assert dp.max_skew_ps == 15.0 and dp.passed is True and dp.note == ""
    se = ImpedanceTableRow("n", "L", "microstrip", 0.1, 50.0, 50.0, 0.0, 1.0, 1.0, True)
    assert se.max_step_ohm == 0.0 and se.note == ""


# ---------------------------------------------------------------------------
# JLC extension iframe panel
# ---------------------------------------------------------------------------


def _iframe_script() -> str:
    html_text = IFRAME_HTML.read_text(encoding="utf-8")
    blocks = [m.group(1) for m in re.finditer(r"<script\b[^>]*>([\s\S]*?)</script>", html_text)]
    assert blocks
    return "\n".join(blocks)


def test_iframe_v03_static_contract() -> None:
    html_text = IFRAME_HTML.read_text(encoding="utf-8")

    # New impedance inspector tab
    assert 'data-rtab="impedance"' in html_text
    assert 'id="tabCntImpedance"' in html_text
    assert "阻抗与差分" in html_text
    for token in (
        "single_ended_checks",
        "diff_pair_checks",
        "worst_point_mm",
        "renderImpedanceTab",
        "updateImpedanceTabBadge",
    ):
        assert token in html_text, f"Missing impedance token: {token}"

    # Parse warnings strip
    for elem_id in (
        'id="parseWarningsBar"',
        'id="parseWarningsList"',
        'id="parseWarningsCount"',
        'id="btnParseWarningsDismiss"',
        'id="btnParseWarningsToggle"',
    ):
        assert elem_id in html_text, f"Missing parse-warnings element: {elem_id}"
    assert "setParseWarnings('inspect', data.parse_warnings)" in html_text
    assert "setParseWarnings('analyze'" in html_text
    assert "'<li>' + escapeHtml(w) + '</li>'" in html_text

    # widen_trace native apply consolidated in task_module.js (#102)
    task_module_text = (
        IFRAME_HTML.parents[1] / "task_module.js"
    ).read_text(encoding="utf-8")
    assert "widen_trace" in html_text
    assert "eda.pcb_PrimitiveLine.getAll" in task_module_text
    assert "eda.pcb_PrimitiveLine.modify" in task_module_text
    assert "applyWidenTracePatch" in task_module_text
    # The command group order is checked in native_widen.test.mjs.

    # All pre-existing tabs and IDs preserved
    for tab in ("overview", "rails", "hotspots", "vias", "splits", "patches"):
        assert f'data-rtab="{tab}"' in html_text
    for elem_id in ("tabCntOverview", "tabCntRails", "btnApplyTransaction", "btnWhatIf"):
        assert elem_id in html_text

    # Zero external runtime resource loads (offline bundle invariant)
    ext_tags = re.findall(
        r"<(?:script|link|img|iframe)\b[^>]*(?:src|href)=[\"'](https?://[^\"']+)[\"']",
        html_text,
        flags=re.I,
    )
    assert ext_tags == [], f"Forbidden external HTML resource tags: {ext_tags}"
    assert not re.search(r"@import\s+url\([\"']?https?://", html_text, flags=re.I)
    assert "window.parent.eda" not in html_text


@pytest.mark.node
def test_iframe_inline_script_node_check(tmp_path: Path) -> None:
    if not shutil.which("node"):
        pytest.skip("node binary not installed")
    tmp_js = tmp_path / "iframe_inline_v03.js"
    tmp_js.write_text(_iframe_script(), encoding="utf-8")
    proc = subprocess.run(
        ["node", "--check", str(tmp_js)],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, f"Inline JS syntax error: {proc.stderr}"


def test_report_three_tier_hierarchy_and_large_grid_performance(tmp_path: Path) -> None:

    import numpy as np

    from eprjphys.report.html_report import HotspotEntry, LayerFieldMap, ViaTableRow
    from eprjphys.report.rule_catalog import (
        RuleThresholds,
        rule_catalog_grouped,
        summarize_findings_by_group,
    )
    from eprjphys.report.summary import (
        HotspotSummary,
        build_executive_summary,
        render_offline_html_summary,
    )

    grid = np.linspace(0.0, 48.0, 120 * 120, dtype=np.float64).reshape(120, 120)
    data = HtmlReportData(
        board_name="perf_board",
        layers=[LayerFieldMap("TopLayer", 0.0, 100.0, 0.0, 80.0, ir_drop_mv=grid)],
        hotspots=[
            HotspotEntry(1, "IR-Drop", "+3V3", "TopLayer", 42.0, 31.5, 48.0, "mV", "neckdown")
        ],
        overloaded_vias=[
            ViaTableRow(
                "+3V3", 20.0, 15.0, "TopLayer", "BottomLayer", 2.4, 1.35, 22.0, "overloaded"
            )
        ],
        impedance_rows=_si_report_data().impedance_rows,
        diff_pair_rows=_si_report_data().diff_pair_rows,
        adaptive_dc={"future_unknown_field": {"v": 99}},
    )
    doc = render_interactive_html_report(data)

    # Clear 3-tier visual hierarchy: Executive Summary -> Issue Localization -> Drill-Down
    assert 'id="executive-summary-panel"' in doc
    assert 'id="report-nav"' in doc
    assert doc.index('id="executive-summary-panel"') < doc.index('id="heatmap-panel"')
    assert doc.index('id="heatmap-panel"') < doc.index('id="hotspots-panel"')
    assert "COLOR_LUT" in doc and "createImageData" in doc and "drawImage" in doc
    assert 'data-locate-x="42.0"' in doc
    assert 'data-filter-table="si-impedance-table"' in doc
    assert "http://" not in doc.lower() and "https://" not in doc.lower()
    assert len(re.findall(r"<script\b", doc)) == 2

    # Executive summary helper tolerates unknown forward fields
    exec_sum = build_executive_summary(
        board_name="perf_board",
        overloaded_via_count=1,
        unknown_future_metric=42,
    )
    assert exec_sum["verdict"] == "error" and exec_sum["critical_count"] == 1

    # Upgraded offline summary HTML includes device junctions and stays offline & XSS-safe
    summary = HotspotSummary(
        board_name="summary_board",
        max_ir_drop_mv=35.2,
        steady_temp_c=64.5,
        nominal_voltage_v=3.3,
        overall_summary=f"Summary {XSS}",
        top_findings=[f"Check U1 {XSS}"],
        device_junctions=[
            {
                "refdes": "U1",
                "layer": "TopLayer",
                "power_w": 1.2,
                "junction_temp_c": 92.4,
                "over_temp": True,
            }
        ],
    )
    out_sum = render_offline_html_summary(summary, tmp_path / "summary_v2.html")
    sum_text = out_sum.read_text(encoding="utf-8")
    assert "35.20 mV" in sum_text and "U1" in sum_text and "92.4 °C" in sum_text
    assert XSS not in sum_text
    assert "http://" not in sum_text.lower() and "https://" not in sum_text.lower()

    # Rule catalog grouping & forward-compatible threshold override tolerance
    grouped = rule_catalog_grouped()
    assert set(grouped) >= {"物理", "信号", "签核"}
    th = RuleThresholds.from_overrides(
        {"drop_warn_pct": 2.5, "unknown_future_key": 123, "temp_warn_c": "not-a-number"}
    )
    assert th.drop_warn_pct == 2.5
    agg = summarize_findings_by_group(
        [
            {"rule_code": "PHY_IR_DROP", "severity_level": "error", "extra_unknown": True},
            {"rule_code": "SI_SPLIT_CROSSING", "severity_level": "warn"},
        ]
    )
    assert agg["物理"]["error"] == 1 and agg["信号"]["warn"] == 1


@pytest.mark.node
def test_report_script_escaping_canvas_edges_and_diff_float_units() -> None:
    import numpy as np

    from eprjphys.report.board_diff import compute_board_diff, render_board_diff_markdown
    from eprjphys.report.html_report import LayerFieldMap, render_stitch_report

    evil = "</script><!--\u2028\u2029&>"
    grid = np.array([[1.0, float("nan")], [float("inf"), 2.5]], dtype=np.float64)
    doc = render_interactive_html_report(
        HtmlReportData(
            board_name=f"board{evil}",
            layers=[LayerFieldMap(f"Top{evil}", 0.0, 10.0, 0.0, 10.0, temp_rise_c=grid)],
        )
    )
    json_blob = doc.split('id="eprjphys-data" type="application/json">', 1)[1].split(
        "</script>", 1
    )[0]
    assert "</script>" not in json_blob
    assert "<!--" not in json_blob
    assert "\u2028" not in json_blob and "\u2029" not in json_blob
    parsed = json.loads(json_blob)
    assert parsed["board_name"] == f"board{evil}"

    stitch = render_stitch_report(
        {
            "board": f"stitch{evil}",
            "unserved_count": 0,
            "exempt_count": 0,
            "uncovered_mm2": 0.0,
            "unstitchable_mm2": 0.0,
            "warnings": [],
            "layers": [],
            "targets": [],
            "maps": [],
        }
    )
    assert "<!--" not in stitch
    assert "\u2028" not in stitch and "\u2029" not in stitch
    assert "if(!m||!view)return;" in stitch
    assert "Math.max(1,x1-x0)" in stitch
    if shutil.which("node"):
        scripts = re.findall(r"<script>(.*?)</script>", stitch, flags=re.S)
        assert len(scripts) == 1
        proc = subprocess.run(
            ["node", "-e", "new Function(require('fs').readFileSync(0, 'utf8'));"],
            input=scripts[0],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr

    # Physical float study metrics (UI, dB, %, x) must preserve decimals in markdown diff.
    diff = compute_board_diff(
        {"board_name": "rev1", "rails": [], "min_lane_pda_width_ui": 0.452, "max_next_pct": 1.25},
        {"board_name": "rev2", "rails": [], "min_lane_pda_width_ui": 0.318, "max_next_pct": 2.75},
    )
    md = render_board_diff_markdown(diff)
    assert "0.452" in md and "0.318" in md and "1.250" in md and "2.750" in md


def test_extension_ui_copy_has_no_raw_jargon_and_plain_fallbacks() -> None:
    src_root = REPO_ROOT / "jlc-extension" / "iframe" / "src"

    shell_html = (src_root / "html" / "shell_body.html").read_text(encoding="utf-8")
    for token in ("repo_root", "board_path", "TTL"):
        assert token not in shell_html, f"Raw backend key {token!r} leaked into shell_body.html"

    bridge_js = (src_root / "js" / "bridge_client.js").read_text(encoding="utf-8")
    assert "(HTTP 409)" not in bridge_js
    assert "'CONFLICT_409'" in bridge_js

    widen_js = (src_root / "js" / "physics_widen.js").read_text(encoding="utf-8")
    labels_block = widen_js.split("const WIDEN_SKIP_REASON_LABELS = {", 1)[1].split("};", 1)[0]
    for api_name in (
        "pcb_PrimitiveLine",
        "pcb_PrimitiveArc",
        "pcb_PrimitiveVia",
        "pcb_PrimitiveFill",
        "pcb_MathPolygon",
    ):
        assert api_name not in labels_block, (
            f"Raw host API {api_name!r} in WIDEN_SKIP_REASON_LABELS"
        )

    manifest_js = (src_root / "js" / "manifest_rules_views.js").read_text(encoding="utf-8")
    assert "新CI 调用名称" not in manifest_js
    assert "CI 调用名称无效" not in manifest_js
    assert "请输入新的检查方案名称" in manifest_js

    signoff_js = (src_root / "js" / "ws_signoff.js").read_text(encoding="utf-8")
    short_titles_block = signoff_js.split("const STAGE_SHORT_TITLES = {", 1)[1].split("};", 1)[0]
    for prefix in ("'S0 ", "'S1 ", "'S2 ", "'S3 ", "'S4 ", "'S5 ", "'S6 "):
        assert prefix not in short_titles_block, (
            f"Raw stage prefix {prefix!r} in STAGE_SHORT_TITLES"
        )
    assert "'工程文件格式异常'" in signoff_js
    assert "'自定义检查规则'" in signoff_js

