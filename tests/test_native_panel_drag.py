"""EDA 4.1 measures the outer box and looks up a flex dialog at drag start."""

import os
import runpy
from pathlib import Path

import pytest


HOST = """
<style>
  body {margin:0}
  #board {width:100vw;height:100vh}
  .lc_modal {position:fixed;top:0;left:0;display:flex}
  header {display:flex;justify-content:space-between;height:28px;user-select:none}
</style>
<canvas id="board" tabindex="0"></canvas>
<div class="lc_modal" data-render="react" id="iframe-test-eprjphys_main_panel" esc="true">
  <div id="panel_dialog_box" style="position:fixed;left:120px;top:60px">
    <div id="dialog" style="width:1080px;height:720px">
      <header data-dialog-tagitem="lc_modal_dialog__header">
        <span>Title</span><div><button id="fold" data-test="fold-up">Fold</button><button id="max">Max</button></div>
      </header>
      <div id="content" data-dialog-tagitem="lc_modal_dialog__body"><iframe src="/panel"></iframe></div>
    </div>
  </div>
</div>
<script>
  const box = document.querySelector('#panel_dialog_box');
  const root = box.parentElement;
  let normal;
  fold.onclick = () => {
    const closing = content.style.display !== 'none';
    fold.dataset.test = closing ? 'fold-down' : 'fold-up';
    const width = closing ? 150 : 1080;
    box.style.left = parseFloat(box.style.left) + parseFloat(dialog.style.width) - width + 'px';
    dialog.style.width = width + 'px';
    dialog.style.height = closing ? 'auto' : normal ? '100%' : '720px';
    content.style.display = closing ? 'none' : 'block';
  };
  max.onclick = () => {
    if (content.style.display === 'none') fold.click();
    if (normal) {
      [box.style.cssText, dialog.style.cssText] = normal;
      normal = null;
    } else {
      normal = [box.style.cssText, dialog.style.cssText];
      box.style.cssText = 'position:fixed;top:32px;left:0;width:100%;height:calc(100vh - 32px)';
      dialog.style.width = dialog.style.height = '100%';
    }
    dialog.dataset.maximized = String(!!normal);
  };
  // The delegated host listener is registered before the iframe starts up.
  root.onmousedown = event => {
    if (!event.target.matches('span') || dialog.dataset.maximized === 'true' ||
        getComputedStyle(root).display !== 'flex') return;
    const rect = box.getBoundingClientRect();
    document.onmouseup = up => {
      box.style.left = Math.min(innerWidth - rect.width, rect.x + up.x - event.x) + 'px';
      box.style.top = Math.min(innerHeight - rect.height, rect.y + up.y - event.y) + 'px';
      document.onmouseup = null;
    };
  };
</script>
"""


def test_fold_after_double_click_or_maximize_releases_canvas_and_drags():
    pw = pytest.importorskip("playwright.sync_api")
    builder = Path(__file__).resolve().parents[1] / "jlc-extension" / "build_iframe.py"
    panel = runpy.run_path(str(builder))["assemble"]()
    with pw.sync_playwright() as driver:
        channel = os.getenv("EPRJPHYS_PLAYWRIGHT_CHANNEL")
        if not channel and not Path(driver.chromium.executable_path).exists():
            channel = "chrome"
        try:
            browser = driver.chromium.launch(channel=channel)
        except pw.Error as exc:
            if "Executable doesn't exist" in str(exc) or "not found" in str(exc):
                pytest.skip("Chrome unavailable")
            raise
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.set_default_timeout(5000)
        page.add_init_script("""
          if (window === top) {
            const handlers = new Map();
            window.eda = {
              sys_MessageBus: {
                subscribe: (topic, callback) => handlers.set(topic, callback),
                publish: (topic, value) => handlers.get(topic)?.(value)
              },
              sys_IFrame: {
                openIFrame: async () => false,
                showIFrame: async () => { root.style.display = 'flex'; return true; }
              }
            };
          } else window.eda = parent.eda;
        """)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", lambda route: route.fulfill(
            content_type="text/html", body=panel if route.request.url.endswith("/panel") else HOST,
        ))
        page.goto("http://host.test/")
        page.wait_for_function("document.querySelector('iframe').contentWindow.__EPRJPHYS_EDS__")
        box = page.locator("#panel_dialog_box")
        fold = page.locator("#fold")
        maximize = page.locator("#max")
        page.add_script_tag(path=str(builder.parent / "dist" / "index.js"))
        fold.click()
        for _ in range(2):
            assert page.evaluate("edaEsbuildExportName.eprjphysWorkbenchReveal()")
            assert page.locator("#content").is_visible()
            assert box.bounding_box()["width"] == 1080
            assert page.locator(".lc_modal").get_attribute("esc") == "true"

        def drag():
            rect = box.bounding_box()
            assert (rect["width"], rect["height"]) == (150, 28)
            assert 0 <= rect["x"] <= 1290
            assert page.evaluate("document.elementFromPoint(500, 400).id") == "board"
            page.mouse.move(rect["x"] + 5, rect["y"] + 5)
            page.mouse.down()
            assert page.locator(".lc_modal").evaluate("el => getComputedStyle(el).display") != "flex"
            page.mouse.move(25, 855, steps=4)
            page.mouse.up()
            assert box.bounding_box() == dict(x=20, y=850, width=150, height=28)

        fold.click()
        fold.dblclick()
        drag()
        maximize.click()
        full = box.bounding_box()
        assert full == dict(x=0, y=32, width=1440, height=868)
        fold.click()
        drag()
        fold.click()
        assert box.bounding_box() == full
        fold.click()
        maximize.click()
        assert box.bounding_box()["width"] == 1080
        assert not errors
        browser.close()
