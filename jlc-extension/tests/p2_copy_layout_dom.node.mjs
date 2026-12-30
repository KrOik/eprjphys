import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import vm from 'node:vm';
import { JSDOM } from 'jsdom';

const root = new URL('../iframe/src/', import.meta.url);
const read = path => readFileSync(new URL(path, root), 'utf8');
const nested = /<button\b(?:(?!<\/button>)[\s\S])*?<button\b/i;
function setup() {
  const { window } = new JSDOM('<header></header><main></main><div id="stitchDrawer"></div>', { url:'http://localhost/' });
  const { document } = window;
  const Router = { register(k,m) { this[k]=m; }, refreshActive() {} };
  const BUILT_IN_METRIC_CATALOG = {
    metrics: {
      electrical_errors: { key: 'electrical_errors', label_zh: '电气检查错误' },
      drc_errors: { key: 'drc_errors', label_zh: '设计规则检查错误' },
      worst_temp_rise_c: { key: 'worst_temp_rise_c', label_zh: '最大温升 ΔT' },
    },
  };
  const env = vm.createContext({window, document, Router, console, URL, URLSearchParams, AbortController,
    setTimeout, clearTimeout, vcsFormatShortTime:String, BUILT_IN_METRIC_CATALOG});
  for (const file of ['bridge_protocol','core_utils','core_state','store','components','physics_patching','ws_versions','ws_analytics']) {
    vm.runInContext(read('js/'+file+'.js'),env,{filename:file});
  }
  const { state, EDS } = vm.runInContext('({state,EDS})',env);
  const ctx = {project:{connected:true}, revision:{}, board:{}, lock:{status:'unlocked'}};
  const commit = {commit_id:'abc12345', message:'提交', parent_ids:[]};
  Object.assign(state.vcs,{initialized:true, commits:[commit], headCommit:commit,
    ledger:[1,2].map(n=>({commit_id:commit.commit_id,target:'tapeout-signoff',status:'pass',
      metrics:{electrical_errors:n,worst_temp_rise_c:n,drc_errors:n}}))});
  return {env,document,Router,ctx,state,EDS,panel:document.querySelector('main')};
}

test('模板用词、按钮结构及频率提示的相邻节点间距',()=>{
  for (const dir of ['js/','html/']) {
    for (const f of readdirSync(new URL(dir,root)).filter(n=>/\.(js|html)$/.test(n))) {
      const src=read(dir+f);
      assert.doesNotMatch(src,/手册校验|\d+\s*mm接口|压降减少\s*-|在画布或列表中选择一个对象/,f);
      assert.doesNotMatch(src,nested,f);
    }
  }
  const {env,document}=setup();
  env.computeStitchFreqHint=()=>({lambda20Mm:12,fMaxMhz:100,riseNs:1});
  env.EpProvenance={pillHtml:()=>'<span>接口规范</span>'};
  env.updateStitchAutoHint();
  assert.match(document.querySelector('#stitchDrawer').textContent,/12 mm 接口规范 填入建议/);
});

test('缝合收益按方向显示',()=>{
  const {env}=setup();
  for(const [value,label] of [[-0.029,'增加 0.029 mV'],[0.029,'减少 0.029 mV'],[0,'无变化（0.000 mV）']]){
    const text=env.stitchPhysicsSummary({physics:{power:[{net:'USB_IN_+5V',delta_v_drop_mv:value}],
      delta_l_mount_nh:-1,return_ports:[{status:'compared',saved_loop_nh:-1,saved_transfer_mohm:0}]}});
    assert.ok(text.includes('压降'+label),text);
    assert.match(text,/安装电感增加.*回路电感增加.*转移阻抗无变化/);
  }
});

test('中文标签与同提交多次签核',()=>{
  const {env,panel,Router,ctx}=setup();
  assert.equal(env.checkDisplayText('electrical errors / drc errors / worst_temp_rise_c'),'电气检查错误 / 设计规则检查错误 / 最大温升 ΔT');
  assert.deepEqual(['tapeout-signoff','physics-full','quick-drc'].map(env.checkTargetLabel),['投板终审','物理检查','快速设计规则检查']);
  const mod=Router.analytics;
  mod.render(panel,ctx);
  assert.equal(mod.getSubtitle(ctx),'指标趋势与回归对比');
  assert.match(panel.textContent,/1 个版本 · 每版取最近一次/);
  panel.querySelector('#chkWsaMergeRev').click();
  mod.render(panel,ctx);
  assert.equal(mod.getSubtitle(ctx),'指标趋势与回归对比');
  assert.match(panel.textContent,/2 次签核 · 1 个版本/);
  for(const text of [panel.textContent,mod.renderInspector({ws:'analytics',kind:'metric',id:'worst_temp_rise_c'})]){
    assert.match(text,/2 次签核（1 个版本）/);
    assert.doesNotMatch(text,/2 个版本/);
  }
  assert.match(panel.textContent,/电气检查错误/);
  assert.match(panel.textContent,/最大温升 ΔT/);
  assert.ok(panel.querySelector('#btnWsaOpenReview').disabled);
});

test('版本页含工具栏仅一个主操作，解析前检查按钮嵌套',()=>{
  const {panel,document,Router,ctx,state,EDS}=setup();
  const mod=Router.versions;
  const descriptor=Object.getOwnPropertyDescriptor(document.defaultView.Element.prototype,'innerHTML');
  let raw;
  Object.defineProperty(panel,'innerHTML',{...descriptor,set(value){raw=value;descriptor.set.call(this,value);}});
  for(const initialized of [false,true]){
    state.vcs.initialized=initialized;
    EDS.mountPrimaryAction(document.querySelector('header'),mod.getPrimaryAction(ctx));
    mod.render(panel,ctx);
    assert.doesNotMatch(raw,nested);
    assert.equal(document.querySelectorAll('button button').length,0);
    assert.equal(document.querySelectorAll('.btn-primary').length,1);
  }
  const html=mod.renderInspector({ws:'versions',kind:'commit',item:state.vcs.commits[0]},ctx);
  assert.doesNotMatch(html,nested);
  assert.match(html,/投板终审/);
  assert.doesNotMatch(html,/tapeout-signoff/);
});


test('窄屏保留滚动路径、文字换行及电源网络提示',()=>{
  const physics=read('css/ws_physics.css');
  assert.match(physics,/\.tabs-flush \.tab\s*\{[^}]*flex: none;[^}]*white-space: nowrap;/);
  assert.match(physics,/\.tabs-flush\s*\{[^}]*overflow-x: auto;/);
  assert.match(physics,/\.ws-phy-kpis \.eds-ma-label\s*\{[^}]*white-space: normal;/);
  assert.match(read('js/physics_board.js'),/opt\.title = opt\.textContent/);
  assert.match(read('css/ws_analytics.css'),/\.wsa-table-wrap\s*\{[^}]*overflow-x: auto;/);
  assert.match(read('css/filter_workbench.css'),/#fltDetectedPortsBar\s*\{[^}]*overflow-y: auto;/);
  assert.match(read('css/shell.css'),/\.eds-drawer-body\s*\{[^}]*min-height: 0;[^}]*overflow-y: auto;/);
});
