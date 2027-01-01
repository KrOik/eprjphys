  // ===== Shared VCS & CI Bridge Client (exact http_bridge.py POST contract) =====
  var vcsDiffResultKey = null;
  const VcsClient = (() => {
  let _deps = null;

  function _createFallbackStore(st) {
    const apply = (patch) => {
      if (st && patch && typeof patch === 'object') Object.assign(st, patch);
    };
    const applyVcs = (patch) => {
      if (!st || !patch || typeof patch !== 'object') return;
      if (!st.vcs || typeof st.vcs !== 'object') st.vcs = {};
      Object.assign(st.vcs, patch);
    };
    return {
      selection: null,
      patchBoard: apply,
      patchAnalysis: apply,
      patchCanvas: apply,
      patchEngine: apply,
      patchVcs: applyVcs,
      patchSignoff: applyVcs,
      clearSelection() {},
      refresh() {},
    };
  }

  function _buildDefaultDeps() {
    const st = typeof state !== 'undefined' ? state : { vcs: {} };
    const store = typeof AppStore !== 'undefined' && AppStore && typeof AppStore.patchVcs === 'function'
      ? AppStore
      : _createFallbackStore(st);
    return {
      state: st,
      AppStore: store,
      bridgeRequest: typeof bridgeRequest === 'function' ? bridgeRequest : null,
      showBanner: typeof showBanner === 'function' ? showBanner : () => {},
      showErrorBanner: typeof showErrorBanner === 'function' ? showErrorBanner : () => {},
      Bus: typeof Bus !== 'undefined' ? Bus : null,
      Router: typeof Router !== 'undefined' ? Router : null,
      notifyVcsUpdated: typeof notifyVcsUpdated === 'function' ? notifyVcsUpdated : notifyVcsUpdatedImpl,
      vcsShowErrorBanner: typeof vcsShowErrorBanner === 'function' ? vcsShowErrorBanner : vcsShowErrorBannerImpl,
      ensureFreshBoardSyncedForVcs: typeof ensureFreshBoardSyncedForVcs === 'function' ? ensureFreshBoardSyncedForVcs : ensureFreshBoardSyncedForVcsImpl,
      vcsCurrentDiff: typeof vcsCurrentDiff === 'function' ? vcsCurrentDiff : vcsCurrentDiffImpl,
    };
  }

  function resolveDeps(overrides) {
    if (overrides && typeof overrides === 'object') {
      const base = _buildDefaultDeps();
      const next = Object.assign({}, base, overrides);
      if (overrides.state && !overrides.AppStore) {
        next.AppStore = _createFallbackStore(overrides.state);
      }
      _deps = next;
      return _deps;
    }
    if (_deps) return _deps;
    return _buildDefaultDeps();
  }

  function resetDeps() {
    _deps = null;
  }

  let vcsRefreshSeq = 0;
  let vcsDiffScope = null;
  let vcsRunningDiff = null;
  let vcsExportingDiff = null;
  let vcsRunningCi = null;
  let ciStartSeq = 0;

  function vcsDiffScopeKey() {
    const st = resolveDeps().state;
    const v = st.vcs;
    return JSON.stringify([
      st.bridgeGeneration, v.repoRoot, v.boardPath, v.projectKey,
      st.loadedBoardIdentity?.projectUuid, st.loadedDocumentUuid,
    ]);
  }

  const _HEX_PREFIX_RE = /^[0-9a-f]{6,64}$/i;
  const _RAW_COMMIT_ID_RE = /^[0-9a-f]{12,64}$/i;

  /**
   * Strip a leading `refs/heads/` prefix from a branch ref.
   * @param {unknown} ref
   * @returns {string}
   */
  function normalizeBranchRef(ref) {
    if (ref == null) return '';
    const raw = String(ref).trim();
    if (!raw) return '';
    return raw.startsWith('refs/heads/') ? raw.slice('refs/heads/'.length) : raw;
  }

  /**
   * Resolve a VCS ref (`HEAD`, `refs/heads/*`, `refs/tags/*`, bare branch, bare tag,
   * or commit ID, with optional `~N` ancestry) to its target commit ID, matching
   * backend resolution in `src/eprjphys/vcs/store.py`.
   * @param {unknown} ref
   * @param {Record<string, any> | null | undefined} vcsState
   * @returns {string | null}
   */
  function resolveRefToCommit(ref, vcsState) {
    if (ref == null) return null;
    const raw = String(ref).trim();
    if (!raw || raw === '__WORKDIR__' || raw.includes('\0') || raw.includes('\\')) return null;
    const v = vcsState && typeof vcsState === 'object' ? vcsState : {};

    let baseRef = raw;
    let stepsBack = 0;
    const tildeIdx = raw.lastIndexOf('~');
    if (tildeIdx >= 0) {
      const suffix = raw.slice(tildeIdx + 1);
      if (!/^\d+$/.test(suffix)) return null;
      baseRef = raw.slice(0, tildeIdx);
      stepsBack = Number(suffix);
    }

    const branches = Array.isArray(v.branches) ? v.branches : [];
    const tags = Array.isArray(v.tags) ? v.tags : [];
    const commits = Array.isArray(v.commits) ? v.commits : [];
    const knownCommits = new Map();
    for (let i = 0; i < commits.length; i += 1) {
      const c = commits[i];
      if (c && c.commit_id) knownCommits.set(String(c.commit_id), c);
    }
    if (v.headCommit && v.headCommit.commit_id) {
      const hid = String(v.headCommit.commit_id);
      knownCommits.set(hid, Object.assign({}, knownCommits.get(hid), v.headCommit));
    }

    let commitId = null;
    if (baseRef === 'HEAD') {
      commitId = v.headCommit?.commit_id ? String(v.headCommit.commit_id) : null;
    } else if (baseRef.startsWith('refs/heads/')) {
      const branchName = normalizeBranchRef(baseRef);
      const br = branches.find(b => b && b.name === branchName);
      commitId = br?.commit_id ? String(br.commit_id) : null;
    } else if (baseRef.startsWith('refs/tags/')) {
      const tagName = baseRef.slice('refs/tags/'.length);
      const tag = tags.find(t => t && t.name === tagName);
      commitId = tag?.commit_id ? String(tag.commit_id) : null;
    } else {
      const br = branches.find(b => b && b.name === baseRef && b.commit_id);
      const tag = tags.find(t => t && t.name === baseRef && t.commit_id);
      if (br) {
        commitId = String(br.commit_id);
      } else if (tag) {
        commitId = String(tag.commit_id);
      } else if (!baseRef.includes('/') && knownCommits.has(baseRef)) {
        commitId = baseRef;
      } else if (_HEX_PREFIX_RE.test(baseRef)) {
        const lower = baseRef.toLowerCase();
        const matches = [];
        for (const cid of knownCommits.keys()) {
          if (cid.toLowerCase().startsWith(lower)) matches.push(cid);
        }
        if (matches.length === 1) {
          commitId = matches[0];
        } else if (matches.length === 0 && _RAW_COMMIT_ID_RE.test(baseRef)) {
          commitId = baseRef;
        }
      }
    }

    if (!commitId) return null;
    for (let step = 0; step < stepsBack; step += 1) {
      const cur = knownCommits.get(commitId);
      const parentId = cur && Array.isArray(cur.parent_ids) && cur.parent_ids[0];
      if (!parentId) return null;
      commitId = String(parentId);
    }
    return commitId;
  }

  /**
   * Strip `refs/heads/` and `refs/tags/` prefixes and sanitize a ref for safe filenames.
   * @param {unknown} ref
   * @param {number} [maxLen=24]
   * @returns {string}
   */
  function formatRefFilenameSegment(ref, maxLen = 24) {
    const limit = Number.isFinite(Number(maxLen)) && Number(maxLen) > 0 ? Math.floor(Number(maxLen)) : 24;
    return String(ref || '')
      .trim()
      .replace(/^refs\/(heads|tags)\//, '')
      .slice(0, limit)
      .replace(/[^a-zA-Z0-9._-]/g, '_');
  }

  function vcsDiffKey(baseRef, headRef) {
    const st = resolveDeps().state;
    const v = st.vcs;
    const bRef = baseRef !== undefined ? baseRef : (v.diffBaseRef || 'HEAD');
    const hRef = headRef !== undefined ? headRef : (v.diffHeadRef || '__WORKDIR__');
    const revision = (ref) => {
      if (ref === '__WORKDIR__') {
        return [v.workspaceManaged ? v.syncedSource : v.boardStatus?.source_sha256,
          st.boardToken, Boolean(st.boardDirty), st.workspaceError];
      }
      if (typeof ref === 'string' && /^HEAD(?:$|[~^])/.test(ref)) {
        return [v.branch, resolveRefToCommit(ref, v) ?? v.headCommit?.commit_id ?? null];
      }
      return resolveRefToCommit(ref, v);
    };
    return JSON.stringify([vcsDiffScopeKey(), bRef, hRef, revision(bRef), revision(hRef),
      Number(v.moveToleranceMm) || 0]);
  }

  function vcsCurrentDiffImpl() {
    const st = resolveDeps().state;
    if (!st.vcs.diffData || vcsDiffResultKey !== vcsDiffKey()) return null;
    return st.vcs.diffData;
  }

  function vcsCurrentDiffError() {
    const st = resolveDeps().state;
    if (!st.vcs.diffError || st.vcs.diffErrorKey !== vcsDiffKey()) return null;
    return st.vcs.diffError;
  }

  function vcsSyncDiffState() {
    const d = resolveDeps();
    const v = d.state.vcs;
    const scope = vcsDiffScopeKey();
    const scopeChanged = vcsDiffScope !== null && vcsDiffScope !== scope;
    vcsDiffScope = scope;
    if (scopeChanged) {
      d.AppStore.patchVcs({
        diffBaseRef: 'HEAD',
        diffHeadRef: '__WORKDIR__',
        initialDiffPair: null,
        reviewOwnsPair: false,
      });
    }
    const invalidated = !!v.diffData && !d.vcsCurrentDiff();
    if (invalidated) {
      vcsDiffResultKey = null;
      d.AppStore.patchVcs({
        diffData: null,
        reviewData: null,
        reviewPairKey: null,
        diffFocusBox: null,
        diffFocusUntil: 0,
        diffTargetCam: null,
      });
      if (d.AppStore.selection?.ws === 'review') d.AppStore.selection = null;
    }
    const errorInvalidated = !!v.diffError && (scopeChanged || !vcsCurrentDiffError());
    if (errorInvalidated) {
      d.AppStore.patchVcs({
        diffError: null,
        diffErrorKey: null,
      });
    }
    const run = vcsRunningDiff;
    // A live comparison can synchronize an edit before sending its request.
    const diffPending = run && (scopeChanged || (run.key &&
      (run.selection !== vcsDiffKey() || run.key !== vcsDiffKey(run.baseRef, run.headRef))));
    if (diffPending) {
      const prevController = run.controller;
      run.cancelled = true;
      vcsRunningDiff = null;
      d.AppStore.patchVcs({
        diffBusy: false,
        diffStartedAt: null,
      });
      if (prevController) {
        try { prevController.abort(); } catch (_e) { /* ignore */ }
      }
    }
    const exportPending = vcsExportingDiff && vcsExportingDiff.key !== vcsDiffKey();
    if (exportPending) {
      vcsExportingDiff = null;
      d.AppStore.patchVcs({ diffExportBusy: false });
    }
    return scopeChanged || invalidated || errorInvalidated || Boolean(diffPending) || Boolean(exportPending);
  }

  function vcsBoardDiffChanged() {
    const d = resolveDeps();
    if (!d.state.vcs) return;
    if (vcsSyncDiffState()) d.notifyVcsUpdated('diff-invalidated');
  }

  function readProjectWorkspaceOverride(projectKey) {
    if (!projectKey) return null;
    try {
      const raw = window.localStorage.getItem(VCS_OVERRIDE_STORAGE_PREFIX + projectKey);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object' && parsed.repoRoot) {
        return {
          repoRoot: String(parsed.repoRoot || '').trim(),
          boardPath: String(parsed.boardPath || '').trim(),
        };
      }
    } catch (_e) {
      // Ignore storage errors
    }
    return null;
  }

  function saveProjectWorkspaceOverride(projectKey, repoRoot, boardPath) {
    if (!projectKey) return;
    try {
      window.localStorage.setItem(
        VCS_OVERRIDE_STORAGE_PREFIX + projectKey,
        JSON.stringify({ repoRoot: String(repoRoot || '').trim(), boardPath: String(boardPath || '').trim() })
      );
    } catch (_e) {
      // Ignore storage errors
    }
  }

  function clearProjectWorkspaceOverride(projectKey) {
    if (!projectKey) return;
    try {
      window.localStorage.removeItem(VCS_OVERRIDE_STORAGE_PREFIX + projectKey);
    } catch (_e) {
      // Ignore storage errors
    }
  }

  function clearAutoWorkspaceBinding() {
    const d = resolveDeps();
    ++vcsRefreshSeq;
    d.AppStore.patchVcs({
      repoRoot: '', boardPath: '', managedRepoRoot: '', managedBoardPath: '',
      projectName: '', projectKey: '', initialized: false, headCommit: null,
      commits: [], ledger: [], status: null, syncedSource: '', editorPending: false, editorPendingCommitId: '', historyOnly: false,
      statusBusy: false, branch: null, boardStatus: null, branches: [], tags: [], locks: [],
      reviewData: null, reviewBusy: false, reviewPairKey: null,
    });
    vcsBoardDiffChanged();
    d.AppStore.refresh();
  }

  function applyAutoWorkspaceFromInspect(ws, opts) {
    if (!ws || typeof ws !== 'object') return;
    const d = resolveDeps();
    const st = d.state;
    const o = opts || {};
    const pKey = String(ws.project_key || '').trim();
    const pName = String(ws.project_name || '').trim();
    const managedRoot = String(ws.repo_root || '').trim();
    const managedBoard = String(ws.board_path || '').trim();

    const patch = {
      projectKey: pKey,
      syncedSource: ws.source_sha256 || '',
    };
    if (pName) patch.projectName = pName;
    if (managedRoot) patch.managedRepoRoot = managedRoot;
    if (managedBoard) patch.managedBoardPath = managedBoard;

    const custom = pKey ? readProjectWorkspaceOverride(pKey) : null;
    patch.historyOnly = Boolean(ws.history_only && !custom);
    if (custom && custom.repoRoot) {
      patch.repoRoot = custom.repoRoot;
      patch.boardPath = custom.boardPath || managedBoard || st.filename || '';
      patch.workspaceManaged = false;
    } else if (managedRoot) {
      patch.repoRoot = managedRoot;
      patch.boardPath = managedBoard || st.filename || '';
      patch.workspaceManaged = Boolean(ws.managed !== false);
      if (typeof ws.vcs_initialized === 'boolean') {
        patch.initialized = ws.vcs_initialized;
      }
    }
    d.AppStore.patchVcs(patch);
    if (st.vcs.repoRoot) {
      setTimeout(() => {
        if (!st.vcs.statusBusy && !st.vcs.revisionBusy && !st.vcs.commitBusy) {
          vcsRefreshAll({ silent: o.silent !== false });
        }
      }, 0);
    }
  }

  async function restoreAutoWorkspace() {
    const d = resolveDeps();
    const st = d.state;
    if (!st.vcs.managedRepoRoot) return;
    if (st.vcs.projectKey) {
      clearProjectWorkspaceOverride(st.vcs.projectKey);
    }
    d.AppStore.patchVcs({
      repoRoot: st.vcs.managedRepoRoot,
      boardPath: st.vcs.managedBoardPath || st.filename || '',
      workspaceManaged: true,
    });
    vcsBoardDiffChanged();
    d.AppStore.refresh();
    await vcsRefreshAll({ silent: true });
    d.showBanner('已恢复自动绑定到当前 EDA 工程工作区。', 'ok');
  }

  // Re-export even with canvas listeners: older hosts can miss edits.
  async function ensureFreshBoardSyncedForVcsImpl() {
    const d = resolveDeps();
    const st = d.state;
    if (st.requireManualBoardRead) {
      d.showBanner('引擎已切换，请手动重新读取 PCB。', 'warn');
      return false;
    }
    if (!hasEda()) return true;
    const data = await handleReadCurrentPcb({
      auto: true, silent: true, keepAnalysis: Boolean(st.boardToken),
      keepGen: Boolean(st.boardToken), autoAnalyze: false,
    });
    if (data?.workspace_error) {
      // A pending upload discovered during Commit cannot use the scheduled
      // refresh (commitBusy). Fetch the restore HEAD before enabling resume.
      if (data.pending_workspace && st.vcs.editorPending && st.vcs.commitBusy) {
        await vcsRefreshAll({ silent: true });
      }
      return false;
    }
    if (data?.board_token && data.board_token === st.boardToken && !st.boardDirty) {
      d.AppStore.patchCanvas({
        lastVerifiedCanvasExport: {
          boardToken: st.boardToken,
          canvasSignature: st.canvasSignature,
          canvasRevision: st.canvasRevision,
          boardReadVersion: st.boardReadVersion,
        },
      });
      return true;
    }
    if (st.lastBoardSyncError) {
      d.vcsShowErrorBanner(st.lastBoardSyncError, '同步当前 PCB 失败', { recovery: 'board-sync' });
    } else {
      d.showBanner('无法确认当前 PCB 内容，请重新同步后再试。', 'warn');
    }
    return false;
  }

  function initVcsStateFromStorage() {
    const d = resolveDeps();
    const st = d.state;
    const vcsPatch = {};
    let ownerCustomized = false;
    try {
      // In EDA host mode, avoid polluting a newly opened project with another project's global paths.
      if (!hasEda()) {
        const savedRepo = window.localStorage.getItem(VCS_REPO_STORAGE_KEY);
        if (savedRepo && savedRepo.trim()) vcsPatch.repoRoot = savedRepo.trim();
        const savedBoard = window.localStorage.getItem(VCS_BOARD_STORAGE_KEY);
        if (savedBoard && savedBoard.trim()) vcsPatch.boardPath = savedBoard.trim();
      }
      const savedOwner = window.localStorage.getItem(VCS_OWNER_STORAGE_KEY);
      if (savedOwner && savedOwner.trim()) {
        vcsPatch.owner = savedOwner.trim();
        ownerCustomized = true;
      }
    } catch (_e) {
      // Ignore restricted storage in sandboxed iframes
    }
    if (ownerCustomized) d.AppStore.patchBoard({ ownerCustomized: true });
    if (!vcsPatch.owner && !st.vcs.owner) vcsPatch.owner = st.defaultOwner || 'human:engineer';
    if (!vcsPatch.boardPath && !st.vcs.boardPath && st.filename) vcsPatch.boardPath = st.filename;
    if (Object.keys(vcsPatch).length > 0) d.AppStore.patchVcs(vcsPatch);
  }

  function persistVcsInputs(opts) {
    const d = resolveDeps();
    const st = d.state;
    const o = opts || {};
    try {
      if (o.explicitOverride && st.vcs.projectKey) {
        saveProjectWorkspaceOverride(st.vcs.projectKey, st.vcs.repoRoot, st.vcs.boardPath);
        d.AppStore.patchVcs({ workspaceManaged: false });
      } else if (!hasEda() && !st.vcs.workspaceManaged) {
        if (st.vcs.repoRoot) window.localStorage.setItem(VCS_REPO_STORAGE_KEY, st.vcs.repoRoot);
        if (st.vcs.boardPath) window.localStorage.setItem(VCS_BOARD_STORAGE_KEY, st.vcs.boardPath);
      }
      if (st.ownerCustomized && st.vcs.owner) {
        window.localStorage.setItem(VCS_OWNER_STORAGE_KEY, st.vcs.owner);
      }
    } catch (_e) {
      // Ignore storage access errors
    }
  }

  function downloadTextBlob(content, filename, mimeType) {
    if (typeof prepareWatermarkedDownload === 'function') content = prepareWatermarkedDownload(content, filename, mimeType);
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

  function vcsGetActiveLocks() {
    const locks = Array.isArray(state.vcs.locks) ? state.vcs.locks : [];
    const nowMs = Date.now();
    const curOwner = String(state.vcs.owner || '').trim();
    return locks
      .filter((l) => {
        if (!l || l.expired) return false;
        if (l.expires_at_utc) {
          const exp = Date.parse(l.expires_at_utc);
          if (Number.isFinite(exp) && exp <= nowMs) return false;
        }
        return true;
      })
      .map((l) => {
        const expMs = l.expires_at_utc ? Date.parse(l.expires_at_utc) : NaN;
        const remainingSec = Number.isFinite(expMs) ? Math.max(0, Math.floor((expMs - nowMs) / 1000)) : 0;
        const isMine = Boolean(curOwner && String(l.owner || '').trim() === curOwner);
        return Object.assign({}, l, { remainingSec, isMine });
      });
  }

  function vcsGetActiveLockState() {
    const activeLocks = vcsGetActiveLocks();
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
    return { status: matched.isMine ? 'mine' : 'conflict', lock: matched, remainingSec: matched.remainingSec };
  }

  function ensureVcsLockTicker() {
    const d = resolveDeps();
    if (d.state.vcs.ttlTimerId != null) return;
    const timerId = setInterval(() => {
      const info = vcsGetActiveLockState();
      if (info.status !== 'unlocked') {
        resolveDeps().AppStore.refresh();
      }
    }, 15000);
    d.AppStore.patchVcs({ ttlTimerId: timerId });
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

  function vcsIsEmptyDetailText(val) {
    if (val == null) return true;
    const t = String(val).trim();
    return !t || t === '{}' || t === '[]' || t === 'null';
  }

  function vcsStripEmptyDetailSuffix(text) {
    return String(text || '').replace(/\s*(?:\(\{\}\)|（\{\}）)\s*$/g, '').trim();
  }

  function vcsValidateRefName(rawName, kind) {
    const cleaned = String(rawName == null ? '' : rawName).trim();
    const isTag = kind === 'tag';
    if (!cleaned) {
      return isTag
        ? '请输入发布版本号（如 v1.0.0）。'
        : '请输入新分支名称（例如 feat/usb-routing）。';
    }
    if (/\s/.test(cleaned)) {
      return isTag
        ? '发布版本号不能包含空格（例如可填 v1.0.0 或 human-edit）；如果您想填写修改说明并保存当前板卡，请使用上方的「提交版本 (Commit)」'
        : '分支名称不能包含空格（例如可填 feat/usb-routing）。';
    }
    const parts = cleaned.split('/');
    if (
      cleaned.startsWith('-') ||
      cleaned === '@' ||
      cleaned === 'HEAD' ||
      cleaned.startsWith('/') ||
      cleaned.endsWith('/') ||
      cleaned.endsWith('.') ||
      cleaned.includes('//') ||
      cleaned.includes('..') ||
      cleaned.includes('@{') ||
      /[\x00-\x20\x7f~^:?*\[\\]/.test(cleaned) ||
      parts.some((p) => !p || p === '.' || p === '..' || p.startsWith('.') || p.endsWith('.lock'))
    ) {
      return isTag
        ? '发布版本号包含无效字符或保留名称（不能以 - 或 . 开头、不能以 .lock 结尾，且不能含 ~ ^ : ? * [ \\ 或连续 .. //，例如可填 v1.0.0）。'
        : '分支名称包含无效字符或保留名称（不能以 - 或 . 开头、不能以 .lock 结尾，且不能含 ~ ^ : ? * [ \\ 或连续 .. //，例如可填 feat/usb-routing）。';
    }
    return '';
  }

  function vcsSanitizeError(err) {
    if (!err || typeof err !== 'object') return err;
    const clone = Object.assign(new Error(err.message || ''), err);
    if (err.name) clone.name = err.name;
    if (vcsIsEmptyDetailText(clone.technical_detail)) {
      clone.technical_detail = '';
    }
    if (clone.error_details && typeof clone.error_details === 'object' && !Array.isArray(clone.error_details)) {
      if (Object.keys(clone.error_details).length === 0) {
        clone.error_details = null;
      }
    }
    let rawMsg = vcsStripEmptyDetailSuffix(clone.user_message || clone.message || '');
    const code = String(clone.error_code || clone.code || '').toLowerCase();
    const lowMsg = rawMsg.toLowerCase();

    if (code === 'editor_sync_pending') {
      rawMsg = '工作区已恢复，请先在版本管理中完成画布同步，再提交新修改。';
    } else if (code.includes('invalid_ref') || lowMsg.includes('invalid tag name') || lowMsg.includes('invalid branch name')) {
      const quoted = /['"]([^'"]*)['"]/.exec(rawMsg);
      const badVal = quoted ? quoted[1] : '';
      if (lowMsg.includes('branch')) {
        rawMsg = /\s/.test(badVal)
          ? '分支名称不能包含空格（例如可填 feat/usb-routing）。'
          : '分支名称格式无效（不能包含空格或 ~ ^ : ? * [ \\ 等特殊字符）。';
      } else if (/\s/.test(badVal) || lowMsg.includes('tag')) {
        rawMsg = /\s/.test(badVal)
          ? '发布版本号不能包含空格（例如可填 v1.0.0 或 human-edit）；如果您想填写修改说明并保存当前板卡，请使用上方的「提交版本 (Commit)」'
          : '发布版本号格式无效（不能包含空格或 ~ ^ : ? * [ \\ 等特殊字符，例如可填 v1.0.0）。';
      }
    } else if (code.includes('tag_exists') || lowMsg.includes('tag already exists')) {
      rawMsg = '该发布版本号已存在，请使用新的版本号（如 v1.0.1）。';
    } else if (code.includes('branch_exists') || lowMsg.includes('branch already exists')) {
      rawMsg = '该分支已存在，请直接切换分支或使用其他名称。';
    } else if (code.includes('tag_gate') || lowMsg.includes('protected tag')) {
      rawMsg = '发布前物理与 DRC 检查未通过；请先通过检查，或勾选「跳过检查直接发布」并填写说明。';
    } else if (code.includes('empty_message') || lowMsg.includes('commit message must be non-empty')) {
      rawMsg = '请先输入提交说明 (Commit Message) 后再提交版本。';
    } else if (code.includes('ref_not_found') && lowMsg.includes('no commits yet')) {
      rawMsg = '当前版本库尚无提交记录，请先在上方「提交当前改动 (Git Commit)」提交首个版本后再发布版本号。';
    }

    clone.message = rawMsg;
    if (clone.user_message != null || clone.httpStatus != null) {
      clone.user_message = rawMsg;
    }
    return clone;
  }

  function vcsShowErrorBannerImpl(err, context, extraOpts) {
    const d = resolveDeps();
    const cleanErr = vcsSanitizeError(err);
    const opts = Object.assign({}, extraOpts || {});
    if (!cleanErr || vcsIsEmptyDetailText(cleanErr.technical_detail)) {
      opts.detail = '';
    }
    d.showErrorBanner(cleanErr, context, opts);
  }

  function vcsSetConflictFromErr(err, fallbackTitle) {
    const d = resolveDeps();
    const cleanErr = vcsSanitizeError(err);
    const det = (cleanErr && cleanErr.error_details && typeof cleanErr.error_details === 'object') ? cleanErr.error_details : {};
    const lockObj = det.lock && typeof det.lock === 'object' ? det.lock : null;
    const code = String((cleanErr && cleanErr.error_code) || '').toLowerCase();
    const isConflict = (cleanErr && cleanErr.httpStatus === 409) || code.includes('lock') || code.includes('stale') || code.includes('tag_gate');
    if (isConflict) {
      d.AppStore.patchVcs({
        conflictAlert: {
          kind: code || 'conflict',
          title: fallbackTitle || (code.includes('tag_gate') ? '发布前物理与 DRC 检查未通过' : '板卡协作锁或版本冲突'),
          message: (cleanErr && (cleanErr.user_message || cleanErr.message)) || '操作被板卡锁定或发布前检查拦截',
          owner: lockObj ? String(lockObj.owner || '') : '',
          reason: lockObj ? String(lockObj.reason || '') : '',
          expiresAt: lockObj ? String(lockObj.expires_at_utc || '') : '',
          missingChecks: Array.isArray(det.missing_checks) ? det.missing_checks : [],
          failedChecks: Array.isArray(det.failed_checks) ? det.failed_checks : [],
        },
      });
    }
  }

  function notifyVcsUpdatedImpl(reason) {
    const d = resolveDeps();
    const diffChanged = vcsSyncDiffState();
    d.AppStore.refresh();
    if (d.Router && typeof d.Router.updateBadges === 'function') d.Router.updateBadges();
    if (d.Router && typeof d.Router.updateToolbar === 'function') d.Router.updateToolbar();
    if (d.Bus && typeof d.Bus.emit === 'function') {
      d.Bus.emit('vcs:updated', { reason: reason || 'refresh', diffChanged, vcs: d.state.vcs });
    }
  }

  async function vcsInitRepo() {
    const d = resolveDeps();
    const st = d.state;
    const repoRoot = vcsRequireRepoRoot();
    if (!repoRoot) return;
    if (st.vcs.statusBusy || st.vcs.commitBusy || st.vcs.revisionBusy) return;
    d.AppStore.patchVcs({ statusBusy: true, conflictAlert: null });
    d.notifyVcsUpdated('init-start');
    try {
      const initPayload = {
        repo_root: repoRoot,
        default_branch: 'main',
      };
      if (st.boardToken) initPayload.board_token = st.boardToken;
      const resp = await d.bridgeRequest('/api/v1/vcs/init', 'POST', initPayload);
      const created = resp && resp.repo && resp.repo.created;
      d.AppStore.patchVcs({ initialized: true });
      d.showBanner(created ? '工程版本仓库已初始化。' : '工程版本仓库已存在，已加载最新状态。', 'ok');
      await vcsRefreshAll({ silent: true });
    } catch (err) {
      d.vcsShowErrorBanner(err, '初始化工程仓库失败');
    } finally {
      d.AppStore.patchVcs({ statusBusy: false });
      d.notifyVcsUpdated('init-end');
    }
  }

  async function vcsRefreshAll(opts) {
    const d = resolveDeps();
    const curState = d.state;
    if (curState.clearingVault) return;
    const o = opts || {};
    const repoRoot = vcsRequireRepoRoot();
    if (!repoRoot) return;
    const seq = ++vcsRefreshSeq;
    const scope = vcsDiffScopeKey();
    const stale = () => curState.clearingVault || seq !== vcsRefreshSeq || scope !== vcsDiffScopeKey();
    const startPatch = { statusBusy: true };
    if (!o.keepAlert) startPatch.conflictAlert = null;
    d.AppStore.patchVcs(startPatch);
    if (!o.silent) d.notifyVcsUpdated('refresh-start');
    try {
      const body = { repo_root: repoRoot, include_git: true };
      if (!curState.vcs.historyOnly && curState.vcs.boardPath && curState.vcs.boardPath.trim()) {
        body.board_path = curState.vcs.boardPath.trim();
      }
      if (!curState.vcs.historyOnly && curState.boardToken) {
        body.board_token = curState.boardToken;
      }
      const st = await d.bridgeRequest('/api/v1/vcs/status', 'POST', body);
      if (stale()) return;
      const prevHeadId = curState.vcs.headCommit?.commit_id || null;
      const nextHeadId = st.head_commit?.commit_id || null;
      const nextBranch = st.branch || null;
      d.AppStore.patchVcs({
        initialized: Boolean(st.initialized),
        branch: nextBranch,
      });
      if (prevHeadId !== nextHeadId) invalidateSignoff();
      const wasPending = curState.vcs.editorPending;
      const isPending = Boolean(st.editor_pending);
      const statusPatch = {
        headCommit: st.head_commit || null,
        boardStatus: st.board_status || null,
        editorPending: isPending,
        editorPendingCommitId: isPending ? String(nextHeadId || '') : '',
        locks: Array.isArray(st.locks) ? st.locks : [],
        branches: Array.isArray(st.branches) ? st.branches : [],
        tags: Array.isArray(st.tags) ? st.tags : [],
      };
      if (st.editor_pending === false && (wasPending || /EDITOR_SYNC_PENDING/.test(curState.workspaceErrorDetail))) {
        if (/EDITOR_SYNC_PENDING/.test(curState.workspaceErrorDetail)) {
          d.AppStore.patchBoard({ workspaceError: '', workspaceErrorDetail: '' });
        }
        if (typeof clearRecoveredBanner === 'function') clearRecoveredBanner('editor-sync');
      }
      if (st.git_revision && typeof st.git_revision === 'object') {
        d.AppStore.patchBoard({ gitRevision: st.git_revision });
        statusPatch.gitRevision = st.git_revision;
      }
      if (st.manifest_summary && typeof st.manifest_summary === 'object') {
        statusPatch.manifestSummary = st.manifest_summary;
        if (st.manifest_summary.targets && typeof st.manifest_summary.targets === 'object') {
          statusPatch.manifestTargets = st.manifest_summary.targets;
        }
        if (st.manifest_summary.gates && typeof st.manifest_summary.gates === 'object') {
          statusPatch.manifestGates = st.manifest_summary.gates;
        }
        if (Array.isArray(st.manifest_summary.protected_branches)) {
          statusPatch.protectedBranches = st.manifest_summary.protected_branches.slice();
        }
      }
      d.AppStore.patchVcs(statusPatch);

      const lockInfo = vcsGetActiveLockState();
      if (lockInfo.status === 'mine' && lockInfo.lock && lockInfo.lock.lock_id) {
        d.AppStore.patchVcs({ activeLockToken: lockInfo.lock.lock_id });
      } else if (lockInfo.status !== 'mine') {
        d.AppStore.patchVcs({ activeLockToken: '' });
      }

      if (curState.vcs.initialized) {
        const [logRes, ledgerRes] = await Promise.allSettled([
          d.bridgeRequest('/api/v1/vcs/log', 'POST', { repo_root: repoRoot, limit: 30 }),
          d.bridgeRequest('/api/v1/vcs/ledger', 'POST', { repo_root: repoRoot, action: 'ledger', limit: 30 }),
        ]);
        if (stale()) return;
        const nextCommits = logRes.status === 'fulfilled'
          ? (logRes.value && Array.isArray(logRes.value.commits) ? logRes.value.commits : [])
          : [];
        const nextLedger = ledgerRes.status === 'fulfilled'
          ? (ledgerRes.value && Array.isArray(ledgerRes.value.ledger)
            ? ledgerRes.value.ledger
            : (ledgerRes.value && Array.isArray(ledgerRes.value.entries) ? ledgerRes.value.entries : []))
          : [];
        const logPatch = { commits: nextCommits, ledger: nextLedger };
        if (!curState.vcs.reviewOwnsPair && nextCommits.length >= 2 && (curState.vcs.diffBaseRef === 'HEAD' || !curState.vcs.diffBaseRef)) {
          const tag0 = curState.vcs.tags && curState.vcs.tags.length > 0 ? curState.vcs.tags[0].name : null;
          const nextBase = tag0 || nextCommits[nextCommits.length - 1].commit_id;
          const nextHead = nextCommits[0].commit_id;
          logPatch.diffBaseRef = nextBase;
          logPatch.diffHeadRef = nextHead;
          logPatch.initialDiffPair = [nextBase, nextHead];
        }
        d.AppStore.patchVcs(logPatch);
      } else {
        d.AppStore.patchVcs({ commits: [], ledger: [] });
      }
      if (!o.silent) {
        d.showBanner('工程状态已刷新：分支 ' + (curState.vcs.branch || '未初始化') + '，共 ' + curState.vcs.commits.length + ' 条提交。', 'info');
      }
    } catch (err) {
      if (!o.silent && !stale()) d.vcsShowErrorBanner(err, '刷新工程版本状态失败');
    } finally {
      if (seq === vcsRefreshSeq) {
        d.AppStore.patchVcs({ statusBusy: false });
        ensureVcsLockTicker();
        d.notifyVcsUpdated('refresh-end');
      }
    }
  }

  async function vcsSwitchBranch(branchName) {
    const d = resolveDeps();
    const st = d.state;
    const repoRoot = vcsRequireRepoRoot();
    if (!repoRoot || !branchName) return false;
    if (branchName === st.vcs.branch) return false;
    if (st.vcs.statusBusy || st.vcs.commitBusy || st.vcs.revisionBusy) return false;
    if (st.vcs.editorPending) {
      d.showBanner('上次恢复尚未同步至编辑器，请先继续同步后再切换分支。', 'warn');
      return false;
    }
    const bs = st.vcs.boardStatus || null;
    const wtState = bs && bs.state ? String(bs.state) : '';
    const hasUncommitted = Boolean(
      (bs && bs.dirty === true) ||
      wtState === 'modified' || wtState === 'metadata_only_change' || wtState === 'untracked' ||
      st.boardDirty
    );
    if (hasUncommitted) {
      const confirmed = typeof openSettingsConfirmModal === 'function'
        ? await openSettingsConfirmModal({
            title: '切换分支前存在未提交改动',
            message: '当前分支「' + (st.vcs.branch || 'HEAD') + '」存在未提交的 PCB 改动。是否先保存一个快照，再切换至分支「' + branchName + '」并加载该分支板卡？',
            confirmLabel: '保存快照并切换',
            cancelLabel: '取消',
          })
        : false;
      if (!confirmed) return false;
    }
    d.AppStore.patchVcs({ statusBusy: true, conflictAlert: null });
    d.notifyVcsUpdated('branch-switch-start');
    let switched = false;
    let mutated = false;
    try {
      if (hasUncommitted) {
        if (!await ensureFreshBoardSyncedForVcs()) return false;
        const snapBoardPath = String(st.vcs.boardPath || st.filename || '').trim();
        const snapOwner = String(st.vcs.owner || '').trim() || st.defaultOwner || 'human:engineer';
        const lockInfo = vcsGetActiveLockState();
        const snapPayload = {
          repo_root: repoRoot,
          board_path: snapBoardPath || undefined,
          board_token: st.boardToken || undefined,
          expected_source: st.vcs.workspaceManaged ? st.vcs.syncedSource || undefined : undefined,
          message: '切换至分支 ' + branchName + ' 前自动保存快照',
          author: snapOwner,
          owner: snapOwner,
        };
        if (lockInfo.status === 'mine' && lockInfo.lock && lockInfo.lock.lock_id) {
          snapPayload.lock_token = lockInfo.lock.lock_id;
        } else if (st.vcs.activeLockToken) {
          snapPayload.lock_token = st.vcs.activeLockToken;
        }
        await d.bridgeRequest('/api/v1/vcs/commit', 'POST', snapPayload);
        mutated = true;
        invalidateSignoff();
      }
      const resp = await d.bridgeRequest('/api/v1/vcs/branches', 'POST', {
        repo_root: repoRoot,
        action: 'switch',
        name: branchName,
      });
      mutated = true;
      if (repoRoot !== String(st.vcs.repoRoot || '').trim()) return false;
      const branchPatch = { branch: branchName };
      if (resp && Array.isArray(resp.locks)) {
        branchPatch.locks = resp.locks;
      }
      if (resp && Array.isArray(resp.branches)) {
        branchPatch.branches = resp.branches;
      }
      d.AppStore.patchVcs(branchPatch);
      if (typeof EDSStore !== 'undefined' && EDSStore && typeof EDSStore.patch === 'function') {
        EDSStore.patch('revision', { branch: branchName });
      }
      if (typeof renderContextBar === 'function') renderContextBar();
      const targetCid = (resp && resp.result && resp.result.commit_id)
        || (Array.isArray(st.vcs.branches) && (st.vcs.branches.find((b) => b.name === branchName) || {}).commit_id)
        || '';
      const boardPath = String(st.vcs.boardPath || '').trim();
      const baseUrl = typeof getValidatedBridgeBase === 'function' ? getValidatedBridgeBase() : '';
      const canRestore = Boolean(
        targetCid && boardPath && !st.vcs.historyOnly &&
        (!baseUrl || (typeof isLoopbackEndpointUrl === 'function' && isLoopbackEndpointUrl(baseUrl)))
      );
      let boardRestored = false;
      if (canRestore) {
        const live = hasEda() && st.vcs.workspaceManaged && st.loadedDocumentUuid;
        const project = st.loadedBoardIdentity?.projectUuid;
        const revReq = {
          action: 'checkout',
          repo_root: repoRoot,
          ref: targetCid,
          branch: branchName,
          board_path: boardPath,
          board_token: st.boardToken || undefined,
          expected_head: targetCid,
          confirmed: true,
        };
        if (live) {
          revReq.document_uuid = live;
          revReq.project_uuid = project;
          if (typeof WorkbenchBridge !== 'undefined' && WorkbenchBridge && typeof WorkbenchBridge.assertBinding === 'function') {
            WorkbenchBridge.assertBinding(revReq, await readEdaProjectContext());
          }
        }
        const revResult = await d.bridgeRequest(
          '/api/v1/vcs/revision',
          'POST',
          revReq,
          baseUrl ? { baseUrl, timeoutMs: 600000 } : undefined
        );
        if (revResult && revResult.editor) {
          const pendingCommitId = String((revResult && revResult.commit_id) || targetCid || '').trim();
          if (typeof WorkbenchBridge === 'undefined' || !WorkbenchBridge || typeof WorkbenchBridge.execute !== 'function') {
            d.AppStore.patchVcs({ editorPending: true, editorPendingCommitId: pendingCommitId });
            throw new Error('宿主同步桥未就绪，请重新同步画布。');
          }
          const editor = { ...revResult.editor, force: false };
          const verifyLegacyRestore = async (workspace) => {
            if (workspace.repo_root !== repoRoot || workspace.board_path !== boardPath || !revResult.commit_id) return false;
            const check = await d.bridgeRequest('/api/v1/vcs/status', 'POST', {
              repo_root: repoRoot, board_path: boardPath,
            }, baseUrl ? { baseUrl } : undefined);
            return check.editor_pending === false && check.branch === branchName &&
              check.head_commit?.commit_id === revResult.commit_id && check.board_status?.state === 'clean' &&
              check.board_status.source_sha256 === check.head_commit.source_sha256;
          };
          const checkCopper = async (source) => {
            const preview = await d.bridgeRequest('/api/v1/vcs/revision', 'POST', {
              action: 'preview_copper', repo_root: repoRoot, board_path: boardPath, branch: branchName,
              ref: revResult.commit_id, expected_head: revResult.commit_id,
              project_uuid: project, document_uuid: live, editor_source: source,
              restore_transaction_id: editor.transaction_id,
            }, baseUrl ? { baseUrl, timeoutMs: 60000 } : undefined);
            const c = preview && preview.copper;
            if (!c) return null;
            if (!await openSettingsConfirmModal({
              title: '确认保存 EDA 重建的覆铜',
              message: '走线、元件、规则及覆铜边界与目标一致。重建涉及 ' + c.contours +
                ' 个轮廓，差异面积合计约 ' + c.difference_mm2.toPrecision(4) +
                ' mm²。保存将保留历史原件，发布前请重新预检。',
              confirmLabel: '接受重建并保存',
            })) throw new Error('已取消保存重建的覆铜。可核对画布后继续同步。');
            return c.digest;
          };
          let reply;
          try {
            reply = await WorkbenchBridge.execute(editor, false, verifyLegacyRestore, checkCopper);
          } catch (edErr) {
            d.AppStore.patchVcs({ editorPending: true, editorPendingCommitId: pendingCommitId });
            throw edErr;
          }
          if (!reply || !reply.ok || !reply.source_verified) {
            d.AppStore.patchVcs({ editorPending: true, editorPendingCommitId: pendingCommitId });
            throw new Error((reply && reply.error) || '画布回读失败。');
          }
          d.AppStore.patchVcs({ editorPending: false, editorPendingCommitId: '', conflictAlert: null });
          boardRestored = true;
        } else if (revResult && revResult.content_base64 && typeof inspectBoardBase64 === 'function') {
          const synced = await inspectBoardBase64(revResult.filename, revResult.content_base64, { autoAnalyze: false });
          if (!synced?.board_token || synced.workspace_error) throw new Error('请重新加载切换后的板文件。');
          boardRestored = true;
        }
      }
      invalidateSignoff();
      switched = true;
      d.showBanner(
        boardRestored
          ? ('已切换至分支：' + branchName + '，并已加载该分支板卡。')
          : ('已切换至分支：' + branchName + '。'),
        'ok'
      );
    } catch (err) {
      d.vcsShowErrorBanner(err, st.vcs.editorPending ? '分支已切换，编辑器同步未完成' : '切换分支失败');
    } finally {
      try {
        if (mutated && repoRoot === String(st.vcs.repoRoot || '').trim()) {
          await vcsRefreshAll({ silent: true });
        }
      } finally {
        d.AppStore.patchVcs({ statusBusy: false });
        d.notifyVcsUpdated('branch-switch-end');
      }
    }
    return switched;
  }

  async function vcsCreateBranch(nameArg, startRefArg) {
    const d = resolveDeps();
    const st = d.state;
    const name = String(nameArg != null ? nameArg : (st.vcs.newBranchName || '')).trim();
    const branchErr = vcsValidateRefName(name, 'branch');
    if (branchErr) {
      d.showBanner(branchErr, 'warn');
      return false;
    }
    const repoRoot = vcsRequireRepoRoot();
    if (!repoRoot) return false;
    if (st.vcs.statusBusy || st.vcs.commitBusy || st.vcs.revisionBusy) return false;
    const startRef = String(startRefArg != null ? startRefArg : 'HEAD').trim() || 'HEAD';
    d.AppStore.patchVcs({ statusBusy: true });
    d.notifyVcsUpdated('branch-create-start');
    let created = false;
    try {
      await d.bridgeRequest('/api/v1/vcs/branches', 'POST', {
        repo_root: repoRoot,
        action: 'create',
        name,
        start_ref: startRef,
      });
      created = true;
      if (repoRoot !== String(st.vcs.repoRoot || '').trim()) return created;
      d.AppStore.patchVcs({ newBranchName: '', newBranchOpen: false });
      d.showBanner(
        startRef !== 'HEAD'
          ? ('已基于 ' + startRef.slice(0, 8) + ' 创建分支：' + name)
          : ('已创建分支：' + name),
        'ok'
      );
      await vcsRefreshAll({ silent: true });
    } catch (err) {
      d.vcsShowErrorBanner(err, '创建分支失败');
    } finally {
      d.AppStore.patchVcs({ statusBusy: false });
      d.notifyVcsUpdated('branch-create-end');
    }
    return created;
  }

  async function vcsDeleteBranch(branchName) {
    const repoRoot = vcsRequireRepoRoot();
    if (!repoRoot || !branchName) return false;
    if (branchName === state.vcs.branch) {
      showBanner('不能删除当前所在分支，请先切换到其他分支。', 'warn');
      return false;
    }
    if (state.vcs.statusBusy || state.vcs.commitBusy || state.vcs.revisionBusy) return false;
    const confirmed = typeof openSettingsConfirmModal === 'function'
      ? await openSettingsConfirmModal({
          title: '删除分支',
          message: '确认删除分支「' + branchName + '」？历史提交记录将被保留，但该分支引用会被移除。',
          confirmLabel: '确认删除',
          cancelLabel: '取消',
        })
      : false;
    if (!confirmed) return false;
    resolveDeps().AppStore.patchVcs({ statusBusy: true, conflictAlert: null }, { silent: true });
    notifyVcsUpdated('branch-delete-start');
    let deleted = false;
    try {
      await bridgeRequest('/api/v1/vcs/branches', 'POST', {
        repo_root: repoRoot,
        action: 'delete',
        name: branchName,
      });
      deleted = true;
      if (repoRoot !== String(state.vcs.repoRoot || '').trim()) return deleted;
      showBanner('已删除分支：' + branchName, 'ok');
      await vcsRefreshAll({ silent: true });
    } catch (err) {
      vcsShowErrorBanner(err, '删除分支失败');
    } finally {
      resolveDeps().AppStore.patchVcs({ statusBusy: false }, { silent: true });
      notifyVcsUpdated('branch-delete-end');
    }
    return deleted;
  }

  async function vcsFetchRefCommit(ref) {
    const repoRoot = String(state.vcs.repoRoot || '').trim();
    if (!repoRoot || !ref) return null;
    try {
      const lg = await bridgeRequest('/api/v1/vcs/log', 'POST', {
        repo_root: repoRoot,
        ref: String(ref),
        limit: 1,
      });
      const commits = lg && Array.isArray(lg.commits) ? lg.commits : [];
      return commits[0] || null;
    } catch (err) {
      vcsShowErrorBanner(err, '获取分支提交详情失败');
      return null;
    }
  }

  async function vcsAcquireLock(opts) {
    const d = resolveDeps();
    const st = d.state;
    const repoRoot = vcsRequireRepoRoot();
    const boardPath = String((opts && opts.target) || st.vcs.boardPath || st.filename || '').trim();
    const owner = String((opts && opts.owner) || st.vcs.owner || '').trim() || 'human:engineer';
    if (!repoRoot || st.vcs.lockBusy) return false;
    if (!boardPath) {
      d.showBanner('请先在「连接工程」中指定板文件。', 'warn');
      return false;
    }
    const rawReason = opts && opts.reason != null ? opts.reason : st.vcs.lockReason;
    const reason = String(rawReason || '').trim();
    const ttlSec = Number((opts && opts.ttlSeconds) || st.vcs.lockTtlSeconds || 3600);
    const isRenew = Boolean(opts && opts.renew);
    d.AppStore.patchVcs({ lockBusy: true, conflictAlert: null });
    d.notifyVcsUpdated('lock-acquire-start');
    let acquired = false;
    try {
      const payload = {
        repo_root: repoRoot,
        action: 'acquire',
        target: boardPath,
        owner,
        ttl_seconds: ttlSec,
        reason,
      };
      if (st.vcs.headCommit && st.vcs.headCommit.source_sha256) {
        payload.base_sha256 = st.vcs.headCommit.source_sha256;
      }
      const resp = await d.bridgeRequest('/api/v1/vcs/locks', 'POST', payload);
      acquired = true;
      if (repoRoot !== String(st.vcs.repoRoot || '').trim()) return acquired;
      const lockPatch = {};
      if (Array.isArray(resp.locks)) lockPatch.locks = resp.locks;
      if (resp.lock && resp.lock.lock_id) {
        lockPatch.activeLockToken = resp.lock.lock_id;
      }
      if (Object.keys(lockPatch).length > 0) d.AppStore.patchVcs(lockPatch);
      d.showBanner(
        (isRenew ? '已续期板卡锁定：' : '已锁定当前板卡：') + boardPath + '（' + EDS.formatOwnerShort(owner) + ' 持有）',
        'ok'
      );
      await vcsRefreshAll({ silent: true, keepAlert: false });
    } catch (err) {
      vcsSetConflictFromErr(err, '板卡协作锁冲突');
      d.vcsShowErrorBanner(err, isRenew ? '续期锁定失败' : '锁定当前板卡失败');
    } finally {
      d.AppStore.patchVcs({ lockBusy: false });
      d.notifyVcsUpdated('lock-acquire-end');
    }
    return acquired;
  }

  async function vcsReleaseLock(opts) {
    const d = resolveDeps();
    const st = d.state;
    const repoRoot = vcsRequireRepoRoot();
    const owner = String((opts && opts.owner) || st.vcs.owner || '').trim() || 'human:engineer';
    if (!repoRoot || st.vcs.lockBusy) return false;
    const lockInfo = vcsGetActiveLockState();
    const target = (opts && opts.target) || st.vcs.boardPath || (lockInfo.lock && lockInfo.lock.target) || '';
    if (!target && !st.vcs.activeLockToken) {
      d.showBanner('当前没有需要解除的板卡锁定。', 'info');
      return false;
    }
    d.AppStore.patchVcs({ lockBusy: true, conflictAlert: null });
    d.notifyVcsUpdated('lock-release-start');
    let released = false;
    try {
      const payload = {
        repo_root: repoRoot,
        action: 'release',
        target: target || undefined,
        owner,
        lock_id: st.vcs.activeLockToken || (lockInfo.lock && lockInfo.lock.lock_id) || undefined,
        force: Boolean(opts && opts.force),
      };
      const resp = await d.bridgeRequest('/api/v1/vcs/locks', 'POST', payload);
      released = true;
      if (repoRoot !== String(st.vcs.repoRoot || '').trim()) return released;
      const relPatch = { activeLockToken: '' };
      if (Array.isArray(resp.locks)) relPatch.locks = resp.locks;
      d.AppStore.patchVcs(relPatch);
      d.showBanner('已解除当前板卡锁定。', 'ok');
      await vcsRefreshAll({ silent: true });
    } catch (err) {
      vcsSetConflictFromErr(err, '解除锁定被拒绝');
      d.vcsShowErrorBanner(err, '解除锁定失败');
    } finally {
      d.AppStore.patchVcs({ lockBusy: false });
      d.notifyVcsUpdated('lock-release-end');
    }
    return released;
  }

  async function saveRevisionCopy(data) {
    const bytes = Uint8Array.from(atob(data.content_base64), c => c.charCodeAt(0));
    const name = data.filename;
    const file = new File([bytes], name, { type: 'application/octet-stream' });
    if (hasEda() && typeof eda.sys_FileSystem?.saveFile === 'function') {
      await eda.sys_FileSystem.saveFile(file, name);
    } else {
      const link = document.createElement('a');
      link.href = URL.createObjectURL(file);
      link.download = name;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    }
  }

  async function vcsRevisionAction(action, cid, opts) {
    const d = resolveDeps();
    const st = d.state;
    const v = st.vcs;
    const root = vcsRequireRepoRoot();
    if (!root || !cid || v.commitBusy || v.revisionBusy || v.statusBusy) return;
    const overwrite = action === 'overwrite', resume = action === 'resume';
    const branch = v.branch;
    const head = (resume && v.editorPendingCommitId) || v.headCommit?.commit_id;
    const board = v.boardPath;
    const baseUrl = getValidatedBridgeBase();
    const active = () => root === st.vcs.repoRoot && board === st.vcs.boardPath &&
      head === ((resume && st.vcs.editorPendingCommitId) || st.vcs.headCommit?.commit_id) &&
      branch === st.vcs.branch &&
      baseUrl === getValidatedBridgeBase();
    const req = { action, repo_root: root, ref: cid };
    const send = () => d.bridgeRequest('/api/v1/vcs/revision', 'POST', req, { baseUrl, timeoutMs: 600000 });
    const forceSync = resume && opts?.forceEditorSync === true;
    let recorded = false;
    let pendingCommitId = '';
    d.AppStore.patchVcs({ revisionBusy: true });
    d.notifyVcsUpdated('revision-start');
    try {
      if (!isLoopbackEndpointUrl(baseUrl)) throw new Error('请连接本机引擎操作版本。');
      if (action === 'copy') {
        await saveRevisionCopy(await send());
        return;
      }
      if (v.historyOnly) throw new Error('工作文件无法认证，请先另存历史副本。');
      if (!head || !board || st.txRunning || st.analysisRun || st.activeBusyTasks) {
        throw new Error('请等待当前任务完成并刷新版本记录。');
      }
      const live = hasEda() && v.workspaceManaged && st.loadedDocumentUuid;
      const project = st.loadedBoardIdentity?.projectUuid;
      if (resume && (!live || !project || cid !== head)) throw new Error('请重新连接待同步的原 PCB。');
      const label = cid.slice(0, 8) + ' · ' + (live ? st.filename || board : board);
      if (live && !resume && st.workspaceError) throw new Error('工作区同步异常，请先重新读取板卡。');
      const destination = live ? '工作区和当前 EDA 画布' : '本地工作区';
      if (!await openSettingsConfirmModal({
        title: forceSync ? '强制覆盖当前 EDA 画布' : resume ? '继续同步已恢复的版本' : overwrite ? '覆盖当前工作区' : '恢复到此版本',
        message: forceSync
          ? '将直接用已恢复的版本 ' + label + ' 覆盖当前 EDA 画布（画布上未保存的修改将被替换），以解除待同步锁定状态。'
          : resume ? '将已恢复的版本 ' + label + ' 重新同步到编辑器，不再创建提交。' :
          '将' + destination + '恢复到 ' + label + '。按仓库策略同步配置，保留原有历史并新增恢复记录。' +
          (overwrite ? '如有未提交改动，覆盖前会自动保存快照。' : '有未提交改动时将停止。'),
        confirmLabel: forceSync ? '确认强制覆盖画布' : resume ? '继续同步' : overwrite ? '下一步' : '确认恢复',
      })) return;
      if (overwrite && !await openSettingsConfirmModal({
        title: '确认覆盖当前工作区',
        message: '确认用版本 ' + label + ' 替换' + destination + '？可通过覆盖前的自动快照找回当前内容。',
        confirmLabel: '保存快照并覆盖',
      })) return;
      if (!active()) throw new Error('目标工作区已变化，请刷新。');
      if (live) {
        if (typeof eda.sys_FileManager?.setDocumentSource !== 'function' ||
            typeof eda.sys_FileManager?.getDocumentSource !== 'function' ||
            typeof eda.pcb_Document?.save !== 'function') throw new Error('宿主不支持恢复，请另存历史副本。');
        if (!resume && !await d.ensureFreshBoardSyncedForVcs()) return;
        if (!resume && st.workspaceError) throw new Error('工作区同步异常，请先重新读取板卡。');
        req.document_uuid = live;
        req.project_uuid = project;
        WorkbenchBridge.assertBinding(req, await readEdaProjectContext());
      }
      if (!active()) throw new Error('工作区已变化，请刷新。');
      const status = await d.bridgeRequest('/api/v1/vcs/status', 'POST', {
        repo_root: root, board_path: board, board_token: st.boardToken || undefined,
      }, { baseUrl });
      if (!active() || status.head_commit?.commit_id !== head || status.branch !== branch ||
          !status.board_status || (!live && !resume && v.boardStatus?.source_sha256 !== status.board_status.source_sha256) ||
          (live && !resume && v.syncedSource && v.syncedSource !== status.board_status.source_sha256)) {
        throw new Error('分支、版本或文件已变化，请刷新。');
      }
      if (resume && (status.editor_pending !== true ||
          status.board_status.source_sha256 !== status.head_commit.source_sha256 ||
          (status.pending_fence && status.pending_fence.to_sha !== status.head_commit.source_sha256))) {
        throw new Error('待同步的版本已变化，请刷新。');
      }
      Object.assign(req, { board_path: board, board_token: st.boardToken, branch,
        expected_head: head, expected_source: status.board_status.source_sha256,
        owner: v.owner || st.defaultOwner, confirmed: true, overwrite_confirmed: overwrite || forceSync });
      if (forceSync) req.force_editor_sync = true;
      // The source captured by inspect is bound to the export. A later independent
      // read could bless unsynced edits as the expected pre-restore version.
      if (st.txRunning || st.analysisRun || st.activeBusyTasks || (live && !resume && st.boardDirty)) {
        throw new Error('画布状态已变化，请重新确认。');
      }
      d.showBanner(resume ? '正在核对编辑器内容…' : '正在恢复版本，请保持当前工程打开。', 'info');
      const result = await send();
      recorded = true;
      pendingCommitId = String((result && result.commit_id) || cid || '').trim();
      invalidateSignoff();
      if (getValidatedBridgeBase() !== baseUrl || st.vcs.repoRoot !== root || st.vcs.boardPath !== board) {
        throw new Error('工作区已切换，请返回原工程核对恢复状态。');
      }
      if (resume && (!result.editor?.transaction_id || result.commit_id !== head || !active() ||
          (status.pending_fence && status.pending_fence.transaction_id !== result.editor.transaction_id))) {
        throw new Error('待同步的版本已变化，请刷新。');
      }
      if (result.editor) {
        if (!live || result.editor.action !== 'restore' ||
            (!forceSync && result.editor.board_token !== req.board_token) ||
            result.editor.document_uuid !== live || result.editor.project_uuid !== req.project_uuid ||
            st.loadedDocumentUuid !== live || st.loadedBoardIdentity?.projectUuid !== project ||
            getValidatedBridgeBase() !== baseUrl || st.vcs.repoRoot !== root) {
          throw new Error('请重新连接原 PCB 后继续同步。');
        }
        // Force is a decision the user confirmed in this panel. A legacy bridge may
        // omit the flag, and an unsolicited response flag must never promote a retry.
        const editor = { ...result.editor, force: forceSync };
        const verifyLegacyRestore = async (workspace) => {
          if (workspace.repo_root !== root || workspace.board_path !== board || !result.commit_id ||
              getValidatedBridgeBase() !== baseUrl || st.vcs.repoRoot !== root) return false;
          const check = await d.bridgeRequest('/api/v1/vcs/status', 'POST', {
            repo_root: root, board_path: board,
          }, { baseUrl });
          return check.editor_pending === false && check.branch === branch &&
            check.head_commit?.commit_id === result.commit_id && check.board_status?.state === 'clean' &&
            check.board_status.source_sha256 === check.head_commit.source_sha256;
        };
        const checkCopper = async source => {
          const check = () => {
            if (getValidatedBridgeBase() !== baseUrl || st.vcs.repoRoot !== root ||
                st.vcs.boardPath !== board || st.vcs.branch !== branch) {
              throw new Error('工作区已切换，请返回原工程核对恢复状态。');
            }
          };
          check();
          const preview = await d.bridgeRequest('/api/v1/vcs/revision', 'POST', {
            action: 'preview_copper', repo_root: root, board_path: board, branch,
            ref: result.commit_id, expected_head: result.commit_id,
            project_uuid: project, document_uuid: live, editor_source: source,
            restore_transaction_id: editor.transaction_id,
          }, { baseUrl, timeoutMs: 60000 });
          check();
          if (preview.commit_id !== result.commit_id || preview.transaction_id !== editor.transaction_id) {
            throw new Error('恢复目标已变化，请刷新后重新核对。');
          }
          const c = preview.copper;
          if (!c) return null;
          if (!await openSettingsConfirmModal({
            title: '确认保存 EDA 重建的覆铜',
            message: '走线、元件、规则及覆铜边界与目标一致。重建涉及 ' + c.contours +
              ' 个轮廓，差异面积合计约 ' + c.difference_mm2.toPrecision(4) +
              ' mm²。保存将保留历史原件，发布前请重新预检。',
            confirmLabel: '接受重建并保存',
          })) throw new Error('已取消保存重建的覆铜。可核对画布后继续同步。');
          check();
          return c.digest;
        };
        const reply = await WorkbenchBridge.execute(editor, resume, verifyLegacyRestore, checkCopper);
        if (!reply.ok || !reply.source_verified) throw new Error(reply.error || '画布回读失败。');
        d.AppStore.patchVcs({ editorPending: false, editorPendingCommitId: '', conflictAlert: null });
      } else if (result.content_base64) {
        const synced = await inspectBoardBase64(result.filename, result.content_base64, { autoAnalyze: false });
        if (!synced?.board_token || synced.workspace_error) throw new Error('请重新加载已恢复的文件。');
      } else if (st.boardToken) {
        markCanvasDirty();
      }
      const failed = result.revalidation?.passed === false;
      d.showBanner((resume ? '已同步到当前 EDA 画布 ' : '已恢复版本 ') + cid.slice(0, 8) +
        (result.backup_id ? '，覆盖前快照 ' + result.backup_id.slice(0, 8) : '') +
        (failed ? '。复检未通过，请检查报告。' : '。'), failed ? 'warn' : 'ok');
    } catch (err) {
      if (recorded) d.AppStore.patchVcs({ editorPending: true, editorPendingCommitId: pendingCommitId });
      d.vcsShowErrorBanner(err, recorded ? '工作区已恢复，编辑器同步未完成' : '版本操作失败');
    } finally {
      d.AppStore.patchVcs({ revisionBusy: false });
      if (action !== 'copy' && root === st.vcs.repoRoot && getValidatedBridgeBase() === baseUrl) {
        await vcsRefreshAll({ silent: true });
      }
      d.notifyVcsUpdated('revision-end');
    }
  }

  async function vcsCommitSnapshot(msgArg) {
    const d = resolveDeps();
    const st = d.state;
    const msg = String(msgArg != null ? msgArg : (st.vcs.commitMsg || '')).trim();
    if (!msg) {
      d.showBanner('请输入提交说明 (Commit Message) 后再提交版本。', 'warn');
      return false;
    }
    if (st.vcs.commitBusy || st.vcs.revisionBusy || st.vcs.statusBusy) return false;
    if (st.vcs.historyOnly) {
      d.showBanner('工作文件无法认证，请先另存历史副本。', 'warn');
      return false;
    }
    if (st.vcs.editorPending) {
      d.showBanner('请先完成已恢复版本的画布同步。', 'warn');
      return false;
    }
    const originalKey = st.vcs.projectKey;
    d.AppStore.patchVcs({ commitBusy: true, conflictAlert: null });
    d.notifyVcsUpdated('commit-start');
    let committed = false;
    try {
      if (!await d.ensureFreshBoardSyncedForVcs()) return false;
      if (originalKey && originalKey !== st.vcs.projectKey) throw new Error('工程已切换，请核对板卡后再提交。');
      const syncedToken = st.boardToken;
      const repoRoot = vcsRequireRepoRoot();
      const boardPath = String(st.vcs.boardPath || st.filename || '').trim();
      const owner = String(st.vcs.owner || '').trim() || st.defaultOwner || 'human:engineer';
      if (!repoRoot) return false;
      if (!boardPath && !st.boardToken) {
        d.showBanner('请先读取当前 PCB 或在「连接工程」中指定板文件。', 'warn');
        return false;
      }
      if (!st.vcs.initialized) {
        const initPayload = { repo_root: repoRoot, default_branch: 'main' };
        if (st.boardToken) initPayload.board_token = st.boardToken;
        await d.bridgeRequest('/api/v1/vcs/init', 'POST', initPayload);
        d.AppStore.patchVcs({ initialized: true });
      }
      if (st.boardDirty || syncedToken !== st.boardToken) throw new Error('PCB 内容已变化，请重新同步并提交。');
      const lockInfo = vcsGetActiveLockState();
      const payload = {
        repo_root: repoRoot,
        board_path: boardPath || undefined,
        board_token: st.boardToken || undefined,
        expected_source: st.vcs.workspaceManaged ? st.vcs.syncedSource || undefined : undefined,
        message: msg,
        author: owner,
        owner,
      };
      if (lockInfo.status === 'mine' && lockInfo.lock && lockInfo.lock.lock_id) {
        payload.lock_token = lockInfo.lock.lock_id;
      } else if (st.vcs.activeLockToken) {
        payload.lock_token = st.vcs.activeLockToken;
      }
      if (lockInfo.status === 'mine' && st.vcs.releaseLockOnCommit) {
        payload.release_lock = true;
      }
      const resp = await d.bridgeRequest('/api/v1/vcs/commit', 'POST', payload);
      const cid = resp && resp.commit && resp.commit.commit_id ? resp.commit.commit_id.slice(0, 8) : '';
      const commitPatch = { commitMsg: '' };
      if (payload.release_lock) {
        commitPatch.activeLockToken = '';
        commitPatch.releaseLockOnCommit = false;
      }
      d.AppStore.patchVcs(commitPatch);
      committed = true;
      invalidateSignoff();
      d.showBanner('版本已提交 (Git Commit)：' + (cid || 'HEAD') + ' · ' + msg, 'ok');
      await vcsRefreshAll({ silent: true });
    } catch (err) {
      if (String(err?.error_code).toLowerCase() === 'editor_sync_pending') {
        d.AppStore.patchVcs({ editorPending: true });
        await vcsRefreshAll({ silent: true });
      } else {
        vcsSetConflictFromErr(err, '提交被协作锁或版本冲突拦截');
      }
      d.vcsShowErrorBanner(err, '提交版本失败');
    } finally {
      d.AppStore.patchVcs({ commitBusy: false });
      d.notifyVcsUpdated('commit-end');
    }
    return committed;
  }

  async function vcsCreateReleaseTag(opts) {
    const d = resolveDeps();
    const st = d.state;
    const o = opts && typeof opts === 'object' ? opts : {};
    const tagName = String(o.name != null ? o.name : (st.vcs.tagName || '')).trim();
    const tagErr = vcsValidateRefName(tagName, 'tag');
    if (tagErr) {
      d.showBanner(tagErr, 'warn');
      return false;
    }
    const repoRoot = vcsRequireRepoRoot();
    if (!repoRoot) return false;
    if (st.vcs.commitBusy || st.vcs.revisionBusy || st.vcs.statusBusy) return false;
    d.AppStore.patchVcs({ commitBusy: true, conflictAlert: null });
    d.notifyVcsUpdated('tag-start');
    let created = false;
    try {
      const targetRef = o.ref || 'HEAD';
      const payload = {
        repo_root: repoRoot,
        action: 'create',
        name: tagName,
        ref: targetRef,
        require_checks_passed: o.requireChecks != null ? Boolean(o.requireChecks) : Boolean(st.vcs.tagRequireChecks),
      };
      const gateTgt = String(o.gateTarget != null ? o.gateTarget : (st.vcs.tagGateTarget || '')).trim();
      if (payload.require_checks_passed && gateTgt) {
        payload.required_checks = [gateTgt.startsWith('ci/') ? gateTgt : ('ci/' + gateTgt)];
      }
      const useWaiver = o.useWaiver != null ? Boolean(o.useWaiver) : Boolean(st.vcs.tagUseWaiver);
      if (useWaiver) {
        payload.waiver = {
          approved_by: String(o.waiverBy != null ? o.waiverBy : (st.vcs.tagWaiverBy || st.vcs.owner || '')).trim(),
          reason: String(o.waiverReason != null ? o.waiverReason : (st.vcs.tagWaiverReason || '')).trim(),
        };
      }
      await d.bridgeRequest('/api/v1/vcs/tags', 'POST', payload);
      created = true;
      d.AppStore.patchVcs({ tagName: '', tagOpen: false });
      d.showBanner('已发布版本 (Git Tag)：' + tagName + '（指向 ' + String(targetRef).slice(0, 8) + '）。', 'ok');
      await vcsRefreshAll({ silent: true });
    } catch (err) {
      vcsSetConflictFromErr(err, '发布前物理与 DRC 检查未通过');
      d.vcsShowErrorBanner(err, '发布版本失败');
    } finally {
      d.AppStore.patchVcs({ commitBusy: false });
      d.notifyVcsUpdated('tag-end');
    }
    return created;
  }

  function vcsBuildDiffRequestBody(extra, baseRef = state.vcs.diffBaseRef || 'HEAD',
                                 headRef = state.vcs.diffHeadRef || '__WORKDIR__') {
    const repoRoot = String(state.vcs.repoRoot || '').trim();
    const boardPath = String(state.vcs.boardPath || '').trim();
    const body = Object.assign({}, extra || {});
    if (repoRoot) body.repo_root = repoRoot;
    if (state.boardToken) body.board_token = state.boardToken;
    if (baseRef === '__WORKDIR__') {
      if (boardPath) body.base_path = boardPath;
    } else {
      body.base_ref = baseRef;
    }
    if (headRef === '__WORKDIR__') {
      if (boardPath) body.head_path = boardPath;
    } else {
      body.head_ref = headRef;
    }
    return body;
  }

  function vcsDiffAnalysisOptions() {
    const tolerance = Number(state.vcs.moveToleranceMm ?? 0.05);
    const options = {
      include_physics: true,
      move_tolerance_mm: Number.isFinite(tolerance) ? tolerance : 0.05,
    };
    if (typeof buildRuleOverridesPayload === 'function') {
      options.rule_overrides = buildRuleOverridesPayload();
    }
    if (state.intentData && typeof state.intentData === 'object') {
      options.intent = state.intentData;
    }
    if (typeof applyPhysicsOperatingPoint === 'function') applyPhysicsOperatingPoint(options);
    return options;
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

  function vcsCancelDiff() {
    const d = resolveDeps();
    const v = d.state.vcs;
    const run = vcsRunningDiff;
    if (!run && !v?.diffBusy) return false;
    if (run) run.cancelled = true;
    const controller = run && run.controller;
    vcsRunningDiff = null;
    if (v) {
      d.AppStore.patchVcs({ diffBusy: false, diffStartedAt: null });
    }
    if (controller) {
      try { controller.abort(); } catch (_e) { /* ignore */ }
    }
    d.notifyVcsUpdated('diff-cancelled');
    d.showBanner('已取消设计对比。', 'info');
    return true;
  }

  async function vcsRunDiff(opts) {
    vcsSyncDiffState();
    const d = resolveDeps();
    const st = d.state;
    const v = st.vcs;
    if (!opts?.swap) {
      const refPatch = {};
      if (opts?.baseRef) refPatch.diffBaseRef = opts.baseRef;
      if (opts?.headRef) refPatch.diffHeadRef = opts.headRef;
      if (Object.keys(refPatch).length > 0) d.AppStore.patchVcs(refPatch);
    }
    const selectedBase = v.diffBaseRef || 'HEAD';
    const selectedHead = v.diffHeadRef || '__WORKDIR__';
    const reqBaseRef = opts?.baseRef || selectedBase;
    const reqHeadRef = opts?.headRef || selectedHead;
    const live = reqBaseRef === '__WORKDIR__' || reqHeadRef === '__WORKDIR__';
    const scope = vcsDiffScopeKey();
    if (vcsRunningDiff && vcsRunningDiff.controller) {
      const prev = vcsRunningDiff;
      prev.cancelled = true;
      try { prev.controller.abort(); } catch (_e) { /* ignore */ }
    }
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const startedAt = Date.now();
    const run = {
      baseRef: reqBaseRef,
      headRef: reqHeadRef,
      selection: null,
      key: null,
      controller,
      startedAt,
      cancelled: false,
    };
    const current = () => vcsRunningDiff === run && !run.cancelled && scope === vcsDiffScopeKey() &&
      selectedBase === (v.diffBaseRef || 'HEAD') && selectedHead === (v.diffHeadRef || '__WORKDIR__') &&
      (!run.key || (run.selection === vcsDiffKey() && run.key === vcsDiffKey(reqBaseRef, reqHeadRef)));
    vcsRunningDiff = run;
    d.AppStore.patchVcs({
      diffError: null,
      diffErrorKey: null,
      diffBusy: true,
      diffStartedAt: startedAt,
    });
    d.notifyVcsUpdated('diff-start');
    try {
      if (live && !await d.ensureFreshBoardSyncedForVcs()) return null;
      if (!current() || !vcsRequireRepoRoot()) return null;
      if (live && !String(v.boardPath || '').trim() && !st.boardToken) {
        d.showBanner('对比当前工作板卡需要先读取 PCB 或在「连接工程」中指定板文件。', 'warn');
        return null;
      }
      if (live && st.boardDirty) {
        d.showBanner('PCB 内容已变化，请重新同步后对比。', 'warn');
        return null;
      }
      const body = vcsBuildDiffRequestBody({
        ...vcsDiffAnalysisOptions(),
        include_geometry: true,
      }, reqBaseRef, reqHeadRef);
      run.selection = vcsDiffKey();
      run.key = vcsDiffKey(reqBaseRef, reqHeadRef);
      const reqOpts = controller ? { signal: controller.signal } : undefined;
      const data = await d.bridgeRequest('/api/v1/vcs/diff', 'POST', body, reqOpts);
      if (!current()) return null;
      vcsDiffResultKey = run.key;
      const diffPatch = {
        diffBaseRef: reqBaseRef,
        diffHeadRef: reqHeadRef,
        diffData: data,
        diffError: null,
        diffErrorKey: null,
        diffBoardBbox: vcsComputeDiffBoardBbox(data),
        diffFocusBox: null,
      };
      if (!opts?.swap) diffPatch.ecnSevFilter = 'all';
      d.AppStore.patchVcs(diffPatch);
      const sum = data.summary || {};
      const rc = sum.risk_counts || {};
      d.showBanner('设计对比完成：共 ' + (sum.total_changes || 0) + ' 项变更。', (rc.critical || 0) > 0 ? 'warn' : 'ok');
      vcsLoadReview(data);
      return data;
    } catch (err) {
      const isCancelled = Boolean(
        run.cancelled ||
        controller?.signal?.aborted ||
        (err && (err.cancelled || err.canceled || err.name === 'AbortError'))
      );
      if (!isCancelled && current()) {
        const cleanErr = vcsSanitizeError(err);
        const normErr = typeof normalizeError === 'function'
          ? normalizeError(cleanErr, '执行设计对比失败')
          : {
              title: '执行设计对比失败',
              message: '设计对比未能完成，请重试。',
              hints: [],
              detail: String((cleanErr && cleanErr.message) || cleanErr || ''),
              code: '',
              level: 'err',
            };
        if (normErr.code !== 'CANCELLED') {
          d.AppStore.patchVcs({
            diffError: normErr,
            diffErrorKey: vcsDiffKey(),
          });
        }
        d.vcsShowErrorBanner(err, '执行设计对比失败');
      }
      return null;
    } finally {
      if (vcsRunningDiff === run) {
        vcsRunningDiff = null;
        d.AppStore.patchVcs({ diffBusy: false, diffStartedAt: null });
        d.notifyVcsUpdated('diff-end');
      }
    }
  }

  function vcsGetReviewHashes(diffOverride) {
    const d = resolveDeps();
    const diff = diffOverride || d.vcsCurrentDiff();
    if (!diff) return null;
    const baseSha = String(diff.base_meta?.canonical_sha256 || '').trim().toLowerCase();
    const headSha = String(diff.head_meta?.canonical_sha256 || '').trim().toLowerCase();
    if (!baseSha || !headSha) return null;
    return { baseSha, headSha, pairKey: baseSha + ':' + headSha };
  }

  async function vcsCallReviews(action, extraParams, opts) {
    const d = resolveDeps();
    const o = opts || {};
    const repoRoot = String(d.state.vcs.repoRoot || '').trim();
    if (!repoRoot) {
      if (!o.silent) d.showBanner('请先连接工程后再保存审查记录。', 'warn');
      return null;
    }
    const hashes = vcsGetReviewHashes(o.diffOverride);
    if (!hashes && action !== 'import_bundle') return null;
    const body = Object.assign({
      repo_root: repoRoot,
      action,
    }, hashes ? {
      base_canonical_sha256: hashes.baseSha,
      head_canonical_sha256: hashes.headSha,
    } : {}, extraParams || {});
    d.AppStore.patchVcs({ reviewBusy: true });
    try {
      const resp = await d.bridgeRequest('/api/v1/vcs/reviews', 'POST', body);
      if (resp && resp.review) {
        const activeHashes = vcsGetReviewHashes();
        const respKey = String(resp.review.base_canonical_sha256 || '').toLowerCase() + ':' +
          String(resp.review.head_canonical_sha256 || '').toLowerCase();
        if (!activeHashes || activeHashes.pairKey === respKey) {
          d.AppStore.patchVcs({
            reviewData: resp.review,
            reviewPairKey: respKey,
          });
          d.notifyVcsUpdated('review-updated');
        }
      }
      return resp;
    } catch (err) {
      if (!o.silent) d.vcsShowErrorBanner(err, '同步审查记录失败');
      return null;
    } finally {
      d.AppStore.patchVcs({ reviewBusy: false });
    }
  }

  async function vcsLoadReview(diffOverride) {
    return vcsCallReviews('get', {}, { silent: true, diffOverride });
  }

  async function vcsUpsertReviewPin(pinParams) {
    const p = Object.assign({
      author: String(state.vcs.owner || 'human:engineer').trim() || 'human:engineer',
    }, pinParams || {});
    const resp = await vcsCallReviews('upsert_pin', p);
    if (resp && resp.ok) showBanner('已保存空间图钉批注。', 'ok');
    return resp;
  }

  async function vcsReplyReviewPin(pinId, body, author) {
    const resp = await vcsCallReviews('reply_pin', {
      pin_id: pinId,
      body,
      author: String(author || state.vcs.owner || 'human:engineer').trim() || 'human:engineer',
    });
    if (resp && resp.ok) showBanner('已添加批注回复。', 'ok');
    return resp;
  }

  async function vcsSetReviewPinStatus(pinId, status) {
    const resp = await vcsCallReviews('set_pin_status', { pin_id: pinId, status });
    if (resp && resp.ok) {
      showBanner(status === 'resolved' ? '图钉批注已标记为已解决。' : '图钉批注已重新打开。', 'ok');
    }
    return resp;
  }

  async function vcsDeleteReviewPin(pinId) {
    const resp = await vcsCallReviews('delete_pin', { pin_id: pinId });
    if (resp && resp.ok) {
      showBanner('已删除空间图钉批注。', 'ok');
    }
    return resp;
  }

  async function vcsSetEcnReviewStatus(ecnId, status, note, author) {
    const resp = await vcsCallReviews('set_ecn_status', {
      ecn_id: ecnId,
      status,
      note: note || '',
      author: String(author || state.vcs.owner || 'human:engineer').trim() || 'human:engineer',
    });
    return resp;
  }

  async function vcsUpdateReviewChecklist(items, author) {
    return vcsCallReviews('update_checklist', {
      items,
      author: String(author || state.vcs.owner || 'human:engineer').trim() || 'human:engineer',
    });
  }

  async function vcsDeleteReviewChecklistItem(itemId) {
    const resp = await vcsCallReviews('delete_checklist_item', { item_id: itemId });
    if (resp && resp.ok) {
      showBanner('已删除审查清单项。', 'ok');
    }
    return resp;
  }

  async function vcsRecordReviewSignoff(decision, note, author) {
    const cleanAuthor = String(author || state.vcs.owner || '').trim();
    if (!cleanAuthor) {
      showBanner('请先填写签核人姓名。', 'warn');
      return null;
    }
    const resp = await vcsCallReviews('record_signoff', {
      decision,
      note: note || '',
      author: cleanAuthor,
    });
    if (resp && resp.ok) {
      showBanner(decision === 'approve' ? '已记录「批准」签核结论。' : '已记录「退回修改」签核结论。', 'ok');
    }
    return resp;
  }

  async function vcsImportReviewBundle(bundleObj) {
    const resp = await vcsCallReviews('import_bundle', { bundle: bundleObj });
    if (resp && resp.ok) {
      const st = resp.merge_stats || {};
      const total = (st.added_pins || 0) + (st.updated_pins || 0) + (st.added_replies || 0) +
        (st.updated_ecn_statuses || 0) + (st.updated_checklist || 0) + (st.added_signoffs || 0);
      showBanner(
        total > 0
          ? ('离线审查包已合并：新增图钉 ' + (st.added_pins || 0) + '，回复 ' + (st.added_replies || 0) +
             '，ECN 状态 ' + (st.updated_ecn_statuses || 0) + '，签核 ' + (st.added_signoffs || 0) + '。')
          : '离线审查包已检查，无新增或更新条目（已自动去重）。',
        'ok'
      );
    }
    return resp;
  }

  async function vcsExportReviewBundle(opts) {
    const o = opts && typeof opts === 'object' ? opts : {};
    const baseLabel = o.baseLabel !== undefined ? String(o.baseLabel || '') : String(state.vcs.diffBaseRef || '');
    const headLabel = o.headLabel !== undefined ? String(o.headLabel || '') : String(state.vcs.diffHeadRef || '');
    const resp = await vcsCallReviews('export_bundle', {
      base_label: baseLabel,
      head_label: headLabel,
    });
    if (resp && resp.ok && resp.bundle) {
      downloadTextBlob(
        JSON.stringify(resp.bundle, null, 2) + '\n',
        'eprjphys-review-bundle.json',
        'application/json;charset=utf-8'
      );
      showBanner('已导出审查包 eprjphys-review-bundle.json。', 'ok');
    }
    return resp;
  }

  async function vcsExportVisualDiffHtml() {
    const d = resolveDeps();
    const st = d.state;
    if (st.vcs.diffExportBusy) return;
    const source = d.vcsCurrentDiff();
    if (!source || st.vcs.diffBusy) {
      d.showBanner('请先运行当前版本的对比，再导出离线报告。', 'warn');
      return;
    }
    const reqBaseRef = st.vcs.diffBaseRef || 'HEAD';
    const reqHeadRef = st.vcs.diffHeadRef || '__WORKDIR__';
    const live = reqBaseRef === '__WORKDIR__' || reqHeadRef === '__WORKDIR__';
    const run = { key: vcsDiffKey() };
    const current = () => vcsExportingDiff === run && run.key === vcsDiffKey() && d.vcsCurrentDiff() === source;
    vcsExportingDiff = run;
    d.AppStore.patchVcs({ diffExportBusy: true });
    d.notifyVcsUpdated('diff-export-start');
    try {
      if (live && !await d.ensureFreshBoardSyncedForVcs()) return;
      if (!current()) return;
      const repoRoot = vcsRequireRepoRoot();
      if (!repoRoot) return;
      if (live && !String(st.vcs.boardPath || '').trim() && !st.boardToken) {
        d.showBanner('导出对比报告需要先读取 PCB 或在「连接工程」中指定板文件。', 'warn');
        return;
      }
      const baseLbl = reqBaseRef === '__WORKDIR__' ? 'Workdir' : String(reqBaseRef || 'Base').slice(0, 8);
      const headLbl = reqHeadRef === '__WORKDIR__' ? 'Workdir' : String(reqHeadRef || 'Head').slice(0, 8);
      const safeBase = baseLbl.replace(/[^a-zA-Z0-9._-]/g, '_');
      const safeHead = headLbl.replace(/[^a-zA-Z0-9._-]/g, '_');
      const body = vcsBuildDiffRequestBody({
        ...vcsDiffAnalysisOptions(),
        base_label: baseLbl,
        head_label: headLbl,
        title: 'EprjPhys Visual PCB Diff (' + baseLbl + ' -> ' + headLbl + ')',
        return_html: true,
      });
      const resp = await d.bridgeRequest('/api/v1/vcs/visual-diff', 'POST', body);
      if (!current()) return;
      if (resp && typeof resp.html === 'string' && resp.html.length > 0) {
        const fname = 'eprjphys_visual_diff_' + safeBase + '_vs_' + safeHead + '.html';
        downloadTextBlob(resp.html, fname, 'text/html;charset=utf-8');
        d.showBanner('离线 2D 对比报告已下载：' + fname, 'ok');
      } else if (resp && resp.out_path) {
        d.showBanner('离线 2D 对比报告已导出至：' + resp.out_path, 'ok');
      } else {
        d.showBanner('对比报告生成完成，但未返回报告内容。', 'warn');
      }
    } catch (err) {
      if (current()) d.vcsShowErrorBanner(err, '导出离线 2D 对比报告失败');
    } finally {
      if (vcsExportingDiff === run) {
        vcsExportingDiff = null;
        d.AppStore.patchVcs({ diffExportBusy: false });
        d.notifyVcsUpdated('diff-export-end');
      }
    }
  }

  async function collectHostDrcForSignoff() {
    if (!hasEda() || !eda.pcb_Drc) return null;
    let raw = null;
    try {
      if (typeof eda.pcb_Drc.checkDetailed === 'function') {
        raw = await eda.pcb_Drc.checkDetailed(true, true);
      } else if (typeof eda.pcb_Drc.check === 'function') {
        raw = await eda.pcb_Drc.check();
      } else {
        return null;
      }
    } catch (_eDrc) {
      return null;
    }
    return BridgeProtocol.normalizeHostDrcResult(raw);
  }

  function selectCiTarget(target) {
    const d = resolveDeps();
    if (d.state.vcs.ciBusy || target === d.state.vcs.ciTarget) return;
    // Discard pending preflight callbacks, but keep the last successful
    // snapshot. Its target binding prevents export under another profile.
    ++ciStartSeq;
    d.AppStore.patchSignoff({ ciTarget: target });
  }

  function invalidateSignoff(opts) {
    const d = resolveDeps();
    const vcs = d.state.vcs;
    if (!vcs) return;
    const keepReport = Boolean(opts && opts.keepReport);
    const hadReport = Boolean(vcs.ciReport || vcs.ciProgress || vcs.ciBusy);
    const patch = {
      ciGeneration: (vcs.ciGeneration || 0) + 1,
      ciBusy: false,
      ciBinding: null,
      ciProgress: null,
      ciJobId: null,
    };
    if (!keepReport) {
      patch.ciReport = null;
      patch.ciEmitters = null;
      patch.ciLastJobId = null;
    }
    d.AppStore.patchSignoff(patch);
    if (hadReport && d.Bus && typeof d.Bus.emit === 'function') {
      d.Bus.emit('vcs:updated', { reason: keepReport ? 'ci-stale' : 'ci-invalidated', vcs });
    }
  }

  async function vcsCancelCiPipeline() {
    const d = resolveDeps();
    const vcs = d.state.vcs;
    const active = vcsRunningCi;
    if (!vcs || (!vcs.ciBusy && !active && !vcs.ciJobId)) return false;
    const jobId = vcs.ciJobId || (active && active.jobId) || null;
    ++ciStartSeq;
    if (active) {
      active.cancelled = true;
      if (active.pollTimer != null) {
        clearTimeout(active.pollTimer);
        active.pollTimer = null;
      }
      if (typeof active.wakePoll === 'function') {
        active.wakePoll();
        active.wakePoll = null;
      }
      if (active.controller) {
        try { active.controller.abort(); } catch (_e) { /* ignore */ }
      }
    }
    invalidateSignoff({ keepReport: true });
    d.showBanner('已取消硬件预检。', 'info');
    if (jobId) {
      try {
        await d.bridgeRequest('/api/v1/jobs/cancel', 'POST', { id: jobId, job_id: jobId }, { timeoutMs: 3000 });
      } catch (_err) {
        /* Best-effort backend cancel; local UI is already unlocked. */
      }
    }
    return true;
  }

  function captureSignoffBinding() {
    const st = resolveDeps().state;
    return {
      generation: st.vcs.ciGeneration || 0,
      commit: st.vcs.headCommit?.commit_id,
      token: st.boardToken,
      signature: st.canvasSignature,
      documentUuid: st.loadedDocumentUuid,
      projectUuid: st.loadedBoardIdentity?.projectUuid,
      boardPath: st.vcs.boardPath,
      repoRoot: st.vcs.repoRoot,
      target: st.vcs.ciTarget,
    };
  }

  function signoffBindingCurrent(binding) {
    const st = resolveDeps().state;
    if (!binding || st.boardDirty || st.txRunning) return false;
    const current = captureSignoffBinding();
    return Object.keys(current).every(key => binding[key] === current[key]);
  }

  async function confirmSignoffExport() {
    const d = resolveDeps();
    const st = d.state;
    const binding = st.vcs.ciBinding;
    const current = () => !st.vcs.ciBusy && st.vcs.ciReport && binding === st.vcs.ciBinding &&
      signoffBindingCurrent(binding);
    if (current()) {
      try {
        if (hasEda()) await verifyCanvasBeforeWrite();
        if (current()) return true;
      } catch (_err) { /* A failed host export cannot confirm freshness. */ }
    }
    d.showBanner('签核报告已失效或尚未完成，请重新同步并签核。', 'warn');
    return false;
  }

  async function vcsRunCiPipeline(opts) {
    const d = resolveDeps();
    const st = d.state;
    if (st.vcs.ciBusy) return null;
    const wasDirty = Boolean(st.boardDirty);
    const attempt = ++ciStartSeq;
    const initialTarget = st.vcs.ciTarget;
    if (!await d.ensureFreshBoardSyncedForVcs() || attempt !== ciStartSeq ||
        st.vcs.ciTarget !== initialTarget || st.vcs.ciBusy) return null;
    const verifiedSync = st.lastVerifiedCanvasExport &&
      st.lastVerifiedCanvasExport.boardToken === st.boardToken &&
      st.lastVerifiedCanvasExport.canvasSignature === st.canvasSignature &&
      st.lastVerifiedCanvasExport.canvasRevision === st.canvasRevision &&
      st.lastVerifiedCanvasExport.boardReadVersion === st.boardReadVersion
      ? { ...st.lastVerifiedCanvasExport }
      : null;
    const boardPath = String(st.vcs.boardPath || '').trim();
    if (!boardPath && !st.boardToken) {
      d.showBanner('运行预检前请先读取当前 PCB 或在「连接工程」中指定板文件。', 'warn');
      if (typeof openConnectDrawer === 'function') openConnectDrawer();
      return null;
    }
    persistVcsInputs();
    const o = opts && typeof opts === 'object' ? opts : {};
    if (o.target && st.vcs.ciTarget !== o.target) {
      d.AppStore.patchSignoff({ ciTarget: o.target });
    }
    const targetName = st.vcs.ciTarget || 'pr-fast';
    const binding = captureSignoffBinding();
    const guard = await PerformanceGuard.confirmBeforeSolve({
      taskLabel: '硬件预检（' + checkTargetLabel(targetName) + '）',
      triggerSource: o.triggerSource || 'manual',
      onResume: () => vcsRunCiPipeline(Object.assign({}, o, { triggerSource: 'manual' })),
    });
    if (!guard.allowed || attempt !== ciStartSeq || st.vcs.ciBusy || !signoffBindingCurrent(binding)) return null;
    // Keep the last completed report and its binding until a replacement is ready.
    const runId = (st.vcs.ciRunId || 0) + 1;
    d.AppStore.patchSignoff({ ciRunId: runId });
    const ciController = typeof AbortController === 'function' ? new AbortController() : null;
    const ciRun = {
      runId,
      jobId: null,
      cancelled: false,
      controller: ciController,
      pollTimer: null,
      wakePoll: null,
    };
    vcsRunningCi = ciRun;
    const ownsRun = () => st.vcs.ciRunId === runId && st.vcs.ciBusy && !ciRun.cancelled;
    const requireCurrent = () => {
      if (ciRun.cancelled) throw Object.assign(new Error('已取消硬件预检'), { name: 'AbortError', cancelled: true });
      if (!ownsRun() || !signoffBindingCurrent(binding)) throw new Error('PCB 内容已变化，请重新同步并签核。');
    };
    const checkStages = selectedCheckStages();
    const rawRequestedStages = Array.isArray(o.stages)
      ? o.stages.map((s) => String(s || '').trim()).filter(Boolean)
      : [];
    const candidateBaseJobId = !wasDirty
      ? (o.baseJobId || o.base_job_id || (
          st.vcs.ciReport &&
          (!st.vcs.ciReport.target || st.vcs.ciReport.target === targetName)
            ? st.vcs.ciLastJobId
            : null
        ))
      : null;
    const usePartialStages = rawRequestedStages.length > 0 && Boolean(candidateBaseJobId);
    const activeStages = usePartialStages ? rawRequestedStages : checkStages;
    const budgetMs = Math.max(guard.timeoutMs || 0, activeStages.includes('physics') ? 1800000 : 300000);
    const endPerfTask = PerformanceGuard.beginPerfTask(guard);
    let clockTimer = null;
    d.AppStore.patchSignoff({
      ciBusy: true,
      ciJobId: null,
      ciProgress: {
        state: 'running',
        current_stage_index: 0,
        total_stages: activeStages.length,
        current_stage: '',
        current_stage_id: '',
        completed_stages: 0,
        percent: 0,
        stages: [],
        elapsed_ms: 0,
        eta_ms: null,
        current_detail_zh: '',
        partial_stages: [],
        partial_findings: [],
        partial_metrics: {},
      },
    });

    // Repeated GETs can return the very same frame for a long physical solve.
    // Anchor elapsed/remaining to the frame, not the most recent poll.
    let lastSeq = 0;
    let anchor = Date.now();
    let elapsed = 0;
    let eta = null;
    function clockAt(now) {
      const delta = Math.max(0, now - anchor);
      return {
        elapsed_ms: elapsed + delta,
        eta_ms: eta == null ? null : Math.max(0, eta - delta),
      };
    }
    function applyProgress(frame) {
      if (!ownsRun() || !frame || typeof frame !== 'object') return;
      if (frame.progress_seq != null) {
        if (frame.progress_seq <= lastSeq) return;
        lastSeq = frame.progress_seq;
      }
      const now = Date.now();
      const local = clockAt(now);
      anchor = now;
      elapsed = Math.max(local.elapsed_ms, Number(frame.elapsed_ms) || 0);
      // A slow physical substep can outlive the local forecast. Trust a new
      // sequenced measurement then; duplicate polls must never reset the clock.
      const expired = local.eta_ms === 0 && frame.progress_seq != null;
      const cap = local.eta_ms == null || expired ? Infinity : local.eta_ms;
      eta = Number.isFinite(frame.eta_ms) ? Math.max(0, Math.min(frame.eta_ms, cap)) : null;
      d.AppStore.patchSignoff({ ciProgress: Object.assign({}, frame, clockAt(now)) });
      d.notifyVcsUpdated('ci-progress');
    }
    try {
      d.notifyVcsUpdated('ci-start');
      clockTimer = setInterval(() => {
        const frame = st.vcs.ciProgress;
        if (!ownsRun() || !frame || frame.state === 'done') return;
        const nextProgress = Object.assign({}, frame, clockAt(Date.now()));
        d.AppStore.patchSignoff({ ciProgress: nextProgress });
        if (d.Bus && typeof d.Bus.emit === 'function') d.Bus.emit('vcs:ci-tick', nextProgress);
      }, 1000);
      const repoRoot = String(st.vcs.repoRoot || '').trim();
      const body = PerformanceGuard.applyPayload({
        target: targetName,
        include_emitters: true,
        async_job: true,
      }, guard);
      if (typeof buildRuleOverridesPayload === 'function') {
        body.rule_overrides = buildRuleOverridesPayload();
      }
      if (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && typeof ManifestRulesEditor.getLayoutLimitsPayload === 'function') {
        const ll = ManifestRulesEditor.getLayoutLimitsPayload();
        if (ll && Object.keys(ll).length > 0) body.layout_limits = ll;
      }
      if (st.intentData && typeof st.intentData === 'object') {
        body.intent = st.intentData;
      }
      if (usePartialStages) {
        body.stages = rawRequestedStages;
        body.base_job_id = candidateBaseJobId;
      }
      if (activeStages.includes('physics') && typeof applyPhysicsOperatingPoint === 'function') {
        applyPhysicsOperatingPoint(body);
      }
      if (boardPath) body.board_path = boardPath;
      if (st.boardToken) body.board_token = st.boardToken;
      if (repoRoot) body.repo_root = repoRoot;
      if (activeStages.some(id => id === 'semantic_diff' || id === 'physics') && st.vcs.diffBaseRef && st.vcs.diffBaseRef !== '__WORKDIR__') {
        body.base_ref = st.vcs.diffBaseRef;
      }
      if (st.vcs.headCommit && st.vcs.headCommit.commit_id) {
        body.commit_id = st.vcs.headCommit.commit_id;
      }
      requireCurrent();
      const preDrcRevision = st.canvasRevision;
      const hostDrc = activeStages.includes('native_drc') ? await collectHostDrcForSignoff() : null;
      const canReuseVerified = Boolean(
        verifiedSync &&
        st.canvasRevision === preDrcRevision &&
        st.canvasRevision === verifiedSync.canvasRevision
      );
      if (hasEda()) await verifyCanvasBeforeWrite(canReuseVerified ? { verifiedSync } : undefined);
      if (hostDrc) {
        body.host_drc = hostDrc;
      }
      requireCurrent();
      const initPromise = d.bridgeRequest(
        '/api/v1/ci/run',
        'POST',
        body,
        PerformanceGuard.mergeRequestOptions({ timeoutMs: budgetMs }, guard)
      );
      let cancelJobSent = false;
      const cancelReturnedJob = (resp) => {
        if (!ciRun.cancelled || cancelJobSent || !resp || !resp.job_id) return;
        cancelJobSent = true;
        d.bridgeRequest('/api/v1/jobs/cancel', 'POST', { id: resp.job_id, job_id: resp.job_id }, { timeoutMs: 3000 }).catch(() => {});
      };
      initPromise.then(cancelReturnedJob, () => {});
      const initResp = await (ciController
        ? new Promise((resolve, reject) => {
            const abortErr = () => Object.assign(new Error('已取消硬件预检'), { name: 'AbortError', cancelled: true });
            if (ciRun.cancelled || ciController.signal.aborted) {
              reject(abortErr());
              return;
            }
            const onAbort = () => reject(abortErr());
            ciController.signal.addEventListener('abort', onAbort, { once: true });
            initPromise.then(
              (resp) => {
                ciController.signal.removeEventListener('abort', onAbort);
                resolve(resp);
              },
              (err) => {
                ciController.signal.removeEventListener('abort', onAbort);
                reject(err);
              },
            );
          })
        : initPromise);
      if (ciRun.cancelled) {
        cancelReturnedJob(initResp);
        return null;
      }
      requireCurrent();
      let finalResp = initResp;
      if (initResp && initResp.job_id && initResp.status === 'running' && !initResp.report) {
        ciRun.jobId = initResp.job_id;
        d.AppStore.patchSignoff({ ciJobId: initResp.job_id });
        applyProgress(initResp.progress);
        const pollDeadline = Date.now() + budgetMs;
        let retryDelay = 350;
        while (Date.now() < pollDeadline) {
          await new Promise((resolve) => {
            ciRun.wakePoll = resolve;
            ciRun.pollTimer = setTimeout(() => {
              ciRun.pollTimer = null;
              ciRun.wakePoll = null;
              resolve();
            }, retryDelay);
          });
          if (ciRun.cancelled) return null;
          requireCurrent();
          let pollResp;
          try {
            const pollOpts = ciController ? { timeoutMs: 60000, signal: ciController.signal } : { timeoutMs: 60000 };
            pollResp = await d.bridgeRequest(
              '/api/v1/ci/progress?job_id=' + encodeURIComponent(initResp.job_id),
              'GET', null, pollOpts
            );
            retryDelay = 350;
          } catch (err) {
            if (ciRun.cancelled || (err && (err.cancelled || err.name === 'AbortError'))) return null;
            requireCurrent();
            // A slow progress read must never resubmit the underlying job.
            if (!(err.timedOut || err.name === 'TimeoutError' || err.code === 'TIMEOUT' ||
                  [408, 429, 502, 503, 504].includes(err.httpStatus))) throw err;
            retryDelay = Math.min(5000, retryDelay * 2);
            continue;
          }
          if (ciRun.cancelled) return null;
          requireCurrent();
          if (pollResp && pollResp.status === 'cancelled') {
            ciRun.cancelled = true;
            invalidateSignoff({ keepReport: true });
            d.showBanner('已取消硬件预检。', 'info');
            return null;
          }
          if (pollResp) applyProgress(pollResp.progress);
          if (!pollResp || (pollResp.status === 'running' && !pollResp.report)) {
            continue;
          }
          if (pollResp.status === 'cancelled') {
            d.showBanner('已取消本次硬件预检。', 'warn');
            return null;
          }
          if (pollResp.status === 'error') {
            throw new Error(pollResp.error || '多阶段硬件预检执行失败');
          }
          finalResp = pollResp;
          break;
        }
        if (!finalResp || (finalResp.status === 'running' && !finalResp.report)) {
          throw Object.assign(new Error('签核进度轮询超时，请稍后重试。'), { name: 'TimeoutError' });
        }
      }
      requireCurrent();
      if (finalResp && finalResp.status === 'cancelled') {
        d.showBanner('已取消本次硬件预检。', 'warn');
        return null;
      }
      if (!finalResp?.report) throw new Error(finalResp?.error || '签核未返回完整报告，请重新运行。');
      // The report belongs to this snapshot. confirmSignoffExport independently
      // rechecks the live host before any export, even if the editor misses edits.
      const reportObj = finalResp.report;
      if (finalResp && finalResp.provenance && reportObj && !reportObj.provenance) {
        reportObj.provenance = finalResp.provenance;
      }
      d.AppStore.patchSignoff({
        ciBinding: binding,
        ciReport: reportObj,
        ciLastJobId: (finalResp && finalResp.job_id) || (initResp && initResp.job_id) || null,
        ciEmitters: (finalResp && finalResp.emitters) || null,
      });
      const lvl = (reportObj && reportObj.signoff && reportObj.signoff.level)
        || String((reportObj && reportObj.status) || 'unknown').toLowerCase();
      const perfTag = (guard.performanceMode || (finalResp && finalResp.performance_mode)) ? '（性能模式 · 全量求解）' : '';
      d.showBanner('签核流水线 [' + checkTargetLabel(body.target) + '] 已完成' + perfTag + '。', (lvl === 'fail' || lvl === 'error') ? 'err' : (lvl === 'warn' ? 'warn' : 'ok'));
      if (repoRoot && st.vcs.initialized) {
        // Refresh ledger metadata independently of the completed job.
        void vcsRefreshAll({ silent: true, keepAlert: true }).catch(() => {});
      }
      return finalResp;
    } catch (err) {
      const isCancelled = Boolean(
        ciRun.cancelled ||
        (err && (err.cancelled || err.name === 'AbortError'))
      );
      if (!isCancelled && st.vcs.ciRunId === runId) d.vcsShowErrorBanner(err, '运行多阶段硬件预检失败');
      return null;
    } finally {
      if (clockTimer !== null) clearInterval(clockTimer);
      if (ciRun.pollTimer != null) {
        clearTimeout(ciRun.pollTimer);
        ciRun.pollTimer = null;
      }
      if (vcsRunningCi === ciRun) vcsRunningCi = null;
      const current = ownsRun();
      if (current) {
        d.AppStore.patchSignoff({
          ciBusy: false,
          ciJobId: null,
          ciProgress: null,
        });
      }
      try { endPerfTask(); } finally {
        if (current) d.notifyVcsUpdated('ci-end');
      }
    }
  }

  async function vcsGenerateCiTemplates() {
    const d = resolveDeps();
    const st = d.state;
    d.AppStore.patchSignoff({ ciTplBusy: true });
    d.notifyVcsUpdated('ci-tpl-start');
    try {
      const project = ManifestRulesEditor.getProject();
      const resp = await d.bridgeRequest('/api/v1/ci/templates', 'POST', {
        board_path: project.board,
        project_name: project.name,
        provider: 'all',
        target: st.vcs.ciTarget || 'pr-fast',
      });
      const ciTemplates = {
        manifest_yaml: resp.manifest_yaml || '',
        workflows: resp.workflows || {},
      };
      d.AppStore.patchSignoff({ ciTemplates, ciTplOpen: true });
      d.showBanner('已生成 eprjphys.yaml 与流水线配置模板。', 'ok');
      return ciTemplates;
    } catch (err) {
      d.vcsShowErrorBanner(err, '生成流水线模板失败');
      return null;
    } finally {
      d.AppStore.patchSignoff({ ciTplBusy: false });
      d.notifyVcsUpdated('ci-tpl-end');
    }
  }

  return {
    resolveDeps,
    resetDeps,
    vcsDiffScopeKey,
    normalizeBranchRef,
    resolveRefToCommit,
    formatRefFilenameSegment,
    vcsDiffKey,
    vcsCurrentDiff: vcsCurrentDiffImpl,
    vcsCurrentDiffError,
    vcsSyncDiffState,
    vcsBoardDiffChanged,
    clearAutoWorkspaceBinding,
    applyAutoWorkspaceFromInspect,
    restoreAutoWorkspace,
    ensureFreshBoardSyncedForVcs: ensureFreshBoardSyncedForVcsImpl,
    initVcsStateFromStorage,
    persistVcsInputs,
    downloadTextBlob,
    vcsFormatShortTime,
    vcsNormalizeBase,
    vcsGetActiveLocks,
    vcsGetActiveLockState,
    vcsValidateRefName,
    vcsSanitizeError,
    vcsShowErrorBanner: vcsShowErrorBannerImpl,
    notifyVcsUpdated: notifyVcsUpdatedImpl,
    vcsInitRepo,
    vcsRefreshAll,
    vcsSwitchBranch,
    vcsCreateBranch,
    vcsDeleteBranch,
    vcsFetchRefCommit,
    vcsAcquireLock,
    vcsReleaseLock,
    vcsRevisionAction,
    vcsCommitSnapshot,
    vcsCreateReleaseTag,
    vcsCancelDiff,
    vcsRunDiff,
    vcsUpsertReviewPin,
    vcsReplyReviewPin,
    vcsSetReviewPinStatus,
    vcsDeleteReviewPin,
    vcsSetEcnReviewStatus,
    vcsUpdateReviewChecklist,
    vcsDeleteReviewChecklistItem,
    vcsRecordReviewSignoff,
    vcsExportReviewBundle,
    vcsImportReviewBundle,
    vcsExportVisualDiffHtml,
    collectHostDrcForSignoff,
    selectCiTarget,
    invalidateSignoff,
    vcsCancelCiPipeline,
    captureSignoffBinding,
    confirmSignoffExport,
    vcsRunCiPipeline,
    vcsGenerateCiTemplates,
  };
  })();

  var {
    vcsDiffScopeKey,
    normalizeBranchRef,
    resolveRefToCommit,
    formatRefFilenameSegment,
    vcsDiffKey,
    vcsCurrentDiff,
    vcsCurrentDiffError,
    vcsSyncDiffState,
    vcsBoardDiffChanged,
    clearAutoWorkspaceBinding,
    applyAutoWorkspaceFromInspect,
    restoreAutoWorkspace,
    ensureFreshBoardSyncedForVcs,
    initVcsStateFromStorage,
    persistVcsInputs,
    downloadTextBlob,
    vcsFormatShortTime,
    vcsNormalizeBase,
    vcsGetActiveLocks,
    vcsGetActiveLockState,
    vcsValidateRefName,
    vcsSanitizeError,
    vcsShowErrorBanner,
    notifyVcsUpdated,
    vcsInitRepo,
    vcsRefreshAll,
    vcsSwitchBranch,
    vcsCreateBranch,
    vcsDeleteBranch,
    vcsFetchRefCommit,
    vcsAcquireLock,
    vcsReleaseLock,
    vcsRevisionAction,
    vcsCommitSnapshot,
    vcsCreateReleaseTag,
    vcsCancelDiff,
    vcsRunDiff,
    vcsUpsertReviewPin,
    vcsReplyReviewPin,
    vcsSetReviewPinStatus,
    vcsDeleteReviewPin,
    vcsSetEcnReviewStatus,
    vcsUpdateReviewChecklist,
    vcsDeleteReviewChecklistItem,
    vcsRecordReviewSignoff,
    vcsExportReviewBundle,
    vcsImportReviewBundle,
    vcsExportVisualDiffHtml,
    collectHostDrcForSignoff,
    selectCiTarget,
    invalidateSignoff,
    vcsCancelCiPipeline,
    captureSignoffBinding,
    confirmSignoffExport,
    vcsRunCiPipeline,
    vcsGenerateCiTemplates,
  } = VcsClient;
