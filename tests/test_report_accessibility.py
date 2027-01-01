"""WCAG 2.2 Level A & AA accessibility tests for standalone interactive HTML reports."""

from __future__ import annotations

import re
from html.parser import HTMLParser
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
    PatchStatusEntry,
    ViaTableRow,
    render_interactive_html_report,
)


def _sample_full_report_data() -> HtmlReportData:
    grid_top = np.linspace(0.0, 48.5, 24 * 32, dtype=np.float64).reshape(24, 32)
    grid_bot = np.linspace(2.0, 19.0, 24 * 32, dtype=np.float64).reshape(24, 32)
    return HtmlReportData(
        board_name="a11y_test_board",
        layers=[
            LayerFieldMap(
                "TopLayer",
                0.0,
                100.0,
                0.0,
                80.0,
                ir_drop_mv=grid_top,
                temp_rise_c=grid_top * 0.5,
            ),
            LayerFieldMap(
                "BottomLayer",
                0.0,
                100.0,
                0.0,
                80.0,
                ir_drop_mv=grid_bot,
            ),
        ],
        hotspots=[
            HotspotEntry(1, "IR-Drop", "+3V3", "TopLayer", 42.0, 31.5, 48.5, "mV", "neckdown"),
            HotspotEntry(2, "Thermal", "+5V", "BottomLayer", 70.0, 20.0, 19.0, "C", "regulator"),
        ],
        comparison=BeforeAfterComparison(
            before_max_ir_drop_mv=62.4,
            after_max_ir_drop_mv=48.5,
            before_peak_temp_c=84.0,
            after_peak_temp_c=72.5,
            before_return_crossings=2,
            after_return_crossings=0,
            patch_entries=[
                PatchStatusEntry(
                    patch_id="P-001",
                    kind="add_current_via",
                    net="+3V3",
                    layer="TopLayer",
                    status="applied",
                    new_drc_errors=0,
                    summary="Added parallel stitching via near regulator neckdown",
                ),
            ],
        ),
        device_junctions=[
            DeviceJunctionTableRow(
                refdes="U1",
                layer="TopLayer",
                power_w=1.5,
                board_temp_c=65.0,
                junction_temp_c=95.0,
                tj_max_c=125.0,
                margin_c=30.0,
                over_temp=False,
                heat_to_board_ratio=0.75,
                heat_to_board_w=1.125,
                heat_to_top_w=0.375,
                model_kind="2r_jedec",
            ),
        ],
        overloaded_vias=[
            ViaTableRow(
                "+3V3",
                20.0,
                15.0,
                "TopLayer",
                "BottomLayer",
                2.4,
                1.35,
                22.0,
                "overloaded",
                "Add parallel via",
            ),
        ],
        impedance_rows=[
            ImpedanceTableRow(
                net="CLK_100M",
                layer="TopLayer",
                topology="microstrip",
                width_mm=0.20,
                z0_ohm=50.6,
                target_z0_ohm=50.0,
                deviation_pct=1.2,
                length_mm=42.5,
                delay_ps=245.3,
                passed=True,
            ),
            ImpedanceTableRow(
                net="DDR_DQ0",
                layer="Inner1",
                topology="stripline",
                width_mm=0.10,
                z0_ohm=61.0,
                target_z0_ohm=50.0,
                deviation_pct=22.0,
                length_mm=18.0,
                delay_ps=120.0,
                passed=False,
                max_step_ohm=9.5,
                note="neck-down",
            ),
        ],
        diff_pair_rows=[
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
                passed=True,
            ),
            DiffPairTableRow(
                pair_name="PCIE_TX",
                pos_net="PCIE_TX_P",
                neg_net="PCIE_TX_N",
                layer="BottomLayer",
                width_mm=0.12,
                gap_mm=0.20,
                z_diff_ohm=112.0,
                target_z_diff_ohm=85.0,
                deviation_pct=31.8,
                length_skew_mm=4.0,
                delay_skew_ps=24.0,
                max_skew_ps=5.0,
                passed=False,
                note="skew exceeds budget",
            ),
        ],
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


