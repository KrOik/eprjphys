"""Contract & regression tests for EasyEDA extension JS/HTML bugfixes."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_CSS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "css"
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


@pytest.mark.node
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


@pytest.mark.node
def test_defect2_dc_via_rebuild_required_reaches_degraded_card() -> None:
    """HTTP 200 REBUILD_REQUIRED returns soft payload and renders #dcViaStudyCard."""
    protocol_path = json.dumps(str(SRC_JS / "bridge_protocol.js"))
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
vm.runInContext(fs.readFileSync({protocol_path}, 'utf8'), sandbox);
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
    """All 4 standalone workbenches delegate open()/close() through Router.navigate(), which hides banners."""
    router_text = (SRC_JS / "router.js").read_text(encoding="utf-8")
    nav_m = re.search(r"function navigate\([^)]*\)\s*\{(.{0,600})", router_text, re.S)
    assert nav_m and "hideBanner()" in nav_m.group(1), "router.js navigate() missing hideBanner()"
    for fname, view_id in (
        ("gnd_workbench.js", "gnd_return"),
        ("topology_workbench.js", "topology"),
        ("silkscreen_workbench.js", "silkscreen"),
        ("filter_workbench.js", "filter"),
    ):
        text = (SRC_JS / fname).read_text(encoding="utf-8")
        open_m = re.search(r"function open\([^)]*\)\s*\{(.{0,500})", text, re.S)
        close_m = re.search(r"function close\([^)]*\)\s*\{(.{0,350})", text, re.S)
        assert open_m and f"Router.navigate('{view_id}'" in open_m.group(1), (
            f"{fname} open() must route through Router.navigate('{view_id}')"
        )
        assert close_m and "Router.navigate(Router.lastWorkspace()" in close_m.group(1), (
            f"{fname} close() must route back through Router.navigate(Router.lastWorkspace())"
        )


@pytest.mark.node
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
    removeAttribute(k) {{ delete attrs[k]; }},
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
  EDS: {{
    EmptyState: () => '',
    BoardLoadActions: () => '',
    bindBoardLoadActions() {{}},
    syncBoardLoadActions() {{}},
  }},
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


@pytest.mark.node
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


@pytest.mark.node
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


@pytest.mark.node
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


@pytest.mark.node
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
    removeAttribute(k) {{ delete attrs[k]; }},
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


@pytest.mark.node
def test_task_module_concurrent_deadlines_and_rollback_execution_guard() -> None:
    """Overlapping guarded deadlines stay isolated; compensating rollback honors executionGuard."""
    task_path = json.dumps(str(REPO_ROOT / "jlc-extension" / "task_module.js"))
    script = f"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

let activeDoc = 'doc-A';
let viaDeletes = 0;
let viaCreates = 0;
let drcCalls = 0;

