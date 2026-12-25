"""Exercise the panel's connection controls without building the bundled iframe."""

import shutil
import subprocess
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "jlc-extension" / "iframe" / "src"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node required")
def test_old_engine_blocks_work_but_keeps_stop_and_reconnect() -> None:
    script = r"""
const assert = require('node:assert/strict'), vm = require('node:vm'), fs = require('node:fs');
const js = name => fs.readFileSync('js/' + name + '.js','utf8');
const nodes = {}, calls = [];
const node = id => id === 'edsComputeHud' ? null : (nodes[id] ||= Object.assign(new EventTarget(), {
  dataset:{}, style:{}, classList:{toggle(){},contains(){return false}},
  setAttribute(){}, replaceChildren(){},
}));
let ready = 0;
let health = {ok:true, service:'eprjphys', version:'0.4.0-dev', protocol_version:1,
              instance_id:'old', jobs:{running:0,queued:0}, lifecycle_state:'READY'};
const ctx = vm.createContext({
  URL, AbortController, console, setTimeout:()=>0, clearTimeout(){},
  document:{getElementById:node, addEventListener(){}}, window:{addEventListener(){}},
  localStorage:{getItem(){},setItem(){}}, onEngineReady:()=>ready++,
  eda:{sys_ClientUrl:{request: async (url, method, body, {headers}) => {
    const path = new URL(url).pathname;
    calls.push({path,headers});
    if (path === '/control/stop') return {status:409,data:{ok:false,error_code:'DAEMON_BUSY'}};
    return {data:path === '/status' ? {...health,service:'eprjphys-daemon'} : health};
  }}},
});
const boot = js('boot');
const engine = vm.runInContext([
  js('core_state').replaceAll('__EPRJPHYS_VERSION__','0.4.1'), js('bridge_client'),
  boot.slice(boot.indexOf('  function engineVersionMismatch('),
    boot.indexOf('  function renderBuildTrustUi(')),
  'setConnStatus = ok => {state.connected = ok}; globalThis.s = state;',
  js('engine_controller'), 'EngineController',
].join('\n'),ctx);
(async()=>{
  engine.init();
  await engine.retryNow();
  assert.equal(engine.phase,'INCOMPATIBLE');
  assert.equal(ctx.s.connected,false);
  assert.equal(ready,0);
  assert.equal(node('engineStop').hidden,false);
  await assert.rejects(ctx.bridgeRequest('/api/v1/analyze','POST',{}), /版本不匹配/);
  await assert.rejects(ctx.bridgeRequest('/api/v1/thermal/trial','POST',{}), /版本不匹配/);
  assert.deepEqual(calls.map(c=>c.path),['/health','/status','/api/v1/lifecycle/release']);
  await node('engineRestart').onclick();
  const stop = calls.find(c=>c.path==='/control/stop');
  assert.equal(stop.headers['X-EprjPhys-Control'],'stop');
  assert.equal(stop.headers['X-EprjPhys-Instance-Id'],'old');
  assert.match(node('engineHint').textContent,/取消卡住/);
  assert.equal(engine.phase,'INCOMPATIBLE');
  health = {...health, service:'eprjphys-daemon',version:'0.4.1',lifecycle_state:'DRAINING'};
  await engine.retryNow();
  assert.equal(engine.phase,'DRAINING');
  assert.equal(node('engineStop').hidden,false);
  await ctx.bridgeRequest('/api/v1/jobs/cancel','POST',{id:'test'});
  assert.equal(ready,0);
  health = {...health, instance_id:'new', instance_binding:true, lifecycle_state:'READY'};
  await engine.retryNow();
  assert.equal(engine.phase,'READY');
  assert.equal(ready,1);
  await ctx.bridgeRequest('/api/v1/thermal/trial','POST',{});
  assert.equal(calls.at(-1).headers['X-EprjPhys-Instance-Id'],'new');
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    subprocess.run(["node", "-"], input=script, encoding="utf-8", cwd=SRC, check=True)


def test_connection_settings() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for panel controls")
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = name => fs.readFileSync('js/' + name + '.js', 'utf8');
const section = (name, start, stop) => {
  const js = source(name);
  const from = js.indexOf(start), to = js.indexOf(stop, from);
  assert.ok(from >= 0 && to > from, name);
  return js.slice(from, to);
};
const html = fs.readFileSync('html/shell_body.html', 'utf8');
const nodes = new Map();
function $(id) {
  if (!nodes.has(id)) {
    const classes = new Set();
    nodes.set(id, Object.assign(new EventTarget(), {
      id, dataset: {}, classes, style: {}, setAttribute(k,v) { this[k] = v; },
      classList: {
        contains:k=>classes.has(k),
        toggle(k,v) { if (v) classes.add(k); else classes.delete(k); }
      },
      open:false, showModal() { this.open = true; }, replaceChildren() {}
    }));
  }
  return nodes.get(id);
}
const prefs = new Map();
const context = vm.createContext({
  $, URL, sessionStorage: {getItem:k=>prefs.get(k),setItem:(k,v)=>prefs.set(k,v)},
});
vm.runInContext([
  "let pathEditUnlocked = false; const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:49620';",
  section('core_state','function parseEngineEndpointUrl','const ANALYSIS_CACHE_MAX'),
  section('bridge_client','function syncDaemonLogHint','function syncBridgeUrlInputDisplay'),
  section('shell_chrome','function setupMaskedPathControl','function syncWatermarkSettingsUi'),
].join('\n'), context);
const repo = $('cfgRepoRoot'), board = $('cfgBoardPath'), eye = $('btnToggleRepoMask');
for (const field of [repo,board]) {
  const tag = html.match(new RegExp('<input id="' + field.id + '"[^>]*>'))[0];
  assert.match(tag, /readonly/);
  assert.doesNotMatch(tag, /eds-path-masked|blur\(/);
}
context.setupMaskedPathControl(repo, eye);
context.setupMaskedPathControl(board, $('btnToggleBoardMask'));
context.setPathEditUnlocked(false);
assert.ok(repo.readOnly && board.readOnly);
assert.equal(repo.dataset.masked, '0');
eye.dispatchEvent(new Event('click'));
context.setPathEditUnlocked(true);
assert.equal(repo.readOnly, false);
assert.ok(repo.classes.has('eds-path-masked'));
assert.equal(board.dataset.masked, '0');
context.setPathEditUnlocked(false);
assert.equal(repo.dataset.masked, '1');
eye.dispatchEvent(new Event('click'));
assert.equal(repo.dataset.masked, '0');
assert.ok(repo.readOnly);
for (const [url, port] of [['',49620],['http://localhost:51234',51234],['https://[::1]',443]]) {
  context.syncDaemonLogHint(url);
  assert.ok($('cfgDaemonLog').textContent.endsWith('%TEMP%\\eprjphys-daemon-' + port + '.log'));
  assert.equal($('cfgLauncherLog').hidden, false);
}
context.syncDaemonLogHint('https://remote.example:51234');
assert.match($('cfgDaemonLog').textContent,/服务端/);
assert.doesNotMatch($('cfgDaemonLog').textContent,/%TEMP%/);
assert.equal($('cfgLauncherLog').hidden, true);
assert.match(source('core_state'),/高级 → 扩展管理器 → EprjPhys → 允许外部交互/);
assert.doesNotMatch(source('bridge_client'),/设置 → 扩展管理器/);
let scheduled;
Object.assign(context, {
  $:id => id === 'edsComputeHud' ? null : $(id),
  state:{bridgeGeneration:1,connected:false}, hasEda:()=>true,
  getValidatedBridgeBase:()=> 'http://localhost:51234',
  bridgeRequest:async()=>{throw Error('offline')},
  setTimeout:f=>{scheduled=f}, clearTimeout:()=>{},
});
const engine = vm.runInContext(source('engine_controller') + '\nEngineController', context);
(async()=>{
  const drawer = $('engineDrawer');
  await engine.retryNow();
  await scheduled();
  assert.equal(engine.phase,'UNAVAILABLE');
  assert.equal(drawer.open,false);
  context.bridgeRequest = async()=>{throw Error('permission denied')};
  await engine.retryNow();
  assert.equal(engine.phase,'PERMISSION_REQUIRED');
  assert.match($('engineMessage').textContent,/高级 → 扩展管理器 → EprjPhys → 允许外部交互/);
  assert.equal(drawer.open,false);
  context.bridgeRequest = async()=>({ok:true,service:'eprjphys-daemon',protocol_version:2});
  await engine.retryNow();
  assert.equal(engine.phase,'INCOMPATIBLE');
  assert.equal(drawer.open,false);
  engine.open();
  assert.equal(drawer.open,true);
})().catch(e=>{ console.error(e); process.exitCode=1; });
assert.doesNotMatch(section('physics_board','async function handleCheckBridge()',
                            'const sceneLayerProfiles'),
                    /EngineController\.open\(/);
"""
    subprocess.run([node, "-"], input=script, encoding="utf-8", cwd=SRC, check=True)


