"""Tests for EDS.DialogFocus (including AboutModal) and EDS.bindKeyboardRow.

Verifies WCAG 2.2 SC 2.1.1 Keyboard, SC 2.1.2 No Keyboard Trap, and SC 2.4.3 Focus Order
across the four modal/drawer surfaces (#edsConfirmBackdrop, #edsConnectBackdrop,
#silkExtLinkModal, #fltCustomModal), AboutModal, and interactive rows in physics_tabs.js,
ws_versions.js, and integrity.js.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.browser

REPO_ROOT = Path(__file__).resolve().parents[1]
IFRAME_HTML = REPO_ROOT / "jlc-extension" / "iframe" / "index.html"

_TAB_STOPS_FN = """
const _tabStops = (root) => {
  const sel = 'a[href], button, input:not([type="hidden"]), select, textarea, summary, [tabindex]';
  return [...root.querySelectorAll(sel)].filter((el) =>
    el instanceof HTMLElement && el.tabIndex >= 0 && !el.matches(':disabled') &&
    !el.closest('[hidden], [inert]') && el.getClientRects().length > 0 &&
    getComputedStyle(el).visibility === 'visible'
  );
};
"""


def _launch_browser(driver):
    channel = os.getenv("EPRJPHYS_PLAYWRIGHT_CHANNEL")
    launch_kwargs: dict[str, object] = {"args": ["--no-sandbox"]}
    chrome_path = Path("/usr/bin/google-chrome")
    if channel:
        launch_kwargs["channel"] = channel
    elif chrome_path.is_file():
        launch_kwargs["executable_path"] = str(chrome_path)
    return driver.chromium.launch(**launch_kwargs)


def _is_open_by_class(page, elem_id: str) -> bool:
    return bool(
        page.evaluate(f"document.getElementById('{elem_id}')?.classList.contains('open')")
    )


def test_dialog_focus_and_about_modal_keyboard_lifecycle() -> None:
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as driver:
        try:
            browser = _launch_browser(driver)
        except pw.Error as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_default_timeout(8000)
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))

        html = IFRAME_HTML.read_text(encoding="utf-8")
        page.route(
            "**/*",
            lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=html)
            if route.request.resource_type == "document"
            else route.abort(),
        )
        page.goto("http://dialog-focus.test/")
        assert not errors, errors

        def assert_tab_trapped(container_sel: str) -> None:
            bounds = page.evaluate(
                "(sel) => {"
                + _TAB_STOPS_FN
                + "const stops = _tabStops(document.querySelector(sel));"
                + "return { count: stops.length }; }",
                container_sel,
            )
            assert bounds["count"] >= 2, f"Expected >=2 stops in {container_sel}, got {bounds}"
            page.evaluate(
                "(sel) => {"
                + _TAB_STOPS_FN
                + "_tabStops(document.querySelector(sel)).at(-1).focus(); }",
                container_sel,
            )
            page.keyboard.press("Tab")
            after_tab = page.evaluate(
                "(sel) => {"
                + _TAB_STOPS_FN
                + "const root = document.querySelector(sel);"
                + "const stops = _tabStops(root);"
                + "return { inside: root.contains(document.activeElement),"
                + " isFirst: document.activeElement === stops[0] }; }",
                container_sel,
            )
            assert after_tab["inside"] and after_tab["isFirst"], (
                f"Tab did not wrap to first control in {container_sel}: {after_tab}"
            )
            page.keyboard.press("Shift+Tab")
            after_shift = page.evaluate(
                "(sel) => {"
                + _TAB_STOPS_FN
                + "const root = document.querySelector(sel);"
                + "const stops = _tabStops(root);"
                + "return { inside: root.contains(document.activeElement),"
                + " isLast: document.activeElement === stops.at(-1) }; }",
                container_sel,
            )
            assert after_shift["inside"] and after_shift["isLast"], (
                f"Shift+Tab did not wrap to last control in {container_sel}: {after_shift}"
            )

        # 1) #edsConnectBackdrop + nested #edsConfirmBackdrop
        page.locator("#btnOpenSettings").focus()
        page.keyboard.press("Enter")
        assert _is_open_by_class(page, "edsConnectBackdrop")
        assert page.evaluate("document.activeElement?.id") == "cfgOwner"
        assert_tab_trapped("#edsConnectBackdrop")

        # Trigger #edsConfirmBackdrop from #btnClearVault inside #edsConnectBackdrop
        page.locator("#btnClearVault").focus()
        page.keyboard.press("Enter")
        assert _is_open_by_class(page, "edsConfirmBackdrop")
        assert page.evaluate("document.activeElement?.id") == "btnConfirmCancel"
        assert_tab_trapped("#edsConfirmBackdrop")

        # Escape closes #edsConfirmBackdrop first and restores focus to #btnClearVault
        page.keyboard.press("Escape")
        assert not _is_open_by_class(page, "edsConfirmBackdrop")
        assert _is_open_by_class(page, "edsConnectBackdrop")
        assert page.evaluate("document.activeElement?.id") == "btnClearVault"

        # Second Escape closes #edsConnectBackdrop and restores focus to #btnOpenSettings
        page.keyboard.press("Escape")
        assert not _is_open_by_class(page, "edsConnectBackdrop")
        assert page.evaluate("document.activeElement?.id") == "btnOpenSettings"

        # 2) #silkExtLinkModal
        page.click("#btnRailSilkscreen")
        page.wait_for_selector("#silkscreenWorkbenchPanel", state="visible")
        page.evaluate(
            "document.getElementById('silkSourceCard')?.classList.remove('wb-inactive')"
        )
        page.locator("#btnSilkSourceLink").scroll_into_view_if_needed()
        page.wait_for_selector("#btnSilkSourceLink", state="visible")
        page.locator("#btnSilkSourceLink").focus()
        page.keyboard.press("Enter")
        assert not page.evaluate("document.getElementById('silkExtLinkModal').hidden")
        assert page.evaluate("document.activeElement?.id") == "btnSilkExtCancel"
        assert_tab_trapped("#silkExtLinkModal")
        page.keyboard.press("Escape")
        assert page.evaluate("document.getElementById('silkExtLinkModal').hidden")
        assert page.evaluate("document.activeElement?.id") == "btnSilkSourceLink"

        # 3) #fltCustomModal
        page.click("#btnRailFilter")
        page.evaluate("""() => {
          let cur = document.querySelector('[data-flt-add-custom="1"]');
          while (cur && cur !== document.body) {
            cur.classList?.remove('wb-inactive');
            cur = cur.parentElement;
          }
        }""")
        add_btn = page.locator('[data-flt-add-custom="1"]')
        add_btn.scroll_into_view_if_needed()
        add_btn.wait_for(state="visible")
        add_btn.focus()
        page.keyboard.press("Enter")
        assert not page.evaluate("document.getElementById('fltCustomModal').hidden")
        assert page.evaluate("document.activeElement?.id") == "fltCustomName"
        assert_tab_trapped("#fltCustomModal")
        page.keyboard.press("Escape")
        assert page.evaluate("document.getElementById('fltCustomModal').hidden")
        assert page.evaluate("document.activeElement?.getAttribute('data-flt-add-custom')") == "1"

        # 4) AboutModal (scale preview modal) backed by EDS.DialogFocus
        page.click("#btnRailAbout")
        open_scale = page.locator("#btnOpenScalePreview")
        open_scale.wait_for(state="visible")
        open_scale.focus()
        page.keyboard.press("Enter")
        assert _is_open_by_class(page, "scalePreviewBackdrop")
        assert page.evaluate("document.activeElement?.id") == "btnCloseScalePreview"
        assert_tab_trapped("#scalePreviewBackdrop")
        page.click("#scalePreviewBackdrop .about-maximize")
        assert page.evaluate(
            "document.querySelector('#scalePreviewBackdrop .jlc-rules-dialog')"
            ".classList.contains('maximized')"
        )
        page.keyboard.press("Escape")
        assert not _is_open_by_class(page, "scalePreviewBackdrop")
        assert page.evaluate("document.activeElement?.id") == "btnOpenScalePreview"

        assert not errors, errors
        browser.close()


def test_keyboard_rows_and_integrity_locate_buttons() -> None:
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as driver:
        try:
            browser = _launch_browser(driver)
        except pw.Error as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_default_timeout(8000)
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))

        html = IFRAME_HTML.read_text(encoding="utf-8")
        html = html.replace(
            "return {\n      EDS, WS_ORDER, Router\n    };",
            "window.__TEST_EDS__ = EDS;\n    return {\n      EDS, WS_ORDER, Router\n    };",
        )
        html = html.replace(
            "return {\n      GndCharts, GndField, GndWorkbench\n    };",
            "window.__TEST_INTEGRITY__ = IntegrityView;\n"
            "    return {\n      GndCharts, GndField, GndWorkbench\n    };",
        )
        page.route(
            "**/*",
            lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=html)
            if route.request.resource_type == "document"
            else route.abort(),
        )
        page.goto("http://keyboard-rows.test/")
        assert not errors, errors

        # 1) Direct EDS.bindKeyboardRow contract test
        row_res = page.evaluate("""() => {
          const host = document.createElement('div');
          host.innerHTML = `
            <div class="t-row" id="r1">
              Row 1 <button type="button" id="b1">Nested</button>
              <a href="#x" id="a1">Link</a>
            </div>
            <div class="t-row" id="r2">Row 2 <input id="i1" type="text" /></div>
          `;
          document.body.appendChild(host);
          const rows = host.querySelectorAll('.t-row');
          const log = [];
          document.getElementById('b1').addEventListener('click', () => log.push('btn'));
          rows.forEach((r, idx) => {
            window.__TEST_EDS__.bindKeyboardRow(
              r, () => log.push('row:' + idx), { selectGroup: rows, selected: idx === 0 }
            );
          });

          const r1 = document.getElementById('r1');
          const r2 = document.getElementById('r2');
          const b1 = document.getElementById('b1');
          const evOpts = (key) => ({ key, bubbles: true, cancelable: true });

          const spaceEv = new KeyboardEvent('keydown', evOpts(' '));
          r2.dispatchEvent(spaceEv);

          const btnEnterEv = new KeyboardEvent('keydown', evOpts('Enter'));
          b1.dispatchEvent(btnEnterEv);
          b1.click();

          const enterEv = new KeyboardEvent('keydown', evOpts('Enter'));
          r1.dispatchEvent(enterEv);

          return {
            tab1: r1.getAttribute('tabindex'),
            tab2: r2.getAttribute('tabindex'),
            spacePrevented: spaceEv.defaultPrevented,
            btnEnterPrevented: btnEnterEv.defaultPrevented,
            aria1: r1.getAttribute('aria-selected'),
            aria2: r2.getAttribute('aria-selected'),
            log,
          };
        }""")
        assert row_res["tab1"] == "0" and row_res["tab2"] == "0"
        assert row_res["spacePrevented"] is True
        assert row_res["btnEnterPrevented"] is False
        assert row_res["aria1"] == "true" and row_res["aria2"] == "false"
        assert row_res["log"] == ["row:1", "btn", "row:0"]

        # 2) integrity.js hot loops and victim segments keyboard selection + locate button
        integrity_res = page.evaluate("""() => {
          const mountEl = document.createElement('div');
          mountEl.id = 'testIntegrityMount';
          document.body.appendChild(mountEl);
          const located = [];
          const fieldData = {
            height_mm: 1, x_mm: [0, 10], y_mm: [0, 10],
            e_v_m: [[1, 2], [3, 4]], h_a_m: [[0.1, 0.2], [0.3, 0.4]],
          };
          const hotLoops = [
            {
              branch: 'Q1', net: 'SW_NODE', start: 'U1', start_pin: '1',
              end: 'L1', end_pin: '1', length_mm: 5.5, via_count: 2,
              weight: 0.6, path_mm: [[1, 2], [3, 4]],
            },
            {
              branch: 'C1', net: 'GND', start: 'C1', start_pin: '2',
              end: 'U1', end_pin: '4', length_mm: 4.1, via_count: 1,
              weight: 0.4, return_path: true, path_mm: [[5, 6], [7, 8]],
            },
          ];
          const data = {
            action: 'crosstalk',
            bandwidth: 'full',
            status: 'PASS',
            profiles: [],
            budgets: [],
            warnings: [],
            noise: {
              preview: false,
              sources: [{
                net: 'SW1',
                source: { name: 'SW1', loop_nh: 4.2 },
                frequency_hz: [1e6, 2e6],
                field_hz: 1e6,
                field: fieldData,
                hot_loops: hotLoops,
                victims: [{
                  net: 'FB_SENS',
                  connected: true,
                  segments: [
                    { layer: 'Top', start: [0, 0], end: [10, 0] },
                    { layer: 'Top', start: [10, 0], end: [10, 10] },
                  ],
                  high: {
                    full: {
                      peak_mv: 12.5,
                      margin_pct: 80,
                      peak_index: 0,
                      segment_mv: [4.5, 8.0],
                      spectrum_mv: [[1, 2], [1, 2], [1, 2], [3, 6]],
                      waves_mv: [[1, 2], [1, 2], [1, 2], [3, 6]],
                    },
                  },
                }],
              }],
            },
          };
          window.__TEST_INTEGRITY__.mount(mountEl, data, (target) => located.push(target));

          const loopRows = [...mountEl.querySelectorAll('.pi-hotloops [data-row]')];
          const segRows = [...mountEl.querySelectorAll('.pi-segments [data-row]')];
          const kbd = (key) => new KeyboardEvent(
            'keydown', { key, bubbles: true, cancelable: true }
          );

          loopRows[1].dispatchEvent(kbd(' '));
          const loop1Selected = loopRows[1].getAttribute('aria-selected');
          loopRows[1].querySelector('[data-pi-locate-loop="1"]').click();

          segRows[1].dispatchEvent(kbd('Enter'));
          const seg1Selected = segRows[1].getAttribute('aria-selected');
          segRows[1].querySelector('[data-pi-locate-seg="1"]').click();

          return {
            loopTabIndices: loopRows.map((r) => r.getAttribute('tabindex')),
            segTabIndices: segRows.map((r) => r.getAttribute('tabindex')),
            loop1Selected,
            seg1Selected,
            located,
          };
        }""")
        assert integrity_res["loopTabIndices"] == ["0", "0"]
        assert integrity_res["segTabIndices"] == ["0", "0"]
        assert integrity_res["loop1Selected"] == "true"
        assert integrity_res["seg1Selected"] == "true"
        assert len(integrity_res["located"]) == 2
        assert integrity_res["located"][0]["net"] == "GND"
        assert integrity_res["located"][1]["net"] == "FB_SENS"

        assert not errors, errors
        browser.close()
