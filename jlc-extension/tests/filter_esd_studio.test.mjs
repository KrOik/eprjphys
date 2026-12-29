// @vitest-environment node
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const EXT_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const FILTER_CALC_JS = path.join(EXT_DIR, 'iframe/src/js/filter_esd_calc.js');
const FILTER_WORKBENCH_JS = path.join(EXT_DIR, 'iframe/src/js/filter_workbench.js');
const FILTER_WORKBENCH_HTML = path.join(EXT_DIR, 'iframe/src/html/filter_workbench.html');
const FILTER_WORKBENCH_CSS = path.join(EXT_DIR, 'iframe/src/css/filter_workbench.css');
const DIST_INDEX_JS = path.join(EXT_DIR, 'dist/index.js');

function loadFilterCalc() {
  const code = readFileSync(FILTER_CALC_JS, 'utf8');
  const ctx = vm.createContext({
    Date, JSON, Math, Number, String, Map, Set, Object, Array, RegExp, Error, TypeError,
  });
  vm.runInContext(`${code}\n;globalThis.__calc = FilterEsdCalc;`, ctx);
  return ctx.__calc;
}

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
  const calcCode = readFileSync(FILTER_CALC_JS, 'utf8');
  const wbCode = readFileSync(FILTER_WORKBENCH_JS, 'utf8');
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
    `${calcCode}\n${wbCode}\n;globalThis.__calc = FilterEsdCalc; globalThis.__wb = FilterWorkbench;`,
    ctx,
  );
  ctx.__wb.bind();
  return { calc: ctx.__calc, wb: ctx.__wb, elements, mainParamRows, customParamRows };
}

