import { readFileSync } from 'node:fs';
import { beforeEach, expect, test } from 'vitest';

const read = rel => readFileSync(new URL(rel, import.meta.url), 'utf8');

function loadAboutPanelDrawing() {
  const tpl = read('../iframe/src/index.tpl.html');
  const includes = [...tpl.matchAll(/^@@include js\/(about_(?:modal|geometry_utils|panel_drawing\w*)\.js)$/gm)]
    .map(m => m[1]);
  if (!includes.includes('about_panel_drawing.js')) {
    throw new Error('about_panel_drawing.js not found in index.tpl.html');
  }
  const source = ['core_utils.js', ...includes].map(name => read('../iframe/src/js/' + name)).join('\n');
  const factory = new Function(source + '\nreturn AboutPanelDrawing;');
  return factory();
}

function makeSampleBoard() {
  return {
    board_name: 'demo-panel-board',
    bbox_mm: [0, 0, 50.5, 19.7],
    outline_mm: [[0, 0], [50.5, 0], [50.5, 19.7], [0, 19.7]],
    components: [
      {
        ref: 'LED1',
        value: 'LED-0603',
        footprint: 'LED-SMD_0603',
        layer: 'top',
        x_mm: 12.0,
        y_mm: 10.0,
        bbox_mm: [11.2, 9.6, 12.8, 10.4],
      },
      {
        ref: 'SW1',
        value: 'TACT-SW',
        footprint: 'SW-SMD_6x6',
        layer: 'top',
        x_mm: 28.0,
        y_mm: 10.0,
        bbox_mm: [25.0, 7.0, 31.0, 13.0],
      },
    ],
    holes: [
      { x_mm: 3.0, y_mm: 3.0, diameter_mm: 2.2 },
      { x_mm: 47.5, y_mm: 16.7, diameter_mm: 2.2 },
    ],
  };
}

beforeEach(() => {
  document.head.innerHTML = '';
  document.body.innerHTML = '<button id="btnOpenPanelModal" type="button">导出顶/背板图纸</button>';
  delete window.AboutPanelDrawing;
  delete window.__EPRJ_PANEL_DRAWING__;
});

test('wireframe preview is expanded by default when opening the panel drawing modal', () => {
  const panelDrawing = loadAboutPanelDrawing();
  panelDrawing.bind();

  expect(panelDrawing.isWireframeExpanded()).toBe(true);

  panelDrawing.open({ boardSource: makeSampleBoard() });

  const modal = document.getElementById('panelExportModal');
  const wfBtn = document.getElementById('btnTogglePanelWireframe');
  const wfWrap = document.getElementById('panelWireframeWrap');
  const wfHost = document.getElementById('panelWireframeHost');

  expect(modal?.classList.contains('open')).toBe(true);
  expect(panelDrawing.isWireframeExpanded()).toBe(true);
  expect(wfBtn?.disabled).toBe(false);
  expect(wfBtn?.classList.contains('active')).toBe(true);
  expect(wfBtn?.getAttribute('aria-expanded')).toBe('true');
  expect(wfWrap?.hidden).toBe(false);
  expect(wfHost?.querySelector('svg.ep-panel-wf-svg')).not.toBeNull();
});

test('clicking wireframe toggle collapses and re-expands cleanly, and reopening restores default expanded state', () => {
  const panelDrawing = loadAboutPanelDrawing();
  panelDrawing.bind();
  panelDrawing.open({ boardSource: makeSampleBoard() });

  const wfBtn = document.getElementById('btnTogglePanelWireframe');
  const wfWrap = document.getElementById('panelWireframeWrap');
  const wfHost = document.getElementById('panelWireframeHost');

  // Collapse via button click
  wfBtn?.click();
  expect(panelDrawing.isWireframeExpanded()).toBe(false);
  expect(wfBtn?.classList.contains('active')).toBe(false);
  expect(wfBtn?.getAttribute('aria-expanded')).toBe('false');
  expect(wfWrap?.hidden).toBe(true);

  // Change side while collapsed, then re-expand and verify SVG updates
  panelDrawing.setSide('bottom');
  wfBtn?.click();
  expect(panelDrawing.isWireframeExpanded()).toBe(true);
  expect(wfBtn?.classList.contains('active')).toBe(true);
  expect(wfBtn?.getAttribute('aria-expanded')).toBe('true');
  expect(wfWrap?.hidden).toBe(false);
  const svgAfterReexpand = wfHost?.querySelector('svg.ep-panel-wf-svg');
  expect(svgAfterReexpand).not.toBeNull();
  expect(svgAfterReexpand?.textContent).toContain('BOTTOM');

  // Collapse, close, then reopen via trigger button -> expanded by default again
  wfBtn?.click();
  expect(panelDrawing.isWireframeExpanded()).toBe(false);
  panelDrawing.close();
  document.getElementById('btnOpenPanelModal')?.click();
  expect(panelDrawing.isOpen()).toBe(true);
  expect(panelDrawing.isWireframeExpanded()).toBe(true);
  expect(wfBtn?.classList.contains('active')).toBe(true);
  expect(wfBtn?.getAttribute('aria-expanded')).toBe('true');
  expect(wfWrap?.hidden).toBe(false);
});

