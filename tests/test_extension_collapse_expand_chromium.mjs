#!/usr/bin/env node
/**
 * Exhaustive Headless Chromium E2E Harness for jlc-extension collapse/expand/close/drag.
 *
 * Models real EasyEDA Pro host dialog DOM variants (lc_modal_dialog, centered, transform,
 * zero-height anchor, async Vue/React unfold, worker-only fallback, reused header) loaded
 * with the actual built `jlc-extension/iframe/index.html` and `jlc-extension/dist/index.js`.
 *
 * Usage:
 *   node tests/test_extension_collapse_expand_chromium.mjs
 *   node tests/test_extension_collapse_expand_chromium.mjs --screenshots-dir <abs-dir> --phase baseline|postfix
 *   node tests/test_extension_collapse_expand_chromium.mjs --case <substring>
 */

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, '..');
const DIST_INDEX_PATH = path.join(REPO_ROOT, 'jlc-extension', 'dist', 'index.js');
const IFRAME_HTML_PATH = path.join(REPO_ROOT, 'jlc-extension', 'iframe', 'index.html');

function resolvePlaywright() {
  const candidates = [
    process.env.EPRJPHYS_PLAYWRIGHT_MODULE,
    'playwright',
    'playwright-core',
  ].filter(Boolean);
  for (const mod of candidates) {
    try {
      return require(mod);
    } catch (_) {
      // Try next candidate
    }
  }
  throw new Error('Playwright module not found (install playwright or set EPRJPHYS_PLAYWRIGHT_MODULE)');
}

function parseArgs(argv) {
  const opts = {
    screenshotsDir: null,
    phase: 'postfix',
    caseFilter: null,
    viewportWidth: 1440,
    viewportHeight: 900,
    stressCycles: 35,
  };
  for (let i = 2; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--screenshots-dir' && argv[i + 1]) {
      opts.screenshotsDir = path.resolve(argv[++i]);
    } else if (arg === '--phase' && argv[i + 1]) {
      opts.phase = argv[++i];
    } else if (arg === '--case' && argv[i + 1]) {
      opts.caseFilter = argv[++i];
    } else if (arg === '--cycles' && argv[i + 1]) {
      opts.stressCycles = Math.max(1, Number(argv[++i]) || 35);
    }
  }
  return opts;
}

const CLI_OPTS = parseArgs(process.argv);
const VIEWPORT = { width: CLI_OPTS.viewportWidth, height: CLI_OPTS.viewportHeight };
const SAVED_SCREENSHOTS = [];

async function saveMilestoneScreenshot(page, filename, description) {
  if (!CLI_OPTS.screenshotsDir) return null;
  fs.mkdirSync(CLI_OPTS.screenshotsDir, { recursive: true });
  const absPath = path.join(CLI_OPTS.screenshotsDir, filename);
  await page.screenshot({ path: absPath, fullPage: false });
  SAVED_SCREENSHOTS.push({ path: absPath, description });
  return absPath;
}

