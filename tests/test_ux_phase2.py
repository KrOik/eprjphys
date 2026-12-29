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


def test_eext_packaging_embeds_build_stamp_and_phase2_routes(tmp_path: Path) -> None:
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