class _ReportStructureParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.main_count = 0
        self.in_main = False
        self.panels_outside_main: list[str] = []
        self.nav_attrs: list[dict[str, str | None]] = []
        self.search_inputs: list[dict[str, str | None]] = []
        self.table_wraps: list[dict[str, str | None]] = []
        self.locatable_rows: list[dict[str, str | None]] = []
        self.sortable_ths: list[dict[str, str | None]] = []
        self.sortable_th_has_btn: list[bool] = []
        self.buttons_by_id: dict[str, dict[str, str | None]] = {}
        self.canvas_attrs: dict[str, str | None] | None = None
        self.ro_note_attrs: dict[str, str | None] | None = None
        self.tab_groups: dict[str, dict[str, str | None]] = {}
        self._in_sortable_th = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        cls_tokens = (attr_map.get("class") or "").split()
        if tag == "main":
            self.main_count += 1
            self.in_main = True
        elif tag == "section" and "panel" in cls_tokens and not self.in_main:
            self.panels_outside_main.append(attr_map.get("id") or "")
        elif tag == "nav" and "report-nav" in cls_tokens:
            self.nav_attrs.append(attr_map)
        elif tag == "input" and "table-search" in cls_tokens:
            self.search_inputs.append(attr_map)
        elif tag == "div" and "table-wrap" in cls_tokens:
            self.table_wraps.append(attr_map)
        elif tag == "tr" and "locatable" in cls_tokens:
            self.locatable_rows.append(attr_map)
        elif tag == "th" and "data-sort" in attr_map:
            self.sortable_ths.append(attr_map)
            self.sortable_th_has_btn.append(False)
            self._in_sortable_th = True
        elif tag == "button":
            if self._in_sortable_th and "sort-btn" in cls_tokens:
                self.sortable_th_has_btn[-1] = True
            elem_id = attr_map.get("id")
            if elem_id:
                self.buttons_by_id[elem_id] = attr_map
        elif tag == "canvas" and attr_map.get("id") == "heatmap-canvas":
            self.canvas_attrs = attr_map
        elif tag == "p" and attr_map.get("id") == "ro-note":
            self.ro_note_attrs = attr_map
        elif tag == "div" and attr_map.get("id") in {"layer-tabs", "mode-tabs"}:
            self.tab_groups[attr_map["id"] or ""] = attr_map

    def handle_endtag(self, tag: str) -> None:
        if tag == "main":
            self.in_main = False
        elif tag == "th":
            self._in_sortable_th = False


def test_report_semantic_landmarks_labels_and_controls() -> None:
    doc = render_interactive_html_report(_sample_full_report_data())
    parser = _ReportStructureParser()
    parser.feed(doc)

    # Requirement 1: Single <main> landmark wrapping all report panels + labeled <nav>
    assert parser.main_count == 1
    assert parser.panels_outside_main == []
    assert len(parser.nav_attrs) == 1
    assert (parser.nav_attrs[0].get("aria-label") or "").strip() != ""

    # Requirement 2: Accessible names for zoom buttons and all .table-search inputs
    assert parser.buttons_by_id["btn-zoom-out"].get("aria-label") == "缩小"
    assert parser.buttons_by_id["btn-zoom-in"].get("aria-label") == "放大"
    assert parser.buttons_by_id["btn-theme-toggle"].get("aria-pressed") == "false"
    assert len(parser.search_inputs) == 5
    for inp in parser.search_inputs:
        assert (inp.get("aria-label") or "").strip() != ""

    # Requirement 3: Keyboard-focusable table-wrap regions, locatable rows, and native sort buttons
    assert len(parser.table_wraps) == 6
    for wrap in parser.table_wraps:
        assert wrap.get("tabindex") == "0"
        assert wrap.get("role") == "region"
        assert (wrap.get("aria-label") or "").strip() != ""
    assert len(parser.locatable_rows) == 3  # 2 hotspots + 1 via
    for row in parser.locatable_rows:
        assert row.get("tabindex") == "0"
    assert len(parser.sortable_ths) == 19  # 10 SE + 9 DP
    assert all(parser.sortable_th_has_btn)
    for th in parser.sortable_ths:
        assert th.get("aria-sort") == "none"

    # Requirement 4: Tab groups expose role="group" and aria-label
    for group_id in ("layer-tabs", "mode-tabs"):
        assert parser.tab_groups[group_id].get("role") == "group"
        assert (parser.tab_groups[group_id].get("aria-label") or "").strip() != ""

    # Requirement 5: Focusable canvas with role="img", aria-label, and polite live readout
    assert parser.canvas_attrs is not None
    assert parser.canvas_attrs.get("tabindex") == "0"
    assert parser.canvas_attrs.get("role") == "img"
    assert (parser.canvas_attrs.get("aria-label") or "").strip() != ""
    assert parser.ro_note_attrs is not None
    assert parser.ro_note_attrs.get("aria-live") == "polite"

    # Offline single-file guarantee preserved
    assert "http://" not in doc.lower()
    assert "https://" not in doc.lower()
    assert len(re.findall(r"<script\b", doc)) == 2