describe('Filter Calculator & Port ESD Protection Studio', () => {
  it('computes Twin-T notch, 1/2/3-stage RC, LC/pi-CLC, target solver, and port ESD keywords', () => {
    const calc = loadFilterCalc();

    expect(calc).toBeTruthy();
    expect(Array.isArray(calc.FILTER_PRESETS) && calc.FILTER_PRESETS.length >= 10).toBe(true);
    expect(Array.isArray(calc.PORT_PRESETS) && calc.PORT_PRESETS.length >= 6).toBe(true);
    expect(typeof calc.computeFilter).toBe('function');
    expect(typeof calc.solveComponentFromTarget).toBe('function');
    expect(typeof calc.recommendPortProtection).toBe('function');
    expect(typeof calc.detectBoardExternalPorts).toBe('function');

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

    // 1) 50 Hz Twin-T notch filter
    const notchPreset = calc.FILTER_PRESETS.find((p) => p.id === 'notch_50hz');
    expect(notchPreset).toBeTruthy();
    const notchCfg = Object.assign(
      { topology: 'twin_t', r1Ohm: 31831, c1F: 100e-9 },
      notchPreset.cfg || notchPreset.params || {},
    );
    const notchRes = calc.computeFilter(notchCfg);
    expect(notchRes.bodePoints.length).toBeGreaterThanOrEqual(50);
    const mag5 = nearestMagDb(notchRes.bodePoints, 5);
    const mag50 = nearestMagDb(notchRes.bodePoints, 50);
    const mag500 = nearestMagDb(notchRes.bodePoints, 500);
    expect(mag50).toBeLessThan(-20);
    expect(mag5).toBeGreaterThan(-3);
    expect(mag500).toBeGreaterThan(-3);

    // 2) 1-stage, 2-stage, 3-stage RC filters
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

    for (const res of [rc1, rc2, rc3]) {
      expect(Number.isFinite(res.fcHz) && res.fcHz > 0).toBe(true);
      expect(Number.isFinite(res.tauS) && res.tauS > 0).toBe(true);
      expect(Number.isFinite(res.riseTime10_90S) && res.riseTime10_90S > 0).toBe(true);
      expect(Number.isFinite(res.settle12BitS) && res.settle12BitS > res.riseTime10_90S).toBe(true);
      expect(res.stepPoints.length).toBeGreaterThanOrEqual(20);
    }

    expect(rc2.fcHz).toBeLessThan(rc1.fcHz);
    expect(rc3.fcHz).toBeLessThan(rc2.fcHz);
    expect(Math.abs(rc2.rolloffDbDec)).toBeGreaterThan(Math.abs(rc1.rolloffDbDec));
    expect(Math.abs(rc3.rolloffDbDec)).toBeGreaterThan(Math.abs(rc2.rolloffDbDec));

    // 3) LC & pi-CLC filters
    const lcRes = calc.computeFilter({
      topology: 'lc', lH: 10e-6, c1F: 22e-6, rLoadOhm: 5,
    });
    const piClcRes = calc.computeFilter({
      topology: 'pi_clc', c1F: 10e-6, lH: 4.7e-6, c2F: 10e-6, rLoadOhm: 10,
    });
    for (const res of [lcRes, piClcRes]) {
      const freq = res.f0Hz || res.fcHz;
      expect(Number.isFinite(freq) && freq > 0).toBe(true);
      expect(Number.isFinite(res.qFactor) && res.qFactor > 0).toBe(true);
      expect(Number.isFinite(res.peakingDb)).toBe(true);
    }

    // 4) Target frequency component solver
    const solved = calc.solveComponentFromTarget('rc1_lp', 1000, 100e-9);
    expect(solved && typeof solved === 'object').toBe(true);

    // 5) Port & ESD protection recommendations + search keywords
    const cmc = (portType) => (
      calc.recommendPortProtection({ portType, includeCmc: true }).auxKeywords[0].keywords
    );
    expect(cmc('eth_hdmi')).toMatch(/HDMI/);
    expect(cmc('eth_hdmi')).not.toMatch(/USB/);
    expect(cmc('usb2')).toMatch(/USB/);
    expect(cmc('can_rs485')).toMatch(/CAN/);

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

    const bannedMpns = [
      'TPD4E05U06', 'RCLAMP0524P', 'ESD5344D', 'USBLC6-2SC6', 'SRV05-4',
      'PESD5V0S1BL', 'SMBJ5.0A', 'SM712', 'DLW21HN900SQ2L',
    ];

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
      expect(rec.recommendations.length).toBeGreaterThan(0);
      for (const item of rec.recommendations) {
        expect(typeof item.pkg === 'string' && item.pkg.length > 0).toBe(true);
        const serialized = JSON.stringify(item);
        for (const mpn of bannedMpns) {
          expect(serialized).not.toContain(mpn);
        }
      }
      expect(rec.layoutTips.length).toBeGreaterThan(0);
      const kwStr = extractKeywordString(rec.lcKeywords);
      expect(kwStr.length).toBeGreaterThan(4);
      const vStr = String(cfg.workingVoltageV);
      expect(kwStr.includes(`${vStr}V`) || kwStr.includes(vStr)).toBe(true);
      expect(kwStr).toContain(cfg.bidirectional ? '双向' : '单向');
    }
  });

  it('keeps default TVS candidates within preset electrical bounds', () => {
    const calc = loadFilterCalc();

    for (const [portType, part, vrwm, cap, defaultCap, bidirectional, channels] of [
      ['can_rs485', 'ESD2CAN24-Q1', 24, 5, 15, true, 2],
      ['dc_power_vbus', 'D12V0H1U2LP', 12, 95, 100, false, 1],
      ['battery_pack', 'PESD5V0L1ULS', 5.5, 100, 100, false, 1],
    ]) {
      const result = calc.recommendPortProtection({ portType });
      expect(result.config.workingVoltageV).toBe(portType === 'battery_pack' ? 5 : vrwm);
      expect(result.config.maxCapacitancePf).toBe(defaultCap);
      expect(result.config.esdLevelKv).toBe(30);
      expect(result.config.bidirectional).toBe(bidirectional);
      expect(result.config.channelCount).toBe(channels);
      expect(result.hasMatchingTvs).toBe(true);

      const tvs = result.recommendations.find((rec) => rec.role === 'tvs');
      expect(tvs.part).toBe(part);
      expect(tvs.vrwm).toBe(`${vrwm} V`);
      expect(tvs.cjPf).toBe(`≤ ${cap} pF`);
      expect(tvs.datasheetRef && tvs.vcClamp.includes('8/20 µs')).toBe(true);
      expect(tvs.dynamicClampV).toBeNull();
      expect(result.recommendations.some((rec) => rec.role === 'auxiliary')).toBe(true);

      for (const tighter of [
        { maxCapacitancePf: cap - 0.01 },
        { esdLevelKv: 31 },
        { bidirectional: !bidirectional },
        { workingVoltageV: vrwm + 0.1 },
      ]) {
        expect(calc.recommendPortProtection({ portType, ...tighter }).hasMatchingTvs).toBe(false);
      }
    }

    const usb = (maxCapacitancePf) => calc.recommendPortProtection({
      portType: 'usb3_typec', maxCapacitancePf,
    });
    expect(usb(0.42).recommendations[0].cjPf).toBe('≤ 0.42 pF');
    expect(usb(0.25).hasMatchingTvs).toBe(false);
  });

  it('supports custom preset CRUD, dynamic topology fields, persistence, and storage fallback', () => {
    const store = new Map();
    const mockStorage = {
      getItem(k) { return store.has(k) ? store.get(k) : null; },
      setItem(k, v) { store.set(k, String(v)); },
    };

    const inst1 = createWorkbenchInstance(mockStorage);
    const { calc } = inst1;

    expect(calc.normalizeCustomPreset({ name: '   ', topology: 'rc1_lp' })).toBeNull();
    expect(calc.normalizeCustomPreset({ name: 'bad topo', topology: 'nonexistent' })).toBeNull();
    const normPi = calc.normalizeCustomPreset({
      name: '24V 电源 PI',
      tag: '电源滤波',
      topology: 'pi_clc',
      params: { c1: 10e-6, l: 22e-6, c2: 10e-6, rLoad: 12, r1: 0.15 },
    });
    expect(normPi && normPi.isCustom).toBe(true);
    expect(normPi.id.startsWith('custom_')).toBe(true);
    expect(normPi.topology).toBe('pi_clc');
    expect(normPi.params.l).toBe(22e-6);
    expect(normPi.desc).toContain('CLC');

    expect(calc.parseCustomPresets('not-json')).toHaveLength(0);
    expect(calc.parseCustomPresets(calc.serializeCustomPresets([normPi, normPi]))).toHaveLength(1);

    const gridHtml0 = inst1.elements.get('fltPresetGrid').innerHTML;
    expect(gridHtml0).toContain('data-flt-add-custom="1"');
    expect(gridHtml0).toContain('+ 自定义配置');

    inst1.wb.openCustomModal(null);
    expect(inst1.elements.get('fltCustomModal').hidden).toBe(false);

    const checkTopoFields = (topoId, expectedVisible, expectedR1Label) => {
      inst1.elements.get('fltCustomTopology').value = topoId;
      inst1.elements.get('fltCustomTopology').dispatch('change');
      const visible = inst1.customParamRows.filter((r) => !r.hidden).map((r) => r.dataset.cparam);
      expect(visible.sort()).toEqual(expectedVisible.slice().sort());
      if (expectedR1Label) {
        expect(inst1.elements.get('fltCustomR1Label').textContent).toBe(expectedR1Label);
      }
    };

    checkTopoFields('rc1_lp', ['r1', 'c1'], 'R1');
    checkTopoFields('rc3', ['r1', 'c1', 'r2', 'c2', 'r3', 'c3'], 'R1');
    checkTopoFields('lc', ['l', 'c1', 'rLoad', 'r1'], '电感 DCR');
    checkTopoFields('pi_clc', ['c1', 'l', 'c2', 'rLoad', 'r1'], '电感 DCR');
    checkTopoFields('rl_lp', ['l', 'r1', 'c1', 'rLoad'], '磁珠等效 R');

    // Validation rejects empty name
    inst1.elements.get('fltCustomName').value = '   ';
    inst1.elements.get('fltCustomForm').dispatch('submit');
    expect(inst1.elements.get('fltCustomModal').hidden).toBe(false);
    expect(inst1.elements.get('fltCustomError').hidden).toBe(false);

    // Add custom RC2 preset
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

    expect(inst1.elements.get('fltCustomModal').hidden).toBe(true);
    const addedList = inst1.wb.getCustomPresets();
    expect(addedList).toHaveLength(1);
    const added = addedList[0];
    expect(added.id.startsWith('custom_')).toBe(true);
    expect(added.name).toBe('1 kHz 音频二级低通');
    expect(added.tag).toBe('模拟采样');
    expect(added.topology).toBe('rc2');
    expect(Math.abs(added.params.r1 - 2200)).toBeLessThan(1e-6);
    expect(Math.abs(added.params.c2 - 33e-9)).toBeLessThan(1e-12);
    const gridHtmlAfter = inst1.elements.get('fltPresetGrid').innerHTML;
    expect(gridHtmlAfter).toContain(added.id);
    expect(gridHtmlAfter).toContain(`data-custom-edit="${added.id}"`);
    expect(gridHtmlAfter).toContain(`data-custom-del="${added.id}"`);
    expect(inst1.elements.get('fltQuickPreset').innerHTML).toContain('optgroup label="自定义预设"');
    expect(inst1.elements.get('fltQuickPreset').innerHTML).toContain(added.id);
    expect(inst1.elements.get('fltCustomCount').textContent).toBe('含 1 项自定义');

    // Edit custom preset in place
    inst1.wb.openCustomModal(added.id);
    expect(inst1.elements.get('fltCustomModalTitle').textContent).toBe('编辑自定义滤波预设');
    inst1.elements.get('fltCustomName').value = '1 kHz 音频低通 v2';
    inst1.elements.get('fltCustomForm').dispatch('submit');
    expect(inst1.wb.getCustomPresets()).toHaveLength(1);
    expect(inst1.wb.getCustomPresets()[0].id).toBe(added.id);
    expect(inst1.wb.getCustomPresets()[0].name).toBe('1 kHz 音频低通 v2');

    // Reload workbench with same localStorage
    const inst2 = createWorkbenchInstance(mockStorage);
    expect(inst2.wb.getCustomPresets()).toHaveLength(1);
    expect(inst2.wb.getCustomPresets()[0].name).toBe('1 kHz 音频低通 v2');
    inst2.wb.applyFilterPreset('notch_50hz');
    expect(inst2.elements.get('fltTopology').value).toBe('twin_t');
    inst2.wb.applyFilterPreset(added.id);
    expect(inst2.elements.get('fltTopology').value).toBe('rc2');

    // Delete custom preset
    inst2.wb.deleteCustomPreset(added.id);
    expect(inst2.wb.getCustomPresets()).toHaveLength(0);
    expect(inst2.elements.get('fltPresetGrid').innerHTML).not.toContain(added.id);
    expect(inst2.elements.get('fltQuickPreset').innerHTML).not.toContain(added.id);
    expect(inst2.elements.get('fltCustomCount').textContent).toBe('');

    // Safe fallback when localStorage throws
    const brokenStorage = {
      getItem() { throw new Error('SecurityError'); },
      setItem() { throw new Error('QuotaExceededError'); },
    };
    const inst3 = createWorkbenchInstance(brokenStorage);
    expect(inst3.wb.getCustomPresets()).toHaveLength(0);
    inst3.wb.openCustomModal(null);
    inst3.elements.get('fltCustomName').value = '内存临时预设';
    inst3.elements.get('fltCustomTopology').value = 'rc1_lp';
    inst3.elements.get('fltCustomTopology').dispatch('change');
    inst3.elements.get('fltCustomR1Val').value = '10';
    inst3.elements.get('fltCustomR1Unit').value = '1000';
    inst3.elements.get('fltCustomC1Val').value = '100';
    inst3.elements.get('fltCustomC1Unit').value = '1e-9';
    inst3.elements.get('fltCustomForm').dispatch('submit');
    expect(inst3.wb.getCustomPresets()).toHaveLength(1);
  });

  it('keeps filter workbench markup, styles, and resizable dist contract intact', () => {
    const htmlText = readFileSync(FILTER_WORKBENCH_HTML, 'utf8');
    for (const token of [
      'id="fltCustomModal"',
      'id="fltCustomForm"',
      'id="fltCustomName"',
      'id="fltCustomTag"',
      'id="fltCustomTopology"',
      'id="btnFltCustomFromCurrent"',
      'id="btnFltCustomSave"',
      'data-cparam="r1"',
      'data-cparam="l"',
      '<h3>搜索关键词</h3>',
    ]) {
      expect(htmlText).toContain(token);
    }

    const wbJs = readFileSync(FILTER_WORKBENCH_JS, 'utf8');
    for (const banned of ['LC 商城', '立创商城']) {
      expect(htmlText).not.toContain(banned);
      expect(wbJs).not.toContain(banned);
    }

    const cssText = readFileSync(FILTER_WORKBENCH_CSS, 'utf8');
    for (const token of [
      '.flt-preset-add',
      '.flt-preset-custom',
      '.flt-preset-actions',
      '.flt-modal',
      '.flt-modal-dialog',
    ]) {
      expect(cssText).toContain(token);
    }

    const distJs = readFileSync(DIST_INDEX_JS, 'utf8');
    expect(distJs).toContain('resizable: true');
  });
});
