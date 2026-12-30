"""Drive the extension's panel with solver payloads and a small DOM adapter in Node."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from eprjphys.adapters import load_board
from eprjphys.core.intent import load_power_intent
from eprjphys.solvers.board_studies import run_study

pytestmark = pytest.mark.node

ROOT = Path(__file__).parents[1]
JS = ROOT / "jlc-extension" / "iframe" / "src" / "js"


def test_signal_panel_interactions():
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")
    board = load_board(ROOT / "src/eprjphys/demo/eprjphys_demo.epro2")
    intent = load_power_intent(ROOT / "src/eprjphys/demo/power-intent.yaml")
    samples = {
        key: run_study(board, intent, key, dict(fields=True, backend="fvm", points=129))
        for key in (
            "readiness", "fabband", "pdntarget", "channel", "netlist", "exposure", "hazards"
        )
    }
    samples["xtalk"] = dict(
        count=1,
        segments=[
            dict(
                victim="A",
                aggressor="B",
                next_pct=5,
                fext_pct=1,
                layer="Top",
                start_mm=[1, 2],
                length_mm=6,
            )
        ],
    )
    source = "\n".join(
        (JS / name).read_text(encoding="utf8")
        for name in (
            "store.js",
            "components.js",
            "gnd_charts.js",
            "progressive_runner.js",
            "physics_readiness.js",
            "physics_impedance.js",
        )
    )
    harness = r"""
