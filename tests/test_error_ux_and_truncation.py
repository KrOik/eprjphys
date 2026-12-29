"""Tests for user-friendly error guidance, class-error fallback, and overflow truncation."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from eprjphys.core.payload import MAX_ERROR_TEXT_CHARS, sanitize_error_text
from eprjphys.report.summary import translate_bridge_error

REPO_ROOT = Path(__file__).resolve().parents[1]
BRIDGE_PROTOCOL_JS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js" / "bridge_protocol.js"
BRIDGE_CLIENT_JS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js" / "bridge_client.js"
PHYSICS_BOARD_JS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js" / "physics_board.js"


def test_sanitize_error_text_truncates_massive_class_dump_fast() -> None:
    huge_class_dump = ".".join(f"VeryLongGeneratedClassName{i}" for i in range(6000))
    assert len(huge_class_dump) > 150_000

    t0 = time.perf_counter()
    sanitized = sanitize_error_text(huge_class_dump)
    elapsed_s = time.perf_counter() - t0

    assert elapsed_s < 0.5, f"sanitize_error_text took too long ({elapsed_s:.3f}s)"
    assert len(sanitized) <= MAX_ERROR_TEXT_CHARS + 40
    assert "已截断" in sanitized
    assert str(len(huge_class_dump)) in sanitized


def test_translate_bridge_error_no_open_project_and_truncation() -> None:
    env_proj = translate_bridge_error(RuntimeError("No active project open in host"))
    assert env_proj["error_code"] == "NO_OPEN_PROJECT"
    assert "工程" in env_proj["user_title"]
    assert "打开" in env_proj["user_message"]
    assert len(env_proj["hints"]) >= 2

    huge_exc = TypeError("InvalidClass::" + ("DeeplyNestedNamespace.ClassName." * 4000))
    env_huge = translate_bridge_error(huge_exc)
    assert env_huge["ok"] is False
    # Primary user message must stay readable Chinese and never dump the raw class chain
    assert "DeeplyNestedNamespace" not in env_huge["user_message"]
    assert len(env_huge["user_message"]) <= 320
    # Technical detail is kept as a truncated fallback
    assert "已截断" in env_huge["technical_detail"]
    assert len(env_huge["technical_detail"]) <= MAX_ERROR_TEXT_CHARS + 40


@pytest.mark.node
@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for JS UX tests")
def test_frontend_normalize_error_truncation_and_no_project_guidance() -> None:
    node_script = r"""
const fs = require('fs');
const vm = require('vm');

const protocolSrc = fs.readFileSync(process.argv[3], 'utf8');
const bridgeSrc = fs.readFileSync(process.argv[1], 'utf8');
const boardSrc = fs.readFileSync(process.argv[2], 'utf8');

const bannerCalls = [];
let getDocFileCalled = 0;
let mockProjectInfo = null;
let mockPcbInfo = null;
let mockDocInfo = null;

function makeEl(id) {
  return {
    id,
    className: '',
    textContent: '',
    innerHTML: '',
    title: '',
    disabled: false,
    value: '',
    style: {},
    classList: { toggle() {}, add() {}, remove() {} },
    appendChild() {},
    addEventListener() {},
    click() {},
  };
}
const elements = {};
function $(id) {
  if (!elements[id]) elements[id] = makeEl(id);
  return elements[id];
}

