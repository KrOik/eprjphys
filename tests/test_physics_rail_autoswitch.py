"""Rail selection, layer inference and in-flight request ownership in the physics UI."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from eprjphys.report.design_tokens import EDS_TOKENS_CSS

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "jlc-extension" / "iframe" / "src"


def test_rail_strip_and_guide_contract() -> None:
    html = (SRC / "html/ws_physics.html").read_text(encoding="utf8")
    css = (SRC / "css/ws_physics.css").read_text(encoding="utf8")
    board = (SRC / "js/physics_board.js").read_text(encoding="utf8")
    boot = (SRC / "js/boot.js").read_text(encoding="utf8")
    for name in ("railQuickBar", "railSelect", "railHint", "btnQuickScanRails"):
        assert html.count(f'id="{name}"') == 1
    assert "电源检查" in html
    assert "railPart" not in html + board and "· 6轨" not in html + board
    for selector in (".phy-canvas-guide", ".layer-role-pill", ".tab.is-net-empty"):
        assert selector in css
    added_css = css[css.index(".rail-quick-bar {") : css.index(".dirty-tag {")]
    for var in re.findall(r"var\((--[\w-]+)\)", added_css):
        assert f"{var}:" in EDS_TOKENS_CSS
    assert "$('railSelect').addEventListener('change', () => selectPhysicsRail(" in boot
    assert "selectPhysicsRail(pill.dataset.railNet)" in boot
    assert "Bus.on('pcb-scene-ready', focusRailPrimaryLayer)" in boot


# Run the actual state, board and solver code. Only external I/O and rendering
# are stubbed; delayed requests deliberately ignore abort, like a late host reply.
_HARNESS = r"""
const assert = require('node:assert/strict');
function element() {
  return {
    value: '', textContent: '', title: '', checked: false, disabled: false,
    dataset: {}, children: [], attrs: {}, style: {},
    get options() {return this.children;},
    querySelector() {return null;},
    replaceChildren() {this.children = [];},
    appendChild(child) {
      if (!this.children.length || child.selected) this.value = child.value;
      this.children.push(child);
    },
    getAttribute(name) {return this.attrs[name];},
    setAttribute(name, value) {this.attrs[name] = value;},
    scrollIntoView() {}, focus() {},
  };
}
const elements = new Map();
const document = {
  createElement: element,
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  },
};
const window = {localStorage: {getItem() {return null;}}};
const noop = () => {};
const exportedFileBytes = async (file) => (
  typeof file?.arrayBuffer === 'function'
    ? new Uint8Array(await file.arrayBuffer())
    : new Uint8Array(0)
);
const AppStore = {refresh: noop, clearSelection: noop};
const EngineController = {observeTask: noop, syncComputeHud: noop};
const TopologyWorkbench = {invalidate: noop};
const VaultSecurity = {sealUpload: async () => true};
const otaController = {confirmTask: noop};
const getActiveBoundaryOverrides = () => ({});
const renderParseWarningsBar = noop, renderRoleEditor = noop, renderRightPane = noop;
const renderLayerTabs = noop, renderHeatmap = noop, renderKpis = noop, syncModeTabs = noop;
const updateRailsTabBadge = noop, updateDirtyUi = noop, renderIntentDrawer = noop;
const clearEdaHighlights = noop, loadIntentFromBridge = noop, setConnStatus = noop;
const clearBoardPowerIntent = noop, clearAutoWorkspaceBinding = noop;
const seedRailRolesFromRails = () => ({});
const updateCachePill = noop, setParseWarnings = noop, hideCanvasTooltip = noop;
const banners = [];
const computeDropPct = () => null;
const showBanner = (...args) => banners.push(args);
const fileOrBlobToBase64 = async () => 'test';
function showErrorBanner(err) {throw err;}
const requests = [], guards = [];
const allowed = {allowed:true, assessment:{isLarge:false}};
const PerformanceGuard = {
  confirmBeforeSolve(o) {guards.push(o); return allowed;},
  beginPerfTask: () => noop, applyPayload: (data) => data,
  mergeRequestOptions: (o) => o, assessLargeProject: () => allowed.assessment,
};
const defer = () => {
  let resolve;
  const promise = new Promise(r => {resolve = r;});
  return {resolve, promise};
};
const flush = () => new Promise(resolve => setImmediate(resolve));
function result(net, layer) {
  return {summary:{net, primary_layer:layer}, layers:['T','B'], heatmaps:[]};
}
function bridgeRequest(url, method, body, opts) {
  const signal = (opts && opts.signal) || state.analysisRun?.controller?.signal;
  const req = {...defer(), url, body, signal};
  requests.push(req);
  return req.promise;
}
const rails = [
  {net:'A', primary_layer:'T', primary_layer_display:'顶层', analyzable:true,
    nominal_voltage_v:5, max_current_a:1, source_refs:['J1'], load_refs:['U1']},
  {net:'B', primary_layer:'B', primary_layer_display:'底层', analyzable:true,
    nominal_voltage_v:1.8, max_current_a:0.25, source_refs:['U1'], load_refs:['U2']},
  {net:'X<&>', primary_layer:'T', analyzable:false, unanalysable_reason:'单端'},
];
state.rails = rails;
state.boardToken = 'tok';
state.connected = true;
$('dxSelect').value = '0.5';
$('railSelect').value = 'A';
const layers = [{name:'T'}, {name:'B'}];
const rect = (w,h) => [[0,0],[w,0],[w,h],[0,h]];
const tr = (layer, x2, w) => ({net:'C',layer,x1:0,y1:0,x2,y2:0,w});
"""


def _run_js(source: str, *, support: str = "") -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for rail switch behavior tests")
    scripts = (
        "core_state.js",
        "progressive_runner.js",
        "physics_board.js",
        "physics_analysis.js",
    )
    code = "\n".join((SRC / "js" / name).read_text(encoding="utf8") for name in scripts)
    script = (
        "'use strict';\n"
        + code
        + "\n" + support + "\n"
        + _HARNESS
        + "\n(async () => {\n"
        + source
        + "\n})().then(() => console.log('ok')).catch(e => {console.error(e); process.exit(1);});"
    )
    proc = subprocess.run(
        [node, "-"], input=script, capture_output=True, encoding="utf8", cwd=ROOT, timeout=15
    )
    assert proc.returncode == 0 and proc.stdout.strip() == "ok", proc.stderr


@pytest.mark.node
def test_legacy_free_split_is_not_shown_as_supply_current() -> None:
    _run_js(
        r"""
