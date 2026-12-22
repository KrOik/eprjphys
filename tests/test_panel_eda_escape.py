"""Model the EDA 4.1 dialog check before dispatching ESC to the PCB tool."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_folded_panel_does_not_claim_pcb_escape() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is unavailable")
    probe = r"""
const assert = require('node:assert/strict');
const { chromium } = require(process.env.EPRJPHYS_PLAYWRIGHT_MODULE || 'playwright');
(async () => {
  const browser = await chromium.launch({channel: process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 900}});
    await page.setContent(`
      <style>
        .lc_modal {position:fixed;inset:0;display:flex;pointer-events:none;z-index:10}
        #eprjphys_main_panel_dialog_box {position:fixed;left:100px;top:80px;pointer-events:auto}
        header {height:28px;display:flex;justify-content:space-between;background:#ddd}
        #board {width:1400px;height:860px}
      </style>
      <iframe id="board" srcdoc="<canvas tabindex='0' width='1300' height='820'></canvas>"></iframe>
      <div class="lc_modal" data-render="react" mask="false" id="eprjphys_main_panel">
        <div id="eprjphys_main_panel_dialog_box"><div style="width:1080px;height:720px">
          <header tabindex="0" data-dialog-tagitem="lc_modal_dialog__header">
            <span class="dialog-title">EprjPhys</span>
            <div><button data-test="fold-up">–</button><button>□</button>
            <button data-test="close">×</button></div>
          </header>
          <div id="content" data-dialog-tagitem="lc_modal_dialog__body">
            <iframe width="1080" height="692"></iframe>
          </div>
        </div></div>
      </div>`);
    await page.addScriptTag({path: 'jlc-extension/dist/index.js'});
    await page.evaluate(async () => {
      const panel = document.querySelector('.lc_modal');
      const button = panel.querySelector('button');
      const body = document.querySelector('#content');
      window.eda = {sys_IFrame: {openIFrame: async (...args) => {
        const opts = args.at(-1);
        button.onclick = () => {
          body.hidden = !body.hidden;
          button.dataset.test = body.hidden ? 'fold-down' : 'fold-up';
          body.parentElement.style.height = body.hidden ? 'auto' : '720px';
          opts.buttonCallbackFn('minimize');
        };
        return true;
      }}};
      window.cancels = 0;
      // PCB events arrive through its own frame. EDA checks the top dialog
      // even when the event never bubbles through the plugin's host window.
      const routeKey = ev => {
        if (ev.key !== 'Escape' || !ev.isTrusted || ev.defaultPrevented) return;
        if ([...document.querySelectorAll('.lc_modal')].some(el =>
          getComputedStyle(el).display === 'flex')) return;
        window.cancels++;
      };
      window.addEventListener('keydown', routeKey);
      document.querySelector('#board').contentWindow.addEventListener('keydown', routeKey);
      await window.edaEsbuildExportName.eprjphysWorkbenchReveal();
    });
    const fold = page.locator('header button').first();
    const panel = page.locator('.lc_modal');
    const count = () => page.evaluate(() => window.cancels);
    await fold.click();
    await page.waitForSelector('[data-eprjphys-collapsed]', {state: 'attached', timeout: 3000});
    await page.frameLocator('#board').locator('canvas').click({position:{x:20,y:400}});
    await page.keyboard.press('Escape');
    assert.equal(await count(), 1, 'PCB frame ESC was consumed by the folded dialog');
    await page.locator('header').click({position:{x:12,y:12}});
    await page.keyboard.press('Escape');
    assert.equal(await count(), 2, 'title ESC did not reach the native handler exactly once');
    await panel.evaluate(el => el.style.display = 'none');
    assert.ok(await panel.isHidden());
    await panel.evaluate(el => el.style.display = 'flex');
    await fold.click();
    assert.equal(await panel.evaluate(el => getComputedStyle(el).display), 'flex');
    await page.keyboard.press('Escape');
    assert.equal(await count(), 2, 'expanded dialog must own ESC again');
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
    result = subprocess.run(
        [node, "-e", probe], cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=45,
    )
    if any(msg in result.stderr for msg in (
        "Cannot find module 'playwright'", "Executable doesn't exist",
    )):
        pytest.skip("Playwright or its browser is unavailable")
    assert result.returncode == 0, result.stderr
