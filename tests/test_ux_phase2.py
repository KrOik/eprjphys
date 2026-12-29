"""Phase 2 UX tests: offline HTML Before/After report upgrades & JLC EDA panel contract."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest

from eprjphys.patching.generator import DowngradedRecommendation
from eprjphys.patching.models import PatchKind
from eprjphys.report.html_report import (
    BeforeAfterComparison,
    HotspotEntry,
    HtmlReportData,
    LayerFieldMap,
    PatchStatusEntry,
    PatchViaOverlay,
    ReturnPathOverlay,
    render_interactive_html_report,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
IFRAME_HTML = REPO_ROOT / "jlc-extension" / "iframe" / "index.html"
DIST_INDEX_JS = REPO_ROOT / "jlc-extension" / "dist" / "index.js"
TASK_MODULE_JS = REPO_ROOT / "jlc-extension" / "task_module.js"
HOT_UPDATE_JS = REPO_ROOT / "jlc-extension" / "hot_update.js"
BUILD_EEXT_PY = REPO_ROOT / "jlc-extension" / "build_eext.py"


def _sample_report_data(
    *,
    mode: str = "post_patch",
    reversed_order: bool = False,
) -> HtmlReportData:
    grid = np.array([[10.0, 22.5], [41.0, 82.0]], dtype=float)
    patch_entries = [
        PatchStatusEntry(
            patch_id="p_via_01",
            kind="add_current_via",
            net="VCC_3V3",
            layer="TopLayer->BottomLayer",
            status="applied",
            new_drc_errors=0,
            summary="Added 0.3/0.6 mm current via",
        ),
        PatchStatusEntry(
            patch_id="p_via_02",
            kind="add_stitching_via",
            net="GND",
            layer="TopLayer->BottomLayer",
            status="applied",
            new_drc_errors=0,
            summary="Added GND stitching via",
        ),
    ]
    patch_vias = [
        PatchViaOverlay(
            patch_id="p_via_01",
            net="VCC_3V3",
            x_mm=12.5,
            y_mm=8.0,
            drill_mm=0.3,
            pad_mm=0.6,
            status="applied",
            kind="add_current_via",
            note="Parallel load via",
        ),
        PatchViaOverlay(
            patch_id="p_via_02",
            net="GND",
            x_mm=20.0,
            y_mm=15.0,
            drill_mm=0.3,
            pad_mm=0.6,
            status="candidate",
            kind="add_stitching_via",
            note="Return stitch via",
        ),
    ]
    hotspots = [
        HotspotEntry(1, "IR-Drop", "VCC_3V3", "TopLayer", 12.0, 8.0, 82.0, "mV"),
        HotspotEntry(2, "Current Density", "VCC_3V3", "TopLayer", 13.0, 8.5, 48.0, "A/mm2"),
    ]
    overlays = [
        ReturnPathOverlay(
            net="CLK_P",
            layer="TopLayer",
            ref_layer="BottomLayer",
            kind="split_crossing",
            start_mm=(5.0, 5.0),
            end_mm=(9.0, 5.0),
            length_mm=4.0,
            suggested_stitching_via_mm=(7.0, 5.5),
            severity_score=4.0,
        ),
    ]
    if reversed_order:
        patch_entries = list(reversed(patch_entries))
        patch_vias = list(reversed(patch_vias))
        hotspots = list(reversed(hotspots))

    return HtmlReportData(
        board_name="phase2_demo_board",
        layers=[
            LayerFieldMap(
                layer="TopLayer",
                x_min_mm=0.0,
                x_max_mm=40.0,
                y_min_mm=0.0,
                y_max_mm=30.0,
                ir_drop_mv=grid,
            )
        ],
        hotspots=hotspots,
        return_path_overlays=overlays,
        patch_vias=patch_vias,
        comparison=BeforeAfterComparison(
            before_max_ir_drop_mv=82.0,
            after_max_ir_drop_mv=41.0,
            before_peak_temp_c=78.5,
            after_peak_temp_c=64.2,
            before_peak_j_a_per_mm2=54.0,
            after_peak_j_a_per_mm2=31.0,
            before_return_crossings=2,
            after_return_crossings=1,
            before_overloaded_vias=3,
            after_overloaded_vias=0,
            before_loop_drop_mv=96.0,
            after_loop_drop_mv=52.0,
            net="VCC_3V3",
            comparison_mode=mode,
            patch_entries=patch_entries,
            downgrade_advice=[
                DowngradedRecommendation(
                    candidate_id="dg_01",
                    kind=PatchKind.WIDEN_TRACE,
                    net="VCC_3V3",
                    layer="TopLayer",
                    x_mm=14.0,
                    y_mm=9.0,
                    blocking_reason="clearance",
                    advice="Move neighboring trace before widening.",
                )
            ],
        ),
    )


@pytest.mark.node
def test_html_report_before_after_phase2_metrics_and_determinism(tmp_path: Path) -> None:
    out_html = tmp_path / "comparison_report.html"
    html_a = render_interactive_html_report(
        _sample_report_data(reversed_order=False),
        out_path=out_html,
    )
    html_b = render_interactive_html_report(_sample_report_data(reversed_order=True))

    assert out_html.is_file()
    assert html_a == html_b, "HTML comparison report must be byte-identical"

    # Strict offline guarantee
    assert "http://" not in html_a.lower()
    assert "https://" not in html_a.lower()

    # Phase 2 Before/After comparison cards: IR-Drop, Overloaded Vias, Loop IR-Drop & badges
    assert '<html lang="zh-CN" data-theme="dark"' in html_a
    assert "82.00 &rarr; 41.00 mV" in html_a
    assert "-41.00 mV (-50.0%)" in html_a
    assert "过载过孔数" in html_a
    assert "3 &rarr; 0" in html_a
    assert "-3 个" in html_a
    assert "回路压降（电源+地）" in html_a
    assert "96.00 &rarr; 52.00 mV" in html_a
    assert "网络：VCC_3V3" in html_a
    assert "变更后复检验证" in html_a
    assert 'class="delta-bar"' in html_a

    # What-If mode badge renders properly too
    html_whatif = render_interactive_html_report(_sample_report_data(mode="what_if"))
    assert "虚拟方案预演" in html_whatif

    # Embedded JSON payload includes canonically sorted patch_vias
    match = re.search(
        r'<script id="eprjphys-data" type="application/json">(.*?)</script>',
        html_a,
        flags=re.S,
    )
    assert match is not None
    raw_json = match.group(1)
    assert "-0.0" not in raw_json
    embedded = json.loads(raw_json)
    assert embedded["origin"] == "lower"
    assert len(embedded["patch_vias"]) == 2
    assert [p["patch_id"] for p in embedded["patch_vias"]] == ["p_via_01", "p_via_02"]

    # Validate inline script inside generated offline HTML report with Node if available
    if shutil.which("node"):
        scripts = re.findall(r"<script>(.*?)</script>", html_a, flags=re.S)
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
        assert proc.returncode == 0, f"Generated HTML report JS syntax error: {proc.stderr}"


def test_html_report_backward_compatible_without_phase2_optional_fields() -> None:
    data = HtmlReportData(
        board_name="legacy_board",
        comparison=BeforeAfterComparison(
            before_max_ir_drop_mv=50.0,
            after_max_ir_drop_mv=30.0,
        ),
    )
    doc = render_interactive_html_report(data)
    assert "50.00 &rarr; 30.00 mV" in doc
    assert "过载过孔数" not in doc
    assert "回路压降（电源+地）" not in doc
    assert "patch_vias" not in doc.split('<script id="eprjphys-data"')[1].split("</script>")[0]


def test_iframe_phase2_ui_elements_and_bridge_contract() -> None:
    html_text = IFRAME_HTML.read_text(encoding="utf-8")

    # Offline & EDA sandbox invariants
    assert "window.parent.eda" not in html_text
    assert "__EPRJPHYS_BUILD_STAMP__" in html_text
    ext_tags = re.findall(
        r"<(?:script|link|img|iframe)\b[^>]*(?:src|href)=[\"'](https?://[^\"']+)[\"']",
        html_text,
        flags=re.I,
    )
    assert ext_tags == [], f"Forbidden external HTML resource tags in iframe/index.html: {ext_tags}"
    assert not re.search(r"@import\s+url\([\"']?https?://", html_text, flags=re.I)

    # Exact Phase 2 HTTP Bridge route contract alignment
    required_routes = [
        "/api/v1/inspect",
        "/api/v1/analyze",
        "/api/v1/what-if",
        "/api/v1/recheck",
        "/api/v1/report/comparison",
        "/api/v1/scan-rails",
        "/api/v1/intent",
    ]
    for route in required_routes:
        assert route in html_text, f"Missing Phase 2 bridge route in iframe/index.html: {route}"

    # Canonical field names matching @arch (#8) and @solver (#15)
    for token in (
        "sink_currents",
        "sink_weights",
        "device_powers_w",
        "include_loop_gnd",
        "roi_zoom",
        "candidate_vias",
        "before_board_token",
        "applied_patches",
        "overloaded_vias_count",
        "loop_drop_mv",
    ):
        assert token in html_text, f"Missing contract token in iframe/index.html: {token}"
    assert "load_weights" not in html_text, "Must use canonical sink_weights, not load_weights"

    # Phase 2 UI controls: What-If, Re-check, HTML Export, Intent Editor, Rail Scan, Overlay
    for elem_id in (
        "btnWhatIf",
        "btnExportComparisonHtml",
        "btnExportComparisonHtmlTop",
        "btnIntentToggle",
        "intentDrawer",
        "secRoleEditor",
        "secDevicePower",
        "btnLoadIntent",
        "btnSaveIntent",
        "btnResetIntent",
        "btnAddDeviceRow",
        "intentDirtyTag",
        "chkLoopGnd",
        "chkRoiZoom",
        "btnScanRails",
        'data-rtab="rails"',
        "tabCntRails",
        "chkShowPatchOverlay",
        "canvasTooltip",
    ):
        assert elem_id in html_text, f"Missing Phase 2 UI element/hook: {elem_id}"

    # Verify closed-loop post-patch auto recheck wiring inside handleApplySelectedPatches
    assert "runPostPatchAutoRecheck" in html_text
    assert "hitTestCanvasPatch" in html_text
    assert "showCanvasPatchTooltip" in html_text


@pytest.mark.node
def test_extension_js_syntax_and_eext_packaging(tmp_path: Path) -> None:
    if not shutil.which("node"):
        pytest.skip("node binary not installed")

    # Validate standalone extension JS files with node --check
    for js_file in (DIST_INDEX_JS, TASK_MODULE_JS, HOT_UPDATE_JS):
        proc = subprocess.run(
            ["node", "--check", str(js_file)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert proc.returncode == 0, f"JS syntax error in {js_file.name}: {proc.stderr}"

    # Extract and syntax-check inline <script> from iframe/index.html
    html_text = IFRAME_HTML.read_text(encoding="utf-8")
    match = re.search(r"<script>([\s\S]*?)</script>", html_text)
    assert match is not None, "Missing inline <script> in iframe/index.html"
    tmp_js = tmp_path / "iframe_inline.js"
    tmp_js.write_text(match.group(1), encoding="utf-8")
    proc_inline = subprocess.run(
        ["node", "--check", str(tmp_js)],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc_inline.returncode == 0, f"Inline JS syntax error: {proc_inline.stderr}"

    # Full build_eext.py validation + sandbox precheck + .eext archive test
    out_eext = tmp_path / "phase2_test.eext"
    proc_pkg = subprocess.run(
        [
            sys.executable,
            str(BUILD_EEXT_PY),
            "--output",
            str(out_eext),
            "--precheck",
            "--build-stamp",
            "0.1.0+phase2+202612090000",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc_pkg.returncode == 0, f"build_eext.py failed:\n{proc_pkg.stdout}\n{proc_pkg.stderr}"
    with zipfile.ZipFile(out_eext, "r") as zf:
        packaged_html = zf.read("iframe/index.html").decode("utf-8")
        assert "0.1.0+phase2+202612090000" in packaged_html
        assert "/api/v1/what-if" in packaged_html
        assert "/api/v1/recheck" in packaged_html
        assert "/api/v1/scan-rails" in packaged_html
        assert "/api/v1/intent" in packaged_html