const sandbox = {{
  console, Math, Number, String, Boolean, Array, Object, Map, Set, Date, Promise, Error, TypeError,
  setTimeout, clearTimeout, JSON,
  eda: {{
    pcb_Drc: {{
      checkDetailed: async () => {{
        drcCalls += 1;
        return drcCalls === 1
          ? {{ count: 0, items: [] }}
          : {{ count: 1, items: [{{ type: 'clearance', x: 100, y: 100 }}] }};
      }},
    }},
    pcb_Document: {{
      beginCommandGroup: async () => ({{ groupId: 'g1' }}),
      rollbackCommandGroup: async () => {{
        activeDoc = 'doc-B';
        return false;
      }},
      commitCommandGroup: async () => true,
    }},
    pcb_PrimitiveVia: {{
      create: async () => {{ viaCreates += 1; return {{ primitiveId: 'v1' }}; }},
      delete: async () => {{ viaDeletes += 1; return true; }},
    }},
    pcb_PrimitivePour: {{ rebuildAllCopperRegions: async () => true }},
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({task_path}, 'utf8'), sandbox);
const mod = sandbox.eprjphysTaskModule;

(async () => {{
  mod.setExecutionGuard(async () => activeDoc === 'doc-A');
  const patchRes = await mod.handlers['/bridge/eprjphys/apply-patches']({{
    patches: [{{ kind: 'add_stitching_via', net: 'GND', x_mil: 100, y_mil: 100,
      hole_mil: 12, diameter_mil: 24 }}],
  }});
  assert.equal(patchRes.ok, false);
  assert.equal(patchRes.rolledBack, false);
  assert.equal(viaCreates, 1);
  assert.equal(viaDeletes, 0, 'Compensating rollback must not delete on switched PCB doc');

  // Verify overlapping guarded reads clean up activeTasks/deadlines when finishing out-of-order.
  activeDoc = 'doc-A';
  let relFirst, relSecond;
  let hostCalls = 0;
  sandbox.eda.dmt_SelectControl = {{
    getCurrentDocumentInfo: () => {{
      hostCalls += 1;
      if (hostCalls === 1) return new Promise((r) => {{ relFirst = () => r({{ uuid: 'u1' }}); }});
      return new Promise((r) => {{ relSecond = () => r({{ uuid: 'u2' }}); }});
    }},
  }};
  const p1 = mod.handlers['/bridge/eprjphys/context']();
  const p2 = mod.handlers['/bridge/eprjphys/context']();
  assert.equal(mod.isIdle(), false);
  relSecond();
  const r2 = await p2;
  assert.equal(r2.documentUuid, 'u2');
  assert.equal(mod.isIdle(), false, 'First call is still active');
  relFirst();
  const r1 = await p1;
  assert.equal(r1.documentUuid, 'u1');
  assert.equal(mod.isIdle(), true);
  console.log(JSON.stringify({{ ok: true, viaDeletes }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
    res = _run_node(script)
    assert res["ok"] is True
    assert res["viaDeletes"] == 0


@pytest.mark.node
def test_gnd_preview_overlapping_calls_drain_without_deadlock() -> None:
    """Overlapping runReturnStudyPreview calls must coalesce via previewPending without deadlock."""
    ports_path = json.dumps(str(SRC_JS / "gnd_workbench_ports.js"))
    curves_path = json.dumps(str(SRC_JS / "gnd_workbench_curves.js"))
    gnd_path = json.dumps(str(SRC_JS / "gnd_workbench.js"))
    script = f"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

let previewCalls = 0;
let releaseFirst = null;
const elems = new Map();
const mkEl = (id) => ({{
  id, value: '', checked: true, disabled: false, hidden: false, textContent: '', innerHTML: '',
  dataset: {{}}, style: {{}},
  classList: {{ toggle() {{}}, add() {{}}, remove() {{}}, contains: () => false }},
  addEventListener() {{}}, setAttribute() {{}}, querySelectorAll: () => [],
  querySelector: () => null,
}});
const getEl = (id) => {{ if (!elems.has(id)) elems.set(id, mkEl(id)); return elems.get(id); }};
let capturedPreviewFn = null;
const sandbox = {{
  console, Math, Number, String, Boolean, Array, Object, Map, Set, Promise, Date, AbortController,
  setTimeout, clearTimeout, requestAnimationFrame: (fn) => {{ fn(); return 1; }},
  cancelAnimationFrame() {{}},
  $: getEl,
  document: {{ hidden: true, querySelector: () => null, querySelectorAll: () => [] }},
  window: {{}},
  state: {{ boardToken: 'tok-1', autoAnalyzeOnLoad: false }},
  Bus: {{ on() {{}}, emit() {{}} }},
  EDS: {{
    reading: (v) => String(v), frequency: (v) => String(v),
    MetricAtom: () => '', EmptyState: () => '', VerdictBadge: () => '',
  }},
  GndCharts: {{ render: () => '', renderCard: () => '' }},
  GndField: {{ getFieldPalette: () => ({{}}) }},
  PcbCanvasEngine: {{ levelAt: () => 0 }},
  getPcbCanvasEngine: () => ({{}}),
  currentPcbScene: () => null,
  renderPcbViewport: () => null,
  scheduleHeatmapRender() {{}},
  showBanner() {{}},
  showErrorBanner() {{}},
  escapeHtml: (s) => String(s ?? ''),
  fmtNum: (v) => String(v ?? 0),
  formatLayerDisplay: (s) => String(s ?? ''),
  PerformanceGuard: {{
    confirmBeforeSolve: async () => ({{ allowed: true }}),
    beginPerfTask: () => () => {{}},
    applyPayload: (b) => b,
    mergeRequestOptions: (o) => o,
  }},
  bridgeRequest: async (path) => {{
    if (path === '/api/v1/study/return/preview') {{
      previewCalls += 1;
      if (previewCalls === 1) {{
        await new Promise((r) => {{ releaseFirst = r; }});
      }}
      return {{ ok: true, board_token: 'tok-1', summary: {{}} }};
    }}
    return {{ ok: true }};
  }},
}};
vm.createContext(sandbox);
vm.runInContext(
  fs.readFileSync({ports_path}, 'utf8') + '\\nthis.GndWorkbenchPorts = GndWorkbenchPorts;',
  sandbox,
);
vm.runInContext(
  fs.readFileSync({curves_path}, 'utf8') + '\\nthis.GndWorkbenchCurves = GndWorkbenchCurves;',
  sandbox,
);
// Hook renderReturnPreviewStrip to grab runReturnStudyPreview from deps
const origStrip = sandbox.GndWorkbenchPorts.renderReturnPreviewStrip;
sandbox.GndWorkbenchPorts.renderReturnPreviewStrip = (deps) => {{
  capturedPreviewFn = deps.runReturnStudyPreview;
  deps.gndState.capOverridesNf = {{ C1: 100 }};
  deps.gndState.portsDirty = false;
  deps.gndState.scanResult = {{ frequencies_hz: [1e6], reference_anchor: {{ x_mm: 1, y_mm: 1 }} }};
  deps.gndState.identifiedToken = 'tok-1';
  return origStrip(deps);
}};
vm.runInContext(
  fs.readFileSync({gnd_path}, 'utf8') + '\\nthis.GndWorkbench = GndWorkbench;',
  sandbox,
);
sandbox.GndWorkbench.invalidate();
assert.equal(typeof capturedPreviewFn, 'function');

(async () => {{
  const p1 = capturedPreviewFn();
  // Wait for first preview to enter bridgeRequest
  for (let i = 0; i < 10 && !releaseFirst; i += 1) await Promise.resolve();
  assert.equal(previewCalls, 1);
  // Overlapping second call while first is busy
  const p2 = await capturedPreviewFn();
  assert.equal(p2, null);
  // Release first call -> finally must drain previewPending and invoke a 2nd bridgeRequest
  releaseFirst();
  await p1;
  for (let i = 0; i < 10 && previewCalls < 2; i += 1) {{
    await new Promise((r) => setTimeout(r, 5));
  }}
  assert.equal(previewCalls, 2, 'Coalesced second preview must run instead of deadlocking');
  console.log(JSON.stringify({{ ok: true, previewCalls }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
    res = _run_node(script)
    assert res["ok"] is True
    assert res["previewCalls"] == 2


@pytest.mark.node
def test_manifest_rules_board_switch_mid_load_and_save() -> None:
    """Switching boards mid-load or mid-save must not reuse stale load or leak dirty flag."""
    ed_path = json.dumps(str(SRC_JS / "manifest_rules_editor.js"))
    script = f"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

let readCalls = 0;
let releaseReadA = null;
let releaseSaveA = null;
const sandbox = {{
  console, Math, Number, String, Boolean, Array, Object, Map, Set, Date, Promise, JSON,
  window: {{ localStorage: {{ getItem: () => null, setItem() {{}} }} }},
  state: {{
    connected: true, boardToken: 'tok-A', bridgeGeneration: 1,
    vcs: {{ repoRoot: '/a', boardPath: 'a.epro2' }},
  }},
  bridgeRequest: async (path, _m, body) => {{
    if (path === '/api/v1/ci/manifest/read') {{
      readCalls += 1;
      if (readCalls === 1) {{
        await new Promise((r) => {{ releaseReadA = r; }});
        return {{ exists: true, manifest: {{ project: {{ name: 'BoardA' }} }} }};
      }}
      return {{ exists: true, manifest: {{ project: {{ name: 'BoardB' }} }} }};
    }}
    if (path === '/api/v1/ci/manifest/save') {{
      await new Promise((r) => {{ releaseSaveA = r; }});
      return {{ ok: true, exists: true, manifest: body.manifest }};
    }}
    return {{ ok: true }};
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({ed_path}, 'utf8') + '\\nthis.MRE = ManifestRulesEditor;', sandbox);

(async () => {{
  const loadA = sandbox.MRE.loadManifestFromBridge(false);
  sandbox.state.boardToken = 'tok-B';
  sandbox.state.vcs.boardPath = 'b.epro2';
  const loadB = sandbox.MRE.loadManifestFromBridge(false);
  releaseReadA();
  await loadA;
  const manifestB = await loadB;
  assert.equal(readCalls, 2, 'Board switch must trigger fresh load instead of coalescing');
  assert.equal(manifestB.project.name, 'BoardB');

  sandbox.MRE.prefillWaiver({{ rule_id: 'LAY_POUR_NECK', scope: '*', reason: 'test' }});
  assert.equal(sandbox.MRE.hasDirtyChanges(), true);
  const saveB = sandbox.MRE.saveManifestIfDirty();
  for (let i = 0; i < 10 && !releaseSaveA; i += 1) await Promise.resolve();
  sandbox.state.boardToken = 'tok-C';
  releaseSaveA();
  const saveRes = await saveB;
  assert.equal(saveRes.stale, true);
  assert.equal(sandbox.MRE.hasDirtyChanges(), false, 'Stale board dirty flag must clear on switch');
  console.log(JSON.stringify({{ ok: true, readCalls }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
    res = _run_node(script)
    assert res["ok"] is True
    assert res["readCalls"] == 2


@pytest.mark.node
def test_rules_modal_responsive_css_and_resize_bounds() -> None:
    """Design Rules modal adapts to narrow viewports/containers without clipping controls."""
    rules_css = (SRC_CSS / "rules_modal.css").read_text(encoding="utf-8")
    topo_css = (SRC_CSS / "topology_styles.css").read_text(encoding="utf-8")

    # Dialog uses inline-size container queries and allows narrow widths down to 360px.
    dialog_block = re.search(r"\.jlc-rules-dialog(?:,\s*\.topo-style-dialog)?\s*\{([^}]*)\}", rules_css)
    assert dialog_block is not None
    assert "container-type: inline-size;" in dialog_block.group(1)
    assert "min-width: min(360px, 96vw);" in dialog_block.group(1)

    # Tabs scroll horizontally and individual tab labels do not wrap or shrink.
    tabs_block = re.search(r"\.jlc-rules-tabs\s*\{([^}]*)\}", rules_css)
    tab_block = re.search(r"\.jlc-rules-tab\s*\{([^}]*)\}", rules_css)
    assert tabs_block is not None and "overflow-x: auto;" in tabs_block.group(1)
    assert tab_block is not None
    assert "flex-shrink: 0;" in tab_block.group(1)
    assert "white-space: nowrap;" in tab_block.group(1)

    # Editor allows horizontal scrolling for wide tables; form rows wrap.
    editor_block = re.search(r"\.jlc-rules-editor\s*\{([^}]*)\}", rules_css)
    form_row_block = re.search(r"\.jlc-rules-form-row\s*\{([^}]*)\}", rules_css)
    assert editor_block is not None and (
        "overflow: auto;" in editor_block.group(1)
        or "overflow-x: auto;" in editor_block.group(1)
    )
    assert form_row_block is not None and "flex-wrap: wrap;" in form_row_block.group(1)

    # Footer and its left/right groups wrap; preset select and inputs are not rigidly oversized.
    foot_block = re.search(r"\.jlc-rules-foot\s*\{([^}]*)\}", rules_css)
    foot_groups = re.search(
        r"\.jlc-rules-foot-left,\s*\.jlc-rules-foot-right\s*\{([^}]*)\}", rules_css
    )
    preset_block = re.search(r"\.jlc-rules-preset-select\s*\{([^}]*)\}", rules_css)
    name_input_block = re.search(r"\.jlc-rules-name-input\s*\{([^}]*)\}", rules_css)
    mf_filter_block = re.search(r"\.jlc-mf-preset-filter\s*\{([^}]*)\}", rules_css)
    assert foot_block is not None and "flex-wrap: wrap;" in foot_block.group(1)
    assert foot_groups is not None and "flex-wrap: wrap;" in foot_groups.group(1)
    assert preset_block is not None and "min-width: 150px" not in preset_block.group(1)
    assert name_input_block is not None and "width: 190px;" not in name_input_block.group(1)
    assert mf_filter_block is not None and "flex: 0 0 152px" not in mf_filter_block.group(1)

    # Narrow breakpoints stack .jlc-rules-body and bound .jlc-rules-tree height.
    for query in (r"@container\s*\(max-width:\s*720px\)", r"@media\s*\(max-width:\s*720px\)"):
        match = re.search(query + r"\s*\{([\s\S]*?)\n\}", rules_css)
        assert match is not None, f"Missing responsive block for {query}"
        body = match.group(1)
        assert ".jlc-rules-body" in body and "flex-direction: column;" in body
        assert ".jlc-rules-tree" in body and "width: 100%;" in body
        assert "max-height: min(160px, 28vh);" in body

    # Partial .jlc-rules-* media query moved out of topology_styles.css into rules_modal.css.
    assert "@media (max-width: 820px)" in rules_css
    assert ".jlc-rules-tree" not in topo_css
    assert ".jlc-rules-foot" not in topo_css
    assert ".jlc-rules-tabs" not in topo_css

    # Drag-resize handle respects narrow viewport minimum width instead of hardcoded 640px.
    topo_styles_path = json.dumps(str(SRC_JS / "topology_styles.js"))
    manifest_path = json.dumps(str(SRC_JS / "manifest_rules_editor.js"))
    rules_path = json.dumps(str(SRC_JS / "rules_config.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const winListeners = new Map();
const win = {{
  innerWidth: 1024,
  innerHeight: 800,
  addEventListener(type, fn) {{
    if (!winListeners.has(type)) winListeners.set(type, new Set());
    winListeners.get(type).add(fn);
  }},
  removeEventListener(type, fn) {{
    winListeners.get(type)?.delete(fn);
  }},
  dispatch(type, ev) {{
    for (const fn of [...(winListeners.get(type) || [])]) fn(ev);
  }},
  getComputedStyle: () => ({{ display: 'inline-block', visibility: 'visible' }}),
}};

const resizeHandle = new EventTarget();
const dialog = {{
  style: {{ width: '', height: '' }},
  classList: {{ remove() {{}}, toggle: () => false }},
  querySelector: () => null,
  querySelectorAll: () => [],
  getBoundingClientRect: () => ({{ width: 520, height: 500 }}),
}};
const bd = new EventTarget();
bd.classList = {{ add() {{}}, remove() {{}}, contains: () => false, toggle() {{}} }};
bd.querySelector = (sel) => (sel === '.jlc-rules-dialog' ? dialog : null);

const elements = {{ rulesModalBackdrop: bd, rulesResizeHandle: resizeHandle }};
const sandbox = {{
  console, Math, EventTarget, Event,
  Bus: {{ emit() {{}}, on() {{}} }},
  $: (id) => elements[id] || null,
  window: win,
  document: {{ addEventListener() {{}} }},
}};
vm.createContext(sandbox);
vm.runInContext(
  fs.readFileSync({topo_styles_path}, 'utf8') + '\\n' +
  fs.readFileSync({manifest_path}, 'utf8') + '\\n' +
  fs.readFileSync({rules_path}, 'utf8'),
  sandbox
);
sandbox.bindDesignRulesModal();

// Desktop viewport: drag inward should clamp to 360px, not 640px.
const downEv = new Event('pointerdown');
downEv.clientX = 500;
downEv.clientY = 500;
resizeHandle.dispatchEvent(downEv);
win.dispatch('pointermove', {{ clientX: 200, clientY: 200 }});
const desktopWidth = dialog.style.width;
const desktopHeight = dialog.style.height;
win.dispatch('pointerup', {{}});

// Narrow viewport (340x400): clamp to innerWidth - 24 (316px) and innerHeight - 24 (376px).
win.innerWidth = 340;
win.innerHeight = 400;
const downEv2 = new Event('pointerdown');
downEv2.clientX = 300;
downEv2.clientY = 300;
resizeHandle.dispatchEvent(downEv2);
win.dispatch('pointermove', {{ clientX: 100, clientY: 100 }});
const narrowWidth = dialog.style.width;
const narrowHeight = dialog.style.height;
win.dispatch('pointerup', {{}});

console.log(JSON.stringify({{ desktopWidth, desktopHeight, narrowWidth, narrowHeight }}));
"""
    resize_res = _run_node(script)
    assert resize_res["desktopWidth"] == "360px"
    assert resize_res["desktopHeight"] == "420px"
    assert resize_res["narrowWidth"] == "316px"
    assert resize_res["narrowHeight"] == "376px"

