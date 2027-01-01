  // ===== Versions Workspace (ws_versions.js — owned by @versions) =====
  // GitKraken-like simplified lane commit graph, branches/tags sidebar, human lock card,
  // Inspector with VerdictBadge + MetricAtoms + deep-link compare, and state-machine PrimaryAction.
  const WsVersions = (() => {
    const ROW_H = 62;
    const LANE_W = 18;
    const PAD_X = 16;

    let composerMode = null; // null | 'commit' | 'tag' | 'branch'
    let tagTargetRef = 'HEAD';
    let branchTargetRef = 'HEAD';
    let compareTargetRef = '';
    let forceUnlockPending = false;
    let busBound = false;
    let lockDetailsExpanded = null; // null = auto (compact when unlocked, expanded when locked/conflict)
    let commitComposerCollapsed = false;
    let sidebarCollapsed = false;

    const LOCK_SVG = '<svg viewBox="0 0 16 16" aria-hidden="true">' +
      '<rect x="3" y="7" width="10" height="7" rx="1.5"/>' +
      '<path d="M5 7V5a3 3 0 0 1 6 0v2"/>' +
      '</svg>';
    const UNLOCK_SVG = '<svg viewBox="0 0 16 16" aria-hidden="true">' +
      '<rect x="3" y="7" width="10" height="7" rx="1.5"/>' +
      '<path d="M5 7V5a3 3 0 0 1 5.6-1.4"/>' +
      '</svg>';

    function shortSha(id) {
      return id ? String(id).slice(0, 8) : '';
    }

    function commitTitle(commit) {
      // Legacy encrypted histories did not retain restore metadata.
      const msg = commit.message || '';
      const restore = /^Revert ([0-9a-f]{16}) to ([0-9a-f]{16}): restore$/.exec(msg);
      if (restore && commit.parent_ids?.[0] === restore[1]) {
        return '恢复到版本 ' + shortSha(restore[2]);
      }
      return msg || '（无提交说明）';
    }

    function formatWorkdirRevLabel(ctx, isDirty) {
      /** @type {Partial<typeof state.vcs>} */
      const v = /** @type {any} */ (state.vcs || {});
      const br = (v.branch && String(v.branch).trim())
        || (ctx && ctx.revision && ctx.revision.branch && String(ctx.revision.branch).trim())
        || 'HEAD';
      const headCid = (v.headCommit && v.headCommit.commit_id)
        || (ctx && ctx.revision && ctx.revision.sha)
        || '';
      const shaPart = headCid ? (' @' + String(headCid).slice(0, 7)) : '';
      return br + shaPart + (isDirty ? '*' : '');
    }

    function getLatestLedgerForCommit(commitId) {
      const ledger = Array.isArray(state.vcs.ledger) ? state.vcs.ledger : [];
      if (!commitId) return null;
      let match = null;
      for (let i = 0; i < ledger.length; i += 1) {
        const row = ledger[i];
        if (row && String(row.commit_id || '') === String(commitId)) {
          match = row;
        }
      }
      return match;
    }

    function getTagsByCommit() {
      const map = Object.create(null);
      const tags = Array.isArray(state.vcs.tags) ? state.vcs.tags : [];
      for (let i = 0; i < tags.length; i += 1) {
        const t = tags[i];
        if (!t || !t.commit_id) continue;
        const cid = String(t.commit_id);
        if (!map[cid]) map[cid] = [];
        map[cid].push(t);
      }
      return map;
    }

    function getBranchesByCommit() {
      const map = Object.create(null);
      const branches = Array.isArray(state.vcs.branches) ? state.vcs.branches : [];
      for (let i = 0; i < branches.length; i += 1) {
        const b = branches[i];
        if (!b || !b.commit_id) continue;
        const cid = String(b.commit_id);
        if (!map[cid]) map[cid] = [];
        map[cid].push(b);
      }
      return map;
    }

    function inferCommitVerdict(commit) {
      if (!commit) return null;
      const cid = String(commit.commit_id || '');
      const ciRep = state.vcs.ciReport;
      if (ciRep && ciRep.signoff && ciRep.signoff.level) {
        const repCid = String(ciRep.commit_id || '');
        if (repCid && repCid === cid) {
          return {
            level: String(ciRep.signoff.level).toLowerCase(),
            target: ciRep.target || '',
            source: 'ciReport',
            signoff: ciRep.signoff,
          };
        }
      }

      const ledgerRow = getLatestLedgerForCommit(cid);
      if (ledgerRow) {
        const sl = (ledgerRow.signoff && ledgerRow.signoff.level) || ledgerRow.signoff_level;
        if (sl) {
          return {
            level: String(sl).toLowerCase(),
            target: ledgerRow.target || '',
            source: 'ledger',
            ledgerRow,
          };
        }
        const st = String(ledgerRow.status || '').toLowerCase();
        if (st === 'full' || st === 'pass' || st === 'warn' || st === 'fail' || st === 'error' || st === 'waived' || st === 'conditional') {
          return {
            level: st,
            target: ledgerRow.target || '',
            source: 'ledger',
            ledgerRow,
          };
        }
      }

      const checks = commit.checks && typeof commit.checks === 'object' ? Object.entries(commit.checks) : [];
      if (checks.length > 0) {
        let worst = 'pass';
        let targetName = '';
        for (let i = 0; i < checks.length; i += 1) {
          const [ckName, ckObj] = checks[i];
          if (!targetName) targetName = String(ckName || '').replace(/^ci\//, '');
          const st = String((ckObj && ckObj.status) || '').toLowerCase();
          if (st === 'error') worst = 'error';
          else if (st === 'fail' && worst !== 'error') worst = 'fail';
          else if (st === 'warn' && worst === 'pass') worst = 'warn';
        }
        return { level: worst, target: targetName, source: 'checks' };
      }
      return null;
    }

    function isPassingVerdict(verdict) {
      if (!verdict || !verdict.level) return false;
      const lvl = verdict.level;
      return lvl === 'full' || lvl === 'pass' || lvl === 'conditional' || lvl === 'waived' || lvl === 'warn';
    }

    function assignBranchLanes(commits, branches, curBranch) {
      const map = new Map();
      const names = [];
      for (let i = 0; i < branches.length; i += 1) {
        const nm = branches[i] && branches[i].name;
        if (nm && !names.includes(nm)) names.push(nm);
      }
      for (let i = 0; i < commits.length; i += 1) {
        const nm = commits[i] && commits[i].branch;
        if (nm && !names.includes(nm)) names.push(nm);
      }
      if (curBranch && !names.includes(curBranch)) names.push(curBranch);

      // Trunk gets lane 0 (prefer main / master, else oldest commit branch)
      let trunk = names.find((n) => n === 'main' || n === 'master') || null;
      if (!trunk && commits.length > 0) {
        trunk = commits[commits.length - 1].branch || names[0] || 'main';
      }
      if (!trunk) trunk = curBranch || 'main';
      map.set(trunk, 0);

      let nextLane = 1;
      for (let i = 0; i < names.length; i += 1) {
        const nm = names[i];
        if (!map.has(nm)) {
          map.set(nm, nextLane % 4);
          nextLane += 1;
        }
      }
      return { map, laneCount: Math.max(2, Math.min(4, nextLane)) };
    }

    function buildGraphModel(ctx) {
      /** @type {Partial<typeof state.vcs>} */
      const v = /** @type {any} */ (state.vcs || {});
      const commits = Array.isArray(v.commits) ? v.commits : [];
      const branches = Array.isArray(v.branches) ? v.branches : [];
      const headCid = v.headCommit && v.headCommit.commit_id ? String(v.headCommit.commit_id) : '';
      const { map: branchLaneMap, laneCount } = assignBranchLanes(commits, branches, v.branch);

      const rows = [];
      const commitIdxById = Object.create(null);

      // Working copy node at top (dirty or clean relative to HEAD — matches Inspector & AppStore ctx)
      const wtState = (v.boardStatus && v.boardStatus.state) || (v.initialized ? 'clean' : 'uninitialized');
      const isDirty = Boolean(ctx && ctx.revision && ctx.revision.dirty);
      if (v.initialized) {
        const headCommitObj = commits.find((c) => String(c.commit_id) === headCid) || commits[0] || null;
        const activeBranch = (v.branch && String(v.branch).trim())
          || (ctx && ctx.revision && ctx.revision.branch && String(ctx.revision.branch).trim())
          || '';
        const headLane = activeBranch && branchLaneMap.has(activeBranch)
          ? branchLaneMap.get(activeBranch)
          : (headCommitObj && branchLaneMap.has(headCommitObj.branch) ? branchLaneMap.get(headCommitObj.branch) : 0);
        rows.push({
          kind: 'workdir',
          id: '__WORKDIR__',
          lane: headLane,
          isDirty,
          wtState,
          headCid,
        });
      }

      for (let i = 0; i < commits.length; i += 1) {
        const c = commits[i];
        const cid = String(c.commit_id || '');
        const lane = branchLaneMap.has(c.branch) ? branchLaneMap.get(c.branch) : 0;
        commitIdxById[cid] = rows.length;
        rows.push({
          kind: 'commit',
          id: cid,
          commit: c,
          lane,
          isHead: Boolean(headCid && cid === headCid),
        });
      }

      return { rows, commitIdxById, branchLaneMap, laneCount, headCid };
    }

    function renderGraphSvg(model) {
      const rows = model.rows;
      const totalH = Math.max(ROW_H, rows.length * ROW_H);
      const svgW = PAD_X * 2 + Math.max(1, model.laneCount - 1) * LANE_W;
      const laneX = (lane) => PAD_X + lane * LANE_W;
      const rowY = (idx) => idx * ROW_H + ROW_H / 2;

      const edgeParts = [];
      const nodeParts = [];

      for (let i = 0; i < rows.length; i += 1) {
        const r = rows[i];
        const x1 = laneX(r.lane);
        const y1 = rowY(i);

        if (r.kind === 'workdir') {
          const headIdx = r.headCid && model.commitIdxById[r.headCid] != null ? model.commitIdxById[r.headCid] : -1;
          if (headIdx >= 0) {
            const x2 = laneX(rows[headIdx].lane);
            const y2 = rowY(headIdx);
            const dirtyCls = r.isDirty ? ' is-dirty' : '';
            if (x1 === x2) {
              edgeParts.push('<line class="wsv-edge edge-workdir' + dirtyCls + '" x1="' + x1 + '" y1="' + y1 + '" x2="' + x2 + '" y2="' + y2 + '"/>');
            } else {
              const midY = (y1 + y2) / 2;
              edgeParts.push('<path class="wsv-edge edge-workdir' + dirtyCls + '" d="M' + x1 + ' ' + y1 + ' C' + x1 + ' ' + midY + ' ' + x2 + ' ' + midY + ' ' + x2 + ' ' + y2 + '"/>');
            }
          }
          nodeParts.push('<circle class="wsv-node-workdir' + (r.isDirty ? ' is-dirty' : '') + '" cx="' + x1 + '" cy="' + y1 + '" r="6"/>');
          continue;
        }

        const parents = Array.isArray(r.commit.parent_ids) ? r.commit.parent_ids : [];
        for (let p = 0; p < parents.length; p += 1) {
          const pid = String(parents[p]);
          const pIdx = model.commitIdxById[pid];
          if (pIdx == null) continue;
          const pr = rows[pIdx];
          const x2 = laneX(pr.lane);
          const y2 = rowY(pIdx);
          const edgeLane = r.lane !== pr.lane ? r.lane : pr.lane;
          if (x1 === x2) {
            edgeParts.push('<line class="wsv-edge lane-' + edgeLane + '" x1="' + x1 + '" y1="' + y1 + '" x2="' + x2 + '" y2="' + y2 + '"/>');
          } else {
            const midY = (y1 + y2) / 2;
            edgeParts.push('<path class="wsv-edge lane-' + edgeLane + '" d="M' + x1 + ' ' + y1 + ' C' + x1 + ' ' + midY + ' ' + x2 + ' ' + midY + ' ' + x2 + ' ' + y2 + '"/>');
          }
        }

        if (r.isHead) {
          nodeParts.push('<circle class="wsv-node-head-ring" cx="' + x1 + '" cy="' + y1 + '" r="9.5"/>');
        }
        nodeParts.push('<circle class="wsv-node lane-' + r.lane + '" cx="' + x1 + '" cy="' + y1 + '" r="' + (r.isHead ? '5.5' : '5') + '"/>');
      }

      return '<svg class="wsv-graph-svg" width="' + svgW + '" height="' + totalH + '" viewBox="0 0 ' + svgW + ' ' + totalH + '" aria-hidden="true">' +
        edgeParts.join('') +
        nodeParts.join('') +
      '</svg>';
    }

    function isBranchProtected(branchName) {
      const patterns = (state.vcs && Array.isArray(state.vcs.protectedBranches)) ? state.vcs.protectedBranches : [];
      if (!branchName || patterns.length === 0) return false;
      for (let i = 0; i < patterns.length; i += 1) {
        const pat = String(patterns[i] || '').trim();
        if (!pat) continue;
        const reStr = '^' + pat.replace(/[.+^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '.*').replace(/\?/g, '.') + '$';
        try {
          if (new RegExp(reStr).test(branchName)) return true;
        } catch (_e) { /* ignore */ }
      }
      return false;
    }

    function getTagGateTargetOptions() {
      const seen = new Set();
      const out = [{ value: '', label: '默认检查范围' }];
      const mfTargets = state.vcs && state.vcs.manifestTargets;
      if (mfTargets && typeof mfTargets === 'object') {
        for (const k of Object.keys(mfTargets)) {
          if (!seen.has(k)) {
            seen.add(k);
            out.push({ value: k, label: checkTargetLabel(k) });
          }
        }
      }
      for (const [k, lbl] of Object.entries(CHECK_TARGET_LABELS)) {
        if (!seen.has(k)) {
          seen.add(k);
          out.push({ value: k, label: lbl });
        }
      }
      return out;
    }

    function renderLockCardHtml(ctx, sel) {
      const lock = ctx.lock || { status: 'unlocked', owner: '', id: '', reason: '', remainingSec: 0 };
      const isSelected = sel && sel.ws === 'versions' && sel.kind === 'lock';
      const ownerShort = EDS.formatOwnerShort(lock.owner);
      const remTxt = lock.remainingSec > 0 ? ('剩余 ' + EDS.formatDuration(lock.remainingSec)) : '';
      const hoverId = lock.id ? ('锁编号: ' + lock.id) : '';
      /** @type {Partial<typeof state.vcs>} */
      const v = /** @type {any} */ (state.vcs || {});

      let cls = 'state-unlocked';
      let icon = UNLOCK_SVG;
      let primary = '当前板卡未锁定（多人协作可选）';
      let sub = '单人改板可直接在上方提交版本 (Commit)；多人协作时可锁定当前板卡以防并发修改。';
      let actionsHtml = '';

      if (lock.status !== 'conflict') forceUnlockPending = false;
      const lockExpanded = lockDetailsExpanded !== null ? Boolean(lockDetailsExpanded) : (lock.status !== 'unlocked');
      const ttlCur = Number(v.lockTtlSeconds || 3600);
      const ttlOpts = [
        [1800, '30 分钟'],
        [3600, '1 小时'],
        [14400, '4 小时'],
        [28800, '8 小时'],
        [86400, '24 小时'],
      ].map(([sec, lbl]) =>
        '<option value="' + sec + '"' + (ttlCur === sec ? ' selected' : '') + '>' + lbl + '</option>'
      ).join('');
      if (lock.status === 'unlocked') {
        actionsHtml =
          '<span class="wsv-lock-extra">' +
            '<input type="text" id="wsvLockReasonInput" class="wsv-lock-reason-input" value="' + escapeHtml(v.lockReason || '') + '" placeholder="锁定原因（可选）" aria-label="锁定原因" />' +
            '<label class="check-wrap" style="margin-right:var(--sp-1);">' +
              '<span>锁定时长</span>' +
              '<select id="wsvLockTtlSelect" class="jlc-rules-unit-select" aria-label="锁定时长">' + ttlOpts + '</select>' +
            '</label>' +
          '</span>' +
          '<button type="button" class="btn btn-xs" id="btnWsvAcquireLock"' + (v.lockBusy ? ' disabled' : '') + '>' +
          (v.lockBusy ? '锁定中…' : '锁定当前板卡') + '</button>';
      } else if (lock.status === 'mine') {
        cls = 'state-mine';
        icon = LOCK_SVG;
        primary = '已锁定当前板卡 · ' + ownerShort + (remTxt ? (' · ' + remTxt) : '');
        sub = lock.reason ? ('锁定说明：' + lock.reason) : '当前由你独占锁定，可直接提交版本或完成后解除锁定。';
        const mineReasonVal = v.lockReason !== '' && v.lockReason != null ? v.lockReason : (lock.reason || '');
        actionsHtml =
          '<span class="wsv-lock-extra">' +
            '<input type="text" id="wsvLockReasonInput" class="wsv-lock-reason-input" value="' + escapeHtml(mineReasonVal) + '" placeholder="锁定原因（可选）" aria-label="锁定原因" />' +
            '<label class="check-wrap" style="margin-right:var(--sp-1);">' +
              '<span>锁定时长</span>' +
              '<select id="wsvLockTtlSelect" class="jlc-rules-unit-select" aria-label="锁定时长">' + ttlOpts + '</select>' +
            '</label>' +
          '</span>' +
          '<button type="button" class="btn btn-xs" id="btnWsvRenewLock"' + (v.lockBusy ? ' disabled' : '') + ' title="按当前原因与时长续期协作锁">' +
          (v.lockBusy ? '续期中…' : '续期') + '</button>' +
          '<button type="button" class="btn btn-xs" id="btnWsvReleaseLock"' + (v.lockBusy ? ' disabled' : '') + '>' +
          (v.lockBusy ? '解锁中…' : '解除锁定') + '</button>';
      } else if (lock.status === 'conflict') {
        cls = 'state-conflict';
        icon = LOCK_SVG;
        primary = '板卡已被他人锁定 · ' + ownerShort + (remTxt ? (' · ' + remTxt) : '');
        sub = lock.reason ? ('对方说明：' + lock.reason) : '该板卡正由其他协作者锁定，请协商解除锁定后再提交。';
        actionsHtml = forceUnlockPending
          ? '<button type="button" class="btn btn-xs btn-amber" id="btnWsvConfirmForceUnlock"' + (v.lockBusy ? ' disabled' : '') + '>确认强制解锁</button>' +
            '<button type="button" class="btn btn-xs btn-ghost" id="btnWsvCancelForceUnlock">取消</button>'
          : '<button type="button" class="btn btn-xs" id="btnWsvForceUnlock"' + (v.lockBusy ? ' disabled' : '') + '>强制解除锁定</button>';
      }

      actionsHtml += '<button type="button" class="btn btn-xs btn-ghost" id="btnWsvToggleLockDetails" aria-expanded="' + String(lockExpanded) + '" title="' + (lockExpanded ? '收起协作锁详情' : '展开协作锁详情与时长设置') + '">' + (lockExpanded ? '收起 ▴' : '展开 ▾') + '</button>';

      const titleAttr = hoverId ? (' title="' + escapeHtml(hoverId + (lock.reason ? (' · ' + lock.reason) : '')) + '"') : '';
      return '<div class="wsv-lock-card ' + cls + (!lockExpanded ? ' is-compact' : '') + (isSelected ? ' selected' : '') + '" id="wsvLockCard" tabindex="0" role="button"' + titleAttr + '>' +
        '<div class="wsv-lock-main">' +
          '<span class="wsv-lock-icon">' + icon + '</span>' +
          '<div class="wsv-lock-text">' +
            '<div class="wsv-lock-primary">' + escapeHtml(primary) + '</div>' +
            '<div class="wsv-lock-sub">' + escapeHtml(sub) + '</div>' +
          '</div>' +
        '</div>' +
        '<div class="wsv-lock-actions">' + actionsHtml + '</div>' +
      '</div>';
    }

    function renderEditorPendingAlertHtml() {
      /** @type {Partial<typeof state.vcs>} */
      const v = /** @type {any} */ (state.vcs || {});
      if (!v.editorPending) return '';
      const headCid = String(v.editorPendingCommitId || (v.headCommit && v.headCommit.commit_id) || '');
      const busy = Boolean(v.revisionBusy || v.commitBusy || v.statusBusy);
      return '<div class="wsv-alert" role="alert" id="wsvEditorPendingAlert">' +
        '<div class="wsv-alert-head">' +
          '<strong>工作区已恢复' + (headCid ? '（' + escapeHtml(shortSha(headCid)) + '）' : '') + '，待同步至当前 EDA 画布</strong>' +
          (headCid
            ? '<div style="display:flex;gap:6px;flex-wrap:wrap;">' +
                '<button type="button" class="btn btn-xs btn-primary" id="btnWsvResumeEditorSync"' + (busy ? ' disabled' : '') + '>' +
                  (v.revisionBusy ? '同步中…' : '继续同步到编辑器') + '</button>' +
                '<button type="button" class="btn btn-xs btn-amber" id="btnWsvForceResumeEditorSync"' + (busy ? ' disabled' : '') + ' title="当画布内容已变化导致常规同步被中止时，强制用已恢复版本覆盖画布">' +
                  '强制覆盖画布</button>' +
              '</div>'
            : '') +
        '</div>' +
        '<div>请先备份画布上未提交的修改，强制覆盖会丢失这些修改。</div>' +
      '</div>';
    }

    function renderConflictAlertHtml() {
      const a = state.vcs && state.vcs.conflictAlert;
      if (!a) return '';
      const metaParts = [];
      if (a.owner) metaParts.push('持有者：' + EDS.formatOwnerShort(a.owner));
      if (a.reason) metaParts.push('原因：' + a.reason);
      if (a.expiresAt) metaParts.push('截止：' + vcsFormatShortTime(a.expiresAt));
      if (Array.isArray(a.missingChecks) && a.missingChecks.length > 0) metaParts.push('缺失检查：' + a.missingChecks.join(', '));
      if (Array.isArray(a.failedChecks) && a.failedChecks.length > 0) metaParts.push('未通过检查：' + a.failedChecks.join(', '));
      return '<div class="wsv-alert" role="alert">' +
        '<div class="wsv-alert-head">' +
          '<strong>' + escapeHtml(a.title || '操作被拦截') + '</strong>' +
          '<button type="button" class="btn btn-xs btn-ghost" id="btnWsvDismissAlert">关闭</button>' +
        '</div>' +
        '<div>' + escapeHtml(a.message || '') + '</div>' +
        (metaParts.length > 0 ? '<div class="wsv-alert-meta">' + escapeHtml(metaParts.join(' · ')) + '</div>' : '') +
      '</div>';
    }

    function renderCommitComposerHtml(ctx) {
      /** @type {Partial<typeof state.vcs> & {historyOnly?: boolean}} */
      const v = /** @type {any} */ (state.vcs || {});
      const isConflict = Boolean(ctx && ctx.lock && ctx.lock.status === 'conflict');
      const commitDisabled = Boolean(v.commitBusy || v.revisionBusy || v.statusBusy || v.editorPending || v.historyOnly || isConflict);
      const conflictTitle = isConflict
        ? (' title="' + escapeHtml('当前板卡由 ' + EDS.formatOwnerShort(ctx.lock.owner) + ' 锁定，解除锁定后可提交') + '"')
        : '';
      const isMineLock = Boolean(ctx && ctx.lock && ctx.lock.status === 'mine');
      const draft = String(v.commitMsg || '').trim();
      const summaryText = draft ? ('草稿：' + draft) : '已收起，展开填写提交说明';
      return '<div class="wsv-composer wsv-commit-composer' + (commitComposerCollapsed ? ' is-collapsed' : '') + '" id="wsvCommitComposer">' +
        '<div class="wsv-composer-row">' +
          '<label class="wsv-composer-title" for="wsvCommitMsgInput">提交当前改动 (Git Commit)</label>' +
          '<span class="wsv-composer-summary">' + escapeHtml(summaryText) + '</span>' +
          '<div class="wsv-composer-body">' +
            '<input type="text" id="wsvCommitMsgInput" class="wsv-composer-input" value="' + escapeHtml(v.commitMsg || '') + '" placeholder="输入提交说明 (Commit Message)，例如：优化 USB 差分走线与晶振禁区" />' +
            (isMineLock
              ? '<label class="check-wrap"><input type="checkbox" id="chkWsvReleaseLockOnCommit"' + (v.releaseLockOnCommit ? ' checked' : '') + ' /><span>提交后释放锁</span></label>'
              : '') +
            '<button type="button" class="btn btn-xs" id="btnWsvSubmitCommit"' + (commitDisabled ? ' disabled' : '') + (conflictTitle || ' title="使用当前输入的提交说明保存版本 (Git Commit)"') + '>' +
              (v.commitBusy ? '提交中…' : '保存快照') +
            '</button>' +
          '</div>' +
          '<button type="button" class="btn btn-xs btn-ghost" id="btnWsvToggleCommitComposer" aria-expanded="' + String(!commitComposerCollapsed) + '" title="' + (commitComposerCollapsed ? '展开提交说明输入栏' : '收起提交说明输入栏') + '">' +
            (commitComposerCollapsed ? '展开 ▾' : '收起 ▴') +
          '</button>' +
        '</div>' +
      '</div>';
    }

    function renderSecondaryComposerHtml() {
      /** @type {Partial<typeof state.vcs>} */
      const v = /** @type {any} */ (state.vcs || {});
      if (composerMode === 'tag') {
        const refShort = tagTargetRef === 'HEAD' ? 'HEAD' : shortSha(tagTargetRef);
        const tagHeader = refShort === 'HEAD'
          ? '发布版本 (Git Tag)'
          : ('发布版本 (Git Tag · ' + refShort + ')');
        const gateOptsHtml = getTagGateTargetOptions().map((o) =>
          '<option value="' + escapeHtml(o.value) + '"' + ((v.tagGateTarget || '') === o.value ? ' selected' : '') + '>' + escapeHtml(o.label) + '</option>'
        ).join('');
        return '<div class="wsv-composer wsv-secondary-composer" id="wsvComposer" style="background:var(--bg-recessed);border-left:3px solid var(--border-control-hi);">' +
          '<div class="wsv-composer-row">' +
            '<label class="wsv-composer-title" for="wsvTagNameInput">' + escapeHtml(tagHeader) + '</label>' +
            '<input type="text" id="wsvTagNameInput" class="wsv-composer-input" value="' + escapeHtml(v.tagName || '') + '" placeholder="输入发布版本号（如 v1.0.0）" />' +
            '<label class="check-wrap"><input type="checkbox" id="chkWsvTagGate"' + (v.tagRequireChecks ? ' checked' : '') + ' /><span>发布前运行物理与 DRC 检查</span></label>' +
            (v.tagRequireChecks
              ? '<select id="wsvTagGateTarget" class="jlc-rules-unit-select" aria-label="发布前检查范围">' + gateOptsHtml + '</select>'
              : '') +
            '<label class="check-wrap"><input type="checkbox" id="chkWsvTagWaiver"' + (v.tagUseWaiver ? ' checked' : '') + ' /><span>跳过检查直接发布</span></label>' +
            '<button type="button" class="btn btn-xs" id="btnWsvSubmitTag"' + ((v.commitBusy || v.revisionBusy || v.statusBusy) ? ' disabled' : '') + ' title="创建发布版本号 (Git Tag)">' + (v.commitBusy ? '发布中…' : '确认发布') + '</button>' +
            '<button type="button" class="btn btn-xs btn-ghost" id="btnWsvCancelComposer">收起</button>' +
          '</div>' +
          (v.tagUseWaiver
            ? '<div class="wsv-composer-row">' +
                (typeof EDS !== 'undefined' && EDS && typeof EDS.FormField === 'function'
                  ? EDS.FormField({
                      id: 'wsvTagWaiverBy',
                      type: 'text',
                      label: '豁免确认人',
                      srOnly: true,
                      style: 'width:140px;',
                      value: v.tagWaiverBy || '',
                      placeholder: '确认人',
                    }) +
                    EDS.FormField({
                      id: 'wsvTagWaiverReason',
                      type: 'text',
                      label: '跳过检查原因',
                      srOnly: true,
                      className: 'wsv-composer-input',
                      value: v.tagWaiverReason || '',
                      placeholder: '跳过检查原因（记入版本记录）',
                    })
                  : '<label class="sr-only" for="wsvTagWaiverBy">豁免确认人</label>' +
                    '<input type="text" id="wsvTagWaiverBy" style="width:140px;" value="' + escapeHtml(v.tagWaiverBy || '') + '" placeholder="确认人" />' +
                    '<label class="sr-only" for="wsvTagWaiverReason">跳过检查原因</label>' +
                    '<input type="text" id="wsvTagWaiverReason" class="wsv-composer-input" value="' + escapeHtml(v.tagWaiverReason || '') + '" placeholder="跳过检查原因（记入版本记录）" />') +
              '</div>'
            : '') +
        '</div>';
      }
      if (composerMode === 'branch') {
        const refShort = branchTargetRef === 'HEAD' ? 'HEAD' : shortSha(branchTargetRef);
        const brHeader = refShort === 'HEAD'
          ? '新建分支 (Git Branch)'
          : ('新建分支 (Git Branch · ' + refShort + ')');
        return '<div class="wsv-composer wsv-secondary-composer" id="wsvComposer" style="background:var(--bg-recessed);border-left:3px solid var(--border-control-hi);">' +
          '<div class="wsv-composer-row">' +
            '<label class="wsv-composer-title" for="wsvBranchNameInput">' + escapeHtml(brHeader) + '</label>' +
            '<input type="text" id="wsvBranchNameInput" class="wsv-composer-input" value="' + escapeHtml(v.newBranchName || '') + '" placeholder="输入分支名（如 feat/usb-routing）" />' +
            '<button type="button" class="btn btn-xs" id="btnWsvSubmitBranch"' + ((v.statusBusy || v.commitBusy || v.revisionBusy) ? ' disabled' : '') + '>创建分支</button>' +
            '<button type="button" class="btn btn-xs btn-ghost" id="btnWsvCancelComposer">收起</button>' +
          '</div>' +
        '</div>';
      }
      return '';
    }

    function renderSidebarHtml(model) {
      /** @type {Partial<typeof state.vcs>} */
      const v = /** @type {any} */ (state.vcs || {});
      const branches = Array.isArray(v.branches) ? v.branches : [];
      const tags = Array.isArray(v.tags) ? v.tags : [];

      const branchItems = branches.length === 0
        ? '<div class="wsv-side-empty">暂无分支</div>'
        : branches.map((b) => {
            const nm = b.name || String(b);
            const isCur = Boolean(b.is_current || nm === v.branch);
            const isProt = isBranchProtected(nm);
            const lane = model.branchLaneMap.has(nm) ? model.branchLaneMap.get(nm) : 0;
            const busy = Boolean(v.statusBusy || v.commitBusy || v.revisionBusy);
            return '<div class="wsv-ref-item' + (isCur ? ' is-current' : '') + '" tabindex="0" data-branch-name="' + escapeHtml(nm) + '" data-cid="' + escapeHtml(b.commit_id || '') + '" title="' + escapeHtml(nm + (isProt ? '（受保护分支）' : '') + (b.commit_id ? (' @ ' + shortSha(b.commit_id)) : '')) + '">' +
              '<span class="wsv-ref-dot lane-' + lane + '"></span>' +
              '<span class="wsv-ref-name">' + escapeHtml(nm) + '</span>' +
              (isProt ? '<span class="badge warn" title="受保护分支（来自项目配置）">保护</span>' : '') +
              (isCur
                ? '<span class="badge info">当前</span>'
                : '<span class="wsv-ref-actions">' +
                    '<button type="button" class="wsv-ref-switch" data-switch-branch="' + escapeHtml(nm) + '"' + ((busy || v.editorPending) ? ' disabled' : '') + ' title="切换至分支 ' + escapeHtml(nm) + '">切换</button>' +
                    '<button type="button" class="wsv-ref-switch" data-compare-branch="' + escapeHtml(nm) + '" title="与当前 HEAD 对比">对比</button>' +
                    '<button type="button" class="wsv-ref-switch is-danger" data-delete-branch="' + escapeHtml(nm) + '"' + ((isProt || busy) ? ' disabled' : '') + ' title="' + escapeHtml(isProt ? '受保护分支不可删除' : ('删除分支 ' + nm)) + '">删除</button>' +
                  '</span>') +
            '</div>';
          }).join('');

      const tagItems = tags.length === 0
        ? '<div class="wsv-side-empty">暂无发布版本</div>'
        : tags.map((t) => {
            const verified = Boolean(t.checks_verified);
            const waived = Boolean(t.waiver);
            const iconCls = verified ? 'verified' : (waived ? 'waived' : '');
            const iconSym = verified ? '✓' : (waived ? '⚑' : '◆');
            const tip = t.name + (verified ? '（已通过物理与 DRC 检查）' : (waived ? '（跳过检查直接发布）' : ''));
            return '<div class="wsv-ref-item" tabindex="0" data-tag-cid="' + escapeHtml(t.commit_id || '') + '" title="' + escapeHtml(tip) + '">' +
              '<span class="wsv-ref-tag-icon ' + iconCls + '" aria-hidden="true">' + iconSym + '</span>' +
              '<span class="wsv-ref-name">' + escapeHtml(t.name) + '</span>' +
              '<span class="mono" style="color:var(--text-muted);font-size:var(--fs-meta);">' + escapeHtml(shortSha(t.commit_id)) + '</span>' +
            '</div>';
          }).join('');

      return '<aside class="wsv-sidebar' + (sidebarCollapsed ? ' is-collapsed' : '') + '" aria-label="分支与发布版本">' +
        '<div class="wsv-side-sec">' +
          '<div class="wsv-side-head">' +
            '<span class="wsv-side-title">分支 (' + branches.length + ')</span>' +
            '<span style="display:inline-flex;align-items:center;gap:var(--sp-1);">' +
              '<button type="button" class="btn btn-xs btn-ghost" id="btnWsvNewBranch" title="从当前 HEAD 新建分支 (Git Branch)">+ 新建</button>' +
              '<button type="button" class="btn btn-xs btn-ghost wsv-adv-only" id="btnWsvHideSidebar" title="收起左侧分支与标签栏" aria-label="收起左侧分支与标签栏">收起 ◂</button>' +
            '</span>' +
          '</div>' +
          '<div class="wsv-side-list">' + branchItems + '</div>' +
        '</div>' +
        '<div class="wsv-side-sec">' +
          '<div class="wsv-side-head">' +
            '<span class="wsv-side-title">发布版本 (' + tags.length + ')</span>' +
            '<button type="button" class="btn btn-xs btn-ghost" id="btnWsvNewTag" title="发布版本 (Git Tag)">+ 发布版本</button>' +
          '</div>' +
          '<div class="wsv-side-list">' + tagItems + '</div>' +
        '</div>' +
      '</aside>';
    }

    function renderCommitRowsHtml(model, ctx, sel) {
      /** @type {Partial<typeof state.vcs>} */
      const v = /** @type {any} */ (state.vcs || {});
      const tagsByCommit = getTagsByCommit();
      const branchesByCommit = getBranchesByCommit();
      const resolveRef = typeof resolveRefToCommit === 'function'
        ? resolveRefToCommit
        : ((ref) => (ref && ref !== '__WORKDIR__' ? String(ref) : null));
      const baseCommitId = resolveRef(v.diffBaseRef, v);
      const headCommitId = resolveRef(v.diffHeadRef, v);

      return model.rows.map((r) => {
        if (r.kind === 'workdir') {
          const isSel = sel && sel.ws === 'versions' && sel.kind === 'workdir';
          const editorPending = Boolean(v.editorPending);
          const showDirty = r.isDirty || editorPending;
          const statusLbl = editorPending ? '待同步至画布' : (r.isDirty ? '未提交改动' : '与当前提交一致');
          const boardLbl = ctx.board.displayName || '当前板卡';
          const revLabel = formatWorkdirRevLabel(ctx, showDirty);
          return '<div class="wsv-row is-workdir' + (showDirty ? ' is-dirty' : '') + (isSel ? ' selected' : '') + '" data-row-kind="workdir" tabindex="0" role="button">' +
            '<div class="wsv-row-top">' +
              (showDirty
                ? '<span class="wsv-pill pill-dirty mono">● ' + escapeHtml(revLabel) + '</span>'
                : '<span class="wsv-pill mono">' + escapeHtml(revLabel) + '</span>') +
              '<span class="wsv-row-msg"' + (showDirty ? '' : ' title="HEAD：当前分支检出的最新提交版本"') + '>' + escapeHtml(boardLbl + ' · ' + statusLbl) + '</span>' +
            '</div>' +
            (r.isDirty && !editorPending ? '<div class="wsv-row-meta"><span>在上方填写提交说明后，点击「提交版本 (Commit)」。</span></div>' : '') +
          '</div>';
        }

        const c = r.commit;
        const cid = r.id;
        const isSel = sel && sel.ws === 'versions' && sel.kind === 'commit' && sel.id === cid;
        const cBranches = branchesByCommit[cid] || [];
        const cTags = tagsByCommit[cid] || [];
        const verdict = inferCommitVerdict(c);
        const isBase = Boolean(baseCommitId && baseCommitId === cid);
        const isHeadRef = Boolean(headCommitId && headCommitId === cid);

        const pills = [];
        if (r.isHead) pills.push('<span class="wsv-pill pill-head" title="HEAD：当前分支检出的最新提交版本（工作区基于此提交）">HEAD</span>');
        for (let i = 0; i < cBranches.length; i += 1) {
          const b = cBranches[i];
          const bLane = model.branchLaneMap.has(b.name) ? model.branchLaneMap.get(b.name) : 0;
          pills.push('<span class="wsv-pill pill-branch lane-' + bLane + '">' + escapeHtml(b.name) + '</span>');
        }
        for (let i = 0; i < cTags.length; i += 1) {
          const t = cTags[i];
          pills.push('<span class="wsv-pill pill-tag' + (t.checks_verified ? '' : ' unverified') + '" title="' + escapeHtml(t.checks_verified ? '已通过物理与 DRC 检查' : '发布版本 (Git Tag)') + '">' +
            (t.checks_verified ? '✓ ' : '') + escapeHtml(t.name) + '</span>');
        }
        if (verdict) {
          pills.push(EDS.VerdictBadge(verdict.level, { title: verdict.target ? ('检查方案：' + checkTargetLabel(verdict.target)) : undefined }));
        }
        if (isBase) pills.push(EDS.RoleBadge('A', '基线 A'));
        if (isHeadRef) pills.push(EDS.RoleBadge('B', '目标 B'));

        const sum = c.summary || {};
        const stats = [];
        if (sum.component_count != null) stats.push(sum.component_count + ' 元件');
        if (sum.net_count != null) stats.push(sum.net_count + ' 网络');
        if (sum.via_count != null) stats.push(sum.via_count + ' 过孔');

        return '<div class="wsv-row' + (r.isHead ? ' is-head' : '') + (isSel ? ' selected' : '') + '" data-row-kind="commit" data-cid="' + escapeHtml(cid) + '" tabindex="0" role="button">' +
          '<div class="wsv-row-top">' +
            pills.join('') +
            '<span class="wsv-sha">' + escapeHtml(shortSha(cid)) + '</span>' +
          '</div>' +
            '<div class="wsv-row-msg" title="' + escapeHtml(c.message || '') + '">' + escapeHtml(commitTitle(c)) + '</div>' +
          '<div class="wsv-row-meta">' +
            '<span>' + escapeHtml(EDS.formatOwnerShort(c.author || 'engineer')) + '</span>' +
            '<span>' + escapeHtml(vcsFormatShortTime(c.timestamp_utc)) + '</span>' +
            (stats.length > 0 ? '<span class="mono">' + escapeHtml(stats.join(' · ')) + '</span>' : '') +
          '</div>' +
        '</div>';
      }).join('');
    }

    function selectCommitObject(commit, opts) {
      if (!commit || !commit.commit_id) return false;
      const o = opts || {};
      const commits = Array.isArray(state.vcs.commits) ? state.vcs.commits : [];
      const parents = Array.isArray(commit.parent_ids) ? commit.parent_ids : [];
      if (parents.length > 0 && commits.some((c) => c.commit_id === parents[0])) {
        compareTargetRef = String(parents[0]);
      } else {
        const other = commits.find((c) => c.commit_id !== commit.commit_id);
        compareTargetRef = other ? String(other.commit_id) : '__WORKDIR__';
      }
      AppStore.select({
        ws: 'versions',
        kind: 'commit',
        automatic: Boolean(o.automatic),
        external: Boolean(o.external),
        id: String(commit.commit_id),
        item: commit,
        label: '提交 ' + shortSha(commit.commit_id),
      });
      return true;
    }

    function selectCommitById(cid, automatic = false) {
      const commits = Array.isArray(state.vcs.commits) ? state.vcs.commits : [];
      const commit = commits.find((c) => String(c.commit_id) === String(cid));
      if (!commit) return false;
      return selectCommitObject(commit, { automatic, external: false });
    }

    function ensureDefaultSelection() {
      const sel = AppStore.selection;
      if (sel && sel.ws === 'versions') {
        if (sel.kind === 'commit') {
          const exists = (state.vcs.commits || []).some((c) => String(c.commit_id) === String(sel.id));
          if (exists || (sel.external && sel.item)) return;
        } else {
          return;
        }
      }
      const commits = Array.isArray(state.vcs.commits) ? state.vcs.commits : [];
      const headCid = state.vcs.headCommit && state.vcs.headCommit.commit_id;
      const target = (headCid && commits.find((c) => c.commit_id === headCid)) || commits[0];
      if (target) {
        selectCommitById(target.commit_id, true);
      }
    }

    function focusCommitInput() {
      if (commitComposerCollapsed) {
        commitComposerCollapsed = false;
        Router.refreshActive();
      }
      setTimeout(() => {
        const el = typeof $ === 'function' ? $('wsvCommitMsgInput') : (document && document.getElementById ? document.getElementById('wsvCommitMsgInput') : null);
        if (el && typeof el.focus === 'function') el.focus();
      }, 20);
    }

    function openComposer(mode, ref) {
      if (mode === 'commit') {
        focusCommitInput();
        return;
      }
      composerMode = mode;
      if (mode === 'tag') tagTargetRef = ref || 'HEAD';
      if (mode === 'branch') branchTargetRef = ref || 'HEAD';
      Router.refreshActive();
      setTimeout(() => {
        const focusId = mode === 'tag' ? 'wsvTagNameInput' : 'wsvBranchNameInput';
        const el = typeof $ === 'function' ? $(focusId) : (document && document.getElementById ? document.getElementById(focusId) : null);
        if (el && typeof el.focus === 'function') el.focus();
      }, 20);
    }

    function renderCommitInspector(commit, ctx) {
      const cid = String(commit.commit_id || '');
      const tagsByCommit = getTagsByCommit();
      const branchesByCommit = getBranchesByCommit();
      const cTags = tagsByCommit[cid] || [];
      const cBranches = branchesByCommit[cid] || [];
      const verdict = inferCommitVerdict(commit);
      const ledgerRow = getLatestLedgerForCommit(cid);
      const isHead = Boolean(state.vcs.headCommit && state.vcs.headCommit.commit_id === cid);

      const chipParts = [];
      if (isHead) chipParts.push('<span class="wsv-pill pill-head" title="HEAD：当前分支检出的最新提交版本（工作区基于此提交）">HEAD</span>');
      cBranches.forEach((b) => chipParts.push('<span class="wsv-pill pill-branch">' + escapeHtml(b.name) + '</span>'));
      cTags.forEach((t) => chipParts.push('<span class="wsv-pill pill-tag">' + (t.checks_verified ? '✓ ' : '') + escapeHtml(t.name) + '</span>'));

      const sum = commit.summary || {};
      const geomParts = [];
      if (sum.component_count != null) geomParts.push(sum.component_count + ' 元件');
      if (sum.net_count != null) geomParts.push(sum.net_count + ' 网络');
      if (sum.via_count != null) geomParts.push(sum.via_count + ' 过孔');
      if (sum.track_count != null) geomParts.push(sum.track_count + ' 走线');

      const summaryHtml =
        '<div class="wsv-ins-msg" title="' + escapeHtml(commit.message || '') + '">' + escapeHtml(commitTitle(commit)) + '</div>' +
        (chipParts.length > 0 ? '<div class="wsv-ins-chips">' + chipParts.join('') + '</div>' : '') +
        (verdict
          ? '<div class="wsv-ins-chips">' +
              EDS.VerdictBadge(verdict.level, { size: 'display' }) +
              (verdict.target ? '<span class="eds-ma-chip">' + escapeHtml(checkTargetLabel(verdict.target)) + '</span>' : '') +
            '</div>'
          : '<div class="eds-ma-sub">该提交尚未记录物理与 DRC 检查结果</div>') +
        '<dl class="eds-ins-kv">' +
          '<dt>作者</dt><dd>' + escapeHtml(EDS.formatOwnerShort(commit.author || 'engineer')) + '</dd>' +
          '<dt>时间</dt><dd class="num">' + escapeHtml(vcsFormatShortTime(commit.timestamp_utc) || '—') + '</dd>' +
          '<dt>所属分支</dt><dd class="mono">' + escapeHtml(commit.branch || '—') + '</dd>' +
          '<dt>短编号</dt><dd class="mono">' + escapeHtml(shortSha(cid)) + '</dd>' +
          (geomParts.length > 0 ? '<dt>板级规模</dt><dd class="num">' + escapeHtml(geomParts.join(' · ')) + '</dd>' : '') +
        '</dl>';

      // Key MetricAtoms from ledger row (keep Tmax and ΔT strictly separated)
      let metricsSection = '';
      if (ledgerRow && ledgerRow.metrics && typeof ledgerRow.metrics === 'object') {
        const m = ledgerRow.metrics;
        const prov = {
          scope: ledgerRow.scope || 'board',
          revision: {
            kind: 'commit',
            sha: cid,
            tag: cTags.length > 0 ? cTags[0].name : null,
          },
          source: 'ledger',
          computed_at: ledgerRow.timestamp_utc || commit.timestamp_utc,
        };
        const orderedKeys = [
          'worst_ir_drop_mv',
          'worst_temp_rise_c',
          'worst_peak_temp_c',
          'peak_temp_c',
          'constraint_violations',
          'components',
          'return_path_delta',
          'nets',
        ];
        const atoms = [];
        for (let i = 0; i < orderedKeys.length; i += 1) {
          const k = orderedKeys[i];
          if (m[k] == null || edsNum(m[k]) == null) continue;
          atoms.push(EDS.MetricAtom({
            metricKey: k,
            value: m[k],
            provenance: prov,
            compact: true,
          }));
          if (atoms.length >= 4) break;
        }
        if (atoms.length > 0) {
          metricsSection = EDS.InspectorSection(
            '关键质量指标',
            '<div class="wsv-ins-metrics">' + atoms.join('') + '</div>'
          );
        }
      }

      // "与…对比" action deep-linking to Review workspace with base/head set
      const commits = Array.isArray(state.vcs.commits) ? state.vcs.commits : [];
      const branches = Array.isArray(state.vcs.branches) ? state.vcs.branches : [];
      const commitOpts = [];
      for (let i = 0; i < commits.length; i += 1) {
        const oc = commits[i];
        if (oc.commit_id === cid) continue;
        const oTags = tagsByCommit[oc.commit_id] || [];
        const tagPrefix = oTags.length > 0 ? (oTags[0].name + ' · ') : '';
        commitOpts.push({
          val: oc.commit_id,
          label: tagPrefix + shortSha(oc.commit_id) + ' ' + String(oc.message || '').slice(0, 20),
        });
      }
      const branchOpts = [];
      for (let i = 0; i < branches.length; i += 1) {
        const br = branches[i];
        if (!br || !br.name || br.commit_id === null) continue;
        const badges = [br.is_current ? '当前' : '', br.is_protected ? '保护' : ''].filter(Boolean).join('/');
        const shaTxt = br.commit_id ? (' · ' + shortSha(br.commit_id)) : '';
        branchOpts.push({
          val: 'refs/heads/' + br.name,
          label: br.name + (badges ? (' (' + badges + ')') : '') + shaTxt,
        });
      }
      const workdirOpt = {
        val: '__WORKDIR__',
        label: formatWorkdirRevLabel(ctx, Boolean(ctx && ctx.revision && ctx.revision.dirty)) + ' (' + (ctx.board.displayName || 'board') + ')',
      };
      const allOpts = commitOpts.concat(branchOpts, [workdirOpt]);
      if (!compareTargetRef || compareTargetRef === cid || !allOpts.some((o) => o.val === compareTargetRef)) {
        compareTargetRef = allOpts.length > 0 ? allOpts[0].val : '__WORKDIR__';
      }
      const renderOpt = (o) => '<option value="' + escapeHtml(o.val) + '"' + (o.val === compareTargetRef ? ' selected' : '') + '>' + escapeHtml(o.label) + '</option>';
      const selectInnerHtml =
        (branchOpts.length > 0 ? '<optgroup label="分支">' + branchOpts.map(renderOpt).join('') + '</optgroup>' : '') +
        (commitOpts.length > 0 ? '<optgroup label="提交快照">' + commitOpts.map(renderOpt).join('') + '</optgroup>' : '') +
        '<optgroup label="当前工作">' + renderOpt(workdirOpt) + '</optgroup>';

      const compareHtml =
        '<div class="wsv-ins-compare-row">' +
          '<select id="wsvCompareSelect" aria-label="选择对比基线版本">' +
            selectInnerHtml +
          '</select>' +
          '<button type="button" class="btn btn-xs" id="btnWsvCompareReview">与所选对比</button>' +
        '</div>' +
        '<div class="eds-ins-actions">' +
          '<button type="button" class="btn btn-xs" id="btnWsvInsBranchFromCommit" title="从此提交创建新分支 (Git Branch)">从此提交建分支</button>' +
          '<button type="button" class="btn btn-xs" id="btnWsvInsTagCommit" title="为此提交创建发布版本号 (Git Tag)">为此提交打标签</button>' +
          '<button type="button" class="btn btn-xs" id="btnWsvInsViewAnalytics">在趋势中查看</button>' +
        '</div>' +
        '<div class="eds-ins-actions" style="flex-wrap:wrap">' +
          '<button type="button" class="btn btn-xs" data-wsv-revision="copy">另存历史副本</button>' +
          (state.vcs.historyOnly ? '<span>工作文件无法认证，可另存历史副本</span>' : state.vcs.editorPending
            ? (isHead ? '<button type="button" class="btn btn-xs" data-wsv-revision="resume">继续同步到编辑器</button>' +
              '<button type="button" class="btn btn-xs btn-amber" data-wsv-revision="resume" data-force-sync="true">强制覆盖画布</button>' : '')
            : (sum.raw_kind === 'directory_zip' ? '' :
              (isHead ? '' : '<button type="button" class="btn btn-xs" data-wsv-revision="restore">恢复到此版本</button>') +
              '<button type="button" class="btn btn-xs" data-wsv-revision="overwrite">覆盖当前工作区</button>')) +
        '</div>';

      const techEntries = [
        { label: '完整提交号', value: cid },
        { label: '父提交', value: Array.isArray(commit.parent_ids) && commit.parent_ids.length > 0 ? commit.parent_ids.join(', ') : '无（初始提交）' },
        { label: '源内容指纹', value: commit.source_sha256 || '' },
        { label: '恢复来源', value: commit.editor_source_blob ? '原始文件和编辑器源码' : '原始文件' },
        { label: '规范结构指纹', value: commit.canonical_sha256 || '' },
        { label: '工况指纹', value: ledgerRow && ledgerRow.conditions_hash ? ledgerRow.conditions_hash : '' },
      ];

      return EDS.InspectorSection('提交详情', summaryHtml) +
        EDS.InspectorSection('对比与操作', compareHtml) +
        metricsSection +
        EDS.InspectorSection('', EDS.TechDetails('技术详情', techEntries));
    }

    function renderWorkdirInspector(ctx) {
      const editorPending = Boolean(state.vcs && state.vcs.editorPending);
      const isDirty = Boolean(ctx.revision.dirty);
      const showDirty = isDirty || editorPending;
      const boardName = ctx.board.displayName || '未指定板文件';
      const headSha = ctx.revision.sha;
      const revLabel = formatWorkdirRevLabel(ctx, showDirty);
      const isConflict = Boolean(ctx.lock && ctx.lock.status === 'conflict');
      const statusBadge = editorPending
        ? '<span class="badge warn">待同步至 EDA 画布</span>'
        : (isDirty ? '<span class="badge warn">有未提交改动</span>' : '<span class="badge ok" title="HEAD：当前分支检出的最新提交版本">与当前提交一致</span>');
      const bodyHtml =
        '<dl class="eds-ins-kv">' +
          '<dt>当前板卡</dt><dd>' + escapeHtml(boardName) + '</dd>' +
          '<dt>当前版本</dt><dd class="mono">' + escapeHtml(revLabel) + '</dd>' +
          '<dt>修改状态</dt><dd>' + statusBadge + '</dd>' +
          '<dt>基于提交</dt><dd class="mono">' + escapeHtml(headSha ? shortSha(headSha) : '尚无提交') + '</dd>' +
        '</dl>' +
        '<div class="eds-ins-actions">' +
          '<button type="button" class="btn btn-xs" id="btnWsvInsCommitFromWorkdir"' + (isConflict ? ' disabled title="板卡已被其他协作者锁定"' : ' title="跳转至提交说明输入框保存版本 (Git Commit)"') + '>填写提交说明</button>' +
          (headSha ? '<button type="button" class="btn btn-xs" id="btnWsvInsCompareWorkdir">与当前修改对比</button>' : '') +
        '</div>';
      return EDS.InspectorSection('当前版本状态', bodyHtml);
    }

    function getActiveLocksList() {
      if (typeof vcsGetActiveLocks === 'function') {
        return vcsGetActiveLocks();
      }
      const locks = Array.isArray(state.vcs && state.vcs.locks) ? state.vcs.locks : [];
      const nowMs = Date.now();
      const curOwner = String((state.vcs && state.vcs.owner) || '').trim();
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

    function renderLockInspector(ctx) {
      const lock = ctx.lock || { status: 'unlocked' };
      const rawLock = (vcsGetActiveLockState() || {}).lock || null;
      const v = /** @type {any} */ (state.vcs || {});
      const statusText = lock.status === 'mine'
        ? ('已锁定（' + EDS.formatOwnerShort(lock.owner) + '）')
        : (lock.status === 'conflict' ? ('已被他人锁定（' + EDS.formatOwnerShort(lock.owner) + '）') : '未锁定');
      const remText = lock.remainingSec > 0 ? ('剩余 ' + EDS.formatDuration(lock.remainingSec)) : '—';
      const reasonInputVal = v.lockReason !== '' && v.lockReason != null
        ? v.lockReason
        : (lock.status === 'mine' ? (lock.reason || '') : '');

      const bodyHtml =
        '<dl class="eds-ins-kv">' +
          '<dt>锁定状态</dt><dd>' + escapeHtml(statusText) + '</dd>' +
          '<dt>剩余时间</dt><dd class="num">' + escapeHtml(remText) + '</dd>' +
          '<dt>锁定说明</dt><dd>' + escapeHtml(lock.reason || '—') + '</dd>' +
          (rawLock && rawLock.acquired_at_utc ? '<dt>锁定时间</dt><dd class="num">' + escapeHtml(vcsFormatShortTime(rawLock.acquired_at_utc)) + '</dd>' : '') +
        '</dl>' +
        ((lock.status === 'unlocked' || lock.status === 'mine')
          ? '<div class="wsv-ins-lock-reason">' +
              '<label for="wsvInsLockReasonInput">锁定原因</label>' +
              '<input type="text" id="wsvInsLockReasonInput" value="' + escapeHtml(reasonInputVal) + '" placeholder="输入锁定原因（可选）" />' +
            '</div>'
          : '') +
        '<div class="eds-ins-actions">' +
          (lock.status === 'mine'
            ? '<button type="button" class="btn btn-xs" id="btnWsvInsRenewLock"' + (v.lockBusy ? ' disabled' : '') + '>续期</button>' +
              '<button type="button" class="btn btn-xs" id="btnWsvInsReleaseLock"' + (v.lockBusy ? ' disabled' : '') + '>立即解除锁定</button>'
            : (lock.status === 'unlocked'
                ? '<button type="button" class="btn btn-xs" id="btnWsvInsAcquireLock"' + (v.lockBusy ? ' disabled' : '') + '>立即锁定板卡</button>'
                : '')) +
        '</div>';

      const activeLocks = getActiveLocksList();
      const allLocksHtml = activeLocks.length === 0
        ? '<div class="wsv-side-empty">当前仓库暂无活跃协作锁</div>'
        : '<div class="wsv-locks-list">' +
            activeLocks.map((lk) => {
              const lkRem = lk.remainingSec > 0 ? EDS.formatDuration(lk.remainingSec) : '即将到期';
              return '<div class="wsv-lock-list-item' + (lk.isMine ? '' : ' is-other') + '">' +
                '<div class="wsv-lock-list-head">' +
                  '<span class="wsv-lock-list-target" title="' + escapeHtml(lk.target || '') + '">' + escapeHtml(lk.target || '—') + '</span>' +
                  '<span class="badge ' + (lk.isMine ? 'ok' : 'warn') + ' num">' + escapeHtml(lkRem) + '</span>' +
                '</div>' +
                '<div class="wsv-lock-list-meta">锁定人：' + escapeHtml(EDS.formatOwnerShort(lk.owner || '')) + '</div>' +
                (lk.reason ? '<div class="wsv-lock-list-reason">' + escapeHtml(lk.reason) + '</div>' : '') +
              '</div>';
            }).join('') +
          '</div>';

      const techRows = rawLock
        ? [
            { label: '锁编号', value: rawLock.lock_id || '' },
            { label: '持有者标识', value: rawLock.owner || '' },
            { label: '锁定目标', value: rawLock.target || '' },
            { label: '到期时间', value: rawLock.expires_at_utc || '' },
            { label: '租期秒数', value: rawLock.ttl_seconds != null ? String(rawLock.ttl_seconds) : '' },
          ]
        : [];

      return EDS.InspectorSection('板卡协作锁', bodyHtml) +
        EDS.InspectorSection('所有活跃协作锁 (' + activeLocks.length + ')', allLocksHtml) +
        (techRows.length > 0 ? EDS.InspectorSection('', EDS.TechDetails('锁技术详情', techRows)) : '');
    }

    function initBusOnce() {
      if (busBound) return;
      busBound = true;
      Bus.on('vcs:updated', () => {
        if (Router.current() === 'versions') {
          ensureDefaultSelection();
          Router.refreshActive();
        }
      });
      Bus.on('catalog', () => {
        if (Router.current() === 'versions') {
          Router.renderInspector();
        }
      });
      if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
        EpConfigBus.registerHandler('versions', ['manifest'], () => {
          if (Router.current() === 'versions') {
            Router.refreshActive();
          }
        });
      }
    }

    function hasLoadedBoardOrChanges(ctx) {
      if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) {
        return false;
      }
      /** @type {Partial<typeof state.vcs>} */
      const v = /** @type {any} */ (state.vcs || {});
      return Boolean(
        (ctx && ctx.board && (ctx.board.loaded || ctx.board.displayName || ctx.board.boardPath)) ||
        (ctx && ctx.revision && ctx.revision.dirty) ||
        state.boardToken ||
        state.filename ||
        v.boardPath
      );
    }

    function bindCommitComposerEvents(panel) {
      const commitInput = panel.querySelector('#wsvCommitMsgInput');
      if (commitInput) {
        commitInput.addEventListener('input', () => { AppStore.patchVcs({ commitMsg: commitInput.value }, { silent: true }); });
        commitInput.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter') {
            ev.preventDefault();
            const btn = panel.querySelector('#btnWsvSubmitCommit');
            if (btn && !btn.disabled) btn.click();
          }
        });
      }
      const chkReleaseLock = panel.querySelector('#chkWsvReleaseLockOnCommit');
      if (chkReleaseLock) {
        chkReleaseLock.addEventListener('change', () => {
          AppStore.patchVcs({ releaseLockOnCommit: chkReleaseLock.checked }, { silent: true });
        });
      }
      const btnToggleCommit = panel.querySelector('#btnWsvToggleCommitComposer');
      if (btnToggleCommit) {
        btnToggleCommit.addEventListener('click', () => {
          commitComposerCollapsed = !commitComposerCollapsed;
          Router.refreshActive();
        });
      }
      const btnSubCommit = panel.querySelector('#btnWsvSubmitCommit');
      if (btnSubCommit) {
        btnSubCommit.addEventListener('click', async () => {
          const msg = commitInput ? commitInput.value.trim() : String(state.vcs.commitMsg || '').trim();
          AppStore.patchVcs({ commitMsg: msg }, { silent: true });
          if (!msg) {
            if (typeof showBanner === 'function') {
              showBanner('请输入提交说明 (Commit Message)，例如：优化 USB 差分走线与晶振禁区。', 'warn');
            }
            if (commitInput && typeof commitInput.focus === 'function') commitInput.focus();
            return;
          }
          await vcsCommitSnapshot(msg);
        });
      }
    }

    return {
      title: '版本管理 (Git)',
      getSubtitle(ctx) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return '离线演示模式（只读）';
        if (!ctx.project.connected) return '未连接工程';
        if (!ctx.project.initialized) return '尚未初始化版本库';
        const cnt = Array.isArray(state.vcs.commits) ? state.vcs.commits.length : 0;
        const br = ctx.revision.branch || 'HEAD';
        return br + ' · ' + cnt + ' 条提交';
      },
      getBadge(ctx) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return null;
        if (ctx.lock && ctx.lock.status === 'conflict') return { text: '锁', level: 'fail' };
        if (ctx.revision && ctx.revision.dirty) return { text: '●', level: 'warn', symbolic: true, ariaLabel: '未提交变更' };
        return null;
      },
      getPrimaryAction(ctx) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return null;
        /** @type {Partial<typeof state.vcs> & {historyOnly?: boolean}} */
        const v = /** @type {any} */ (state.vcs || {});
        const pcbReady = hasLoadedBoardOrChanges(ctx);
        if (!ctx.project.connected && !pcbReady) return null;
        if (v.editorPending && v.initialized) return null;
        if (!v.initialized && !pcbReady) {
          return {
            label: '初始化版本库',
            busy: Boolean(v.statusBusy),
            busyLabel: '初始化中…',
            onClick: () => vcsInitRepo(),
          };
        }
        const isConflict = Boolean(ctx.lock && ctx.lock.status === 'conflict');
        return {
          label: '提交版本 (Commit)',
          busy: Boolean(v.commitBusy),
          busyLabel: '提交中…',
          disabled: Boolean(isConflict || v.revisionBusy || v.statusBusy || v.editorPending || v.historyOnly),
          disabledReason: v.historyOnly ? '工作文件无法认证，请另存历史副本' : v.editorPending ? '请先完成画布同步' : isConflict
            ? ('当前板卡由 ' + EDS.formatOwnerShort(ctx.lock.owner) + ' 锁定')
            : '',
          onClick: () => {
            const msg = String(v.commitMsg || '').trim();
            if (msg) {
              vcsCommitSnapshot(msg);
            } else {
              focusCommitInput();
              if (typeof showBanner === 'function') {
                showBanner('请在下方「提交当前改动 (Git Commit)」输入框填写提交说明后按回车提交。', 'info');
              }
            }
          },
        };
      },
      renderSecondaryActions(slotEl, ctx) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return;
        if (!ctx.project.connected && !hasLoadedBoardOrChanges(ctx)) return;
        /** @type {Partial<typeof state.vcs>} */
        const v = /** @type {any} */ (state.vcs || {});
        const mkBtn = (label, onClick, disabled, title) => {
          const b = document.createElement('button');
          b.type = 'button';
          b.className = 'btn btn-xs';
          b.textContent = label;
          b.disabled = Boolean(disabled);
          if (title) b.title = title;
          b.addEventListener('click', onClick);
          slotEl.appendChild(b);
        };
        if (ctx.project.connected) {
          mkBtn(v.statusBusy ? '刷新中…' : '刷新', () => vcsRefreshAll({ silent: false }), v.statusBusy, '刷新分支、提交记录、发布版本与锁定状态');
        }
        if (v.initialized) {
          mkBtn('发布版本 (Git Tag)', () => openComposer('tag', 'HEAD'), v.commitBusy || v.revisionBusy || v.statusBusy, '为当前 HEAD 创建发布版本号 (Git Tag)');
        }
        mkBtn('工程设置', () => EDS.openConnectWizard(), false, '修改工程目录、板文件与协作者标识');
      },
      mount() {
        initBusOnce();
        if (state.vcs && state.vcs.repoRoot && !state.vcs.initialized && !state.vcs.statusBusy) {
          vcsRefreshAll({ silent: true });
        }
      },
      render(panel, ctx) {
        initBusOnce();
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) {
          panel.innerHTML = EDS.OfflineDemoGuard({
            workspace: '版本管理 (Git)',
            description: '当前处于离线演示预览模式（只读），版本管理与 Git 提交需要连接本地引擎并关联本地工程目录。可返回物理分析继续体验示例板，或连接本地引擎启用完整功能。',
          });
          EDS.bindOfflineDemoGuard(panel);
          return;
        }
        /** @type {Partial<typeof state.vcs>} */
        const v = /** @type {any} */ (state.vcs || {});
        const pcbReady = hasLoadedBoardOrChanges(ctx);

        if (!ctx.project.connected && !pcbReady) {
          panel.innerHTML = EDS.EmptyState({
            title: '尚未连接硬件工程',
            description: '同步当前 PCB、打开本地工程或体验内置示例板后，即可保存版本快照、查看修改历史并管理发布版本。',
            actionHtml: EDS.BoardLoadActions({ autoAnalyze: false }),
          });
          EDS.bindBoardLoadActions(panel, { autoAnalyze: false });
          return;
        }

        if (!v.initialized) {
          panel.innerHTML =
            '<div class="wsv-root">' +
              renderCommitComposerHtml(ctx) +
              EDS.EmptyState({
                title: '该工程尚未初始化版本库',
                description: '已连接工程「' + (ctx.project.name || '当前工程') + '」。可直接在上方输入提交说明并点击「提交版本 (Commit)」自动初始化并保存首版，或先点击下方按钮初始化空版本库。',
                actionHtml: '<button type="button" class="btn" id="btnWsvEmptyInit"' + (v.statusBusy ? ' disabled' : '') + '>初始化版本库</button>' +
                  '<button type="button" class="btn" id="btnWsvEmptyRefresh">重新检测</button>',
              }) +
            '</div>';
          bindCommitComposerEvents(panel);
          const btnInit = panel.querySelector('#btnWsvEmptyInit');
          if (btnInit) btnInit.addEventListener('click', () => vcsInitRepo());
          const btnRef = panel.querySelector('#btnWsvEmptyRefresh');
          if (btnRef) btnRef.addEventListener('click', () => vcsRefreshAll({ silent: false }));
          return;
        }

        ensureDefaultSelection();
        const sel = AppStore.selection;
        const model = buildGraphModel(ctx);
        const commitsCount = Array.isArray(v.commits) ? v.commits.length : 0;

        const graphBodyHtml = commitsCount === 0
          ? EDS.EmptyState({
              title: '尚无提交记录 (Git Log)',
              description: '在上方「提交当前改动 (Git Commit)」中输入提交说明并点击「提交版本 (Commit)」，即可保存首个 PCB 版本。',
              actionHtml: '<button type="button" class="btn" id="btnWsvFirstCommit">填写提交说明</button>',
            })
          : '<div class="wsv-graph-canvas">' +
              renderGraphSvg(model) +
              '<div class="wsv-graph-rows">' + renderCommitRowsHtml(model, ctx, sel) + '</div>' +
            '</div>';

        panel.innerHTML =
          '<div class="wsv-root">' +
            renderEditorPendingAlertHtml() +
            renderConflictAlertHtml() +
            renderCommitComposerHtml(ctx) +
            renderSecondaryComposerHtml() +
            renderLockCardHtml(ctx, sel) +
            '<div class="wsv-split">' +
              renderSidebarHtml(model) +
              '<div class="wsv-graph-pane">' +
                '<div class="wsv-graph-header">' +
                  '<span class="wsv-graph-header-left">' +
                    '<button type="button" class="btn btn-xs wsv-adv-only' + (!sidebarCollapsed ? ' active' : '') + '" id="btnWsvToggleSidebar" aria-expanded="' + String(!sidebarCollapsed) + '" title="收起或展开左侧分支与发布版本栏">' + (sidebarCollapsed ? '展开分支与标签 ▸' : '分支与标签 ◂') + '</button>' +
                    '<span>提交记录 (Git Log) · 分支 <strong class="mono">' + escapeHtml(v.branch || 'HEAD') + '</strong></span>' +
                  '</span>' +
                  '<span class="num">' + commitsCount + ' 条提交 · ' + (v.tags ? v.tags.length : 0) + ' 个发布版本</span>' +
                '</div>' +
                '<div class="wsv-graph-scroll">' + graphBodyHtml + '</div>' +
              '</div>' +
            '</div>' +
          '</div>';

        // Bind events
        const btnResumeSync = panel.querySelector('#btnWsvResumeEditorSync');
        if (btnResumeSync) {
          btnResumeSync.addEventListener('click', () => {
            const headCid = (state.vcs && state.vcs.editorPendingCommitId) ||
              (state.vcs && state.vcs.headCommit && state.vcs.headCommit.commit_id);
            if (headCid) vcsRevisionAction('resume', headCid);
          });
        }
        const btnForceResumeSync = panel.querySelector('#btnWsvForceResumeEditorSync');
        if (btnForceResumeSync) {
          btnForceResumeSync.addEventListener('click', () => {
            const headCid = (state.vcs && state.vcs.editorPendingCommitId) ||
              (state.vcs && state.vcs.headCommit && state.vcs.headCommit.commit_id);
            if (headCid) vcsRevisionAction('resume', headCid, { forceEditorSync: true });
          });
        }
        const btnDismiss = panel.querySelector('#btnWsvDismissAlert');
        if (btnDismiss) {
          btnDismiss.addEventListener('click', () => {
            AppStore.patchVcs({ conflictAlert: null }, { silent: true });
            Router.refreshActive();
          });
        }

        bindCommitComposerEvents(panel);

        const lockCard = panel.querySelector('#wsvLockCard');
        if (lockCard) {
          lockCard.addEventListener('keydown', (ev) => {
            if (ev.target !== lockCard || (ev.key !== 'Enter' && ev.key !== ' ')) return;
            ev.preventDefault();
            lockCard.click();
          });
          lockCard.querySelector('.wsv-lock-actions')?.addEventListener('click', (ev) => ev.stopPropagation());
          lockCard.addEventListener('click', (ev) => {
            if (ev.target && ev.target.closest('button, select, label, input')) return;
            AppStore.select({ ws: 'versions', kind: 'lock', id: 'active-lock', label: '板卡协作锁' });
            Router.refreshActive();
          });
        }
        const btnToggleLock = panel.querySelector('#btnWsvToggleLockDetails');
        if (btnToggleLock) {
          btnToggleLock.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const curExpanded = lockDetailsExpanded !== null ? Boolean(lockDetailsExpanded) : (ctx.lock && ctx.lock.status !== 'unlocked');
            lockDetailsExpanded = !curExpanded;
            Router.refreshActive();
          });
        }
        const btnToggleSidebar = panel.querySelector('#btnWsvToggleSidebar');
        if (btnToggleSidebar) {
          btnToggleSidebar.addEventListener('click', () => {
            sidebarCollapsed = !sidebarCollapsed;
            Router.refreshActive();
          });
        }
        const btnHideSidebar = panel.querySelector('#btnWsvHideSidebar');
        if (btnHideSidebar) {
          btnHideSidebar.addEventListener('click', () => {
            sidebarCollapsed = true;
            Router.refreshActive();
          });
        }
        const reasonInput = panel.querySelector('#wsvLockReasonInput');
        if (reasonInput) {
          reasonInput.addEventListener('input', () => { AppStore.patchVcs({ lockReason: reasonInput.value }, { silent: true }); });
          reasonInput.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter') {
              ev.preventDefault();
              const btn = panel.querySelector('#btnWsvAcquireLock') || panel.querySelector('#btnWsvRenewLock');
              if (btn && !btn.disabled) btn.click();
            }
          });
        }
        const ttlSel = panel.querySelector('#wsvLockTtlSelect');
        if (ttlSel) {
          ttlSel.addEventListener('change', () => {
            const val = Number(ttlSel.value);
            if (Number.isFinite(val) && val >= 60) AppStore.patchVcs({ lockTtlSeconds: val }, { silent: true });
          });
        }

        const btnAcq = panel.querySelector('#btnWsvAcquireLock');
        if (btnAcq) btnAcq.addEventListener('click', () => vcsAcquireLock());

        const btnRenew = panel.querySelector('#btnWsvRenewLock');
        if (btnRenew) {
          btnRenew.addEventListener('click', () => {
            const active = /** @type {{ lock?: any }} */ ((typeof vcsGetActiveLockState === 'function' ? vcsGetActiveLockState() : null) || {});
            const curLock = active.lock || null;
            const curReason = state.vcs.lockReason !== '' && state.vcs.lockReason != null
              ? state.vcs.lockReason
              : (curLock && curLock.reason) || '';
            vcsAcquireLock({
              target: (curLock && curLock.target) || state.vcs.boardPath,
              reason: curReason,
              ttlSeconds: Number(state.vcs.lockTtlSeconds || (curLock && curLock.ttl_seconds) || 3600),
              renew: true,
            });
          });
        }

        const btnRel = panel.querySelector('#btnWsvReleaseLock');
        if (btnRel) btnRel.addEventListener('click', () => vcsReleaseLock());

        const btnForce = panel.querySelector('#btnWsvForceUnlock');
        if (btnForce) {
          btnForce.addEventListener('click', () => {
            forceUnlockPending = true;
            Router.refreshActive();
          });
        }
        const btnCancelForce = panel.querySelector('#btnWsvCancelForceUnlock');
        if (btnCancelForce) {
          btnCancelForce.addEventListener('click', () => {
            forceUnlockPending = false;
            Router.refreshActive();
          });
        }
        const btnConfirmForce = panel.querySelector('#btnWsvConfirmForceUnlock');
        if (btnConfirmForce) {
          btnConfirmForce.addEventListener('click', async () => {
            forceUnlockPending = false;
            await vcsReleaseLock({ force: true });
          });
        }

        // Secondary composer events (Release Tag / New Branch)
        const btnCancelComp = panel.querySelector('#btnWsvCancelComposer');
        if (btnCancelComp) {
          btnCancelComp.addEventListener('click', () => {
            composerMode = null;
            Router.refreshActive();
          });
        }

        const tagInput = panel.querySelector('#wsvTagNameInput');
        if (tagInput) {
          tagInput.addEventListener('input', () => { AppStore.patchVcs({ tagName: tagInput.value }, { silent: true }); });
          tagInput.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter') {
              ev.preventDefault();
              const btn = panel.querySelector('#btnWsvSubmitTag');
              if (btn && !btn.disabled) btn.click();
            }
          });
        }
        const chkGate = panel.querySelector('#chkWsvTagGate');
        if (chkGate) {
          chkGate.addEventListener('change', () => {
            AppStore.patchVcs({ tagRequireChecks: chkGate.checked }, { silent: true });
            Router.refreshActive();
          });
        }
        const gateTgtSel = panel.querySelector('#wsvTagGateTarget');
        if (gateTgtSel) {
          gateTgtSel.addEventListener('change', () => {
            AppStore.patchVcs({ tagGateTarget: gateTgtSel.value || '' }, { silent: true });
          });
        }
        const chkWaiv = panel.querySelector('#chkWsvTagWaiver');
        if (chkWaiv) {
          chkWaiv.addEventListener('change', () => {
            AppStore.patchVcs({ tagUseWaiver: chkWaiv.checked }, { silent: true });
            Router.refreshActive();
          });
        }
        const waivBy = panel.querySelector('#wsvTagWaiverBy');
        if (waivBy) waivBy.addEventListener('input', () => { AppStore.patchVcs({ tagWaiverBy: waivBy.value }, { silent: true }); });
        const waivReason = panel.querySelector('#wsvTagWaiverReason');
        if (waivReason) waivReason.addEventListener('input', () => { AppStore.patchVcs({ tagWaiverReason: waivReason.value }, { silent: true }); });
        const btnSubTag = panel.querySelector('#btnWsvSubmitTag');
        if (btnSubTag) {
          btnSubTag.addEventListener('click', async () => {
            const name = tagInput ? tagInput.value.trim() : '';
            AppStore.patchVcs({ tagName: name }, { silent: true });
            if (!name) {
              showBanner('请输入发布版本号（如 v1.0.0）。', 'warn');
              if (tagInput) tagInput.focus();
              return;
            }
            if (/\s/.test(name)) {
              showBanner('发布版本号不能包含空格（例如可填 v1.0.0 或 human-edit）；如果您想填写修改说明并保存当前板卡，请使用上方的「提交版本 (Commit)」', 'warn');
              if (tagInput) tagInput.focus();
              return;
            }
            if (typeof vcsValidateRefName === 'function') {
              const refErr = vcsValidateRefName(name, 'tag');
              if (refErr) {
                showBanner(refErr, 'warn');
                if (tagInput) tagInput.focus();
                return;
              }
            }
            const ok = await vcsCreateReleaseTag({
              name,
              ref: tagTargetRef || 'HEAD',
              requireChecks: state.vcs.tagRequireChecks,
              gateTarget: state.vcs.tagGateTarget || '',
              useWaiver: state.vcs.tagUseWaiver,
              waiverBy: state.vcs.tagWaiverBy,
              waiverReason: state.vcs.tagWaiverReason,
            });
            if (ok) {
              composerMode = null;
              Router.refreshActive();
            }
          });
        }

        const brInput = panel.querySelector('#wsvBranchNameInput');
        if (brInput) {
          brInput.addEventListener('input', () => { AppStore.patchVcs({ newBranchName: brInput.value }, { silent: true }); });
          brInput.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter') {
              ev.preventDefault();
              const btn = panel.querySelector('#btnWsvSubmitBranch');
              if (btn && !btn.disabled) btn.click();
            }
          });
        }
        const btnSubBr = panel.querySelector('#btnWsvSubmitBranch');
        if (btnSubBr) {
          btnSubBr.addEventListener('click', async () => {
            const nm = brInput ? brInput.value.trim() : '';
            AppStore.patchVcs({ newBranchName: nm }, { silent: true });
            if (!nm) {
              showBanner('请输入新分支名称（例如 feat/usb-routing）。', 'warn');
              if (brInput) brInput.focus();
              return;
            }
            if (/\s/.test(nm)) {
              showBanner('分支名称不能包含空格（例如可填 feat/usb-routing）。', 'warn');
              if (brInput) brInput.focus();
              return;
            }
            if (typeof vcsValidateRefName === 'function') {
              const refErr = vcsValidateRefName(nm, 'branch');
              if (refErr) {
                showBanner(refErr, 'warn');
                if (brInput) brInput.focus();
                return;
              }
            }
            const ok = await vcsCreateBranch(nm, branchTargetRef || 'HEAD');
            if (ok) {
              composerMode = null;
              branchTargetRef = 'HEAD';
              Router.refreshActive();
            }
          });
        }

        // Sidebar buttons & item selection
        const btnNewBr = panel.querySelector('#btnWsvNewBranch');
        if (btnNewBr) btnNewBr.addEventListener('click', () => openComposer('branch'));
        const btnNewTag = panel.querySelector('#btnWsvNewTag');
        if (btnNewTag) btnNewTag.addEventListener('click', () => openComposer('tag', 'HEAD'));
        const btnFirstCommit = panel.querySelector('#btnWsvFirstCommit');
        if (btnFirstCommit) btnFirstCommit.addEventListener('click', () => openComposer('commit'));

        panel.querySelectorAll('[data-switch-branch]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const nm = btn.getAttribute('data-switch-branch');
            if (nm) vcsSwitchBranch(nm);
          });
        });

        panel.querySelectorAll('[data-compare-branch]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const nm = btn.getAttribute('data-compare-branch');
            if (nm) Router.navigate('review', { baseRef: nm, headRef: 'HEAD' });
          });
        });

        panel.querySelectorAll('[data-delete-branch]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const nm = btn.getAttribute('data-delete-branch');
            if (nm && !btn.disabled && typeof vcsDeleteBranch === 'function') {
              vcsDeleteBranch(nm);
            }
          });
        });

        const refItems = panel.querySelectorAll('.wsv-ref-item[data-cid], .wsv-ref-item[data-tag-cid]');
        refItems.forEach((el) => {
          const cid = el.getAttribute('data-cid') || el.getAttribute('data-tag-cid');
          const brName = el.getAttribute('data-branch-name') || '';
          const activate = async () => {
            if (cid && selectCommitById(cid)) {
              Router.refreshActive();
              return;
            }
            const lookupRef = brName || cid;
            if (lookupRef && typeof vcsFetchRefCommit === 'function') {
              const fetched = await vcsFetchRefCommit(lookupRef);
              if (fetched && selectCommitObject(fetched, { external: true })) {
                Router.refreshActive();
              }
            }
          };
          if (typeof EDS !== 'undefined' && typeof EDS.bindKeyboardRow === 'function') {
            EDS.bindKeyboardRow(el, activate, {
              selectGroup: refItems,
              selected: el.classList.contains('is-current'),
            });
          } else {
            el.addEventListener('click', activate);
          }
        });

        // Commit graph row selection
        panel.querySelectorAll('.wsv-row').forEach((row) => {
          const activate = () => {
            const kind = row.getAttribute('data-row-kind');
            if (kind === 'workdir') {
              AppStore.select({ ws: 'versions', kind: 'workdir', id: '__WORKDIR__', label: '当前工作区' });
              Router.refreshActive();
            } else {
              const cid = row.getAttribute('data-cid');
              if (cid) {
                selectCommitById(cid);
                Router.refreshActive();
              }
            }
          };
          row.addEventListener('click', activate);
          row.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter' || ev.key === ' ') {
              ev.preventDefault();
              activate();
            }
          });
        });
      },
      renderInspector(sel, ctx) {
        if (!sel || sel.ws !== 'versions' || !state.vcs.initialized) return '';
        if (sel.kind === 'lock') return renderLockInspector(ctx);
        if (sel.kind === 'workdir') return renderWorkdirInspector(ctx);
        if (sel.kind === 'commit' && sel.item) {
          const current = state.vcs.commits?.find(c => c.commit_id === sel.item.commit_id) || (sel.external ? sel.item : null);
          if (current) return renderCommitInspector(current, ctx);
        }
        return '';
      },
      bindInspector(bodyEl, sel) {
        if (!bodyEl || !sel || sel.ws !== 'versions') return;
        const cmpSel = bodyEl.querySelector('#wsvCompareSelect');
        if (cmpSel) {
          cmpSel.addEventListener('change', () => { compareTargetRef = cmpSel.value; });
        }
        const btnCmp = bodyEl.querySelector('#btnWsvCompareReview');
        if (btnCmp && sel.kind === 'commit') {
          btnCmp.addEventListener('click', () => {
            const other = (cmpSel && cmpSel.value) || compareTargetRef || '__WORKDIR__';
            let baseRef = other;
            let headRef = sel.id;
            if (other === '__WORKDIR__') {
              baseRef = sel.id;
              headRef = '__WORKDIR__';
            }
            Router.navigate('review', { baseRef, headRef });
          });
        }
        if (sel.kind === 'commit') {
          bodyEl.querySelectorAll('[data-wsv-revision]').forEach(btn => {
            btn.disabled = Boolean(state.vcs.commitBusy || state.vcs.revisionBusy || state.vcs.statusBusy);
            btn.addEventListener('click', () => vcsRevisionAction(btn.dataset.wsvRevision, sel.id, {
              forceEditorSync: btn.dataset.forceSync === 'true',
            }));
          });
        }
        const btnBrC = bodyEl.querySelector('#btnWsvInsBranchFromCommit');
        if (btnBrC && sel.kind === 'commit') {
          btnBrC.addEventListener('click', () => openComposer('branch', sel.id));
        }
        const btnTagC = bodyEl.querySelector('#btnWsvInsTagCommit');
        if (btnTagC && sel.kind === 'commit') {
          btnTagC.addEventListener('click', () => openComposer('tag', sel.id));
        }
        const btnToAna = bodyEl.querySelector('#btnWsvInsViewAnalytics');
        if (btnToAna) {
          btnToAna.addEventListener('click', () => Router.navigate('analytics'));
        }
        const btnWorkdirCommit = bodyEl.querySelector('#btnWsvInsCommitFromWorkdir');
        if (btnWorkdirCommit) {
          btnWorkdirCommit.addEventListener('click', () => openComposer('commit'));
        }
        const btnWorkdirCmp = bodyEl.querySelector('#btnWsvInsCompareWorkdir');
        if (btnWorkdirCmp) {
          btnWorkdirCmp.addEventListener('click', () => {
            const baseRef = (state.vcs.headCommit && state.vcs.headCommit.commit_id) || 'HEAD';
            const headRef = '__WORKDIR__';
            Router.navigate('review', { baseRef, headRef });
          });
        }
        const insReason = bodyEl.querySelector('#wsvInsLockReasonInput');
        if (insReason) {
          insReason.addEventListener('input', () => { AppStore.patchVcs({ lockReason: insReason.value }, { silent: true }); });
        }
        const btnInsRenew = bodyEl.querySelector('#btnWsvInsRenewLock');
        if (btnInsRenew) {
          btnInsRenew.addEventListener('click', () => {
            const active = /** @type {{ lock?: any }} */ ((typeof vcsGetActiveLockState === 'function' ? vcsGetActiveLockState() : null) || {});
            const curLock = active.lock || null;
            const curReason = state.vcs.lockReason !== '' && state.vcs.lockReason != null
              ? state.vcs.lockReason
              : (curLock && curLock.reason) || '';
            vcsAcquireLock({
              target: (curLock && curLock.target) || state.vcs.boardPath,
              reason: curReason,
              ttlSeconds: Number(state.vcs.lockTtlSeconds || (curLock && curLock.ttl_seconds) || 3600),
              renew: true,
            });
          });
        }
        const btnInsRel = bodyEl.querySelector('#btnWsvInsReleaseLock');
        if (btnInsRel) btnInsRel.addEventListener('click', () => vcsReleaseLock());
        const btnInsAcq = bodyEl.querySelector('#btnWsvInsAcquireLock');
        if (btnInsAcq) btnInsAcq.addEventListener('click', () => vcsAcquireLock());
      },
    };
  })();

  Router.register('versions', WsVersions);
