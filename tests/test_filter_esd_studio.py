"""Tests for Filter Calculator & Port ESD Protection Studio and global window/zoom wiring."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = REPO_ROOT / "jlc-extension"
FILTER_CALC_JS = EXT_DIR / "iframe" / "src" / "js" / "filter_esd_calc.js"
FILTER_WORKBENCH_JS = EXT_DIR / "iframe" / "src" / "js" / "filter_workbench.js"
FILTER_WORKBENCH_HTML = EXT_DIR / "iframe" / "src" / "html" / "filter_workbench.html"
FILTER_WORKBENCH_CSS = EXT_DIR / "iframe" / "src" / "css" / "filter_workbench.css"
INDEX_HTML = EXT_DIR / "iframe" / "index.html"
DIST_INDEX_JS = EXT_DIR / "dist" / "index.js"

_FILTER_CALC_HARNESS = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const code = fs.readFileSync(process.argv[2], 'utf8');
const ctx = vm.createContext({
  Date, JSON, Math, Number, String, Map, Set, Object, Array, RegExp, Error, TypeError,
});
vm.runInContext(code + '\n;globalThis.__calc = FilterEsdCalc;', ctx);
const calc = ctx.__calc;

assert.ok(calc && typeof calc === 'object', 'FilterEsdCalc must be defined');
assert.ok(Array.isArray(calc.FILTER_PRESETS) && calc.FILTER_PRESETS.length >= 10);
assert.ok(Array.isArray(calc.PORT_PRESETS) && calc.PORT_PRESETS.length >= 6);
assert.equal(typeof calc.computeFilter, 'function');
assert.equal(typeof calc.solveComponentFromTarget, 'function');
assert.equal(typeof calc.recommendPortProtection, 'function');
assert.equal(typeof calc.detectBoardExternalPorts, 'function');

function nearestMagDb(bodePoints, targetHz) {
  let best = null;
  let bestErr = Infinity;
  for (const pt of bodePoints) {
    const err = Math.abs(Math.log10(pt.fHz) - Math.log10(targetHz));
    if (err < bestErr) {
      bestErr = err;
      best = pt;
    }
  }
  return best ? best.magDb : NaN;
}

// 1) 50 Hz Twin-T notch filter: deep notch (< -20 dB) at 50 Hz, passband (> -3 dB) at 5 & 500 Hz
const notchPreset = calc.FILTER_PRESETS.find((p) => p.id === 'notch_50hz');
assert.ok(notchPreset, 'missing notch_50hz preset');
const notchCfg = Object.assign(
  { topology: 'twin_t', r1Ohm: 31831, c1F: 100e-9 },
  notchPreset.cfg || notchPreset.params || {},
);
const notchRes = calc.computeFilter(notchCfg);
assert.ok(Array.isArray(notchRes.bodePoints) && notchRes.bodePoints.length >= 50);
const mag5 = nearestMagDb(notchRes.bodePoints, 5);
const mag50 = nearestMagDb(notchRes.bodePoints, 50);
const mag500 = nearestMagDb(notchRes.bodePoints, 500);
assert.ok(mag50 < -20, '50 Hz notch attenuation too shallow: ' + mag50 + ' dB');
assert.ok(mag5 > -3, '5 Hz passband attenuation too deep: ' + mag5 + ' dB');
assert.ok(mag500 > -3, '500 Hz passband attenuation too deep: ' + mag500 + ' dB');

// 2) 1-stage, 2-stage (coupled ladder), and 3-stage RC filters
const rc1 = calc.computeFilter({ topology: 'rc1_lp', r1Ohm: 10e3, c1F: 100e-9 });
const rc2 = calc.computeFilter({
  topology: 'rc2', r1Ohm: 10e3, c1F: 100e-9, r2Ohm: 10e3, c2F: 100e-9,
});
const rc3 = calc.computeFilter({
  topology: 'rc3',
  r1Ohm: 10e3, c1F: 100e-9,
  r2Ohm: 10e3, c2F: 100e-9,
  r3Ohm: 10e3, c3F: 100e-9,
});

for (const [label, res] of [['rc1_lp', rc1], ['rc2', rc2], ['rc3', rc3]]) {
  assert.ok(Number.isFinite(res.fcHz) && res.fcHz > 0, label + ' invalid fcHz: ' + res.fcHz);
  assert.ok(Number.isFinite(res.tauS) && res.tauS > 0, label + ' invalid tauS: ' + res.tauS);
  assert.ok(
    Number.isFinite(res.riseTime10_90S) && res.riseTime10_90S > 0,
    label + ' invalid riseTime10_90S',
  );
  assert.ok(
    Number.isFinite(res.settle12BitS) && res.settle12BitS > res.riseTime10_90S,
    label + ' invalid settle12BitS',
  );
  assert.ok(Array.isArray(res.stepPoints) && res.stepPoints.length >= 20, label + ' stepPoints');
}

// Coupled 2-stage RC ladder has lower cutoff than single stage and steeper rolloff
assert.ok(rc2.fcHz < rc1.fcHz, 'coupled rc2 fcHz should be < rc1 fcHz');
assert.ok(rc3.fcHz < rc2.fcHz, 'coupled rc3 fcHz should be < rc2 fcHz');
assert.ok(
  Math.abs(rc2.rolloffDbDec) > Math.abs(rc1.rolloffDbDec),
  'rc2 rolloff should be steeper than rc1',
);
assert.ok(
  Math.abs(rc3.rolloffDbDec) > Math.abs(rc2.rolloffDbDec),
  'rc3 rolloff should be steeper than rc2',
);

// 3) LC & pi-CLC filters: resonance frequency, Q factor, peakingDb
const lcRes = calc.computeFilter({
  topology: 'lc', lH: 10e-6, c1F: 22e-6, rLoadOhm: 5,
});
const piClcRes = calc.computeFilter({
  topology: 'pi_clc', c1F: 10e-6, lH: 4.7e-6, c2F: 10e-6, rLoadOhm: 10,
});
for (const [label, res] of [['lc', lcRes], ['pi_clc', piClcRes]]) {
  const freq = res.f0Hz || res.fcHz;
  assert.ok(Number.isFinite(freq) && freq > 0, label + ' missing positive f0Hz/fcHz');
  assert.ok(Number.isFinite(res.qFactor) && res.qFactor > 0, label + ' invalid qFactor');
  assert.ok(Number.isFinite(res.peakingDb), label + ' invalid peakingDb');
}

// 4) Target frequency component solver
const solved = calc.solveComponentFromTarget('rc1_lp', 1000, 100e-9);
assert.ok(solved && typeof solved === 'object', 'solveComponentFromTarget must return object');

// 5) Port & ESD protection recommendations + search keywords
const cmc = portType => (
  calc.recommendPortProtection({portType, includeCmc: true}).auxKeywords[0].keywords
);
assert.match(cmc('eth_hdmi'),/HDMI/);
assert.doesNotMatch(cmc('eth_hdmi'),/USB/);
assert.match(cmc('usb2'),/USB/);
assert.match(cmc('can_rs485'),/CAN/);
function extractKeywordString(lcKeywords) {
  if (typeof lcKeywords === 'string') return lcKeywords;
  if (lcKeywords && typeof lcKeywords === 'object') {
    if (typeof lcKeywords.query === 'string') return lcKeywords.query;
    if (typeof lcKeywords.primary === 'string') return lcKeywords.primary;
    if (typeof lcKeywords.text === 'string') return lcKeywords.text;
    if (Array.isArray(lcKeywords.tokens)) return lcKeywords.tokens.join(' ');
    if (Array.isArray(lcKeywords)) return lcKeywords.join(' ');
  }
  return '';
}

for (const cfg of [
  {
    portType: 'usb2',
    workingVoltageV: 5,
    maxCapacitancePf: 0.5,
    channelCount: 4,
    bidirectional: true,
    esdLevelKv: 15,
  },
  {
    portType: 'can_rs485',
    workingVoltageV: 12,
    maxCapacitancePf: 15,
    channelCount: 2,
    bidirectional: true,
    esdLevelKv: 30,
  },
  {
    portType: 'battery_pack',
    workingVoltageV: 24,
    maxCapacitancePf: 100,
    channelCount: 1,
    bidirectional: false,
    esdLevelKv: 15,
  },
]) {
  const rec = calc.recommendPortProtection(cfg);
  assert.ok(
    Array.isArray(rec.recommendations) && rec.recommendations.length > 0,
    cfg.portType + ' recommendations empty',
  );
  const bannedMpns = [
    'TPD4E05U06', 'RCLAMP0524P', 'ESD5344D', 'USBLC6-2SC6', 'SRV05-4',
    'PESD5V0S1BL', 'SMBJ5.0A', 'SM712', 'DLW21HN900SQ2L',
  ];
  for (const item of rec.recommendations) {
    assert.ok(typeof item.pkg === 'string' && item.pkg.length > 0, cfg.portType + ' missing pkg');
    const serialized = JSON.stringify(item);
    for (const mpn of bannedMpns) {
      assert.ok(!serialized.includes(mpn), cfg.portType + ' leaked commercial MPN: ' + mpn);
    }
  }
  assert.ok(Array.isArray(rec.layoutTips) && rec.layoutTips.length > 0, cfg.portType + ' tips');
  const kwStr = extractKeywordString(rec.lcKeywords);
  assert.ok(
    kwStr.length > 4,
    cfg.portType + ' lcKeywords empty: ' + JSON.stringify(rec.lcKeywords),
  );
  const vStr = String(cfg.workingVoltageV);
  assert.ok(
    kwStr.includes(vStr + 'V') || kwStr.includes(vStr),
    cfg.portType + ' keywords should include voltage: ' + kwStr,
  );
  assert.ok(
    cfg.bidirectional ? kwStr.includes('双向') : kwStr.includes('单向'),
    cfg.portType + ' keywords should include direction: ' + kwStr,
  );
}

process.stdout.write(JSON.stringify({
  ok: true,
  notch50Db: Math.round(mag50 * 10) / 10,
  rc1FcHz: Math.round(rc1.fcHz * 10) / 10,
  rc2FcHz: Math.round(rc2.fcHz * 10) / 10,
  rc3FcHz: Math.round(rc3.fcHz * 10) / 10,
}) + '\n');
"""


