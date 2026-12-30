"""Behavioral checks for physics layer navigation and the three-step guide."""

import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.node

JS = Path(__file__).resolve().parents[1] / "jlc-extension" / "iframe" / "src" / "js"

# Use only Node built-ins. The real three partials share one lexical scope in the iframe.
_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
class Element {
  constructor(tag = 'div') {
    this.tagName = tag;
    this.children = [];
    this.style = {};
    this.handlers = {};
    this.nodes = {};
    this.className = '';
    this.dataset = {};
    this.value = '';
    this.hidden = false;
    this.classList = {contains: cls => this.className.split(' ').includes(cls)};
  }
  set innerHTML(html) {
    this.html = html;
    this.children = [];
    this.nodes = {};
    for (const m of html.matchAll(/<button\b([^>]*)>(.*?)<\/button>/g)) {
      const btn = new Element('button');
      const idM = m[1].match(/\bid="([^"]+)"/);
      const actM = m[1].match(/\bdata-empty-action="([^"]+)"/);
      if (idM) {
        btn.id = idM[1];
        this.nodes['#' + btn.id] = btn;
      }
      if (actM) {
        this.nodes['[data-empty-action="' + actM[1] + '"]'] = btn;
      }
      btn.textContent = m[2];
      this.nodes.button ??= btn;
    }
    if (html.includes('phy-guide-card')) this.nodes['.phy-guide-card'] = new Element();
  }
  setAttribute(key,value) { this[key] = value; }
  focus() { context.document.activeElement = this; }
  scrollIntoView(opts) { this.scrolled = opts.inline; }
  appendChild(el) { this.children.push(el); el.parentElement = this; return el; }
  querySelector(key) { return this.nodes[key] || null; }
  querySelectorAll(key) { return this.nodes[key] || []; }
  addEventListener(type, fn) { this.handlers[type] = fn; }
  click() { this.handlers.click?.(); }
}
const host = new Element(), canvas = host.appendChild(new Element('canvas'));
const calls = [], actions = [], select = new Element('select');
const ui = {
  heatmapCanvas: canvas, railSelect: select, layerTabs: new Element(), stitchField: new Element(),
  legendMin: new Element(), legendMax: new Element(), chkFieldContours: new Element(),
  stitchDrawer: new Element(), banner: new Element(),
};
const $ = id => ui[id] || host.children.find(el => el.id === id);
const overlay = () => $('phyCanvasGuideOverlay');
const tabs = () => ui.layerTabs.children;
const mark = index => tabs()[index].children[2]?.textContent;
const state = {rails: [], activeMode: 'drop_mv', activeLayer: null, showHeatmapOverlay: true};
let ws, blocked = false, workspace = 'physics';
const context = vm.createContext({
  $, state,
  DEFAULT_BRIDGE_URL: 'http://127.0.0.1:49620',
  EDS: {
    reading: (v, d = 2) => (
      v == null || v === '' || !Number.isFinite(Number(v)) ? '—' : Number(v).toFixed(d)
    ),
    currents: (vals, sep = ' / ') => (
      vals.map(v => (v == null || v === '' ? '—' : Number(v).toFixed(2))).join(sep) + ' A'
    ),
  },
  Router: {current: () => workspace, register: (_, mod) => {ws = mod;}},
  document: {
    createElement: tag => new Element(tag), createTextNode: text => ({textContent: text}),
    querySelector: () => blocked ? new Element() : null,
  },
  getPcbCanvasEngine: () => ({getPatchHitboxes: () => [], viewport: {width: 90, height: 80}}),
  getCanvasThemeTokens: () => ({}),
  renderPcbViewport: (_, {plot}) => plot ? {hm: plot.hm} : null,
  formatLayerDisplay: (name, label) => label || name, hasEda: () => false,
  handleOpenBuiltinDemo: () => actions.push('demo'),
  handleReadCurrentPcb: () => actions.push('read'),
  showBanner: (msg, level) => calls.push([msg, level]),
  scheduleHeatmapRender() {}, syncRailInputs: () => actions.push('sync'),
  handleAnalyze: opts => actions.push('analyze:' + opts.forceRefresh),
  switchRightTab: tab => actions.push('tab:' + tab),
  escapeHtml: String, severityBadgeHtml: String, normalizeSeverity: String, fmtNum: String,
});
for (const file of ['physics_heatmap.js', 'physics_inspector.js', 'ws_physics.js']) {
  vm.runInContext(fs.readFileSync(path.join(process.argv[2], file), 'utf8'), context);
}
for (const fn of ['buildPcbHighlightsFromState', 'drawRefinementBoxesOverlay',
                  'drawLinePatchGeometryOverlay', 'drawLayoutFindingOverlay']) {
  context[fn] = () => {};
}
function enablePaint() {
  canvas.clientWidth = 90;
  canvas.clientHeight = 80;
  canvas.getContext = () => ({fillText: () => actions.push('caption')});
}
function toolbarGuide() {
  const slot = new Element();
  ws.renderSecondaryActions(slot);
  return slot.children.find(el => el.id === 'btnPhysicsGuide');
}
"""


def _run(case: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for iframe behavior tests")
    proc = subprocess.run(
        [node, "-", str(JS)],
        input=_HARNESS + case,
        capture_output=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_layers_use_selected_network_and_respect_manual_selection() -> None:
    _run(r"""
