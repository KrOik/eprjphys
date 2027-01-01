"""Tests for data-aware heatmap mode tabs, missing-field states, and comparison panel omission."""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pytest

from eprjphys.report.html_assets import HTML_REPORT_CSS
from eprjphys.report.html_report import (
    BeforeAfterComparison,
    DeviceJunctionTableRow,
    DiffPairTableRow,
    HotspotEntry,
    HtmlReportData,
    ImpedanceTableRow,
    LayerFieldMap,
    ReturnPathOverlay,
    ViaTableRow,
    render_interactive_html_report,
)


def _relative_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast_ratio(fg: str, bg: str) -> float:
    l1 = _relative_luminance(fg)
    l2 = _relative_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _partial_fields_report_data() -> HtmlReportData:
    grid_top = np.linspace(1.0, 42.0, 16 * 20, dtype=np.float64).reshape(16, 20)
    grid_bot = np.linspace(0.5, 18.0, 16 * 20, dtype=np.float64).reshape(16, 20)
    return HtmlReportData(
        board_name="partial_fields_board",
        layers=[
            LayerFieldMap(
                "TopLayer",
                0.0,
                100.0,
                0.0,
                80.0,
                ir_drop_mv=grid_top,
                temp_rise_c=grid_top * 0.6,
            ),
            LayerFieldMap(
                "BottomLayer",
                0.0,
                100.0,
                0.0,
                80.0,
                ir_drop_mv=grid_bot,
            ),
            LayerFieldMap(
                "InnerGnd",
                0.0,
                100.0,
                0.0,
                80.0,
            ),
        ],
        hotspots=[
            HotspotEntry(
                1, "IR-Drop", "+3V3", "BottomLayer", 50.0, 40.0, 18.0, "mV", "bottom spot"
            ),
        ],
        return_path_overlays=[
            ReturnPathOverlay(
                net="SWDIO",
                layer="TopLayer",
                ref_layer="InnerGnd",
                kind="antipad_void",
                start_mm=(49.0, 40.0),
                end_mm=(54.0, 40.0),
                length_mm=5.0,
                suggested_stitching_via_mm=(50.0, 40.0),
                severity_score=0.9,
            )
        ],
        comparison=None,
    )


def test_comparison_section_omitted_when_none_and_rendered_when_present() -> None:
    doc_none = render_interactive_html_report(_partial_fields_report_data())
    assert 'href="#before-after-panel"' not in doc_none
    assert 'id="before-after-panel"' not in doc_none
    assert "本报告未附带优化对比数据" not in doc_none
    assert "http://" not in doc_none.lower()
    assert "https://" not in doc_none.lower()
    assert len(re.findall(r"<script\b", doc_none)) == 2

    data_with_comp = _partial_fields_report_data()
    data_with_comp.comparison = BeforeAfterComparison(
        before_max_ir_drop_mv=55.0,
        after_max_ir_drop_mv=32.5,
        before_return_crossings=2,
        after_return_crossings=0,
    )
    doc_comp = render_interactive_html_report(data_with_comp)
    assert 'href="#before-after-panel"' in doc_comp
    assert 'id="before-after-panel"' in doc_comp
    assert "55.00 &rarr; 32.50 mV" in doc_comp


def test_disabled_mode_tab_css_rules_and_contrast() -> None:
    assert "button.tab-btn:disabled" in HTML_REPORT_CSS
    assert "cursor: not-allowed;" in HTML_REPORT_CSS

    light_block = HTML_REPORT_CSS.split('[data-theme="light"] {', 1)[1].split("}", 1)[0]
    dark_block = HTML_REPORT_CSS.split('[data-theme="dark"] {', 1)[1].split("}", 1)[0]

    def _token(block: str, name: str) -> str:
        m = re.search(rf"{re.escape(name)}:\s*(#[0-9a-fA-F]{{6}})\s*;", block)
        assert m is not None, f"Missing token {name}"
        return m.group(1)

    # Disabled button text (--text-muted) on --bg-control-disabled must meet WCAG AA (>= 4.5:1)
    assert (
        _contrast_ratio(
            _token(dark_block, "--text-muted"), _token(dark_block, "--bg-control-disabled")
        )
        >= 4.5
    )
    assert (
        _contrast_ratio(
            _token(light_block, "--text-muted"), _token(light_block, "--bg-control-disabled")
        )
        >= 4.5
    )


