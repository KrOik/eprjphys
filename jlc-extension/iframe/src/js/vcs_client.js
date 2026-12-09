  // ===== Shared VCS & CI Bridge Client (exact http_bridge.py POST contract) =====
  function initVcsStateFromStorage() {
    try {
      const savedRepo = window.localStorage.getItem(VCS_REPO_STORAGE_KEY);
      if (savedRepo && savedRepo.trim()) state.vcs.repoRoot = savedRepo.trim();
      const savedBoard = window.localStorage.getItem(VCS_BOARD_STORAGE_KEY);
      if (savedBoard && savedBoard.trim()) state.vcs.boardPath = savedBoard.trim();
      const savedOwner = window.localStorage.getItem(VCS_OWNER_STORAGE_KEY);
      if (savedOwner && savedOwner.trim()) state.vcs.owner = savedOwner.trim();
    } catch (_e) {
      // Ignore restricted storage in sandboxed iframes
    }
    if (!state.vcs.owner) state.vcs.owner = 'human:engineer';
    if (!state.vcs.boardPath && state.filename) state.vcs.boardPath = state.filename;
  }

  function persistVcsInputs() {
    try {
      if (state.vcs.repoRoot) window.localStorage.setItem(VCS_REPO_STORAGE_KEY, state.vcs.repoRoot);
      if (state.vcs.boardPath) window.localStorage.setItem(VCS_BOARD_STORAGE_KEY, state.vcs.boardPath);
      if (state.vcs.owner) window.localStorage.setItem(VCS_OWNER_STORAGE_KEY, state.vcs.owner);
    } catch (_e) {
      // Ignore storage access errors
    }
  }

  function downloadTextBlob(content, filename, mimeType) {
    const blob = new Blob([String(content || '')], { type: mimeType || 'text/plain;charset=utf-8' });
    const blobUrl = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = blobUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(blobUrl), 2500);
  }

  function vcsFormatShortTime(isoStr) {
    if (!isoStr) return '';
    try {
      const d = new Date(isoStr);
      if (Number.isNaN(d.getTime())) return String(isoStr).slice(0, 16);
      const pad = (n) => String(n).padStart(2, '0');
      return pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
    } catch (_e) {
      return String(isoStr).slice(0, 16);
    }
  }

  function vcsFormatHumanDuration(sec) {
    return EDS.formatDuration(sec);
  }

  function vcsNormalizeBase(pathStr) {
    const s = String(pathStr || '').replace(/\\/g, '/').trim();
    const parts = s.split('/').filter(Boolean);
    return parts.length > 0 ? parts[parts.length - 1].toLowerCase() : s.toLowerCase();
  }

  function vcsGetActiveLockState() {
    const locks = Array.isArray(state.vcs.locks) ? state.vcs.locks : [];
    const nowMs = Date.now();
    const activeLocks = locks.filter((l) => {
      if (!l || l.expired) return false;
      if (l.expires_at_utc) {
        const exp = Date.parse(l.expires_at_utc);
        if (Number.isFinite(exp) && exp <= nowMs) return false;
      }
      return true;
    });
    const targetBase = vcsNormalizeBase(state.vcs.boardPath);
    let matched = null;
    if (targetBase) {
      matched = activeLocks.find((l) => vcsNormalizeBase(l.target) === targetBase) || null;
    }
    if (!matched && activeLocks.length > 0) {
      matched = activeLocks[0];
    }
    if (!matched) {
      return { status: 'unlocked', lock: null, remainingSec: 0 };
    }
    const expMs = matched.expires_at_utc ? Date.parse(matched.expires_at_utc) : NaN;
    const remSec = Number.isFinite(expMs) ? Math.max(0, Math.floor((expMs - nowMs) / 1000)) : 0;
    const curOwner = String(state.vcs.owner || '').trim();
    const isMine = curOwner && String(matched.owner || '').trim() === curOwner;
    return { status: isMine ? 'mine' : 'conflict', lock: matched, remainingSec: remSec };
  }

  function ensureVcsLockTicker() {
    if (state.vcs.ttlTimerId != null) return;
    state.vcs.ttlTimerId = setInterval(() => {
      const info = vcsGetActiveLockState();
      if (info.status !== 'unlocked') {
        AppStore.refresh();
      }
    }, 15000);
  }

  function vcsRequireRepoRoot() {
    const r = String(state.vcs.repoRoot || '').trim();
    if (!r) {
      showBanner('请先在「连接工程」中填写工程目录与板文件。', 'warn');
      if (typeof openConnectDrawer === 'function') openConnectDrawer();
      return null;
    }
    persistVcsInputs();
    return r;
  }

  function vcsSetConflictFromErr(err, fallbackTitle) {
    const det = (err && err.error_details && typeof err.error_details === 'object') ? err.error_details : {};
    const lockObj = det.lock && typeof det.lock === 'object' ? det.lock : null;
    const code = String((err && err.error_code) || '').toLowerCase();
    const isConflict = (err && err.httpStatus === 409) || code.includes('lock') || code.includes('stale') || code.includes('tag_gate');
    if (isConflict) {
      state.vcs.conflictAlert = {
        kind: code || 'conflict',
        title: fallbackTitle || (code.includes('tag_gate') ? '受保护发布标签门禁拦截' : '二进制锁或基线冲突'),
        message: (err && (err.user_message || err.message)) || '操作被文件锁或检查门禁阻止',
        owner: lockObj ? String(lockObj.owner || '') : '',
        reason: lockObj ? String(lockObj.reason || '') : '',
        expiresAt: lockObj ? String(lockObj.expires_at_utc || '') : '',
        missingChecks: Array.isArray(det.missing_checks) ? det.missing_checks : [],
        failedChecks: Array.isArray(det.failed_checks) ? det.failed_checks : [],
      };
    }
  }

  function notifyVcsUpdated(reason) {
    AppStore.refresh();
    Router.updateBadges();
    Router.updateToolbar();
    Bus.emit('vcs:updated', { reason: reason || 'refresh', vcs: state.vcs });
  }

  async function vcsInitRepo() {
    const repoRoot = vcsRequireRepoRoot();
    if (!repoRoot) return;
    state.vcs.statusBusy = true;
    state.vcs.conflictAlert = null;
    notifyVcsUpdated('init-start');
    try {
      const resp = await bridgeRequest('/api/v1/vcs/init', 'POST', {
        repo_root: repoRoot,
        default_branch: 'main',
      });
      const created = resp && resp.repo && resp.repo.created;
      state.vcs.initialized = true;
      showBanner(created ? '工程版本仓库已初始化。' : '工程版本仓库已存在，已加载最新状态。', 'ok');
      await vcsRefreshAll({ silent: true });
    } catch (err) {
      showErrorBanner(err, '初始化工程仓库失败');
    } finally {
      state.vcs.statusBusy = false;
      notifyVcsUpdated('init-end');
    }
  }

  async function vcsRefreshAll(opts) {
    const o = opts || {};
    const repoRoot = vcsRequireRepoRoot();
    if (!repoRoot) return;
    state.vcs.statusBusy = true;
    if (!o.keepAlert) state.vcs.conflictAlert = null;
    if (!o.silent) notifyVcsUpdated('refresh-start');
    try {
      const body = { repo_root: repoRoot };
      if (state.vcs.boardPath && state.vcs.boardPath.trim()) {
        body.board_path = state.vcs.boardPath.trim();
      }
      const st = await bridgeRequest('/api/v1/vcs/status', 'POST', body);
      state.vcs.initialized = Boolean(st.initialized);
      state.vcs.branch = st.branch || null;
      state.vcs.headCommit = st.head_commit || null;
      state.vcs.boardStatus = st.board_status || null;
      state.vcs.locks = Array.isArray(st.locks) ? st.locks : [];
      state.vcs.branches = Array.isArray(st.branches) ? st.branches : [];
      state.vcs.tags = Array.isArray(st.tags) ? st.tags : [];

      const lockInfo = vcsGetActiveLockState();
      if (lockInfo.status === 'mine' && lockInfo.lock && lockInfo.lock.lock_id) {
        state.vcs.activeLockToken = lockInfo.lock.lock_id;
      } else if (lockInfo.status !== 'mine') {
        state.vcs.activeLockToken = '';
      }

      if (state.vcs.initialized) {
        try {
          const lg = await bridgeRequest('/api/v1/vcs/log', 'POST', { repo_root: repoRoot, limit: 30 });
          state.vcs.commits = Array.isArray(lg.commits) ? lg.commits : [];
        } catch (_eLog) {
          state.vcs.commits = [];
        }
        try {
          const ld = await bridgeRequest('/api/v1/vcs/ledger', 'POST', { repo_root: repoRoot, action: 'ledger', limit: 30 });
          state.vcs.ledger = Array.isArray(ld.ledger) ? ld.ledger : (Array.isArray(ld.entries) ? ld.entries : []);
        } catch (_eLed) {
          state.vcs.ledger = [];
        }
        if (state.vcs.commits.length >= 2 && (state.vcs.diffBaseRef === 'HEAD' || !state.vcs.diffBaseRef)) {
          const tag0 = state.vcs.tags && state.vcs.tags.length > 0 ? state.vcs.tags[0].name : null;
          state.vcs.diffBaseRef = tag0 || state.vcs.commits[state.vcs.commits.length - 1].commit_id;
          state.vcs.diffHeadRef = state.vcs.commits[0].commit_id;
        }
      } else {
        state.vcs.commits = [];
        state.vcs.ledger = [];
      }
      if (!o.silent) {
        showBanner('工程状态已刷新：分支 ' + (state.vcs.branch || '未初始化') + '，共 ' + state.vcs.commits.length + ' 条提交。', 'info');
      }
    } catch (err) {
      if (!o.silent) showErrorBanner(err, '刷新工程版本状态失败');
    } finally {
      state.vcs.statusBusy = false;
      ensureVcsLockTicker();
      notifyVcsUpdated('refresh-end');
    }
  }

  async function vcsSwitchBranch(branchName) {
    const repoRoot = vcsRequireRepoRoot();
    if (!repoRoot || !branchName) return;
    state.vcs.statusBusy = true;
    state.vcs.conflictAlert = null;
    notifyVcsUpdated('branch-switch-start');
    try {
      await bridgeRequest('/api/v1/vcs/branches', 'POST', {
        repo_root: repoRoot,
        action: 'switch',
        name: branchName,
      });
      showBanner('已切换至分支：' + branchName, 'ok');
      await vcsRefreshAll({ silent: true });
    } catch (err) {
      showErrorBanner(err, '切换分支失败');
    } finally {
      state.vcs.statusBusy = false;
      notifyVcsUpdated('branch-switch-end');
    }
  }

  async function vcsCreateBranch(nameArg) {
    const repoRoot = vcsRequireRepoRoot();
    const name = String(nameArg != null ? nameArg : (state.vcs.newBranchName || '')).trim();
    if (!repoRoot) return;
    if (!name) {
      showBanner('请输入新分支名称（例如 feat/pdn-opt）。', 'warn');
      return;
    }
    state.vcs.statusBusy = true;
    notifyVcsUpdated('branch-create-start');
    try {
      await bridgeRequest('/api/v1/vcs/branches', 'POST', {
        repo_root: repoRoot,
        action: 'create',
        name,
        start_ref: 'HEAD',
      });
      state.vcs.newBranchName = '';
      state.vcs.newBranchOpen = false;
      showBanner('已创建分支：' + name, 'ok');
      await vcsRefreshAll({ silent: true });
    } catch (err) {
      showErrorBanner(err, '创建分支失败');
    } finally {
      state.vcs.statusBusy = false;
      notifyVcsUpdated('branch-create-end');
    }
  }

  async function vcsAcquireLock(opts) {
    const repoRoot = vcsRequireRepoRoot();
    const boardPath = String((opts && opts.target) || state.vcs.boardPath || state.filename || '').trim();
    const owner = String((opts && opts.owner) || state.vcs.owner || '').trim() || 'human:engineer';
    if (!repoRoot) return;
    if (!boardPath) {
      showBanner('请先在「连接工程」中指定板文件。', 'warn');
      return;
    }
    const reason = String((opts && opts.reason != null ? opts.reason : state.vcs.lockReason) || '').trim() || 'UI 签出编辑';
    const ttlSec = (opts && opts.ttlSeconds) || 3600;
    state.vcs.lockBusy = true;
    state.vcs.conflictAlert = null;
    notifyVcsUpdated('lock-acquire-start');
    try {
      const payload = {
        repo_root: repoRoot,
        action: 'acquire',
        target: boardPath,
        owner,
        ttl_seconds: ttlSec,
        reason,
      };
      if (state.vcs.headCommit && state.vcs.headCommit.source_sha256) {
        payload.base_sha256 = state.vcs.headCommit.source_sha256;
      }
      const resp = await bridgeRequest('/api/v1/vcs/locks', 'POST', payload);
      if (Array.isArray(resp.locks)) state.vcs.locks = resp.locks;
      if (resp.lock && resp.lock.lock_id) {
        state.vcs.activeLockToken = resp.lock.lock_id;
      }
      showBanner('已签出并锁定板卡：' + boardPath + '（' + EDS.formatOwnerShort(owner) + ' 持有）', 'ok');
      await vcsRefreshAll({ silent: true, keepAlert: false });
    } catch (err) {
      vcsSetConflictFromErr(err, '二进制文件锁冲突');
      showErrorBanner(err, '签出加锁失败');
    } finally {
      state.vcs.lockBusy = false;
      notifyVcsUpdated('lock-acquire-end');
    }
  }

  async function vcsReleaseLock(opts) {
    const repoRoot = vcsRequireRepoRoot();
    const owner = String((opts && opts.owner) || state.vcs.owner || '').trim() || 'human:engineer';
    if (!repoRoot) return;
    const lockInfo = vcsGetActiveLockState();
    const target = (opts && opts.target) || state.vcs.boardPath || (lockInfo.lock && lockInfo.lock.target) || '';
    if (!target && !state.vcs.activeLockToken) {
      showBanner('当前没有需要释放的活动锁。', 'info');
      return;
    }
    state.vcs.lockBusy = true;
    state.vcs.conflictAlert = null;
    notifyVcsUpdated('lock-release-start');
    try {
      const payload = {
        repo_root: repoRoot,
        action: 'release',
        target: target || undefined,
        owner,
        lock_id: state.vcs.activeLockToken || (lockInfo.lock && lockInfo.lock.lock_id) || undefined,
        force: Boolean(opts && opts.force),
      };
      const resp = await bridgeRequest('/api/v1/vcs/locks', 'POST', payload);
      if (Array.isArray(resp.locks)) state.vcs.locks = resp.locks;
      state.vcs.activeLockToken = '';
      showBanner('已释放板卡锁。', 'ok');
      await vcsRefreshAll({ silent: true });
    } catch (err) {
      vcsSetConflictFromErr(err, '释放锁被拒绝');
      showErrorBanner(err, '释放锁失败');
    } finally {
      state.vcs.lockBusy = false;
      notifyVcsUpdated('lock-release-end');
    }
  }

  async function vcsCommitSnapshot(msgArg) {
    const repoRoot = vcsRequireRepoRoot();
    const boardPath = String(state.vcs.boardPath || state.filename || '').trim();
    const msg = String(msgArg != null ? msgArg : (state.vcs.commitMsg || '')).trim();
    const owner = String(state.vcs.owner || '').trim() || 'human:engineer';
    if (!repoRoot) return;
    if (!boardPath) {
      showBanner('请先在「连接工程」中指定板文件。', 'warn');
      return;
    }
    if (!msg) {
      showBanner('请输入提交说明后再提交快照。', 'warn');
      return;
    }
    state.vcs.commitBusy = true;
    state.vcs.conflictAlert = null;
    notifyVcsUpdated('commit-start');
    try {
      const lockInfo = vcsGetActiveLockState();
      const payload = {
        repo_root: repoRoot,
        board_path: boardPath,
        message: msg,
        author: owner,
        owner,
      };
      if (lockInfo.status === 'mine' && lockInfo.lock && lockInfo.lock.lock_id) {
        payload.lock_token = lockInfo.lock.lock_id;
      } else if (state.vcs.activeLockToken) {
        payload.lock_token = state.vcs.activeLockToken;
      }
      const resp = await bridgeRequest('/api/v1/vcs/commit', 'POST', payload);
      const cid = resp && resp.commit && resp.commit.commit_id ? resp.commit.commit_id.slice(0, 8) : '';
      state.vcs.commitMsg = '';
      showBanner('硬件快照已提交：' + (cid || 'HEAD') + ' · ' + msg, 'ok');
      await vcsRefreshAll({ silent: true });
    } catch (err) {
      vcsSetConflictFromErr(err, '提交被锁或基线冲突阻止');
      showErrorBanner(err, '提交硬件快照失败');
    } finally {
      state.vcs.commitBusy = false;
      notifyVcsUpdated('commit-end');
    }
  }

  async function vcsCreateReleaseTag(opts) {
    const repoRoot = vcsRequireRepoRoot();
    const o = opts && typeof opts === 'object' ? opts : {};
    const tagName = String(o.name != null ? o.name : (state.vcs.tagName || '')).trim();
    if (!repoRoot) return;
    if (!tagName) {
      showBanner('请输入发布标签名（例如 v1.1.0-fab）。', 'warn');
      return;
    }
    state.vcs.commitBusy = true;
    state.vcs.conflictAlert = null;
    notifyVcsUpdated('tag-start');
    try {
      const targetRef = o.ref || (
        (state.vcs.diffHeadRef && state.vcs.diffHeadRef !== '__WORKDIR__') ? state.vcs.diffHeadRef : 'HEAD'
      );
      const payload = {
        repo_root: repoRoot,
        action: 'create',
        name: tagName,
        ref: targetRef,
        require_checks_passed: o.requireChecks != null ? Boolean(o.requireChecks) : Boolean(state.vcs.tagRequireChecks),
      };
      const useWaiver = o.useWaiver != null ? Boolean(o.useWaiver) : Boolean(state.vcs.tagUseWaiver);
      if (useWaiver) {
        payload.waiver = {
          approved_by: String(o.waiverBy != null ? o.waiverBy : (state.vcs.tagWaiverBy || state.vcs.owner || '')).trim(),
          reason: String(o.waiverReason != null ? o.waiverReason : (state.vcs.tagWaiverReason || '')).trim(),
        };
      }
      await bridgeRequest('/api/v1/vcs/tags', 'POST', payload);
      state.vcs.tagName = '';
      state.vcs.tagOpen = false;
      showBanner('已创建发布标签：' + tagName + '（指向 ' + String(targetRef).slice(0, 8) + '）。', 'ok');
      await vcsRefreshAll({ silent: true });
    } catch (err) {
      vcsSetConflictFromErr(err, '受保护发布标签门禁拦截');
      showErrorBanner(err, '创建发布标签失败');
    } finally {
      state.vcs.commitBusy = false;
      notifyVcsUpdated('tag-end');
    }
  }

  function vcsBuildDiffRequestBody(extra) {
    const repoRoot = String(state.vcs.repoRoot || '').trim();
    const boardPath = String(state.vcs.boardPath || '').trim();
    const body = Object.assign({}, extra || {});
    if (repoRoot) body.repo_root = repoRoot;
    const baseRef = state.vcs.diffBaseRef || 'HEAD';
    const headRef = state.vcs.diffHeadRef || '__WORKDIR__';
    if (baseRef === '__WORKDIR__') body.base_path = boardPath;
    else body.base_ref = baseRef;
    if (headRef === '__WORKDIR__') body.head_path = boardPath;
    else body.head_ref = headRef;
    return body;
  }

  function vcsComputeDiffBoardBbox(diffData) {
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    const pushPt = (x, y) => {
      const nx = Number(x);
      const ny = Number(y);
      if (!Number.isFinite(nx) || !Number.isFinite(ny)) return;
      if (nx < minX) minX = nx;
      if (ny < minY) minY = ny;
      if (nx > maxX) maxX = nx;
      if (ny > maxY) maxY = ny;
    };
    const pushBbox = (bb) => {
      if (Array.isArray(bb) && bb.length === 4) {
        pushPt(bb[0], bb[1]);
        pushPt(bb[2], bb[3]);
      }
    };
    const scanGeom = (g) => {
      if (!g || typeof g !== 'object') return;
      for (const ring of (g.outline || [])) {
        for (const p of (ring || [])) pushPt(p[0], p[1]);
      }
      for (const tr of (g.traces || [])) {
        for (const p of (tr.points || [])) pushPt(p[0], p[1]);
      }
      for (const v of (g.vias || [])) pushPt(v.x_mm, v.y_mm);
      for (const pd of (g.pads || [])) pushPt(pd.x_mm, pd.y_mm);
      for (const c of (g.components || [])) pushBbox(c.bbox_mm);
      for (const pr of (g.pours || [])) {
        for (const p of (pr.points || [])) pushPt(p[0], p[1]);
      }
    };
    if (diffData) {
      scanGeom(diffData.base_geometry);
      scanGeom(diffData.head_geometry);
      for (const e of (diffData.ecn_items || [])) pushBbox(e.bbox_mm);
    }
    if (!Number.isFinite(minX) || !Number.isFinite(maxX)) return [0, 0, 100, 100];
    if (maxX - minX < 1) { minX -= 5; maxX += 5; }
    if (maxY - minY < 1) { minY -= 5; maxY += 5; }
    return [minX, minY, maxX, maxY];
  }

  async function vcsRunDiff(opts) {
    const repoRoot = vcsRequireRepoRoot();
    if (!repoRoot) return null;
    if (opts && opts.baseRef) state.vcs.diffBaseRef = opts.baseRef;
    if (opts && opts.headRef) state.vcs.diffHeadRef = opts.headRef;
    if ((state.vcs.diffBaseRef === '__WORKDIR__' || state.vcs.diffHeadRef === '__WORKDIR__') && !String(state.vcs.boardPath || '').trim()) {
      showBanner('对比当前工作板卡需要先在「连接工程」中指定板文件。', 'warn');
      return null;
    }
    state.vcs.diffBusy = true;
    notifyVcsUpdated('diff-start');
    try {
      const body = vcsBuildDiffRequestBody({
        include_geometry: true,
        include_physics: true,
        top_k: 50,
      });
      const data = await bridgeRequest('/api/v1/vcs/diff', 'POST', body);
      state.vcs.diffData = data;
      state.vcs.ecnSevFilter = 'all';
      state.vcs.diffBoardBbox = vcsComputeDiffBoardBbox(data);
      state.vcs.diffFocusBox = null;
      const sum = data.summary || {};
      const rc = sum.risk_counts || {};
      showBanner('设计对比完成：共 ' + (sum.total_changes || 0) + ' 项变更。', (rc.critical || 0) > 0 ? 'warn' : 'ok');
      return data;
    } catch (err) {
      showErrorBanner(err, '执行设计对比失败');
      return null;
    } finally {
      state.vcs.diffBusy = false;
      notifyVcsUpdated('diff-end');
    }
  }

  async function vcsExportVisualDiffHtml() {
    const repoRoot = vcsRequireRepoRoot();
    if (!repoRoot) return;
    if ((state.vcs.diffBaseRef === '__WORKDIR__' || state.vcs.diffHeadRef === '__WORKDIR__') && !String(state.vcs.boardPath || '').trim()) {
      showBanner('导出对比报告需要先在「连接工程」中指定板文件。', 'warn');
      return;
    }
    state.vcs.diffExportBusy = true;
    notifyVcsUpdated('diff-export-start');
    try {
      const baseLbl = state.vcs.diffBaseRef === '__WORKDIR__' ? 'Workdir' : String(state.vcs.diffBaseRef || 'Base').slice(0, 8);
      const headLbl = state.vcs.diffHeadRef === '__WORKDIR__' ? 'Workdir' : String(state.vcs.diffHeadRef || 'Head').slice(0, 8);
      const body = vcsBuildDiffRequestBody({
        base_label: baseLbl,
        head_label: headLbl,
        title: 'EprjPhys Visual PCB Diff (' + baseLbl + ' -> ' + headLbl + ')',
        include_physics: true,
        return_html: true,
      });
      const resp = await bridgeRequest('/api/v1/vcs/visual-diff', 'POST', body);
      if (resp && typeof resp.html === 'string' && resp.html.length > 0) {
        const fname = 'eprjphys_visual_diff_' + baseLbl + '_vs_' + headLbl + '.html';
        downloadTextBlob(resp.html, fname, 'text/html;charset=utf-8');
        showBanner('离线 2D HTML 对比报告已下载：' + fname, 'ok');
      } else if (resp && resp.out_path) {
        showBanner('离线 2D HTML 对比报告已导出至：' + resp.out_path, 'ok');
      } else {
        showBanner('对比报告生成完成，但未返回 HTML 内容。', 'warn');
      }
    } catch (err) {
      showErrorBanner(err, '导出离线 2D HTML 报告失败');
    } finally {
      state.vcs.diffExportBusy = false;
      notifyVcsUpdated('diff-export-end');
    }
  }

  async function vcsRunCiPipeline(opts) {
    const boardPath = String(state.vcs.boardPath || '').trim();
    if (!boardPath) {
      showBanner('运行签核前请先在「连接工程」中指定板文件。', 'warn');
      if (typeof openConnectDrawer === 'function') openConnectDrawer();
      return null;
    }
    persistVcsInputs();
    const o = opts && typeof opts === 'object' ? opts : {};
    if (o.target) state.vcs.ciTarget = o.target;
    state.vcs.ciBusy = true;
    notifyVcsUpdated('ci-start');
    try {
      const repoRoot = String(state.vcs.repoRoot || '').trim();
      const body = {
        board_path: boardPath,
        target: state.vcs.ciTarget || 'pr-fast',
        include_emitters: true,
      };
      if (repoRoot) body.repo_root = repoRoot;
      if (state.vcs.diffBaseRef && state.vcs.diffBaseRef !== '__WORKDIR__') {
        body.base_ref = state.vcs.diffBaseRef;
      }
      if (state.vcs.headCommit && state.vcs.headCommit.commit_id) {
        body.commit_id = state.vcs.headCommit.commit_id;
      }
      const resp = await bridgeRequest('/api/v1/ci/run', 'POST', body, { timeoutMs: 180000 });
      state.vcs.ciReport = resp.report || null;
      state.vcs.ciEmitters = resp.emitters || null;
      if (resp.provenance && state.vcs.ciReport && !state.vcs.ciReport.provenance) {
        state.vcs.ciReport.provenance = resp.provenance;
      }
      const lvl = (state.vcs.ciReport && state.vcs.ciReport.signoff && state.vcs.ciReport.signoff.level)
        || String((state.vcs.ciReport && state.vcs.ciReport.status) || 'unknown').toLowerCase();
      showBanner('签核流水线 [' + body.target + '] 已完成。', (lvl === 'fail' || lvl === 'error') ? 'err' : (lvl === 'warn' ? 'warn' : 'ok'));
      if (repoRoot && state.vcs.initialized) {
        await vcsRefreshAll({ silent: true, keepAlert: true });
      }
      return resp;
    } catch (err) {
      showErrorBanner(err, '运行多阶段硬件签核失败');
      return null;
    } finally {
      state.vcs.ciBusy = false;
      notifyVcsUpdated('ci-end');
    }
  }

  async function vcsGenerateCiTemplates() {
    state.vcs.ciTplBusy = true;
    notifyVcsUpdated('ci-tpl-start');
    try {
      const boardPath = String(state.vcs.boardPath || 'board.epro2').trim() || 'board.epro2';
      const resp = await bridgeRequest('/api/v1/ci/templates', 'POST', {
        board_path: boardPath,
        project_name: vcsNormalizeBase(boardPath).replace(/\.[^.]+$/, '') || 'hardware-project',
        provider: 'all',
        target: state.vcs.ciTarget || 'physics-full',
      });
      state.vcs.ciTemplates = {
        manifest_yaml: resp.manifest_yaml || '',
        workflows: resp.workflows || {},
      };
      state.vcs.ciTplOpen = true;
      showBanner('已生成 eprjphys.yaml 与流水线配置模板。', 'ok');
      return state.vcs.ciTemplates;
    } catch (err) {
      showErrorBanner(err, '生成流水线模板失败');
      return null;
    } finally {
      state.vcs.ciTplBusy = false;
      notifyVcsUpdated('ci-tpl-end');
    }
  }
