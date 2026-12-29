"""Unit tests for Signoff banner, severity copy, keepout locate, and QoR trend UI."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from eprjphys.vcs.metric_catalog import catalog_as_dict

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_JS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js"
SRC_CSS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "css"


def _run_node(script: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    proc = subprocess.run(
        [node, "-"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"Node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip())


@pytest.mark.node
def test_qor_requires_known_matching_conditions_for_physics_comparison() -> None:
    source = json.dumps(str(SRC_JS))
    built_in_catalog = json.dumps(catalog_as_dict(), ensure_ascii=False)
    script = rf"""
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const src = {source};
let analytics;
const commits = [{{ commit_id: '00000001' }}, {{ commit_id: '00000002' }}];
const state = {{ vcs: {{ initialized: true, repoRoot: '/qa', headCommit: commits[1], commits }} }};
const sandbox = {{
  BUILT_IN_METRIC_CATALOG: {built_in_catalog},
  state, document: {{}},
  escapeHtml: (value) => String(value ?? ''),
  edsNum: (value) => value == null || value === '' ? null : Number(value),
  Bus: {{ on() {{}}, emit() {{}} }},
  Router: {{ register(_key, mod) {{ analytics = mod; }} }},
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
for (const filename of ['store.js', 'components.js', 'ws_analytics.js']) {{
  vm.runInContext(fs.readFileSync(path.join(src, filename), 'utf8'), sandbox);
}}
const panel = {{ innerHTML: '', querySelector: () => null, querySelectorAll: () => [] }};
const ctx = {{ project: {{ connected: true }} }};
const render = (conditions) => {{
  state.vcs.ledger = commits.map((commit, i) => ({{
    ...commit, conditions_hash: conditions[i], metrics: {{ worst_ir_drop_mv: [8, 3][i], components: [4, 5][i] }},
  }}));
  analytics.render(panel, ctx);
  const inspector = analytics.renderInspector({{ ws: 'analytics', kind: 'metric', id: 'worst_ir_drop_mv' }});
  return {{ html: panel.innerHTML, inspector }};
}};
console.log(JSON.stringify({{
  matching: render(['cond-1', 'cond-1']),
  different: render(['cond-1', 'cond-2']),
  missing: render(['cond-1', null]),
  missingBoth: render([undefined, '  ']),
}}));
"""
    result = _run_node(script)
    assert 'eds-trend-line dir-improved' in result["matching"]["html"]
    assert '工况不一致' in result["different"]["html"]
    for key in ("missing", "missingBoth"):
        html = result[key]["html"]
        assert '缺少工况指纹' in html
        assert '工况未记录' in html
        assert 'eds-trend-line dir-improved' not in html
        assert '不可比' in html
        assert '工况未记录 · 趋势折线已断开' in result[key]["inspector"]
        counts = re.search(r'<tr data-metric-key="components"[^>]*>(.*?)</tr>', html)
        assert counts and '不可比' not in counts.group(1)


@pytest.mark.node
def test_signoff_s0_banner_and_finding_metadata() -> None:
    """S0 failure must not show green integrity-passed chip or placeholder finding text."""
    ws_signoff_path = json.dumps(str(SRC_JS / "ws_signoff.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const registered = {{}};
const sandbox = {{
  console,
  setTimeout,
  clearTimeout,
  document: {{
    addEventListener() {{}},
    querySelector() {{ return null; }},
  }},
  window: {{}},
  state: {{
    vcs: {{
      ciTarget: 'tapeout-signoff',
      ciBusy: false,
      ciReport: null,
      boardPath: 'DAPLINK.eprj',
      manifestTargets: {{}},
    }},
    filename: 'DAPLINK.eprj',
    boardToken: 'tok1',
  }},
  CHECK_TARGET_LABELS: {{ 'tapeout-signoff': '投板终审' }},
  selectedCheckStages: () => [
    'integrity', 'bom_netlist', 'semantic_diff', 'physics', 'constraints', 'native_drc',
  ],
  checkTargetLabel: (t) => t === 'tapeout-signoff' ? '投板终审' : String(t || ''),
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  formatLayerDisplay: (l) => String(l || ''),
  AppStore: {{
    selection: null,
    getRuleSpec: () => null,
    select(s) {{ this.selection = s; }},
  }},
  Bus: {{ on() {{}} }},
  EDS: {{
    VerdictBadge: (lvl, opts) =>
      '<span class="verdict-' + lvl + '">' + ((opts && opts.label) || lvl) + '</span>',
    StageCard: (d) =>
      '<div class="eds-stage-card" data-stage-id="' + d.stage_id + '">'
      + '<span class="eds-stage-id">' + d.stage_id + '</span></div>',
    MetricAtom: (o) => '<div class="eds-ma">' + (o.label || o.metricKey) + '=' + o.value + '</div>',
    InspectorSection: (t, b) => '<section><h4>' + t + '</h4>' + b + '</section>',
    TechDetails: (t, e) => '<details>' + t + '</details>',
    EmptyState: (o) => '<div class="empty">' + o.title + '</div>',
    formatOwnerShort: (s) => String(s || ''),
  }},
  Router: {{
    register(id, mod) {{ registered[id] = mod; }},
    current: () => 'signoff',
    refreshActive() {{}},
    updateToolbar() {{}},
    updateBadges() {{}},
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({ws_signoff_path}, 'utf8'), sandbox);

const ctx = {{
  board: {{ displayName: 'DAPLINK.eprj' }},
  revision: {{ sha: 'abc1234', dirty: false }},
}};

function makePanel() {{
  return {{
    innerHTML: '',
    querySelector: () => null,
    querySelectorAll: () => [],
  }};
}}

// Case 1: S0 fails with FORMAT_* findings carrying placeholder rule_name/headline
sandbox.state.vcs.ciReport = {{
  status: 'fail',
  target: 'tapeout-signoff',
  source_integrity_verified: true,
  stages: [
    {{
      id: 'S0:integrity',
      name: 'integrity',
      status: 'fail',
      executed: true,
      required: true,
      finding_count: 2,
    }},
  ],
  findings: [
    {{
      rule_id: 'FORMAT_JSON_LINE_INVALID',
      rule_name: '签核检查项',
      headline: '签核检查项',
      severity: 'error',
      stage: 'S0:integrity',
      message: 'Malformed JSON record in PCB file (PCB/1.epcb:42)',
      blocks_signoff: true,
    }},
    {{
      rule_id: 'FORMAT_MISSING_FIELD',
      rule_name: '签核检查项',
      headline: '签核检查项',
      severity: 'error',
      stage: 'S0:integrity',
      message: 'Missing required pad attribute (PCB/1.epcb:99)',
      blocks_signoff: true,
    }},
  ],
  waived_findings: [],
  signoff: {{ level: 'fail', stages_executed: 1, stages_total: 1, blocking_count: 2 }},
}};
const pFail = makePanel();
registered.signoff.render(pFail, ctx);

// Case 2: S0 passes with source_integrity_verified === true
sandbox.state.vcs.ciReport = {{
  status: 'pass',
  target: 'tapeout-signoff',
  source_integrity_verified: true,
  stages: [
    {{
      id: 'S0:integrity',
      name: 'integrity',
      status: 'pass',
      executed: true,
      required: true,
      finding_count: 0,
    }},
  ],
  findings: [],
  waived_findings: [],
  signoff: {{ level: 'full', stages_executed: 1, stages_total: 1, blocking_count: 0 }},
}};
const pPass = makePanel();
registered.signoff.render(pPass, ctx);

console.log(JSON.stringify({{ failHtml: pFail.innerHTML, passHtml: pPass.innerHTML }}));
"""
    res = _run_node(script)
    fail_html = res["failHtml"]
    pass_html = res["passHtml"]

    assert "完整性校验通过" not in fail_html
    assert "完整性校验未通过" in fail_html
    assert "FORMAT_JSON_LINE_INVALID" in fail_html
    assert "Malformed JSON record in PCB file" in fail_html
    assert "PCB/1.epcb:42" in fail_html
    assert "FORMAT_MISSING_FIELD" in fail_html
    assert "Missing required pad attribute" in fail_html
    assert "PCB/1.epcb:99" in fail_html
    assert "签核检查项" not in fail_html

    assert "完整性校验通过" not in pass_html
    assert "报告摘要哈希校验有效" in pass_html


@pytest.mark.node
def test_qor_trend_chart_five_fixes() -> None:
    """Check five QoR trend chart fixes across the store, components, analytics and CSS."""
    store_path = json.dumps(str(SRC_JS / "store.js"))
    components_path = json.dumps(str(SRC_JS / "components.js"))
    ws_analytics_path = json.dumps(str(SRC_JS / "ws_analytics.js"))
    built_in_catalog = json.dumps(catalog_as_dict(), ensure_ascii=False)

    script = f"""
const fs = require('fs');
const vm = require('vm');

const registered = {{}};
const listeners = new Map();
const sandbox = {{
  BUILT_IN_METRIC_CATALOG: {built_in_catalog},
  console,
  window: {{}},
  document: {{}},
  state: {{
    vcs: {{
      repoRoot: '/repo',
      initialized: true,
      headCommit: {{ commit_id: 'b81258a9999' }},
      commits: [
        {{ commit_id: '1000001aaaa', message: 'r1' }},
        {{ commit_id: '1000002aaaa', message: 'r2' }},
        {{ commit_id: '1000003aaaa', message: 'r3' }},
        {{ commit_id: '1000004aaaa', message: 'r4' }},
        {{ commit_id: '1000005aaaa', message: 'r5' }},
        {{ commit_id: '1000006aaaa', message: 'r6' }},
        {{ commit_id: '1000007aaaa', message: 'r7' }},
        {{ commit_id: '1000008aaaa', message: 'r8' }},
        {{ commit_id: '1000009aaaa', message: 'r9' }},
        {{ commit_id: 'b81258a9999', message: 'r10' }},
      ],
      tags: [],
      ledger: [
        {{ commit_id: '1000001aaaa', timestamp_utc: '2026-12-10T01:00:00Z',
          conditions_hash: 'c1', metrics: {{ worst_ir_drop_mv: 14.2,
          constraint_violations: 0, copper_layers: 2, return_path_delta: -31,
          diff_geometry_blocking: 1, diff_geometry_errors: 2,
          diff_geometry_warnings: 3 }} }},
        {{ commit_id: '1000002aaaa', timestamp_utc: '2026-12-10T02:00:00Z',
          conditions_hash: 'c2', metrics: {{ worst_ir_drop_mv: 13.8,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 2,
          diff_geometry_warnings: 3 }} }},
        {{ commit_id: '1000003aaaa', timestamp_utc: '2026-12-10T03:00:00Z',
          conditions_hash: 'c3', metrics: {{ worst_ir_drop_mv: 13.1,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 1,
          diff_geometry_warnings: 2 }} }},
        {{ commit_id: '1000004aaaa', timestamp_utc: '2026-12-10T04:00:00Z',
          conditions_hash: 'c4', metrics: {{ worst_ir_drop_mv: 12.6,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 1,
          diff_geometry_warnings: 2 }} }},
        {{ commit_id: '1000005aaaa', timestamp_utc: '2026-12-10T05:00:00Z',
          conditions_hash: 'c5', metrics: {{ worst_ir_drop_mv: 12.0,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 1,
          diff_geometry_warnings: 1 }} }},
        {{ commit_id: '1000006aaaa', timestamp_utc: '2026-12-10T06:00:00Z',
          conditions_hash: 'c6', metrics: {{ worst_ir_drop_mv: 11.7,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 0,
          diff_geometry_warnings: 1 }} }},
        {{ commit_id: '1000007aaaa', timestamp_utc: '2026-12-10T07:00:00Z',
          conditions_hash: 'c6', metrics: {{ worst_ir_drop_mv: 11.4,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 0,
          diff_geometry_warnings: 1 }} }},
        {{ commit_id: '1000008aaaa', timestamp_utc: '2026-12-10T08:00:00Z',
          conditions_hash: 'c6', metrics: {{ worst_ir_drop_mv: 11.1,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 0,
          diff_geometry_warnings: 0 }} }},
        {{ commit_id: '1000009aaaa', timestamp_utc: '2026-12-10T09:00:00Z',
          conditions_hash: 'c6', metrics: {{ worst_ir_drop_mv: 10.9,
          constraint_violations: 0, copper_layers: 2, return_path_delta: -5,
          diff_geometry_blocking: 0, diff_geometry_errors: 0,
          diff_geometry_warnings: 0 }} }},
        {{ commit_id: 'b81258a9999', timestamp_utc: '2026-12-10T10:00:00Z',
          conditions_hash: 'c6', metrics: {{ worst_ir_drop_mv: 10.6,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 0,
          diff_geometry_warnings: 0 }} }},
        {{ commit_id: 'b81258a9999', timestamp_utc: '2026-12-10T10:30:00Z',
          conditions_hash: 'c7', metrics: {{ worst_ir_drop_mv: 10.2,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 0,
          diff_geometry_warnings: 0 }} }},
      ],
    }},
  }},
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  vcsFormatShortTime: (ts) => String(ts || '').slice(5, 16).replace('T', ' '),
  Bus: {{
    on(ev, fn) {{
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    }},
    emit(ev, payload) {{
      (listeners.get(ev) || []).forEach((fn) => fn(payload));
    }},
  }},
  Router: {{
    register(id, mod) {{ registered[id] = mod; }},
    current: () => 'analytics',
    refreshActive() {{}},
  }},
}};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({store_path}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({components_path}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({ws_analytics_path}, 'utf8'), sandbox);

const ctx = {{ project: {{ connected: true }} }};
const filterBtns = [];
const panel = {{
  innerHTML: '',
  querySelector: () => null,
  querySelectorAll: (sel) => {{
    if (sel === '.wsa-filter-btn[data-cat]') return filterBtns;
    return [];
  }},
}};
sandbox.Router.refreshActive = () => registered.analytics.render(panel, ctx);

// Switch to "all" category so every metric card renders
const allBtn = {{
  getAttribute: () => 'all',
  addEventListener: (_ev, fn) => {{ allBtn._click = fn; }},
}};
filterBtns.push(allBtn);
registered.analytics.render(panel, ctx);
allBtn._click();
const allHtml = panel.innerHTML;

// Render inspector for return_path_delta
const insHtml = registered.analytics.renderInspector({{
  ws: 'analytics', kind: 'metric', id: 'return_path_delta', label: '回流跨分割变化'
}});

console.log(JSON.stringify({{ allHtml, insHtml }}));
"""
    res = _run_node(script)
    all_html = res["allHtml"]
    ins_html = res["insHtml"]

    # 1. Commit deduplication: 11 records with two b81258a runs merge to 10 points
    assert '<span class="num">10 个版本 · 每版取最近一次 · 原始 11 条</span>' in all_html

    # Helper to extract a single chart card by data-metric-key
    def _card(metric_key: str) -> str:
        m = re.search(
            rf'<div class="wsa-chart-wrap[^"]*"[^>]*data-metric-key="{re.escape(metric_key)}"'
            r'[^>]*>(.*?)</div>\s*(?=<div class="wsa-chart-wrap|</div>)',
            all_html,
            re.S,
        )
        assert m is not None, f"Card for {metric_key} not found"
        return m.group(1)

    # 2. worst_ir_drop_mv: unit outside plot, thinned X ticks, break lines kept & labels thinned
    ir_card = _card("worst_ir_drop_mv")
    assert (
        'class="eds-trend-tick eds-trend-unit" x="46" y="11" text-anchor="end">mV</text>' in ir_card
    )
    ir_break_lines = re.findall(r'<line class="eds-trend-break"', ir_card)
    ir_break_labels = re.findall(r'<text class="eds-trend-break-lbl"[^>]*>工况变更</text>', ir_card)
    assert len(ir_break_lines) == 6  # c1->c2->c3->c4->c5->c6 and c6->c7 on merged b81258a
    assert 1 <= len(ir_break_labels) < len(ir_break_lines)
    # X-axis tick thinning: fewer than 10 hash ticks rendered, first and last kept
    ir_x_ticks = re.findall(
        r'<text class="eds-trend-tick" x="([^"]+)" y="115" text-anchor="([^"]+)">([^<]+)</text>',
        ir_card,
    )
    assert 2 <= len(ir_x_ticks) < 10
    assert ir_x_ticks[0][2] == "1000001"
    assert ir_x_ticks[-1][2] == "b81258a"

    # 3. Duplicate Y-axis ticks eliminated for all-zero and constant-2 integer metrics
    cv_card = _card("constraint_violations")
    cv_y_ticks = re.findall(
        r'<text class="eds-trend-tick" x="46" y="[^"]+" text-anchor="end">([^<]+)</text>', cv_card
    )
    assert cv_y_ticks == ["0", "1", "2"]
    assert '<line class="eds-trend-break"' not in cv_card  # non-condition-sensitive

    cl_card = _card("copper_layers")
    cl_y_ticks = re.findall(
        r'<text class="eds-trend-tick" x="46" y="[^"]+" text-anchor="end">([^<]+)</text>', cl_card
    )
    assert cl_y_ticks == ["1", "2", "3"]
    assert '<line class="eds-trend-break"' not in cl_card  # non-condition-sensitive

    # 4. return_path_delta: step-delta semantics, no red ▲+5, correct inspector wording
    rp_card = _card("return_path_delta")
    assert "▲" not in rp_card
    assert "dir-degraded" not in rp_card
    assert "相对基线变化量" in ins_html
    assert "相对温升差值" not in ins_html

    # 5. Copy & i18n: diff_geometry_* Chinese labels + lower_better polarity + unified 检查阈值
    for key, zh in [
        ("diff_geometry_blocking", "差分几何阻断"),
        ("diff_geometry_errors", "差分几何错误"),
        ("diff_geometry_warnings", "差分几何警告"),
    ]:
        card = _card(key)
        assert zh in card
        assert "越低越好" in card
        assert '<line class="eds-trend-break"' not in card
    assert "diff geometry" not in all_html
    assert "检查上限" not in all_html
    assert "检查阈值" in all_html

    # 6. CSS scaling caps present
    src_css = SRC_JS.parent / "css"
    css_components = (src_css / "components.css").read_text(encoding="utf-8")
    css_analytics = (src_css / "ws_analytics.css").read_text(encoding="utf-8")
    css_standard = (src_css / "workspace_standard.css").read_text(encoding="utf-8")
    assert "max-width: 480px;" in css_components
    assert "max-height: 168px;" in css_components
    assert "max-width: 520px;" in css_analytics
    assert "auto-fill" in css_analytics
    assert "auto-fill" in css_standard


@pytest.mark.node
def test_signoff_severity_copy_and_keepout_locate_flow() -> None:
    """Severity copy shows concise 严重/警告/通过 and keepout findings show object+region+locate."""
    ws_signoff_path = json.dumps(str(SRC_JS / "ws_signoff.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const registered = {{}};
const locateCalls = [];
const sandbox = {{
  console,
  setTimeout,
  clearTimeout,
  MIL_PER_MM: 39.37007874,
  document: {{
    addEventListener() {{}},
    querySelector() {{ return null; }},
  }},
  window: {{}},
  state: {{
    vcs: {{
      ciTarget: 'tapeout-signoff',
      ciBusy: false,
      ciReport: null,
      boardPath: 'DEMO.eprj',
      manifestTargets: {{}},
    }},
    filename: 'DEMO.eprj',
    boardToken: 'tok1',
  }},
  CHECK_TARGET_LABELS: {{ 'tapeout-signoff': '投板终审' }},
  selectedCheckStages: () => [
    'integrity', 'bom_netlist', 'semantic_diff', 'physics', 'constraints', 'native_drc',
  ],
  checkTargetLabel: (t) => t === 'tapeout-signoff' ? '投板终审' : String(t || ''),
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  formatLayerDisplay: (l) => l === 'TopLayer' ? '顶层' : String(l || ''),
  locateTarget(item, opts) {{ locateCalls.push({{ item, opts }}); }},
  AppStore: {{
    selection: null,
    getRuleSpec: () => null,
    select(s) {{ this.selection = s; }},
  }},
  Bus: {{ on() {{}} }},
  EDS: {{
    VerdictBadge: (lvl, opts) =>
      '<span class="verdict-' + lvl + '">' + ((opts && opts.label) || lvl) + '</span>',
    StageCard: (d) =>
      '<div class="eds-stage-card" data-stage-id="' + d.stage_id + '">' + d.stage_id + '</div>',
    MetricAtom: (o) => '<div class="eds-ma">' + (o.label || o.metricKey) + '=' +
      (o.displayValue || o.value) + '</div>',
    InspectorSection: (t, b) => '<section><h4>' + t + '</h4>' + b + '</section>',
    TechDetails: (t, e) => '<details>' + t + '</details>',
    EmptyState: (o) => '<div class="empty">' + o.title + '</div>',
    formatOwnerShort: (s) => String(s || ''),
  }},
  Router: {{
    register(id, mod) {{ registered[id] = mod; }},
    current: () => 'signoff',
    refreshActive() {{}},
    updateToolbar() {{}},
    updateBadges() {{}},
    navigate() {{}},
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({ws_signoff_path}, 'utf8'), sandbox);

const ctx = {{
  board: {{ displayName: 'DEMO.eprj' }},
  revision: {{ sha: 'abc1234', dirty: false }},
}};

const keepoutFinding = {{
  rule_id: 'CONSTRAINT_KEEPOUT_OVERLAP',
  rule_name: '进入禁止区域',
  headline: '进入禁止区域：GND 顶层铺铜 侵入 顶层禁止铺铜区（Y1 附近 · (15.0, 15.0) mm）',
  subject_zh: 'GND 顶层铺铜',
  target_zh: '顶层禁止铺铜区（Y1 附近 · (15.0, 15.0) mm）',
  nearby_refdes: ['Y1'],
  measured: 6.0,
  limit: 0.0,
  limit_op: 'zero',
  unit: 'mm²',
  measured_text: '重叠面积 6.00 mm²，要求 0 mm²（禁止重叠）',
  severity: 'error',
  severity_text: '严重',
  stage: 'S4:constraints',
  net: 'GND',
  layer: 'TopLayer',
  x_mm: 13.0,
  y_mm: 13.5,
  keepout_bbox_mm: [10.0, 10.0, 20.0, 20.0],
  overlap_bbox_mm: [12.0, 12.0, 14.0, 15.0],
  blocks_signoff: true,
  is_default_rule: true,
}};
const warnFinding = {{
  rule_id: 'PADCHECK_SOLDERMASK',
  rule_name: '阻焊检查',
  headline: '阻焊检查：U1.1',
  severity: 'warning',
  severity_text: '警告',
  stage: 'S4:constraints',
  blocks_signoff: false,
}};
const passFinding = {{
  rule_id: 'DEMO_PASS',
  rule_name: '示例项',
  headline: '示例项通过',
  severity: 'pass',
  severity_text: '通过',
  stage: 'S4:constraints',
  blocks_signoff: false,
}};

sandbox.state.vcs.ciReport = {{
  status: 'fail',
  target: 'tapeout-signoff',
  source_integrity_verified: true,
  stages: [
    {{
      id: 'S4:constraints',
      name: 'constraints',
      status: 'fail',
      executed: true,
      required: true,
      finding_count: 3,
    }},
  ],
  findings: [keepoutFinding, warnFinding, passFinding],
  waived_findings: [],
  signoff: {{ level: 'fail', stages_executed: 1, stages_total: 1, blocking_count: 1 }},
}};

const panelClickHandlers = [];
const fakeLocateBtn = {{
  getAttribute: (attr) => (attr === 'data-fid' ? 'blk/S4%3Aconstraints/CONSTRAINT_KEEPOUT_OVERLAP/GND//0' : null),
  closest: (sel) => (sel === '.so-locate-btn[data-fid]' ? fakeLocateBtn : null),
}};
const panel = {{
  innerHTML: '',
  contains: () => true,
  addEventListener: (ev, fn) => {{ if (ev === 'click') panelClickHandlers.push(fn); }},
  querySelector: () => null,
  querySelectorAll: () => [],
}};
registered.signoff.render(panel, ctx);
panelClickHandlers.forEach((fn) => fn({{ target: fakeLocateBtn, stopPropagation() {{}} }}));

const findingInsHtml = registered.signoff.renderInspector(
  {{ ws: 'signoff', kind: 'finding', id: 'f0', item: keepoutFinding }},
  ctx
);
const stageInsHtml = registered.signoff.renderInspector(
  {{ ws: 'signoff', kind: 'stage', id: 'S4:constraints',
    item: sandbox.state.vcs.ciReport.stages[0] }},
  ctx
);

console.log(JSON.stringify({{
  listHtml: panel.innerHTML,
  findingInsHtml,
  stageInsHtml,
  locateCalls,
}}));
"""
    res = _run_node(script)
    list_html = res["listHtml"]
    finding_ins = res["findingInsHtml"]
    stage_ins = res["stageInsHtml"]
    locate_calls = res["locateCalls"]

    # 1) Concise severity labels: no "会阻止投板终审" / "不阻止投板终审"
    assert "会阻止投板终审" not in list_html
    assert "不阻止投板终审" not in list_html
    assert "会阻止投板终审" not in finding_ins
    assert '>严重</span>' in list_html
    assert '>警告</span>' in list_html
    assert '>通过</span>' in list_html
    assert '>严重</div>' in finding_ins

    # 2) Keepout finding shows invading object, target region, nearby component, and locate buttons
    assert "GND 顶层铺铜 侵入 顶层禁止铺铜区（Y1 附近 · (15.0, 15.0) mm）" in list_html
    assert "进入的禁止区域" in finding_ins
    assert "附近器件" in finding_ins
    assert "Y1" in finding_ins
    assert "GND 顶层铺铜 侵入 顶层禁止铺铜区（Y1 附近 · (15.0, 15.0) mm）" in stage_ins
    assert "so-stage-locate-btn" in stage_ins

    # 3) Direct canvas locate receives coordinates, tight zoom_box_mil, and human-readable label
    assert len(locate_calls) == 1
    call = locate_calls[0]
    assert call["item"]["x_mm"] == 13.0
    assert call["item"]["y_mm"] == 13.5
    assert isinstance(call["item"]["zoom_box_mil"], list) and len(call["item"]["zoom_box_mil"]) == 4
    assert "GND 顶层铺铜" in call["opts"]["label"]
    assert "顶层禁止铺铜区" in call["opts"]["label"]