const data = result('A','T');
const env = {version:1, decision:'allocation_sensitive',
  summary_zh:'A U2 单独取电最先受限，约 0.457 A。只带板载负载约 0.686 A。' +
    '优化分流后合计最多约 3.41 A，各支路上限不能相加。是否超限取决于实际分流。',
  branches:[{ref:'U4',i_max_a:3.41}]};
Object.assign(
  data.summary,
  {performance_mode:true, safe_current_envelope:env, skipped_sinks:['TP1']},
);
applyAnalysisResult(data,'client','A',false);
const [message, level] = banners.at(-1);
assert.equal(level,'warn');
assert.match(message,/补充各支路电流.*已自动跳过/);
assert.doesNotMatch(message,/0\.457|3\.41|0\.686|全量求解|性能模式/);
assert.equal(env.branches[0].i_max_a,3.41);
const old = envelopeSummaryText({version:2, net:'+3V3', decision:'unknown',
  summary_zh:'+3V3 仅看铜路，LED4 单独取电时最先受限，约 1.25 A。实际负载未知，1 A 仅用于试算。'});
assert.match(old,/供电预算和负载电流/);
assert.doesNotMatch(old,/LED4|1 A|1\.25/);
const current = '负载 0.6 A 超过供电预算 0.5 A。';
assert.equal(envelopeSummaryText({version:2,summary_zh:current}),current);
"""
    )


@pytest.mark.node
def test_scene_fallback_holes_ties_and_backend_priority() -> None:
    _run_js(
        r"""
state.pcbScene = {layers,
  pours:[{net:'C',layer:'B',ext:rect(10,10),holes:[rect(9,10).reverse()]},
         {net:'OTHER',layer:'T',ext:rect(100,100)}],
  traces:[tr('T',5,1),tr('T',4.2,1),tr('B',1e-6,5),tr('T',1,-1)]};
