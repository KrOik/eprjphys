"""Targeted unit tests for Signoff, Versions, Review, and Analytics UI QA fixes."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_JS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js"
SRC_CSS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "css"


def _run_node(script: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    proc = subprocess.run(
        [node, "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"Node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip())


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

    assert "只读完整性校验通过" not in fail_html
    assert "完整性校验未通过" in fail_html
    assert "FORMAT_JSON_LINE_INVALID" in fail_html
    assert "Malformed JSON record in PCB file" in fail_html
    assert "PCB/1.epcb:42" in fail_html
    assert "FORMAT_MISSING_FIELD" in fail_html
    assert "Missing required pad attribute" in fail_html
    assert "PCB/1.epcb:99" in fail_html
    assert "签核检查项" not in fail_html

    assert "只读完整性校验通过" in pass_html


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
    assert "与 HEAD 一致" in clean_panel
    assert "未提交改动" not in clean_panel
    assert "feat/pdn-via-opt @deadbee" in clean_ins
    assert "与 HEAD 一致" in clean_ins

    dirty_panel = res["dirty"]["panelHtml"]
    dirty_ins = res["dirty"]["insHtml"]
    assert "feat/pdn-via-opt @deadbee*" in dirty_panel
    assert "未提交改动" in dirty_panel
    assert "有未提交改动" in dirty_ins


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


def test_analytics_localization_head_label_and_dropdown_disambiguation() -> None:
    """Analytics localizes audit/padcheck errors, avoids HEAD overlap, disambiguates dropdowns."""
    ws_analytics_path = json.dumps(str(SRC_JS / "ws_analytics.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const registered = {{}};
const sandbox = {{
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
    getMetricSpec: () => null,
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
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({ws_analytics_path}, 'utf8'), sandbox);

const ctx = {{ project: {{ connected: true }} }};
const panel = {{ innerHTML: '', querySelector: () => null, querySelectorAll: () => [] }};
registered.analytics.render(panel, ctx);
console.log(JSON.stringify({{ html: panel.innerHTML }}));
"""
    res = _run_node(script)
    html = res["html"]

    # 1. Chinese localization (no raw English fallback)
    assert "格式审计错误" in html
    assert "焊盘检查错误" in html
    assert "format audit errors" not in html
    assert "padcheck errors" not in html

    # 2. Leftmost HEAD label shifted to text-anchor="start" and x >= 56
    assert 'class="eds-trend-head-lbl" x="56.0" y="20.0" text-anchor="start">HEAD</text>' in html
    assert 'class="eds-trend-head-lbl" x="52.0"' not in html
    # Rightmost HEAD label anchored at end so it doesn't clip right edge
    assert 'class="eds-trend-head-lbl" x="362.0" y="80.0" text-anchor="end">HEAD</text>' in html

    # 3. Dropdown options are disambiguated when commit/label repeats
    sel_a = re.search(r'<select id="wsaRevA"[^>]*>(.*?)</select>', html, re.S)
    assert sel_a is not None
    opts = re.findall(r"<option[^>]*>(.*?)</option>", sel_a.group(1))
    assert len(opts) == 2
    assert opts[0] != opts[1]
    assert "#1" in opts[0] and "12-16 09:10" in opts[0]
    assert "#2" in opts[1] and "12-16 10:25" in opts[1]
