"""Unit tests for Versions, Review toolbar, Analytics, and Workbench bridge panel UI."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from eprjphys.vcs.metric_catalog import catalog_as_dict
from node_helpers import run_node_json

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_JS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js"
SRC_CSS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "css"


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
    res = run_node_json(script)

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
    res = run_node_json(script)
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
    res = run_node_json(script)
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
  document: {{
    createElement: () => ({{ click() {{}}, remove() {{}} }}),
    body: {{ appendChild() {{}}, removeChild() {{}} }},
  }},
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
    if (path.endsWith('/status')) {{
      return {{
        initialized: true, branch: 'main', head_commit: {{ commit_id: 'head9999' }},
        locks: [], branches: [], tags: [],
      }};
    }}
    if (path.endsWith('/log')) return {{ commits: [] }};
    if (path.endsWith('/ledger')) return {{ ledger: [] }};
    return {{ ok: true }};
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({vcs_client_path}, 'utf8'), sandbox);

(async () => {{
  const invalidNames = [
    '-leading-dash', '--exec=evil', 'HEAD', '@', '.hidden', 'feat/.dot', 'release.lock', 'feat/x.lock',
  ];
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
    res = run_node_json(script)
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
      return {{
        initialized: true, branch: sandbox.state.vcs.branch,
        head_commit: sandbox.state.vcs.headCommit, locks: [],
        branches: sandbox.state.vcs.branches, tags: [],
      }};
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
  sg2.resolve({{
    initialized: true, branch: 'feat/new', head_commit: {{ commit_id: 'new99999' }},
    locks: [], branches: [], tags: [],
  }});
  await pRef2;
  const branchAfterNew = sandbox.state.vcs.branch;
  const diffInvalidated = sandbox.state.vcs.diffData === null;
  sg1.resolve({{
    initialized: true, branch: 'stale-old', head_commit: {{ commit_id: 'old00000' }},
    locks: [], branches: [], tags: [],
  }});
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
    res = run_node_json(script)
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
      commits: [{{
        commit_id: 'ea7f230b1234', branch: 'main', message: 'Revert',
        parent_ids: [], timestamp_utc: '2026-12-22T09:00:00Z',
      }}],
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

  // Top bar with editorPending=true -> dirty asterisk;
  // with editorPending=false (even though outer gitRevision.dirty=true) -> clean!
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
    res = run_node_json(script)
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
    res = run_node_json(script)
    assert res["r1Ok"] is True and res["r1Verified"] is True, res["r1Err"]
    assert res["r2Ok"] is True and res["r2Verified"] is True, res["r2Err"]
    assert res["r3Ok"] is False
    assert "恢复后源码回读不一致" in res["r3Err"]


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
    res = run_node_json(script)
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


@pytest.mark.node
def test_branch_switch_failed_editor_sync_refreshes_and_recovers_immediately() -> None:
    """Failed branch switch editor sync must refresh VCS state in finally, bind
    editorPendingCommitId, preserve the error banner, and allow first-click resume/force-resume."""
    vcs_client_path = json.dumps(str(SRC_JS / "vcs_client.js"))
    ws_versions_path = json.dumps(str(SRC_JS / "ws_versions.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

function defer() {{
  let resolve, reject;
  const promise = new Promise((res, rej) => {{ resolve = res; reject = rej; }});
  return {{ promise, resolve, reject }};
}}

const registered = {{}};
const requests = [];
const banners = [];
const errorBanners = [];
const events = [];
const reasonWaiters = [];

function waitForReason(reason) {{
  return new Promise((resolve) => {{
    reasonWaiters.push({{ reason, resolve }});
  }});
}}

const commitsByBranch = {{
  main: {{ commit_id: 'aaaa11110000', branch: 'main', message: 'main head', source_sha256: 'sha-main' }},
  'feat/new-rev': {{
    commit_id: 'bbbb22220000', branch: 'feat/new-rev', message: 'feat head', source_sha256: 'sha-feat',
  }},
}};

const backend = {{
  branch: 'main',
  editorPending: false,
  txId: 'tx-1',
  failNextStatus: false,
  statusGate: null,
  onStatusGateEnter: null,
  overrideHeadId: null,
}};

let confirmResult = true;
let executeMode = 'throw'; // 'throw' | 'copper_cancel' | 'ok'

const sandbox = {{
  console, Date, Math, Array, Object, Promise, Set, Map, RegExp, Error, JSON,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout() {{}},
  setInterval: () => 0,
  clearInterval() {{}},
  window: {{ localStorage: {{ getItem: () => null, setItem() {{}}, removeItem() {{}} }} }},
  document: {{ getElementById: () => null, querySelectorAll: () => [] }},
  hasEda: () => true,
  eda: {{
    sys_FileManager: {{
      getDocumentSource: async () => 'LIVE_SRC',
      setDocumentSource: async () => true,
    }},
    pcb_Document: {{ save: async () => true }},
  }},
  getValidatedBridgeBase: () => 'http://127.0.0.1:49620',
  isLoopbackEndpointUrl: () => true,
  readEdaProjectContext: async () => ({{ hasOpenPcb: true, documentUuid: 'doc-1', projectUuid: 'proj-1' }}),
  openSettingsConfirmModal: async () => confirmResult,
  WorkbenchBridge: {{
    assertBinding() {{}},
    execute: async (editor, resume, _verifyLegacy, checkCopper) => {{
      if (executeMode === 'throw') throw new Error('bridge write failed');
      if (executeMode === 'copper_cancel') {{
        await checkCopper('MODIFIED_COPPER_SRC');
      }}
      backend.editorPending = false;
      return {{ ok: true, source_verified: true, force: Boolean(editor.force), resume: Boolean(resume) }};
    }},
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
    clearingVault: false,
    filename: 'PCB.epro2',
    boardToken: 'tok-1',
    boardDirty: false,
    workspaceError: '',
    workspaceErrorDetail: '',
    loadedDocumentUuid: 'doc-1',
    loadedBoardIdentity: {{ projectUuid: 'proj-1' }},
    defaultOwner: 'human:engineer',
    vcs: {{
      repoRoot: '/repo',
      boardPath: 'PCB.epro2',
      workspaceManaged: true,
      initialized: true,
      branch: 'main',
      headCommit: commitsByBranch.main,
      boardStatus: {{ state: 'clean', source_sha256: 'sha-main' }},
      editorPending: false,
      editorPendingCommitId: '',
      statusBusy: false,
      commitBusy: false,
      revisionBusy: false,
      commits: [commitsByBranch.main],
      branches: [
        {{ name: 'main', commit_id: 'aaaa11110000', is_current: true }},
        {{ name: 'feat/new-rev', commit_id: 'bbbb22220000', is_current: false }},
      ],
      tags: [],
      locks: [],
      ledger: [],
    }},
  }},
  AppStore: {{
    selection: null,
    refresh() {{}},
    select(s) {{ this.selection = s; }},
  }},
  Router: {{
    register(id, mod) {{ registered[id] = mod; }},
    current: () => 'versions',
    refreshActive() {{}},
    renderInspector() {{}},
    updateBadges() {{}},
    updateToolbar() {{}},
  }},
  Bus: {{
    on() {{}},
    emit(ev, payload) {{
      const reason = payload && payload.reason;
      events.push({{ ev, reason }});
      for (let i = reasonWaiters.length - 1; i >= 0; i--) {{
        if (reasonWaiters[i].reason === reason) {{
          const w = reasonWaiters.splice(i, 1)[0];
          w.resolve();
        }}
      }}
    }},
  }},
  EDS: {{
    formatOwnerShort: (s) => String(s || ''),
    formatDuration: (s) => String(s) + 's',
    VerdictBadge: (l) => '<span>' + l + '</span>',
    RoleBadge: (r) => '<span>' + r + '</span>',
    InspectorSection: (t, b) => '<section>' + t + b + '</section>',
    TechDetails: () => '',
    EmptyState: (o) => '<div>' + o.title + '</div>',
  }},
  showBanner(msg, lvl) {{ banners.push({{ msg, lvl }}); }},
  showErrorBanner(err, ctx) {{ errorBanners.push({{ msg: String(err && err.message || err), ctx }}); }},
  bridgeRequest: async (path, method, body) => {{
    requests.push({{ path, method, body }});
    if (path === '/api/v1/vcs/branches' && body.action === 'switch') {{
      backend.branch = body.name;
      const head = commitsByBranch[backend.branch];
      return {{
        ok: true,
        result: {{ commit_id: head.commit_id }},
        branches: [
          {{ name: 'main', commit_id: 'aaaa11110000', is_current: backend.branch === 'main' }},
          {{ name: 'feat/new-rev', commit_id: 'bbbb22220000', is_current: backend.branch === 'feat/new-rev' }},
        ],
        locks: [],
      }};
    }}
    if (path === '/api/v1/vcs/revision' && body.action === 'checkout') {{
      const head = commitsByBranch[backend.branch];
      backend.editorPending = true;
      backend.txId = 'tx-' + head.commit_id.slice(0, 4);
      return {{
        commit_id: head.commit_id,
        editor: {{
          action: 'restore',
          transaction_id: backend.txId,
          board_token: 'tok-1',
          document_uuid: 'doc-1',
          project_uuid: 'proj-1',
        }},
      }};
    }}
    if (path === '/api/v1/vcs/revision' && body.action === 'preview_copper') {{
      return {{
        commit_id: body.ref,
        transaction_id: body.restore_transaction_id,
        copper: {{ contours: 3, difference_mm2: 1.25, digest: 'dig-1' }},
      }};
    }}
    if (path === '/api/v1/vcs/revision' && body.action === 'resume') {{
      const head = commitsByBranch[backend.branch];
      return {{
        commit_id: head.commit_id,
        editor: {{
          action: 'restore',
          transaction_id: backend.txId,
          board_token: 'tok-1',
          document_uuid: 'doc-1',
          project_uuid: 'proj-1',
        }},
      }};
    }}
    if (path === '/api/v1/vcs/status') {{
      if (backend.failNextStatus) {{
        backend.failNextStatus = false;
        throw new Error('transient status timeout');
      }}
      if (backend.statusGate) {{
        const gate = backend.statusGate;
        const onEnter = backend.onStatusGateEnter;
        backend.statusGate = null;
        backend.onStatusGateEnter = null;
        if (onEnter) onEnter();
        await gate.promise;
      }}
      const baseHead = commitsByBranch[backend.branch];
      const head = backend.overrideHeadId
        ? {{ ...baseHead, commit_id: backend.overrideHeadId }}
        : baseHead;
      return {{
        initialized: true,
        branch: backend.branch,
        head_commit: head,
        board_status: {{ state: 'clean', source_sha256: head.source_sha256 }},
        editor_pending: backend.editorPending,
        pending_fence: backend.editorPending
          ? {{ to_sha: head.source_sha256, transaction_id: backend.txId }}
          : null,
        locks: [],
        branches: [
          {{ name: 'main', commit_id: 'aaaa11110000', is_current: backend.branch === 'main' }},
          {{ name: 'feat/new-rev', commit_id: 'bbbb22220000', is_current: backend.branch === 'feat/new-rev' }},
        ],
        tags: [],
      }};
    }}
    if (path === '/api/v1/vcs/log') {{
      return {{ commits: [commitsByBranch[backend.branch]] }};
    }}
    if (path === '/api/v1/vcs/ledger') {{
      return {{ ledger: [] }};
    }}
    return {{ ok: true }};
  }},
}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({vcs_client_path}, 'utf8'), sandbox);
vm.runInContext(fs.readFileSync({ws_versions_path}, 'utf8'), sandbox);

function renderAndBindVersions() {{
  const handlers = {{}};
  const panel = {{
    innerHTML: '',
    querySelector: (sel) => {{
      if (sel === '#btnWsvResumeEditorSync' || sel === '#btnWsvForceResumeEditorSync') {{
        return {{ addEventListener: (ev, fn) => {{ if (ev === 'click') handlers[sel] = fn; }} }};
      }}
      return null;
    }},
    querySelectorAll: () => [],
  }};
  const ctx = {{
    project: {{ connected: true, initialized: true, name: 'PCB' }},
    board: {{ displayName: 'PCB.epro2', loaded: true }},
    revision: {{
      branch: sandbox.state.vcs.branch,
      sha: sandbox.state.vcs.headCommit && sandbox.state.vcs.headCommit.commit_id,
      dirty: false,
    }},
    lock: {{ status: 'unlocked', owner: '', remainingSec: 0 }},
  }};
  registered.versions.render(panel, ctx);
  return {{ html: panel.innerHTML, handlers }};
}}

(async () => {{
  // 1) Branch switch fails because WorkbenchBridge.execute throws
  events.length = 0;
  requests.length = 0;
  errorBanners.length = 0;
  executeMode = 'throw';
  const sw1 = await sandbox.vcsSwitchBranch('feat/new-rev');
  const eventReasons1 = events.map((e) => e.reason);
  const headAfterFail1 = sandbox.state.vcs.headCommit && sandbox.state.vcs.headCommit.commit_id;
  const pendingCommitAfterFail1 = sandbox.state.vcs.editorPendingCommitId;
  const pendingAfterFail1 = sandbox.state.vcs.editorPending;
  const commitsAfterFail1 = sandbox.state.vcs.commits.map((c) => c.commit_id);
  const statusBusyAfterFail1 = sandbox.state.vcs.statusBusy;
  const errBannerCtx1 = errorBanners.map((b) => b.ctx);

  const rendered1 = renderAndBindVersions();
  const alertHtml1 = rendered1.html;

  // Click #btnWsvResumeEditorSync immediately (no manual refresh)
  executeMode = 'ok';
  confirmResult = true;
  const revReqsBeforeResume1 = requests.filter((r) => r.path === '/api/v1/vcs/revision').length;
  const pRev1 = waitForReason('revision-end');
  rendered1.handlers['#btnWsvResumeEditorSync']();
  await pRev1;
  const resumeReq1 = requests.filter((r) => r.path === '/api/v1/vcs/revision')[revReqsBeforeResume1];
  const pendingAfterResume1 = sandbox.state.vcs.editorPending;
  const pendingCommitAfterResume1 = sandbox.state.vcs.editorPendingCommitId;

  // 2) Branch switch back to main fails when user cancels copper rebuild confirmation
  events.length = 0;
  requests.length = 0;
  executeMode = 'copper_cancel';
  confirmResult = false;
  await sandbox.vcsSwitchBranch('main');
  const headAfterCopperCancel = sandbox.state.vcs.headCommit && sandbox.state.vcs.headCommit.commit_id;
  const pendingCommitAfterCopperCancel = sandbox.state.vcs.editorPendingCommitId;
  const rendered2 = renderAndBindVersions();
  const alertHtml2 = rendered2.html;

  // Click #btnWsvForceResumeEditorSync immediately
  executeMode = 'ok';
  confirmResult = true;
  const revReqsBeforeForce = requests.filter((r) => r.path === '/api/v1/vcs/revision').length;
  const pForce = waitForReason('revision-end');
  rendered2.handlers['#btnWsvForceResumeEditorSync']();
  await pForce;
  const forceReq = requests.filter((r) => r.path === '/api/v1/vcs/revision')[revReqsBeforeForce];
  const pendingAfterForce = sandbox.state.vcs.editorPending;
  const pendingCommitAfterForce = sandbox.state.vcs.editorPendingCommitId;

  // 3) Transient status refresh failure after branch switch -> editorPendingCommitId still drives banner & resume
  requests.length = 0;
  executeMode = 'throw';
  backend.failNextStatus = true;
  await sandbox.vcsSwitchBranch('feat/new-rev');
  const headAfterTransientFail = sandbox.state.vcs.headCommit && sandbox.state.vcs.headCommit.commit_id;
  const pendingCommitAfterTransientFail = sandbox.state.vcs.editorPendingCommitId;
  const rendered3 = renderAndBindVersions();
  const alertHtml3 = rendered3.html;

  // Resume succeeds immediately with authoritative editorPendingCommitId even though headCommit was stale
  executeMode = 'ok';
  confirmResult = true;
  const pTransientResume = waitForReason('revision-end');
  rendered3.handlers['#btnWsvResumeEditorSync']();
  await pTransientResume;
  const pendingAfterTransientResume = sandbox.state.vcs.editorPending;
  const pendingCommitAfterTransientResume = sandbox.state.vcs.editorPendingCommitId;
  const headAfterTransientResume = sandbox.state.vcs.headCommit && sandbox.state.vcs.headCommit.commit_id;

  // 4) Genuine external HEAD change must still be rejected by vcsRevisionAction's live-HEAD mismatch guard
  backend.editorPending = true;
  sandbox.state.vcs.editorPending = true;
  sandbox.state.vcs.editorPendingCommitId = 'bbbb22220000';
  backend.overrideHeadId = 'cccc33330000';
  errorBanners.length = 0;
  const revReqsBeforeMismatch = requests.filter((r) => r.path === '/api/v1/vcs/revision').length;
  const pMismatch = waitForReason('revision-end');
  await sandbox.vcsRevisionAction('resume', 'bbbb22220000');
  await pMismatch;
  const revReqsAfterMismatch = requests.filter((r) => r.path === '/api/v1/vcs/revision').length;
  const mismatchErrMsg = errorBanners.length > 0 ? errorBanners[errorBanners.length - 1].msg : '';
  backend.overrideHeadId = null;
  backend.editorPending = false;
  sandbox.state.vcs.editorPending = false;
  sandbox.state.vcs.editorPendingCommitId = '';

  // 5) Early exit before backend mutation (cancelled dirty-switch confirm) does not trigger vcsRefreshAll
  requests.length = 0;
  sandbox.state.boardDirty = true;
  confirmResult = false;
  const cancelledSwitch = await sandbox.vcsSwitchBranch('main');
  const statusCallsOnCancel = requests.filter((r) => r.path === '/api/v1/vcs/status').length;
  sandbox.state.boardDirty = false;
  confirmResult = true;

  // 6) Stale refresh scope inside vcsSwitchBranch finally still resets statusBusy and emits branch-switch-end
  events.length = 0;
  executeMode = 'ok';
  const staleGate = defer();
  const statusEntered = defer();
  backend.statusGate = staleGate;
  backend.onStatusGateEnter = () => statusEntered.resolve();
  const switchPromise = sandbox.vcsSwitchBranch('main');
  await statusEntered.promise;
  // Supersede the finally refresh with a newer vcsRefreshAll
  const newerRefresh = sandbox.vcsRefreshAll({{ silent: true }});
  await newerRefresh;
  staleGate.resolve();
  await switchPromise;
  const statusBusyAfterStale = sandbox.state.vcs.statusBusy;
  const staleSwitchReasons = events.map((e) => e.reason);

  console.log(JSON.stringify({{
    sw1,
    eventReasons1,
    headAfterFail1,
    pendingCommitAfterFail1,
    pendingAfterFail1,
    commitsAfterFail1,
    statusBusyAfterFail1,
    errBannerCtx1,
    alertHtml1,
    resumeReq1: resumeReq1 && resumeReq1.body,
    pendingAfterResume1,
    pendingCommitAfterResume1,
    headAfterCopperCancel,
    pendingCommitAfterCopperCancel,
    alertHtml2,
    forceReq: forceReq && forceReq.body,
    pendingAfterForce,
    pendingCommitAfterForce,
    headAfterTransientFail,
    pendingCommitAfterTransientFail,
    alertHtml3,
    mismatchBlockedRevisionCalls: revReqsAfterMismatch - revReqsBeforeMismatch,
    mismatchErrMsg,
    pendingAfterTransientResume,
    pendingCommitAfterTransientResume,
    headAfterTransientResume,
    cancelledSwitch,
    statusCallsOnCancel,
    statusBusyAfterStale,
    staleSwitchReasons,
  }}));
}})();
"""
    res = run_node_json(script)

    def _extract_pending_alert(panel_html: str) -> str:
        m = re.search(
            r'<div class="wsv-alert" role="alert" id="wsvEditorPendingAlert">.*?</div>\s*</div>',
            panel_html,
            re.S,
        )
        assert m is not None, "#wsvEditorPendingAlert not rendered"
        return m.group(0)

    # 1) Failed WorkbenchBridge.execute refreshes in finally before branch-switch-end
    assert res["sw1"] is False
    assert "refresh-end" in res["eventReasons1"]
    assert "branch-switch-end" in res["eventReasons1"]
    assert res["eventReasons1"].index("refresh-end") < res["eventReasons1"].index("branch-switch-end")
    assert res["headAfterFail1"] == "bbbb22220000"
    assert res["pendingCommitAfterFail1"] == "bbbb22220000"
    assert res["pendingAfterFail1"] is True
    assert res["commitsAfterFail1"] == ["bbbb22220000"]
    assert res["statusBusyAfterFail1"] is False
    assert res["errBannerCtx1"] == ["分支已切换，编辑器同步未完成"]
    alert_1 = _extract_pending_alert(res["alertHtml1"])
    assert "bbbb222" in alert_1
    assert "aaaa111" not in alert_1
    assert res["resumeReq1"]["action"] == "resume"
    assert res["resumeReq1"]["ref"] == "bbbb22220000"
    assert res["resumeReq1"]["expected_head"] == "bbbb22220000"
    assert res["pendingAfterResume1"] is False
    assert res["pendingCommitAfterResume1"] == ""

    # 2) Cancelled copper rebuild confirmation refreshes & force-resume succeeds on first click
    assert res["headAfterCopperCancel"] == "aaaa11110000"
    assert res["pendingCommitAfterCopperCancel"] == "aaaa11110000"
    alert_2 = _extract_pending_alert(res["alertHtml2"])
    assert "aaaa111" in alert_2
    assert "bbbb222" not in alert_2
    assert res["forceReq"]["action"] == "resume"
    assert res["forceReq"]["ref"] == "aaaa11110000"
    assert res["forceReq"]["expected_head"] == "aaaa11110000"
    assert res["forceReq"]["force_editor_sync"] is True
    assert res["pendingAfterForce"] is False
    assert res["pendingCommitAfterForce"] == ""

    # 3) Transient status refresh failure keeps editorPendingCommitId; live-HEAD guard blocks drift
    assert res["headAfterTransientFail"] == "aaaa11110000"
    assert res["pendingCommitAfterTransientFail"] == "bbbb22220000"
    alert_3 = _extract_pending_alert(res["alertHtml3"])
    assert "bbbb222" in alert_3
    assert "aaaa111" not in alert_3
    assert res["mismatchBlockedRevisionCalls"] == 0
    assert "分支、版本或文件已变化" in res["mismatchErrMsg"]
    assert res["pendingAfterTransientResume"] is False
    assert res["pendingCommitAfterTransientResume"] == ""
    assert res["headAfterTransientResume"] == "bbbb22220000"

    # 4) Cancelled confirmation before backend mutation does not trigger vcsRefreshAll
    assert res["cancelledSwitch"] is False
    assert res["statusCallsOnCancel"] == 0

    # 5) Stale refresh scope in finally still resets statusBusy and emits branch-switch-end
    assert res["statusBusyAfterStale"] is False
    assert "branch-switch-end" in res["staleSwitchReasons"]

