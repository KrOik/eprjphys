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

    assert 'id="si-impedance-panel"' in doc
    assert "高速阻抗与差分等长预检 (SI Impedance &amp; Diff-Pair Skew)" in doc
    assert 'id="si-impedance-table"' in doc
    assert 'id="si-diffpair-table"' in doc
    assert 'id="parse-warnings-panel"' in doc
    assert "解析告警 (Parse Warnings)" in doc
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
    assert "Single-ended: 1/2 pass" in doc
    assert "Diff pairs: 1/2 pass" in doc
    assert doc.count('<span class="badge good">PASS</span>') == 2
    assert doc.count('<span class="badge bad">FAIL</span>') == 2

    # Parse warning banner sits above the heatmap panel
    assert doc.index('id="parse-warnings-panel"') < doc.index('id="heatmap-panel"')

    # XSS: every user-supplied string is escaped
    assert XSS not in doc
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in doc
    assert len(re.findall(r"<script\b", doc)) == 2  # embedded JSON + inline app script only

    # Strict offline guarantee
    assert "http://" not in doc.lower()
    assert "https://" not in doc.lower()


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
            ["node", "-e", "new Function(process.argv[1]);", scripts[0]],
            capture_output=True,
            text=True,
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
    assert "No differential pairs detected." in doc
    assert "nan" not in doc.split('id="si-impedance-panel"')[1].split("</section>")[0].lower()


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

    # widen_trace native apply inside the same DRC-gated command group
    assert "widen_trace" in html_text
    assert "eda.pcb_PrimitiveLine.getAll" in html_text
    assert "eda.pcb_PrimitiveLine.modify" in html_text
    assert "applyWidenTracePatchNative" in html_text
    fn = html_text.split("async function handleApplySelectedPatches()")[1].split(
        "// ===== Right Inspector Pane"
    )[0]
    i_begin = fn.index("beginCommandGroup")
    i_via = fn.index("eda.pcb_PrimitiveVia.create")
    i_widen = fn.index("applyWidenTracePatchNative(p)")
    i_rebuild = fn.index("rebuildAllCopperRegions")
    i_drc_after = fn.rindex("checkDetailed")
    assert i_begin < i_via < i_widen < i_rebuild < i_drc_after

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


_NODE_WIDEN_HARNESS = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
const start = src.lastIndexOf("const WIDEN_TRACE_KIND = 'widen_trace';");
let block = "function traceWideningEnabled() { return true; }\n" + src.slice(start);
block = block.slice(0, block.indexOf('function renderRailScanProgress'));
const calls = [];
const lines = [
  { getState_PrimitiveId: () => 'L1', getState_StartX: () => 0, getState_StartY: () => 0,
    getState_EndX: () => 100, getState_EndY: () => 0, getState_LineWidth: () => 8,
    getState_Layer: () => 1, getState_Net: () => 'VCC' },
  { primitiveId: 'L2', startX: 0, startY: 50, endX: 100, endY: 50, lineWidth: 8,
    layer: 1, net: 'VCC' },
];
globalThis.eda = {
  pcb_PrimitiveLine: {
    getAll: async (net, layer) => { calls.push(['getAll', net, layer]); return lines; },
    modify: async (id, props) => { calls.push(['modify', id, props.lineWidth]); },
  },
};
const MIL_PER_MM = 39.37007874;
const hasEda = () => typeof eda !== 'undefined' && eda !== null;
const fn = new Function('MIL_PER_MM', 'hasEda', 'eda', 'canLocateBoardInEda',
  block + '\nreturn { applyWidenTracePatchNative, isPatchSelectable, hasTraceApi };');
(async () => {
  const api = fn(MIL_PER_MM, hasEda, globalThis.eda, () => true);
  const out = {};
  out.applied = await api.applyWidenTracePatchNative({
    kind: 'widen_trace', net: 'VCC', layer: 'TopLayer',
    start_mil: [100, 50], end_mil: [0, 50], target_width_mil: 20 });
  out.mm = await api.applyWidenTracePatchNative({
    kind: 'widen_trace', net: 'VCC', layer: 'TopLayer',
    start_mm: [0, 0], end_mm: [100 / MIL_PER_MM, 0], target_width_mm: 0.5 });
  out.notFound = await api.applyWidenTracePatchNative({
    kind: 'widen_trace', net: 'VCC', layer: 'TopLayer',
    start_mil: [500, 500], end_mil: [600, 500], target_width_mil: 20 });
  out.notWider = await api.applyWidenTracePatchNative({
    kind: 'widen_trace', net: 'VCC', x_mil: 50, y_mil: 0, target_width_mil: 6 });
  out.noWidth = await api.applyWidenTracePatchNative({
    kind: 'widen_trace', net: 'VCC', x_mil: 50, y_mil: 0 });
  out.selectableWiden = api.isPatchSelectable({ kind: 'widen_trace' });
  out.selectableVia = api.isPatchSelectable({ kind: 'add_current_via', native_supported: true });
  const noApi = fn(MIL_PER_MM, hasEda, {}, () => false);
  out.noApi = await noApi.applyWidenTracePatchNative({
    kind: 'widen_trace', net: 'VCC', x_mil: 50, y_mil: 0, target_width_mil: 20 });
  out.noApiSelectable = noApi.isPatchSelectable({ kind: 'widen_trace' });
  out.calls = calls;
  process.stdout.write(JSON.stringify(out));
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
"""


def test_iframe_widen_trace_native_apply_semantics(tmp_path: Path) -> None:
    if not shutil.which("node"):
        pytest.skip("node binary not installed")
    script_js = tmp_path / "iframe_inline.js"
    script_js.write_text(_iframe_script(), encoding="utf-8")
    harness = tmp_path / "widen_harness.cjs"
    harness.write_text(_NODE_WIDEN_HARNESS, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(harness), str(script_js)],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)

    assert out["applied"]["status"] == "applied"
    assert out["applied"]["primitiveId"] == "L2"  # reversed endpoints still match
    assert out["applied"]["fromWidthMil"] == 8
    assert out["applied"]["toWidthMil"] == 20

    assert out["mm"]["status"] == "applied"
    assert out["mm"]["primitiveId"] == "L1"
    assert abs(out["mm"]["toWidthMil"] - 0.5 * 39.37007874) < 1e-6

    assert out["notFound"] == {
        "status": "skipped",
        "kind": "widen_trace",
        "reason": "TRACE_SEGMENT_NOT_FOUND",
    }
    assert out["notWider"]["reason"] == "NOT_A_WIDENING"
    assert out["noWidth"]["reason"] == "INVALID_TARGET_WIDTH"
    assert out["noApi"]["reason"] == "PRIMITIVE_LINE_API_UNAVAILABLE"
    assert out["selectableWiden"] is True
    assert out["selectableVia"] is True
    assert out["noApiSelectable"] is False

    modifies = [c for c in out["calls"] if c[0] == "modify"]
    assert modifies == [["modify", "L2", 20], ["modify", "L1", 0.5 * 39.37007874]]
    # Layer name resolved to EasyEDA layer id 1 (TopLayer), same as task_module.js
    assert ["getAll", "VCC", 1] in out["calls"]
