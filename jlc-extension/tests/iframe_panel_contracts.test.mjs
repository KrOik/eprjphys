// @vitest-environment node
import { readFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const EXT_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const SRC_DIR = path.join(EXT_DIR, 'iframe/src');
const IFRAME_HTML = path.join(EXT_DIR, 'iframe/index.html');
const DIST_INDEX_JS = path.join(EXT_DIR, 'dist/index.js');
const TASK_MODULE_JS = path.join(EXT_DIR, 'task_module.js');
const HOT_UPDATE_JS = path.join(EXT_DIR, 'hot_update.js');

function readText(filePath) {
  return readFileSync(filePath, 'utf8');
}

function getAssembledIframeHtml() {
  return readText(IFRAME_HTML);
}

describe('assembled iframe panel and extension source contracts', () => {
  it('contains GND workbench sidebar, hooks, and valid inline JS', () => {
    const html = getAssembledIframeHtml();
    for (const marker of [
      'data-tool-view="gnd_return"',
      'id="gndWorkbenchPanel"',
      'gnd-standalone-active',
      'const GndCharts',
      'const GndWorkbench',
      '/api/v1/gnd-return/identify',
      '/api/v1/gnd-return/scan',
      '/api/v1/study/dc-via/preview',
      '/api/v1/study/return/preview',
      'btnDcViaStudy',
      'gndReturnPreviewStrip',
      'exportCsv',
    ]) {
      expect(html).toContain(marker);
    }

    const start = html.indexOf('<script>') + '<script>'.length;
    const end = html.lastIndexOf('</script>');
    expect(start).toBeGreaterThan('<script>'.length);
    expect(end).toBeGreaterThan(start);
    const jsCode = html.slice(start, end);
    expect(() => new vm.Script(jsCode, { filename: 'iframe_inline.js' })).not.toThrow();
  });

  it('includes large-project performance modal, hooks, and single progressive job', () => {
    const html = getAssembledIframeHtml();
    for (const token of [
      'id="edsPerfConfirmDialog"',
      'id="btnPerfDeferSolve"',
      'id="btnPerfConfirm95"',
      'id="perfModeStatusPill"',
      'PerformanceGuard',
      'confirmBeforeSolve',
      'assessLargeProject',
      'showModal',
      'performance_mode',
      'id="cfgPerfModeEnabled"',
      '<span>开启性能模式</span>',
      '开启性能模式警告',
      '高 CPU 与高内存占用',
    ]) {
      expect(html).toContain(token);
    }
    expect(html).not.toContain('id="cfgPerfModeEnabled" type="checkbox" checked');
    expect(html).not.toContain('性能模式 95%');
    expect(html).not.toContain('全力全量 95%');
    expect(html).not.toContain('95%');

    const confirmCalls = html.match(/PerformanceGuard\.confirmBeforeSolve\s*\(/g) || [];
    expect(confirmCalls.length).toBeGreaterThanOrEqual(8);

    const analysisJs = readText(path.join(SRC_DIR, 'js/physics_analysis.js'));
    expect(analysisJs.split('await ProgressiveRunner.run(').length - 1).toBe(1);
    expect(analysisJs).toContain("endpoint: '/api/v1/analyze'");
    expect(analysisJs).not.toContain('skip_board_audits: true');
    expect(analysisJs).not.toContain('phase1Rendered');
    expect(analysisJs).toContain('preserveInspectState: true');
    expect(analysisJs).toContain('applyAnalysisDelta(delta, progress)');
    expect(analysisJs).toContain('BOARD_TOKEN_NOT_FOUND');
  });

  it('enforces v03 impedance tab, parse warnings, widen_trace, offline invariants, and clean copy', () => {
    const html = getAssembledIframeHtml();
    expect(html).toContain('data-rtab="impedance"');
    expect(html).toContain('id="tabCntImpedance"');
    expect(html).toContain('阻抗与差分');
    for (const token of [
      'single_ended_checks',
      'diff_pair_checks',
      'worst_point_mm',
      'renderImpedanceTab',
      'updateImpedanceTabBadge',
      'id="parseWarningsBar"',
      'id="parseWarningsList"',
      'id="parseWarningsCount"',
      'id="btnParseWarningsDismiss"',
      'id="btnParseWarningsToggle"',
      "setParseWarnings('inspect', data.parse_warnings)",
      "setParseWarnings('analyze'",
      "'<li>' + escapeHtml(w) + '</li>'",
      'widen_trace',
    ]) {
      expect(html).toContain(token);
    }

    const taskModuleText = readText(TASK_MODULE_JS);
    expect(taskModuleText).toContain('eda.pcb_PrimitiveLine.getAll');
    expect(taskModuleText).toContain('eda.pcb_PrimitiveLine.modify');
    expect(taskModuleText).toContain('applyWidenTracePatch');

    for (const tab of ['overview', 'rails', 'hotspots', 'vias', 'splits', 'patches']) {
      expect(html).toContain(`data-rtab="${tab}"`);
    }
    for (const elemId of ['tabCntOverview', 'tabCntRails', 'btnApplyTransaction', 'btnWhatIf']) {
      expect(html).toContain(elemId);
    }

    // Zero external runtime resource loads (offline bundle invariant)
    const extTags = html.match(/<(?:script|link|img|iframe)\b[^>]*(?:src|href)=["'](https?:\/\/[^"']+)["']/gi) || [];
    expect(extTags).toEqual([]);
    expect(html).not.toMatch(/@import\s+url\(["']?https?:\/\//i);
    expect(html).not.toContain('window.parent.eda');

    // UI copy has no raw backend jargon
    const shellHtml = readText(path.join(SRC_DIR, 'html/shell_body.html'));
    for (const token of ['repo_root', 'board_path', 'TTL']) {
      expect(shellHtml).not.toContain(token);
    }

    const bridgeJs = readText(path.join(SRC_DIR, 'js/bridge_client.js'));
    expect(bridgeJs).not.toContain('(HTTP 409)');
    expect(bridgeJs).toContain("'CONFLICT_409'");

    const widenJs = readText(path.join(SRC_DIR, 'js/physics_widen.js'));
    const labelsBlock = widenJs.split('const WIDEN_SKIP_REASON_LABELS = {')[1].split('};')[0];
    for (const apiName of [
      'pcb_PrimitiveLine',
      'pcb_PrimitiveArc',
      'pcb_PrimitiveVia',
      'pcb_PrimitiveFill',
      'pcb_MathPolygon',
    ]) {
      expect(labelsBlock).not.toContain(apiName);
    }

    const manifestJs = readText(path.join(SRC_DIR, 'js/manifest_rules_views.js'));
    expect(manifestJs).not.toContain('新CI 调用名称');
    expect(manifestJs).not.toContain('CI 调用名称无效');
    expect(manifestJs).toContain('请输入新的检查方案名称');

    const signoffJs = readText(path.join(SRC_DIR, 'js/ws_signoff.js'));
    const shortTitlesBlock = signoffJs.split('const STAGE_SHORT_TITLES = {')[1].split('};')[0];
    for (const prefix of ["'S0 ", "'S1 ", "'S2 ", "'S3 ", "'S4 ", "'S5 ", "'S6 "]) {
      expect(shortTitlesBlock).not.toContain(prefix);
    }
    expect(signoffJs).toContain("'工程文件格式异常'");
    expect(signoffJs).toContain("'自定义检查规则'");
  });

  it('enforces Phase 2 bridge routes, UI controls, and standalone JS syntax', () => {
    const html = getAssembledIframeHtml();
    expect(html).toContain('__EPRJPHYS_BUILD_STAMP__');
    for (const route of [
      '/api/v1/inspect',
      '/api/v1/analyze',
      '/api/v1/what-if',
      '/api/v1/recheck',
      '/api/v1/report/comparison',
      '/api/v1/scan-rails',
      '/api/v1/intent',
    ]) {
      expect(html).toContain(route);
    }
    for (const token of [
      'sink_currents',
      'sink_weights',
      'device_powers_w',
      'include_loop_gnd',
      'roi_zoom',
      'candidate_vias',
      'before_board_token',
      'applied_patches',
      'overloaded_vias_count',
      'loop_drop_mv',
      'btnWhatIf',
      'btnExportComparisonHtml',
      'btnExportComparisonHtmlTop',
      'btnIntentToggle',
      'intentDrawer',
      'secRoleEditor',
      'secDevicePower',
      'btnLoadIntent',
      'btnSaveIntent',
      'btnResetIntent',
      'btnAddDeviceRow',
      'intentDirtyTag',
      'chkLoopGnd',
      'chkRoiZoom',
      'btnScanRails',
      'data-rtab="rails"',
      'tabCntRails',
      'chkShowPatchOverlay',
      'canvasTooltip',
      'runPostPatchAutoRecheck',
      'hitTestCanvasPatch',
      'showCanvasPatchTooltip',
    ]) {
      expect(html).toContain(token);
    }
    expect(html).not.toContain('load_weights');

    // Validate standalone extension JS files with node --check
    for (const jsFile of [DIST_INDEX_JS, TASK_MODULE_JS, HOT_UPDATE_JS]) {
      expect(() => execFileSync(process.execPath, ['--check', jsFile], { stdio: 'pipe' })).not.toThrow();
    }
  });
});
