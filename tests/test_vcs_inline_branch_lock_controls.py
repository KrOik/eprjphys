"""Tests for inline branch/lock controls, release-on-commit, and transactional branch checkout."""

from __future__ import annotations

import base64
import io
import json
import shutil
import subprocess
import urllib.request
import zipfile
from pathlib import Path

import pytest

from eprjphys.vcs.store import HardwareRepo

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_JS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js"
DEMO_BOARD = REPO_ROOT / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"


def _make_variant_epro2(src_bytes: bytes, comment: bytes) -> bytes:
    buf = io.BytesIO(src_bytes)
    with zipfile.ZipFile(buf, "a") as zf:
        zf.comment = comment
    return buf.getvalue()


def _post_json(base_url: str, path: str, payload: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        base_url + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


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


# ---------------------------------------------------------------------------
# 1. Backend store.py: atomic release_lock on commit
# ---------------------------------------------------------------------------


def test_store_commit_release_lock_removes_matched_lock_atomically(tmp_path: Path) -> None:
    repo_root = tmp_path / "release_lock_repo"
    repo_root.mkdir()
    board_a = repo_root / "board_a.epro2"
    board_b = repo_root / "board_b.epro2"
    board_a.write_bytes(DEMO_BOARD.read_bytes())
    board_b.write_bytes(DEMO_BOARD.read_bytes())

    repo = HardwareRepo(repo_root)
    repo.init()
    c1 = repo.commit(board_a, "initial", author="human:alice")

    lock_a = repo.acquire_lock(
        board_a, "human:alice", base_sha256=c1["source_sha256"], reason="USB diff routing"
    )
    lock_b = repo.acquire_lock(board_b, "human:bob", reason="Power stage thermal vias")

    # Default release_lock=False keeps lock held
    repo.commit(
        board_a,
        "keep lock commit",
        author="human:alice",
        owner="human:alice",
        lock_token=lock_a["lock_id"],
        release_lock=False,
    )
    active_ids = {lk["lock_id"] for lk in repo.list_locks()}
    assert lock_a["lock_id"] in active_ids
    assert lock_b["lock_id"] in active_ids

    # release_lock=True atomically removes Alice's lock while keeping Bob's lock
    repo.commit(
        board_a,
        "release lock commit",
        author="human:alice",
        owner="human:alice",
        lock_token=lock_a["lock_id"],
        release_lock=True,
    )
    remaining = repo.list_locks()
    assert [lk["lock_id"] for lk in remaining] == [lock_b["lock_id"]]


# ---------------------------------------------------------------------------
# 2. Backend HTTP bridge: release_lock on /api/v1/vcs/commit & checkout on /api/v1/vcs/revision
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_bridge_commit_release_lock_and_revision_checkout(
    tmp_path: Path, shared_bridge_url: str
) -> None:
    repo_root = tmp_path / "bridge_checkout_repo"
    repo_root.mkdir()
    board_path = repo_root / "main_board.epro2"
    v1_bytes = DEMO_BOARD.read_bytes()
    v2_bytes = _make_variant_epro2(v1_bytes, b"usb-branch-v2")
    assert v1_bytes != v2_bytes
    board_path.write_bytes(v1_bytes)

    st, res = _post_json(shared_bridge_url, "/api/v1/vcs/init", {"repo_root": str(repo_root)})
    assert st == 200 and res["ok"] is True

    # Commit v1 on main
    st, c1_res = _post_json(
        shared_bridge_url,
        "/api/v1/vcs/commit",
        {
            "repo_root": str(repo_root),
            "board_path": "main_board.epro2",
            "message": "v1 on main",
            "author": "human:engineer",
        },
    )
    assert st == 200
    c1_id = c1_res["commit"]["commit_id"]

    # Create feature branch, switch to it, acquire lock, commit v2 with release_lock=True
    st, _ = _post_json(
        shared_bridge_url,
        "/api/v1/vcs/branches",
        {"repo_root": str(repo_root), "action": "create", "name": "feat/usb", "start_ref": c1_id},
    )
    assert st == 200
    st, _ = _post_json(
        shared_bridge_url,
        "/api/v1/vcs/branches",
        {"repo_root": str(repo_root), "action": "switch", "name": "feat/usb"},
    )
    assert st == 200

    st, lock_res = _post_json(
        shared_bridge_url,
        "/api/v1/vcs/locks",
        {
            "repo_root": str(repo_root),
            "action": "acquire",
            "target": "main_board.epro2",
            "owner": "human:engineer",
            "reason": "Routing USB-C differential pair",
            "ttl_seconds": 3600,
        },
    )
    assert st == 200
    lock_id = lock_res["lock"]["lock_id"]
    assert lock_res["lock"]["reason"] == "Routing USB-C differential pair"

    board_path.write_bytes(v2_bytes)
    st, c2_res = _post_json(
        shared_bridge_url,
        "/api/v1/vcs/commit",
        {
            "repo_root": str(repo_root),
            "board_path": "main_board.epro2",
            "message": "v2 on feat/usb",
            "author": "human:engineer",
            "owner": "human:engineer",
            "lock_token": lock_id,
            "release_lock": True,
        },
    )
    assert st == 200
    c2_id = c2_res["commit"]["commit_id"]

    # Verify lock was atomically released
    st, locks_after = _post_json(
        shared_bridge_url,
        "/api/v1/vcs/locks",
        {"repo_root": str(repo_root), "action": "list"},
    )
    assert st == 200
    assert locks_after["locks"] == []

    # Checkout unchanged commit on feat/usb -> unchanged=True
    st, rev_same = _post_json(
        shared_bridge_url,
        "/api/v1/vcs/revision",
        {
            "repo_root": str(repo_root),
            "action": "checkout",
            "ref": c2_id,
            "branch": "feat/usb",
            "board_path": "main_board.epro2",
            "expected_head": c2_id,
            "confirmed": True,
        },
    )
    assert st == 200
    assert rev_same["unchanged"] is True

    # Switch back to main and trigger transactional checkout via /api/v1/vcs/revision
    st, sw_res = _post_json(
        shared_bridge_url,
        "/api/v1/vcs/branches",
        {"repo_root": str(repo_root), "action": "switch", "name": "main"},
    )
    assert st == 200
    assert sw_res["result"]["commit_id"] == c1_id

    st, rev_checkout = _post_json(
        shared_bridge_url,
        "/api/v1/vcs/revision",
        {
            "repo_root": str(repo_root),
            "action": "checkout",
            "ref": c1_id,
            "branch": "main",
            "board_path": "main_board.epro2",
            "expected_head": c1_id,
            "confirmed": True,
        },
    )
    assert st == 200
    assert rev_checkout["ok"] is True
    assert rev_checkout.get("unchanged") is not True
    assert rev_checkout["filename"] == "main_board.epro2"
    assert base64.b64decode(rev_checkout["content_base64"]) == v1_bytes
    assert board_path.read_bytes() == v1_bytes

    # Verify checkout did NOT create an extra revert commit on main
    st, log_res = _post_json(
        shared_bridge_url,
        "/api/v1/vcs/log",
        {"repo_root": str(repo_root), "ref": "main", "limit": 10},
    )
    assert st == 200
    assert [c["commit_id"] for c in log_res["commits"]] == [c1_id]


# ---------------------------------------------------------------------------
# 3. Frontend vcs_client.js: switch, branch from commit, delete, locks
# ---------------------------------------------------------------------------


@pytest.mark.node
def test_vcs_client_transactional_switch_delete_start_ref_and_locks() -> None:
    vcs_client_path = json.dumps(str(SRC_JS / "vcs_client.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const requests = [];
const banners = [];
const confirmCalls = [];
const wbCalls = [];
let confirmNextResult = false;
let edaMode = false;

const sandbox = {{
  console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout() {{}},
  setInterval: () => 1,
  clearInterval() {{}},
  window: {{ localStorage: {{ getItem: () => null, setItem() {{}}, removeItem() {{}} }} }},
  hasEda: () => edaMode,
  getValidatedBridgeBase: () => 'http://127.0.0.1:49620',
  isLoopbackEndpointUrl: () => true,
  readEdaProjectContext: async () => ({{ documentUuid: 'doc-1', projectUuid: 'proj-1' }}),
  WorkbenchBridge: {{
    assertBinding() {{}},
    execute: async (editor) => {{
      wbCalls.push(editor);
      return {{ ok: true, source_verified: true }};
    }},
  }},
  openSettingsConfirmModal: async (opts) => {{
    confirmCalls.push(opts);
    return confirmNextResult;
  }},
  showBanner: (msg, lvl) => banners.push({{ msg, lvl }}),
  showErrorBanner: (err, ctx) => banners.push({{
    msg: ctx + ': ' + (err && err.message), lvl: 'error',
  }}),
  invalidateSignoff() {{}},
  renderContextBar() {{}},
  AppStore: {{ selection: null, refresh() {{}} }},
  Router: {{ updateBadges() {{}}, updateToolbar() {{}} }},
  Bus: {{ emit() {{}} }},
  EDS: {{
    formatOwnerShort: (o) => String(o || '').replace(/^human:/, ''),
    formatDuration: (s) => s + 's',
  }},
  VCS_OVERRIDE_STORAGE_PREFIX: 'ovr_',
  VCS_REPO_STORAGE_KEY: 'repo',
  VCS_BOARD_STORAGE_KEY: 'board',
  VCS_OWNER_STORAGE_KEY: 'owner',
  state: {{
    bridgeGeneration: 1,
    filename: 'main_controller.epro',
    boardToken: 'tok-1',
    boardDirty: false,
    loadedDocumentUuid: 'doc-1',
    loadedBoardIdentity: {{ projectUuid: 'proj-1' }},
    defaultOwner: 'human:engineer',
    vcs: {{
      repoRoot: '/repo',
      boardPath: 'main_controller.epro',
      workspaceManaged: true,
      owner: 'human:engineer',
      lockReason: '',
      releaseLockOnCommit: false,
      initialized: true,
      branch: 'main',
      headCommit: {{ commit_id: 'aaaa111122223333', source_sha256: 'sha1' }},
      boardStatus: {{ state: 'clean', dirty: false }},
      editorPending: false,
      locks: [],
      branches: [
        {{ name: 'main', commit_id: 'aaaa111122223333', is_current: true }},
        {{ name: 'feat/usb', commit_id: 'bbbb444455556666', is_current: false }},
      ],
      tags: [],
      commits: [],
      ledger: [],
      activeLockToken: '',
      statusBusy: false,
      commitBusy: false,
      revisionBusy: false,
      lockBusy: false,
    }},
  }},
  bridgeRequest: async (path, method, body) => {{
    requests.push({{ path, method, body }});
    if (path === '/api/v1/vcs/branches' && body.action === 'switch') {{
      return {{
        ok: true,
        current_branch: body.name,
        result: {{ branch: body.name, commit_id: 'bbbb444455556666' }},
        branches: [
          {{ name: 'main', commit_id: 'aaaa111122223333', is_current: false }},
          {{ name: 'feat/usb', commit_id: 'bbbb444455556666', is_current: true }},
        ],
      }};
    }}
    if (path === '/api/v1/vcs/revision' && body.action === 'checkout') {{
      return {{
        ok: true,
        commit_id: body.ref,
        editor: {{
          action: 'restore',
          board_token: 'tok-1',
          project_uuid: 'proj-1',
          document_uuid: 'doc-1',
          transaction_id: 'tx-1',
        }},
      }};
    }}
    if (path === '/api/v1/vcs/status') {{
      return {{
        initialized: true,
        branch: sandbox.state.vcs.branch,
        head_commit: {{ commit_id: 'bbbb444455556666', source_sha256: 'sha2' }},
        locks: sandbox.state.vcs.locks,
        branches: sandbox.state.vcs.branches,
        tags: [],
      }};
    }}
    if (path === '/api/v1/vcs/log') {{
      return {{ ok: true, commits: [{{ commit_id: 'bbbb444455556666', message: 'usb tip' }}] }};
    }}
    if (path === '/api/v1/vcs/ledger') {{
      return {{ ok: true, ledger: [] }};
    }}
    if (path === '/api/v1/vcs/locks' && body.action === 'acquire') {{
      const lk = {{
        lock_id: 'lock_1234',
        target: body.target,
        owner: body.owner,
        reason: body.reason,
        ttl_seconds: body.ttl_seconds,
        expires_at_utc: new Date(Date.now() + body.ttl_seconds * 1000).toISOString(),
      }};
      sandbox.state.vcs.locks = [lk];
      return {{ ok: true, lock: lk, locks: [lk] }};
    }}
    if (path === '/api/v1/vcs/commit') {{
      return {{ ok: true, commit: {{ commit_id: 'cccc777788889999' }} }};
    }}
    return {{ ok: true }};
  }},
}};

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({vcs_client_path}, 'utf8'), sandbox);

(async () => {{
  // 1) Uncommitted switch -> canceled via modal -> 0 requests
  sandbox.state.vcs.boardStatus = {{ state: 'modified', dirty: true }};
  confirmNextResult = false;
  const swCanceled = await sandbox.vcsSwitchBranch('feat/usb');
  const reqsAfterCancel = requests.length;

  // 2) Clean switch in EDA mode -> calls /revision checkout + WorkbenchBridge.execute
  sandbox.state.vcs.boardStatus = {{ state: 'clean', dirty: false }};
  edaMode = true;
  const swOk = await sandbox.vcsSwitchBranch('feat/usb');
  const switchBanner = banners.find((b) => b.msg.includes('已切换至分支'));
  const hasCliBanner = banners.some((b) => b.msg.includes('eprjphys vcs checkout'));

  // 3) Create branch from historical commit SHA
  await sandbox.vcsCreateBranch('hotfix/esd', '9b31e0d123456789');
  const createReq = requests.find(
    (r) => r.path === '/api/v1/vcs/branches' && r.body.action === 'create'
  );

  // 4) Delete current branch blocked; delete non-current confirms & calls action=delete
  const delCur = await sandbox.vcsDeleteBranch('feat/usb');
  confirmNextResult = true;
  const delMain = await sandbox.vcsDeleteBranch('main');
  const deleteReq = requests.find(
    (r) => r.path === '/api/v1/vcs/branches' && r.body.action === 'delete'
  );

  // 5) Custom lock reason + commit with releaseLockOnCommit sends release_lock=true
  sandbox.state.vcs.lockReason = '调整 USB 差分阻抗匹配';
  await sandbox.vcsAcquireLock();
  const lockReq = requests.find(
    (r) => r.path === '/api/v1/vcs/locks' && r.body.action === 'acquire'
  );

  edaMode = false;
  sandbox.state.vcs.releaseLockOnCommit = true;
  await sandbox.vcsCommitSnapshot('finalize USB routing');
  const commitReq = requests.find((r) => r.path === '/api/v1/vcs/commit');

  console.log(JSON.stringify({{
    swCanceled,
    reqsAfterCancel,
    confirmModalUsed: confirmCalls.length >= 2,
    swOk,
    wbExecCount: wbCalls.length,
    switchBannerMsg: switchBanner ? switchBanner.msg : '',
    hasCliBanner,
    createStartRef: createReq ? createReq.body.start_ref : null,
    delCur,
    delMain,
    deleteBranchName: deleteReq ? deleteReq.body.name : null,
    lockReasonSent: lockReq ? lockReq.body.reason : null,
    commitReleaseLock: commitReq ? commitReq.body.release_lock : null,
    releaseFlagReset: sandbox.state.vcs.releaseLockOnCommit,
  }}));
}})();
"""
    res = _run_node(script)
    assert res["swCanceled"] is False
    assert res["reqsAfterCancel"] == 0
    assert res["confirmModalUsed"] is True
    assert res["swOk"] is True
    assert res["wbExecCount"] == 1
    assert "已切换至分支：feat/usb" in res["switchBannerMsg"]
    assert res["hasCliBanner"] is False
    assert res["createStartRef"] == "9b31e0d123456789"
    assert res["delCur"] is False
    assert res["delMain"] is True
    assert res["deleteBranchName"] == "main"
    assert res["lockReasonSent"] == "调整 USB 差分阻抗匹配"
    assert res["commitReleaseLock"] is True
    assert res["releaseFlagReset"] is False


# ---------------------------------------------------------------------------
# 4. Frontend ws_versions.js: sidebar, inspector, lock card, multi-lock list
# ---------------------------------------------------------------------------


@pytest.mark.node
def test_ws_versions_inline_branch_lock_controls_and_multi_lock_inspector() -> None:
    ws_versions_path = json.dumps(str(SRC_JS / "ws_versions.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const registered = {{}};
const futureIso = new Date(Date.now() + 3600 * 1000).toISOString();
const pastIso = new Date(Date.now() - 3600 * 1000).toISOString();

const sandbox = {{
  console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout() {{}},
  document: {{}},
  CHECK_TARGET_LABELS: {{}},
  checkTargetLabel: (t) => String(t || ''),
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  vcsFormatShortTime: (t) => String(t || ''),
  vcsGetActiveLockState: () => ({{
    status: 'mine',
    lock: sandbox.state.vcs.locks[0],
    remainingSec: 3120,
  }}),
  AppStore: {{
    selection: null,
    select(s) {{ this.selection = s; }},
  }},
  Bus: {{ on() {{}} }},
  EDS: {{
    formatOwnerShort: (s) => String(s || '').replace(/^human:/, ''),
    formatDuration: (s) => Math.floor(s / 60) + ' 分钟',
    VerdictBadge: (l) => '<span>' + l + '</span>',
    RoleBadge: (r) => '<span>' + r + '</span>',
    InspectorSection: (t, b) =>
      '<section data-title="' + t + '"><h4>' + t + '</h4>' + b + '</section>',
    TechDetails: () => '',
    EmptyState: (o) => '<div>' + o.title + '</div>',
  }},
  Router: {{
    register(id, mod) {{ registered[id] = mod; }},
    current: () => 'versions',
    refreshActive() {{}},
    renderInspector() {{}},
    navigate() {{}},
  }},
  state: {{
    vcs: {{
      repoRoot: '/repo',
      boardPath: 'main_controller.epro',
      owner: 'human:engineer',
      lockReason: '调整 USB 差分阻抗匹配',
      releaseLockOnCommit: true,
      initialized: true,
      branch: 'main',
      protectedBranches: ['main', 'release/*'],
      headCommit: {{ commit_id: 'a4f8c21000000001', branch: 'main', message: 'HEAD commit' }},
      commits: [
        {{
          commit_id: 'a4f8c21000000001',
          branch: 'main',
          message: 'HEAD commit',
          parent_ids: ['9b31e0d000000002'],
        }},
        {{
          commit_id: '9b31e0d000000002',
          branch: 'main',
          message: 'ESD layout',
          parent_ids: [],
        }},
      ],
      branches: [
        {{ name: 'main', commit_id: 'a4f8c21000000001', is_current: true }},
        {{ name: 'release/v1', commit_id: '9b31e0d000000002', is_current: false }},
        {{ name: 'feat/usb-routing', commit_id: 'deadbeef00000099', is_current: false }},
      ],
      tags: [],
      ledger: [],
      locks: [
        {{
          lock_id: 'lock_1',
          target: 'main_controller.epro',
          owner: 'human:engineer',
          reason: '调整 USB 差分阻抗匹配',
          expires_at_utc: futureIso,
          ttl_seconds: 3600,
        }},
        {{
          lock_id: 'lock_2',
          target: 'power_stage.epro',
          owner: 'human:alice',
          reason: '优化 DC-DC 降压电感散热焊盘',
          expires_at_utc: futureIso,
          ttl_seconds: 7200,
        }},
        {{
          lock_id: 'lock_expired',
          target: 'old_board.epro',
          owner: 'human:charlie',
          reason: 'expired lock',
          expires_at_utc: pastIso,
          ttl_seconds: 60,
        }},
      ],
    }},
  }},
}};

vm.createContext(sandbox);
vm.runInContext(fs.readFileSync({ws_versions_path}, 'utf8'), sandbox);

const ctxMine = {{
  project: {{ connected: true, initialized: true, name: 'MainCtrl' }},
  board: {{ displayName: 'main_controller.epro' }},
  revision: {{ branch: 'main', sha: 'a4f8c21000000001', dirty: false }},
  lock: {{
    status: 'mine',
    owner: 'human:engineer',
    id: 'lock_1',
    reason: '调整 USB 差分阻抗匹配',
    remainingSec: 3120,
  }},
}};
const panel = {{ innerHTML: '', querySelector: () => null, querySelectorAll: () => [] }};
registered.versions.render(panel, ctxMine);
const panelMineHtml = panel.innerHTML;

// Render unlocked panel to verify lock reason input & no release-on-commit checkbox
const ctxUnlocked = Object.assign({{}}, ctxMine, {{
  lock: {{ status: 'unlocked', owner: '', id: '', reason: '', remainingSec: 0 }},
}});
registered.versions.render(panel, ctxUnlocked);
const panelUnlockedHtml = panel.innerHTML;

// Render commit inspector for historical commit 9b31e0d000000002
const commitInsHtml = registered.versions.renderInspector(
  {{ ws: 'versions', kind: 'commit', id: '9b31e0d000000002', item: sandbox.state.vcs.commits[1] }},
  ctxMine
);

// Render external commit inspector (non-current branch tip absent from state.vcs.commits)
const extCommitInsHtml = registered.versions.renderInspector(
  {{
    ws: 'versions',
    kind: 'commit',
    external: true,
    id: 'deadbeef00000099',
    item: {{
      commit_id: 'deadbeef00000099',
      branch: 'feat/usb-routing',
      message: 'External branch tip',
      parent_ids: [],
    }},
  }},
  ctxMine
);

// Render lock inspector with multiple active locks
const lockInsHtml = registered.versions.renderInspector(
  {{ ws: 'versions', kind: 'lock', id: 'active-lock' }},
  ctxMine
);

console.log(JSON.stringify({{
  panelMineHtml,
  panelUnlockedHtml,
  commitInsHtml,
  extCommitInsHtml,
  lockInsHtml,
}}));
"""
    res = _run_node(script)

    mine_html = res["panelMineHtml"]
    assert "chkWsvReleaseLockOnCommit" in mine_html
    assert "提交后释放锁" in mine_html
    assert "btnWsvRenewLock" in mine_html
    assert "续期" in mine_html
    assert 'data-compare-branch="feat/usb-routing"' in mine_html
    assert 'data-delete-branch="feat/usb-routing"' in mine_html
    # Protected non-current branch delete button must be disabled
    assert 'data-delete-branch="release/v1" disabled' in mine_html
    # Current branch (main) must not have a delete button
    assert 'data-delete-branch="main"' not in mine_html

    unlocked_html = res["panelUnlockedHtml"]
    assert "wsvLockReasonInput" in unlocked_html
    assert "chkWsvReleaseLockOnCommit" not in unlocked_html

    commit_ins = res["commitInsHtml"]
    assert "btnWsvInsBranchFromCommit" in commit_ins
    assert "从此提交建分支" in commit_ins

    ext_ins = res["extCommitInsHtml"]
    assert "External branch tip" in ext_ins
    assert "deadbeef" in ext_ins

    lock_ins = res["lockInsHtml"]
    assert "wsvInsLockReasonInput" in lock_ins
    assert "btnWsvInsRenewLock" in lock_ins
    assert "所有活跃协作锁 (2)" in lock_ins
    assert "main_controller.epro" in lock_ins
    assert "power_stage.epro" in lock_ins
    assert "alice" in lock_ins
    assert "优化 DC-DC 降压电感散热焊盘" in lock_ins
    assert "old_board.epro" not in lock_ins