const profile = getNetLayerProfile('C');
assert.equal(profile.layer_count,2);
assert.deepEqual(profile.layer_stats.map(s=>s.layer),['T','B']);
assert.equal(profile.layer_stats[1].pour_area_mm2,10);
assert.equal(profile.layer_stats[1].trace_count,0);
assert.equal(profile.layer_stats[0].trace_count,3);
assert.equal(profile.layer_stats[0].trace_area_mm2,9.2);
assert.equal(profile.primary_layer,'T'); // within 8% of B
state.pcbScene = {layers,pours:[{net:'C',layer:'B',ext:rect(10,10)}],traces:[tr('T',1,1)]};
assert.equal(getNetLayerProfile('C').primary_layer,'B');
assert.equal(getNetLayerProfile('none').primary_layer,null);
state.rails.push({net:'C',primary_layer:'T',layer_stats:[{layer:'T',trace_count:2}]});
assert.equal(getNetLayerProfile('C').layer_count,1);
assert.equal(getNetLayerProfile('C').primary_layer,'T');
state.analysis = result('OTHER','B');
assert.equal(getNetLayerProfile('C').primary_layer,'T');
state.analysis = result('C','B');
assert.equal(getNetLayerProfile('C').primary_layer,'B');
"""
    )


@pytest.mark.node
def test_absolute_threshold_stack_order_and_pad_ties() -> None:
    _run_js(
        r"""
state.pcbScene = {layers,pours:[{net:'C',layer:'T',ext:rect(1,1)}],traces:[tr('B',1,0.75)]};
assert.equal(getNetLayerProfile('C').primary_layer,'B');
state.pcbScene = {layers,traces:[tr('B',1,1),tr('T',2,0.5)]};
assert.equal(getNetLayerProfile('C').primary_layer,'T');
state.pcbScene = {layers,traces:[tr('B',1,1),tr('T',1,1)],
  pads:[{net:'C',layer:'multi-layer',w:1,h:1},{net:'C',layer:'B',copper:[{ext:rect(2,2)}]}]};
assert.equal(getNetLayerProfile('C').primary_layer,'B');
assert.deepEqual(getNetLayerProfile('C').layer_stats.map(s=>s.pad_area_mm2),[1,5]);
state.pcbScene = {layers,traces:[tr('B',1,1),tr('T',1,1)]};
assert.equal(getNetLayerProfile('C').primary_layer,'T');
state.rails = [{net:'C',layer_stats:[
  {layer:'T',pour_area_mm2:100,trace_count:1},
  {layer:'I',pour_area_mm2:94,trace_count:2},
  {layer:'B',pour_area_mm2:88,trace_count:3}]}];
assert.equal(getNetLayerProfile('C').primary_layer,'I');
"""
    )


@pytest.mark.node
def test_thermal_rail_switch_updates_selection_without_duplicate_study() -> None:
    _run_js(
        r"""
document.getElementById('thermalStudy').hidden = false;
await selectPhysicsRail('A');
await flush();
assert.equal(document.getElementById('railSelect').value, 'A');
assert.equal(requests.length, 0);
assert.equal(guards.length, 0);
"""
    )


@pytest.mark.node
def test_quick_rail_switch_aborts_stale_response_and_reuses_cache() -> None:
    _run_js(
        r"""
state.activeMode = 'temp_c';
state.userPickedLayerNet = 'A';
state.railScanReport = {rails:[{net:'A'}]};
const first = selectPhysicsRail('A');
await flush();
assert.equal(requests.length,1);
const second = selectPhysicsRail('B');
assert.equal(state.userPickedLayerNet,null);
assert.equal(state.activeLayer,'B');
assert.equal(state.activeMode,'drop_mv');
assert.equal(state.activeTarget.net,'B');
assert.equal(state.analysis,null);
assert.equal(requests[0].signal.aborted,true);
await flush();
assert.equal(requests.length,2);
assert.equal(guards[1].triggerSource,'rail_switch');
const current = requests[1];
assert.equal(current.url,'/api/v1/analyze');
assert.equal(current.body.net,'B');
assert.equal(current.body.voltage_v,1.8);
assert.equal(current.body.current_a,0.25);
assert.equal(current.body.force_refresh,false);
assert.equal($('railSelect').value,'B');
assert.equal($('railQuickCount').textContent,'共 3 路电源');
assert.equal($('railQuickLayer').textContent,'主层:底层');
assert.equal($('railQuickPath').textContent,'源→载 U1 → U2');
const pills = $('railQuickList').children;
assert.deepEqual(pills.map(p=>p.dataset.railNet),['B','A','X<&>']);
assert.equal(pills[0].attrs['aria-pressed'],'true');
assert.equal(pills[2].textContent,'X<&>');
assert.ok(pills.every(p=>p.dataset.epTrack==='physics_rail_switch'));
requests[0].resolve(result('A','T'));
await first;
assert.equal(state.analysisRun.net,'B'); // old finally must not unlock B
assert.equal($('btnAnalyze').disabled,true);
assert.equal(state.analysis,null);
await selectPhysicsRail('B');
assert.equal(requests.length,2);
assert.equal(current.signal.aborted,false);
current.resolve(result('B','T')); // geometry had B, solver chose an active T
await second;
assert.equal(state.activeLayer,'T');
assert.equal(state.activeBusyTasks,0);
assert.equal(state.analysisRun,null);
assert.equal(state.railScanReport.rails.length,1);
await selectPhysicsRail('X<&>');
assert.equal(state.analysis,null);
assert.equal(state.activeTarget.net,'X<&>');
assert.equal(state.activeLayer,'T');
assert.equal(requests.length,2);
await selectPhysicsRail('B');
assert.equal(requests.length,2);
assert.equal(state.lastCacheOrigin,'client');
assert.equal(state.activeLayer,'T');
"""
    )


@pytest.mark.node
def test_late_guard_and_unanalyzable_selection_no_stale_result() -> None:
    _run_js(
        r"""