const sandbox = {
  DEFAULT_BRIDGE_URL: "http://127.0.0.1:49620",
  console,
  setTimeout,
  clearTimeout,
  Date,
  Math,
  JSON,
  Error,
  TypeError,
  ReferenceError,
  SyntaxError,
  String,
  Number,
  Boolean,
  Array,
  Object,
  Set,
  Map,
  RegExp,
  Promise,
  $,
  document: {
    addEventListener: () => {},
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: (tag) => makeEl(tag),
  },
  window: {},
  navigator: {},
  state: {
    connected: true,
    txRunning: false,
    activeBusyTasks: 0,
    boardToken: null,
    projectUuid: null,
    projectName: '',
    documentUuid: null,
    rails: [],
  },
  SERVE_START_CMD: '步骤 1：启动引擎',
  BUILD_STAMP: 'test',
  CLIENT_ID: 'test-client',
  OTA_LOOPBACK_RE: /^http:\/\/(?:127\.0\.0\.1|localhost)(?::(\d{1,5}))?\/?$/i,
  hasEda: () => true,
  escapeHtml: (s) => String(s),
  scheduleHeatmapRender: () => {},
  renderRightPane: () => {},
  renderKpis: () => {},
  renderLayerTabs: () => {},
  renderHeatmap: () => {},
  hideCanvasTooltip: () => {},
  updateRailsTabBadge: () => {},
  renderParseWarningsBar: () => {},
  AppStore: { refresh() {}, clearSelection() {} },
  TopologyWorkbench: { invalidate() {} },
  eda: {
    dmt_Project: {
      getCurrentProjectInfo: async () => mockProjectInfo,
    },
    dmt_Pcb: {
      getCurrentPcbInfo: async () => mockPcbInfo,
    },
    dmt_SelectControl: {
      getCurrentDocumentInfo: async () => mockDocInfo,
    },
    sys_FileManager: {
      getDocumentFile: async () => {
        getDocFileCalled += 1;
        return null;
      },
    },
  },
};

vm.createContext(sandbox);
// Wrap sources in an IIFE that exposes the functions we want to verify.
const combined = `
${protocolSrc}
${bridgeSrc}
${boardSrc}
const _origShowBanner = showBanner;
showBanner = function(msg, level, opts) {
  __bannerCalls.push({ msg, level, opts: opts || {} });
  return _origShowBanner(msg, level, opts);
};
globalThis.__exports = {
  truncateErrorText,
  normalizeError,
  showErrorBanner,
  readEdaProjectContext,
  handleReadCurrentPcb,
};
`;
sandbox.__bannerCalls = bannerCalls;
vm.runInContext(combined, sandbox);

const {
  truncateErrorText,
  normalizeError,
  showErrorBanner,
  handleReadCurrentPcb,
} = sandbox.__exports;