select.value = 'VDD';
state.boardToken = 'loaded';
state.analysis = {summary: {net: 'OLD', primary_layer: 'A'}};
state.pcbScene = {layers: ['A','B','C','D'].map(name => ({name}))};
context.getNetLayerProfile = net => {
  assert.equal(net, 'VDD');
  return {primary_layer: 'B', layer_stats: [
    {layer: 'A', pour_area_mm2: 1.25, trace_area_mm2: .25, trace_count: 2},
    {layer: 'B', pour_area_mm2: 5, trace_count: 1},
    {layer: 'C', pad_count: 1, pad_area_mm2: .5},
  ]};
};
context.renderLayerTabs();
assert.equal(state.activeLayer, 'B');
assert.equal(mark(1), '主');
assert.equal(tabs()[1]['aria-pressed'], 'true');
assert.match(tabs()[3]['aria-label'], /无铜/);
assert.equal(tabs()[1].children[2].className, 'layer-role-pill');
assert.equal(mark(0), '●');
assert.match(tabs()[0].title, /1\.50 mm².*2 段/);
assert.equal(mark(2), '●');
assert.equal(tabs()[3].classList.contains('is-net-empty'), true);
ui.stitchField.value = '0';
state.stitchReport = {maps: [{layer:'B',net:'GND',kind:'via'}, {layer:'D',net:'GND',kind:'via'}]};
tabs()[3].click();
assert.equal(ui.stitchField.value, '1');
assert.equal(state.activeLayer, 'D');
assert.equal(state.userPickedLayerNet, 'VDD');
assert.match(overlay().html, /当前网络在此层无铜皮·切回主铜层/);
state.analysis.summary = {net: 'VDD', primary_layer: 'A'};
context.renderLayerTabs();
assert.equal(state.activeLayer, 'D');
assert.equal(mark(0), '主');
overlay().querySelector('button').click();
assert.equal(state.activeLayer, 'A');
assert.equal(ui.stitchField.value, '');
assert.equal(overlay().hidden, true);
assert.equal(state.userPickedLayerNet, null);
assert.equal(host.children.length, 2);
""")


def test_legacy_scene_and_grid_only_fallbacks() -> None:
    _run(r"""