def test_report_css_focus_visible_print_and_wcag_aa_contrast() -> None:
    # Requirement 6: No outline: none on .table-search:focus and shared :focus-visible rules
    assert ".table-search:focus { outline: none" not in HTML_REPORT_CSS
    assert ":focus-visible" in HTML_REPORT_CSS
    assert ".table-wrap:focus-visible" in HTML_REPORT_CSS
    assert "canvas#heatmap-canvas:focus-visible" in HTML_REPORT_CSS
    assert "tbody tr.locatable:focus-visible" in HTML_REPORT_CSS

    # Sticky nav scroll offsets (WCAG 2.4.11) and reduced-motion guard (WCAG 2.3.3)
    assert "scroll-padding-top: var(--report-nav-offset, 4.5rem);" in HTML_REPORT_CSS
    assert "scroll-margin-top: var(--report-nav-offset, 4.5rem);" in HTML_REPORT_CSS
    assert re.search(
        r"@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{\s*html\s*\{\s*scroll-behavior:\s*auto;\s*\}\s*\}",
        HTML_REPORT_CSS,
    )

    # Guardrail: @media print layout rules preserved
    assert "@media print" in HTML_REPORT_CSS
    assert ".table-wrap { max-height: none; overflow: visible; }" in HTML_REPORT_CSS

    # Requirement 7: Verify AA contrast (>= 4.5:1) in dark and light themes via EDS_TOKENS_CSS
    light_block = HTML_REPORT_CSS.split('[data-theme="light"] {', 1)[1].split("}", 1)[0]
    dark_block = HTML_REPORT_CSS.split('[data-theme="dark"] {', 1)[1].split("}", 1)[0]

    def _token(block: str, name: str) -> str:
        m = re.search(rf"{re.escape(name)}:\s*(#[0-9a-fA-F]{{6}})\s*;", block)
        assert m is not None, f"Missing token {name}"
        return m.group(1)

    # Active tabs: --accent-on on --accent-active
    assert (
        _contrast_ratio(_token(dark_block, "--accent-on"), _token(dark_block, "--accent-active"))
        >= 4.5
    )
    assert (
        _contrast_ratio(_token(light_block, "--accent-on"), _token(light_block, "--accent-active"))
        >= 4.5
    )

    # .tier-tag badges: --accent-fg on --int-hover-bg
    assert (
        _contrast_ratio(_token(dark_block, "--accent-fg"), _token(dark_block, "--int-hover-bg"))
        >= 4.5
    )
    assert (
        _contrast_ratio(_token(light_block, "--accent-fg"), _token(light_block, "--int-hover-bg"))
        >= 4.5
    )

    # .canvas-footer .meta (#zoom-readout): uses --pcb-text on --pcb-bg in both themes
    assert re.search(
        r"\.canvas-footer\s+\.meta\s*\{[^}]*color:\s*var\(--pcb-text\)\s*;",
        HTML_REPORT_CSS,
    )
    root_block = HTML_REPORT_CSS.split(":root {", 1)[1].split("}", 1)[0]
    assert (
        _contrast_ratio(_token(root_block, "--pcb-text"), _token(root_block, "--pcb-bg"))
        >= 4.5
    )


