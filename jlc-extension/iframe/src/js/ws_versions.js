  // ===== Versions Workspace (ws_versions.js — owned by @versions) =====
  // GitKraken-like simplified lane commit graph, branches/tags sidebar, human lock card,
  // Inspector with VerdictBadge + MetricAtoms + deep-link compare, and state-machine PrimaryAction.
  const WsVersions = (() => {
    const ROW_H = 62;
    const LANE_W = 18;
    const PAD_X = 16;

    let composerMode = null; // null | 'commit' | 'tag' | 'branch'
    let tagTargetRef = 'HEAD';
    let compareTargetRef = '';
    let forceUnlockPending = false;
    let busBound = false;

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

    function formatWorkdirRevLabel(ctx, isDirty) {
      const v = state.vcs || {};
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
      const headCid = state.vcs.headCommit ? String(state.vcs.headCommit.commit_id || '') : '';
      const ciRep = state.vcs.ciReport;
      if (ciRep && ciRep.signoff && ciRep.signoff.level) {
        const repCid = ciRep.commit_id ? String(ciRep.commit_id) : headCid;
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
      const v = state.vcs || {};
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
      const out = [{ value: '', label: '默认签核目标' }];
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
      const v = state.vcs || {};

      let cls = 'state-unlocked';
      let icon = UNLOCK_SVG;
      let primary = '当前板卡未加锁';
      let sub = '签出（加锁）后可独占编辑，避免多人并发修改二进制板文件。';
      let actionsHtml = '';

      if (lock.status === 'unlocked') {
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
        actionsHtml =
          '<label class="check-wrap" style="margin-right:var(--sp-1);">' +
            '<span>锁有效时长</span>' +
            '<select id="wsvLockTtlSelect" class="jlc-rules-unit-select" aria-label="锁有效时长">' + ttlOpts + '</select>' +
          '</label>';
      } else if (lock.status === 'mine') {
        cls = 'state-mine';
        icon = LOCK_SVG;
        primary = ownerShort + ' 持有' + (remTxt ? (' · ' + remTxt) : '');
        sub = lock.reason ? ('编辑说明：' + lock.reason) : '当前由你独占锁定，可直接提交快照或完成后释放锁。';
        actionsHtml =
          '<button type="button" class="btn btn-xs" id="btnWsvReleaseLock"' + (v.lockBusy ? ' disabled' : '') + '>' +
          (v.lockBusy ? '释放中…' : '释放锁') + '</button>';
      } else if (lock.status === 'conflict') {
        cls = 'state-conflict';
        icon = LOCK_SVG;
        primary = '锁定冲突 · ' + ownerShort + ' 持有' + (remTxt ? (' · ' + remTxt) : '');
        sub = lock.reason ? ('对方说明：' + lock.reason) : '该板卡正由其他协作者锁定，请协商释放后再提交。';
        actionsHtml = forceUnlockPending
          ? '<button type="button" class="btn btn-xs btn-amber" id="btnWsvConfirmForceUnlock"' + (v.lockBusy ? ' disabled' : '') + '>确认强制解锁</button>' +
            '<button type="button" class="btn btn-xs btn-ghost" id="btnWsvCancelForceUnlock">取消</button>'
          : '<button type="button" class="btn btn-xs" id="btnWsvForceUnlock"' + (v.lockBusy ? ' disabled' : '') + '>强制解锁</button>';
      }

      const titleAttr = hoverId ? (' title="' + escapeHtml(hoverId + (lock.reason ? (' · ' + lock.reason) : '')) + '"') : '';
      return '<div class="wsv-lock-card ' + cls + (isSelected ? ' selected' : '') + '" id="wsvLockCard" tabindex="0" role="button"' + titleAttr + '>' +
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

    function renderComposerHtml() {
      const v = state.vcs || {};
      if (composerMode === 'commit') {
        return '<div class="wsv-composer" id="wsvComposer">' +
          '<div class="wsv-composer-row">' +
            '<span class="wsv-composer-title">提交快照</span>' +
            '<input type="text" id="wsvCommitMsgInput" class="wsv-composer-input" value="' + escapeHtml(v.commitMsg || '') + '" placeholder="输入本次改板说明（如 优化供电铺铜并新增散热过孔）" />' +
            '<button type="button" class="btn btn-xs btn-primary" id="btnWsvSubmitCommit"' + (v.commitBusy ? ' disabled' : '') + '>' + (v.commitBusy ? '提交中…' : '确认提交快照') + '</button>' +
            '<button type="button" class="btn btn-xs btn-ghost" id="btnWsvCancelComposer">取消</button>' +
          '</div>' +
        '</div>';
      }
      if (composerMode === 'tag') {
        const refShort = tagTargetRef === 'HEAD' ? 'HEAD' : shortSha(tagTargetRef);
        const gateOptsHtml = getTagGateTargetOptions().map((o) =>
          '<option value="' + escapeHtml(o.value) + '"' + ((v.tagGateTarget || '') === o.value ? ' selected' : '') + '>' + escapeHtml(o.label) + '</option>'
        ).join('');
        return '<div class="wsv-composer" id="wsvComposer">' +
          '<div class="wsv-composer-row">' +
            '<span class="wsv-composer-title">打发布标签（指向 ' + escapeHtml(refShort) + '）</span>' +
            '<input type="text" id="wsvTagNameInput" class="wsv-composer-input" value="' + escapeHtml(v.tagName || '') + '" placeholder="标签名，如 v1.1.0-fab" />' +
            '<label class="check-wrap"><input type="checkbox" id="chkWsvTagGate"' + (v.tagRequireChecks ? ' checked' : '') + ' /><span>硬件签核校验</span></label>' +
            (v.tagRequireChecks
              ? '<select id="wsvTagGateTarget" class="jlc-rules-unit-select" aria-label="签核校验目标">' + gateOptsHtml + '</select>'
              : '') +
            '<label class="check-wrap"><input type="checkbox" id="chkWsvTagWaiver"' + (v.tagUseWaiver ? ' checked' : '') + ' /><span>豁免签批</span></label>' +
            '<button type="button" class="btn btn-xs btn-primary" id="btnWsvSubmitTag"' + (v.commitBusy ? ' disabled' : '') + '>' + (v.commitBusy ? '创建中…' : '创建发布标签') + '</button>' +
            '<button type="button" class="btn btn-xs btn-ghost" id="btnWsvCancelComposer">取消</button>' +
          '</div>' +
          (v.tagUseWaiver
            ? '<div class="wsv-composer-row">' +
                '<input type="text" id="wsvTagWaiverBy" style="width:140px;" value="' + escapeHtml(v.tagWaiverBy || '') + '" placeholder="审批人" />' +
                '<input type="text" id="wsvTagWaiverReason" class="wsv-composer-input" value="' + escapeHtml(v.tagWaiverReason || '') + '" placeholder="豁免原因（记入审计记录）" />' +
              '</div>'
            : '') +
        '</div>';
      }
      if (composerMode === 'branch') {
        return '<div class="wsv-composer" id="wsvComposer">' +
          '<div class="wsv-composer-row">' +
            '<span class="wsv-composer-title">新建分支</span>' +
            '<input type="text" id="wsvBranchNameInput" class="wsv-composer-input" value="' + escapeHtml(v.newBranchName || '') + '" placeholder="输入分支名，如 feat/pdn-via-opt" />' +
            '<button type="button" class="btn btn-xs btn-primary" id="btnWsvSubmitBranch"' + (v.statusBusy ? ' disabled' : '') + '>创建分支</button>' +
            '<button type="button" class="btn btn-xs btn-ghost" id="btnWsvCancelComposer">取消</button>' +
          '</div>' +
        '</div>';
      }
      return '';
    }

    function renderSidebarHtml(model) {
      const v = state.vcs || {};
      const branches = Array.isArray(v.branches) ? v.branches : [];
      const tags = Array.isArray(v.tags) ? v.tags : [];

      const branchItems = branches.length === 0
        ? '<div class="wsv-side-empty">暂无分支</div>'
        : branches.map((b) => {
            const nm = b.name || String(b);
            const isCur = Boolean(b.is_current || nm === v.branch);
            const isProt = isBranchProtected(nm);
            const lane = model.branchLaneMap.has(nm) ? model.branchLaneMap.get(nm) : 0;
            return '<div class="wsv-ref-item' + (isCur ? ' is-current' : '') + '" data-branch-name="' + escapeHtml(nm) + '" data-cid="' + escapeHtml(b.commit_id || '') + '" title="' + escapeHtml(nm + (isProt ? '（受保护分支）' : '') + (b.commit_id ? (' @ ' + shortSha(b.commit_id)) : '')) + '">' +
              '<span class="wsv-ref-dot lane-' + lane + '"></span>' +
              '<span class="wsv-ref-name">' + escapeHtml(nm) + '</span>' +
              (isProt ? '<span class="badge warn" title="受保护分支（来自项目配置）">保护</span>' : '') +
              (isCur
                ? '<span class="badge info">当前</span>'
                : '<button type="button" class="wsv-ref-switch" data-switch-branch="' + escapeHtml(nm) + '"' + (v.statusBusy ? ' disabled' : '') + '>切换</button>') +
            '</div>';
          }).join('');

      const tagItems = tags.length === 0
        ? '<div class="wsv-side-empty">暂无发布标签</div>'
        : tags.map((t) => {
            const verified = Boolean(t.checks_verified);
            const waived = Boolean(t.waiver);
            const iconCls = verified ? 'verified' : (waived ? 'waived' : '');
            const iconSym = verified ? '✓' : (waived ? '⚑' : '◆');
            const tip = t.name + (verified ? '（已通过硬件签核）' : (waived ? '（豁免签批发布）' : ''));
            return '<div class="wsv-ref-item" data-tag-cid="' + escapeHtml(t.commit_id || '') + '" title="' + escapeHtml(tip) + '">' +
              '<span class="wsv-ref-tag-icon ' + iconCls + '" aria-hidden="true">' + iconSym + '</span>' +
              '<span class="wsv-ref-name">' + escapeHtml(t.name) + '</span>' +
              '<span class="mono" style="color:var(--text-muted);font-size:var(--fs-meta);">' + escapeHtml(shortSha(t.commit_id)) + '</span>' +
            '</div>';
          }).join('');

      return '<aside class="wsv-sidebar" aria-label="分支与发布标签">' +
        '<div class="wsv-side-sec">' +
          '<div class="wsv-side-head">' +
            '<span class="wsv-side-title">分支 (' + branches.length + ')</span>' +
            '<button type="button" class="btn btn-xs btn-ghost" id="btnWsvNewBranch" title="从当前 HEAD 新建分支">+ 新建</button>' +
          '</div>' +
          '<div class="wsv-side-list">' + branchItems + '</div>' +
        '</div>' +
        '<div class="wsv-side-sec">' +
          '<div class="wsv-side-head">' +
            '<span class="wsv-side-title">发布标签 (' + tags.length + ')</span>' +
            '<button type="button" class="btn btn-xs btn-ghost" id="btnWsvNewTag" title="为当前版本打发布标签">+ 标签</button>' +
          '</div>' +
          '<div class="wsv-side-list">' + tagItems + '</div>' +
        '</div>' +
      '</aside>';
    }

    function renderCommitRowsHtml(model, ctx, sel) {
      const v = state.vcs || {};
      const tagsByCommit = getTagsByCommit();
      const branchesByCommit = getBranchesByCommit();

      return model.rows.map((r) => {
        if (r.kind === 'workdir') {
          const isSel = sel && sel.ws === 'versions' && sel.kind === 'workdir';
          const statusLbl = r.isDirty ? '未提交改动' : '与 HEAD 一致';
          const boardLbl = ctx.board.displayName || '当前板卡';
          const revLabel = formatWorkdirRevLabel(ctx, r.isDirty);
          return '<div class="wsv-row is-workdir' + (r.isDirty ? ' is-dirty' : '') + (isSel ? ' selected' : '') + '" data-row-kind="workdir" tabindex="0" role="button">' +
            '<div class="wsv-row-top">' +
              (r.isDirty
                ? '<span class="wsv-pill pill-dirty mono">● ' + escapeHtml(revLabel) + '</span>'
                : '<span class="wsv-pill mono">' + escapeHtml(revLabel) + '</span>') +
              '<span class="wsv-row-msg">' + escapeHtml(boardLbl + ' · ' + statusLbl) + '</span>' +
            '</div>' +
            '<div class="wsv-row-meta">' +
              '<span>' + escapeHtml(r.isDirty ? '建议提交快照以保存当前设计状态' : '当前设计文件与最新提交一致') + '</span>' +
            '</div>' +
          '</div>';
        }

        const c = r.commit;
        const cid = r.id;
        const isSel = sel && sel.ws === 'versions' && sel.kind === 'commit' && sel.id === cid;
        const cBranches = branchesByCommit[cid] || [];
        const cTags = tagsByCommit[cid] || [];
        const verdict = inferCommitVerdict(c);
        const isBase = v.diffBaseRef === cid || cTags.some((t) => t.name === v.diffBaseRef);
        const isHeadRef = v.diffHeadRef === cid;

        const pills = [];
        if (r.isHead) pills.push('<span class="wsv-pill pill-head">HEAD</span>');
        for (let i = 0; i < cBranches.length; i += 1) {
          const b = cBranches[i];
          const bLane = model.branchLaneMap.has(b.name) ? model.branchLaneMap.get(b.name) : 0;
          pills.push('<span class="wsv-pill pill-branch lane-' + bLane + '">' + escapeHtml(b.name) + '</span>');
        }
        for (let i = 0; i < cTags.length; i += 1) {
          const t = cTags[i];
          pills.push('<span class="wsv-pill pill-tag' + (t.checks_verified ? '' : ' unverified') + '" title="' + escapeHtml(t.checks_verified ? '已通过硬件签核' : '发布标签') + '">' +
            (t.checks_verified ? '✓ ' : '') + escapeHtml(t.name) + '</span>');
        }
        if (verdict) {
          pills.push(EDS.VerdictBadge(verdict.level, { title: verdict.target ? ('签核目标: ' + verdict.target) : undefined }));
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
          '<div class="wsv-row-msg" title="' + escapeHtml(c.message || '') + '">' + escapeHtml(c.message || '（无提交说明）') + '</div>' +
          '<div class="wsv-row-meta">' +
            '<span>' + escapeHtml(EDS.formatOwnerShort(c.author || 'engineer')) + '</span>' +
            '<span>' + escapeHtml(vcsFormatShortTime(c.timestamp_utc)) + '</span>' +
            (stats.length > 0 ? '<span class="mono">' + escapeHtml(stats.join(' · ')) + '</span>' : '') +
          '</div>' +
        '</div>';
      }).join('');
    }

    function selectCommitById(cid) {
      const commits = Array.isArray(state.vcs.commits) ? state.vcs.commits : [];
      const commit = commits.find((c) => String(c.commit_id) === String(cid));
      if (!commit) return;
      // Default compareTargetRef to parent commit, else earliest/tagged commit, else workdir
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
        id: String(commit.commit_id),
        item: commit,
        label: '提交 ' + shortSha(commit.commit_id),
      });
    }

    function ensureDefaultSelection() {
      const sel = AppStore.selection;
      if (sel && sel.ws === 'versions') {
        if (sel.kind === 'commit') {
          const exists = (state.vcs.commits || []).some((c) => String(c.commit_id) === String(sel.id));
          if (exists) return;
        } else {
          return;
        }
      }
      const commits = Array.isArray(state.vcs.commits) ? state.vcs.commits : [];
      const headCid = state.vcs.headCommit && state.vcs.headCommit.commit_id;
      const target = (headCid && commits.find((c) => c.commit_id === headCid)) || commits[0];
      if (target) {
        selectCommitById(target.commit_id);
      }
    }

    function openComposer(mode, ref) {
      composerMode = mode;
      if (mode === 'tag') tagTargetRef = ref || 'HEAD';
      Router.refreshActive();
      setTimeout(() => {
        const focusId = mode === 'commit' ? 'wsvCommitMsgInput' : (mode === 'tag' ? 'wsvTagNameInput' : 'wsvBranchNameInput');
        const el = $(focusId);
        if (el) el.focus();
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
      if (isHead) chipParts.push('<span class="wsv-pill pill-head">HEAD</span>');
      cBranches.forEach((b) => chipParts.push('<span class="wsv-pill pill-branch">' + escapeHtml(b.name) + '</span>'));
      cTags.forEach((t) => chipParts.push('<span class="wsv-pill pill-tag">' + (t.checks_verified ? '✓ ' : '') + escapeHtml(t.name) + '</span>'));

      const sum = commit.summary || {};
      const geomParts = [];
      if (sum.component_count != null) geomParts.push(sum.component_count + ' 元件');
      if (sum.net_count != null) geomParts.push(sum.net_count + ' 网络');
      if (sum.via_count != null) geomParts.push(sum.via_count + ' 过孔');
      if (sum.track_count != null) geomParts.push(sum.track_count + ' 走线');

      const summaryHtml =
        '<div class="wsv-ins-msg">' + escapeHtml(commit.message || '（无提交说明）') + '</div>' +
        (chipParts.length > 0 ? '<div class="wsv-ins-chips">' + chipParts.join('') + '</div>' : '') +
        (verdict
          ? '<div class="wsv-ins-chips">' +
              EDS.VerdictBadge(verdict.level, { size: 'display' }) +
              (verdict.target ? '<span class="eds-ma-chip">' + escapeHtml(verdict.target) + '</span>' : '') +
            '</div>'
          : '<div class="eds-ma-sub">该提交尚未记录签核结果</div>') +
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
      const optList = [];
      for (let i = 0; i < commits.length; i += 1) {
        const oc = commits[i];
        if (oc.commit_id === cid) continue;
        const oTags = tagsByCommit[oc.commit_id] || [];
        const tagPrefix = oTags.length > 0 ? (oTags[0].name + ' · ') : '';
        optList.push({
          val: oc.commit_id,
          label: tagPrefix + shortSha(oc.commit_id) + ' ' + String(oc.message || '').slice(0, 20),
        });
      }
      optList.push({
        val: '__WORKDIR__',
        label: formatWorkdirRevLabel(ctx, Boolean(ctx && ctx.revision && ctx.revision.dirty)) + ' (' + (ctx.board.displayName || 'board') + ')',
      });
      if (!compareTargetRef || compareTargetRef === cid || !optList.some((o) => o.val === compareTargetRef)) {
        compareTargetRef = optList.length > 0 ? optList[0].val : '__WORKDIR__';
      }

      const compareHtml =
        '<div class="wsv-ins-compare-row">' +
          '<select id="wsvCompareSelect" aria-label="选择对比基线版本">' +
            optList.map((o) => '<option value="' + escapeHtml(o.val) + '"' + (o.val === compareTargetRef ? ' selected' : '') + '>' + escapeHtml(o.label) + '</option>').join('') +
          '</select>' +
          '<button type="button" class="btn btn-xs" id="btnWsvCompareReview">与所选对比</button>' +
        '</div>' +
        '<div class="eds-ins-actions">' +
          '<button type="button" class="btn btn-xs" id="btnWsvInsTagCommit">打发布标签</button>' +
          '<button type="button" class="btn btn-xs" id="btnWsvInsViewAnalytics">在趋势中查看</button>' +
        '</div>';

      const techEntries = [
        { label: '完整提交号', value: cid },
        { label: '父提交', value: Array.isArray(commit.parent_ids) && commit.parent_ids.length > 0 ? commit.parent_ids.join(', ') : '无（初始提交）' },
        { label: '源内容指纹', value: commit.source_sha256 || '' },
        { label: '规范结构指纹', value: commit.canonical_sha256 || '' },
        { label: '工况指纹', value: ledgerRow && ledgerRow.conditions_hash ? ledgerRow.conditions_hash : '' },
      ];

      return EDS.InspectorSection('提交详情', summaryHtml) +
        EDS.InspectorSection('对比与操作', compareHtml) +
        metricsSection +
        EDS.InspectorSection('', EDS.TechDetails('技术详情', techEntries));
    }

    function renderWorkdirInspector(ctx) {
      const isDirty = Boolean(ctx.revision.dirty);
      const boardName = ctx.board.displayName || '未指定板文件';
      const headSha = ctx.revision.sha;
      const revLabel = formatWorkdirRevLabel(ctx, isDirty);
      const bodyHtml =
        '<dl class="eds-ins-kv">' +
          '<dt>当前板卡</dt><dd>' + escapeHtml(boardName) + '</dd>' +
          '<dt>当前版本</dt><dd class="mono">' + escapeHtml(revLabel) + '</dd>' +
          '<dt>修改状态</dt><dd>' + (isDirty ? '<span class="badge warn">有未提交改动</span>' : '<span class="badge ok">与 HEAD 一致</span>') + '</dd>' +
          '<dt>基于提交</dt><dd class="mono">' + escapeHtml(headSha ? shortSha(headSha) : '尚无提交') + '</dd>' +
        '</dl>' +
        '<div class="eds-ins-actions">' +
          '<button type="button" class="btn btn-xs" id="btnWsvInsCommitFromWorkdir"' + (ctx.lock.status !== 'mine' ? ' disabled title="请先签出（加锁）"' : '') + '>提交快照</button>' +
          (headSha ? '<button type="button" class="btn btn-xs" id="btnWsvInsCompareWorkdir">与 HEAD 对比</button>' : '') +
        '</div>';
      return EDS.InspectorSection('当前版本状态', bodyHtml);
    }

    function renderLockInspector(ctx) {
      const lock = ctx.lock || { status: 'unlocked' };
      const rawLock = (vcsGetActiveLockState() || {}).lock || null;
      const statusText = lock.status === 'mine'
        ? (EDS.formatOwnerShort(lock.owner) + ' 持有')
        : (lock.status === 'conflict' ? ('锁定冲突（' + EDS.formatOwnerShort(lock.owner) + '）') : '未加锁');
      const remText = lock.remainingSec > 0 ? ('剩余 ' + EDS.formatDuration(lock.remainingSec)) : '—';

      const bodyHtml =
        '<dl class="eds-ins-kv">' +
          '<dt>锁定状态</dt><dd>' + escapeHtml(statusText) + '</dd>' +
          '<dt>剩余时间</dt><dd class="num">' + escapeHtml(remText) + '</dd>' +
          '<dt>锁定原因</dt><dd>' + escapeHtml(lock.reason || '—') + '</dd>' +
          (rawLock && rawLock.acquired_at_utc ? '<dt>加锁时间</dt><dd class="num">' + escapeHtml(vcsFormatShortTime(rawLock.acquired_at_utc)) + '</dd>' : '') +
        '</dl>' +
        '<div class="eds-ins-actions">' +
          (lock.status === 'mine'
            ? '<button type="button" class="btn btn-xs" id="btnWsvInsReleaseLock">释放锁</button>'
            : (lock.status === 'unlocked'
                ? '<button type="button" class="btn btn-xs" id="btnWsvInsAcquireLock">签出（加锁）</button>'
                : '')) +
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

      return EDS.InspectorSection('板卡独占锁', bodyHtml) +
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

    return {
      title: '版本与锁',
      getSubtitle(ctx) {
        if (!ctx.project.connected) return '未连接工程';
        if (!ctx.project.initialized) return '尚未初始化版本库';
        const cnt = Array.isArray(state.vcs.commits) ? state.vcs.commits.length : 0;
        const br = ctx.revision.branch || 'HEAD';
        return br + ' · ' + cnt + ' 条提交';
      },
      getBadge(ctx) {
        if (ctx.lock && ctx.lock.status === 'conflict') return { text: '锁', level: 'fail' };
        if (ctx.revision && ctx.revision.dirty) return { text: '●', level: 'warn' };
        return null;
      },
      getPrimaryAction(ctx) {
        const v = state.vcs || {};
        if (!ctx.project.connected) return null;
        if (!v.initialized) {
          return {
            label: '初始化版本库',
            busy: Boolean(v.statusBusy),
            busyLabel: '初始化中…',
            onClick: () => vcsInitRepo(),
          };
        }
        if (ctx.lock.status !== 'mine') {
          return {
            label: '签出（加锁）',
            busy: Boolean(v.lockBusy),
            busyLabel: '加锁中…',
            disabled: ctx.lock.status === 'conflict',
            disabledReason: ctx.lock.status === 'conflict'
              ? ('当前由 ' + EDS.formatOwnerShort(ctx.lock.owner) + ' 持有锁')
              : '',
            onClick: () => vcsAcquireLock(),
          };
        }
        if (ctx.revision.dirty) {
          return {
            label: '提交快照',
            busy: Boolean(v.commitBusy),
            busyLabel: '提交中…',
            onClick: () => openComposer('commit'),
          };
        }
        const headCommit = v.headCommit;
        const headVerdict = inferCommitVerdict(headCommit);
        const headCid = headCommit && headCommit.commit_id;
        const headTags = headCid ? (getTagsByCommit()[headCid] || []) : [];
        if (isPassingVerdict(headVerdict) && headTags.length === 0) {
          return {
            label: '打发布标签',
            busy: Boolean(v.commitBusy),
            busyLabel: '创建标签中…',
            title: '当前 HEAD 已通过签核，可创建不可变发布标签',
            onClick: () => openComposer('tag', headCid || 'HEAD'),
          };
        }
        return {
          label: '提交快照',
          busy: Boolean(v.commitBusy),
          busyLabel: '提交中…',
          onClick: () => openComposer('commit'),
        };
      },
      renderSecondaryActions(slotEl, ctx) {
        if (!ctx.project.connected) return;
        const v = state.vcs || {};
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
        mkBtn(v.statusBusy ? '刷新中…' : '刷新', () => vcsRefreshAll({ silent: false }), v.statusBusy, '刷新分支、提交、标签与锁状态');
        if (v.initialized && ctx.lock.status === 'mine') {
          const prim = this.getPrimaryAction(ctx);
          if (prim && prim.label === '打发布标签') {
            mkBtn('提交快照', () => openComposer('commit'), v.commitBusy, '提交当前板卡为新快照');
          } else {
            mkBtn('打发布标签', () => openComposer('tag', 'HEAD'), v.commitBusy, '为当前提交打发布标签');
          }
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
        const v = state.vcs || {};

        if (!ctx.project.connected) {
          panel.innerHTML = EDS.EmptyState({
            title: '尚未连接硬件工程',
            description: '连接本地工程目录与板文件后，即可管理分支、二进制锁、硬件快照与发布标签。',
            actionHtml: '<button type="button" class="btn btn-primary" id="btnWsvEmptyConnect">连接工程…</button>',
          });
          const btn = panel.querySelector('#btnWsvEmptyConnect');
          if (btn) btn.addEventListener('click', () => EDS.openConnectWizard());
          return;
        }

        if (!v.initialized) {
          panel.innerHTML = EDS.EmptyState({
            title: '该工程尚未初始化硬件版本库',
            description: '已连接工程「' + (ctx.project.name || '当前工程') + '」。初始化版本库后将自动追踪快照、独占锁与签核历史记录。',
            actionHtml: '<button type="button" class="btn btn-primary" id="btnWsvEmptyInit"' + (v.statusBusy ? ' disabled' : '') + '>初始化版本库</button>' +
              '<button type="button" class="btn" id="btnWsvEmptyRefresh">重新检测</button>',
          });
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
              title: '尚无硬件快照提交',
              description: '签出（加锁）后点击「提交快照」，保存首版不可变板卡快照。',
              actionHtml: '<button type="button" class="btn btn-primary" id="btnWsvFirstCommit">提交首个快照</button>',
            })
          : '<div class="wsv-graph-canvas">' +
              renderGraphSvg(model) +
              '<div class="wsv-graph-rows">' + renderCommitRowsHtml(model, ctx, sel) + '</div>' +
            '</div>';

        panel.innerHTML =
          '<div class="wsv-root">' +
            renderConflictAlertHtml() +
            renderLockCardHtml(ctx, sel) +
            renderComposerHtml() +
            '<div class="wsv-split">' +
              renderSidebarHtml(model) +
              '<div class="wsv-graph-pane">' +
                '<div class="wsv-graph-header">' +
                  '<span>提交泳道图 · 分支 <strong class="mono">' + escapeHtml(v.branch || 'HEAD') + '</strong></span>' +
                  '<span class="num">' + commitsCount + ' 条提交 · ' + (v.tags ? v.tags.length : 0) + ' 个标签</span>' +
                '</div>' +
                '<div class="wsv-graph-scroll">' + graphBodyHtml + '</div>' +
              '</div>' +
            '</div>' +
          '</div>';

        // Bind events
        const btnDismiss = panel.querySelector('#btnWsvDismissAlert');
        if (btnDismiss) {
          btnDismiss.addEventListener('click', () => {
            state.vcs.conflictAlert = null;
            Router.refreshActive();
          });
        }

        const lockCard = panel.querySelector('#wsvLockCard');
        if (lockCard) {
          lockCard.addEventListener('click', (ev) => {
            if (ev.target && ev.target.closest('button, select, label')) return;
            AppStore.select({ ws: 'versions', kind: 'lock', id: 'active-lock', label: '板卡独占锁' });
            Router.refreshActive();
          });
        }
        const ttlSel = panel.querySelector('#wsvLockTtlSelect');
        if (ttlSel) {
          ttlSel.addEventListener('change', () => {
            const v = Number(ttlSel.value);
            if (Number.isFinite(v) && v >= 60) state.vcs.lockTtlSeconds = v;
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

        // Composer events
        const btnCancelComp = panel.querySelector('#btnWsvCancelComposer');
        if (btnCancelComp) {
          btnCancelComp.addEventListener('click', () => {
            composerMode = null;
            Router.refreshActive();
          });
        }
        const commitInput = panel.querySelector('#wsvCommitMsgInput');
        if (commitInput) {
          commitInput.addEventListener('input', () => { state.vcs.commitMsg = commitInput.value; });
          commitInput.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter') {
              ev.preventDefault();
              const btn = panel.querySelector('#btnWsvSubmitCommit');
              if (btn) btn.click();
            }
          });
        }
        const btnSubCommit = panel.querySelector('#btnWsvSubmitCommit');
        if (btnSubCommit) {
          btnSubCommit.addEventListener('click', async () => {
            const msg = commitInput ? commitInput.value.trim() : '';
            state.vcs.commitMsg = msg;
            if (!msg) {
              showBanner('请输入本次快照的提交说明。', 'warn');
              if (commitInput) commitInput.focus();
              return;
            }
            composerMode = null;
            await vcsCommitSnapshot(msg);
          });
        }

        const tagInput = panel.querySelector('#wsvTagNameInput');
        if (tagInput) tagInput.addEventListener('input', () => { state.vcs.tagName = tagInput.value; });
        const chkGate = panel.querySelector('#chkWsvTagGate');
        if (chkGate) {
          chkGate.addEventListener('change', () => {
            state.vcs.tagRequireChecks = chkGate.checked;
            Router.refreshActive();
          });
        }
        const gateTgtSel = panel.querySelector('#wsvTagGateTarget');
        if (gateTgtSel) {
          gateTgtSel.addEventListener('change', () => {
            state.vcs.tagGateTarget = gateTgtSel.value || '';
          });
        }
        const chkWaiv = panel.querySelector('#chkWsvTagWaiver');
        if (chkWaiv) {
          chkWaiv.addEventListener('change', () => {
            state.vcs.tagUseWaiver = chkWaiv.checked;
            Router.refreshActive();
          });
        }
        const waivBy = panel.querySelector('#wsvTagWaiverBy');
        if (waivBy) waivBy.addEventListener('input', () => { state.vcs.tagWaiverBy = waivBy.value; });
        const waivReason = panel.querySelector('#wsvTagWaiverReason');
        if (waivReason) waivReason.addEventListener('input', () => { state.vcs.tagWaiverReason = waivReason.value; });
        const btnSubTag = panel.querySelector('#btnWsvSubmitTag');
        if (btnSubTag) {
          btnSubTag.addEventListener('click', async () => {
            const name = tagInput ? tagInput.value.trim() : '';
            state.vcs.tagName = name;
            if (!name) {
              showBanner('请输入发布标签名称（如 v1.1.0）。', 'warn');
              if (tagInput) tagInput.focus();
              return;
            }
            composerMode = null;
            await vcsCreateReleaseTag({
              name,
              ref: tagTargetRef || 'HEAD',
              requireChecks: state.vcs.tagRequireChecks,
              gateTarget: state.vcs.tagGateTarget || '',
              useWaiver: state.vcs.tagUseWaiver,
              waiverBy: state.vcs.tagWaiverBy,
              waiverReason: state.vcs.tagWaiverReason,
            });
          });
        }

        const brInput = panel.querySelector('#wsvBranchNameInput');
        if (brInput) {
          brInput.addEventListener('input', () => { state.vcs.newBranchName = brInput.value; });
          brInput.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter') {
              ev.preventDefault();
              const btn = panel.querySelector('#btnWsvSubmitBranch');
              if (btn) btn.click();
            }
          });
        }
        const btnSubBr = panel.querySelector('#btnWsvSubmitBranch');
        if (btnSubBr) {
          btnSubBr.addEventListener('click', async () => {
            const nm = brInput ? brInput.value.trim() : '';
            state.vcs.newBranchName = nm;
            if (!nm) {
              showBanner('请输入新分支名称。', 'warn');
              if (brInput) brInput.focus();
              return;
            }
            composerMode = null;
            await vcsCreateBranch(nm);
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

        panel.querySelectorAll('.wsv-ref-item[data-cid]').forEach((el) => {
          el.addEventListener('click', () => {
            const cid = el.getAttribute('data-cid');
            if (cid) {
              selectCommitById(cid);
              Router.refreshActive();
            }
          });
        });

        panel.querySelectorAll('.wsv-ref-item[data-tag-cid]').forEach((el) => {
          el.addEventListener('click', () => {
            const cid = el.getAttribute('data-tag-cid');
            if (cid) {
              selectCommitById(cid);
              Router.refreshActive();
            }
          });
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
        if (!sel || sel.ws !== 'versions') return '';
        if (sel.kind === 'lock') return renderLockInspector(ctx);
        if (sel.kind === 'workdir') return renderWorkdirInspector(ctx);
        if (sel.kind === 'commit' && sel.item) return renderCommitInspector(sel.item, ctx);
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
            state.vcs.diffBaseRef = baseRef;
            state.vcs.diffHeadRef = headRef;
            AppStore.refresh();
            Router.navigate('review', { baseRef, headRef });
            vcsRunDiff({ baseRef, headRef });
          });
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
            state.vcs.diffBaseRef = baseRef;
            state.vcs.diffHeadRef = headRef;
            AppStore.refresh();
            Router.navigate('review', { baseRef, headRef });
            vcsRunDiff({ baseRef, headRef });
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