select.value = 'P';
state.boardToken = 'loaded';
state.pcbScene = {
  layers: ['A', 'B', 'C'].map(name => ({name})),
  pours: [{net:'P',layer:'A',ext:[[0,0],[3,0],[3,2],[0,2]],
    holes:[[[.1,.1],[2.9,.1],[2.9,1.9],[.1,1.9]]]}],
  traces: [
    {net:'P',layer:'B',w:1,x1:0,y1:0,x2:1,y2:0},
    {net:'P',layer:'C',w:1,x1:0,y1:0,x2:0,y2:0},
    {net:'OTHER',layer:'C',w:1,x1:0,y1:0,x2:100,y2:0},
  ],
};
context.renderLayerTabs();
assert.equal(mark(1), '主');
assert.match(tabs()[0].title, /0\.96 mm²/);
assert.ok(tabs()[2].classList.contains('is-net-empty'));
state.rails = [{net: 'P', primary_layer: 'A', layer_stats: [{layer:'A', trace_count: 1}]}];
context.renderLayerTabs();
assert.equal(mark(0), '主');
assert.ok(tabs()[1].classList.contains('is-net-empty'));
state.pcbScene = null;
state.rails = [];
state.analysis = {summary:{net:'P'}, heatmaps:[
  {layer:'A', drop_mv:[0,null], dx_mm:.25},
  {layer:'B', drop_mv:[null,null]},
  {layer:'C', active_cells:2, dx_mm:.5},
]};
context.renderLayerTabs();
assert.equal(mark(0), '●');
assert.ok(tabs()[1].classList.contains('is-net-empty'));
assert.equal(mark(2), '主');
state.analysis.summary.net = 'OLD';
context.renderLayerTabs();
assert.ok(tabs().every(t => !t.classList.contains('is-net-empty')));
assert.equal(mark(2), undefined);
""")


def test_scene_and_analysis_only_boards_keep_through_pads_and_empty_layers() -> None:
    _run(r"""
select.value = 'P';
state.boardToken = 'loaded';
state.analysis = {summary:{net:'P'}, layers:['F', 'I', 'B'], heatmaps:[{layer:'F', drop_mv:[0]}]};
state.rails = [{net:'P', primary_layer:'B', layer_stats:[
  {layer:'B', trace_count:1, trace_area_mm2:2}, {layer:'F', trace_count:1, trace_area_mm2:.1}
]}];
context.renderLayerTabs();
assert.equal(tabs().length, 3);
assert.equal(mark(2), '主');
assert.ok(tabs()[1].classList.contains('is-net-empty'));
state.pcbScene = {layers:['F','I','B'], pads:[
  {net:'P',layer:'Through',w:1,h:1}, {net:'P',layer:'Multi-Layer',w:1,h:2},
  {net:'P',layer:'B',w:2,h:2}, {net:'OLD',layer:'I',w:100,h:100},
]};
state.rails = [{net:'P', layer_stats:[]}];
context.renderLayerTabs();
assert.equal(mark(2), '主');
assert.equal(mark(0), '●');
assert.match(tabs()[0].title, /焊盘 2 个/);
assert.match(tabs()[2].title, /焊盘 3 个/);
assert.ok(tabs()[1].classList.contains('is-net-empty'));
state.pcbScene.pads.push({net:'P', layer:'I', drill:1, w:1, h:1,
  copper:[{ext:[[0,0],[4,0],[4,3],[0,3]],holes:[[[0,0],[1,0],[1,1],[0,1]]]}]});
context.renderLayerTabs();
assert.equal(mark(1), '主');
assert.match(tabs()[1].title, /焊盘 1 个/);
assert.match(tabs()[0].title, /焊盘 2 个/);
assert.ok(tabs().every(t => !t.classList.contains('is-net-empty')));
""")


def test_canvas_intro_calls_existing_actions_without_duplicate_mounts() -> None:
    _run(r"""
enablePaint();
context.renderHeatmap();
const sync = overlay().querySelector('#btnPhyGuideSync');
const demo = overlay().querySelector('#btnPhyGuideDemo');
assert.match(overlay().html, /data-engine-ready="false".*计算引擎未连接/);
context.renderHeatmap();
assert.equal(overlay().querySelector('#btnPhyGuideSync'), sync);
assert.equal(host.children.length, 2);
assert.deepEqual(actions, []);
sync.click();
assert.deepEqual(actions, []);
demo.click();
assert.deepEqual(actions, ['demo']);
state.connected = true;
ui.btnPhysicsPrimary = {click: () => actions.push('primary')};
sync.click();
demo.click();
assert.deepEqual(actions, ['demo', 'primary', 'demo']);
state.boardToken = 'loaded';
context.renderLayerTabs();
assert.equal(overlay().hidden, true);
""")


def test_tour_on_first_real_plot_manual_replay_and_fallback_banner() -> None:
    _run(r"""