function buildHostHtml(config = {}) {
  const {
    layout = 'eda-native',
    loadDistInHost = true,
    foldOnMousedown = false,
    asyncUnfoldDelayMs = 0,
    swapCollapseBtnOnFold = false,
    reuseBoxOnClose = false,
    initialLeft = 180,
    initialTop = 90,
    initialWidth = 1080,
    initialHeight = 720,
    seedLocalStorage = null,
    simulateCollapsedLeft = null,
    resolveOpenBeforeIframeLoad = false,
    cssOnlyInnerWidth = false,
  } = config;

  return `<!doctype html>
<html lang="zh-CN" data-theme="dark">
<head>
  <meta charset="utf-8" />
  <title>EasyEDA Pro Host Harness</title>
  <style>
    * { box-sizing: border-box; }
    html, body {
      margin: 0; padding: 0; width: 100vw; height: 100vh; overflow: hidden;
      background: #1a1d24; color: #e6ebf2; font-family: system-ui, -apple-system, sans-serif;
    }
    #pcb {
      position: fixed; inset: 0; width: 100vw; height: 100vh; display: block;
      background:
        radial-gradient(circle at 24% 28%, rgba(45, 136, 98, 0.18), transparent 45%),
        linear-gradient(#232833 1px, transparent 1px),
        linear-gradient(90deg, #232833 1px, transparent 1px),
        #161920;
      background-size: 100% 100%, 24px 24px, 24px 24px, 100% 100%;
    }
    #hostToolbar {
      position: fixed; top: 10px; left: 12px; z-index: 5;
      display: flex; align-items: center; gap: 10px;
      background: rgba(30, 34, 44, 0.94); border: 1px solid #3a4254; border-radius: 6px;
      padding: 6px 12px; font-size: 13px;
    }
    #hostToolbar input {
      background: #14171f; color: #e6ebf2; border: 1px solid #445066; border-radius: 4px;
      padding: 3px 6px; width: 120px;
    }
    #hostToolbar button {
      background: #2f3748; color: #e6ebf2; border: 1px solid #49566e; border-radius: 4px;
      padding: 3px 8px; cursor: pointer;
    }
    #hostStatusHud {
      position: fixed; bottom: 10px; left: 12px; z-index: 5;
      background: rgba(20, 23, 31, 0.9); border: 1px solid #384152; border-radius: 4px;
      padding: 4px 10px; font-family: ui-monospace, monospace; font-size: 12px; color: #9fb0c7;
    }
    .center-backdrop {
      position: fixed; inset: 0; display: grid; place-items: center;
      pointer-events: none; z-index: 1000;
    }
    .lc_modal_dialog {
      position: relative; width: ${initialWidth}px; height: ${initialHeight}px;
      background: #242934; border: 1px solid #4c566a; border-radius: 6px;
      box-shadow: 0 12px 32px rgba(0,0,0,0.45);
      display: flex; flex-direction: column; overflow: hidden;
    }
    .lc_modal_dialog__header {
      display: flex; align-items: center; justify-content: space-between;
      height: 36px; padding: 0 10px; background: #2e3440; border-bottom: 1px solid #434c5e;
      cursor: move; flex: 0 0 auto;
    }
    .dialog-title { font-size: 13px; font-weight: 600; color: #eceff4; }
    .lc_modal_dialog__actions {
      display: flex; align-items: center; gap: 4px;
    }
    .lc_modal_dialog__actions > * {
      width: 28px; height: 26px; display: inline-flex; align-items: center; justify-content: center;
      cursor: pointer; background: #3b4252; color: #eceff4; border-radius: 4px;
      font-style: normal; font-size: 13px;
    }
    .lc_modal_dialog__actions > *:hover { background: #4c566a; }
    .lc_modal_dialog__body { flex: 1; min-height: 0; background: #1e222a; }
    .lc_modal_dialog__body iframe { width: 100%; height: 100%; border: 0; display: block; }
    ${layout === 'eda-native-anchor' ? `
      #eprjphys_main_panel_dialog_box:has([data-test="fold-down"]) { height: 0; width: 0; }
      #inner:has([data-test="fold-down"]) { position: absolute !important; }
    ` : ''}
  </style>
</head>
<body>
  <canvas id="pcb" tabindex="0" width="${VIEWPORT.width}" height="${VIEWPORT.height}"></canvas>
  <div id="hostToolbar">
    <span id="hostSelectableLabel">EasyEDA Pro 4.1.126 · PCB Editor Workspace</span>
    <input id="hostInput" value="VCC_3V3" />
    <button id="hostBtn" type="button">Host Action</button>
    <button id="hostReopenBtn" type="button">Open EprjPhys</button>
  </div>
  <div id="hostStatusHud">Ready</div>
  <div id="dialogMount"></div>
  ${loadDistInHost ? '<script src="/dist/index.js"></script>' : ''}
  <script>
    (function () {
      const cfg = ${JSON.stringify({
        layout,
        loadDistInHost,
        foldOnMousedown,
        asyncUnfoldDelayMs,
        swapCollapseBtnOnFold,
        reuseBoxOnClose,
        initialLeft,
        initialTop,
        initialWidth,
        initialHeight,
        seedLocalStorage,
        simulateCollapsedLeft,
        resolveOpenBeforeIframeLoad,
        cssOnlyInnerWidth,
      })};

      if (cfg.seedLocalStorage && typeof cfg.seedLocalStorage === 'object') {
        for (const [k, v] of Object.entries(cfg.seedLocalStorage)) {
          if (v === null) localStorage.removeItem(k);
          else localStorage.setItem(k, String(v));
        }
      }

      // Draw a subtle PCB trace grid on host canvas for readable screenshots
      const ctx = document.getElementById('pcb').getContext('2d');
      if (ctx) {
        ctx.strokeStyle = 'rgba(72, 187, 120, 0.22)';
        ctx.lineWidth = 2;
        for (let i = 0; i < 12; i++) {
          ctx.beginPath();
          ctx.moveTo(60 + i * 110, 80);
          ctx.lineTo(140 + i * 110, 260);
          ctx.lineTo(140 + i * 110, 760);
          ctx.stroke();
        }
      }

      window.__hostLogs = [];
      window.__capturedOpenOpts = null;
      window.__hostStats = { nativeDrags: 0, nativeFolds: 0, nativeUnfolds: 0, closes: 0, opens: 0, shows: 0 };

      let currentOpts = null;
      let cachedBox = null;

      function createDialogDom(src, w, h, id, opts) {
        const mount = document.getElementById('dialogMount');
        if (cfg.reuseBoxOnClose && cachedBox) {
          mount.style.display = '';
          cachedBox.style.display = '';
          const body = cachedBox.querySelector('[data-dialog-tagitem="lc_modal_dialog__body"]');
          if (body) {
            body.style.display = 'block';
            const btnMin = cachedBox.querySelector('#btnMin');
            if (btnMin) btnMin.dataset.test = 'fold-up';
            const inner = cachedBox.querySelector('#inner');
            if (inner) {
              inner.style.width = w + 'px';
              inner.style.height = h + 'px';
            }
            if ((cfg.reuseBoxOnClose === 'keep-iframe' || cfg.reuseBoxOnClose === 'hide-parent-keep-iframe') && body.querySelector('iframe')) {
              return { box: cachedBox, iframe: body.querySelector('iframe'), reusedIframe: true };
            }
            body.innerHTML = '';
            const iframe = document.createElement('iframe');
            iframe.src = src;
            body.appendChild(iframe);
            mount.appendChild(cachedBox);
            return { box: cachedBox, iframe };
          }
        }

        mount.innerHTML = '';
        const box = document.createElement('div');
        box.id = id + '_dialog_box';
        if (cfg.layout === 'eda-native-centered') {
          const wrap = document.createElement('div');
          wrap.className = 'center-backdrop';
          box.style.cssText = 'position:static;pointer-events:auto;';
          wrap.appendChild(box);
          mount.appendChild(wrap);
        } else if (cfg.layout === 'eda-native-transform') {
          box.style.cssText = 'position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);z-index:1000;';
          mount.appendChild(box);
        } else {
          box.style.cssText = 'position:fixed;left:' + cfg.initialLeft + 'px;top:' + cfg.initialTop + 'px;z-index:1000;';
          mount.appendChild(box);
        }

        const inner = document.createElement('div');
        inner.id = 'inner';
        inner.className = 'lc_modal_dialog';
        inner.style.cssText = cfg.cssOnlyInnerWidth
          ? ('position:relative;left:0;top:0;height:' + h + 'px;box-sizing:border-box;')
          : ('position:relative;left:0;top:0;width:' + w + 'px;height:' + h + 'px;box-sizing:border-box;');

        const header = document.createElement('div');
        header.className = 'lc_modal_dialog__header';
        header.dataset.dialogTagitem = 'lc_modal_dialog__header';
        header.innerHTML =
          '<div><span id="dlgTitle" class="dialog-title">' + (opts.title || 'EprjPhys') + '</span></div>' +
          '<div class="lc_modal_dialog__actions">' +
            '<i id="btnMin" data-test="fold-up" title="收起">_</i>' +
            '<i id="btnMax" data-test="maximize" title="最大化">□</i>' +
            '<div id="btnClose" data-test="close" title="关闭">×</div>' +
          '</div>';

        const body = document.createElement('div');
        body.className = 'lc_modal_dialog__body';
        body.dataset.dialogTagitem = 'lc_modal_dialog__body';
        const iframe = document.createElement('iframe');
        iframe.src = src;
        body.appendChild(iframe);
        inner.append(header, body);
        box.appendChild(inner);

        // Native EasyEDA header drag (attached on header mousedown)
        header.addEventListener('mousedown', (e) => {
          if (e.target.closest('.lc_modal_dialog__actions')) return;
          window.__hostStats.nativeDrags += 1;
          window.__hostLogs.push({ ev: 'native-drag-start', x: e.clientX, y: e.clientY });
          const sx = e.clientX;
          const sy = e.clientY;
          const r = box.getBoundingClientRect();
          const sl = Number.isFinite(parseFloat(box.style.left)) && !String(box.style.left).includes('%')
            ? parseFloat(box.style.left)
            : r.left;
          const st = Number.isFinite(parseFloat(box.style.top)) && !String(box.style.top).includes('%')
            ? parseFloat(box.style.top)
            : r.top;
          const mm = (ev) => {
            box.style.position = 'fixed';
            box.style.transform = 'none';
            box.style.left = (sl + ev.clientX - sx) + 'px';
            box.style.top = (st + ev.clientY - sy) + 'px';
          };
          const mu = () => {
            document.removeEventListener('mousemove', mm);
            document.removeEventListener('mouseup', mu);
          };
          document.addEventListener('mousemove', mm);
          document.addEventListener('mouseup', mu);
        });

        function performNativeFoldOrUnfold(triggerType) {
          const btnMinNow = header.querySelector('#btnMin');
          const fold = body.style.display !== 'none';
          const applyDomToggle = () => {
            if (btnMinNow) btnMinNow.dataset.test = fold ? 'fold-down' : 'fold-up';
            body.style.display = fold ? 'none' : 'block';
            inner.style.height = fold ? 'auto' : (h + 'px');
            const titleEl = header.querySelector('#dlgTitle');
            const nextW = fold && opts.minimizeStyle !== 'collapsed' ? Math.max(138, (titleEl ? titleEl.offsetWidth : 56) + 82) : w;
            const curLeft = parseFloat(box.style.left);
            const curInnerW = parseFloat(inner.style.width);
            let nextLeft = curLeft + curInnerW - nextW;
            if (fold && Number.isFinite(cfg.simulateCollapsedLeft)) {
              nextLeft = cfg.simulateCollapsedLeft;
            }
            if (Number.isFinite(nextLeft)) {
              box.style.left = nextLeft + 'px';
            }
            inner.style.width = nextW + 'px';
            if (fold) window.__hostStats.nativeFolds += 1;
            else window.__hostStats.nativeUnfolds += 1;
            window.__hostLogs.push({
              ev: fold ? 'native-fold' : 'native-unfold',
              triggerType,
              curLeft,
              curInnerW,
              nextW,
              newLeft: box.style.left,
              collapsedAttr: box.getAttribute('data-eprjphys-collapsed'),
            });
            document.getElementById('hostStatusHud').textContent =
              (fold ? 'FOLDED' : 'EXPANDED') + ' box.left=' + box.style.left + ' inner.w=' + inner.style.width;
          };

          if (cfg.swapCollapseBtnOnFold && btnMinNow) {
            // Simulate framework swapping the icon node synchronously at click start
            const clone = btnMinNow.cloneNode(true);
            clone.dataset.test = fold ? 'fold-down' : 'fold-up';
            btnMinNow.replaceWith(clone);
            clone.addEventListener(cfg.foldOnMousedown ? 'mousedown' : 'click', (e) => performNativeFoldOrUnfold(e.type));
          }

          if (!fold && cfg.asyncUnfoldDelayMs > 0) {
            // Simulate Vue/React async nextTick: callback fires BEFORE body display toggles to block!
            currentOpts?.buttonCallbackFn?.('minimize');
            setTimeout(() => {
              applyDomToggle();
            }, cfg.asyncUnfoldDelayMs);
            return;
          }

          applyDomToggle();
          currentOpts?.buttonCallbackFn?.('minimize');
        }

        const btnMin = header.querySelector('#btnMin');
        btnMin.addEventListener(cfg.foldOnMousedown ? 'mousedown' : 'click', (e) => performNativeFoldOrUnfold(e.type));

        header.querySelector('#btnMax').addEventListener('click', () => {
          const isMax = inner.dataset.maximized === 'true';
          inner.dataset.maximized = isMax ? 'false' : 'true';
          body.style.display = 'block';
          if (!isMax) {
            box.style.position = 'fixed';
            box.style.left = '0px';
            box.style.top = '0px';
            box.style.transform = 'none';
            inner.style.width = window.innerWidth + 'px';
            inner.style.height = window.innerHeight + 'px';
          } else {
            box.style.left = cfg.initialLeft + 'px';
            box.style.top = cfg.initialTop + 'px';
            inner.style.width = w + 'px';
            inner.style.height = h + 'px';
          }
          currentOpts?.buttonCallbackFn?.('maximize');
        });

        header.querySelector('#btnClose').addEventListener('click', () => {
          window.__hostStats.closes += 1;
          window.__hostLogs.push({
            ev: 'native-close',
            collapsedAttrAtClose: box.getAttribute('data-eprjphys-collapsed'),
            leftPrioAtClose: box.style.getPropertyPriority('left') || '',
          });
          if (cfg.reuseBoxOnClose === 'hide-parent-keep-iframe') {
            cachedBox = box;
            mount.style.display = 'none';
          } else if (cfg.reuseBoxOnClose === 'keep-iframe') {
            cachedBox = box;
            box.style.display = 'none';
          } else if (cfg.reuseBoxOnClose) {
            cachedBox = box;
            box.style.display = 'none';
            body.innerHTML = '';
          } else {
            mount.innerHTML = '';
          }
          currentOpts?.buttonCallbackFn?.('close');
        });

        cachedBox = box;
        return { box, iframe };
      }

      window.__openPanel = async function (src, w, h, id, opts) {
        currentOpts = Object.assign({ title: 'EprjPhys', minimizeStyle: 'constricted', buttonCallbackFn: () => {} }, opts || {});
        window.__capturedOpenOpts = currentOpts;
        window.__hostStats.opens += 1;
        const { iframe, reusedIframe } = createDialogDom(src || '/iframe/index.html', w || cfg.initialWidth, h || cfg.initialHeight, id || 'eprjphys_main_panel', currentOpts);
        if (!cfg.resolveOpenBeforeIframeLoad && !reusedIframe) {
          await new Promise((resolve) => iframe.addEventListener('load', resolve, { once: true }));
        }
        return true;
      };

      window.eda = {
        sys_IFrame: {
          openIFrame: async (src, w, h, id, opts) => window.__openPanel(src, w, h, id, opts),
          showIFrame: async (id) => {
            window.__hostStats.shows += 1;
            const box = document.getElementById(id + '_dialog_box');
            if (!box) return false;
            box.style.display = '';
            const body = box.querySelector('[data-dialog-tagitem="lc_modal_dialog__body"]');
            if (body) body.style.display = 'block';
            return true;
          },
          hideIFrame: async (id) => {
            const box = document.getElementById(id + '_dialog_box');
            if (box) box.style.display = 'none';
            return true;
          },
          closeIFrame: async (id) => {
            const box = document.getElementById(id + '_dialog_box');
            if (box) box.remove();
            return true;
          },
        },
        sys_Message: { showToastMessage: () => {} },
      };

      document.getElementById('hostReopenBtn').addEventListener('click', () => {
        if (window.edaEsbuildExportName?.eprjphysWorkbenchReveal) {
          window.edaEsbuildExportName.eprjphysWorkbenchReveal();
        } else {
          window.__openPanel('/iframe/index.html', cfg.initialWidth, cfg.initialHeight, 'eprjphys_main_panel', {});
        }
      });
    })();
  </script>
</body>
</html>`;
}