def _run_node(tmp_path: Path, filename: str, script: str, *args: Path) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    harness = tmp_path / filename
    harness.write_text(script, encoding="utf-8")
    proc = subprocess.run(
        [node, str(harness), *(str(a) for a in args)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
    return json.loads(proc.stdout.strip())


@pytest.mark.node
def test_filter_esd_calc_engine(tmp_path: Path) -> None:
    result = _run_node(tmp_path, "filter_calc_harness.cjs", _FILTER_CALC_HARNESS, FILTER_CALC_JS)
    assert result["ok"] is True
    assert result["notch50Db"] < -20.0
    assert result["rc3FcHz"] < result["rc2FcHz"] < result["rc1FcHz"]


def test_assembled_iframe_filter_and_zoom_contract() -> None:
    html_text = INDEX_HTML.read_text(encoding="utf-8")
    for token in (
        'data-tool-view="filter"',
        "filterWorkbenchPanel",
        "FilterEsdCalc",
        "FilterWorkbench",
        "btnUiZoomIn",
        "btnUiZoomOut",
        "btnUiZoomReset",
    ):
        assert token in html_text, f"assembled iframe/index.html missing {token}"

    dist_js = DIST_INDEX_JS.read_text(encoding="utf-8")
    assert "resizable: true" in dist_js, "jlc-extension/dist/index.js must set resizable: true"


_CUSTOM_PRESET_HARNESS = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const calcCode = fs.readFileSync(process.argv[2], 'utf8');
const wbCode = fs.readFileSync(process.argv[3], 'utf8');

function makeElement(id, tag) {
  const listeners = {};
  const el = {
    id: id || '',
    tagName: (tag || 'DIV').toUpperCase(),
    value: '',
    textContent: '',
    innerHTML: '',
    title: '',
    hidden: false,
    checked: false,
    selectedIndex: 0,
    options: [],
    dataset: {},
    className: '',
    classList: {
      _set: new Set(),
      toggle(cls, flag) {
        if (flag === undefined) {
          if (this._set.has(cls)) this._set.delete(cls);
          else this._set.add(cls);
        } else if (flag) {
          this._set.add(cls);
        } else {
          this._set.delete(cls);
        }
      },
      remove(cls) { this._set.delete(cls); },
      contains(cls) { return this._set.has(cls); },
    },
    _attrs: {},
    setAttribute(k, v) { this._attrs[k] = String(v); },
    getAttribute(k) { return this._attrs[k] || null; },
    addEventListener(type, fn) {
      if (!listeners[type]) listeners[type] = [];
      listeners[type].push(fn);
    },
    dispatch(type, ev) {
      const list = listeners[type] || [];
      for (const fn of list) fn(ev || { target: el, preventDefault() {} });
    },
    focus() {},
    querySelectorAll() { return []; },
    closest() { return null; },
  };
  return el;
}

function createWorkbenchInstance(storageImpl) {
  const elements = new Map();
  const reg = (id, tag, extra) => {
    const el = makeElement(id, tag);
    if (extra) Object.assign(el, extra);
    elements.set(id, el);
    return el;
  };

  const paramKeys = ['r1', 'c1', 'r2', 'c2', 'r3', 'c3', 'l', 'rLoad'];
  const mainParamRows = paramKeys.map((k) => {
    const r = makeElement('', 'DIV');
    r.dataset = { param: k };
    return r;
  });
  const customParamRows = paramKeys.map((k) => {
    const r = makeElement('', 'DIV');
    r.dataset = { cparam: k };
    return r;
  });

  const panel = reg('filterWorkbenchPanel', 'SECTION');
  panel.querySelectorAll = (sel) => {
    if (sel === '.flt-param-row') return mainParamRows;
    if (sel === '.flt-custom-param-row') return customParamRows;
    return [];
  };

  // Register core workbench elements
  for (const [id, tag] of [
    ['fltStatusBar', 'DIV'],
    ['fltModes', 'DIV'],
    ['fltQuickPreset', 'SELECT'],
    ['fltTopMeta', 'DIV'],
    ['fltViewFilter', 'DIV'],
    ['fltViewEsd', 'DIV'],
    ['fltPresetGrid', 'DIV'],
    ['fltCustomCount', 'SPAN'],
    ['fltPortPresetGrid', 'DIV'],
    ['fltTopology', 'SELECT'],
    ['fltR1Label', 'LABEL'],
    ['fltR1Val', 'INPUT'], ['fltR1Unit', 'SELECT'],
    ['fltC1Val', 'INPUT'], ['fltC1Unit', 'SELECT'],
    ['fltR2Val', 'INPUT'], ['fltR2Unit', 'SELECT'],
    ['fltC2Val', 'INPUT'], ['fltC2Unit', 'SELECT'],
    ['fltR3Val', 'INPUT'], ['fltR3Unit', 'SELECT'],
    ['fltC3Val', 'INPUT'], ['fltC3Unit', 'SELECT'],
    ['fltLVal', 'INPUT'], ['fltLUnit', 'SELECT'],
    ['fltRLoadVal', 'INPUT'], ['fltRLoadUnit', 'SELECT'],
    ['fltKpiFcLabel', 'DIV'], ['fltKpiFc', 'DIV'], ['fltKpiTau', 'DIV'],
    ['fltKpiRise', 'DIV'], ['fltKpiSettle12', 'DIV'], ['fltKpiSlope', 'DIV'],
    ['fltKpiMeta', 'SPAN'], ['fltContextSummary', 'SPAN'], ['fltPeakWarn', 'DIV'],
    ['fltBodeChart', 'DIV'], ['fltStepChart', 'DIV'], ['fltSchematicHost', 'DIV'],
    ['fltSchCaption', 'SPAN'], ['fltBomList', 'DIV'],
    ['fltCustomModal', 'DIV'], ['fltCustomModalTitle', 'H3'],
    ['fltCustomForm', 'FORM'], ['fltCustomError', 'DIV'],
    ['fltCustomName', 'INPUT'], ['fltCustomTag', 'INPUT'], ['fltCustomDesc', 'INPUT'],
    ['fltCustomTopology', 'SELECT'], ['fltCustomR1Label', 'LABEL'],
    ['btnFltCustomFromCurrent', 'BUTTON'], ['btnFltCustomSave', 'BUTTON'],
    ['fltCustomR1Val', 'INPUT'], ['fltCustomR1Unit', 'SELECT'],
    ['fltCustomC1Val', 'INPUT'], ['fltCustomC1Unit', 'SELECT'],
    ['fltCustomR2Val', 'INPUT'], ['fltCustomR2Unit', 'SELECT'],
    ['fltCustomC2Val', 'INPUT'], ['fltCustomC2Unit', 'SELECT'],
    ['fltCustomR3Val', 'INPUT'], ['fltCustomR3Unit', 'SELECT'],
    ['fltCustomC3Val', 'INPUT'], ['fltCustomC3Unit', 'SELECT'],
    ['fltCustomLVal', 'INPUT'], ['fltCustomLUnit', 'SELECT'],
    ['fltCustomRLoadVal', 'INPUT'], ['fltCustomRLoadUnit', 'SELECT'],
    ['fltEsdRecList', 'DIV'], ['fltEsdTipsList', 'UL'], ['fltEsdSummaryTag', 'SPAN'],
    ['fltLcChips', 'DIV'], ['fltLcInput', 'INPUT'], ['fltAuxKeywords', 'DIV'],
    ['fltDetectedPortsList', 'DIV'],
  ]) {
    reg(id, tag);
  }
  elements.get('fltCustomModal').hidden = true;
  elements.get('fltCustomError').hidden = true;

  const $ = (id) => elements.get(id) || null;
  const escapeHtml = (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  const ctx = vm.createContext({
    Date, JSON, Math, Number, String, Map, Set, Object, Array, RegExp, Error, TypeError,
    setTimeout: () => 1,
    clearTimeout: () => {},
    $,
    escapeHtml,
    window: { localStorage: storageImpl },
    document: { querySelector: () => null },
  });
  vm.runInContext(
    calcCode + '\n' + wbCode
      + '\n;globalThis.__calc = FilterEsdCalc; globalThis.__wb = FilterWorkbench;',
    ctx,
  );
  ctx.__wb.bind();
  return { calc: ctx.__calc, wb: ctx.__wb, elements, mainParamRows, customParamRows };
}

// 1) Pure custom preset normalization & serialization tests
const store = new Map();
const mockStorage = {
  getItem(k) { return store.has(k) ? store.get(k) : null; },
  setItem(k, v) { store.set(k, String(v)); },
};

const inst1 = createWorkbenchInstance(mockStorage);
const calc = inst1.calc;

assert.equal(calc.normalizeCustomPreset({ name: '   ', topology: 'rc1_lp' }), null);
assert.equal(calc.normalizeCustomPreset({ name: 'bad topo', topology: 'nonexistent' }), null);
const normPi = calc.normalizeCustomPreset({
  name: '24V 电源 PI',
  tag: '电源滤波',
  topology: 'pi_clc',
  params: { c1: 10e-6, l: 22e-6, c2: 10e-6, rLoad: 12, r1: 0.15 },
});
assert.ok(normPi && normPi.isCustom === true);
assert.ok(normPi.id.startsWith('custom_'));
assert.equal(normPi.topology, 'pi_clc');
assert.equal(normPi.params.l, 22e-6);
assert.ok(normPi.desc.includes('CLC'));

assert.equal(calc.parseCustomPresets('not-json').length, 0);
assert.equal(calc.parseCustomPresets(calc.serializeCustomPresets([normPi, normPi])).length, 1);

// 2) Initial render includes "+ 自定义配置" card right after built-in presets
const gridHtml0 = inst1.elements.get('fltPresetGrid').innerHTML;
assert.ok(gridHtml0.includes('data-flt-add-custom="1"'), 'missing + custom preset button');
assert.ok(gridHtml0.includes('+ 自定义配置'), 'missing + 自定义配置 label');

// 3) Open modal & test dynamic topology parameter visibility
inst1.wb.openCustomModal(null);
assert.equal(inst1.elements.get('fltCustomModal').hidden, false);

const checkTopoFields = (topoId, expectedVisible, expectedR1Label) => {
  inst1.elements.get('fltCustomTopology').value = topoId;
  inst1.elements.get('fltCustomTopology').dispatch('change');
  const visible = inst1.customParamRows.filter((r) => !r.hidden).map((r) => r.dataset.cparam);
  assert.deepEqual(visible.sort(), expectedVisible.slice().sort(), 'fields mismatch for ' + topoId);
  if (expectedR1Label) {
    assert.equal(inst1.elements.get('fltCustomR1Label').textContent, expectedR1Label);
  }
};

checkTopoFields('rc1_lp', ['r1', 'c1'], 'R1');
checkTopoFields('rc3', ['r1', 'c1', 'r2', 'c2', 'r3', 'c3'], 'R1');
checkTopoFields('lc', ['l', 'c1', 'rLoad', 'r1'], '电感 DCR');
checkTopoFields('pi_clc', ['c1', 'l', 'c2', 'rLoad', 'r1'], '电感 DCR');
checkTopoFields('rl_lp', ['l', 'r1', 'c1', 'rLoad'], '磁珠等效 R');

// 4) Validation rejects empty name without throwing or closing modal
inst1.elements.get('fltCustomName').value = '   ';
inst1.elements.get('fltCustomForm').dispatch('submit');
assert.equal(inst1.elements.get('fltCustomModal').hidden, false);
assert.equal(inst1.elements.get('fltCustomError').hidden, false);

// 5) Add custom RC2 preset and verify grid, quick dropdown, and localStorage persistence
inst1.elements.get('fltCustomName').value = '1 kHz 音频二级低通';
inst1.elements.get('fltCustomTag').value = '模拟采样';
inst1.elements.get('fltCustomDesc').value = '音频 DAC 输出重构滤波';
inst1.elements.get('fltCustomTopology').value = 'rc2';
inst1.elements.get('fltCustomTopology').dispatch('change');
inst1.elements.get('fltCustomR1Val').value = '2.2';
inst1.elements.get('fltCustomR1Unit').value = '1000';
inst1.elements.get('fltCustomC1Val').value = '33';
inst1.elements.get('fltCustomC1Unit').value = '1e-9';
inst1.elements.get('fltCustomR2Val').value = '2.2';
inst1.elements.get('fltCustomR2Unit').value = '1000';
inst1.elements.get('fltCustomC2Val').value = '33';
inst1.elements.get('fltCustomC2Unit').value = '1e-9';
inst1.elements.get('fltCustomForm').dispatch('submit');

assert.equal(inst1.elements.get('fltCustomModal').hidden, true);
const addedList = inst1.wb.getCustomPresets();
assert.equal(addedList.length, 1);
const added = addedList[0];
assert.equal(added.name, '1 kHz 音频二级低通');
assert.equal(added.tag, '模拟采样');
assert.equal(added.topology, 'rc2');
assert.ok(Math.abs(added.params.r1 - 2200) < 1e-6);
assert.ok(Math.abs(added.params.c2 - 33e-9) < 1e-12);
const gridHtmlAfter = inst1.elements.get('fltPresetGrid').innerHTML;
assert.ok(gridHtmlAfter.includes(added.id));
assert.ok(gridHtmlAfter.includes('data-custom-edit="' + added.id + '"'));
assert.ok(gridHtmlAfter.includes('data-custom-del="' + added.id + '"'));
assert.ok(inst1.elements.get('fltQuickPreset').innerHTML.includes('optgroup label="自定义预设"'));
assert.ok(inst1.elements.get('fltQuickPreset').innerHTML.includes(added.id));
assert.equal(inst1.elements.get('fltCustomCount').textContent, '含 1 项自定义');

// 6) Edit custom preset in place
inst1.wb.openCustomModal(added.id);
assert.equal(inst1.elements.get('fltCustomModalTitle').textContent, '编辑自定义滤波预设');
inst1.elements.get('fltCustomName').value = '1 kHz 音频低通 v2';
inst1.elements.get('fltCustomForm').dispatch('submit');
assert.equal(inst1.wb.getCustomPresets().length, 1);
assert.equal(inst1.wb.getCustomPresets()[0].id, added.id);
assert.equal(inst1.wb.getCustomPresets()[0].name, '1 kHz 音频低通 v2');

// 7) Reload workbench with same localStorage -> custom preset restored, built-ins intact
const inst2 = createWorkbenchInstance(mockStorage);
assert.equal(inst2.wb.getCustomPresets().length, 1);
assert.equal(inst2.wb.getCustomPresets()[0].name, '1 kHz 音频低通 v2');
inst2.wb.applyFilterPreset('notch_50hz');
assert.equal(inst2.elements.get('fltTopology').value, 'twin_t');
inst2.wb.applyFilterPreset(added.id);
assert.equal(inst2.elements.get('fltTopology').value, 'rc2');

// 8) Delete custom preset -> removed from grid, dropdown, and localStorage
inst2.wb.deleteCustomPreset(added.id);
assert.equal(inst2.wb.getCustomPresets().length, 0);
assert.ok(!inst2.elements.get('fltPresetGrid').innerHTML.includes(added.id));
assert.ok(!inst2.elements.get('fltQuickPreset').innerHTML.includes(added.id));
assert.equal(inst2.elements.get('fltCustomCount').textContent, '');

// 9) Safe fallback when localStorage throws
const brokenStorage = {
  getItem() { throw new Error('SecurityError'); },
  setItem() { throw new Error('QuotaExceededError'); },
};
const inst3 = createWorkbenchInstance(brokenStorage);
assert.equal(inst3.wb.getCustomPresets().length, 0);
inst3.wb.openCustomModal(null);
inst3.elements.get('fltCustomName').value = '内存临时预设';
inst3.elements.get('fltCustomTopology').value = 'rc1_lp';
inst3.elements.get('fltCustomTopology').dispatch('change');
inst3.elements.get('fltCustomR1Val').value = '10';
inst3.elements.get('fltCustomR1Unit').value = '1000';
inst3.elements.get('fltCustomC1Val').value = '100';
inst3.elements.get('fltCustomC1Unit').value = '1e-9';
inst3.elements.get('fltCustomForm').dispatch('submit');
assert.equal(inst3.wb.getCustomPresets().length, 1);

process.stdout.write(JSON.stringify({ ok: true, addedId: added.id }) + '\n');
"""


@pytest.mark.node
def test_filter_custom_preset_flows_and_persistence(tmp_path: Path) -> None:
    result = _run_node(
        tmp_path,
        "filter_custom_preset_harness.cjs",
        _CUSTOM_PRESET_HARNESS,
        FILTER_CALC_JS,
        FILTER_WORKBENCH_JS,
    )
    assert result["ok"] is True
    assert str(result["addedId"]).startswith("custom_")


def test_filter_custom_preset_markup_and_styles() -> None:
    html_text = FILTER_WORKBENCH_HTML.read_text(encoding="utf-8")
    for token in (
        'id="fltCustomModal"',
        'id="fltCustomForm"',
        'id="fltCustomName"',
        'id="fltCustomTag"',
        'id="fltCustomTopology"',
        'id="btnFltCustomFromCurrent"',
        'id="btnFltCustomSave"',
        'data-cparam="r1"',
        'data-cparam="l"',
        "<h3>搜索关键词</h3>",
    ):
        assert token in html_text, f"filter_workbench.html missing {token}"

    for banned in ("LC 商城", "立创商城"):
        assert banned not in html_text, f"filter_workbench.html should not mention {banned}"
        assert banned not in FILTER_WORKBENCH_JS.read_text(encoding="utf-8"), (
            f"filter_workbench.js should not mention {banned}"
        )

    css_text = FILTER_WORKBENCH_CSS.read_text(encoding="utf-8")
    for token in (
        ".flt-preset-add",
        ".flt-preset-custom",
        ".flt-preset-actions",
        ".flt-modal",
        ".flt-modal-dialog",
    ):
        assert token in css_text, f"filter_workbench.css missing {token}"