const assert = require("node:assert/strict");
const state = {boardToken: "demo"}, window = {};
let count = 0, point = null, download = false, hold = false, stops = 0, calls = 0;
const buttons = Object.keys(samples).map(study=>({dataset:{study}}));
let lastConfig;
const escapeHtml = String, fmtNum = x => x.toFixed(2);
const locateTarget = x=>{point=x};
function element(type) {
  const nodes = {}, row = { addEventListener() {}, dataset: {} }, classes = new Set();
  return {isConnected:true, style:{}, dataset:{}, width:680, height:280, row,
    classList: {
      toggle(name, on) { if(on) classes.add(name); else classes.delete(name); return on },
      contains(name) { return classes.has(name) }
    },
    value: type==="select" ? "wc" : "",
    get valueAsNumber(){return Number(this.value)},
    reportValidity(){return this.disabled || !this.required || this.value !== ""},
    getContext:()=>({fillRect(){ count++ }}),
    appendChild(x){ this.child=x }, prepend(x){ this.child=x },
    querySelector(k) {
      if(!nodes[k]) {
        nodes[k]=element(k);
        if(k==='[data-ch="roughness"]') nodes[k].value="hvlp";
        if(k==='[data-ch="roughness_model"]') nodes[k].value="huray";
        if(k==='[data-xt="lossy"]') nodes[k].checked=true;
        if(k==="select" && type==="div") nodes[k].value="phi_v";
      }
      return nodes[k];
    },
    querySelectorAll(k){return k==="[data-study]"?buttons:k==="tbody tr"?[row]:[]},
    closest(){return null},
    addEventListener(){},
    click(){download=this.download}
  };
}
const document={createElement:element}, host=element("host");
async function bridgeRequest(path,method,body) {
  assert.equal(method,"POST");
  if (path.endsWith("/cancel")) {
    assert.equal(body.job_id, "busy");
    stops++;
    return {ok:true};
  }
  calls++;
  lastConfig=body.config;
  assert.equal(body.board_token,"demo");
  if (/\/(readiness|pdntarget|hazards)$/.test(path)) assert.equal(body.config.nets, undefined);
  else assert.deepEqual(body.config.nets,["USB_D+_PA12","USB_D-_PA11"]);
  if (path.endsWith("/readiness")) assert.equal(body.config.include_layout, false);
  else assert.equal(body.progressive, true);
  if (hold) return {ok:true,progressive_job:true,job_id:"busy",progress:{percent:13}};
  return samples[path.split("/").at(-1)];
}
(async()=>{
  mountBoardStudies(host, ["USB_D+_PA12","USB_D-_PA11"]);
  const main=host.child.querySelector(".si-results");
  for (const b of buttons) {
    const action=b.dataset.study;
    await b.onclick();
    const eqBar = host.child.querySelector(".si-eq-bar");
    assert.equal(eqBar.classList.contains("show"), action==="channel");
    assert(!main.textContent.startsWith("检查失败"),action+" "+main.textContent);
    if(action==="fabband"){
      const section=main.child.querySelector("select"),mode=main.querySelector("select");
      assert(count>0);
      for(const v of ["e_v_m","h_a_m","sheet_j_a_m","poynting_w_m2"]){
        section.value=v;section.onchange();
      }
      mode.value="rss";mode.onchange();
      assert(main.querySelector("div").innerHTML.includes("USB_D+_PA12"));
    }
    if(action==="channel") {
      assert(main.innerHTML.split('class="eds-mc-svg"').length>=3);
      const before=calls;
      const field=eqBar.querySelector('input[type="number"]:invalid');
      let reported=false;
      Object.assign(field, {
        validity: {valid: false},
        closest: () => null,
        reportValidity: () => { reported = true; },
        validationMessage: 'bad CTLE',
      });
      await b.onclick();
      assert(reported);
      assert.equal(calls,before);
      field.validity.valid=true;
    }
    if(action==="pdntarget") {
      assert(main.innerHTML.includes("<svg"));
      const bar=host.child.querySelector('[data-study-bar="pdntarget"]');
      const mask=bar.querySelector('[data-pdn="mask"]');
      const before=calls;
      for (const value of ['invalid-mask','[]','null','0.05','[[1,0]]','[[2,0.1],[1,0.2]]','[[1,1e999]]']) {
        mask.value=value;
        await b.onclick();
        assert.equal(calls,before);
        assert((main.innerHTML || main.textContent || '').includes('自定义掩码'));
      }
      mask.value='[[10000,0.05],[10000000,0.1]]';
      await b.onclick();
      assert.equal(calls,before+1);
      assert.deepEqual(lastConfig.mask,JSON.parse(mask.value));
    }
    if(action==="exposure") assert(main.innerHTML.includes("时钟与开关节点附近"));
    if(action==="hazards") assert(main.innerHTML.includes("器件通道"));
    if(action==="xtalk"){
      main.row.onclick();
      assert.deepEqual(point,{x_mm:1,y_mm:2});
      assert.equal(lastConfig.lossy,true);
      const bar=host.child.querySelector('[data-study-bar="xtalk"]');
      const loss=bar.querySelector('[data-xt="lossy"]');
      const tan=bar.querySelector('[data-xt="loss_tangent"]');
      const foil=host.child.querySelector('[data-foil-options]');
      const kind=foil.querySelector('[data-ch="roughness"]');
      const law=foil.querySelector('[data-ch="roughness_model"]');
      const rq=foil.querySelector('[data-ch="rq_um"]');
      assert.equal(rq.disabled,true);
      loss.checked=false;loss.onchange();
      assert.equal(foil.style.display,"none");
      assert(tan.disabled);
      await b.onclick();
      assert.equal(lastConfig.lossy,false);
      assert.equal(lastConfig.roughness_model,undefined);
      loss.checked=true;loss.onchange();
      assert.equal(foil.style.display,"flex");
      tan.value="0.015";
      kind.value="rtf";kind.onchange();
      assert.equal(law.value,"groisse");
      assert(!rq.disabled && rq.required);
      const old=calls;
      await b.onclick();
      assert.equal(calls,old);
      rq.value="0.6";
      await b.onclick();
      assert.equal(lastConfig.rq_um,0.6);
      assert.equal(lastConfig.roughness_model,"groisse");
      assert.equal(lastConfig.loss_tangent,0.015);
      assert.equal(lastConfig.roughness,undefined);
      kind.value="standard_ed";kind.onchange();
      await b.onclick();
      assert.equal(lastConfig.roughness,"standard_ed");
      assert.equal(lastConfig.rq_um,undefined);
    }
    if(action==="netlist") assert.equal(download,"channels.zip");
  }
  const picker=host.child.querySelector('.si-net-picker');
  const requests=calls;
  picker.onchange();
  await new Promise(resolve=>setTimeout(resolve,5));
  assert.equal(calls, requests);
  hold=true;
  const study=buttons.find(b=>b.dataset.study==="xtalk");
  const pending=study.onclick();
  await new Promise(resolve=>setTimeout(resolve,5));
  const progress=host.child.querySelector('.si-progress');
  assert(progress.innerHTML.includes("13%") && progress.innerHTML.includes("取消"));
  progress.onclick({target:{closest:()=>true}});
  await pending;
  assert.equal(stops,1);
  assert(main.textContent.includes("已取消"));
  assert.equal(progress.style.display,"none");
  const second=study.onclick();
  await new Promise(resolve=>setTimeout(resolve,5));
  picker.onchange();
  await second;
  assert.equal(stops,2);
  assert(main.textContent.includes("网络已切换"));
})().catch(err=>{console.error(err);process.exitCode=1});
"""
    result = subprocess.run(
        [node, "-"],
        input=source + "\nconst samples=" + json.dumps(samples) + ";\n" + harness,
        text=True,
        encoding="utf8",
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
