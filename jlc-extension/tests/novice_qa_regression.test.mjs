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
      '独占文件锁状态',
      '使用 Git 提交版本',
      '版本管理 (Git)',
      '立即提交',
      '分支保护',
      '拦截合并',
      '2D 几何 Diff',
      '下载 SARIF 2.1.0',
      '下载 JUnit XML',
      '复制 PR 评审汇总',
      "activeProfileName: 'copperThickness1oz'",
      '回流测地距离',
      '智能频率提示',
      '正在一键扫描',
      '一键扫描全部电源轨',
      '一键放置到 PCB',
      '一键 DRC 剪枝应用',
      '智能填写 / 重新识别',
      '>工作电压 V_RWM',
      '负载 R_load',
      '源内阻 R_source',
      '原生 3D 导出 · 只读核对',
      '3D 模型 · 顶/背板图纸 · 1:1 尺寸预览',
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
        if (rel === 'js/term_help.js' && (phrase === '|Z11(f)|' || phrase === '|Z21(f)|')) continue;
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

  test('Sidebar (#edsRail) strictly preserves established layout with direct tool buttons and About footer', () => {
    const html = readSrc('html/shell_body.html');
    const doc = document.implementation.createHTMLDocument();
    doc.body.innerHTML = html;

    expect(doc.getElementById('btnRailTools')).toBeNull();
    expect(doc.getElementById('edsToolsPopover')).toBeNull();

    const navChildren = [...doc.querySelectorAll('#edsRail .eds-rail-nav > *')];
    const dividerIdx = navChildren.findIndex(el => el.classList.contains('eds-rail-divider'));
    expect(dividerIdx).toBe(5);
    expect(navChildren.slice(0, dividerIdx).map(el => el.getAttribute('data-ws'))).toEqual([
      'physics', 'review', 'signoff', 'versions', 'analytics',
    ]);
    expect(navChildren.slice(dividerIdx + 1).map(el => el.id)).toEqual([
      'btnRailGndReturn', 'btnRailTopology', 'btnRailSilkscreen', 'btnRailFilter',
    ]);
    expect(doc.querySelector('#edsRail [data-ws="signoff"] .eds-rail-label')?.textContent).toBe('签核');
    expect(doc.querySelector('#edsRail [data-ws="versions"]')?.getAttribute('aria-label')).toBe('版本管理');

    for (const id of ['btnRailGndReturn', 'btnRailTopology', 'btnRailSilkscreen', 'btnRailFilter', 'btnRailRules', 'btnRailAbout']) {
      expect(doc.getElementById(id)).not.toBeNull();
    }

    const shellChrome = readSrc('js/shell_chrome.js');
    expect(shellChrome).toContain("railNav.querySelector('.eds-rail-divider')");
    expect(shellChrome).toContain('railNav.insertBefore(el, divider)');
  });

  test('About (#aboutWorkbenchPanel) preserves established title without 机械导出 or 3-part slogan', () => {
    const html = readSrc('html/about_workbench.html');
    const doc = document.implementation.createHTMLDocument();
    doc.body.innerHTML = html;

    const panel = doc.getElementById('aboutWorkbenchPanel');
    expect(panel?.getAttribute('aria-label')).toBe('关于与板卡工具');
    expect(panel?.querySelector('h1')?.textContent?.trim()).toBe('关于');
    expect(html).not.toContain('机械导出');
    expect(html).not.toContain('3D 模型 · 顶/背板图纸 · 1:1 尺寸预览');
  });

  test('Settings masks repo/board paths by default and collapses watermark with exactly 2 independent switches', () => {
    const html = readSrc('html/shell_body.html');
    const doc = document.implementation.createHTMLDocument();
    doc.body.innerHTML = html;

    for (const [inputId, btnId] of [['cfgRepoRoot', 'btnToggleRepoMask'], ['cfgBoardPath', 'btnToggleBoardMask']]) {
      const el = doc.getElementById(inputId);
      const btn = doc.getElementById(btnId);
      expect(el?.classList.contains('eds-path-masked')).toBe(true);
      expect(el?.dataset.masked).toBe('1');
      expect(btn?.getAttribute('aria-pressed')).toBe('true');
      expect(btn?.getAttribute('title')).toMatch(/^显示/);
    }

    const wmDetails = doc.getElementById('cfgWatermarkDetails');
    expect(wmDetails?.tagName).toBe('DETAILS');
    expect(wmDetails?.hasAttribute('open')).toBe(false);
    expect(doc.getElementById('cfgWatermarkImageEnabled')?.getAttribute('type')).toBe('checkbox');
    expect(doc.getElementById('cfgWatermarkZeroWidthEnabled')?.getAttribute('type')).toBe('checkbox');
    expect(doc.getElementById('cfgWatermarkEnabled')).toBeNull();
    expect(doc.getElementById('cfgWatermarkClipboardEnabled')).toBeNull();
    expect(doc.getElementById('cfgPhysicsPanel')).not.toBeNull();
    expect(html).toContain('请求超时上限 (秒)');

    // Re-masking on close & reopen is enforced in shell_chrome.js
    const shellChrome = readSrc('js/shell_chrome.js');
    const closeIdx = shellChrome.indexOf('function closeConnectDrawer()');
    const closeBody = shellChrome.slice(closeIdx, closeIdx + 400);
    expect(closeBody).toContain("setupMaskedPathControl($('cfgRepoRoot'), $('btnToggleRepoMask'))");
    expect(closeBody).toContain("setupMaskedPathControl($('cfgBoardPath'), $('btnToggleBoardMask'))");
  });

  test('topology_workbench.html uses custom .topo-combo for 起点/终点 and has exactly 1 查找通路 button', () => {
    const html = readSrc('html/topology_workbench.html');
    const doc = document.implementation.createHTMLDocument();
    doc.body.innerHTML = html;

    expect(doc.querySelector('datalist')).toBeNull();
    const fromInput = doc.getElementById('topoFromSelect');
    const toInput = doc.getElementById('topoToSelect');
    const findBtns = [...doc.querySelectorAll('button')].filter(b => b.textContent?.trim() === '查找通路');

    expect(fromInput?.closest('.topo-combo')).not.toBeNull();
    expect(toInput?.closest('.topo-combo')).not.toBeNull();
    expect(findBtns).toHaveLength(1);
    expect(findBtns[0].id).toBe('btnTopoFind');
    expect(findBtns[0].classList.contains('btn-primary')).toBe(true);
  });

  test('Signoff single-check tooltips, S5 < S6 order, and Help context map have no 机械导出 leak', () => {
    const signoffJs = readSrc('js/ws_signoff.js');
    const dfmJs = readSrc('js/ws_signoff_dfm.js');
    const stdJs = readSrc('js/workspace_standard.js');
    const extLinksJs = readSrc('js/external_links.js');

    // All 4 single-check buttons carry data-check-tip and title
    expect(dfmJs).toContain('data-gate-run="padcheck" data-check-tip=');
    expect(dfmJs).toContain('data-gate-run="dfm" data-check-tip=');
    expect(signoffJs).toContain('id="btnSoCollision3d" data-check-tip=');
    expect(signoffJs).toContain('data-integrity-open="margins" data-check-tip=');
    expect(stdJs).toContain("check.setAttribute('data-check-tip'");
    expect(stdJs).toContain("margins.setAttribute('data-check-tip'");

    // S5 (native_drc) precedes S6 (netcheck) in canonical display order
    expect(signoffJs).toContain("['integrity', 'bom_netlist', 'semantic_diff', 'physics', 'constraints', 'native_drc', 'netcheck']");

    // Help context map labels mechanical_export as 关于 (no 机械导出)
    expect(extLinksJs).not.toContain('机械导出');
    expect(extLinksJs).toContain("mechanical_export: { id: 'mechanical_export', label: '关于'");
  });

  test('about_panel_drawing_cutouts detects vertical USB-A as rotated rectangle instead of square', () => {
    const core = readSrc('js/core_utils.js');
    const geom = readSrc('js/about_geometry_utils.js');
    const lib = readSrc('js/about_panel_drawing_library.js');
    const cut = readSrc('js/about_panel_drawing_cutouts.js');
    const { AboutPanelDrawingCutouts } = new Function(
      core + '\n' + geom + '\n' + lib + '\n' + cut + '\nreturn { AboutPanelDrawingCutouts };',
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
});