@pytest.mark.browser
def test_report_keyboard_interactions_in_chromium(tmp_path: Path) -> None:
    chrome = Path("/usr/bin/google-chrome")
    if not chrome.exists():
        pytest.skip("google-chrome not installed")
    playwright = pytest.importorskip("playwright.sync_api")

    report_path = tmp_path / "a11y_report.html"
    render_interactive_html_report(_sample_full_report_data(), out_path=report_path)

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=str(chrome),
            headless=True,
            args=["--no-sandbox"],
        )
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(report_path.as_uri(), wait_until="load")

        # 1. Layer/mode tabs set aria-pressed and preserve focus on keyboard activation
        layer_btns = page.locator("#layer-tabs button.tab-btn")
        assert layer_btns.count() == 2
        assert layer_btns.nth(0).get_attribute("aria-pressed") == "true"
        assert layer_btns.nth(1).get_attribute("aria-pressed") == "false"
        layer_btns.nth(1).focus()
        page.keyboard.press("Enter")
        assert page.locator("#layer-tabs button.tab-btn").nth(1).get_attribute("aria-pressed") == (
            "true"
        )
        assert page.locator("#layer-tabs button.tab-btn").nth(0).get_attribute("aria-pressed") == (
            "false"
        )
        assert page.evaluate("document.activeElement?.textContent") == "BottomLayer"

        # 2. Keyboard sort on si-impedance-table via Enter and Space updates aria-sort
        dev_btn = page.locator("#si-impedance-table th[data-sort]").nth(5).locator("button")
        dev_th = page.locator("#si-impedance-table th[data-sort]").nth(5)
        assert dev_th.get_attribute("aria-sort") == "none"
        dev_btn.focus()
        page.keyboard.press("Enter")
        assert dev_th.get_attribute("aria-sort") == "ascending"
        first_net_asc = page.locator("#si-impedance-table tbody tr td").first.inner_text()
        assert first_net_asc == "CLK_100M"
        page.keyboard.press("Space")
        assert dev_th.get_attribute("aria-sort") == "descending"
        first_net_desc = page.locator("#si-impedance-table tbody tr td").first.inner_text()
        assert first_net_desc == "DDR_DQ0"

        # 3. Keyboard activation of tr.locatable centers canvas and updates live readout
        hotspot_row = page.locator("#hotspots-table tbody tr.locatable").first
        hotspot_row.focus()
        page.keyboard.press("Enter")
        assert "located-active" in (hotspot_row.get_attribute("class") or "")
        assert page.locator("#zoom-readout").inner_text() == "3.0x"
        assert "已定位" in page.locator("#ro-note").inner_text()
        assert page.locator("#ro-layer").inner_text() == "TopLayer"

        # 4. Keyboard pan, zoom, and reset on #heatmap-canvas + dynamic aria-label
        canvas = page.locator("#heatmap-canvas")
        canvas.focus()
        before_label = canvas.get_attribute("aria-label") or ""
        assert "TopLayer" in before_label and "直流压降" in before_label
        before_x = page.locator("#ro-x").inner_text()
        page.keyboard.press("ArrowRight")
        after_pan_x = page.locator("#ro-x").inner_text()
        assert after_pan_x != before_x
        assert "已向右平移" in page.locator("#ro-note").inner_text()

        page.keyboard.press("+")
        zoom_after_plus = float(page.locator("#zoom-readout").inner_text().rstrip("x"))
        assert zoom_after_plus > 3.0

        page.keyboard.press("-")
        zoom_after_minus = float(page.locator("#zoom-readout").inner_text().rstrip("x"))
        assert zoom_after_minus < zoom_after_plus

        page.keyboard.press("0")
        assert page.locator("#zoom-readout").inner_text() == "1.0x"
        assert "已重置视图" in page.locator("#ro-note").inner_text()
        reset_label = canvas.get_attribute("aria-label") or ""
        assert "1.0x" in reset_label

        # 5. Visible focus indicator on keyboard focus in both dark and light themes
        theme_btn = page.locator("#btn-theme-toggle")
        assert theme_btn.get_attribute("aria-pressed") == "false"
        for theme in ("dark", "light"):
            if theme == "light":
                theme_btn.click()
                assert theme_btn.get_attribute("aria-pressed") == "true"
                assert "浅色主题" in page.locator("#ro-note").inner_text()
            page.locator("#hotspots-panel input.table-search").focus()
            outline_style = page.evaluate(
                "getComputedStyle(document.activeElement).outlineStyle"
            )
            outline_width = page.evaluate(
                "getComputedStyle(document.activeElement).outlineWidth"
            )
            assert outline_style != "none"
            assert outline_width != "0px"

        # Verify #zoom-readout uses --pcb-text (#A6A6A6) in light theme
        zoom_color = page.evaluate(
            "getComputedStyle(document.getElementById('zoom-readout')).color"
        )
        assert zoom_color == "rgb(166, 166, 166)"

        # Toggling theme back to dark resets aria-pressed and announces change
        theme_btn.click()
        assert theme_btn.get_attribute("aria-pressed") == "false"
        assert "深色主题" in page.locator("#ro-note").inner_text()

        # 6. Zoom button clicks announce zoom level via #ro-note without stealing focus
        page.locator("#btn-zoom-in").click()
        assert "已放大" in page.locator("#ro-note").inner_text()
        assert "1.4x" in page.locator("#ro-note").inner_text()

        page.locator("#btn-zoom-out").click()
        assert "已缩小" in page.locator("#ro-note").inner_text()
        assert "1.0x" in page.locator("#ro-note").inner_text()

        page.locator("#btn-zoom-in").click()
        page.locator("#btn-zoom-reset").click()
        assert "已重置视图" in page.locator("#ro-note").inner_text()
        assert "1.0x" in page.locator("#ro-note").inner_text()

        # 7. Reduced-motion scroll-behavior and locateOnCanvas scrollIntoView guard
        page.evaluate(
            """() => {
              window.__scrollCalls = [];
              const panel = document.getElementById('heatmap-panel');
              const orig = panel.scrollIntoView.bind(panel);
              panel.scrollIntoView = (opts) => {
                window.__scrollCalls.push(opts);
                return orig(opts);
              };
            }"""
        )
        page.emulate_media(reduced_motion="no-preference")
        assert page.evaluate("getComputedStyle(document.documentElement).scrollBehavior") == "smooth"
        hotspot_row.focus()
        page.keyboard.press("Enter")
        assert page.evaluate("window.__scrollCalls.at(-1)?.behavior") == "smooth"

        page.emulate_media(reduced_motion="reduce")
        assert page.evaluate("getComputedStyle(document.documentElement).scrollBehavior") == "auto"
        hotspot_row.focus()
        page.keyboard.press("Enter")
        assert page.evaluate("window.__scrollCalls.at(-1)?.behavior") == "auto"

        # Fallback when window.matchMedia is absent
        page.evaluate("window.__origMatchMedia = window.matchMedia; window.matchMedia = undefined;")
        hotspot_row.focus()
        page.keyboard.press("Enter")
        assert page.evaluate("window.__scrollCalls.at(-1)?.behavior") == "smooth"
        page.evaluate("window.matchMedia = window.__origMatchMedia;")

        # 8. 320px viewport: dynamic sticky nav offset & keyboard table scrolling
        page.set_viewport_size({"width": 320, "height": 568})
        page.evaluate("window.dispatchEvent(new Event('resize'))")
        nav_height = page.evaluate(
            "Math.ceil(document.querySelector('nav.report-nav').getBoundingClientRect().height)"
        )
        nav_offset = page.evaluate(
            "parseFloat(getComputedStyle(document.documentElement)"
            ".getPropertyValue('--report-nav-offset'))"
        )
        assert nav_offset >= nav_height

        for selector in ("#before-after-panel > .table-wrap", "#via-table-panel > .table-wrap"):
            wrap = page.locator(selector)
            assert wrap.get_attribute("tabindex") == "0"
            assert wrap.get_attribute("role") == "region"
            assert (wrap.get_attribute("aria-label") or "").strip() != ""
            wrap.focus()
            outline_style = page.evaluate(
                "getComputedStyle(document.activeElement).outlineStyle"
            )
            assert outline_style != "none"
            can_scroll = page.evaluate(
                "document.activeElement.scrollWidth > document.activeElement.clientWidth"
            )
            assert can_scroll is True
            before_scroll = page.evaluate("document.activeElement.scrollLeft")
            page.keyboard.press("ArrowRight")
            page.wait_for_function(
                "prev => document.activeElement.scrollLeft > prev",
                arg=before_scroll,
                timeout=2000,
            )
            after_scroll = page.evaluate("document.activeElement.scrollLeft")
            assert after_scroll > before_scroll

        browser.close()