async function openHarnessPage(browser, config = {}) {
  const iframeHtml = fs.readFileSync(IFRAME_HTML_PATH, 'utf8');
  const distJs = fs.readFileSync(DIST_INDEX_PATH, 'utf8');
  const page = await browser.newPage({ viewport: VIEWPORT });
  const pageErrors = [];
  page.on('pageerror', (err) => pageErrors.push(String(err?.message || err)));

  await page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname !== 'eda.test') return route.abort();
    if (url.pathname === '/iframe/index.html') {
      return route.fulfill({ contentType: 'text/html; charset=utf-8', body: iframeHtml });
    }
    if (url.pathname === '/dist/index.js') {
      return route.fulfill({ contentType: 'application/javascript; charset=utf-8', body: distJs });
    }
    return route.fulfill({ contentType: 'text/html; charset=utf-8', body: buildHostHtml(config) });
  });

  await page.goto('http://eda.test/');
  if (config.loadDistInHost !== false) {
    await page.evaluate(() => window.edaEsbuildExportName.eprjphysWorkbenchReveal());
  } else {
    await page.evaluate(() => window.__openPanel('/iframe/index.html', 1080, 720, 'eprjphys_main_panel', {}));
  }
  await page.waitForFunction(() => Boolean(document.querySelector('iframe')?.contentWindow?.__EPRJPHYS_EDS__), null, { timeout: 10000 });
  const frame = page.frame({ url: 'http://eda.test/iframe/index.html' });
  await page.waitForTimeout(150);
  return { page, frame, pageErrors };
}

async function inspectDialog(page) {
  return page.evaluate(() => {
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const box = document.getElementById('eprjphys_main_panel_dialog_box');
    const inner = document.getElementById('inner');
    const header = box?.querySelector('[data-dialog-tagitem="lc_modal_dialog__header"]') || null;
    const body = box?.querySelector('[data-dialog-tagitem="lc_modal_dialog__body"]') || null;
    const iframe = box?.querySelector('iframe') || null;
    const title = box?.querySelector('#dlgTitle') || null;
    const btnMin = box?.querySelector('#btnMin') || null;
    const btnMax = box?.querySelector('#btnMax') || null;
    const btnClose = box?.querySelector('#btnClose') || null;

    const r = (el) => (el ? el.getBoundingClientRect().toJSON() : null);
    const hitOk = (el) => {
      if (!el) return false;
      const rect = el.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return false;
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      if (cx < 0 || cy < 0 || cx > vw || cy > vh) return false;
      const hit = document.elementFromPoint(cx, cy);
      return Boolean(hit && (el === hit || el.contains(hit) || hit.contains(el)));
    };

    const csBox = box ? getComputedStyle(box) : null;
    const csInner = inner ? getComputedStyle(inner) : null;
    const csHeader = header ? getComputedStyle(header) : null;
    const csIframe = iframe ? getComputedStyle(iframe) : null;

    let iframeSelLen = 0;
    try {
      iframeSelLen = iframe?.contentWindow?.getSelection?.()?.toString?.()?.length || 0;
    } catch (_) {}

    return {
      vw,
      vh,
      exists: Boolean(box && box.isConnected),
      collapsedAttr: box?.getAttribute('data-eprjphys-collapsed') || null,
      floatingAttr: box?.getAttribute('data-eprjphys-floating') || null,
      trackingAttr: header?.getAttribute('data-eprjphys-tracking') || null,
      boxStyle: box?.getAttribute('style') || '',
      innerStyle: inner?.getAttribute('style') || '',
      boxRect: r(box),
      innerRect: r(inner),
      headerRect: r(header),
      bodyRect: r(body),
      iframeRect: r(iframe),
      titleRect: r(title),
      btnMinRect: r(btnMin),
      btnCloseRect: r(btnClose),
      css: {
        boxDisplay: csBox?.display,
        boxVisibility: csBox?.visibility,
        boxOpacity: csBox?.opacity,
        boxPointerEvents: csBox?.pointerEvents,
        innerDisplay: csInner?.display,
        innerVisibility: csInner?.visibility,
        innerPointerEvents: csInner?.pointerEvents,
        headerPointerEvents: csHeader?.pointerEvents,
        iframeDisplay: csIframe?.display,
        iframeVisibility: csIframe?.visibility,
        iframePointerEvents: csIframe?.pointerEvents,
      },
      hits: {
        title: hitOk(title),
        btnMin: hitOk(btnMin),
        btnMax: hitOk(btnMax),
        btnClose: hitOk(btnClose),
        iframe: hitOk(iframe),
      },
      hostSelLen: (window.getSelection?.()?.toString?.() || '').length,
      iframeSelLen,
      activeHostEl: document.activeElement?.tagName + '#' + (document.activeElement?.id || ''),
      logs: window.__hostLogs.slice(-8),
    };
  });
}

function assertCollapsedHealthy(snap, label, { expectNotFarLeft = false, minExpectedLeft = 180 } = {}) {
  assert.equal(snap.exists, true, `${label}: dialog box missing`);
  assert.equal(snap.collapsedAttr, '1', `${label}: data-eprjphys-collapsed should be '1', got ${JSON.stringify(snap)}`);
  assert.ok(snap.headerRect && snap.headerRect.width >= 120 && snap.headerRect.width <= 280,
    `${label}: collapsed header width out of compact bounds: ${JSON.stringify(snap.headerRect)}`);
  assert.ok(snap.headerRect.height >= 24 && snap.headerRect.height < 80,
    `${label}: collapsed header height invalid: ${JSON.stringify(snap.headerRect)}`);
  assert.ok(snap.headerRect.left >= 0 && snap.headerRect.top >= 0 &&
    snap.headerRect.right <= snap.vw + 1 && snap.headerRect.bottom <= snap.vh + 1,
    `${label}: collapsed header offscreen! headerRect=${JSON.stringify(snap.headerRect)} viewport=${snap.vw}x${snap.vh}`);
  if (expectNotFarLeft) {
    assert.ok(snap.headerRect.left >= minExpectedLeft,
      `${label}: collapsed bar snapped to far left! headerRect.left=${snap.headerRect.left} (< ${minExpectedLeft}) style=${snap.boxStyle}`);
  }
  assert.equal(snap.hits.btnMin, true, `${label}: btnMin not hit-testable when collapsed: ${JSON.stringify(snap)}`);
  assert.equal(snap.hits.btnClose, true, `${label}: btnClose not hit-testable when collapsed: ${JSON.stringify(snap)}`);
  assert.equal(snap.hits.title, true, `${label}: title not hit-testable when collapsed: ${JSON.stringify(snap)}`);
}

async function assertExpandedHealthy(page, label, { checkInteractive = true } = {}) {
  const snap = await inspectDialog(page);
  assert.equal(snap.exists, true, `${label}: dialog disappeared from DOM`);
  assert.equal(snap.collapsedAttr, null, `${label}: stale data-eprjphys-collapsed="1" trapped after expand! ${JSON.stringify(snap)}`);
  assert.equal(snap.floatingAttr, null, `${label}: stale data-eprjphys-floating="1" trapped after expand!`);
  assert.notEqual(snap.css.boxDisplay, 'none', `${label}: box display:none`);
  assert.notEqual(snap.css.boxVisibility, 'hidden', `${label}: box visibility:hidden`);
  assert.notEqual(snap.css.boxOpacity, '0', `${label}: box opacity:0`);
  assert.notEqual(snap.css.boxPointerEvents, 'none', `${label}: box pointer-events stuck at none! ${JSON.stringify(snap.css)}`);
  assert.notEqual(snap.css.innerPointerEvents, 'none', `${label}: inner pointer-events stuck at none!`);
  assert.ok(snap.innerRect && snap.innerRect.width >= 320 && snap.innerRect.height >= 240,
    `${label}: expanded dialog has zero/collapsed size: ${JSON.stringify(snap.innerRect)}`);
  assert.ok(snap.iframeRect && snap.iframeRect.width >= 300 && snap.iframeRect.height >= 200,
    `${label}: expanded iframe invisible or zero-sized: ${JSON.stringify(snap.iframeRect)}`);
  assert.ok(snap.headerRect && snap.headerRect.left >= -1 && snap.headerRect.top >= -1 &&
    snap.headerRect.right <= snap.vw + 1 && snap.headerRect.bottom <= snap.vh + 1,
    `${label}: expanded header offscreen! headerRect=${JSON.stringify(snap.headerRect)} innerRect=${JSON.stringify(snap.innerRect)} boxStyle=${snap.boxStyle}`);
  assert.ok(snap.innerRect.left >= -1 && snap.innerRect.top >= -1 &&
    snap.innerRect.right <= snap.vw + 1 && snap.innerRect.bottom <= snap.vh + 1,
    `${label}: expanded window out of viewport bounds! innerRect=${JSON.stringify(snap.innerRect)} vw=${snap.vw} vh=${snap.vh} boxStyle=${snap.boxStyle}`);
  assert.equal(snap.hits.btnMin, true, `${label}: btnMin unreachable after expand`);
  assert.equal(snap.hits.btnClose, true, `${label}: btnClose unreachable after expand`);
  assert.equal(snap.hits.iframe, true, `${label}: iframe unreachable (blocked/offscreen) after expand`);

  if (checkInteractive) {
    const frame = page.frame({ url: 'http://eda.test/iframe/index.html' });
    assert.ok(frame, `${label}: iframe handle missing`);
    const reviewTab = frame.locator('.eds-rail-item[data-ws="review"]');
    const physicsTab = frame.locator('.eds-rail-item[data-ws="physics"]');
    const wasReview = (await reviewTab.getAttribute('aria-selected')) === 'true';
    const targetTab = wasReview ? physicsTab : reviewTab;
    await targetTab.click({ timeout: 3000 });
    assert.equal(await targetTab.getAttribute('aria-selected'), 'true',
      `${label}: real iframe control did not respond to click after expand`);
  }
  return snap;
}