const consent = defer();
PerformanceGuard.confirmBeforeSolve = () => consent.promise;
const earlier = selectPhysicsRail('A');
await selectPhysicsRail('X<&>');
consent.resolve(allowed);
await earlier;
assert.equal(requests.length,0);
PerformanceGuard.confirmBeforeSolve = () => allowed;
const later = selectPhysicsRail('B');
await flush();
assert.equal(requests.length,1);
await selectPhysicsRail('X<&>');
assert.equal(requests[0].signal.aborted,true);
requests[0].resolve(result('B','B'));
await later;
assert.equal(state.activeTarget.net,'X<&>');
assert.equal(state.analysis,null);
assert.equal(state.analysisRun,null);
assert.equal(state.activeBusyTasks,0);
assert.equal($('btnAnalyze').disabled,false);
assert.equal(await selectPhysicsRail('unknown'),false);
assert.equal($('railSelect').value,'X<&>');
state.boardDirty = true;
await selectPhysicsRail('A');
assert.equal(state.boardDirty,true);
assert.equal(requests.length,1);
state.txRunning = true;
assert.equal(await selectPhysicsRail('B'),false);
assert.equal($('railSelect').value,'A');
"""
    )


@pytest.mark.node
def test_manual_layer_survives_scene_and_second_phase_but_not_other_net() -> None:
    _run_js(
        r"""
allowed.assessment.isLarge = true;
const both = selectPhysicsRail('B');
await flush();
assert.equal(requests[0].body.progressive,true);
state.userPickedLayerNet = 'B';
state.activeLayer = 'T';
focusRailPrimaryLayer();
assert.equal(state.activeLayer,'T');
requests[0].resolve(result('B','B'));
await both;
assert.equal(state.activeLayer,'T');
applyAnalysisResult(result('B','B'),'client','B',false);
assert.equal(state.activeLayer,'T');
applyAnalysisResult({...result('B','B'),layers:['B']},'computed','B',false);
assert.equal(state.activeLayer,'T'); // a valid scene layer without a solver heatmap
await selectPhysicsRail('A',{autoAnalyze:false});
assert.equal(requests.length,1);
assert.equal(state.userPickedLayerNet,null);
assert.equal(state.analysis,null);
applyAnalysisResult(result('A','B'),'server_disk','A',false);
assert.equal(state.activeLayer,'B');
"""
    )


@pytest.mark.node
def test_scan_inputs_are_restored_only_on_the_edited_rail() -> None:
    _run_js(
        r"""
const opts = {autoAnalyze:false, scanInputs:{net:'A', inputVoltage:'3.3', inputCurrent:'0.25'}};
await selectPhysicsRail('A', opts);
assert.equal($('inputCurrent').value,'0.25');
await selectPhysicsRail('B', opts);
assert(!($('inputCurrent').dataset.userEdited));
assert(!($('inputVoltage').dataset.userEdited));
await selectPhysicsRail('A', opts);
assert.equal($('inputVoltage').value,'3.3');
assert.equal($('inputCurrent').value,'0.25');
assert($('inputCurrent').dataset.userEdited);
"""
    )


@pytest.mark.node
def test_rescan_preserves_other_trials_without_changing_saved_loads() -> None:
    intent = (SRC / "js/physics_intent.js").read_text(encoding="utf8")
    _run_js(
        r"""
