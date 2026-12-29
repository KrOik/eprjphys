"""Targeted unit tests for Signoff, Versions, Review, and Analytics UI QA fixes."""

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
def test_versions_workdir_matches_active_branch_and_inspector_state() -> None:
    """Working-tree node must show active VCS branch and match Inspector clean/dirty state."""
    ws_versions_path = json.dumps(str(SRC_JS / "ws_versions.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const registered = {{}};
const sandbox = {{
  console,
  setTimeout,
  clearTimeout,
  document: {{}},
  state: {{
    gitRevision: {{
      branch: 'main', short_commit: '4a1b38d', dirty: true, display: 'main @4a1b38d*',
    }},
    vcs: {{
      initialized: true,
      branch: 'feat/pdn-via-opt',
      boardStatus: {{ state: 'metadata_only_change' }},
      headCommit: {{ commit_id: 'deadbeef1234', branch: 'feat/pdn-via-opt', message: 'opt vias' }},
      commits: [
        {{
          commit_id: 'deadbeef1234',
          branch: 'feat/pdn-via-opt',
          message: 'opt vias',
          parent_ids: [],
          timestamp_utc: '2026-12-16T10:00:00Z',
        }},
      ],
      branches: [
        {{ name: 'main', commit_id: '11111111', is_current: false }},
        {{ name: 'feat/pdn-via-opt', commit_id: 'deadbeef1234', is_current: true }},
      ],
      tags: [],
      ledger: [],
    }},
  }},
  CHECK_TARGET_LABELS: {{}},
  checkTargetLabel: (t) => String(t || ''),
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  vcsFormatShortTime: (t) => String(t || ''),
  vcsGetActiveLockState: () => ({{ status: 'unlocked', lock: null, remainingSec: 0 }}),
  AppStore: {{
    selection: {{ ws: 'versions', kind: 'workdir', id: '__WORKDIR__' }},
    select(s) {{ this.selection = s; }},
  }},
  Bus: {{ on() {{}} }},
  EDS: {{
    formatRevisionChip: () => 'main @4a1b38d*',
    formatOwnerShort: (s) => String(s || ''),
    formatDuration: (s) => String(s) + 's',
    VerdictBadge: (l) => '<span>' + l + '</span>',
    RoleBadge: (r) => '<span>' + r + '</span>',
    InspectorSection: (t, b) => '<section><h4>' + t + '</h4>' + b + '</section>',
    TechDetails: () => '',
    EmptyState: (o) => '<div>' + o.title + '</div>',
  }},
  Router: {{
    register(id, mod) {{ registered[id] = mod; }},
    current: () => 'versions',
    refreshActive() {{}},
    renderInspector() {{}},
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({ws_versions_path}, 'utf8'), sandbox);

function renderBoth(dirty) {{
  const ctx = {{
    project: {{ connected: true, initialized: true, name: 'DAPLINK' }},
    board: {{ displayName: 'DAPLINK.eprj' }},
    revision: {{ branch: 'feat/pdn-via-opt', sha: 'deadbeef1234', dirty }},
    lock: {{ status: 'unlocked', owner: '', remainingSec: 0 }},
  }};
  const panel = {{ innerHTML: '', querySelector: () => null, querySelectorAll: () => [] }};
  registered.versions.render(panel, ctx);
  const insHtml = registered.versions.renderInspector(sandbox.AppStore.selection, ctx);
  return {{ panelHtml: panel.innerHTML, insHtml }};
}}

console.log(JSON.stringify({{ clean: renderBoth(false), dirty: renderBoth(true) }}));
"""
    res = _run_node(script)

    clean_panel = res["clean"]["panelHtml"]
    clean_ins = res["clean"]["insHtml"]
    assert "feat/pdn-via-opt @deadbee" in clean_panel
    assert "main @4a1b38d*" not in clean_panel
    assert "与当前提交一致" in clean_panel
    assert "未提交改动" not in clean_panel
    assert "feat/pdn-via-opt @deadbee" in clean_ins
    assert "与当前提交一致" in clean_ins

    dirty_panel = res["dirty"]["panelHtml"]
    dirty_ins = res["dirty"]["insHtml"]
    assert "feat/pdn-via-opt @deadbee*" in dirty_panel
    assert "未提交改动" in dirty_panel
    assert "有未提交改动" in dirty_ins


@pytest.mark.node
def test_versions_git_commit_ux_plain_terms_and_tag_space_validation(tmp_path: Path) -> None:
    """Versions workspace renders Git Commit box, plain Git terms, and friendly tag validation."""
    from eprjphys.vcs.store import HardwareRepo, VcsError

    shell_html = (
        REPO_ROOT / "jlc-extension" / "iframe" / "src" / "html" / "shell_body.html"
    ).read_text(encoding="utf-8")
    assert "版本管理 (Git)" in shell_html
    assert "版本与锁" not in shell_html

    # Backend store.py tag validation gives plain-Chinese guidance when spaces are entered
    repo = HardwareRepo(tmp_path / "git_ux_repo")
    repo.init()
    with pytest.raises(VcsError) as exc_info:
        repo.create_tag("human edit")
    assert exc_info.value.error_code == "VCS_INVALID_REF"
    assert "发布版本号不能包含空格" in str(exc_info.value)
    assert "提交版本 (Commit)" in str(exc_info.value)

    ws_versions_path = json.dumps(str(SRC_JS / "ws_versions.js"))
    vcs_client_path = json.dumps(str(SRC_JS / "vcs_client.js"))
    bridge_protocol_path = json.dumps(str(SRC_JS / "bridge_protocol.js"))
    bridge_client_path = json.dumps(str(SRC_JS / "bridge_client.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const registered = {{}};
const banners = [];
const requests = [];
const elMap = {{
  banner: {{ className: '' }},
  bannerBody: {{ innerHTML: '' }},
  bannerActions: {{ innerHTML: '', appendChild() {{}} }},
}};
const sandbox = {{
  console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout() {{}},
  setInterval: () => 1,
  clearInterval() {{}},
  URL: {{ createObjectURL: () => '', revokeObjectURL() {{}} }},
  Blob: function() {{}},
  DOMException: Error,
  AbortController: function() {{
    this.signal = {{ aborted: false, addEventListener() {{}}, removeEventListener() {{}} }};
    this.abort = () => {{}};
  }},
  $: (id) => elMap[id] || null,
  document: {{
    addEventListener() {{}},
    querySelectorAll: () => [],
    createElement: () => ({{ style: {{}}, addEventListener() {{}}, appendChild() {{}} }}),
    body: {{ appendChild() {{}}, removeChild() {{}} }},
  }},
  window: {{ localStorage: {{ getItem: () => null, setItem() {{}}, removeItem() {{}} }} }},
  hasEda: () => false,
  scheduleHeatmapRender() {{}},
  CLIENT_ID: 'test-client',
  BUILD_STAMP: 'test-build',
  DEFAULT_BRIDGE_URL: 'http://127.0.0.1:49620',
  BRIDGE_URL_STORAGE_KEY: 'b_url',
  BRIDGE_URL_REMEMBER_REMOTE_KEY: 'b_rem',
  SERVE_START_CMD: 'eprjphys serve',
  OTA_LOOPBACK_RE: /^http:\\/\\/127\\.0\\.0\\.1(?::(\\d+))?$/,
  VCS_OVERRIDE_STORAGE_PREFIX: 'vcs_ovr_',
  VCS_REPO_STORAGE_KEY: 'vcs_repo',
  VCS_BOARD_STORAGE_KEY: 'vcs_board',
  VCS_OWNER_STORAGE_KEY: 'vcs_owner',
  MAX_ERROR_TITLE_CHARS: 80,
  MAX_ERROR_MESSAGE_CHARS: 260,
  MAX_ERROR_HINT_CHARS: 180,
  MAX_ERROR_DETAIL_CHARS: 600,
  MAX_ERROR_SCAN_CHARS: 600,
  TECH_ERROR_TEXT_RE: /Traceback|TypeError|ReferenceError/,
  LONG_CLASS_CHAIN_RE: /(?:[A-Za-z0-9_]+\\.){{4,}}[A-Za-z0-9_]+/,
  LONG_IDENT_TOKEN_RE: /[A-Za-z0-9_]{{45,}}/,
  state: {{
    connected: true,
    filename: 'PCB1.epro2',
    boardToken: 'tok_pcb1',
    defaultOwner: 'human:engineer',
    vcs: {{
      repoRoot: '/repo',
      boardPath: 'PCB1.epro2',
      initialized: true,
      branch: 'main',
      commitMsg: '',
      tagName: '',
      tagRequireChecks: true,
      tagUseWaiver: true,
      headCommit: {{ commit_id: 'abcdef123456', branch: 'main', message: 'init' }},
      commits: [
        {{
          commit_id: 'abcdef123456',
          branch: 'main',
          message: 'init',
          parent_ids: [],
          timestamp_utc: '2026-12-19T10:00:00Z',
        }},
      ],
      branches: [{{ name: 'main', commit_id: 'abcdef123456', is_current: true }}],
      tags: [],
      locks: [],
      ledger: [],
    }},
  }},
  CHECK_TARGET_LABELS: {{ 'pr-fast': '快速物理与 DRC 检查' }},
  checkTargetLabel: (t) => t === 'pr-fast' ? '快速物理与 DRC 检查' : String(t || ''),
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  truncateErrorText: (s, n) => String(s || '').slice(0, n || 260),
  extractRawErrorInfo: (e) => ({{
    raw: String((e && (e.user_message || e.message)) || e || ''),
    scanText: String((e && (e.user_message || e.message)) || e || ''),
    fullDetail: String((e && (e.technical_detail || e.message)) || ''),
    origLen: String((e && e.message) || '').length,
    missingMessage: !e,
  }}),
  AppStore: {{
    selection: null,
    refresh() {{}},
    select(s) {{ this.selection = s; }},
  }},
  Bus: {{ on() {{}}, emit() {{}} }},
  EDS: {{
    formatOwnerShort: (s) => String(s || '').replace(/^human:/, ''),
    formatDuration: (s) => String(s) + 's',
    VerdictBadge: (l) => '<span>' + l + '</span>',
    RoleBadge: (r) => '<span>' + r + '</span>',
    InspectorSection: (t, b) => '<section><h4>' + t + '</h4>' + b + '</section>',
    TechDetails: () => '',
    EmptyState: (o) => '<div>' + o.title + '</div>',
  }},
  Router: {{
    register(id, mod) {{ registered[id] = mod; }},
    current: () => 'versions',
    refreshActive() {{}},
    renderInspector() {{}},
    updateBadges() {{}},
    updateToolbar() {{}},
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({bridge_protocol_path}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({bridge_client_path}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({vcs_client_path}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({ws_versions_path}, 'utf8'), sandbox);

// Intercept bridgeRequest to verify tag space pre-validation makes 0 network calls
sandbox.bridgeRequest = async (path, method, body) => {{
  requests.push({{ path, method, body }});
  return {{ ok: true }};
}};

(async () => {{
  const ctx = {{
    project: {{ connected: true, initialized: true, name: 'PCB1' }},
    board: {{ displayName: 'PCB1.epro2', loaded: true }},
    revision: {{ branch: 'main', sha: 'abcdef123456', dirty: true }},
    lock: {{ status: 'unlocked', owner: '', remainingSec: 0 }},
  }};
  const secondarySlot = {{
    buttons: [],
    appendChild(btn) {{ this.buttons.push(btn); }},
  }};
  registered.versions.renderSecondaryActions(secondarySlot, ctx);
  const tagToolbarBtn = secondarySlot.buttons.find((b) => b.textContent === '发布版本 (Git Tag)');
  const panel = {{ innerHTML: '', querySelector: () => null, querySelectorAll: () => [] }};
  registered.versions.render(panel, ctx);
  const defaultHtml = panel.innerHTML;

  // Open secondary Release/Tag composer and confirm primary Commit composer stays on top!
  if (tagToolbarBtn && tagToolbarBtn.onclick) tagToolbarBtn.onclick();
  // Trigger via addEventListener capture
  let tagOpenHandler = null;
  const secondarySlot2 = {{
    appendChild(btn) {{
      if (btn.textContent === '发布版本 (Git Tag)') tagOpenHandler = btn._click;
    }},
  }};
  sandbox.document.createElement = () => ({{
    style: {{}},
    addEventListener(ev, fn) {{ if (ev === 'click') this._click = fn; }},
    appendChild() {{}},
  }});
  registered.versions.renderSecondaryActions(secondarySlot2, ctx);
  if (tagOpenHandler) tagOpenHandler();
  const panelWithTag = {{ innerHTML: '', querySelector: () => null, querySelectorAll: () => [] }};
  registered.versions.render(panelWithTag, ctx);

  // 1) Pre-flight tag validation on "human edit"
  const tagOk = await sandbox.vcsCreateReleaseTag({{ name: 'human edit' }});
  const spaceBannerHtml = elMap.bannerBody.innerHTML;

  // 2) Simulated backend 400 error with empty details {{}} -> never render ({{}}) or <pre>{{}}
  const err400 = new Error("Invalid tag name: 'human edit'");
  err400.httpStatus = 400;
  err400.error_code = 'vcs_invalid_ref';
  err400.user_message = "Invalid tag name: 'human edit'";
  err400.technical_detail = '{{}}';
  err400.error_details = {{}};
  sandbox.vcsShowErrorBanner(err400, '发布版本失败');
  const errBannerHtml = elMap.bannerBody.innerHTML;

  const prim = registered.versions.getPrimaryAction(ctx);

  console.log(JSON.stringify({{
    title: registered.versions.title,
    primaryLabel: prim && prim.label,
    primaryDisabled: Boolean(prim && prim.disabled),
    defaultHtml,
    withTagHtml: panelWithTag.innerHTML,
    tagOk,
    requestCount: requests.length,
    spaceBannerHtml,
    errBannerHtml,
  }}));
}})();
"""
    res = _run_node(script)
    assert res["title"] == "版本管理 (Git)"
    assert res["primaryLabel"] == "提交版本 (Commit)"
    assert res["primaryDisabled"] is False

    default_html = res["defaultHtml"]
    assert "提交当前改动 (Git Commit)" in default_html
    assert "输入提交说明 (Commit Message)，例如：优化 USB 差分走线与晶振禁区" in default_html
    assert "提交版本 (Commit)" in default_html
    assert "提交记录 (Git Log)" in default_html
    assert "锁定当前板卡" in default_html

    # Old obscure jargon eliminated
    for old_jargon in (
        "版本与锁",
        "提交泳道图",
        "打发布标签",
        "创建发布标签",
        "硬件签核校验",
        "豁免签批",
        "签出（加锁）",
        "默认签核目标",
    ):
        assert old_jargon not in default_html
        assert old_jargon not in res["withTagHtml"]

    with_tag_html = res["withTagHtml"]
    assert "提交当前改动 (Git Commit)" in with_tag_html
    assert "发布版本 (Git Tag)" in with_tag_html
    assert "输入发布版本号（如 v1.0.0）" in with_tag_html
    assert "发布前运行物理与 DRC 检查" in with_tag_html
    assert "跳过检查直接发布" in with_tag_html
    assert with_tag_html.index("提交当前改动 (Git Commit)") < with_tag_html.index(
        "输入发布版本号（如 v1.0.0）"
    )

    # Space in tag name rejected pre-flight with plain Chinese guidance & 0 HTTP calls
    assert res["tagOk"] is False
    assert res["requestCount"] == 0
    assert "发布版本号不能包含空格" in res["spaceBannerHtml"]
    assert "提交版本 (Commit)" in res["spaceBannerHtml"]

    # Backend 400 with empty `{}` details never leaks raw English or empty `{}` details block
    assert "发布版本号不能包含空格" in res["errBannerHtml"]
    assert "Invalid tag name" not in res["errBannerHtml"]
    assert "{}" not in res["errBannerHtml"]
    assert "<details" not in res["errBannerHtml"]


def test_review_toolbar_css_allows_clean_wrapping() -> None:
    """Design Review top toolbar must wrap cleanly instead of clipping controls at 1080px."""
    css = (SRC_CSS / "ws_review.css").read_text(encoding="utf-8")
    m = re.search(r"\.ws-rev-bar\s*\{([^}]*)\}", css, re.S)
    assert m is not None, ".ws-rev-bar rule not found"
    body = m.group(1)
    assert "flex-wrap: wrap" in body
    assert "min-height: var(--toolbar-h)" in body
    assert "overflow-x: auto" not in body


@pytest.mark.node
def test_analytics_localization_head_label_and_dropdown_disambiguation() -> None:
    """Analytics localizes audit/padcheck errors, avoids HEAD overlap, disambiguates dropdowns."""
    ws_analytics_path = json.dumps(str(SRC_JS / "ws_analytics.js"))
    components_path = json.dumps(str(SRC_JS / "components.js"))
    core_state_path = json.dumps(str(SRC_JS / "core_state.js"))
    built_in_catalog = json.dumps(catalog_as_dict(), ensure_ascii=False)
    metric_directory = catalog_as_dict()["metrics"]
    backend_metrics = json.dumps(
        {key: metric_directory[key] for key in ("format_audit_errors", "padcheck_errors")}
    )
    script = f"""
const fs = require('fs');
const vm = require('vm');

const registered = {{}};
let engineCatalog = null;
const sandbox = {{
  BUILT_IN_METRIC_CATALOG: {built_in_catalog},
  console,
  document: {{}},
  state: {{
    vcs: {{
      repoRoot: '/repo',
      initialized: true,
      headCommit: {{ commit_id: '4a1b38d9999' }},
      commits: [{{ commit_id: '4a1b38d9999', message: 'init' }}],
      tags: [],
      ledger: [
        {{
          commit_id: '4a1b38d9999',
          timestamp_utc: '2026-12-16T09:10:00Z',
          conditions_hash: 'condA',
          metrics: {{ format_audit_errors: 56, padcheck_errors: 2, worst_ir_drop_mv: 12.3 }},
        }},
        {{
          commit_id: '4a1b38d9999',
          timestamp_utc: '2026-12-16T10:25:00Z',
          conditions_hash: 'condB',
          metrics: {{ format_audit_errors: 12, padcheck_errors: 0, worst_ir_drop_mv: 10.1 }},
        }},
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
  AppStore: {{
    selection: null,
    getMetricSpec: (key) => engineCatalog?.[key] || null,
    select(s) {{ this.selection = s; }},
  }},
  Bus: {{ on() {{}} }},
  EDS: {{
    RoleBadge: (r) => '<span>' + r + '</span>',
    QualityDelta: (_k, d) => '<span>' + d + '</span>',
    MetricAtom: () => '<div></div>',
    InspectorSection: (t, b) => '<section>' + t + b + '</section>',
    TechDetails: () => '',
    EmptyState: (o) => '<div>' + o.title + '</div>',
    TrendChart: (o) => {{
      return '<div class="eds-trend-card"><div class="eds-trend-head">'
        + '<span class="eds-trend-title">' + o.title + '</span></div>'
        + '<svg><text class="eds-trend-tick" x="46" y="22" text-anchor="end">56</text>'
        + '<text class="eds-trend-head-lbl" x="52.0" y="20.0" text-anchor="middle">HEAD</text>'
        + '<text class="eds-trend-head-lbl" x="364.0" y="80.0" text-anchor="middle">'
        + 'HEAD</text></svg></div>';
    }},
  }},
  Router: {{
    register(id, mod) {{ registered[id] = mod; }},
    current: () => 'analytics',
    refreshActive() {{}},
  }},
}};
Object.assign(sandbox, vm.runInNewContext(
  fs.readFileSync({core_state_path}, 'utf8') + '\\n({{ CHECK_METRIC_LABELS, checkDisplayText }})',
  {{ BUILT_IN_METRIC_CATALOG: sandbox.BUILT_IN_METRIC_CATALOG }}));
vm.createContext(sandbox);
sandbox.EDS.reading = vm.runInNewContext(
  fs.readFileSync({components_path}, 'utf8') + '\\nEDS.reading');
vm.runInContext(fs.readFileSync({ws_analytics_path}, 'utf8'), sandbox);

const ctx = {{ project: {{ connected: true }} }};
const chkListeners = [];
const chkMock = {{
  checked: true,
  addEventListener(ev, fn) {{ if (ev === 'change') chkListeners.push(fn); }},
}};
const panel = {{
  innerHTML: '',
  querySelector: (sel) => (sel === '#chkWsaMergeRev' ? chkMock : null),
  querySelectorAll: () => [],
}};
sandbox.Router.refreshActive = () => registered.analytics.render(panel, ctx);
registered.analytics.render(panel, ctx);
const mergedHtml = panel.innerHTML;

engineCatalog = {backend_metrics};
registered.analytics.render(panel, ctx);
const connectedHtml = panel.innerHTML;

// Uncheck "按版本合并" and re-render to verify unmerged dropdown disambiguation
chkMock.checked = false;
chkListeners.forEach((fn) => fn());
const unmergedHtml = panel.innerHTML;
console.log(JSON.stringify({{ mergedHtml, connectedHtml, unmergedHtml }}));
"""
    res = _run_node(script)
    merged_html = res["mergedHtml"]
    unmerged_html = res["unmergedHtml"]

    # 1. Offline built-in catalog and labels returned by the real engine catalog both match Python.
    for label in ("工程格式错误", "焊盘阻焊错误"):
        assert f'<span class="wsa-metric-name">{label}</span>' in merged_html
        assert f'<span class="wsa-metric-name">{label}</span>' in res["connectedHtml"]
    for html in (merged_html, res["connectedHtml"]):
        assert '<span class="wsa-metric-name">format_audit_errors</span>' not in html
        assert '<span class="wsa-metric-name">padcheck_errors</span>' not in html

    # 2. Leftmost HEAD label shifted to text-anchor="start" and x >= 56
    assert (
        'class="eds-trend-head-lbl" x="56.0" y="20.0" text-anchor="start">HEAD</text>'
        in merged_html
    )
    assert 'class="eds-trend-head-lbl" x="52.0"' not in merged_html
    # Rightmost HEAD label anchored at end so it doesn't clip right edge
    assert (
        'class="eds-trend-head-lbl" x="362.0" y="80.0" text-anchor="end">HEAD</text>' in merged_html
    )

    # 3a. Merged state (default): same commit with different conditions_hash collapses to 1 point
    assert '<span class="num">1 个版本 · 每版取最近一次 · 原始 2 条</span>' in merged_html
    sel_a_merged = re.search(r'<select id="wsaRevA"[^>]*>(.*?)</select>', merged_html, re.S)
    assert sel_a_merged is not None
    merged_opts = re.findall(r"<option[^>]*>(.*?)</option>", sel_a_merged.group(1))
    assert len(merged_opts) == 1
    assert "4a1b38d" in merged_opts[0]

    # 3b. Unmerged state: dropdown options are disambiguated when commit/label repeats
    assert '<span class="num">2 次签核 · 1 个版本</span>' in unmerged_html
    sel_a_unmerged = re.search(r'<select id="wsaRevA"[^>]*>(.*?)</select>', unmerged_html, re.S)
    assert sel_a_unmerged is not None
    unmerged_opts = re.findall(r"<option[^>]*>(.*?)</option>", sel_a_unmerged.group(1))
    assert len(unmerged_opts) == 2
    assert unmerged_opts[0] != unmerged_opts[1]
    assert "#1" in unmerged_opts[0] and "12-16 09:10" in unmerged_opts[0]
    assert "#2" in unmerged_opts[1] and "12-16 10:25" in unmerged_opts[1]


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



@pytest.mark.browser
def test_revision_actions_and_confirmation_in_browser():
    from test_inspectable_items_ui import _run_playwright

    _run_playwright(r"""
const { chromium } = require(process.env.PW_MODULE);
const assert = require('node:assert/strict');
const html = require('fs').readFileSync('jlc-extension/iframe/index.html', 'utf8');
(async () => {
  const channel = process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL || 'chrome';
  const browser = await chromium.launch({channel});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    // Install doubles in the same closure as the revision actions, before the
    // workspace exports are bound to the rest of the iframe.
    const factory = 'function createWorkspaceModule() {';
    assert.ok(html.includes(factory));
    const fixture = html.replace(factory, factory + `
      const hasEda = () => false;
      const getValidatedBridgeBase = () => 'http://127.0.0.1:8765';
      vcsRefreshAll = async () => {};
      notifyVcsUpdated = () => {};
      const bridgeRequest = async (path, method, args) => {
        if (path.endsWith('/status')) return {
          head_commit:window.fixtureHead,branch:'main',board_status:state.vcs.boardStatus
        };
        window.sent.push(args);
        if (args.action === 'copy') return {filename:'test-aaaa1111.epcb2',content_base64:'AAEC'};
        return {commit_id:'cc33'};
      };
    `);
    const registration = "Router.register('versions', WsVersions);";
    assert.ok(fixture.includes(registration));
    const withVersions = fixture.replace(registration, registration + ' window.testVersions = WsVersions;');
    await page.setContent(withVersions.replace('EngineController.init();', `
      const WsVersions = window.testVersions;
      window.sent = [];
      window.ready = () => !state.vcs.revisionBusy;
      const old = {commit_id:'aaaa1111', message:'old'};
      const current = {commit_id:'bbbb2222', message:'new'};
      window.fixtureHead = current;
      Object.assign(state.vcs, { repoRoot:'workspace', boardPath:'test.epcb2', branch:'main', initialized:true,
        headCommit:current, commits:[current,old], boardStatus:{source_sha256:'live'} });
      const selection = {ws:'versions',kind:'commit',id:old.commit_id,item:old};
      const panel = document.createElement('div');
      panel.style.cssText='position:fixed;z-index:500;top:0;left:0;width:340px;background:#333;';
      document.body.appendChild(panel);
      panel.innerHTML = WsVersions.renderInspector(selection, {
        board:{displayName:'test.epcb2'},revision:{branch:'main'}
      });
      WsVersions.bindInspector(panel, selection);
    `));
    assert.deepEqual(errors, []);
    const action = name => page.locator('[data-wsv-revision="'+name+'"]').click();
    const confirm = () => page.click('#btnConfirmOk');
    await action('overwrite');
    await confirm();
    assert.match(await page.innerText('#edsConfirmTitle'), /确认覆盖/);
    await page.click('#btnConfirmCancel');
    await page.waitForFunction(() => ready());
    assert.equal(await page.evaluate(() => sent.length), 0);
    await action('overwrite');
    await confirm();
    await confirm();
    await page.waitForFunction(() => ready());
    const req = await page.evaluate(() => sent[0]);
    assert.equal(req.ref, 'aaaa1111');
    assert.equal(req.expected_head, 'bbbb2222');
    assert.equal(req.expected_source, 'live');
    assert.equal(req.overwrite_confirmed, true);
    await action('restore');
    await confirm();
    await page.waitForFunction(() => ready());
    assert.equal(await page.evaluate(() => sent[1].action), 'restore');
    const downloading = page.waitForEvent('download');
    await action('copy');
    const download = await downloading;
    assert.equal(download.suggestedFilename(), 'test-aaaa1111.epcb2');
    assert.deepEqual([...require('fs').readFileSync(await download.path())], [0,1,2]);
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(e => {console.error(e); process.exitCode = 1;});
""")


@pytest.mark.node
def test_vcs_tag_gate_required_checks_and_ref_validation() -> None:
    """Release tag must send required_checks (not ignored gate_target), default ref to HEAD,
    and pre-flight validate option-injection / reserved / .lock ref names."""
    vcs_client_path = json.dumps(str(SRC_JS / "vcs_client.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const requests = [];
const banners = [];
const sandbox = {{
  console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout() {{}},
  setInterval: () => 1,
  clearInterval() {{}},
  URL: {{ createObjectURL: () => '', revokeObjectURL() {{}} }},
  Blob: function() {{}},
  window: {{ localStorage: {{ getItem: () => null, setItem() {{}}, removeItem() {{}} }} }},
  document: {{ createElement: () => ({{ click() {{}}, remove() {{}} }}), body: {{ appendChild() {{}}, removeChild() {{}} }} }},
  hasEda: () => false,
  VCS_OVERRIDE_STORAGE_PREFIX: 'vcs_ovr_',
  VCS_REPO_STORAGE_KEY: 'vcs_repo',
  VCS_BOARD_STORAGE_KEY: 'vcs_board',
  VCS_OWNER_STORAGE_KEY: 'vcs_owner',
  state: {{
    filename: 'board.epro2',
    boardToken: 'tok1',
    defaultOwner: 'human:engineer',
    vcs: {{
      repoRoot: '/repo',
      boardPath: 'board.epro2',
      initialized: true,
      branch: 'main',
      diffBaseRef: 'old11111',
      diffHeadRef: 'old22222',
      tagRequireChecks: true,
      tagGateTarget: 'tapeout-signoff',
      tagUseWaiver: false,
      headCommit: {{ commit_id: 'head9999' }},
      commits: [],
      branches: [],
      tags: [],
      locks: [],
      ledger: [],
    }},
  }},
  AppStore: {{ refresh() {{}} }},
  Router: {{ updateBadges() {{}}, updateToolbar() {{}} }},
  Bus: {{ emit() {{}} }},
  EDS: {{ formatOwnerShort: (s) => String(s || ''), formatDuration: (s) => String(s) }},
  showBanner(msg, lvl) {{ banners.push({{ msg, lvl }}); }},
  showErrorBanner(err, ctx) {{ banners.push({{ err: String(err && err.message || err), ctx }}); }},
  bridgeRequest: async (path, method, body) => {{
    requests.push({{ path, method, body }});
    if (path.endsWith('/status')) return {{ initialized: true, branch: 'main', head_commit: {{ commit_id: 'head9999' }}, locks: [], branches: [], tags: [] }};
    if (path.endsWith('/log')) return {{ commits: [] }};
    if (path.endsWith('/ledger')) return {{ ledger: [] }};
    return {{ ok: true }};
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({vcs_client_path}, 'utf8'), sandbox);

(async () => {{
  const invalidNames = ['-leading-dash', '--exec=evil', 'HEAD', '@', '.hidden', 'feat/.dot', 'release.lock', 'feat/x.lock'];
  const invalidResults = {{}};
  for (const nm of invalidNames) {{
    invalidResults[nm] = {{
      branchErr: sandbox.vcsValidateRefName(nm, 'branch'),
      tagErr: sandbox.vcsValidateRefName(nm, 'tag'),
    }};
  }}
  const validBranch = sandbox.vcsValidateRefName('feat/usb-routing', 'branch');
  const validTag = sandbox.vcsValidateRefName('v1.2.3-rc1', 'tag');

  // Pre-flight rejection makes 0 network calls
  const badCreate = await sandbox.vcsCreateBranch('-evil-branch');
  const reqsAfterBad = requests.length;

  // Tag creation with gateTarget sends required_checks=['ci/tapeout-signoff'] and defaults ref='HEAD'
  const tagOk = await sandbox.vcsCreateReleaseTag({{ name: 'v1.0.0' }});
  const tagReq = requests.find((r) => r.path === '/api/v1/vcs/tags');

  console.log(JSON.stringify({{
    invalidResults,
    validBranch,
    validTag,
    badCreate,
    reqsAfterBad,
    tagOk,
    tagBody: tagReq && tagReq.body,
  }}));
}})();
"""
    res = _run_node(script)
    for nm, pair in res["invalidResults"].items():
        assert pair["branchErr"], f"Expected branch rejection for {nm!r}"
        assert pair["tagErr"], f"Expected tag rejection for {nm!r}"
    assert res["validBranch"] == ""
    assert res["validTag"] == ""
    assert res["badCreate"] is False
    assert res["reqsAfterBad"] == 0
    assert res["tagOk"] is True
    tag_body = res["tagBody"]
    assert tag_body is not None
    assert tag_body["ref"] == "HEAD"
    assert tag_body["required_checks"] == ["ci/tapeout-signoff"]
    assert "gate_target" not in tag_body


@pytest.mark.node
def test_vcs_async_race_double_submit_and_filename_sanitization() -> None:
    """Verify double-submit commit guard, out-of-order refresh/diff seq guards,
    editorPending branch-switch guard, and visual-diff filename sanitization."""
    vcs_client_path = json.dumps(str(SRC_JS / "vcs_client.js"))
    ws_versions_path = json.dumps(str(SRC_JS / "ws_versions.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const requests = [];
const downloads = [];
const banners = [];
const navCalls = [];
const registered = {{}};

function defer() {{
  let resolve, reject;
  const promise = new Promise((res, rej) => {{ resolve = res; reject = rej; }});
  return {{ promise, resolve, reject }};
}}

let syncGate = null;
const statusGates = [];
const diffGates = [];

const sandbox = {{
  console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout() {{}},
  setInterval: () => 1,
  clearInterval() {{}},
  URL: {{ createObjectURL: () => 'blob:test', revokeObjectURL() {{}} }},
  Blob: function(parts) {{ this.parts = parts; }},
  window: {{ localStorage: {{ getItem: () => null, setItem() {{}}, removeItem() {{}} }} }},
  document: {{
    createElement: (tag) => ({{
      tag,
      download: '',
      href: '',
      click() {{ downloads.push(this.download); }},
      remove() {{}},
      addEventListener() {{}},
    }}),
    body: {{ appendChild() {{}}, removeChild() {{}} }},
  }},
  hasEda: () => true,
  handleReadCurrentPcb: async () => {{
    if (syncGate) await syncGate.promise;
    return {{ board_token: sandbox.state.boardToken }};
  }},
  VCS_OVERRIDE_STORAGE_PREFIX: 'vcs_ovr_',
  VCS_REPO_STORAGE_KEY: 'vcs_repo',
  VCS_BOARD_STORAGE_KEY: 'vcs_board',
  VCS_OWNER_STORAGE_KEY: 'vcs_owner',
  CHECK_TARGET_LABELS: {{}},
  checkTargetLabel: (t) => String(t || ''),
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  state: {{
    filename: 'board.epro2',
    boardToken: 'tok1',
    boardDirty: false,
    defaultOwner: 'human:engineer',
    vcs: {{
      repoRoot: '/repo',
      boardPath: 'board.epro2',
      initialized: true,
      branch: 'main',
      commitMsg: '',
      diffBaseRef: 'feat/usb#1',
      diffHeadRef: 'release/v2%0',
      diffData: {{ summary: {{ total_changes: 1 }} }},
      headCommit: {{ commit_id: 'c1111111' }},
      commits: [{{ commit_id: 'c1111111', branch: 'main', message: 'init', parent_ids: [] }}],
      branches: [
        {{ name: 'main', commit_id: 'c1111111', is_current: true }},
        {{ name: 'feat/x', commit_id: 'c1111111', is_current: false }},
      ],
      tags: [],
      locks: [],
      ledger: [],
      editorPending: false,
    }},
  }},
  AppStore: {{ selection: null, refresh() {{}}, select(s) {{ this.selection = s; }} }},
  Router: {{
    register(id, mod) {{ registered[id] = mod; }},
    current: () => 'versions',
    refreshActive() {{}},
    renderInspector() {{}},
    updateBadges() {{}},
    updateToolbar() {{}},
    navigate(ws, opts) {{ navCalls.push({{ ws, opts }}); }},
  }},
  Bus: {{ on() {{}}, emit() {{}} }},
  EDS: {{
    formatOwnerShort: (s) => String(s || ''),
    formatDuration: (s) => String(s),
    VerdictBadge: (l) => '<span>' + l + '</span>',
    RoleBadge: (r) => '<span>' + r + '</span>',
    InspectorSection: (t, b) => '<section>' + t + b + '</section>',
    TechDetails: () => '',
    EmptyState: (o) => '<div>' + o.title + '</div>',
  }},
  showBanner(msg, lvl) {{ banners.push({{ msg, lvl }}); }},
  showErrorBanner(err, ctx) {{ banners.push({{ err: String(err && err.message || err), ctx }}); }},
  bridgeRequest: async (path, method, body) => {{
    requests.push({{ path, method, body }});
    if (path === '/api/v1/vcs/status' && statusGates.length > 0) {{
      return await statusGates.shift().promise;
    }}
    if (path === '/api/v1/vcs/diff' && diffGates.length > 0) {{
      return await diffGates.shift().promise;
    }}
    if (path === '/api/v1/vcs/status') {{
      return {{ initialized: true, branch: sandbox.state.vcs.branch, head_commit: sandbox.state.vcs.headCommit, locks: [], branches: sandbox.state.vcs.branches, tags: [] }};
    }}
    if (path === '/api/v1/vcs/log') return {{ commits: sandbox.state.vcs.commits }};
    if (path === '/api/v1/vcs/ledger') return {{ ledger: [] }};
    if (path === '/api/v1/vcs/commit') return {{ ok: true, commit: {{ commit_id: 'c2222222' }} }};
    if (path === '/api/v1/vcs/visual-diff') return {{ ok: true, html: '<html>diff</html>' }};
    return {{ ok: true }};
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({vcs_client_path}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({ws_versions_path}, 'utf8'), sandbox);

(async () => {{
  // 1) Double-submit commit while ensureFreshBoardSyncedForVcs is still pending
  syncGate = defer();
  const pCommit1 = sandbox.vcsCommitSnapshot('first commit');
  const busyDuringSync = sandbox.state.vcs.commitBusy;
  const pCommit2 = sandbox.vcsCommitSnapshot('duplicate commit');
  syncGate.resolve();
  const [c1, c2] = await Promise.all([pCommit1, pCommit2]);
  syncGate = null;
  const commitReqs = requests.filter((r) => r.path === '/api/v1/vcs/commit').length;
  const commitBusyAfter = sandbox.state.vcs.commitBusy;

  // 2) Out-of-order vcsRefreshAll: older finishes after newer -> newer wins, stale HEAD diff invalidated
  sandbox.state.vcs.diffBaseRef = 'HEAD';
  sandbox.state.vcs.diffHeadRef = '__WORKDIR__';
  sandbox.state.vcs.diffData = {{ summary: {{ total_changes: 9 }} }};
  const sg1 = defer();
  const sg2 = defer();
  statusGates.push(sg1, sg2);
  const pRef1 = sandbox.vcsRefreshAll({{ silent: true }});
  const pRef2 = sandbox.vcsRefreshAll({{ silent: true }});
  sg2.resolve({{ initialized: true, branch: 'feat/new', head_commit: {{ commit_id: 'new99999' }}, locks: [], branches: [], tags: [] }});
  await pRef2;
  const branchAfterNew = sandbox.state.vcs.branch;
  const diffInvalidated = sandbox.state.vcs.diffData === null;
  sg1.resolve({{ initialized: true, branch: 'stale-old', head_commit: {{ commit_id: 'old00000' }}, locks: [], branches: [], tags: [] }});
  await pRef1;
  const branchAfterStale = sandbox.state.vcs.branch;
  const headAfterStale = sandbox.state.vcs.headCommit && sandbox.state.vcs.headCommit.commit_id;

  // 3) Out-of-order vcsRunDiff: older finishes after newer -> newer wins
  const dg1 = defer();
  const dg2 = defer();
  diffGates.push(dg1, dg2);
  const pDiff1 = sandbox.vcsRunDiff({{ baseRef: 'a1', headRef: 'b1' }});
  const pDiff2 = sandbox.vcsRunDiff({{ baseRef: 'a2', headRef: 'b2' }});
  dg2.resolve({{ summary: {{ total_changes: 2 }}, ecn_items: [] }});
  const d2 = await pDiff2;
  dg1.resolve({{ summary: {{ total_changes: 99 }}, ecn_items: [] }});
  const d1 = await pDiff1;
  const finalDiffChanges = sandbox.state.vcs.diffData && sandbox.state.vcs.diffData.summary.total_changes;

  // 4) Switch branch blocked when editorPending is true
  sandbox.state.vcs.editorPending = true;
  const reqBeforeSwitch = requests.length;
  await sandbox.vcsSwitchBranch('feat/x');
  const reqAfterSwitch = requests.length;
  sandbox.state.vcs.editorPending = false;

  // 5) Visual diff export sanitizes '/' and special chars in filename
  sandbox.state.vcs.diffBaseRef = 'feat/usb#1';
  sandbox.state.vcs.diffHeadRef = 'rel/v2%0';
  await sandbox.vcsExportVisualDiffHtml();
  const staleExportBlocked = downloads.length === 0;
  const freshGate = defer();
  diffGates.push(freshGate);
  const freshDiff = sandbox.vcsRunDiff();
  freshGate.resolve({{ summary: {{ total_changes: 2 }}, ecn_items: [] }});
  await freshDiff;
  await sandbox.vcsExportVisualDiffHtml();
  const exportedFname = downloads[0] || '';

  console.log(JSON.stringify({{
    busyDuringSync,
    c1,
    c2,
    commitReqs,
    commitBusyAfter,
    branchAfterNew,
    diffInvalidated,
    branchAfterStale,
    headAfterStale,
    d1IsNull: d1 === null,
    d2Changes: d2 && d2.summary.total_changes,
    finalDiffChanges,
    switchBlockedReqs: reqAfterSwitch - reqBeforeSwitch,
    staleExportBlocked,
    exportedFname,
  }}));
}})();
"""
    res = _run_node(script)
    assert res["busyDuringSync"] is True
    assert res["c1"] is True
    assert res["c2"] is False
    assert res["commitReqs"] == 1
    assert res["commitBusyAfter"] is False

    assert res["branchAfterNew"] == "feat/new"
    assert res["diffInvalidated"] is True
    assert res["staleExportBlocked"] is True
    assert res["branchAfterStale"] == "feat/new"
    assert res["headAfterStale"] == "new99999"

    assert res["d1IsNull"] is True
    assert res["d2Changes"] == 2
    assert res["finalDiffChanges"] == 2

    assert res["switchBlockedReqs"] == 0

    assert "/" not in res["exportedFname"]
    assert "#" not in res["exportedFname"]
    assert "%" not in res["exportedFname"]
    assert res["exportedFname"].startswith("eprjphys_visual_diff_")
    assert res["exportedFname"].endswith(".html")


@pytest.mark.node
def test_editor_pending_dirty_consistency_and_force_resume_escape_hatch() -> None:
    """Verify editorPending never shows '与当前提交一致', top bar ignores outer gitRevision.dirty
    when Hardware VCS is active, and force_editor_sync breaks drifted-canvas deadlock."""
    ws_versions_path = json.dumps(str(SRC_JS / "ws_versions.js"))
    protocol_path = json.dumps(str(SRC_JS / "bridge_protocol.js"))
    wb_path = json.dumps(str(SRC_JS / "workbench_bridge.js"))
    shell_path = json.dumps(str(SRC_JS / "shell_chrome.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const registered = {{}};
const revEl = {{ innerHTML: '' }};
const sandbox = {{
  console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout() {{}},
  localStorage: {{ getItem: () => null, setItem() {{}}, removeItem() {{}} }},
  sessionStorage: {{ getItem: () => null, setItem() {{}}, removeItem() {{}} }},
  window: {{}},
  document: {{ addEventListener() {{}}, querySelectorAll: () => [], activeElement: null }},
  $: (id) => (id === 'ctxRevisionChip' ? revEl : null),
  hasEda: () => true,
  PANEL_COLLAPSE_MIN_PX: 80,
  isElementVisuallyCollapsed: () => false,
  returnPanelFocus: () => true,
  scheduleHeatmapRender() {{}},
  state: {{
    filename: 'PCB.epro2',
    boardToken: 'tok-old',
    boardDirty: true,
    loadedDocumentUuid: 'doc-1',
    loadedBoardIdentity: {{ projectUuid: 'proj-1' }},
    gitRevision: {{ branch: 'main', short_commit: 'ea7f230', dirty: true, display: 'main @ea7f230*' }},
    vcs: {{
      repoRoot: '/repo',
      boardPath: 'PCB.epro2',
      initialized: true,
      branch: 'main',
      editorPending: true,
      boardStatus: {{ state: 'clean' }},
      headCommit: {{ commit_id: 'ea7f230b1234', branch: 'main', message: 'Revert' }},
      commits: [{{ commit_id: 'ea7f230b1234', branch: 'main', message: 'Revert', parent_ids: [], timestamp_utc: '2026-12-22T09:00:00Z' }}],
      branches: [{{ name: 'main', commit_id: 'ea7f230b1234', is_current: true }}],
      tags: [],
      locks: [],
      ledger: [],
    }},
  }},
  CHECK_TARGET_LABELS: {{}},
  checkTargetLabel: (t) => String(t || ''),
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  vcsFormatShortTime: (t) => String(t || ''),
  vcsGetActiveLockState: () => ({{ status: 'unlocked', lock: null, remainingSec: 0 }}),
  AppStore: {{
    selection: {{ ws: 'versions', kind: 'workdir', id: '__WORKDIR__' }},
    select(s) {{ this.selection = s; }},
    get: () => ({{
      project: {{ connected: true, initialized: true, name: 'PCB' }},
      board: {{ displayName: 'PCB.epro2', loaded: true }},
      revision: {{ branch: 'main', sha: 'ea7f230b1234', dirty: false }},
      baseline: {{ ref: null }},
      conditions: {{}},
      lock: {{ status: 'unlocked', owner: '', remainingSec: 0 }},
      freshness: {{}},
    }}),
  }},
  Bus: {{ on() {{}} }},
  EDS: {{
    formatOwnerShort: (s) => String(s || ''),
    formatDuration: (s) => String(s) + 's',
    formatConditionsChip: () => '',
    VerdictBadge: (l) => '<span>' + l + '</span>',
    RoleBadge: (r) => '<span>' + r + '</span>',
    InspectorSection: (t, b) => '<section><h4>' + t + '</h4>' + b + '</section>',
    TechDetails: () => '',
    EmptyState: (o) => '<div>' + o.title + '</div>',
  }},
  Router: {{
    register(id, mod) {{ registered[id] = mod; }},
    current: () => 'versions',
    refreshActive() {{}},
    renderInspector() {{}},
  }},
}};
sandbox.window = sandbox;
let liveSrc = 'DRIFTED_CANVAS_SRC';
sandbox.readEdaProjectContext = async () => ({{ hasOpenPcb: true, documentUuid: 'doc-1', projectUuid: 'proj-1' }});
sandbox.verifyCanvasBeforeWrite = async () => {{}};
sandbox.markCanvasDirty = () => {{ sandbox.state.boardDirty = true; }};
sandbox.handleReadCurrentPcb = async () => {{
  sandbox.state.boardToken = 'tok-restored';
  sandbox.state.boardDirty = false;
  return {{ board_token: 'tok-restored' }};
}};
sandbox.eda = {{
  sys_FileManager: {{
    getDocumentSource: async () => liveSrc,
    setDocumentSource: async (s) => {{ liveSrc = s; return true; }},
  }},
  pcb_Document: {{ save: async () => true }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({protocol_path}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({shell_path}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({wb_path}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({ws_versions_path}, 'utf8'), sandbox);

(async () => {{
  const ctx = sandbox.AppStore.get();
  const panel = {{ innerHTML: '', querySelector: () => null, querySelectorAll: () => [] }};
  registered.versions.render(panel, ctx);
  const insHtml = registered.versions.renderInspector(sandbox.AppStore.selection, ctx);

  // Top bar with editorPending=true -> dirty asterisk; with editorPending=false (even though outer gitRevision.dirty=true) -> clean!
  sandbox.renderContextBar(ctx);
  const chipPending = revEl.innerHTML;
  sandbox.state.vcs.editorPending = false;
  sandbox.renderContextBar(ctx);
  const chipClean = revEl.innerHTML;

  // Normal resume with drifted live source still blocks; force=true succeeds and restores liveSrc!
  const wb = vm.runInContext('WorkbenchBridge', sandbox);
  const cmd = {{
    action: 'restore', board_token: 'tok-old', expected_source: 'EXPECTED_OLD',
    restore_source: 'RESTORED_TARGET', document_uuid: 'doc-1', project_uuid: 'proj-1',
  }};
  const normalRes = await wb.execute(cmd, true);
  const forceRes = await wb.execute({{ ...cmd, force: true }}, true);

  console.log(JSON.stringify({{
    panelHtml: panel.innerHTML,
    insHtml,
    chipPending,
    chipClean,
    normalOk: normalRes.ok,
    normalErr: normalRes.error,
    forceOk: forceRes.ok,
    forceVerified: forceRes.source_verified,
    finalLiveSrc: liveSrc,
  }}));
}})();
"""
    res = _run_node(script)
    assert "与当前提交一致" not in res["panelHtml"]
    assert "待同步至画布" in res["panelHtml"]
    assert "btnWsvForceResumeEditorSync" in res["panelHtml"]
    assert "强制覆盖画布" in res["panelHtml"]
    assert "待同步至 EDA 画布" in res["insHtml"]
    assert "与当前提交一致" not in res["insHtml"]

    assert "main @ea7f230*" in res["chipPending"]
    assert "main @ea7f230*" not in res["chipClean"]
    assert "main @ea7f230" in res["chipClean"]

    assert res["normalOk"] is False
    assert "画布有未提交修改" in res["normalErr"]
    assert res["forceOk"] is True
    assert res["forceVerified"] is True
    assert res["finalLiveSrc"] == "RESTORED_TARGET"


@pytest.mark.node
def test_collapsed_panel_inert_focus_and_host_escape_forwarding() -> None:
    """Minimized plugin window must mark iframe inert, release focusin back to PCB canvas,
    and forward Escape trapped inside the collapsed dialog to the PCB canvas."""
    dist_index_path = json.dumps(str(REPO_ROOT / "jlc-extension" / "dist" / "index.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const code = fs.readFileSync({dist_index_path}, 'utf8');
const dialogListeners = {{}};
const docListeners = {{}};
const winListeners = {{}};
const canvasEvents = [];
let canvasFocused = 0;

class FakeKeyEvent {{
  constructor(type, init) {{
    this.type = type;
    Object.assign(this, init || {{}});
  }}
}}

const pcbCanvas = {{
  tagName: 'CANVAS',
  tabIndex: 0,
  hasAttribute: (n) => n === 'tabindex',
  getBoundingClientRect: () => ({{ left: 0, top: 0, right: 1280, bottom: 800, width: 1280, height: 800 }}),
  closest: () => null,
  focus: () => {{ canvasFocused += 1; hostDoc.activeElement = pcbCanvas; }},
  dispatchEvent: (ev) => {{ canvasEvents.push({{ type: ev.type, key: ev.key, forwarded: Boolean(ev.__eprjphysForwarded) }}); return true; }},
}};

const attrs = new Map();
const makeEl = (tag, extra) => Object.assign({{
  nodeType: 1,
  tagName: tag,
  style: {{ setProperty() {{}}, removeProperty() {{}}, getPropertyValue: () => '' }},
  children: [],
  dataset: {{}},
  isConnected: true,
  getAttribute: (k) => attrs.get(extra && extra.id ? extra.id + ':' + k : k) ?? null,
  setAttribute: (k, v) => attrs.set(extra && extra.id ? extra.id + ':' + k : k, String(v)),
  removeAttribute: (k) => attrs.delete(extra && extra.id ? extra.id + ':' + k : k),
  contains: () => false,
  closest: () => null,
  querySelector: () => null,
  querySelectorAll: () => [],
  getBoundingClientRect: () => ({{ left: 100, top: 20, right: 260, bottom: 56, width: 160, height: 36 }}),
  addEventListener() {{}},
  removeEventListener() {{}},
  blur: () => {{ hostDoc.activeElement = hostDoc.body; }},
}}, extra || {{}});

const collapseBtn = makeEl('I', {{ id: 'btnFold', dataset: {{ test: 'fold-down' }}, getBoundingClientRect: () => ({{ left: 220, top: 24, right: 240, bottom: 44, width: 20, height: 20 }}) }});
const titleEl = makeEl('SPAN', {{ id: 'title', textContent: 'EprjPhys', matches: (s) => s === '.dialog-title' }});
const header = makeEl('DIV', {{
  id: 'header',
  children: [titleEl, collapseBtn],
  querySelector: (s) => (s.includes('fold-up') ? collapseBtn : null),
  contains: (el) => el === header || el === titleEl || el === collapseBtn,
}});
collapseBtn.parentElement = header;
titleEl.parentElement = header;
const iframe = makeEl('IFRAME', {{
  id: 'eprjphys_main_panel',
  src: '/iframe/index.html',
  inert: false,
  getAttribute: (k) => (k === 'src' ? '/iframe/index.html' : (attrs.get('eprjphys_main_panel:' + k) ?? null)),
  getBoundingClientRect: () => ({{ left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }}),
  contentWindow: {{ document: {{ activeElement: {{ blur() {{}} }} }}, blur() {{}} }},
}});
const body = makeEl('DIV', {{
  id: 'body',
  contains: (el) => el === body || el === iframe,
  getBoundingClientRect: () => ({{ left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }}),
}});
iframe.parentElement = body;
const nativeDialog = makeEl('DIV', {{ id: 'nativeDialog', children: [header, body] }});
body.parentElement = nativeDialog;
header.parentElement = nativeDialog;
const dialog = makeEl('DIV', {{
  id: 'eprjphys_main_panel_dialog_box',
  children: [nativeDialog],
  contains: (el) => el === dialog || el === nativeDialog || el === header || el === body || el === iframe || el === collapseBtn || el === titleEl,
  querySelector: (s) => {{
    if (s.includes('lc_modal_dialog__body')) return body;
    if (s.includes('lc_modal_dialog__header')) return header;
    return null;
  }},
  addEventListener: (ev, fn) => {{ (dialogListeners[ev] ||= []).push(fn); }},
  removeEventListener: (ev, fn) => {{ dialogListeners[ev] = (dialogListeners[ev] || []).filter((f) => f !== fn); }},
}});
nativeDialog.parentElement = dialog;
iframe.closest = (s) => (s.includes('dialog_box') ? dialog : null);

const hostDoc = {{
  body: {{ tagName: 'BODY', clientWidth: 1280, clientHeight: 800 }},
  documentElement: {{ tagName: 'HTML', clientWidth: 1280, clientHeight: 800 }},
  head: {{ appendChild() {{}} }},
  hidden: false,
  hasFocus: () => true,
  activeElement: collapseBtn,
  getElementById: (id) => (id === 'eprjphys_main_panel_dialog_box' ? dialog : (id === 'eprjphys_main_panel' ? iframe : null)),
  querySelector: () => null,
  querySelectorAll: (s) => (s === 'canvas' ? [pcbCanvas] : (s === 'iframe' ? [iframe] : [])),
  createElement: () => makeEl('STYLE'),
  addEventListener: (ev, fn) => {{ (docListeners[ev] ||= []).push(fn); }},
  removeEventListener: (ev, fn) => {{ docListeners[ev] = (docListeners[ev] || []).filter((f) => f !== fn); }},
}};
const hostWin = {{
  document: hostDoc,
  innerWidth: 1280,
  innerHeight: 800,
  KeyboardEvent: FakeKeyEvent,
  getComputedStyle: (el) => ({{
    display: (el === iframe || el === body) ? 'none' : 'block',
    visibility: 'visible',
    opacity: '1',
    position: 'fixed',
  }}),
  focus() {{}},
  addEventListener(ev, fn, capture) {{
    if (ev === 'keydown' && capture) (winListeners[ev] ||= []).push(fn);
  }},
  removeEventListener(ev, fn, capture) {{
    if (ev === 'keydown' && capture) winListeners[ev] = winListeners[ev].filter(f => f !== fn);
  }},
}};
hostDoc.defaultView = hostWin;
hostWin.window = hostWin;
hostWin.parent = hostWin;
hostWin.top = hostWin;

const ctx = vm.createContext({{
  window: hostWin,
  document: hostDoc,
  console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout() {{}},
  URL,
}});
vm.runInContext(code, ctx);
const api = ctx.edaEsbuildExportName;

const syncRes = api.syncCollapsedPanelLayout('eprjphys_main_panel', {{ requestFold: true }});
const inertWhenCollapsed = iframe.inert;
const activeAfterCollapse = hostDoc.activeElement === pcbCanvas;

// Focus may return to a title button, but an EDA editor must keep its own focus.
const assert = require('node:assert/strict');
assert.equal(dialogListeners.focusin.length, 1);
assert.equal(winListeners.keydown.length, 1);
hostDoc.activeElement = collapseBtn;
dialogListeners.focusin[0]();
assert.equal(hostDoc.activeElement, pcbCanvas);
const editor = {{ tagName: 'INPUT' }};
hostDoc.activeElement = editor;
dialogListeners.focusin[0]();
winListeners.keydown[0]({{ key: 'Escape', target: editor }});
assert.equal(hostDoc.activeElement, editor);
assert.equal(canvasEvents.length, 0);
assert.equal((docListeners.keydown || []).length, 0);

// Simulate focus returning to collapseBtn inside collapsed dialog, then Escape pressed during PCB routing
hostDoc.activeElement = collapseBtn;
let escPrevented = false;
let escStopped = false;
for (const fn of (winListeners.keydown || [])) {{
  fn({{
    key: 'Escape',
    target: collapseBtn,
    preventDefault() {{ escPrevented = true; }},
    stopImmediatePropagation() {{ escStopped = true; }},
  }});
}}
const activeAfterEsc = hostDoc.activeElement === pcbCanvas;

// Expand restores iframe.inert = false and detaches collapsed keydown/focusin watchers
api.restoreExpandedPanelLayout('eprjphys_main_panel');
const inertAfterExpand = iframe.inert;
const keyListenersAfterExpand = (winListeners.keydown || []).length;
assert.equal(dialogListeners.focusin.length, 0);

console.log(JSON.stringify({{
  collapsed: syncRes.collapsed,
  inertWhenCollapsed,
  activeAfterCollapse,
  escPrevented,
  escStopped,
  activeAfterEsc,
  canvasEvents,
  inertAfterExpand,
  keyListenersAfterExpand,
}}));
"""
    res = _run_node(script)
    assert res["collapsed"] is True
    assert res["inertWhenCollapsed"] is True
    assert res["activeAfterCollapse"] is True
    assert res["escPrevented"] is True
    assert res["escStopped"] is True
    assert res["activeAfterEsc"] is True
    assert any(ev["type"] == "keydown" and ev["key"] == "Escape" and ev["forwarded"] for ev in res["canvasEvents"])
    assert res["inertAfterExpand"] is False
    assert res["keyListenersAfterExpand"] == 0


@pytest.mark.node
def test_workbench_bridge_canonical_jsonl_readback_and_reserialization() -> None:
    """EasyEDA Pro re-serializing HEAD/CANVAS/updateTime/floats after setDocumentSource must not
    abort restore with '恢复后源码回读不一致。', while a true no-op setDocumentSource still fails."""
    protocol_path = json.dumps(str(SRC_JS / "bridge_protocol.js"))
    wb_path = json.dumps(str(SRC_JS / "workbench_bridge.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const restoreSrc = [
  '["DOCTYPE","PCB","1.8"]',
  '["HEAD",{{"editorVersion":"4.1.126","updateTime":1000}}]',
  '["CANVAS",{{"zoom":1.0,"x":0,"y":0}}]',
  '["LINE","e1","GND",1,10.0,20.0,30.0,40.0]',
].join('\\n');

const reserializedSrc = [
  '["DOCTYPE","PCB","1.8"]',
  '["HEAD",{{"updateTime":9999,"editorVersion":"4.1.128"}}]',
  '["CANVAS",{{"zoom":2.5,"x":12,"y":34}}]',
  '["LINE","e1","GND",1,10,20,30,40]',
].join('\\r\\n') + '\\r\\n';

const extraMetaSrc = reserializedSrc + '["ATTR","e99","transient","v"]\\n';

let liveSrc = '["DOCTYPE","PCB","1.8"]\\n["LINE","e2","VCC",1,0,0,5,5]\\n';
let mode = 'reserialize';
const sandbox = {{
  console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout() {{}},
  window: {{ addEventListener() {{}} }},
  state: {{
    boardToken: 'tok-1',
    boardDirty: false,
    loadedDocumentUuid: 'doc-1',
    loadedBoardIdentity: {{ projectUuid: 'proj-1' }},
  }},
  readEdaProjectContext: async () => ({{ hasOpenPcb: true, documentUuid: 'doc-1', projectUuid: 'proj-1' }}),
  verifyCanvasBeforeWrite: async () => {{}},
  markCanvasDirty: () => {{ sandbox.state.boardDirty = true; }},
  handleReadCurrentPcb: async () => {{
    sandbox.state.boardToken = 'tok-2';
    sandbox.state.boardDirty = false;
    return {{ board_token: 'tok-2' }};
  }},
  eda: {{
    sys_FileManager: {{
      getDocumentSource: async () => liveSrc,
      setDocumentSource: async () => {{
        if (mode === 'reserialize') liveSrc = reserializedSrc;
        else if (mode === 'extra_meta') liveSrc = extraMetaSrc;
        // mode === 'noop' leaves liveSrc unchanged
        return true;
      }},
    }},
    pcb_Document: {{ save: async () => true }},
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({protocol_path}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({wb_path}, 'utf8'), sandbox);
const wb = vm.runInContext('WorkbenchBridge', sandbox);

(async () => {{
  const cmd = {{
    action: 'restore', board_token: 'tok-1', expected_source: liveSrc,
    restore_source: restoreSrc, document_uuid: 'doc-1', project_uuid: 'proj-1',
  }};

  // 1) Normal restore where EasyEDA re-serializes HEAD/CANVAS/updateTime/floats succeeds
  mode = 'reserialize';
  const r1 = await wb.execute(cmd, false);

  // 2) Force resume where EasyEDA adds extra transient record still proceeds to save + backend inspect
  liveSrc = '["DOCTYPE","PCB","1.8"]\\n["LINE","e3","3V3",1,1,1,2,2]\\n';
  sandbox.state.boardToken = 'tok-stale';
  sandbox.state.boardDirty = true;
  mode = 'extra_meta';
  const r2 = await wb.execute({{ ...cmd, force: true }}, true);

  // 3) Silent no-op setDocumentSource (live unchanged) still fails with '恢复后源码回读不一致。'
  liveSrc = '["DOCTYPE","PCB","1.8"]\\n["LINE","e4","5V",1,1,1,2,2]\\n';
  sandbox.state.boardToken = 'tok-1';
  sandbox.state.boardDirty = false;
  mode = 'noop';
  const r3 = await wb.execute({{ ...cmd, expected_source: liveSrc }}, false);

  console.log(JSON.stringify({{
    r1Ok: r1.ok, r1Verified: r1.source_verified, r1Err: r1.error,
    r2Ok: r2.ok, r2Verified: r2.source_verified, r2Err: r2.error,
    r3Ok: r3.ok, r3Err: r3.error,
  }}));
}})();
"""
    res = _run_node(script)
    assert res["r1Ok"] is True and res["r1Verified"] is True, res["r1Err"]
    assert res["r2Ok"] is True and res["r2Verified"] is True, res["r2Err"]
    assert res["r3Ok"] is False
    assert "恢复后源码回读不一致" in res["r3Err"]


@pytest.mark.node
def test_minimize_keeps_native_eda_window_and_workspace() -> None:
    """Native minimize must preserve the live iframe even when closeIFrame is available."""
    dist_index_path = json.dumps(str(REPO_ROOT / "jlc-extension" / "dist" / "index.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const code = fs.readFileSync({dist_index_path}, 'utf8');
const storage = new Map();
const closedIds = [];
let openCount = 0;
let capturedCb = null;
const bodyChildren = [];
let canvasFocused = 0;

const pcbCanvas = {{
  tagName: 'CANVAS',
  tabIndex: 0,
  hasAttribute: (n) => n === 'tabindex',
  getBoundingClientRect: () => ({{ left: 0, top: 0, right: 1280, bottom: 800, width: 1280, height: 800 }}),
  closest: () => null,
  focus: () => {{ canvasFocused += 1; hostDoc.activeElement = pcbCanvas; }},
}};

function makeEl(tag) {{
  const attrs = new Map();
  const listeners = {{}};
  const el = {{
    nodeType: 1,
    tagName: tag.toUpperCase(),
    id: '',
    textContent: '',
    style: {{ cssText: '', setProperty() {{}}, removeProperty() {{}}, getPropertyValue: () => '' }},
    children: [],
    isConnected: true,
    parentElement: null,
    getAttribute: (k) => attrs.get(k) ?? null,
    setAttribute: (k, v) => attrs.set(k, String(v)),
    removeAttribute: (k) => attrs.delete(k),
    appendChild(child) {{ child.parentElement = el; el.children.push(child); return child; }},
    removeChild(child) {{ const idx = el.children.indexOf(child); if (idx >= 0) el.children.splice(idx, 1); child.parentElement = null; }},
    remove() {{ if (el.parentElement) el.parentElement.removeChild(el); el.isConnected = false; }},
    contains: (node) => node === el || el.children.some((c) => c.contains(node)),
    addEventListener(ev, fn) {{ (listeners[ev] ||= []).push(fn); }},
    removeEventListener(ev, fn) {{ listeners[ev] = (listeners[ev] || []).filter((f) => f !== fn); }},
    click() {{ (listeners.click || []).forEach((fn) => fn({{ stopPropagation() {{}}, preventDefault() {{}} }})); }},
    getBoundingClientRect: () => ({{ left: 1000, top: 44, right: 1152, bottom: 76, width: 152, height: 32 }}),
  }};
  return el;
}}

const iframe = makeEl('iframe');
iframe.id = 'eprjphys_main_panel';
iframe.setAttribute('src', '/iframe/index.html');
iframe.contentWindow = {{ Router: {{ current: () => 'versions' }}, document: {{ activeElement: {{ blur() {{}} }} }}, blur() {{}} }};

const hostDoc = {{
  body: {{
    tagName: 'BODY',
    clientWidth: 1280,
    clientHeight: 800,
    appendChild(child) {{ child.parentElement = hostDoc.body; bodyChildren.push(child); return child; }},
    removeChild(child) {{ const idx = bodyChildren.indexOf(child); if (idx >= 0) bodyChildren.splice(idx, 1); child.parentElement = null; }},
  }},
  documentElement: {{ tagName: 'HTML', clientWidth: 1280, clientHeight: 800 }},
  head: {{ appendChild() {{}} }},
  hidden: false,
  hasFocus: () => true,
  activeElement: iframe,
  getElementById: (id) => {{
    if (id === 'eprjphys_main_panel') return iframe;
    return bodyChildren.find((c) => c.id === id) || null;
  }},
  querySelector: () => null,
  querySelectorAll: (s) => (s === 'canvas' ? [pcbCanvas] : (s === 'iframe' ? [iframe] : [])),
  createElement: (tag) => makeEl(tag),
  addEventListener() {{}},
  removeEventListener() {{}},
}};

const hostWin = {{
  document: hostDoc,
  innerWidth: 1280,
  innerHeight: 800,
  localStorage: {{
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
  }},
  getComputedStyle: () => ({{ display: 'block', visibility: 'visible', opacity: '1', position: 'fixed' }}),
  focus() {{}},
  addEventListener() {{}},
  removeEventListener() {{}},
}};
hostDoc.defaultView = hostWin;
hostWin.window = hostWin;
hostWin.parent = hostWin;
hostWin.top = hostWin;

const eda = {{
  sys_IFrame: {{
    openIFrame: async (_p, _w, _h, _id, opts) => {{
      openCount += 1;
      capturedCb = opts && opts.buttonCallbackFn;
      return true;
    }},
    closeIFrame: async (id) => {{
      closedIds.push(id);
      return true;
    }},
  }},
}};
hostWin.eda = eda;

const ctx = vm.createContext({{
  window: hostWin,
  document: hostDoc,
  eda,
  console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout() {{}},
  URL,
}});
vm.runInContext(code, ctx);
const api = ctx.edaEsbuildExportName;

(async () => {{
  await api.eprjphysWorkbenchReveal();
  capturedCb('minimize');
  await new Promise((r) => setTimeout(r, 0));
  console.log(JSON.stringify({{
    closedIds, openCount,
    barMounted: Boolean(hostDoc.getElementById('eprjphys-floating-restore-bar')),
    savedWs: storage.has('eprjphys_restore_ws'),
  }}));
}})();
"""
    res = _run_node(script)
    assert res["closedIds"] == []
    assert res["barMounted"] is False
    assert res["savedWs"] is False
    assert res["openCount"] == 1


@pytest.mark.node
def test_vcs_refresh_all_parallelizes_log_and_ledger() -> None:
    """vcsRefreshAll dispatches /vcs/log and /vcs/ledger concurrently, isolates failures,
    skips follow-ups on uninitialized repos, and guards stale refreshes after allSettled."""
    vcs_client_path = json.dumps(str(SRC_JS / "vcs_client.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

function defer() {{
  let resolve, reject;
  const promise = new Promise((res, rej) => {{ resolve = res; reject = rej; }});
  return {{ promise, resolve, reject }};
}}

const requests = [];
const banners = [];
const statusGates = [];
const logGates = [];
const ledgerGates = [];

const sandbox = {{
  console, Date, Math, Array, Object, Promise, Set, Map, RegExp, Error, JSON,
  setTimeout, clearTimeout,
  setInterval: () => 0,
  clearInterval: () => {{}},
  window: {{}},
  document: {{ getElementById: () => null, querySelectorAll: () => [] }},
  state: {{
    clearingVault: false,
    boardToken: 'tok-1',
    workspaceError: '',
    workspaceErrorDetail: '',
    vcs: {{
      repoRoot: '/repo',
      boardPath: 'board.epro2',
      initialized: true,
      branch: 'main',
      headCommit: null,
      commits: [],
      branches: [],
      tags: [],
      locks: [],
      ledger: [],
      editorPending: false,
      diffBaseRef: 'HEAD',
      diffHeadRef: '__WORKDIR__',
      initialDiffPair: null,
      reviewOwnsPair: false,
    }},
  }},
  AppStore: {{ refresh() {{}} }},
  Router: {{
    current: () => 'versions',
    refreshActive() {{}},
    renderInspector() {{}},
    updateBadges() {{}},
    updateToolbar() {{}},
  }},
  Bus: {{ on() {{}}, emit() {{}} }},
  showBanner(msg, lvl) {{ banners.push({{ msg, lvl }}); }},
  showErrorBanner(err, ctx) {{ banners.push({{ err: String(err && err.message || err), ctx }}); }},
  bridgeRequest: async (path, method, body) => {{
    requests.push({{ path, method, body }});
    if (path === '/api/v1/vcs/status' && statusGates.length > 0) {{
      return await statusGates.shift().promise;
    }}
    if (path === '/api/v1/vcs/log' && logGates.length > 0) {{
      return await logGates.shift().promise;
    }}
    if (path === '/api/v1/vcs/ledger' && ledgerGates.length > 0) {{
      return await ledgerGates.shift().promise;
    }}
    if (path === '/api/v1/vcs/status') {{
      return {{
        initialized: true, branch: 'main', head_commit: {{ commit_id: 'c2' }},
        locks: [], branches: [], tags: [],
      }};
    }}
    if (path === '/api/v1/vcs/log') {{
      return {{ commits: [{{ commit_id: 'c2' }}, {{ commit_id: 'c1' }}] }};
    }}
    if (path === '/api/v1/vcs/ledger') return {{ ledger: [{{ id: 'l1' }}] }};
    return {{ ok: true }};
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({vcs_client_path}, 'utf8'), sandbox);

const flushMicrotasks = async () => {{
  for (let i = 0; i < 6; i++) await Promise.resolve();
}};

(async () => {{
  // 1) Concurrent dispatch: both /vcs/log and /vcs/ledger start before either resolves
  requests.length = 0;
  const st1 = defer();
  const lg1 = defer();
  const ld1 = defer();
  statusGates.push(st1);
  logGates.push(lg1);
  ledgerGates.push(ld1);

  const p1 = sandbox.vcsRefreshAll({{ silent: true }});
  await flushMicrotasks();
  const pathsBeforeStatus = requests.map((r) => r.path);

  st1.resolve({{
    initialized: true, branch: 'main', head_commit: {{ commit_id: 'c2' }},
    locks: [], branches: [], tags: [],
  }});
  await flushMicrotasks();
  const pathsBeforeLogOrLedgerSettle = requests.map((r) => r.path);
  const logReqBody = requests.find((r) => r.path === '/api/v1/vcs/log')?.body || null;
  const ledgerReqBody = requests.find((r) => r.path === '/api/v1/vcs/ledger')?.body || null;

  // Resolve ledger before log to prove order independence
  ld1.resolve({{ ledger: [{{ id: 'led-1' }}] }});
  lg1.resolve({{ commits: [{{ commit_id: 'c2' }}, {{ commit_id: 'c1' }}] }});
  await p1;
  const commitsAfter1 = sandbox.state.vcs.commits.map((c) => c.commit_id);
  const ledgerAfter1 = sandbox.state.vcs.ledger.map((e) => e.id);
  const pairAfter1 = sandbox.state.vcs.initialDiffPair;

  // 2) Uninitialized repository skips both /vcs/log and /vcs/ledger and clears slices
  requests.length = 0;
  const stUninit = defer();
  statusGates.push(stUninit);
  const pUninit = sandbox.vcsRefreshAll({{ silent: true }});
  stUninit.resolve({{
    initialized: false, branch: null, head_commit: null,
    locks: [], branches: [], tags: [],
  }});
  await pUninit;
  const uninitPaths = requests.map((r) => r.path);
  const uninitCommits = sandbox.state.vcs.commits;
  const uninitLedger = sandbox.state.vcs.ledger;

  // 3) Partial failure isolation: log rejects, ledger succeeds
  const lgFail = defer();
  const ldOk = defer();
  logGates.push(lgFail);
  ledgerGates.push(ldOk);
  const pLogFail = sandbox.vcsRefreshAll({{ silent: true }});
  await flushMicrotasks();
  lgFail.reject(new Error('log boom'));
  ldOk.resolve({{ entries: [{{ id: 'led-ok' }}] }});
  await pLogFail;
  const commitsWhenLogFailed = sandbox.state.vcs.commits;
  const ledgerWhenLogFailed = sandbox.state.vcs.ledger.map((e) => e.id);

  // 4) Partial failure isolation: ledger rejects, log succeeds
  const lgOk = defer();
  const ldFail = defer();
  logGates.push(lgOk);
  ledgerGates.push(ldFail);
  const pLedFail = sandbox.vcsRefreshAll({{ silent: true }});
  await flushMicrotasks();
  lgOk.resolve({{ commits: [{{ commit_id: 'c4' }}, {{ commit_id: 'c3' }}] }});
  ldFail.reject(new Error('ledger boom'));
  await pLedFail;
  const commitsWhenLedgerFailed = sandbox.state.vcs.commits.map((c) => c.commit_id);
  const ledgerWhenLedgerFailed = sandbox.state.vcs.ledger;

  // 5) Stale refresh cancellation while concurrent log/ledger are in flight
  sandbox.state.vcs.diffBaseRef = 'HEAD';
  sandbox.state.vcs.diffHeadRef = '__WORKDIR__';
  sandbox.state.vcs.initialDiffPair = null;
  const stOld = defer();
  const lgOld = defer();
  const ldOld = defer();
  const stNew = defer();
  const lgNew = defer();
  const ldNew = defer();
  statusGates.push(stOld, stNew);
  logGates.push(lgOld, lgNew);
  ledgerGates.push(ldOld, ldNew);

  const pOld = sandbox.vcsRefreshAll({{ silent: true }});
  stOld.resolve({{
    initialized: true, branch: 'old-branch', head_commit: {{ commit_id: 'old2' }},
    locks: [], branches: [], tags: [],
  }});
  await flushMicrotasks();

  // Start newer refresh while older refresh is awaiting Promise.allSettled([log, ledger])
  const pNew = sandbox.vcsRefreshAll({{ silent: true }});
  stNew.resolve({{
    initialized: true, branch: 'new-branch', head_commit: {{ commit_id: 'new2' }},
    locks: [], branches: [], tags: [],
  }});
  await flushMicrotasks();
  lgNew.resolve({{ commits: [{{ commit_id: 'new2' }}, {{ commit_id: 'new1' }}] }});
  ldNew.resolve({{ ledger: [{{ id: 'new-led' }}] }});
  await pNew;

  // Now settle older refresh's in-flight log (resolved) and ledger (rejected)
  lgOld.resolve({{ commits: [{{ commit_id: 'old2' }}, {{ commit_id: 'old1' }}] }});
  ldOld.reject(new Error('old ledger failure'));
  await pOld;

  console.log(JSON.stringify({{
    pathsBeforeStatus,
    pathsBeforeLogOrLedgerSettle,
    logReqBody,
    ledgerReqBody,
    commitsAfter1,
    ledgerAfter1,
    pairAfter1,
    uninitPaths,
    uninitCommits,
    uninitLedger,
    commitsWhenLogFailed,
    ledgerWhenLogFailed,
    commitsWhenLedgerFailed,
    ledgerWhenLedgerFailed,
    staleFinalCommits: sandbox.state.vcs.commits.map((c) => c.commit_id),
    staleFinalLedger: sandbox.state.vcs.ledger.map((e) => e.id),
    staleFinalBaseRef: sandbox.state.vcs.diffBaseRef,
    staleFinalHeadRef: sandbox.state.vcs.diffHeadRef,
    staleFinalInitialPair: sandbox.state.vcs.initialDiffPair,
  }}));
}})();
"""
    res = _run_node(script)
    assert res["pathsBeforeStatus"] == ["/api/v1/vcs/status"]
    assert res["pathsBeforeLogOrLedgerSettle"] == [
        "/api/v1/vcs/status",
        "/api/v1/vcs/log",
        "/api/v1/vcs/ledger",
    ]
    assert res["logReqBody"] == {"repo_root": "/repo", "limit": 30}
    assert res["ledgerReqBody"] == {"repo_root": "/repo", "action": "ledger", "limit": 30}
    assert res["commitsAfter1"] == ["c2", "c1"]
    assert res["ledgerAfter1"] == ["led-1"]
    assert res["pairAfter1"] == ["c1", "c2"]

    assert res["uninitPaths"] == ["/api/v1/vcs/status"]
    assert res["uninitCommits"] == []
    assert res["uninitLedger"] == []

    assert res["commitsWhenLogFailed"] == []
    assert res["ledgerWhenLogFailed"] == ["led-ok"]

    assert res["commitsWhenLedgerFailed"] == ["c4", "c3"]
    assert res["ledgerWhenLedgerFailed"] == []

    assert res["staleFinalCommits"] == ["new2", "new1"]
    assert res["staleFinalLedger"] == ["new-led"]
    assert res["staleFinalBaseRef"] == "new1"
    assert res["staleFinalHeadRef"] == "new2"
    assert res["staleFinalInitialPair"] == ["new1", "new2"]