@pytest.mark.browser
def test_mode_tabs_data_aware_and_missing_field_states_in_chromium(tmp_path: Path) -> None:
    chrome = Path("/usr/bin/google-chrome")
    if not chrome.exists():
        pytest.skip("google-chrome not installed")
    playwright = pytest.importorskip("playwright.sync_api")

    report_path = tmp_path / "partial_fields.html"
    html_doc = render_interactive_html_report(_partial_fields_report_data(), out_path=report_path)

    # Also prepare a layer-without-scalar-grids report to test return_path_splits fallback
    no_scalar_path = tmp_path / "no_scalar.html"
    render_interactive_html_report(
        HtmlReportData(
            board_name="splits_only_board",
            layers=[LayerFieldMap("InnerGnd", 0.0, 100.0, 0.0, 80.0)],
            return_path_overlays=_partial_fields_report_data().return_path_overlays,
        ),
        out_path=no_scalar_path,
    )

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=str(chrome),
            headless=True,
            args=["--no-sandbox"],
        )
        page = browser.new_page(viewport={"width": 1280, "height": 900})

        # 1. Partial-field report: TopLayer has ir_drop_mv & temp_rise_c, lacks current_density
        page.goto(report_path.as_uri(), wait_until="load")
        assert page.locator('a[href="#before-after-panel"]').count() == 0
        assert page.locator("#before-after-panel").count() == 0

        mode_btns = page.locator("#mode-tabs button.tab-btn")
        assert mode_btns.count() == 4
        # ir_drop_mv enabled & active
        assert mode_btns.nth(0).is_disabled() is False
        assert mode_btns.nth(0).get_attribute("aria-pressed") == "true"
        # current_density_a_per_mm2 disabled with aria-disabled="true" and 未计算
        assert mode_btns.nth(1).is_disabled() is True
        assert mode_btns.nth(1).get_attribute("aria-disabled") == "true"
        assert "未计算" in (mode_btns.nth(1).text_content() or "")
        # temp_rise_c enabled
        assert mode_btns.nth(2).is_disabled() is False
        # return_path_splits always enabled
        assert mode_btns.nth(3).is_disabled() is False

        # 2. Switch to temp_rise_c on TopLayer, then switch to BottomLayer (lacks temp_rise_c)
        expect = playwright.expect
        mode_btns.nth(2).click()
        expect(page.locator("#ro-mode")).to_have_text("温升 ΔT")
        expect(page.locator("#cb-unit")).to_have_text("°C")

        page.locator("#layer-tabs button.tab-btn").nth(1).click()
        expect(page.locator("#ro-layer")).to_have_text("BottomLayer")
        expect(page.locator("#ro-mode")).to_have_text("直流压降")
        expect(page.locator("#cb-unit")).to_have_text("mV")
        assert (
            page.locator("#mode-tabs button.tab-btn").nth(0).get_attribute("aria-pressed") == "true"
        )
        assert page.locator("#mode-tabs button.tab-btn").nth(1).is_disabled() is True
        assert page.locator("#mode-tabs button.tab-btn").nth(2).is_disabled() is True
        note_text = page.locator("#ro-note").inner_text()
        assert "BottomLayer" in note_text
        assert "直流压降" in note_text

        # 3. Switch to InnerGnd (no scalar grids) -> falls back to return_path_splits
        page.locator("#layer-tabs button.tab-btn").nth(2).click()
        expect(page.locator("#ro-layer")).to_have_text("InnerGnd")
        expect(page.locator("#ro-mode")).to_have_text("回流跨分割")
        assert page.locator("#mode-tabs button.tab-btn").nth(0).is_disabled() is True
        assert page.locator("#mode-tabs button.tab-btn").nth(1).is_disabled() is True
        assert page.locator("#mode-tabs button.tab-btn").nth(2).is_disabled() is True
        assert page.locator("#mode-tabs button.tab-btn").nth(3).is_disabled() is False
        assert (
            page.locator("#mode-tabs button.tab-btn").nth(3).get_attribute("aria-pressed") == "true"
        )

        # 4. locateOnCanvas from hotspot row on BottomLayer switches layer & validates mode
        page.locator("#layer-tabs button.tab-btn").nth(0).click()
        page.locator("#mode-tabs button.tab-btn").nth(2).click()  # temp_rise_c on TopLayer
        page.locator("#hotspots-table tbody tr.locatable").first.click()
        expect(page.locator("#ro-layer")).to_have_text("BottomLayer")
        expect(page.locator("#ro-mode")).to_have_text("直流压降")
        assert page.locator("#ro-val").inner_text().endswith(" mV")

        # 5. Initial load on a board with zero scalar fields selects return_path_splits
        page.goto(no_scalar_path.as_uri(), wait_until="load")
        assert page.locator("#ro-mode").inner_text() == "回流跨分割"
        assert (
            page.locator("#mode-tabs button.tab-btn").nth(3).get_attribute("aria-pressed") == "true"
        )
        assert page.locator("#mode-tabs button.tab-btn").nth(0).is_disabled() is True

        # 6. Defensive missing-field branch in draw() and updateReadoutAtCanvasPoint():
        # Bypass resolveAvailableMode in a test-only copy so activeMode stays on missing field
        forced_missing_html = re.sub(
            r'let activeMode = resolveAvailableMode\([\s\S]*?"ir_drop_mv"\s*\);',
            'let activeMode = "current_density_a_per_mm2";',
            html_doc,
            count=1,
        )
        assert forced_missing_html != html_doc
        forced_path = tmp_path / "forced_missing.html"
        forced_path.write_text(forced_missing_html, encoding="utf-8")
        page.goto(forced_path.as_uri(), wait_until="load")

        assert page.locator("#cb-min").inner_text() == "-"
        assert page.locator("#cb-max").inner_text() == "-"
        assert page.locator("#cb-unit").inner_text() == "-"
        canvas_label = page.locator("#heatmap-canvas").get_attribute("aria-label") or ""
        assert "当前铜层未计算该物理场" in canvas_label
        assert "跨分割" not in canvas_label

        # Hover over center of canvas (where SWDIO crossing sits at 50, 40 mm) -> must show 未计算
        box = page.locator("#heatmap-canvas").bounding_box()
        assert box is not None
        page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
        page.wait_for_timeout(100)
        assert page.locator("#ro-val").inner_text() == "未计算"

        browser.close()


