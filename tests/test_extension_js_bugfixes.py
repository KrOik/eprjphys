"""Contract & regression tests for EasyEDA extension JS/HTML bugfixes."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_JS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js"
SRC_HTML = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "html"


def _run_node(script: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    proc = subprocess.run(
        [node, "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=20,
    )
    assert proc.returncode == 0, (
        f"Node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    return json.loads(proc.stdout.strip())


def test_defect1_physics_primary_detects_host_pcb_switch() -> None:
    """#btnPhysicsPrimary in host mode detects switched PCB even when boardDirty=false."""
    ws_physics_path = json.dumps(str(SRC_JS / "ws_physics.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');
const registered = {{}};
const calls = [];
let hostDoc = {{
  hasOpenPcb: true, probedPcb: true,
  documentUuid: 'doc_1', projectUuid: 'proj_1', boardName: 'board1',
}};
const sandbox = {{
  console,
  document: {{ querySelector: () => null }},
  $: () => null,
  hasEda: () => true,
  readEdaProjectContext: async () => ({{ ...hostDoc }}),
  sameCanvas: (a, b) => Boolean(
    a?.documentUuid && a.documentUuid === b?.documentUuid &&
    (a.projectUuid || '') === (b.projectUuid || '')
  ),
  handleReadCurrentPcb: async (opts) => {{
    calls.push(['read', opts]);
    sandbox.state.loadedBoardIdentity = {{ ...hostDoc }};
    sandbox.state.loadedDocumentUuid = hostDoc.documentUuid;
    sandbox.state.boardToken = 'tok_' + hostDoc.documentUuid;
    sandbox.state.boardDirty = false;
    return {{ board_token: sandbox.state.boardToken }};
  }},
  handleAnalyze: async (opts) => {{
    calls.push(['analyze', sandbox.state.boardToken, opts]);
  }},
  state: {{
    connected: true,
    txRunning: false,
    analysisRun: null,
    activeBusyTasks: 0,
    boardToken: 'tok_doc_1',
    boardDirty: false,
    loadedBoardIdentity: {{
      documentUuid: 'doc_1', projectUuid: 'proj_1', boardName: 'board1',
    }},
    loadedDocumentUuid: 'doc_1',
    rails: [{{ net: '3V3' }}],
  }},
  Router: {{ register(id, def) {{ registered[id] = def; }}, current: () => 'physics' }},
  EDS: {{}},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({ws_physics_path}, 'utf8'), sandbox);

(async () => {{
  const ctx = {{ board: {{ loaded: true }}, freshness: {{ net: '3V3' }} }};
  // 1. Same unchanged document: should analyze directly without re-exporting
  const act1 = registered.physics.getPrimaryAction(ctx);
  await act1.onClick();

  // 2. Switched host doc without focus event (boardDirty=false): re-read then analyze
  hostDoc = {{
    hasOpenPcb: true, probedPcb: true,
    documentUuid: 'doc_2', projectUuid: 'proj_2', boardName: 'board2',
  }};
  const act2 = registered.physics.getPrimaryAction(ctx);
  await act2.onClick();

  console.log(JSON.stringify({{ calls, finalToken: sandbox.state.boardToken }}));
}})();
"""
    res = _run_node(script)
    assert res["calls"] == [
        ["analyze", "tok_doc_1", {"forceRefresh": False}],
        ["read", {"autoAnalyze": False, "forceRefresh": False}],
        ["analyze", "tok_doc_2", {"forceRefresh": True}],
    ]
    assert res["finalToken"] == "tok_doc_2"


def test_defect2_dc_via_rebuild_required_reaches_degraded_card() -> None:
    """HTTP 200 REBUILD_REQUIRED returns soft payload and renders #dcViaStudyCard."""
    bridge_path = json.dumps(str(SRC_JS / "bridge_client.js"))
    patching_path = json.dumps(str(SRC_JS / "physics_patching.js"))
    tabs_path = json.dumps(str(SRC_JS / "physics_tabs.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const banners = [];
let mockResp = null;
const els = {{
  railSelect: {{ value: 'VBAT' }},
  inputVoltage: {{ value: '3.7' }},
  inputCurrent: {{ value: '1.0' }},
  dxSelect: {{ value: '0.5' }},
  rightBody: {{ innerHTML: '', querySelector: () => null, querySelectorAll: () => [] }},
  rightTabs: {{ querySelectorAll: () => [] }},
  railsTabHeader: {{ style: {{}} }},
  banner: {{ className: '' }},
  bannerBody: {{ innerHTML: '' }},
  bannerActions: {{ innerHTML: '', appendChild() {{}} }},
}};
const sandbox = {{
  console,
  URL,
  AbortController,
  TextEncoder,
  setTimeout,
  clearTimeout,
  $: (id) => els[id] || null,
  document: {{
    readyState: 'complete',
    addEventListener() {{}},
    querySelectorAll: () => [],
    createElement: () => ({{ style: {{}}, addEventListener() {{}}, appendChild() {{}} }}),
  }},
  window: {{
    localStorage: {{ getItem: () => null, setItem() {{}}, removeItem() {{}} }},
    fetch: async () => ({{
      ok: true,
      status: 200,
      text: async () => JSON.stringify(mockResp),
    }}),
  }},
  hasEda: () => false,
  canLocateBoardInEda: () => false,
  parseEngineEndpointUrl: (u) => u,
  isLoopbackEndpointUrl: () => true,
  classifyEngineEndpoint: (u) => ({{
    origin: u, isLoopback: true, isHttps: false, isRemotePlainHttp: false,
  }}),
  daemonLogHint: () => '',
  engineSetupCommands: () => ({{ start: 'eprjphys daemon start' }}),
  EDA_PERMISSION_HINT: '',
  DEFAULT_BRIDGE_URL: 'http://127.0.0.1:49620',
  BRIDGE_URL_STORAGE_KEY: 'b',
  BRIDGE_URL_REMEMBER_REMOTE_KEY: 'r',
  CLIENT_ID: 'cid',
  BUILD_STAMP: 'dev',
  MIL_PER_MM: 39.37007874,
  GLOSSARY: {{ preview: 'preview' }},
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  fmtNum: (v, d) => Number(v).toFixed(d ?? 2),
  translatePatchKind: (k) => k,
  formatLayerDisplay: (l) => l,
  isPatchPreviewable: () => true,
  isPatchSelectable: () => true,
  isLinePatch: () => false,
  isWidenPatch: () => false,
  getActiveBoundaryOverrides: () => ({{}}),
  getPhysicsAdvSolverOptions: () => ({{ ambient_temp_c: 25 }}),
  updatePatchSelectionToolbarInPlace() {{}},
  updateOverviewTabBadge() {{}},
  updateRailsTabBadge() {{}},
  updateImpedanceTabBadge() {{}},
  pendingAnalysisTab: () => null,
  scheduleHeatmapRender() {{}},
  PerformanceGuard: {{
    confirmBeforeSolve: async () => ({{ allowed: true, performanceMode: false }}),
    beginPerfTask: () => () => {{}},
    applyPayload: (p) => p,
    mergeRequestOptions: (o) => Object.assign({{}}, o || {{}}),
    assessLargeProject: () => ({{ isLarge: false }}),
    prefersPerformance: () => false,
  }},
  EDS: {{
    EmptyState: (o) => '<div>' + (o.description || '') + '</div>',
    MetricAtom: () => '<div></div>',
    VerdictBadge: () => '<span></span>',
    currents: () => '1A',
    inductance: () => '1nH',
  }},
  state: {{
    connected: true,
    bridgeGeneration: 0,
    txRunning: false,
    dcViaStudyRunning: false,
    activeBusyTasks: 0,
    boardToken: 'tok_demo',
    activeRightTab: 'patches',
    selectedPatchIds: new Set(['p_via_1']),
    appliedPatchIds: new Set(),
    analysis: {{
      summary: {{ net: 'VBAT', max_drop_mv: 45 }},
      patches: [{{
        patch_id: 'p_via_1', kind: 'add_via', net: 'VBAT',
        x_mm: 10, y_mm: 10, native_supported: true,
      }}],
    }},
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({bridge_path}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({patching_path}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({tabs_path}, 'utf8'), sandbox);
sandbox.showBanner = (msg, level) => banners.push({{ msg, level }});

(async () => {{
  // 1. REBUILD_REQUIRED reaches dcViaStudyResult, warn banner, and #dcViaStudyCard
  mockResp = {{
    ok: false,
    mode: 'dc_via_study',
    rebuild_required: true,
    error_code: 'REBUILD_REQUIRED',
    error: 'Via needs new copper or a pad outside the existing mesh.',
    board_token: 'tok_demo',
    net: 'VBAT',
  }};
  await sandbox.handleDcViaStudyPreview();
  const hasCard = els.rightBody.innerHTML.includes('id="dcViaStudyCard"');
  const rebuildBanner = banners.at(-1);

  // 2. Non-REBUILD_REQUIRED error still throws through sendBridgeRequest
  mockResp = {{ ok: false, error_code: 'INTERNAL_FAILURE', error: 'Boom' }};
  let threwOther = false;
  try {{
    await sandbox.bridgeRequest(
      '/api/v1/study/dc-via/preview', 'POST', {{}},
      {{ allowSoftErrorCodes: ['REBUILD_REQUIRED'] }}
    );
  }} catch (e) {{
    threwOther = e.error_code === 'INTERNAL_FAILURE';
  }}

  const ds = sandbox.state.dcViaStudyResult;
  console.log(JSON.stringify({{
    hasCard,
    cardStored: Boolean(ds && ds.rebuild_required),
    rebuildBanner,
    threwOther,
  }}));
}})();
"""
    res = _run_node(script)
    assert res["hasCard"] is True
    assert res["cardStored"] is True
    assert res["rebuildBanner"]["level"] == "warn"
    assert "先试算" in res["rebuildBanner"]["msg"]
    assert res["threwOther"] is True


def test_defect3_all_four_workbenches_hide_banner_on_open_and_close() -> None:
    """All 4 standalone workbenches invoke hideBanner() in both open() and close()."""
    for fname in (
        "gnd_workbench.js",
        "topology_workbench.js",
        "silkscreen_workbench.js",
        "filter_workbench.js",
    ):
        text = (SRC_JS / fname).read_text(encoding="utf-8")
        open_m = re.search(r"function open\([^)]*\)\s*\{(.{0,500})", text, re.S)
        close_m = re.search(r"function close\([^)]*\)\s*\{(.{0,300})", text, re.S)
        assert open_m and "hideBanner()" in open_m.group(1), (
            f"{fname} open() missing hideBanner()"
        )
        assert close_m and "hideBanner()" in close_m.group(1), (
            f"{fname} close() missing hideBanner()"
        )


def test_defect4_and_6b_topology_rapid_clicks_and_export_disabled_reason() -> None:
    """Rapid clicks on #btnTopoExtract fire 1 POST; #btnTopoExport has disabled reason."""
    html = (SRC_HTML / "topology_workbench.html").read_text(encoding="utf-8")
    m = re.search(r'<button[^>]*id="btnTopoExport"[^>]*>', html)
    assert m is not None
    assert 'title="' in m.group(0)
    assert 'aria-label="' in m.group(0)

    topo_path = json.dumps(str(SRC_JS / "topology_workbench.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

function mkEl(id) {{
  const attrs = {{}};
  const listeners = {{}};
  return {{
    id, value: '', textContent: '', innerHTML: '',
    hidden: false, disabled: false, checked: true,
    title: '', className: '', scrollTop: 0, dataset: {{}},
    classList: {{ toggle() {{}}, add() {{}}, remove() {{}}, contains: () => false }},
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    getAttribute(k) {{ return attrs[k] ?? null; }},
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener(ev, fn) {{ (listeners[ev] ||= []).push(fn); }},
    click() {{
      if (!this.disabled) {{
        (listeners.click || []).forEach((fn) => fn({{ currentTarget: this }}));
      }}
    }},
  }};
}}

const els = new Map();
const $ = (id) => {{ if (!els.has(id)) els.set(id, mkEl(id)); return els.get(id); }};
let postCount = 0;
let resolvePost = null;

const sandbox = {{
  console, setTimeout, clearTimeout, $,
  matchMedia: () => ({{ matches: false, addEventListener() {{}} }}),
  document: {{
    addEventListener() {{}},
    querySelector: () => mkEl('body'),
    createElement: () => mkEl('div'),
  }},
  escapeHtml: (s) => String(s ?? ''),
  canLocateBoardInEda: () => false,
  getActiveDesignRules: () => ({{ topologyStyle: {{}} }}),
  TopologyGraph: () => ({{
    setTopology() {{}}, setRoles() {{}}, expanded: new Set(), cancel() {{}},
    layout() {{}}, highlight() {{}}, fit() {{}}, requestDraw() {{}}, resize() {{}},
  }}),
  TopologyFilters: () => ({{
    load() {{}}, reset() {{}}, clear() {{}}, active: () => false, filtered: () => false,
    accept: () => true, stage: () => true, highlight: () => [], markedRails: () => [],
    filters: {{ power: new Set(), data: new Set() }}, visible: new Set(['all']),
  }}),
  TopologyStyles: {{ preview() {{}}, types: {{}}, domains: {{}} }},
  topologyRoles: () => ({{}}),
  EpTelemetry: {{ track() {{}}, recordCanvasInteraction() {{}}, trackWorkspaceSwitch() {{}} }},
  Bus: {{ on() {{}} }},
  Router: {{ current: () => 'physics' }},
  GndWorkbench: {{ isOpen: () => false, close() {{}} }},
  PerformanceGuard: {{
    confirmBeforeSolve: () => Promise.resolve({{ allowed: true, performanceMode: false }}),
    beginPerfTask: () => () => {{}},
    applyPayload: (p) => p,
    mergeRequestOptions: (o) => o,
  }},
  bridgeRequest: () => {{
    postCount += 1;
    return new Promise((resolve) => {{
      resolvePost = () => resolve({{
        ok: true, project_name: 'demo', source_kind: 'pcb_pad_fallback',
        nodes: [{{
          refdes: 'U1', category_zh: 'MCU',
          input_ports: [], output_ports: [], bidir_ports: [],
          power_ports: [], local_decoupling_refs: [],
        }}],
        edges: [], power_tree: [], clock_tree: [], data_paths: [],
        net_directory: {{}}, parse_warnings: [],
        summary: {{ core_nodes: 1, power_rails: 0, data_paths: 0 }},
      }});
    }});
  }},
  state: {{ boardToken: 'tok1', boardReadVersion: 1, intentData: null }},
}};
vm.createContext(sandbox);
vm.runInContext(
  fs.readFileSync({topo_path}, 'utf8') + '; globalThis.__Topo = TopologyWorkbench;',
  sandbox
);
sandbox.__Topo.bind();

(async () => {{
  const exportBefore = {{
    disabled: $('btnTopoExport').disabled,
    title: $('btnTopoExport').title,
    ariaLabel: $('btnTopoExport').getAttribute('aria-label'),
  }};
  for (let i = 0; i < 10; i++) $('btnTopoExtract').click();
  await new Promise((r) => setTimeout(r, 20));
  const disabledWhileInFlight = $('btnTopoExtract').disabled;
  const countInFlight = postCount;
  if (resolvePost) resolvePost();
  await new Promise((r) => setTimeout(r, 20));
  const exportAfter = {{
    disabled: $('btnTopoExport').disabled,
    title: $('btnTopoExport').title,
    ariaLabel: $('btnTopoExport').getAttribute('aria-label'),
  }};
  console.log(JSON.stringify({{
    countInFlight,
    disabledWhileInFlight,
    reEnabledAfter: !$('btnTopoExtract').disabled,
    exportBefore,
    exportAfter,
  }}));
}})();
"""
    res = _run_node(script)
    assert res["countInFlight"] == 1
    assert res["disabledWhileInFlight"] is True
    assert res["reEnabledAfter"] is True
    assert res["exportBefore"]["disabled"] is True
    assert "解析板级拓扑" in res["exportBefore"]["title"]
    assert res["exportBefore"]["ariaLabel"]
    assert res["exportAfter"]["disabled"] is False
    assert "导出拓扑报告" in res["exportAfter"]["title"]


def test_defect5_rules_modal_tab_focus_trap_and_restore() -> None:
    """#rulesModalBackdrop traps Tab/Shift+Tab inside dialog and restores focus on close."""
    html = (SRC_HTML / "rules_modal.html").read_text(encoding="utf-8")
    assert 'class="jlc-rules-dialog" tabindex="-1"' in html

    topo_styles_path = json.dumps(str(SRC_JS / "topology_styles.js"))
    manifest_path = json.dumps(str(SRC_JS / "manifest_rules_editor.js"))
    rules_path = json.dumps(str(SRC_JS / "rules_config.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const docListeners = [];
let activeEl = null;
function makeBtn(id) {{
  const el = new EventTarget();
  el.id = id;
  el.hidden = false;
  el.isConnected = true;
  el.classList = {{ contains: () => false, toggle() {{}}, add() {{}}, remove() {{}} }};
  el.getClientRects = () => [{{ width: 40, height: 20 }}];
  el.focus = () => {{ activeEl = el; }};
  return el;
}}

const triggerBtn = makeBtn('btnRailRules');
const firstBtn = makeBtn('btnRulesMaximize');
const midBtn = makeBtn('btnRulesApply');
const lastBtn = makeBtn('btnRulesCancel');
activeEl = triggerBtn;

const focusables = [firstBtn, midBtn, lastBtn];
const dialog = {{
  querySelector: () => null,
  querySelectorAll: () => focusables,
  classList: {{ toggle: () => false }},
  focus: () => {{ activeEl = dialog; }},
}};
const bd = new EventTarget();
const bdClasses = new Set();
bd.classList = {{
  add: (c) => bdClasses.add(c),
  remove: (c) => bdClasses.delete(c),
  contains: (c) => bdClasses.has(c),
  toggle: (c, v) => (v ? bdClasses.add(c) : bdClasses.delete(c)),
}};
bd.querySelector = (sel) => (sel === '.jlc-rules-dialog' ? dialog : null);
bd.contains = (el) => el === dialog || focusables.includes(el);

const elements = {{
  rulesModalBackdrop: bd, btnRailRules: triggerBtn,
  btnRulesMaximize: firstBtn, btnRulesCancel: lastBtn,
}};
const sandbox = {{
  console,
  EventTarget,
  Event,
  Bus: {{ emit() {{}}, on() {{}} }},
  $: (id) => elements[id] || null,
  window: {{
    getComputedStyle: () => ({{ display: 'inline-block', visibility: 'visible' }}),
  }},
  document: {{
    get activeElement() {{ return activeEl; }},
    addEventListener(type, fn, cap) {{ docListeners.push({{ type, fn, cap }}); }},
  }},
}};
vm.createContext(sandbox);
vm.runInContext(
  fs.readFileSync({topo_styles_path}, 'utf8') + '\\n' +
  fs.readFileSync({manifest_path}, 'utf8') + '\\n' +
  fs.readFileSync({rules_path}, 'utf8'),
  sandbox
);
sandbox.renderRulesTree = () => {{}};
sandbox.renderRulesEditor = () => {{}};
sandbox.bindDesignRulesModal();
sandbox.openDesignRulesModal();

const afterOpen = activeEl.id;
function pressKey(key, shiftKey = false) {{
  let prevented = false;
  const ev = {{
    key, shiftKey,
    preventDefault() {{ prevented = true; }},
    stopPropagation() {{}},
  }};
  for (const l of docListeners) if (l.type === 'keydown') l.fn(ev);
  return prevented;
}}

const wrapBack = pressKey('Tab', true);
const afterShiftTab = activeEl.id;

const wrapFwd = pressKey('Tab', false);
const afterWrapFwd = activeEl.id;

activeEl = triggerBtn;
const pulledBack = pressKey('Tab', false);
const afterPull = activeEl.id;

sandbox.closeDesignRulesModal();
const afterClose = activeEl.id;

console.log(JSON.stringify({{
  afterOpen, wrapBack, afterShiftTab, wrapFwd,
  afterWrapFwd, pulledBack, afterPull, afterClose,
}}));
"""
    res = _run_node(script)
    assert res == {
        "afterOpen": "btnRulesMaximize",
        "wrapBack": True,
        "afterShiftTab": "btnRulesCancel",
        "wrapFwd": True,
        "afterWrapFwd": "btnRulesMaximize",
        "pulledBack": True,
        "afterPull": "btnRulesMaximize",
        "afterClose": "btnRailRules",
    }


def test_defect6a_versions_no_duplicate_buttons_and_head_tooltip() -> None:
    """ws_versions has no duplicate button labels and explains HEAD via title tooltips."""
    ws_versions_path = json.dumps(str(SRC_JS / "ws_versions.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');
const registered = {{}};
const sandbox = {{
  console, setTimeout, clearTimeout,
  document: {{
    createElement: () => ({{ textContent: '', addEventListener() {{}} }}),
  }},
  state: {{
    vcs: {{
      initialized: true,
      branch: 'main',
      headCommit: {{ commit_id: 'abc123456789', branch: 'main', message: 'init' }},
      commits: [{{
        commit_id: 'abc123456789', branch: 'main', message: 'init',
        parent_ids: [], timestamp_utc: '2026-12-20T10:00:00Z',
      }}],
      branches: [{{ name: 'main', commit_id: 'abc123456789', is_current: true }}],
      tags: [],
      ledger: [],
    }},
  }},
  CHECK_TARGET_LABELS: {{}},
  checkTargetLabel: (t) => String(t || ''),
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  vcsFormatShortTime: (t) => String(t || ''),
  vcsGetActiveLockState: () => ({{ status: 'unlocked', lock: null, remainingSec: 0 }}),
  AppStore: {{ selection: null, select(s) {{ this.selection = s; }} }},
  Bus: {{ on() {{}} }},
  EDS: {{
    formatOwnerShort: (s) => String(s || ''),
    formatDuration: (s) => String(s) + 's',
    VerdictBadge: (l) => '<span>' + l + '</span>',
    RoleBadge: (r) => '<span>' + r + '</span>',
    InspectorSection: (t, b) => '<section>' + b + '</section>',
    TechDetails: () => '',
    EmptyState: (o) => '<div>' + o.title + '</div>',
  }},
  Router: {{
    register(id, mod) {{ registered[id] = mod; }},
    current: () => 'versions',
    refreshActive() {{}},
    renderInspector() {{}},
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({ws_versions_path}, 'utf8'), sandbox);

const ctx = {{
  project: {{ connected: true, initialized: true, name: 'demo' }},
  board: {{ displayName: 'demo.epro2', loaded: true }},
  revision: {{ branch: 'main', sha: 'abc123456789', dirty: false }},
  lock: {{ status: 'unlocked', owner: '', remainingSec: 0 }},
}};
const secBtns = [];
registered.versions.renderSecondaryActions(
  {{ appendChild: (b) => secBtns.push(b.textContent) }}, ctx
);
const prim = registered.versions.getPrimaryAction(ctx);
const panel = {{ innerHTML: '', querySelector: () => null, querySelectorAll: () => [] }};
registered.versions.render(panel, ctx);
const insHtml = registered.versions.renderInspector(sandbox.AppStore.selection, ctx);
console.log(JSON.stringify({{
  primaryLabel: prim.label,
  secBtns,
  panelHtml: panel.innerHTML,
  insHtml,
}}));
"""
    res = _run_node(script)
    panel_btns = re.findall(r"<button[^>]*>(.*?)</button>", res["panelHtml"], re.S)
    ins_btns = re.findall(r"<button[^>]*>(.*?)</button>", res["insHtml"], re.S)
    all_labels = [res["primaryLabel"], *res["secBtns"], *panel_btns, *ins_btns]
    all_labels = [re.sub(r"<[^>]+>", "", lbl).strip() for lbl in all_labels]
    dups = {lbl for lbl in all_labels if all_labels.count(lbl) > 1}
    assert not dups, f"Duplicate visible button labels in ws_versions: {dups}"

    combined = res["panelHtml"] + res["insHtml"]
    head_pills = re.findall(r'<span class="wsv-pill pill-head"([^>]*)>HEAD</span>', combined)
    assert len(head_pills) == 2
    for attrs in head_pills:
        m = re.search(r'title="([^"]+)"', attrs)
        assert m and "HEAD" in m.group(1) and len(m.group(1)) > 6


def test_defect7_spotlight_dismisses_on_stitch_drawer_open() -> None:
    """Opening #stitchDrawer yields active SpotlightGuide without persisting completion."""
    comp_path = json.dumps(str(SRC_JS / "components.js"))
    spot_path = json.dumps(str(SRC_JS / "spotlight_guide.js"))
    patching_path = json.dumps(str(SRC_JS / "physics_patching.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');
const storage = new Map();
const classes = new Set();
const stitchDrawer = {{
  classList: {{
    toggle: (c, v) => (v ? classes.add(c) : classes.delete(c)),
    contains: (c) => classes.has(c),
  }},
}};
const target = {{
  isConnected: true,
  getBoundingClientRect: () => ({{
    left: 20, top: 20, width: 200, height: 32, right: 220, bottom: 52,
  }}),
}};
function mkNode() {{
  return {{
    children: [], style: {{}}, attrs: {{}}, className: '',
    appendChild(n) {{ n.parent = this; this.children.push(n); }},
    setAttribute(k, v) {{ this.attrs[k] = v; }},
    addEventListener() {{}},
    remove() {{
      if (this.parent) {{
        this.parent.children = this.parent.children.filter((c) => c !== this);
      }}
    }},
    contains(n) {{ return this === n || this.children.some((c) => c.contains(n)); }},
    getBoundingClientRect: () => ({{
      left: 20, top: 60, width: 240, height: 100, right: 260, bottom: 160,
    }}),
  }};
}}
const body = mkNode();
const sandbox = {{
  console,
  $: (id) => id === 'stitchDrawer' ? stitchDrawer : {{ setAttribute() {{}} }},
  EpTelemetry: {{ track() {{}} }},
  scheduleHeatmapRender() {{}},
  document: {{
    body,
    createElement: () => mkNode(),
    addEventListener() {{}},
    removeEventListener() {{}},
    querySelector: (sel) => {{
      if (sel === '#railQuickBar') return target;
      if (sel === '#stitchDrawer.show') return classes.has('show') ? stitchDrawer : null;
      return null;
    }},
  }},
  window: {{
    innerWidth: 1280,
    innerHeight: 800,
    localStorage: {{
      getItem: (k) => storage.get(k) ?? null,
      setItem: (k, v) => storage.set(k, v),
      removeItem: (k) => storage.delete(k),
    }},
    addEventListener() {{}},
    removeEventListener() {{}},
    requestAnimationFrame: () => 1,
    cancelAnimationFrame() {{}},
  }},
}};
vm.createContext(sandbox);
vm.runInContext(
  fs.readFileSync({comp_path}, 'utf8') + '\\n' +
  fs.readFileSync({spot_path}, 'utf8') + '\\n' +
  fs.readFileSync({patching_path}, 'utf8') + '\\nglobalThis.__EDS = EDS;',
  sandbox
);

const steps = [{{ target: '#railQuickBar', title: 't', body: 'b' }}];
const guide = sandbox.__EDS.SpotlightGuide;
const started = guide.maybeAutoStart('physics_v1', steps);
const activeBefore = guide.isActive();
sandbox.toggleStitchDrawer(true);
const activeAfter = guide.isActive();
const blockedWhileOpen = guide.maybeAutoStart('physics_v1', steps);
sandbox.toggleStitchDrawer(false);
const canAutoStartAgain = guide.maybeAutoStart('physics_v1', steps);

console.log(JSON.stringify({{
  started, activeBefore, activeAfter, blockedWhileOpen, canAutoStartAgain,
  persisted: storage.has('eprjphys_spotlight_physics_v1'),
}}));
"""
    res = _run_node(script)
    assert res == {
        "started": True,
        "activeBefore": True,
        "activeAfter": False,
        "blockedWhileOpen": False,
        "canAutoStartAgain": True,
        "persisted": False,
    }


def test_defect8_signoff_more_menu_resets_aria_expanded() -> None:
    """#btnSoMoreMenu resets aria-expanded='false' on item click, outside click, Escape."""
    ws_signoff_path = json.dumps(str(SRC_JS / "ws_signoff.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');
const registered = {{}};
const docListeners = [];

function mkNode(id) {{
  const attrs = {{}};
  const cls = new Set();
  const listeners = {{}};
  return {{
    id, attrs,
    classList: {{
      add: (c) => cls.add(c),
      remove: (c) => cls.delete(c),
      toggle: (c, v) => (v ? cls.add(c) : cls.delete(c)),
      contains: (c) => cls.has(c),
    }},
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    getAttribute(k) {{ return attrs[k] ?? null; }},
    addEventListener(ev, fn) {{ (listeners[ev] ||= []).push(fn); }},
    click() {{
      (listeners.click || []).forEach((fn) => fn({{ stopPropagation() {{}}, target: this }}));
    }},
  }};
}}

const btnMenu = mkNode('btnSoMoreMenu');
btnMenu.setAttribute('aria-expanded', 'false');
const pop = mkNode('soMoreMenuPop');
const btnSarif = mkNode('btnSoDlSarif');
const wrap = {{
  contains: (t) => t === btnMenu || t === pop || t === btnSarif,
  querySelector: (sel) => ({{ '.so-menu-pop': pop, '#btnSoMoreMenu': btnMenu }})[sel] || null,
}};
const slotMap = {{
  '#btnSoMoreMenu': btnMenu, '#soMoreMenuPop': pop, '#btnSoDlSarif': btnSarif,
}};
const slot = {{ innerHTML: '', querySelector: (sel) => slotMap[sel] || null }};

const sandbox = {{
  console, setTimeout, clearTimeout,
  document: {{
    addEventListener(type, fn) {{ docListeners.push({{ type, fn }}); }},
    querySelector: (sel) => (sel === '.so-menu-wrap' ? wrap : null),
  }},
  window: {{}},
  state: {{
    filename: 'demo.epro2',
    boardToken: 'tok1',
    vcs: {{
      ciTarget: 'pr-fast',
      ciBusy: false,
      ciReport: {{ status: 'pass', stages: [], findings: [], waived_findings: [] }},
      ciEmitters: {{ sarif_json: '{{}}', junit_xml: '<t/>', pr_comment_md: '# ok' }},
    }},
  }},
  CHECK_TARGET_LABELS: {{ 'pr-fast': '快速检查' }},
  selectedCheckStages: () => [],
  checkTargetLabel: () => '快速检查',
  escapeHtml: (s) => String(s ?? ''),
  edsNum: (v) => (v != null && Number.isFinite(Number(v)) ? Number(v) : null),
  downloadTextBlob() {{}},
  confirmSignoffExport: async () => true,
  showBanner() {{}},
  AppStore: {{ selection: null, getRuleSpec: () => null }},
  Bus: {{ on() {{}} }},
  EDS: {{}},
  Router: {{
    register(id, mod) {{ registered[id] = mod; }},
    current: () => 'signoff',
    refreshActive() {{}},
    updateToolbar() {{}},
    updateBadges() {{}},
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({ws_signoff_path}, 'utf8'), sandbox);

registered.signoff.renderSecondaryActions(slot, {{ board: {{ displayName: 'demo' }} }});
btnMenu.click();
const openState = [pop.classList.contains('open'), btnMenu.getAttribute('aria-expanded')];
btnSarif.click();
const afterItem = [pop.classList.contains('open'), btnMenu.getAttribute('aria-expanded')];

btnMenu.click();
for (const l of docListeners) if (l.type === 'click') l.fn({{ target: {{}} }});
const afterOutside = [pop.classList.contains('open'), btnMenu.getAttribute('aria-expanded')];

btnMenu.click();
for (const l of docListeners) if (l.type === 'keydown') l.fn({{ key: 'Escape' }});
const afterEsc = [pop.classList.contains('open'), btnMenu.getAttribute('aria-expanded')];

console.log(JSON.stringify({{ openState, afterItem, afterOutside, afterEsc }}));
"""
    res = _run_node(script)
    assert res["openState"] == [True, "true"]
    assert res["afterItem"] == [False, "false"]
    assert res["afterOutside"] == [False, "false"]
    assert res["afterEsc"] == [False, "false"]


def test_defect9_intent_presets_js_passes_ui_spec() -> None:
    """intent_presets.js has zero check_ui_spec violations and preserves metadata."""
    import sys

    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import check_ui_spec as ui_spec

    expected = ui_spec._load_tokens_css(REPO_ROOT)
    rel = "jlc-extension/iframe/src/js/intent_presets.js"
    text = (REPO_ROOT / rel).read_text(encoding="utf-8")
    violations = ui_spec.lint_ui_text(rel, text, "js", expected)
    assert violations == [], f"Unexpected UI-spec violations: {violations}"
    assert "5V CMOS & 5V Logic Standard" in text
