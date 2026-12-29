"""The host owns dragging, maximize and restore, even for legacy React markup."""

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
<!-- The SDK hide/show path is used when the PCB canvas is in its own frame.
     An in-process canvas enables the separate native folding contract. -->
<iframe id="board" style="border:0" srcdoc="<canvas tabindex='0'></canvas>"></iframe>
<div class="lc_modal" data-render="react" id="iframe-test-eprjphys_main_panel" esc="true">
  <div id="panel_dialog_box" style="position:fixed;left:120px;top:60px">
    <div id="dialog" style="width:1080px;height:720px">
      <header data-dialog-tagitem="lc_modal_dialog__header">
        <span>Title</span><div><button id="fold" data-test="fold-up">Fold</button>
        <button id="max">Max</button></div>
      </header>
      <div id="content" data-dialog-tagitem="lc_modal_dialog__body">
        <iframe width="100%" height="100%" src="/panel"></iframe>
      </div>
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
  root.onpointerdown = event => {
    if (!event.target.matches('span') || dialog.dataset.maximized === 'true' ||
        getComputedStyle(root).display !== 'flex') return;
    const rect = box.getBoundingClientRect();
    root.setPointerCapture(event.pointerId);
    root.onpointerup = up => {
      box.style.left = Math.min(innerWidth - rect.width, rect.x + up.x - event.x) + 'px';
      box.style.top = Math.min(innerHeight - rect.height, rect.y + up.y - event.y) + 'px';
      root.onpointerup = null;
    };
  };
</script>
"""


def test_native_drag_maximize_and_sdk_visibility_do_not_compete():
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
            window.eda = {
              sys_IFrame: {
                openIFrame: async (path, w, h, id, opts) => {
                  fold.hidden = !opts.minimizeButton;
                  return true;
                },
                hideIFrame: async () => { root.style.display = 'none'; return true; },
                showIFrame: async () => { root.style.display = 'flex'; return true; }
              }
            };
          } else window.eda = parent.eda;
        """)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route(
            "**/*",
            lambda route: route.fulfill(
                content_type="text/html",
                body=panel if route.request.url.endswith("/panel") else HOST,
            ),
        )
        page.goto("http://host.test/")
        page.wait_for_function(
            "document.querySelector('#content iframe').contentWindow.__EPRJPHYS_EDS__"
        )
        box = page.locator("#panel_dialog_box")
        fold = page.locator("#fold")
        maximize = page.locator("#max")
        page.add_script_tag(path=str(builder.parent / "dist" / "index.js"))
        reveal = "edaEsbuildExportName.eprjphysWorkbenchReveal()"
        assert page.evaluate(reveal)
        assert fold.is_hidden()
        back = page.frame_locator("#content iframe").locator("#btnReturnToPcb")

        def round_trip():
            before = box.bounding_box()
            back.click()
            page.locator(".lc_modal").wait_for(state="hidden")
            assert page.evaluate("document.elementFromPoint(500, 400).id") == "board"
            assert page.evaluate(reveal)
            back.wait_for(state="visible")
            assert box.bounding_box() == before
            assert page.locator(".lc_modal").get_attribute("esc") == "true"

        for dx, dy in [(40, 60), (-40, -60)]:
            rect = box.bounding_box()
            page.mouse.move(rect["x"] + 5, rect["y"] + 5)
            page.mouse.down()
            page.mouse.move(rect["x"] + 5 + dx, rect["y"] + 5 + dy, steps=4)
            page.mouse.up()
            moved = dict(x=rect["x"] + dx, y=rect["y"] + dy, width=1080, height=720)
            assert box.bounding_box() == moved
            round_trip()
            maximize.click()
            assert box.bounding_box() == dict(x=0, y=32, width=1440, height=868)
            round_trip()
            maximize.click()
            assert box.bounding_box() == moved

        # Even if an old host folds the body itself, it alone owns that state.
        # Repeated React changes must not trigger writes or fake clicks.
        page.evaluate("""() => {
          fold.click();
          for (let i = 0; i < 30; i++) root.style.display = i % 2 ? 'flex' : 'none';
        }""")
        assert page.evaluate(reveal)
        assert page.locator("#content").is_hidden()
        assert page.locator(".lc_modal").get_attribute("esc") == "true"
        assert page.evaluate("root.style.display") == "flex"
        assert box.bounding_box()["width"] == 150
        page.evaluate("fold.click()")
        assert back.is_visible()
        assert not errors
        browser.close()