class _SecondaryReportParser(HTMLParser):
    """HTMLParser collecting WCAG 2.2 structural facts for shared-shell reports."""

    def __init__(self) -> None:
        super().__init__()
        self.html_attrs: dict[str, str | None] = {}
        self.has_viewport_meta = False
        self.skip_links: list[dict[str, str | None]] = []
        self.header_count = 0
        self.main_count = 0
        self.main_ids: list[str | None] = []
        self.footer_count = 0
        self.h1_count = 0
        self.h1_in_header_count = 0
        self.empty_b_count = 0
        self.heat_scale_spans: list[dict[str, str | None]] = []
        self.buttons_by_id: dict[str, dict[str, str | None]] = {}
        self.canvas_by_id: dict[str, dict[str, str | None]] = {}
        self.output_by_id: dict[str, dict[str, str | None]] = {}
        self.tables_wrapped: list[bool] = []
        self.tbody_wrapped_by_id: dict[str, bool] = {}
        self.content_outside_main: list[str] = []

        self._in_header = False
        self._in_main = False
        self._table_wrap_depth = 0
        self._div_stack: list[bool] = []
        self._current_table_wrapped = False
        self._in_b = False
        self._b_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        cls_tokens = set((attr_map.get("class") or "").split())

        if tag == "html":
            self.html_attrs = attr_map
        elif tag == "meta" and attr_map.get("name") == "viewport":
            self.has_viewport_meta = True
        elif tag == "a" and attr_map.get("href") == "#main-content":
            self.skip_links.append(attr_map)
        elif tag == "header":
            self.header_count += 1
            self._in_header = True
        elif tag == "main":
            self.main_count += 1
            self.main_ids.append(attr_map.get("id"))
            self._in_main = True
        elif tag == "footer":
            self.footer_count += 1
        elif tag == "h1":
            self.h1_count += 1
            if self._in_header:
                self.h1_in_header_count += 1
        elif tag == "b":
            self._in_b = True
            self._b_text = []
        elif tag == "span" and "heat-scale" in cls_tokens:
            self.heat_scale_spans.append(attr_map)
        elif tag == "div":
            is_wrap = "table-wrap" in cls_tokens
            self._div_stack.append(is_wrap)
            if is_wrap:
                self._table_wrap_depth += 1
            if not self._in_main and ({"overview", "grid"} & cls_tokens):
                self.content_outside_main.append(f"div.{','.join(sorted(cls_tokens))}")
        elif tag == "section" and "panel" in cls_tokens and not self._in_main:
            self.content_outside_main.append("section.panel")
        elif tag == "p" and "note" in cls_tokens and not self._in_main:
            self.content_outside_main.append("p.note")
        elif tag == "table":
            self._current_table_wrapped = self._table_wrap_depth > 0
            self.tables_wrapped.append(self._current_table_wrapped)
        elif tag == "tbody":
            tbody_id = attr_map.get("id")
            if tbody_id:
                self.tbody_wrapped_by_id[tbody_id] = self._current_table_wrapped
        elif tag == "button":
            btn_id = attr_map.get("id")
            if btn_id:
                self.buttons_by_id[btn_id] = attr_map
        elif tag == "canvas":
            cid = attr_map.get("id")
            if cid:
                self.canvas_by_id[cid] = attr_map
        elif tag == "output":
            oid = attr_map.get("id")
            if oid:
                self.output_by_id[oid] = attr_map

    def handle_data(self, data: str) -> None:
        if self._in_b:
            self._b_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "header":
            self._in_header = False
        elif tag == "main":
            self._in_main = False
        elif tag == "div" and self._div_stack:
            if self._div_stack.pop():
                self._table_wrap_depth -= 1
        elif tag == "b" and self._in_b:
            if "".join(self._b_text).strip() == "":
                self.empty_b_count += 1
            self._in_b = False
            self._b_text = []