async function main() {
  // 1. Massive class-name dump (200k chars) must truncate fast and never appear in primary message
  const hugeClasses = Array.from({ length: 5000 }, (_, i) =>
    `Com.Example.InternalClassName_${i}`).join('.');
  const t0 = Date.now();
  const normHuge = normalizeError(new TypeError(hugeClasses), '解析工程失败');
  const elapsedMs = Date.now() - t0;
  if (elapsedMs > 500) throw new Error(`normalizeError too slow: ${elapsedMs}ms`);
  if (normHuge.message.includes('InternalClassName')) {
    throw new Error('Raw class names leaked into primary message: ' + normHuge.message);
  }
  if (!normHuge.detail.includes('已截断') || normHuge.detail.length > 860) {
    throw new Error('Detail was not properly truncated: len=' + normHuge.detail.length);
  }

  // 2. Generic JS ReferenceError must be hidden in detail, with readable Chinese message
  const normRef = normalizeError(new ReferenceError('fooBarWidget is not defined'), '页面交互异常');
  if (normRef.message.includes('fooBarWidget') || normRef.message.includes('ReferenceError')) {
    throw new Error('ReferenceError leaked into primary message: ' + normRef.message);
  }
  if (!normRef.detail.includes('ReferenceError')) {
    throw new Error('ReferenceError missing from fallback detail: ' + normRef.detail);
  }

  // 3. SyntaxError -> friendly data parse guidance (warn, not scary red err)
  const normSyn = normalizeError(new SyntaxError('Unexpected token < in JSON at position 0'));
  if (normSyn.code !== 'INVALID_RESPONSE_FORMAT' || normSyn.level !== 'warn') {
    throw new Error('Unexpected SyntaxError mapping: ' + JSON.stringify(normSyn));
  }

  // 4. Cyclic object error must never throw
  const cyclic = {};
  cyclic.self = cyclic;
  const cyclicText = truncateErrorText(cyclic, 120);
  if (typeof cyclicText !== 'string' || !cyclicText.length) {
    throw new Error('Cyclic object truncation failed');
  }

  // 5. No project open. Show guidance without calling getDocumentFile.
  bannerCalls.length = 0;
  getDocFileCalled = 0;
  mockProjectInfo = null;
  mockPcbInfo = null;
  mockDocInfo = null;
  await handleReadCurrentPcb({ auto: true, silent: true, guideIfEmpty: true });
  if (getDocFileCalled !== 0) {
    throw new Error('getDocumentFile should not be called when no project is open');
  }
  if (bannerCalls.length !== 1 || bannerCalls[0].level !== 'info' ||
      bannerCalls[0].opts.title !== '尚未打开工程') {
    throw new Error('Expected friendly no-project info banner, got: ' +
      JSON.stringify(bannerCalls));
  }

  // 6. Manual sync from a schematic without an open PCB should warn.
  bannerCalls.length = 0;
  getDocFileCalled = 0;
  mockProjectInfo = { uuid: 'proj-1', name: 'PowerBoard' };
  mockPcbInfo = null;
  mockDocInfo = { uuid: 'sch-1', documentType: 1, name: 'Sheet1' };
  await handleReadCurrentPcb({ auto: false, silent: false });
  if (getDocFileCalled !== 0) {
    throw new Error('getDocumentFile should not be called when no PCB is open');
  }
  if (
    bannerCalls.length !== 1 ||
    bannerCalls[0].level !== 'warn' ||
    bannerCalls[0].opts.title !== '当前未打开 PCB 页面' ||
    !bannerCalls[0].msg.includes('PowerBoard')
  ) {
    throw new Error('Expected friendly no-PCB warn banner, got: ' +
      JSON.stringify(bannerCalls));
  }

  // A document can close after a successful probe. The SDK sometimes rejects without an Error.
  mockPcbInfo = { uuid: 'pcb-1', name: 'Board' };
  for (const reason of [undefined, null,
    new TypeError("Cannot read properties of undefined (reading 'message')")]) {
    sandbox.eda.sys_FileManager.getDocumentFile = async () => { throw reason; };
    bannerCalls.length = 0;
    await handleReadCurrentPcb();
    const last = bannerCalls.at(-1);
    if (last.level !== 'warn' || !last.msg.includes('打开工程的 PCB 页面') || !last.msg.includes('同步并检查') ||
        last.msg.includes('TypeError')) {
      throw new Error('Unexpected export failure guidance: ' + JSON.stringify(last));
    }
  }
  for (const reason of [undefined, null, {}, { message: null }]) {
    if (normalizeError(reason).code !== 'UNKNOWN_ERROR') throw new Error('Missing error fallback');
  }
  sandbox.state.connected = false;
  bannerCalls.length = 0;
  await handleReadCurrentPcb();
  if (bannerCalls.length !== 1 || bannerCalls[0].opts.actionLabel !== '打开引擎状态') {
    throw new Error('Expected offline guidance before accessing the host');
  }
  sandbox.state.connected = true;

  // 7. showErrorBanner respects info.level ('warn' for EDA API unavailable)
  bannerCalls.length = 0;
  showErrorBanner(
    new TypeError("Cannot read properties of undefined (reading 'getDocumentFile')"), '读取失败');
  if (bannerCalls.length !== 1 || bannerCalls[0].level !== 'warn') {
    throw new Error('Expected warn level for EDA API unavailable, got: ' +
      JSON.stringify(bannerCalls));
  }

  console.log(JSON.stringify({ ok: true, elapsedMs }));
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        [
            "node",
            "-e",
            node_script,
            str(BRIDGE_CLIENT_JS),
            str(PHYSICS_BOARD_JS),
            str(BRIDGE_PROTOCOL_JS),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert proc.returncode == 0, f"Node test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    payload = json.loads(proc.stdout.strip())
    assert payload["ok"] is True
