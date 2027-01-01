import { readdirSync, readFileSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';
import { describe, expect, test } from 'vitest';

const SRC_ROOT = resolve(process.cwd(), 'iframe/src');
const readSrc = rel => readFileSync(join(SRC_ROOT, rel), 'utf8');

function walkFiles(dir, exts, out = []) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === 'vendor') continue;
      walkFiles(full, exts, out);
    } else if (exts.some(ext => entry.name.endsWith(ext))) {
      out.push(full);
    }
  }
  return out;
}

describe('Novice-Engineer QA permanent regression suite', () => {
  test('copy & jargon ban scan across jlc-extension/iframe/src HTML and JS', () => {
    const files = walkFiles(SRC_ROOT, ['.html', '.js']);
    expect(files.length).toBeGreaterThan(20);

    const bannedPhrases = [
      '1 A 归一化铜路试算',
      '归一化铜路试算',
      '归一化试算',
      'HEAD (未提交)',
      '对比 HEAD',
      '与 HEAD 对比',
      '二进制文件锁',
      '使用 Git 提交版本',
      '立即提交',
      '分支保护',
      '拦截合并',
      "activeProfileName: 'copperThickness1oz'",
      '回流测地距离',
      '智能频率提示',
      '正在一键扫描',
      '一键放置到 PCB',
      '一键 DRC 剪枝应用',
      '>工作电压 V_RWM',
      '负载 R_load',
      '源内阻 R_source',
      '原生 3D 导出 · 只读核对',
      '流水线阶段 · 分级签核判定 · 阻断项定位',
      'Windows 静默启动器未连接错误输出时',
      '参数映射：工程目录 → repo_root',
      '|Z11(f)|',
      '|Z21(f)|',
      't_r扫描',
      'I_pk(A)',
      'f_sw(MHz)',
      't_r(ns)',
    ];

    const hits = [];
    for (const file of files) {
      const content = readFileSync(file, 'utf8');
      const rel = relative(SRC_ROOT, file).replace(/\\/g, '/');
      for (const phrase of bannedPhrases) {
        // Allow explanatory glossary definitions in term_help.js
        if (rel === 'js/term_help.js' && (phrase === '|Z11(f)|' || phrase === '|Z21(f)|')) continue;
        // Allow comments (lines starting with //)
        const lines = content.split(/\r?\n/);
        for (let i = 0; i < lines.length; i += 1) {
          const line = lines[i];
          if (line.trim().startsWith('//')) continue;
          if (line.includes(phrase)) {
            hits.push(`${rel}:${i + 1} contains banned phrase "${phrase}"`);
          }
        }
      }
    }
    expect(hits).toEqual([]);
  });

  test('topology_workbench.html uses custom .topo-combo for 起点/终点 and primary btn for 查找通路', () => {
    const html = readSrc('html/topology_workbench.html');
    const doc = document.implementation.createHTMLDocument();
    doc.body.innerHTML = html;

    expect(doc.querySelector('datalist')).toBeNull();
    const fromInput = doc.getElementById('topoFromSelect');
    const toInput = doc.getElementById('topoToSelect');
    const findBtn = doc.getElementById('btnTopoFind');

    expect(fromInput?.tagName).toBe('INPUT');
    expect(toInput?.tagName).toBe('INPUT');
    expect(fromInput?.getAttribute('list')).toBeNull();
    expect(toInput?.getAttribute('list')).toBeNull();
    expect(fromInput?.closest('.topo-combo')).not.toBeNull();
    expect(toInput?.closest('.topo-combo')).not.toBeNull();
    expect(findBtn?.classList.contains('btn-primary')).toBe(true);
    expect(findBtn?.textContent?.trim()).toBe('查找通路');
  });

  test('shell_body.html masks repo/board paths by default and splits watermark into two independent switches', () => {
    const html = readSrc('html/shell_body.html');
    const doc = document.implementation.createHTMLDocument();
    doc.body.innerHTML = html;

    for (const id of ['cfgRepoRoot', 'cfgBoardPath']) {
      const el = doc.getElementById(id);
      expect(el).not.toBeNull();
      expect(el.classList.contains('eds-path-masked')).toBe(true);
      expect(el.dataset.masked).toBe('1');
    }

    expect(doc.getElementById('cfgWatermarkImageEnabled')?.getAttribute('type')).toBe('checkbox');
    expect(doc.getElementById('cfgWatermarkZeroWidthEnabled')?.getAttribute('type')).toBe('checkbox');
    expect(doc.getElementById('cfgWatermarkEnabled')).toBeNull();
  });

  test('ws_signoff orders S5 before S6 in both overview and flow guide and provides tooltips on all 4 single checks', () => {
    const signoffSrc = readSrc('js/ws_signoff.js');
    const dfmSrc = readSrc('js/ws_signoff_dfm.js');
    const wsStdSrc = readSrc('js/workspace_standard.js');

    // S5 precedes S6 in PROGRESS_STAGES and PIPELINE_FLOW_STEPS
    const progStart = signoffSrc.indexOf('const PROGRESS_STAGES = [');
    const progEnd = signoffSrc.indexOf('];', progStart);
    const progBlock = signoffSrc.slice(progStart, progEnd);
    expect(progBlock.indexOf('S5:native_drc')).toBeGreaterThan(-1);
    expect(progBlock.indexOf('S6:netcheck')).toBeGreaterThan(progBlock.indexOf('S5:native_drc'));

    const flowStart = signoffSrc.indexOf('const PIPELINE_FLOW_STEPS = [');
    const flowEnd = signoffSrc.indexOf('];', flowStart);
    const flowBlock = signoffSrc.slice(flowStart, flowEnd);
    expect(flowBlock.indexOf("code: 'S5'")).toBeGreaterThan(-1);
    expect(flowBlock.indexOf("code: 'S6'")).toBeGreaterThan(flowBlock.indexOf("code: 'S5'"));

    // All 4 single-check buttons carry data-check-tip and title
    const dfmMod = new Function(dfmSrc + '\nreturn WsSignoffDfm;')();
    const gatesHtml = dfmMod.renderGeometryGates({
      state: { boardToken: 'tok1', vcs: {} },
      escapeHtml: s => String(s ?? ''),
      $: () => null,
    });
    const doc = document.implementation.createHTMLDocument();
    doc.body.innerHTML = '<div id="wsPanelSignoff"><div class="so-root">' +
      '<button class="btn" type="button" data-integrity-open="margins">供电电压裕量分析</button>' +
      gatesHtml +
    '</div></div>';
    const stdMod = new Function(
      'document', 'window', '$', 'state', 'PhysicsPanel', 'Router', 'Bus', 'escapeHtml',
      wsStdSrc + '\nreturn WorkspaceLayout;',
    )(doc, window, id => doc.getElementById(id), { vcs: { ciReport: null } }, { standard: () => true }, { current: () => 'signoff' }, { on: () => {} }, s => String(s ?? ''));
    stdMod.mount('signoff', doc.getElementById('wsPanelSignoff'));

    const checkButtons = [
      doc.querySelector('[data-gate-run="padcheck"]'),
      doc.querySelector('[data-gate-run="dfm"]'),
      doc.getElementById('wbMargins'),
      doc.getElementById('wbCollision'),
    ];
    for (const btn of checkButtons) {
      expect(btn).not.toBeNull();
      expect(btn.getAttribute('data-check-tip')?.trim().length).toBeGreaterThan(10);
      expect(btn.getAttribute('title')?.trim().length).toBeGreaterThan(10);
    }
  });

  test('about_panel_drawing_cutouts detects vertical USB-A as rotated rectangle instead of square', () => {
    const layerUtils = "const LayerUtils = { classifyLayerKind: l => /bot|底层|b\\.cu/i.test(String(l||'')) ? 'bottom' : 'top', classifySideFromLayer: l => /bot|底层|b\\.cu/i.test(String(l||'')) ? 'bottom' : 'top' };";
    const geom = readSrc('js/about_geometry_utils.js');
    const lib = readSrc('js/about_panel_drawing_library.js');
    const cut = readSrc('js/about_panel_drawing_cutouts.js');
    const { AboutPanelDrawingCutouts } = new Function(
      layerUtils + '\n' + geom + '\n' + lib + '\n' + cut + '\nreturn { AboutPanelDrawingCutouts };',
    )();
    const model = AboutPanelDrawingCutouts.recognizeCutouts({
      board_name: 'Circular_56mm',
      bbox_mm: [0, 0, 56, 56],
      components: [
        { ref: 'USB1', footprint_name: 'USB-A-TH_AF180', value: 'USB-A 立式母座', layer: 'Top Layer', x: 28, y: 14, w: 14.4, h: 14.4, rotation: 0, estimatedHeightMm: 13.7 },
        { ref: 'USB2', footprint_name: 'USB-A-TH_AF180', value: 'USB-A 立式母座', layer: 'Top Layer', x: 42, y: 28, w: 14.4, h: 14.4, rotation: 90, estimatedHeightMm: 13.7 },
      ],
      pads: [],
    });
    const byRef = Object.fromEntries(model.cutouts.map(c => [c.ref, c]));
    expect(byRef.USB1.baseW).toBeGreaterThan(byRef.USB1.baseH);
    expect(byRef.USB2.baseH).toBeGreaterThan(byRef.USB2.baseW);
    expect(byRef.USB1.desc).toContain('USB-A 立式母座');
  });

  test('rules_config opens Rules modal, switches to 画布交互, closes and reopens with 0 errors', () => {
    const doc = document.implementation.createHTMLDocument();
    doc.body.innerHTML = readSrc('html/rules_modal.html');
    const byId = id => doc.getElementById(id);
    const api = new Function(
      'document', '$', 'EDS', 'TopologyStyles', 'escapeHtml', 'hasEda', 'ManifestRulesEditor',
      readSrc('js/rules_config.js') + '\nbindDesignRulesModal();\nreturn { openDesignRulesModal, closeDesignRulesModal };',
    )(doc, byId, new Proxy({ openOverlay: () => ({ close() {} }), closeOverlay() {}, attachTablist: () => null, FormField: ({ id, label, value, type, options, controlHtml }) => controlHtml || (type === 'select' ? `<select id="${id}">${(options||[]).map(o=>`<option value="${o.value??o}">${o.label??o}</option>`).join('')}</select>` : `<input id="${id}" type="${type||'text'}" value="${value??''}" />`) }, { get: (t, k) => (k in t ? t[k] : () => '') }), { normalize: () => ({}), preview() {} }, String, () => false, {
      isManifestNode: () => false,
      resetIntentDraftFromState() {},
      loadManifest() {},
      setActiveNode() {},
    });

    expect(() => api.openDesignRulesModal()).not.toThrow();
    expect(() => doc.querySelector('[data-ruletab="canvas"]').click()).not.toThrow();
    expect(byId('rulesProfileName')).toBeNull();
    expect(byId('rulesRulerUnitSelect')).toBeNull();
    expect(() => api.closeDesignRulesModal()).not.toThrow();
    expect(() => api.openDesignRulesModal()).not.toThrow();
    expect(byId('rulesProfileName')).toBeNull();
  });
});