def _sample_stitch_report_payload() -> dict[str, object]:
    import base64
    import struct

    nx, ny = 24, 16
    raw = bytearray()
    for y in range(ny):
        for x in range(nx):
            if x == 0 and y == 0:
                val = 65535  # 无铜
            elif x == 1 and y == 0:
                val = 65534  # 不可达
            else:
                val = int(round((0.5 + 0.15 * x + 0.1 * y) * 100))
            raw.extend(struct.pack("<H", val))

    return {
        "board": "stitch_a11y_board",
        "unserved_count": 1,
        "exempt_count": 0,
        "uncovered_mm2": 3.25,
        "unstitchable_mm2": 0.50,
        "warnings": [],
        "layers": [
            {
                "net": "GND",
                "layer": "BottomLayer",
                "coverage_ratio": 0.92,
                "uncovered_mm2": 3.25,
                "unstitchable_mm2": 0.50,
            }
        ],
        "targets": [
            {
                "net": "CLK_100M",
                "x_mm": 12.5,
                "y_mm": 8.0,
                "ends": [
                    {
                        "served": False,
                        "layer": "TopLayer",
                        "ref_layer": "BottomLayer",
                        "ground_net": "GND",
                        "distance_mm": 4.2,
                    }
                ],
            }
        ],
        "maps": [
            {
                "kind": "return_distance_mm",
                "net": "GND",
                "layer": "BottomLayer",
                "nx": nx,
                "ny": ny,
                "dx_mm": 0.5,
                "origin_mm": [0.0, 0.0],
                "target_mm": 2.0,
                "data": base64.b64encode(bytes(raw)).decode("ascii"),
            }
        ],
        "holes": [],
    }


