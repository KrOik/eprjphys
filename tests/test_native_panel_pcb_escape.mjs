// Run after build_iframe.py. An EDA board has its own window: its keydown
// never bubbles to the parent, so listening for ESC on the parent cannot fix it.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.EPRJPHYS_PLAYWRIGHT_MODULE || 'playwright');
const html = fileURLToPath(new URL('../jlc-extension/iframe/index.html', import.meta.url));
const browser = await chromium.launch({ channel: process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL });
try {
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.hostname !== 'host.test') return route.abort();
    if (url.pathname === '/panel') return route.fulfill({ path: html, contentType: 'text/html' });
    return route.fulfill({ contentType: 'text/html', body: `
      <style>.lc_modal {display:flex;position:fixed;top:300px;z-index:10001}</style>
      <iframe id="board" srcdoc="<canvas tabindex='0'></canvas>"></iframe>
      <div class="lc_modal" data-render="react" id="iframe-testuuid-eprjphys_main_panel"
           mask="false" esc="true">
        <div style="height:400px">
          <button id="fold">Fold</button>
          <div data-dialog-tagitem="lc_modal_dialog__body" id="content">
            <iframe width="800" height="360" src="/panel"></iframe>
          </div>
        </div>
      </div>` });
  });
  await page.goto('http://host.test/');
  await page.waitForFunction(() => document.querySelector('#content iframe')
    .contentWindow.__EPRJPHYS_EDS__, null, { timeout: 10000 });
  await page.evaluate(() => {
    const body = document.querySelector('#content');
    document.querySelector('#fold').onclick = () => {
      const folding = body.style.display !== 'none';
      body.style.display = folding ? 'none' : 'block';
      body.parentElement.style.height = folding ? 'auto' : '400px';
    };
    window.keys = [];
    // EDA 4.1 checks for visible flex dialogs before dispatching pcb_hotkey.
    document.querySelector('#board').contentWindow.addEventListener('keydown', ev => {
      if (ev.key !== 'Escape') return;
      if ([...document.querySelectorAll('.lc_modal')].some(el =>
        getComputedStyle(el).display === 'flex')) return;
      window.keys.push([ev.isTrusted, ev.defaultPrevented]);
    });
  });
  const panel = page.locator('.lc_modal');
  const press = async () => {
    await page.frameLocator('#board').locator('canvas').click();
    await page.keyboard.press('Escape');
    return page.evaluate(() => window.keys.splice(0));
  };
  for (let i = 0; i < 3; i++) {
    await page.click('#fold');
    assert.deepEqual(await press(), [[true, false]]);
    assert.equal(await panel.getAttribute('esc'), 'false');
    await panel.evaluate(el => el.style.display = 'none');
    assert.ok(await panel.isHidden());
    await panel.evaluate(el => el.style.display = 'flex');
    assert.deepEqual(await press(), [[true, false]]);
    await page.click('#fold');
    assert.equal(await panel.getAttribute('esc'), 'true');
    assert.deepEqual(await press(), []);
  }
  assert.deepEqual(errors, []);
  console.log('Native EDA panel: PCB ESC, hide/show and restore passed');
} finally {
  await browser.close();
}
