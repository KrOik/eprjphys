// Exercise the assembled iframe with the actual worker entry and a minimal SDK.
// The PCB has its own event loop. Its trusted Escape never bubbles to the panel.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.EPRJPHYS_PLAYWRIGHT_MODULE || 'playwright');
const extension = new URL('../jlc-extension/', import.meta.url);
const html = process.env.EPRJPHYS_PANEL_HTML || fileURLToPath(new URL('iframe/index.html', extension));
const entry = process.env.EPRJPHYS_PANEL_ENTRY || fileURLToPath(new URL('dist/index.js', extension));
const browser = await chromium.launch({ channel: process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL });

async function check(origin) {
  const page = await browser.newPage({viewport: {width: 1440, height: 900}, colorScheme: 'light'});
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/panel') return route.fulfill({ path: html, contentType: 'text/html' });
    if (url.href !== 'https://host.test/') return route.abort();
    return route.fulfill({contentType: 'text/html', body: `
      <html data-theme="dark"><style>
        #board {width:1400px;height:840px}
        #dialog {position:fixed;top:50px;left:120px;display:flex}
      </style>
      <button id="open">EprjPhys</button>
      <iframe id="board" srcdoc="<canvas width='1350' height='820' tabindex='0'></canvas>"></iframe>
      <div id="dialog" esc="true"><iframe width="1080" height="720" src="${origin}/panel"></iframe></div>
      </html>`});
  });
  // The test driver connects the two SDK endpoints even across isolated origins.
  await page.exposeBinding('sdkHide', async (_, id) => page.evaluate(panelId => {
    window.calls.push(['hide', panelId]);
    if (window.failHide) return false;
    document.querySelector('#dialog').style.display = 'none';
    return true;
  }, id));
  await page.addInitScript(() => {
    if (location.pathname !== '/panel') return;
    window.sdkTheme = 'dark';
    window.eda = {
      sys_IFrame: {hideIFrame: id => window.sdkHide(id)},
      sys_Window: {getCurrentTheme: async () => window.sdkTheme},
    };
  });
  await page.goto('https://host.test/');
  const frame = page.frames().find(f => f.url() === origin + '/panel');
  await frame.waitForFunction(() => window.__EPRJPHYS_EDS__ && document.documentElement.dataset.theme === 'dark');
  if (origin !== 'https://host.test') {
    assert.equal(await frame.evaluate(() => {
      try { return parent.document.title; } catch (error) { return error.name; }
    }), 'SecurityError', 'test must run with real origin isolation');
  }
  await page.addScriptTag({path: entry});
  await page.evaluate(async () => {
    const dialog = document.querySelector('#dialog');
    window.keys = [];
    window.calls = [];
    window.eda = {sys_IFrame: {
      openIFrame: async (path, w, h, id, opts) => {
        calls.push(['open', id]);
        window.opts = opts;
        return true;
      },
      showIFrame: async id => {
        calls.push(['show', id]);
        dialog.style.display = 'flex';
        return true;
      },
    }};
    document.querySelector('#board').contentWindow.addEventListener('keydown', ev => {
      // EDA 4.1 checks for a visible dialog before dispatching the PCB shortcut.
      if (ev.key === 'Escape' && getComputedStyle(dialog).display !== 'flex') {
        keys.push([ev.isTrusted, ev.defaultPrevented]);
      }
    });
    const reveal = window.edaEsbuildExportName.eprjphysWorkbenchReveal;
    document.querySelector('#open').onclick = reveal;
    await reveal();
  });
  const id = 'eprjphys_main_panel';
  const panel = page.locator('#dialog');
  const back = frame.getByRole('button', {name: '返回 PCB', exact: true});
  const press = async () => {
    await page.frameLocator('#board').locator('canvas').click({position: {x: 25, y: 300}});
    await page.keyboard.press('Escape');
    return page.evaluate(() => window.keys.splice(0));
  };
  assert.deepEqual(await page.evaluate(() => [opts.minimizeButton, opts.maximizeButton, opts.grayscaleMask]),
    [false, true, false]);
  await frame.locator('#edsRail [data-ws="review"]').click();
  await frame.evaluate(() => { window.savedWorkspace = window.__EPRJPHYS_EDS__.store; });
  for (let cycle = 0; cycle < 3; cycle++) {
    await back.click();
    await panel.waitFor({state: 'hidden'});
    assert.equal(await panel.getAttribute('esc'), 'true');
    assert.deepEqual(await press(), [[true, false]]);
    await page.locator('#open').click();
    await back.waitFor({state: 'visible'});
    assert.equal(await frame.evaluate(() =>
      window.__EPRJPHYS_EDS__.store === window.savedWorkspace && window.__EPRJPHYS_EDS__.router.current() === 'review'
    ), true);
    assert.deepEqual(await press(), []);
  }
  assert.deepEqual(await page.evaluate(() => calls), [
    ['open', id], ...Array.from({length: 3}, () => [['hide', id], ['show', id]]).flat(),
  ]);
  await page.evaluate(() => { window.failHide = true; });
  await back.click();
  await frame.locator('#bannerText').filter({hasText: '未确认隐藏'}).waitFor();
  assert.ok(await back.isEnabled());
  assert.ok(await panel.isVisible());
  await frame.evaluate(() => {
    window.eda.sys_Window.getCurrentTheme = () => Promise.reject(new DOMException('blocked', 'SecurityError'));
    window.dispatchEvent(new Event('focus'));
  });
  await frame.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  await page.emulateMedia({colorScheme: 'dark'});
  await frame.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  await frame.evaluate(() => {
    window.eda.sys_Window.getCurrentTheme = async () => 'light';
    window.dispatchEvent(new Event('focus'));
  });
  await frame.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  assert.deepEqual(errors, []);
  await page.close();
  console.log('Passed SDK hide/show, PCB Escape, workspace and theme on ' + origin);
}

try {
  for (const origin of process.argv.slice(2).length ? process.argv.slice(2) : ['https://host.test', 'https://plugin.test']) {
    await check(origin);
  }
} finally {
  await browser.close();
}