async function dragCollapsedBarTo(page, targetX, targetY, { steps = 6, interrupt = null } = {}) {
  const tb = await page.locator('#dlgTitle').boundingBox();
  assert.ok(tb && tb.width > 0 && tb.height > 0, `Cannot drag collapsed bar: #dlgTitle bbox invalid: ${JSON.stringify(tb)}`);
  const grabX = tb.x + Math.min(10, tb.width / 2);
  const grabY = tb.y + tb.height / 2;
  await page.mouse.move(grabX, grabY);
  await page.mouse.down();
  await page.mouse.move(targetX, targetY, { steps });
  if (interrupt === 'pointercancel') {
    await page.evaluate(() => {
      const hdr = document.querySelector('[data-dialog-tagitem="lc_modal_dialog__header"]');
      hdr?.dispatchEvent(new PointerEvent('pointercancel', { pointerId: 1, bubbles: true }));
    });
  } else if (interrupt === 'lostpointercapture') {
    await page.evaluate(() => {
      const hdr = document.querySelector('[data-dialog-tagitem="lc_modal_dialog__header"]');
      if (hdr?.hasPointerCapture?.(1)) hdr.releasePointerCapture(1);
    });
  } else if (interrupt === 'blur') {
    await page.evaluate(() => window.dispatchEvent(new Event('blur')));
  } else if (interrupt === 'escape') {
    await page.keyboard.press('Escape');
  } else if (interrupt === 'leave-viewport') {
    await page.mouse.move(-120, -80, { steps: 3 });
  }
  await page.mouse.up();
  await page.waitForTimeout(100);
  return { grabX, grabY, targetX, targetY };
}

async function selectAllHostContent(page) {
  await page.evaluate(() => {
    document.activeElement?.blur?.();
    const sel = window.getSelection();
    sel.removeAllRanges();
    const range = document.createRange();
    range.selectNodeContents(document.body);
    sel.addRange(range);
  });
}

async function selectHeaderRange(page) {
  await page.evaluate(() => {
    const label = document.getElementById('hostSelectableLabel');
    const hdr = document.querySelector('[data-dialog-tagitem="lc_modal_dialog__header"]');
    const sel = window.getSelection();
    sel.removeAllRanges();
    const range = document.createRange();
    if (label && hdr) {
      range.setStart(label, 0);
      range.setEnd(hdr, hdr.childNodes.length);
    } else if (hdr) {
      range.selectNodeContents(hdr);
    }
    sel.addRange(range);
  });
}