enablePaint();
state.boardToken = 'loaded';
state.activeLayer = 'Top';
const hm = {layer:'Top', drop_mv:[null, null]};
state.analysis = {summary:{net:'P'}, heatmaps:[hm]};
const tour = [];
context.EDS.SpotlightGuide = {
  maybeAutoStart(id,steps) {tour.push(['auto', id, ...steps.map(x => x.target)]); return true;},
  start(id, steps) {tour.push(['manual', id, steps.length]); return true;},
};
context.renderHeatmap();
hm.drop_mv[0] = 0;
workspace = 'review';
context.renderHeatmap();
workspace = 'physics';
blocked = true;
context.renderHeatmap();
assert.equal(tour.length, 0);
blocked = false;
context.renderHeatmap();
context.renderHeatmap();
state.analysis = {...state.analysis};
context.renderHeatmap();
assert.deepEqual(tour, [['auto','physics_v1','#railQuickBar','#layerTabs','.ws-phy-hero']]);
const guide = toolbarGuide();
assert.equal(guide.textContent, '快速引导');
guide.click();
assert.deepEqual(tour[1], ['manual', 'physics_v1', 3]);
delete context.EDS.SpotlightGuide;
guide.click();
assert.match(calls[0][0], /选电源网络.*主铜层.*双击热点/);
""")


def test_standalone_guide_does_not_replace_a_solver_warning() -> None:
    _run(r"""
enablePaint();
delete context.EDS.SpotlightGuide;
state.boardToken = 'loaded';
state.activeLayer = 'Top';
state.analysis = {summary:{net:'P'}, heatmaps:[{layer:'Top', drop_mv:[0]}]};
ui.banner.className = 'banner show warn';
context.renderHeatmap();
assert.equal(calls.length, 0);
ui.banner.className = 'banner';
state.analysis = {...state.analysis};
context.renderHeatmap();
context.renderHeatmap();
assert.equal(calls.length, 1);
assert.equal(calls[0][1], 'info');
toolbarGuide().click();
assert.equal(calls.length, 2);
""")


def test_rail_rows_and_deep_links_share_selection_without_double_solving() -> None:
    _run(r"""
select.value = 'A';
select.options = [{value:'A'}, {value:'B'}];
state.railScanSort = {key:'rank', dir:'asc'};
state.railScanReport = {rails:[{net:'B', rank:1, health_level:'ok'}]};
const row = new Element('tr');
row.getAttribute = name => name === 'data-rail-net' ? 'B' : null;
const body = new Element();
body.querySelectorAll = key => key === 'tr[data-rail-net]' ? [row] : [];
context.selectPhysicsRail = net => actions.push('select:' + net);
context.renderRailsScanTab(body);
row.click();
const link = {net:'B'};
ws.render(null, {}, link);
ws.render(null, {}, link); // Router.refreshActive must not replay a stale deep link.
ws.render(null, {}, {net:'missing'});
assert.deepEqual(actions, ['tab:overview','select:B','select:B']);
delete context.selectPhysicsRail;
actions.length = 0;
ws.render(null, {}, {net:'B'});
assert.equal(select.value, 'B');
row.click();
assert.deepEqual(actions, ['sync','analyze:false','tab:overview','sync','analyze:false']);
""")


def test_overflowing_tabs_follow_selection_and_preserve_keyboard_focus() -> None:
    _run(r"""
select.value = 'P';
state.boardToken = 'loaded';
state.boardSummary = {layers: Array.from({length: 16}, (_, i) => 'L' + (i + 1))};
state.rails = [{net: 'P', primary_layer:'L16', layer_stats:[{layer:'L16', trace_count:1}]}];
ui.layerTabs.clientWidth = 300;
ui.layerTabs.scrollWidth = 1400;
context.renderLayerTabs();
assert.equal(tabs()[15].scrolled, 'nearest');
assert.equal(context.document.activeElement, undefined);
context.document.activeElement = {closest: () => ui.layerTabs};
tabs()[14].click();
assert.equal(tabs()[14].scrolled, 'nearest');
assert.equal(context.document.activeElement, tabs()[14]);
assert.equal(tabs()[14]['aria-pressed'], 'true');
context.document.activeElement = {closest: () => overlay()};
overlay().querySelector('button').click();
assert.equal(context.document.activeElement, tabs()[15]);
assert.equal(tabs()[15].scrolled, 'nearest');
""")