def test_solver_url_normalization_and_loopback_fallback() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for URL normalization and loopback fallback tests")
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = name => fs.readFileSync('js/' + name + '.js', 'utf8');
const section = (name, start, stop) => {
  const js = source(name);
  const from = js.indexOf(start), to = js.indexOf(stop, from);
  assert.ok(from >= 0 && to > from, name);
  return js.slice(from, to);
};
const nodes = new Map();
function $(id) {
  if (!nodes.has(id)) {
    const classes = new Set();
    nodes.set(id, Object.assign(new EventTarget(), {
      id, dataset: {}, classes, style: {}, setAttribute(k,v) { this[k] = v; },
      classList: {
        contains:k=>classes.has(k),
        toggle(k,v) { if (v) classes.add(k); else classes.delete(k); }
      },
      open:false, showModal() { this.open = true; }, replaceChildren() {}
    }));
  }
  return nodes.get(id);
}
const context = vm.createContext({ $, URL });
vm.runInContext([
  "const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:49620';",
  section('core_state', 'function parseEngineEndpointUrl', 'const ANALYSIS_CACHE_MAX'),
].join('\n'), context);

const validCases = [
  ['', 'http://127.0.0.1:49620', true],
  ['   ', 'http://127.0.0.1:49620', true],
  ['127.0.0.1:49620', 'http://127.0.0.1:49620', true],
  ['localhost:49620', 'http://localhost:49620', true],
  ['0.0.0.0:49620', 'http://127.0.0.1:49620', true],
  ['http://0.0.0.0:49620/', 'http://127.0.0.1:49620', true],
  ['49620', 'http://127.0.0.1:49620', true],
  [':49620', 'http://127.0.0.1:49620', true],
  ['8765', 'http://127.0.0.1:8765', true],
  [':8765', 'http://127.0.0.1:8765', true],
  ['[::1]:49620', 'http://[::1]:49620', true],
  ['  HTTP://127.0.0.1:49620/  ', 'http://127.0.0.1:49620', true],
  ['HTTPS://localhost:49620/', 'https://localhost:49620', true],
  ['192.168.1.50:49620', 'http://192.168.1.50:49620', false],
  ['solver.corp.example:49620', 'http://solver.corp.example:49620', false],
];
for (const [input, expected, loopback] of validCases) {
  assert.equal(context.parseEngineEndpointUrl(input), expected, 'input=' + input);
  assert.equal(context.isLoopbackEndpointUrl(input), loopback, 'loopback=' + input);
}

