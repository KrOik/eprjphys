"""Exercise the panel's connection controls without building the bundled iframe."""

import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.node

SRC = Path(__file__).resolve().parents[1] / "jlc-extension" / "iframe" / "src"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node required")
def test_old_engine_blocks_work_but_keeps_stop_and_reconnect() -> None:
    script = r"""
const assert = require('node:assert/strict'), vm = require('node:vm'), fs = require('node:fs');
const js = name => fs.readFileSync('js/' + name + '.js','utf8');
const version = JSON.parse(fs.readFileSync('../../extension.json', 'utf8')).version;
const nodes = {}, calls = [];
const node = id => id === 'edsComputeHud' ? null : (nodes[id] ||= Object.assign(new EventTarget(), {
  dataset:{}, style:{}, classList:{toggle(){},contains(){return false}},
  setAttribute(){}, replaceChildren(){},
}));
let ready = 0, failedHealth = null;
let health = {ok:true, service:'eprjphys', version:'0.3.9', protocol_version:1,
              instance_id:'old', jobs:{running:0,queued:0}, lifecycle_state:'READY'};
const ctx = vm.createContext({
  URL, AbortController, console,
  setTimeout:()=>0, clearTimeout(){}, setInterval:()=>0, clearInterval(){},
  document:{getElementById:node, addEventListener(){}}, window:{addEventListener(){}},
  localStorage:{getItem(){},setItem(){}}, onEngineReady:()=>ready++,
  eda:{sys_ClientUrl:{request: async (url, method, body, {headers}) => {
    const path = new URL(url).pathname;
    calls.push({path,headers});
    if (path === '/health' && failedHealth) throw failedHealth;
    if (path === '/control/stop') return {status:409,data:{ok:false,error_code:'DAEMON_BUSY'}};
    return {data:path === '/status' ? {...health,service:'eprjphys-daemon'} : health};
  }}},
});
const engine = vm.runInContext([
  js('bridge_protocol'),
  js('core_state').replaceAll('__EPRJPHYS_VERSION__',version), js('bridge_client'),
  js('engine_version'),
  'setConnStatus = ok => {state.connected = ok}; globalThis.s = state;',
  js('engine_controller'), 'EngineController',
].join('\n'),ctx);
(async()=>{
  const okVers = ['0.4.0','v0.4.0-dev','0.4.1','v0.4.1-dev','0.4.2','0.4.10','0.5.0+local'];
  for (const version of okVers) {
    assert.equal(ctx.engineVersionMismatch(version),false,version);
  }
  for (const version of ['0.3.99','invalid']) {
    assert.equal(ctx.engineVersionMismatch(version),true,version);
  }
  engine.init();
  await engine.retryNow();
  assert.equal(engine.phase,'INCOMPATIBLE');
  assert.equal(ctx.s.connected,false);
  assert.equal(ready,0);
  assert.equal(node('engineStop').hidden,false);
  await assert.rejects(ctx.bridgeRequest('/api/v1/analyze','POST',{}), /当前引擎版本较低/);
  await assert.rejects(ctx.bridgeRequest('/api/v1/thermal/trial','POST',{}), /当前引擎版本较低/);
  assert.deepEqual(calls.map(c=>c.path),['/health','/status','/api/v1/lifecycle/release']);
  await node('engineRestart').onclick();
  const stop = calls.find(c=>c.path==='/control/stop');
  assert.equal(stop.headers['X-EprjPhys-Control'],'stop');
  assert.equal(stop.headers['X-EprjPhys-Instance-Id'],'old');
  assert.match(node('engineHint').textContent,/仍有请求未结束/);
  assert.equal(engine.phase,'INCOMPATIBLE');
  health = {...health, service:'eprjphys-daemon',version:'0.4.1',lifecycle_state:'DRAINING'};
  await engine.retryNow();
  assert.equal(engine.phase,'DRAINING');
  assert.equal(node('engineStop').hidden,false);
  await ctx.bridgeRequest('/api/v1/jobs/cancel','POST',{id:'test'});
  assert.equal(ready,0);
  health = {...health, service:'eprjphys', version:'0.4.0-dev', lifecycle_state:'READY'};
  await engine.retryNow();
  assert.equal(engine.phase,'READY');
  assert.equal(ready,1);
  assert.equal(calls.at(-1).path,'/api/v1/lifecycle/register');
  await ctx.bridgeRequest('/api/v1/analyze','POST',{});
  assert.equal(calls.at(-1).headers['X-EprjPhys-Instance-Id'],undefined);
  await assert.rejects(
    ctx.bridgeRequest('/api/v1/board/thermal','POST',{}),
    /发热仿真需要引擎 v0\.4\.1/,
  );
  assert.equal(calls.at(-1).path,'/api/v1/analyze');
  health = {
    ...health, service:'eprjphys-daemon', version:'0.4.1',
    instance_id:'new', instance_binding:true,
  };
  await engine.retryNow();
  assert.equal(engine.phase,'READY');
  assert.equal(ready,2);
  assert.equal(ctx.s.engineBlockReason,'');
  assert.equal(calls.filter(c=>c.path==='/api/v1/lifecycle/release').length,2);
  await ctx.bridgeRequest('/api/v1/board/thermal','POST',{});
  assert.equal(calls.at(-1).headers['X-EprjPhys-Instance-Id'],'new');
  ctx.s.vcs.ciBusy = true;
  for (const failure of [{name:'TimeoutError'}, {httpStatus:503}, {name:'AbortError'}]) {
    failedHealth = Object.assign(new Error('probe interrupted'),failure);
    await engine.retryNow();
    assert.equal(ctx.s.connected,true);
    assert.equal(ctx.s.engineBlockReason,'');
    assert.equal(ctx.s.engineInstanceId,'new');
  }
  failedHealth = null;
  await engine.retryNow();
  assert.equal(engine.phase,'READY');
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    subprocess.run(["node", "-"], input=script, encoding="utf-8", cwd=SRC, check=True)