def test_stitch_report_accessibility_structure() -> None:
    from eprjphys.report.design_tokens import EDS_TOKENS_CSS
    from eprjphys.report.html_report import render_stitch_report

    doc = render_stitch_report(_sample_stitch_report_payload())
    parser = _SecondaryReportParser()
    parser.feed(doc)

    assert parser.html_attrs.get("lang") == "zh-CN"
    assert parser.has_viewport_meta
    assert len(parser.skip_links) == 1
    assert parser.header_count == 1
    assert parser.main_count == 1
    assert parser.main_ids == ["main-content"]
    assert parser.h1_count == 1
    assert parser.h1_in_header_count == 1
    assert parser.empty_b_count == 0
    assert len(parser.heat_scale_spans) == 1
    assert parser.heat_scale_spans[0].get("aria-hidden") == "true"

    # All four tables must be wrapped in .table-wrap
    assert len(parser.tables_wrapped) == 4
    assert all(parser.tables_wrapped)
    for tbody_id in ("benefit", "spots", "layers", "ends"):
        assert parser.tbody_wrapped_by_id.get(tbody_id) is True

    # Canvas and live probe output attributes
    canvas = parser.canvas_by_id["field"]
    assert canvas.get("role") == "img"
    assert canvas.get("tabindex") == "0"
    assert (canvas.get("aria-label") or "").strip() != ""
    assert parser.output_by_id["probe"].get("aria-live") == "polite"

    # Shared a11y CSS, verbatim EDS tokens, keyboard handler, single script, offline guarantee
    assert EDS_TOKENS_CSS in doc
    assert ":focus-visible" in doc
    assert "--int-focus" in doc
    assert "--int-focus-ring" in doc
    assert ".sr-only" in doc
    assert ".table-wrap" in doc
    assert "canvas.onkeydown" in doc
    assert len(re.findall(r"<script\b", doc)) == 1
    assert "http://" not in doc.lower()
    assert "https://" not in doc.lower()


def test_integrity_report_accessibility_structure() -> None:
    from eprjphys.report.design_tokens import EDS_TOKENS_CSS
    from eprjphys.report.integrity import render_html

    doc = render_html({"action": "margins", "rails": []})
    parser = _SecondaryReportParser()
    parser.feed(doc)

    assert parser.html_attrs.get("lang") == "zh-CN"
    assert parser.html_attrs.get("data-theme") == "light"
    assert parser.has_viewport_meta
    assert len(parser.skip_links) == 1
    assert parser.header_count == 1
    assert parser.main_count == 1
    assert parser.main_ids == ["main-content"]
    assert parser.footer_count == 1
    assert parser.h1_count == 1
    assert parser.h1_in_header_count == 1

    # Buttons must declare type="button" and #theme starts with aria-pressed="false"
    assert parser.buttons_by_id["theme"].get("type") == "button"
    assert parser.buttons_by_id["theme"].get("aria-pressed") == "false"
    assert parser.buttons_by_id["print"].get("type") == "button"

    # Styles and script sync checks
    assert EDS_TOKENS_CSS in doc
    assert ".pi-study header h1" in doc
    assert ":focus-visible" in doc
    assert "setAttribute('aria-pressed'" in doc
    assert "http://" not in doc.lower()
    assert "https://" not in doc.lower()