const TEST_CASES = [
  {
    name: '00_native_minimize_preserves_iframe',
    async run(browser) {
      for (const loadDistInHost of [true, false]) {
        const { page, pageErrors } = await openHarnessPage(browser, { loadDistInHost });
        try {
          const original = await page.locator('iframe').elementHandle();
          const header = page.locator('.lc_modal_dialog__header');
          const controls = header.locator('#dlgTitle, #btnMin, #btnMax, #btnClose');
          const originals = await controls.elementHandles();
          assert.equal(originals.length, 4);
          const appearance = () => header.evaluate(el =>
            [el, ...el.querySelectorAll('#dlgTitle, #btnMin, #btnMax, #btnClose')].map(node => {
              const css = getComputedStyle(node);
              return [css.color, css.backgroundColor, css.font, css.borderRadius, css.borderBottom];
            }));
          const expanded = await header.boundingBox();
          const nativeStyle = await appearance();
          await page.locator('#btnMin').click();
          await page.mouse.move(5, 5);
          await page.waitForTimeout(250);
          assert.equal(await page.evaluate(() => window.__hostStats.nativeFolds), 1);
          assert.equal(await page.locator('#eprjphys-floating-restore-bar').count(), 0);
          assertCollapsedHealthy(await inspectDialog(page), 'first fold');
          assert.deepEqual(await appearance(), nativeStyle, 'preserve EDA colors, fonts and button styling');
          assert.equal((await header.boundingBox()).height, expanded.height);
          assert.equal(await header.locator('#dlgTitle').innerText(), 'EprjPhys');
          let right = 0;
          for (const control of originals) {
            const box = await control.boundingBox();
            assert.ok(box && box.width > 0 && box.x >= right, 'native title and controls must remain visible in order');
            right = box.x + box.width;
            assert.ok(await control.evaluate(el => {
              const r = el.getBoundingClientRect();
              return el.scrollWidth <= el.clientWidth && el.contains(document.elementFromPoint(
                r.left + r.width / 2, r.top + r.height / 2));
            }), 'native control is clipped or blocked');
          }
          assert.ok(await page.locator('iframe').isHidden());
          await page.locator('#btnMin').click();
          await page.mouse.move(5, 5);
          await page.waitForTimeout(250);
          assert.deepEqual(await appearance(), nativeStyle);
          assert.deepEqual(await header.boundingBox(), expanded, 'restore expanded title bar dimensions and position');
          assert.ok(await original.evaluate(el => el === document.querySelector('iframe')));
          assert.ok(await page.locator('iframe').isVisible());
          assert.deepEqual(pageErrors, []);
        } finally {
          await page.close();
        }
      }
    },
  },
  {
    name: '00_global_escape_only_while_folded',
    async run(browser) {
      for (const loadDistInHost of [true, false]) {
        const { page, pageErrors } = await openHarnessPage(browser, { loadDistInHost });
        try {
          await page.evaluate(() => {
            window.escapes = [];
            for (const type of ['keydown', 'keyup']) {
              document.querySelector('#pcb').addEventListener(type, ev => {
                if (ev.key === 'Escape') window.escapes.push([type, !!ev.__eprjphysForwarded]);
              });
            }
          });
          const takeEvents = () => page.evaluate(() => window.escapes.splice(0));
          const clearFocus = () => page.evaluate(() => document.activeElement.blur());
          for (let cycle = 0; cycle < 3; cycle++) {
            await page.locator('#btnMin').click();
            await page.waitForSelector('[data-eprjphys-collapsed="1"]', { state: 'attached', timeout: 2000 });
            await page.waitForTimeout(300);
            assert.deepEqual(await takeEvents(), [], 'fold must not cancel routing');
            await clearFocus();
            await page.keyboard.press('Escape');
            assert.deepEqual(await takeEvents(), [['keydown', true], ['keyup', false]], 'one cancel from body');
            await page.keyboard.press('Escape');
            assert.deepEqual(await takeEvents(), [['keydown', false], ['keyup', false]], 'native canvas ESC');
            await page.locator('#hostInput').focus();
            await page.keyboard.press('Escape');
            assert.deepEqual(await takeEvents(), [], 'leave editor ESC alone');
            assert.equal(await page.evaluate(() => document.activeElement.id), 'hostInput');
            if (cycle === 2) await page.locator('#btnClose').click();
            else await page.locator('#btnMin').click();
            await page.waitForTimeout(250);
            await clearFocus();
            await page.keyboard.press('Escape');
            assert.deepEqual(await takeEvents(), [], 'no forwarding after expand or close');
          }
          assert.deepEqual(pageErrors, []);
        } finally {
          await page.close();
        }
      }
    },
  },
  {
    name: '01_openIFrame_options_contract',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser);
      try {
        const opts = await page.evaluate(() => ({
          resizable: window.__capturedOpenOpts?.resizable,
          minimizeButton: window.__capturedOpenOpts?.minimizeButton,
          maximizeButton: window.__capturedOpenOpts?.maximizeButton,
          minimizeStyle: window.__capturedOpenOpts?.minimizeStyle,
        }));
        assert.equal(opts.resizable, true, `openIFrame must preserve resizable: true, got ${JSON.stringify(opts)}`);
        assert.equal(opts.minimizeButton, true);
        assert.equal(opts.minimizeStyle, 'constricted');
        assert.equal(opts.maximizeButton, true);
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '02_host_select_all_collapse_drag_middle_expand',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser);
      try {
        await selectAllHostContent(page);
        const preSel = await page.evaluate(() => window.getSelection().toString().length);
        assert.ok(preSel > 10, 'Expected host Ctrl+A selection to be non-empty');

        // Slight 2px pointer drift while clicking collapse with full host selection active
        const mb = await page.locator('#btnMin').boundingBox();
        await page.mouse.move(mb.x + 8, mb.y + 8);
        await page.mouse.down();
        await page.mouse.move(mb.x + 10, mb.y + 9, { steps: 2 });
        await page.mouse.up();
        await page.waitForTimeout(200);

        const col = await inspectDialog(page);
        assertCollapsedHealthy(col, 'host Ctrl+A collapse', { expectNotFarLeft: true, minExpectedLeft: 600 });
        assert.equal(col.hostSelLen, 0, `Host selection leaked after collapse: hostSelLen=${col.hostSelLen}`);

        await dragCollapsedBarTo(page, 720, 450);
        const dragged = await inspectDialog(page);
        assertCollapsedHealthy(dragged, 'host Ctrl+A dragged to center');
        assert.ok(Math.abs((dragged.headerRect.left + dragged.headerRect.width / 2) - 720) < 120,
          `Bar did not move near center: ${JSON.stringify(dragged.headerRect)}`);
        if (CLI_OPTS.phase === 'postfix') {
          await saveMilestoneScreenshot(page, 'postfix_collapsed_dragged.png', 'Post-fix collapsed bar dragged to center');
        }

        await page.click('#btnMin');
        await page.waitForTimeout(220);
        await assertExpandedHealthy(page, 'host Ctrl+A expand after middle drag');
        if (CLI_OPTS.phase === 'postfix') {
          await saveMilestoneScreenshot(page, 'postfix_expanded_restored.png', 'Post-fix expanded window restored on-screen and interactive');
        }
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '03_iframe_select_all_collapse_drag_middle_expand',
    async run(browser) {
      const { page, frame, pageErrors } = await openHarnessPage(browser);
      try {
        await frame.click('#edsWsTitle');
        await page.keyboard.press('Control+a');
        const preSel = await frame.evaluate(() => window.getSelection().toString().length);
        assert.ok(preSel > 20, 'Expected iframe Ctrl+A selection to be non-empty');

        await page.click('#btnMin');
        await page.waitForTimeout(200);
        const col = await inspectDialog(page);
        assertCollapsedHealthy(col, 'iframe Ctrl+A collapse', { expectNotFarLeft: true, minExpectedLeft: 600 });
        assert.equal(col.iframeSelLen, 0, `Iframe selection leaked after collapse: iframeSelLen=${col.iframeSelLen}`);

        await dragCollapsedBarTo(page, 720, 450);
        await page.click('#btnMin');
        await page.waitForTimeout(220);
        await assertExpandedHealthy(page, 'iframe Ctrl+A expand');
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '04_header_drag_select_and_partial_selection_collapse_close',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser);
      try {
        // Attempt interactive drag-select directly across header title -> user-select: none must block selection
        const tb = await page.locator('#dlgTitle').boundingBox();
        await page.mouse.move(tb.x + tb.width + 8, tb.y + tb.height / 2);
        await page.mouse.down();
        await page.mouse.move(tb.x - 4, tb.y + tb.height / 2, { steps: 4 });
        await page.mouse.up();
        await page.waitForTimeout(80);
        const dragSel = await page.evaluate(() => window.getSelection().toString().trim());
        assert.equal(dragSel, '', `Drag-selecting across expanded header should not select text, got: ${dragSel}`);

        // Select partial host text spanning into header via Range right before clicking collapse
        await selectHeaderRange(page);
        const preSel = await page.evaluate(() => ({
          text: window.getSelection().toString().trim(),
          ranges: window.getSelection().rangeCount,
        }));
        assert.ok(preSel.ranges >= 1 && preSel.text.length > 0, `Expected partial host->header selection active, got: ${JSON.stringify(preSel)}`);

        // Click collapse while partial host->header selection is active
        await page.click('#btnMin');
        await page.waitForTimeout(200);
        const col = await inspectDialog(page);
        assertCollapsedHealthy(col, 'header range-select collapse', { expectNotFarLeft: true, minExpectedLeft: 600 });
        assert.equal(col.hostSelLen, 0, 'Header/host selection must be cleared on collapse');

        // Re-select host text while collapsed, drag to center, expand
        await selectAllHostContent(page);
        await dragCollapsedBarTo(page, 700, 420);
        const afterDrag = await inspectDialog(page);
        assert.equal(afterDrag.hostSelLen, 0, 'Selection must be cleared on collapsed drag');

        await page.click('#btnMin');
        await page.waitForTimeout(220);
        await assertExpandedHealthy(page, 'expand after collapsed selection drag');

        // Now select all host content and click Close, then reopen
        await selectAllHostContent(page);
        await page.click('#btnClose');
        await page.waitForTimeout(150);
        const afterClose = await inspectDialog(page);
        assert.equal(afterClose.exists, false, 'Dialog should be closed');
        assert.equal(afterClose.hostSelLen, 0, 'Selection should be cleared on close');

        await page.evaluate(() => window.edaEsbuildExportName.eprjphysWorkbenchReveal());
        await page.waitForTimeout(250);
        await assertExpandedHealthy(page, 'reopened after close with selection');
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '05a_zero_rect_collapse_no_far_left',
    async run(browser) {
      const { page: p1, pageErrors: e1 } = await openHarnessPage(browser, {
        swapCollapseBtnOnFold: true,
      });
      try {
        // Trigger keyboard/synthetic click with clientX=0, clientY=0 (like selection/keyboard/buttonCallback)
        await p1.evaluate(() => {
          const btn = document.getElementById('btnMin');
          btn.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, clientX: 0, clientY: 0, detail: 1 }));
        });
        await p1.waitForTimeout(220);
        const col = await inspectDialog(p1);
        if (CLI_OPTS.phase === 'baseline' && col.headerRect && col.headerRect.left < 50) {
          await saveMilestoneScreenshot(p1, 'baseline_repro_far_left_collapse.png', 'Baseline bug: collapse jumps bar to far left');
        }
        assertCollapsedHealthy(col, 'zero-coord / swapped-btn collapse', { expectNotFarLeft: true, minExpectedLeft: 600 });
        assert.deepEqual(e1, []);
      } finally {
        await p1.close();
      }
    },
  },

  {
    name: '05b_missed_beforefold_middle_drag_expand_no_disappear',
    async run(browser) {
      // Missed beforeFold (fold on mousedown + host pushes left=8px) -> drag to center -> expand!
      const { page: p2, pageErrors: e2 } = await openHarnessPage(browser, {
        foldOnMousedown: true,
        simulateCollapsedLeft: 8,
        resolveOpenBeforeIframeLoad: true,
      });
      try {
        await selectAllHostContent(p2);
        await p2.click('#btnMin');
        await p2.waitForTimeout(220);
        const col = await inspectDialog(p2);
        assertCollapsedHealthy(col, 'mousedown fold');

        await dragCollapsedBarTo(p2, 680, 420);
        await p2.click('#btnMin');
        await p2.waitForTimeout(250);
        const exp = await inspectDialog(p2);
        if (CLI_OPTS.phase === 'baseline' && (!exp.innerRect || exp.innerRect.left < -10 || exp.collapsedAttr === '1')) {
          await saveMilestoneScreenshot(p2, 'baseline_repro_expand_disappeared.png', 'Baseline bug: expand after middle drag teleports offscreen');
        }
        await assertExpandedHealthy(p2, 'expand after mousedown fold + middle drag');
        assert.deepEqual(e2, []);
      } finally {
        await p2.close();
      }
    },
  },

  {
    name: '06_async_unfold_buttonCallback_no_recollapse_trap',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser, {
        asyncUnfoldDelayMs: 90,
        resolveOpenBeforeIframeLoad: true,
      });
      try {
        await page.click('#btnMin');
        await page.waitForTimeout(200);
        assertCollapsedHealthy(await inspectDialog(page), 'before async unfold', { expectNotFarLeft: true, minExpectedLeft: 600 });

        await dragCollapsedBarTo(page, 700, 440);
        await page.click('#btnMin');
        await page.waitForTimeout(25);
        // During EXPANDING settle window (before async body toggle completes), buttonCallbackFn('minimize')
        // MUST NOT re-apply data-eprjphys-collapsed="1" / pointer-events: none!
        const midExpand = await inspectDialog(page);
        if (CLI_OPTS.phase === 'baseline' && (midExpand.collapsedAttr === '1' || midExpand.css.boxPointerEvents === 'none')) {
          await saveMilestoneScreenshot(page, 'baseline_repro_async_recollapse_trap.png', 'Baseline bug: async unfold re-collapsed with pointer-events none');
        }
        assert.equal(midExpand.collapsedAttr, null,
          `EXPANDING->COLLAPSING violation: buttonCallbackFn('minimize') re-collapsed dialog during async unfold! ${JSON.stringify(midExpand)}`);
        assert.notEqual(midExpand.css.boxPointerEvents, 'none',
          `pointer-events trapped at none during async unfold!`);

        await page.waitForTimeout(250);
        await assertExpandedHealthy(page, 'async Vue/React unfold after drag');
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '07_transform_centered_and_static_centered_collapse_drag_expand',
    async run(browser) {
      for (const layout of ['eda-native-transform', 'eda-native-centered']) {
        const { page, pageErrors } = await openHarnessPage(browser, { layout });
        try {
          await page.click('#btnMin');
          await page.waitForTimeout(220);
          assertCollapsedHealthy(await inspectDialog(page), `${layout} collapse`, { expectNotFarLeft: true, minExpectedLeft: 600 });

          await dragCollapsedBarTo(page, 720, 450);
          await page.click('#btnMin');
          await page.waitForTimeout(250);
          const exp = await inspectDialog(page);
          if (CLI_OPTS.phase === 'baseline' && layout === 'eda-native-transform' && exp.innerRect && exp.innerRect.left < -10) {
            await saveMilestoneScreenshot(page, 'baseline_repro_expand_disappeared.png', 'Baseline bug: transform-centered expand jumps offscreen left');
          }
          await assertExpandedHealthy(page, `${layout} expand after middle drag`);
          assert.deepEqual(pageErrors, []);
        } finally {
          await page.close();
        }
      }
    },
  },

  {
    name: '08_zero_height_anchor_box_drag_no_jump_and_expand',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser, { layout: 'eda-native-anchor' });
      try {
        await page.click('#btnMin');
        await page.waitForTimeout(220);
        const col = await inspectDialog(page);
        assertCollapsedHealthy(col, 'zero-height anchor collapse', { expectNotFarLeft: true, minExpectedLeft: 600 });

        const startCx = col.headerRect.left + col.headerRect.width / 2;
        const startCy = col.headerRect.top + col.headerRect.height / 2;
        const dragTargetX = startCx - 200;
        const dragTargetY = startCy + 200;
        const { grabX, grabY } = await dragCollapsedBarTo(page, dragTargetX, dragTargetY);
        const dragged = await inspectDialog(page);
        assertCollapsedHealthy(dragged, 'zero-height anchor after drag');
        const endCx = dragged.headerRect.left + dragged.headerRect.width / 2;
        const endCy = dragged.headerRect.top + dragged.headerRect.height / 2;
        const expectedCx = startCx + (dragTargetX - grabX);
        const expectedCy = startCy + (dragTargetY - grabY);
        assert.ok(Math.abs(endCx - expectedCx) <= 4 && Math.abs(endCy - expectedCy) <= 4,
          `Zero-height anchor drag jumped unexpectedly! start=(${startCx},${startCy}) grab=(${grabX},${grabY}) expected=(${expectedCx},${expectedCy}) actual=(${endCx},${endCy})`);

        await page.click('#btnMin');
        await page.waitForTimeout(250);
        await assertExpandedHealthy(page, 'zero-height anchor expand');
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '09_focused_iframe_states_input_body_button',
    async run(browser) {
      const { page, frame, pageErrors } = await openHarnessPage(browser);
      try {
        // 9a. Real visible input focused inside iframe (open Settings drawer -> #cfgOwner)
        await frame.click('#btnOpenSettings');
        await frame.locator('#cfgOwner').waitFor({ state: 'visible', timeout: 3000 });
        await frame.click('#cfgOwner');
        await page.click('#btnMin');
        await page.waitForTimeout(180);
        assertCollapsedHealthy(await inspectDialog(page), 'iframe input focused collapse', { expectNotFarLeft: true, minExpectedLeft: 600 });
        await dragCollapsedBarTo(page, 680, 420);
        await page.click('#btnMin');
        await page.waitForTimeout(200);
        await frame.click('#btnCloseConnectDrawer');
        await assertExpandedHealthy(page, 'iframe input focused expand');

        // 9b. Body focused inside iframe
        await frame.evaluate(() => { document.body.tabIndex = -1; document.body.focus(); });
        await page.click('#btnMin');
        await page.waitForTimeout(180);
        assertCollapsedHealthy(await inspectDialog(page), 'iframe body focused collapse', { expectNotFarLeft: true, minExpectedLeft: 600 });
        await dragCollapsedBarTo(page, 500, 300);
        await page.click('#btnMin');
        await page.waitForTimeout(200);
        await assertExpandedHealthy(page, 'iframe body focused expand');

        // 9c. Button focused inside iframe
        await frame.focus('.eds-rail-item[data-ws="signoff"]');
        await page.click('#btnMin');
        await page.waitForTimeout(180);
        assertCollapsedHealthy(await inspectDialog(page), 'iframe button focused collapse', { expectNotFarLeft: true, minExpectedLeft: 600 });
        await dragCollapsedBarTo(page, 850, 500);
        await page.click('#btnMin');
        await page.waitForTimeout(200);
        await assertExpandedHealthy(page, 'iframe button focused expand');

        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '10_unfocused_and_blurred_host_states',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser);
      try {
        // 10a. Host input focused outside iframe -> collapse must NOT steal host input focus & layout must work
        await page.click('#hostInput');
        await page.click('#btnMin');
        await page.waitForTimeout(180);
        assertCollapsedHealthy(await inspectDialog(page), 'host input unfocused iframe collapse', { expectNotFarLeft: true, minExpectedLeft: 600 });
        await dragCollapsedBarTo(page, 720, 450);
        await page.click('#btnMin');
        await page.waitForTimeout(200);
        await assertExpandedHealthy(page, 'host input unfocused iframe expand');

        // 10b. Host button focused outside iframe
        await page.focus('#hostBtn');
        await page.click('#btnMin');
        await page.waitForTimeout(180);
        assertCollapsedHealthy(await inspectDialog(page), 'host button focused collapse', { expectNotFarLeft: true, minExpectedLeft: 600 });
        await page.click('#btnMin');
        await page.waitForTimeout(200);
        await assertExpandedHealthy(page, 'host button focused expand');

        // 10c. Window blurred / document.hasFocus() === false (cross-window focus loss)
        await page.evaluate(() => {
          window.__origHasFocus = document.hasFocus.bind(document);
          document.hasFocus = () => false;
          window.dispatchEvent(new Event('blur'));
        });
        await page.click('#btnMin');
        await page.waitForTimeout(180);
        assertCollapsedHealthy(await inspectDialog(page), 'unfocused window collapse', { expectNotFarLeft: true, minExpectedLeft: 600 });
        await dragCollapsedBarTo(page, 640, 380);
        await page.click('#btnMin');
        await page.waitForTimeout(200);
        await page.evaluate(() => {
          if (window.__origHasFocus) document.hasFocus = window.__origHasFocus;
          window.dispatchEvent(new Event('focus'));
        });
        await assertExpandedHealthy(page, 'unfocused window expand');

        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '11_drag_to_all_corners_and_offscreen_clamping',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser);
      try {
        const targets = [
          { label: 'center', x: 720, y: 450 },
          { label: 'top-left', x: 10, y: 10 },
          { label: 'bottom-right', x: 1430, y: 890 },
          { label: 'far-negative-offscreen', x: -500, y: -400 },
          { label: 'far-positive-offscreen', x: 2400, y: 1800 },
        ];
        for (const t of targets) {
          await page.click('#btnMin');
          await page.waitForTimeout(180);
          assertCollapsedHealthy(await inspectDialog(page), `collapse before ${t.label}`);
          await dragCollapsedBarTo(page, t.x, t.y);
          assertCollapsedHealthy(await inspectDialog(page), `clamped at ${t.label}`);
          await page.click('#btnMin');
          await page.waitForTimeout(200);
          await assertExpandedHealthy(page, `expand from ${t.label}`);
        }
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '12_close_and_reopen_expanded_collapsed_and_reused_header',
    async run(browser) {
      // 12a. Fresh DOM close while collapsed -> reopen -> collapse/drag/expand
      const { page: p1, pageErrors: e1 } = await openHarnessPage(browser);
      try {
        await p1.click('#btnMin');
        await p1.waitForTimeout(180);
        assertCollapsedHealthy(await inspectDialog(p1), 'collapse before close');
        await dragCollapsedBarTo(p1, 700, 420);
        await p1.click('#btnClose');
        await p1.waitForTimeout(150);
        assert.equal((await inspectDialog(p1)).exists, false);

        await p1.evaluate(() => window.edaEsbuildExportName.eprjphysWorkbenchReveal());
        await p1.waitForTimeout(250);
        await assertExpandedHealthy(p1, 'reopen after collapsed close');

        await p1.click('#btnMin');
        await p1.waitForTimeout(180);
        assertCollapsedHealthy(await inspectDialog(p1), 're-collapse after reopen', { expectNotFarLeft: true, minExpectedLeft: 600 });
        await p1.click('#btnMin');
        await p1.waitForTimeout(200);
        await assertExpandedHealthy(p1, 're-expand after reopen');
        assert.deepEqual(e1, []);
      } finally {
        await p1.close();
      }

      // 12b & 12c. Reused host box & header across close -> reopen (both destroyed-iframe AND kept-iframe v-show close!)
      for (const reuseMode of [true, 'keep-iframe']) {
        const { page: p2, pageErrors: e2 } = await openHarnessPage(browser, { reuseBoxOnClose: reuseMode });
        try {
          await p2.click('#btnMin');
          await p2.waitForTimeout(180);
          assertCollapsedHealthy(await inspectDialog(p2), `reused-box(${reuseMode}) collapse 1`);
          await p2.click('#btnClose');
          await p2.waitForTimeout(150);
          const staleAfterClose = await p2.evaluate(() => {
            const b = document.getElementById('eprjphys_main_panel_dialog_box');
            return {
              collapsed: b?.getAttribute('data-eprjphys-collapsed'),
              leftPrio: b?.style?.getPropertyPriority?.('left') || '',
            };
          });
          assert.equal(staleAfterClose.collapsed, null,
            `Reused host box(${reuseMode}) retained data-eprjphys-collapsed="1" after close! ${JSON.stringify(staleAfterClose)}`);
          assert.equal(staleAfterClose.leftPrio, '',
            `Reused host box(${reuseMode}) retained !important left style after close! ${JSON.stringify(staleAfterClose)}`);

          await p2.evaluate(() => window.edaEsbuildExportName.eprjphysWorkbenchReveal());
          await p2.waitForTimeout(250);
          await assertExpandedHealthy(p2, `reused-box(${reuseMode}) reopen`);

          await p2.click('#btnMin');
          await p2.waitForTimeout(180);
          assertCollapsedHealthy(await inspectDialog(p2), `reused-box(${reuseMode}) collapse 2`, { expectNotFarLeft: true, minExpectedLeft: 600 });
          await dragCollapsedBarTo(p2, 700, 440);
          await p2.click('#btnMin');
          await p2.waitForTimeout(200);
          await assertExpandedHealthy(p2, `reused-box(${reuseMode}) expand 2`);
          assert.deepEqual(e2, []);
        } finally {
          await p2.close();
        }
      }
    },
  },

  {
    name: '13_worker_mode_iframe_only_fallback',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser, { loadDistInHost: false });
      try {
        await selectAllHostContent(page);
        await page.click('#btnMin');
        await page.waitForTimeout(200);
        assertCollapsedHealthy(await inspectDialog(page), 'worker-mode collapse', { expectNotFarLeft: true, minExpectedLeft: 600 });
        await dragCollapsedBarTo(page, 680, 440);
        await page.click('#btnMin');
        await page.waitForTimeout(220);
        await assertExpandedHealthy(page, 'worker-mode expand');

        // Close while collapsed and reopen in worker mode
        await page.click('#btnMin');
        await page.waitForTimeout(180);
        await page.click('#btnClose');
        await page.waitForTimeout(150);
        await page.evaluate(() => window.__openPanel('/iframe/index.html', 1080, 720, 'eprjphys_main_panel', {}));
        await page.waitForTimeout(250);
        await assertExpandedHealthy(page, 'worker-mode reopen');
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '14_rapid_double_click_and_click_spam',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser);
      try {
        // Rapid 10-click spam on collapse/expand (even count -> should end expanded!)
        for (let i = 0; i < 10; i += 1) {
          await page.click('#btnMin', { delay: 10 });
          await page.waitForTimeout(25);
        }
        await page.waitForTimeout(300);
        const snap = await inspectDialog(page);
        if (snap.collapsedAttr === '1') {
          assertCollapsedHealthy(snap, 'spam ended collapsed');
          await page.click('#btnMin');
          await page.waitForTimeout(250);
        }
        await assertExpandedHealthy(page, 'post-spam expanded');

        // Rapid double-click on collapse button
        await page.dblclick('#btnMin');
        await page.waitForTimeout(300);
        const afterDbl = await inspectDialog(page);
        if (afterDbl.collapsedAttr === '1') {
          await page.click('#btnMin');
          await page.waitForTimeout(250);
        }
        await assertExpandedHealthy(page, 'post-dblclick expanded');
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '15_mid_drag_interrupts_pointercancel_leave_blur_escape_no_swallowed_click',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser);
      try {
        for (const interrupt of ['pointercancel', 'lostpointercapture', 'blur', 'escape', 'leave-viewport']) {
          await page.click('#btnMin');
          await page.waitForTimeout(180);
          assertCollapsedHealthy(await inspectDialog(page), `pre-${interrupt} collapse`);

          await dragCollapsedBarTo(page, 680, 420, { interrupt });
          assertCollapsedHealthy(await inspectDialog(page), `post-${interrupt} still healthy`);

          // Dispatch a direct click WITHOUT prior pointerdown on header (catches stuck suppressClick!)
          await page.evaluate(() => {
            document.getElementById('btnMin')?.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, detail: 1 }));
          });
          await page.waitForTimeout(220);
          await assertExpandedHealthy(page, `expand immediately after ${interrupt}`);
        }
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '16_viewport_resize_while_collapsed_and_expanded',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser);
      try {
        await page.click('#btnMin');
        await page.waitForTimeout(180);
        assertCollapsedHealthy(await inspectDialog(page), 'pre-resize collapsed');

        for (const vp of [{ width: 720, height: 520 }, { width: 480, height: 400 }, { width: 1440, height: 900 }]) {
          await page.setViewportSize(vp);
          await page.waitForTimeout(120);
          assertCollapsedHealthy(await inspectDialog(page), `collapsed at ${vp.width}x${vp.height}`);
        }

        await page.click('#btnMin');
        await page.waitForTimeout(220);
        await assertExpandedHealthy(page, 'expanded at 1440x900');

        // Resize viewport smaller while expanded -> header must remain reachable on-screen
        await page.setViewportSize({ width: 900, height: 640 });
        await page.waitForTimeout(150);
        const smallExp = await inspectDialog(page);
        assert.ok(smallExp.headerRect && smallExp.headerRect.left >= -1 && smallExp.headerRect.top >= -1 &&
          smallExp.headerRect.left < 900 && smallExp.headerRect.top < 640,
          `Expanded header unreachable after viewport shrink: ${JSON.stringify(smallExp.headerRect)}`);

        await page.setViewportSize(VIEWPORT);
        await page.waitForTimeout(150);
        await assertExpandedHealthy(page, 'expanded back at 1440x900');
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '17_corrupted_localstorage_and_offscreen_initial_geometry',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser, {
        initialLeft: -900,
        initialTop: -500,
        seedLocalStorage: {
          eprjphys_panel_folded: 'corrupt-value-1',
          'eprjphys.uiScale': 'NaN',
          'eprjphys.railOrder': '{invalid json',
          eprjphys_panel_geometry: '{"left":-99999,"top":"NaN","width":-50,"height":0}',
        },
      });
      try {
        // Trigger reveal/self-heal on offscreen initial box + corrupted storage
        await page.evaluate(() => window.edaEsbuildExportName.eprjphysWorkbenchReveal());
        await page.waitForTimeout(250);
        await assertExpandedHealthy(page, 'self-healed from offscreen initial coords + corrupt storage');

        await page.click('#btnMin');
        await page.waitForTimeout(180);
        assertCollapsedHealthy(await inspectDialog(page), 'collapsed after self-heal');
        await dragCollapsedBarTo(page, 700, 440);
        await page.click('#btnMin');
        await page.waitForTimeout(220);
        await assertExpandedHealthy(page, 'expanded after self-heal cycle');
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '18_stress_35_mixed_cycles',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser);
      try {
        const dragPoints = [
          [720, 450], [180, 120], [1260, 760], [640, 360], [-200, -100], [1800, 1100], [720, 450],
        ];
        for (let i = 0; i < CLI_OPTS.stressCycles; i += 1) {
          const mode = i % 5;
          const frame = page.frame({ url: 'http://eda.test/iframe/index.html' });
          if (mode === 0) {
            await selectAllHostContent(page);
          } else if (mode === 1) {
            await frame.click('#edsWsTitle');
            await page.keyboard.press('Control+a');
          } else if (mode === 2) {
            await page.click('#hostInput');
          } else if (mode === 3) {
            await selectHeaderRange(page);
          } else {
            await frame.click('#btnOpenSettings');
            await frame.locator('#cfgOwner').waitFor({ state: 'visible', timeout: 3000 });
            await frame.click('#cfgOwner');
          }

          await page.click('#btnMin');
          await page.waitForTimeout(90);
          assertCollapsedHealthy(await inspectDialog(page), `stress cycle ${i + 1} collapse`);

          const [tx, ty] = dragPoints[i % dragPoints.length];
          const interrupt = i % 9 === 4 ? 'pointercancel' : (i % 9 === 8 ? 'blur' : null);
          await dragCollapsedBarTo(page, tx, ty, { steps: 3, interrupt });
          assertCollapsedHealthy(await inspectDialog(page), `stress cycle ${i + 1} drag`);

          if (i % 7 === 6) {
            await page.click('#btnClose');
            await page.waitForTimeout(80);
            await page.evaluate(() => window.edaEsbuildExportName.eprjphysWorkbenchReveal());
            await page.waitForTimeout(180);
            await assertExpandedHealthy(page, `stress cycle ${i + 1} reopen`, { checkInteractive: true });
          } else {
            await page.click('#btnMin');
            await page.waitForTimeout(100);
            if (mode === 4) {
              const closeBtn = frame.locator('#btnCloseConnectDrawer');
              if (await closeBtn.isVisible().catch(() => false)) await closeBtn.click();
            }
            await assertExpandedHealthy(page, `stress cycle ${i + 1} expand`, { checkInteractive: (i % 3 === 0) });
          }
        }
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '19_worker_mode_parent_wrapper_hide_close_reopen',
    async run(browser) {
      // Worker mode (no dist/index.js in host) + host closes by hiding ancestor wrapper (#dialogMount)
      // while collapsed, without detaching iframe (no pagehide, no box style mutation).
      const { page, pageErrors } = await openHarnessPage(browser, {
        loadDistInHost: false,
        reuseBoxOnClose: 'hide-parent-keep-iframe',
      });
      try {
        await selectAllHostContent(page);
        await page.click('#btnMin');
        await page.waitForTimeout(180);
        assertCollapsedHealthy(await inspectDialog(page), 'worker parent-hide collapse 1');
        await dragCollapsedBarTo(page, 680, 420);

        await page.click('#btnClose');
        await page.waitForTimeout(150);
        const staleAfterClose = await page.evaluate(() => {
          const b = document.getElementById('eprjphys_main_panel_dialog_box');
          return {
            collapsed: b?.getAttribute('data-eprjphys-collapsed'),
            leftPrio: b?.style?.getPropertyPriority?.('left') || '',
          };
        });
        assert.equal(staleAfterClose.collapsed, null,
          `Worker mode parent-wrapper close retained data-eprjphys-collapsed="1"! ${JSON.stringify(staleAfterClose)}`);
        assert.equal(staleAfterClose.leftPrio, '',
          `Worker mode parent-wrapper close retained !important left style! ${JSON.stringify(staleAfterClose)}`);

        // Host re-shows parent wrapper + dialog
        await page.evaluate(() => window.__openPanel('/iframe/index.html', 1080, 720, 'eprjphys_main_panel', {}));
        await page.waitForTimeout(250);
        await assertExpandedHealthy(page, 'worker parent-hide reopen');

        await page.click('#btnMin');
        await page.waitForTimeout(180);
        assertCollapsedHealthy(await inspectDialog(page), 'worker parent-hide collapse 2', { expectNotFarLeft: true, minExpectedLeft: 600 });
        await dragCollapsedBarTo(page, 700, 440);
        await page.click('#btnMin');
        await page.waitForTimeout(200);
        await assertExpandedHealthy(page, 'worker parent-hide expand 2');
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '20_expanded_drag_plus_repeated_transform_cycles',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser, { layout: 'eda-native-transform' });
      try {
        // Cycle 1: collapse transform-centered -> drag to center -> expand
        await page.click('#btnMin');
        await page.waitForTimeout(180);
        assertCollapsedHealthy(await inspectDialog(page), 'transform cycle 1 collapse');
        await dragCollapsedBarTo(page, 720, 450);
        await page.click('#btnMin');
        await page.waitForTimeout(220);
        await assertExpandedHealthy(page, 'transform cycle 1 expand');

        // Drag expanded dialog natively to a new on-screen position
        const tb = await page.locator('#dlgTitle').boundingBox();
        await page.mouse.move(tb.x + 20, tb.y + 8);
        await page.mouse.down();
        await page.mouse.move(tb.x + 80, tb.y + 40, { steps: 5 });
        await page.mouse.up();
        await page.waitForTimeout(120);
        const movedExp = await assertExpandedHealthy(page, 'after expanded native drag');

        // Cycle 2: select all -> collapse -> drag to bottom-left -> expand -> must remain on-screen and interactive!
        await selectAllHostContent(page);
        await page.click('#btnMin');
        await page.waitForTimeout(180);
        assertCollapsedHealthy(await inspectDialog(page), 'transform cycle 2 collapse');
        await dragCollapsedBarTo(page, 120, 820);
        await page.click('#btnMin');
        await page.waitForTimeout(220);
        const exp2 = await assertExpandedHealthy(page, 'transform cycle 2 expand');
        assert.ok(Math.abs(exp2.innerRect.left - movedExp.innerRect.left) <= 10,
          `Expanded position lost after second cycle: moved=${movedExp.innerRect.left} exp2=${exp2.innerRect.left}`);
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '21_host_input_focused_with_non_editable_dom_selection',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser);
      try {
        // Focus host <input> (or hidden shortcut <textarea>) WHILE non-editable host DOM Range is selected!
        await page.evaluate(() => {
          const ta = document.createElement('textarea');
          ta.id = 'edaShortcutProxy';
          ta.style.cssText = 'position:fixed;left:-9999px;top:0;width:1px;height:1px;opacity:0;';
          document.body.appendChild(ta);
          ta.focus();
          const sel = window.getSelection();
          sel.removeAllRanges();
          const range = document.createRange();
          range.selectNodeContents(document.getElementById('hostSelectableLabel'));
          sel.addRange(range);
        });
        const preSel = await page.evaluate(() => ({
          active: document.activeElement?.id,
          selLen: window.getSelection().toString().length,
        }));
        assert.equal(preSel.active, 'edaShortcutProxy');
        assert.ok(preSel.selLen > 5, `Expected non-editable DOM range selected alongside textarea focus, got ${JSON.stringify(preSel)}`);

        await page.click('#btnMin');
        await page.waitForTimeout(200);
        const col = await inspectDialog(page);
        assertCollapsedHealthy(col, 'textarea-focused + DOM selection collapse', { expectNotFarLeft: true, minExpectedLeft: 600 });
        assert.equal(col.hostSelLen, 0, `Non-editable DOM selection leaked when host textarea was focused: hostSelLen=${col.hostSelLen}`);

        // Now focus hidden shortcut textarea + select non-editable DOM range WHILE COLLAPSED, then drag!
        // Because collapsed drag calls preventDefault() on mousedown, clearNonEditableSelection MUST clear DOM selection even while textarea is activeElement!
        await page.evaluate(() => {
          const ta = document.getElementById('edaShortcutProxy');
          ta.focus();
          const sel = window.getSelection();
          sel.removeAllRanges();
          const range = document.createRange();
          range.selectNodeContents(document.getElementById('hostSelectableLabel'));
          sel.addRange(range);
        });
        await dragCollapsedBarTo(page, 700, 440);
        const afterCollapsedDrag = await inspectDialog(page);
        assert.equal(afterCollapsedDrag.hostSelLen, 0,
          `Non-editable DOM selection leaked during collapsed drag while host textarea was focused: hostSelLen=${afterCollapsedDrag.hostSelLen}`);

        await page.click('#btnMin');
        await page.waitForTimeout(220);
        await assertExpandedHealthy(page, 'textarea-focused + DOM selection expand');
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '22_worker_mode_keep_iframe_display_none_close_reopen',
    async run(browser) {
      // Worker mode (no dist/index.js in host) + reuseBoxOnClose='keep-iframe' (box.style.display='none', iframe stays mounted!)
      const { page, pageErrors } = await openHarnessPage(browser, {
        loadDistInHost: false,
        reuseBoxOnClose: 'keep-iframe',
      });
      try {
        await selectAllHostContent(page);
        await page.click('#btnMin');
        await page.waitForTimeout(200);
        assertCollapsedHealthy(await inspectDialog(page), 'worker keep-iframe collapse 1', { expectNotFarLeft: true, minExpectedLeft: 600 });
        await dragCollapsedBarTo(page, 680, 420);

        await page.click('#btnClose');
        await page.waitForTimeout(180);

        // Verify synchronous pre-persistence cleanup ran BEFORE host close handler could snapshot !important styles!
        const closeLog = await page.evaluate(() => window.__hostLogs.filter((l) => l.ev === 'native-close').at(-1));
        assert.equal(closeLog?.collapsedAttrAtClose, null,
          `Synchronous pre-close cleanup missed! Host close handler saw collapsedAttr=${closeLog?.collapsedAttrAtClose}`);
        assert.equal(closeLog?.leftPrioAtClose, '',
          `Synchronous pre-close cleanup missed! Host close handler saw !important left`);

        // Reopen by unhiding the same box & iframe (no new iframe load!)
        await page.evaluate(() => window.__openPanel('/iframe/index.html', 1080, 720, 'eprjphys_main_panel', {}));
        await page.waitForTimeout(250);
        await assertExpandedHealthy(page, 'worker keep-iframe reopen');

        // Must STILL be able to collapse -> drag -> expand cleanly (listeners must NOT have been killed permanently!)
        await page.click('#btnMin');
        await page.waitForTimeout(200);
        assertCollapsedHealthy(await inspectDialog(page), 'worker keep-iframe collapse 2 after reopen', { expectNotFarLeft: true, minExpectedLeft: 600 });
        await dragCollapsedBarTo(page, 700, 440);
        await page.click('#btnMin');
        await page.waitForTimeout(220);
        await assertExpandedHealthy(page, 'worker keep-iframe expand 2 after reopen');
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '23_narrow_dpi_viewport_offscreen_controls_and_expanded_header_user_select',
    async run(browser) {
      const { page, pageErrors } = await openHarnessPage(browser, {
        initialLeft: 700,
        initialTop: 60,
        initialWidth: 1080,
        initialHeight: 720,
      });
      try {
        await page.setViewportSize({ width: 1000, height: 700 });
        await page.waitForTimeout(200);
        await page.evaluate(() => window.edaEsbuildExportName.eprjphysWorkbenchReveal());
        await page.waitForTimeout(220);

        const snap = await inspectDialog(page);
        assert.ok(snap.btnMinRect && snap.btnMinRect.right <= 1000 && snap.btnMinRect.left >= 0,
          `btnMin stuck offscreen right on 1000x700 DPI viewport! btnMinRect=${JSON.stringify(snap.btnMinRect)} innerRect=${JSON.stringify(snap.innerRect)}`);
        assert.ok(snap.btnCloseRect && snap.btnCloseRect.right <= 1000 && snap.btnCloseRect.left >= 0,
          `btnClose stuck offscreen right on 1000x700 DPI viewport! btnCloseRect=${JSON.stringify(snap.btnCloseRect)}`);
        assert.equal(snap.hits.btnMin, true, 'btnMin must be hit-testable on narrow viewport');
        assert.equal(snap.hits.btnClose, true, 'btnClose must be hit-testable on narrow viewport');

        // Verify expanded header enforces user-select: none (prevents drag-select blue highlight on title!)
        const hdrSelect = await page.evaluate(() => {
          const title = document.getElementById('dlgTitle');
          return getComputedStyle(title).userSelect;
        });
        assert.equal(hdrSelect, 'none', `Expanded header title must have user-select: none, got ${hdrSelect}`);
        assert.deepEqual(pageErrors, []);
      } finally {
        await page.close();
      }
    },
  },

  {
    name: '24_transform_3_cycles_css_only_width_and_openIFrame_false_offscreen_recovery',
    async run(browser) {
      // 24a: eda-native-transform + CSS-only inner width (no inline inner.style.width) across 3 full cycles
      const { page: p1, pageErrors: e1 } = await openHarnessPage(browser, {
        layout: 'eda-native-transform',
        cssOnlyInnerWidth: true,
      });
      try {
        for (let c = 1; c <= 3; c += 1) {
          await selectAllHostContent(p1);
          await p1.click('#btnMin');
          await p1.waitForTimeout(180);
          assertCollapsedHealthy(await inspectDialog(p1), `css-width transform cycle ${c} collapse`);
          await dragCollapsedBarTo(p1, 500 + c * 90, 320 + c * 40);
          await p1.click('#btnMin');
          await p1.waitForTimeout(220);
          await assertExpandedHealthy(p1, `css-width transform cycle ${c} expand`);
        }
        assert.deepEqual(e1, []);
      } finally {
        await p1.close();
      }

      // 24b: Existing dialog pushed offscreen (-1200) & inner hidden via opacity:0, openIFrame returns false -> reveal self-heals!
      const { page: p2, pageErrors: e2 } = await openHarnessPage(browser);
      try {
        await p2.evaluate(() => {
          const box = document.getElementById('eprjphys_main_panel_dialog_box');
          const inner = document.getElementById('inner');
          box.style.left = '-1200px';
          box.style.top = '-900px';
          inner.style.opacity = '0';
          inner.style.pointerEvents = 'none';
          window.eda.sys_IFrame.openIFrame = async () => false;
          window.eda.sys_IFrame.showIFrame = async () => false;
        });
        await p2.evaluate(() => window.edaEsbuildExportName.eprjphysWorkbenchReveal());
        await p2.waitForTimeout(250);
        await assertExpandedHealthy(p2, 'openIFrame=false offscreen/invisible recovery');
        assert.deepEqual(e2, []);
      } finally {
        await p2.close();
      }
    },
  },
];

async function main() {
  const { chromium } = resolvePlaywright();
  const launchOpts = { headless: true };
  if (process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL) {
    launchOpts.channel = process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL;
  }
  const browser = await chromium.launch(launchOpts);
  const selected = CLI_OPTS.caseFilter
    ? TEST_CASES.filter((c) => c.name.includes(CLI_OPTS.caseFilter))
    : TEST_CASES;

  const summary = { passed: [], failed: [], screenshots: SAVED_SCREENSHOTS };
  try {
    for (const tc of selected) {
      const t0 = Date.now();
      try {
        await tc.run(browser);
        const ms = Date.now() - t0;
        summary.passed.push({ name: tc.name, ms });
        console.log(`PASS  ${tc.name} (${ms}ms)`);
      } catch (err) {
        const ms = Date.now() - t0;
        const msg = String(err?.message || err);
        summary.failed.push({ name: tc.name, ms, error: msg });
        console.log(`FAIL  ${tc.name} (${ms}ms)\n      ${msg.replace(/\n/g, '\n      ')}`);
      }
    }
  } finally {
    await browser.close();
  }

  console.log('\n=== SUMMARY ===');
  console.log(`Passed: ${summary.passed.length}/${selected.length}, Failed: ${summary.failed.length}/${selected.length}`);
  if (SAVED_SCREENSHOTS.length > 0) {
    console.log('Screenshots:');
    for (const s of SAVED_SCREENSHOTS) {
      console.log(`Screenshot: ${s.path} | ${s.description}`);
    }
  }
  if (summary.failed.length > 0) {
    process.exitCode = 1;
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(2);
});