for (const bad of [
  '0', ':0', '70000', ':70000', 'http://localhost:0', 'http://localhost:70000',
  'http://127.0.0.1; echo hi', 'http://name:token@localhost', 'http://localhost/path',
  'bad url', 'bad', 'ftp://127.0.0.1:49620', 'javascript:alert(1)',
]) {
  assert.equal(context.parseEngineEndpointUrl(bad), null, 'should reject: ' + bad);
}

assert.deepEqual(
  Array.from(context.buildLoopbackFallbackOrigins('https://127.0.0.1:49620')),
  ['http://127.0.0.1:49620'],
);
assert.deepEqual(
  Array.from(context.buildLoopbackFallbackOrigins('https://localhost:49620')),
  ['http://127.0.0.1:49620', 'http://localhost:49620'],
);
assert.deepEqual(
  Array.from(context.buildLoopbackFallbackOrigins('http://localhost:49620')),
  ['http://127.0.0.1:49620'],
);
assert.deepEqual(
  Array.from(context.buildLoopbackFallbackOrigins('http://127.0.0.1:49620')),
  ['http://[::1]:49620'],
);
assert.deepEqual(
  Array.from(context.buildLoopbackFallbackOrigins('https://remote.example:49620')),
  [],
);

// Verify EngineController auto-falls back from https://localhost:49620 -> http://127.0.0.1:49620
let activeOrigin = 'https://localhost:49620';
const adopted = [];
const probeCalls = [];
Object.assign(context, {
  $: id => id === 'edsComputeHud' ? null : $(id),
  state: { bridgeGeneration: 1, connected: false },
  hasEda: () => false,
  getValidatedBridgeBase: () => activeOrigin,
  adoptLoopbackOrigin: (origin) => { adopted.push(origin); activeOrigin = origin; return origin; },
  setConnStatus: (ok) => { context.state.connected = Boolean(ok); },
  onEngineReady: () => {},
  setTimeout: () => 0,
  clearTimeout: () => {},
  localStorage: { setItem() {}, getItem() { return null; } },
  bridgeRequest: async (path, method, body, opts) => {
    const target = (opts && opts.baseUrl) || activeOrigin;
    probeCalls.push({ path, target, timeoutMs: opts && opts.timeoutMs });
    if (path === '/health' && target === 'https://localhost:49620') {
      throw new Error('Failed to fetch');
    }
    if (path === '/health' && target === 'http://127.0.0.1:49620') {
      return {
        ok: true, service: 'eprjphys-daemon', protocol_version: 1,
        instance_id: 'inst-1', version: '0.4.1-dev',
      };
    }
    if (path === '/api/v1/lifecycle/register' && target === 'http://127.0.0.1:49620') {
      return {
        ok: true, instance_id: 'inst-1', lifecycle_state: 'READY',
        jobs: { running: 0, queued: 0, items: [], recent: [] }, clients: { eda: 1 },
      };
    }
    throw new Error('Unexpected call: ' + path + ' @ ' + target);
  },
});
const engine = vm.runInContext(source('engine_controller') + '\nEngineController', context);
(async () => {
  await engine.retryNow();
  assert.equal(engine.phase, 'READY');
  assert.deepEqual(adopted, ['http://127.0.0.1:49620']);
  assert.equal(activeOrigin, 'http://127.0.0.1:49620');
  assert.ok(probeCalls[0].timeoutMs >= 5000, 'primary /health timeout >= 5000ms');
})().catch((e) => { console.error(e); process.exitCode = 1; });
"""
    subprocess.run([node, "-"], input=script, encoding="utf-8", cwd=SRC, check=True)