state.intentData = {rails:[{net:'A', nominal_voltage_v:5, max_current_a:0.7}, {net:'B'}]};
$('railSelect').value='B';
$('inputVoltage').value='5.1';
$('inputCurrent').value='0.4';
$('inputCurrent').dataset.userEdited='true';
const edits = new Map([['A',{inputVoltage:'4.8',inputCurrent:'0.25'}]]);
const scan = {};
applyPhysicsOperatingPoint(scan,edits);
const [a,b] = scan.intent.rails;
assert.equal(a.nominal_voltage_v,4.8);
assert.equal(a.max_current_a,0.25);
assert.equal(a.field_provenance.max_current_a.purpose,'copper_stress');
assert.equal(b.max_current_a,0.4);
assert.equal(state.intentData.rails[0].max_current_a,0.7);
assert.equal(livePhysicsIntent(25).rails[0].max_current_a,0.7);
edits.get('A').inputCurrent='';
assert.equal(livePhysicsIntent(25,edits).rails[0].max_current_a,undefined);
""",
        support=intent[intent.index("function setTrialCurrent(") : intent.index("function buildIntentPayloadForSave(")],
    )


@pytest.mark.node
def test_scan_only_rail_and_disconnected_preview_drop_old_values() -> None:
    _run_js(
        r"""
state.railScanReport = {rails:[{net:'VDD', nominal_voltage_v:1.2, max_current_a:0.9}]};
state.pcbScene = {layers,pours:[{net:'VDD',layer:'B',ext:rect(5,3)}]};
assert.equal(await selectPhysicsRail('VDD',{autoAnalyze:false}),true);
assert.equal($('railSelect').value,'VDD');
assert.equal($('inputVoltage').value,'1.2');
assert.equal($('railQuickCount').textContent,'共 4 路电源');
assert.equal(state.activeLayer,'B');
assert.equal(state.railScanReport.rails.length,1);
assert.equal(requests.length,0);
applyAnalysisResult(result('VDD','T'),'client','VDD',false);
state.connected = false;
await selectPhysicsRail('VDD');
assert.equal(state.analysis,null);
assert.equal(state.lastCacheOrigin,null);
assert.equal(state.activeTarget.net,'VDD');
assert.equal(state.activeLayer,'B');
assert.deepEqual($('railSelect').children.map(opt=>opt.value),['VDD','B','A','X<&>']);
assert.equal($('railSelect').children[0].textContent,'VDD 1.2 V');
assert.deepEqual(railsByVoltage([
  {net:'V12',nominal_voltage_v:12},{net:'NC'}, {net:'NEG',nominal_voltage_v:-1.2},
  {net:'V3_10',nominal_voltage_v:3.3},{net:'V3_2',nominal_voltage_v:3.3}
]).map(r=>r.net),['NEG','V3_2','V3_10','V12','NC']);
assert.equal(requests.length,0);
"""
    )


@pytest.mark.node
def test_local_file_auto_analyze_respects_opt_out_and_late_scene() -> None:
    _run_js(
        r"""
const input = {files:[{name:'trial.epro2'}],value:'trial.epro2'};
const inspect = {board_token:'board',geometry_hash:'geom',rails:[{net:'C',analyzable:true}]};
state.autoAnalyzeOnLoad = false;
const first = handleLocalFileChange({target:input});
await flush();
assert.equal(input.value,'');
assert.equal(requests[0].url,'/api/v1/inspect');
requests[0].resolve(inspect);
await first;
await new Promise(r=>setTimeout(r,5));
assert.equal(requests.length,1);
state.pcbScene = {layers,traces:[tr('B',3,1)]};
focusRailPrimaryLayer();
assert.equal(state.activeLayer,'B');
state.autoAnalyzeOnLoad = true;
const second = handleLocalFileChange({target:input});
await flush();
requests[1].resolve(inspect);
await second;
await new Promise(r=>setTimeout(r,5));
assert.equal(requests.length,3);
assert.equal(guards[0].triggerSource,'auto');
assert.equal(requests[2].body.net,'C');
requests[2].resolve(result('C','B'));
await flush();
assert.equal(state.activeLayer,'B');
assert.equal(state.activeBusyTasks,0);
"""
    )