def test_summary_report_accessibility_structure(tmp_path: Path) -> None:
    from eprjphys.report.summary import HotspotSummary, render_offline_html_summary

    summary = HotspotSummary(
        board_name="summary_a11y_board",
        max_ir_drop_mv=32.5,
        steady_temp_c=68.4,
        island_cell_count=2,
        return_path_crossings=1,
        nominal_voltage_v=3.3,
        overall_summary="存在 1 处高速线跨分割。",
        top_findings=["CLK_100M 在 TopLayer 跨过 GND 分割缝。"],
        device_junctions=[
            {
                "refdes": "U1",
                "layer": "TopLayer",
                "power_w": 1.2,
                "junction_temp_c": 88.5,
                "over_temp": False,
            }
        ],
    )
    out = render_offline_html_summary(summary, tmp_path / "summary.html")
    doc = out.read_text(encoding="utf-8")
    parser = _SecondaryReportParser()
    parser.feed(doc)

    assert parser.html_attrs.get("lang") == "zh-CN"
    assert parser.has_viewport_meta
    assert len(parser.skip_links) == 1
    assert parser.header_count == 1
    assert parser.main_count == 1
    assert parser.main_ids == ["main-content"]
    assert parser.h1_count == 1
    assert parser.h1_in_header_count == 1
    assert parser.content_outside_main == []
    assert parser.tables_wrapped == [True]

    # Existing light, dark, and print CSS preserved alongside shared a11y CSS
    assert "@media (prefers-color-scheme: dark)" in doc
    assert "@media print" in doc
    assert ":focus-visible" in doc
    assert ".table-wrap" in doc
    assert ".sr-only" in doc
    assert "http://" not in doc.lower()
    assert "https://" not in doc.lower()


@pytest.mark.browser
def test_secondary_reports_keyboard_and_reflow_in_chromium(tmp_path: Path) -> None:
    from eprjphys.report.html_report import render_stitch_report
    from eprjphys.report.integrity import render_html

    chrome = Path("/usr/bin/google-chrome")
    if not chrome.exists():
        pytest.skip("google-chrome not installed")
    playwright = pytest.importorskip("playwright.sync_api")

    stitch_path = tmp_path / "stitch.html"
    stitch_path.write_text(
        render_stitch_report(_sample_stitch_report_payload()), encoding="utf-8"
    )
    integrity_path = tmp_path / "integrity.html"
    integrity_path.write_text(
        render_html(
            {
                "action": "margins",
                "bandwidth": "full",
                "status": "PASS",
                "profiles": [],
                "budgets": [],
                "warnings": [],
                "dc": None,
                "noise": None,
            }
        ),
        encoding="utf-8",
    )

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=str(chrome),
            headless=True,
            args=["--no-sandbox"],
        )

        # 1. Stitch report keyboard probe and dynamic aria-label
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(stitch_path.as_uri(), wait_until="load")

        canvas = page.locator("#field")
        label = canvas.get_attribute("aria-label") or ""
        assert "GND" in label and "BottomLayer" in label
        canvas.focus()
        page.keyboard.press("Home")
        probe_home = page.locator("#probe").inner_text()
        assert "mm" in probe_home

        page.keyboard.press("ArrowRight")
        probe_right = page.locator("#probe").inner_text()
        assert probe_right != probe_home and "mm" in probe_right

        page.keyboard.press("Shift+ArrowLeft")
        probe_shift = page.locator("#probe").inner_text()
        assert probe_shift != probe_right and "mm" in probe_shift

        # 2. Stitch report 320px viewport reflow: tables scroll inside .table-wrap, no body overflow
        page.set_viewport_size({"width": 320, "height": 640})
        doc_overflow = page.evaluate(
            "document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        assert doc_overflow <= 1

        # 3. Integrity report theme toggle synchronizes aria-pressed with dataset.theme
        page.set_viewport_size({"width": 1280, "height": 900})
        page.goto(integrity_path.as_uri(), wait_until="load")
        theme_btn = page.locator("#theme")
        assert theme_btn.get_attribute("aria-pressed") == "false"
        assert page.evaluate("document.documentElement.dataset.theme") == "light"
        theme_btn.click()
        assert theme_btn.get_attribute("aria-pressed") == "true"
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        theme_btn.click()
        assert theme_btn.get_attribute("aria-pressed") == "false"
        assert page.evaluate("document.documentElement.dataset.theme") == "light"

        browser.close()