@pytest.mark.browser
def test_readout_reset_split_legend_and_filter_empty_state_in_chromium(tmp_path: Path) -> None:
    chrome = Path("/usr/bin/google-chrome")
    if not chrome.exists():
        pytest.skip("google-chrome not installed")
    playwright = pytest.importorskip("playwright.sync_api")

    report_data = _partial_fields_report_data()
    report_data.device_junctions = [
        DeviceJunctionTableRow(
            refdes="U1",
            layer="TopLayer",
            power_w=1.2,
            board_temp_c=60.0,
            junction_temp_c=85.0,
            tj_max_c=125.0,
            margin_c=40.0,
            over_temp=False,
            heat_to_board_ratio=0.7,
            heat_to_board_w=0.84,
            heat_to_top_w=0.36,
            model_kind="2r_jedec",
        ),
    ]
    report_data.overloaded_vias = [
        ViaTableRow(
            "+3V3", 20.0, 15.0, "TopLayer", "BottomLayer", 2.0, 0.75, 12.0, "ok", "Within budget"
        ),
    ]
    report_data.impedance_rows = [
        ImpedanceTableRow(
            net="CLK_100M",
            layer="TopLayer",
            topology="microstrip",
            width_mm=0.20,
            z0_ohm=50.5,
            target_z0_ohm=50.0,
            deviation_pct=1.0,
            length_mm=30.0,
            delay_ps=180.0,
            passed=True,
        ),
        ImpedanceTableRow(
            net="DDR_DQ0",
            layer="BottomLayer",
            topology="cpwg",
            width_mm=0.12,
            z0_ohm=60.0,
            target_z0_ohm=50.0,
            deviation_pct=20.0,
            length_mm=20.0,
            delay_ps=110.0,
            passed=False,
        ),
    ]
    report_data.diff_pair_rows = [
        DiffPairTableRow(
            pair_name="USB_D",
            pos_net="USB_DP",
            neg_net="USB_DM",
            layer="TopLayer",
            width_mm=0.15,
            gap_mm=0.15,
            z_diff_ohm=90.5,
            target_z_diff_ohm=90.0,
            deviation_pct=0.6,
            length_skew_mm=0.1,
            delay_skew_ps=0.6,
            passed=True,
        ),
    ]

    report_path = tmp_path / "full_ux.html"
    render_interactive_html_report(report_data, out_path=report_path)

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=str(chrome),
            headless=True,
            args=["--no-sandbox"],
        )
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(report_path.as_uri(), wait_until="load")
        expect = playwright.expect

        # 1. Hover readout populates, then resets immediately on mode & layer switch
        box = page.locator("#heatmap-canvas").bounding_box()
        assert box is not None
        page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
        page.wait_for_timeout(100)
        assert page.locator("#ro-val").inner_text().endswith(" mV")
        assert page.locator("#ro-x").inner_text() != "-"

        # Switch mode to temp_rise_c -> readout resets to "-"
        page.locator("#mode-tabs button.tab-btn").nth(2).click()
        expect(page.locator("#ro-mode")).to_have_text("温升 ΔT")
        assert page.locator("#ro-x").inner_text() == "-"
        assert page.locator("#ro-y").inner_text() == "-"
        assert page.locator("#ro-val").inner_text() == "-"

        # Hover again -> shows °C, then switch layer -> resets to "-"
        page.mouse.move(box["x"] + box["width"] * 0.4, box["y"] + box["height"] * 0.4)
        page.wait_for_timeout(100)
        assert page.locator("#ro-val").inner_text().endswith(" °C")

        page.locator("#layer-tabs button.tab-btn").nth(1).click()
        expect(page.locator("#ro-layer")).to_have_text("BottomLayer")
        assert page.locator("#ro-x").inner_text() == "-"
        assert page.locator("#ro-y").inner_text() == "-"
        assert page.locator("#ro-val").inner_text() == "-"

        # locateOnCanvas, keyboard pan, and dblclick still update readout
        page.locator("#hotspots-table tbody tr.locatable").first.click()
        assert page.locator("#ro-x").inner_text() != "-"
        assert page.locator("#ro-val").inner_text().endswith(" mV")

        page.locator("#heatmap-canvas").focus()
        page.keyboard.press("ArrowRight")
        assert page.locator("#ro-val").inner_text().endswith(" mV")
        page.locator("#heatmap-canvas").dblclick()
        assert page.locator("#ro-val").inner_text().endswith(" mV")

        # 2. Return-path splits mode legend & #tog-splits auto-enable & hidden notice
        assert page.locator("#scalar-legend").is_visible() is True
        assert page.locator("#split-legend").is_visible() is False

        # Uncheck #tog-splits first, then select return_path_splits mode
        page.locator("#tog-splits").uncheck()
        assert page.locator("#tog-splits").is_checked() is False
        page.locator("#mode-tabs button.tab-btn").nth(3).click()
        expect(page.locator("#ro-mode")).to_have_text("回流跨分割")
        assert page.locator("#tog-splits").is_checked() is True
        assert page.locator("#scalar-legend").is_visible() is False
        assert page.locator("#split-legend").is_visible() is True
        assert page.locator("#split-count").inner_text() == "1 处"
        assert page.locator("#cb-unit").inner_text() != "mm"

        # Unchecking #tog-splits in return_path_splits shows notice in #ro-note and on canvas
        before_data_url = page.evaluate("document.getElementById('heatmap-canvas').toDataURL()")
        page.locator("#tog-splits").uncheck()
        page.wait_for_timeout(100)
        assert "已隐藏跨分割标记" in page.locator("#ro-note").inner_text()
        canvas_label = page.locator("#heatmap-canvas").get_attribute("aria-label") or ""
        assert "已隐藏跨分割标记" in canvas_label
        after_data_url = page.evaluate("document.getElementById('heatmap-canvas').toDataURL()")
        assert after_data_url != before_data_url

        # Switching back to scalar mode restores colorbar and hides discrete split legend
        page.locator("#mode-tabs button.tab-btn").nth(0).click()
        expect(page.locator("#ro-mode")).to_have_text("直流压降")
        assert page.locator("#scalar-legend").is_visible() is True
        assert page.locator("#split-legend").is_visible() is False

        # 3. Zero-match filter empty state & reset button across all 5 tables
        table_ids = [
            "hotspots-table",
            "device-junction-table",
            "via-assessment-table",
            "si-impedance-table",
            "si-diffpair-table",
        ]
        for tid in table_ids:
            bar = page.locator(f'[data-filter-table="{tid}"]')
            search = bar.locator("input.table-search")
            count_el = bar.locator("[data-filter-count]")
            initial_count = count_el.inner_text()
            search.fill("___NO_SUCH_MATCH___")
            assert count_el.inner_text().startswith("0 / ")
            empty_row = page.locator(f"#{tid} tbody tr.filter-empty-row")
            assert empty_row.is_visible() is True
            reset_btn = empty_row.locator("button.filter-reset-btn")
            assert reset_btn.inner_text() == "清除筛选"
            reset_btn.click()
            assert empty_row.is_visible() is False
            assert count_el.inner_text() == initial_count

        # Fail-only on an all-pass table shows empty state and reset clears checkbox
        dj_bar = page.locator('[data-filter-table="device-junction-table"]')
        dj_fail = dj_bar.locator("input[data-fail-only]")
        dj_fail.check()
        dj_empty = page.locator("#device-junction-table tbody tr.filter-empty-row")
        assert dj_empty.is_visible() is True
        dj_empty.locator("button.filter-reset-btn").click()
        assert dj_fail.is_checked() is False
        assert dj_empty.is_visible() is False

        # Sortable SI table ignores tr.filter-empty-row and keeps it at the end of tbody
        si_bar = page.locator('[data-filter-table="si-impedance-table"]')
        si_bar.locator("input.table-search").fill("___NO_SUCH_MATCH___")
        si_empty = page.locator("#si-impedance-table tbody tr.filter-empty-row")
        assert si_empty.is_visible() is True
        page.locator("#si-impedance-table th[data-sort]").nth(0).locator("button").click()
        last_is_empty = page.evaluate(
            "document.querySelector('#si-impedance-table tbody').lastElementChild"
            ".classList.contains('filter-empty-row')"
        )
        assert last_is_empty is True

        # Verify :focus-visible outline on .filter-reset-btn in both dark and light themes
        for theme in ("dark", "light"):
            if theme == "light":
                page.locator("#btn-theme-toggle").click()
            # Trigger keyboard modality so Chromium matches :focus-visible on button
            page.locator("#si-impedance-table th[data-sort]").last.locator("button").focus()
            page.keyboard.press("Tab")
            assert page.evaluate("document.activeElement?.classList.contains('filter-reset-btn')")
            outline_style = page.evaluate("getComputedStyle(document.activeElement).outlineStyle")
            outline_width = page.evaluate("getComputedStyle(document.activeElement).outlineWidth")
            assert outline_style != "none"
            assert outline_width != "0px"

        si_empty.locator("button.filter-reset-btn").click()
        assert si_empty.is_visible() is False
        first_net = page.locator("#si-impedance-table tbody tr td").first.inner_text()
        assert first_net == "CLK_100M"

        browser.close()