test('explicit expandWireframe: false still opens collapsed and no-board state keeps preview hidden', () => {
  const panelDrawing = loadAboutPanelDrawing();
  panelDrawing.bind();

  // No board loaded: toggle disabled and preview hidden even though wireframeExpanded defaults to true
  panelDrawing.open();
  const wfBtn = document.getElementById('btnTogglePanelWireframe');
  const wfWrap = document.getElementById('panelWireframeWrap');
  expect(wfBtn?.disabled).toBe(true);
  expect(wfBtn?.classList.contains('active')).toBe(false);
  expect(wfBtn?.getAttribute('aria-expanded')).toBe('false');
  expect(wfWrap?.hidden).toBe(true);

  // Explicit opt-out with board loaded
  panelDrawing.open({ boardSource: makeSampleBoard(), expandWireframe: false });
  expect(panelDrawing.isWireframeExpanded()).toBe(false);
  expect(wfBtn?.disabled).toBe(false);
  expect(wfBtn?.classList.contains('active')).toBe(false);
  expect(wfBtn?.getAttribute('aria-expanded')).toBe('false');
  expect(wfWrap?.hidden).toBe(true);

  // Modal body flex children do not shrink so scrolling stays clean when expanded
  const styleEl = document.getElementById('eprjphys-panel-drawing-css');
  expect(styleEl?.textContent).toContain('#panelExportModal .about-modal-body > *');
  expect(styleEl?.textContent).toContain('flex-shrink: 0;');
});

test('panel export tablist keeps #panelMirrorBadge outside role="tablist", exposes aria-label/aria-controls, and supports arrow keys', () => {
  const tpl = read('../iframe/src/index.tpl.html');
  const includes = [...tpl.matchAll(/^@@include js\/(about_(?:modal|geometry_utils|panel_drawing\w*)\.js)$/gm)]
    .map(m => m[1]);
  const source = ['core_utils.js', 'components.js', 'dialog_focus.js', ...includes]
    .map(name => read('../iframe/src/js/' + name)).join('\n');
  const { AboutPanelDrawing } = new Function(source + '\nreturn { AboutPanelDrawing };')();

  AboutPanelDrawing.bind();
  AboutPanelDrawing.open({ boardSource: makeSampleBoard() });

  const tablist = document.getElementById('panelSideTabs');
  const mirrorBadge = document.getElementById('panelMirrorBadge');
  const topTab = document.getElementById('btnAboutSideTop');
  const botTab = document.getElementById('btnAboutSideBottom');
  const tabPanel = document.getElementById('panelExportTabPanel');

  expect(tablist?.getAttribute('role')).toBe('tablist');
  expect(tablist?.getAttribute('aria-label')).toBeTruthy();
  expect(mirrorBadge).not.toBeNull();
  expect(tablist?.contains(mirrorBadge)).toBe(false);
  expect(tabPanel?.getAttribute('role')).toBe('tabpanel');
  expect(topTab?.getAttribute('aria-controls')).toBe('panelExportTabPanel');
  expect(botTab?.getAttribute('aria-controls')).toBe('panelExportTabPanel');
  expect(topTab?.getAttribute('aria-selected')).toBe('true');
  expect(topTab?.getAttribute('tabindex')).toBe('0');
  expect(botTab?.getAttribute('aria-selected')).toBe('false');
  expect(botTab?.getAttribute('tabindex')).toBe('-1');

  // ArrowRight switches from Top to Bottom and updates roving tabindex & aria-labelledby
  topTab?.focus();
  topTab?.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }));
  expect(document.activeElement).toBe(botTab);
  expect(botTab?.getAttribute('aria-selected')).toBe('true');
  expect(botTab?.getAttribute('tabindex')).toBe('0');
  expect(topTab?.getAttribute('aria-selected')).toBe('false');
  expect(topTab?.getAttribute('tabindex')).toBe('-1');
  expect(tabPanel?.getAttribute('aria-labelledby')).toBe('btnAboutSideBottom');
  expect(mirrorBadge?.classList.contains('is-mirror')).toBe(true);

  // Home returns to Top tab
  botTab?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true, cancelable: true }));
  expect(document.activeElement).toBe(topTab);
  expect(topTab?.getAttribute('aria-selected')).toBe('true');
  expect(topTab?.getAttribute('tabindex')).toBe('0');
  expect(tabPanel?.getAttribute('aria-labelledby')).toBe('btnAboutSideTop');

  // End jumps to Bottom tab
  topTab?.dispatchEvent(new KeyboardEvent('keydown', { key: 'End', bubbles: true, cancelable: true }));
  expect(document.activeElement).toBe(botTab);
  expect(botTab?.getAttribute('aria-selected')).toBe('true');
  expect(botTab?.getAttribute('tabindex')).toBe('0');

  // Programmatic setSide syncs roving tabindex
  AboutPanelDrawing.setSide('top');
  expect(topTab?.getAttribute('aria-selected')).toBe('true');
  expect(topTab?.getAttribute('tabindex')).toBe('0');
  expect(botTab?.getAttribute('tabindex')).toBe('-1');

  AboutPanelDrawing.close();
});
