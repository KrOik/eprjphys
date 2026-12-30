  // ===== Sign-off 3D Entity Collision & Model Coverage Verification =====
  const WsSignoff3d = (() => {
    const COLLISION3D_STRICT_CODES = new Set(['NO_3D_MODEL', 'TOUCH', 'HEIGHT', 'OUT_OF_BOARD', 'UNMAPPED']);
    let collision3dGen = 0;
    let collision3dController = null;
    let collision3dBoardKey = null;
    let collision3dStartedAt = 0;
    let collision3dTickTimer = null;
    let collision3dProgressHost = null;
    let cachedHostMesh = null;
    let activeDeps = null;

    function resolveDeps(deps) {
      if (deps && typeof deps === 'object') {
        activeDeps = deps;
        return deps;
      }
      if (activeDeps) return activeDeps;
      return {
        state: typeof state !== 'undefined' ? state : { vcs: {} },
        ui: {
          collision3dBusy: false,
          collision3dResult: null,
          collision3dError: null,
          collision3dStrict: false,
          collision3dFilter: 'all',
          collision3dCollapsed: false,
        },
        AppStore: typeof AppStore !== 'undefined' ? AppStore : { selection: null, select() {} },
        EDS: typeof EDS !== 'undefined' ? EDS : {},
        Router: typeof Router !== 'undefined' ? Router : { updateToolbar() {}, refreshActive() {} },
        ProgressiveRunner: typeof ProgressiveRunner !== 'undefined' ? ProgressiveRunner : null,
        EpTelemetry: typeof EpTelemetry !== 'undefined' ? EpTelemetry : null,
        bridgeRequest: typeof bridgeRequest !== 'undefined' ? bridgeRequest : null,
        showBanner: typeof showBanner === 'function' ? showBanner : () => {},
        showErrorBanner: typeof showErrorBanner === 'function' ? showErrorBanner : () => {},
        normalizeError: typeof normalizeError === 'function' ? normalizeError : null,
        hasEda: typeof hasEda === 'function' ? hasEda : () => false,
        collectHost3DMeshForCollision: typeof collectHost3DMeshForCollision === 'function' ? collectHost3DMeshForCollision : null,
        escapeHtml: typeof escapeHtml === 'function' ? escapeHtml : String,
        edsNum: typeof edsNum === 'function' ? edsNum : (v) => (v != null && v !== '' && typeof v !== 'boolean' && Number.isFinite(Number(v)) ? Number(v) : null),
      };
    }

    function normalizeCollision3DError(err, d) {
      if (err && typeof err === 'object' && typeof err.title === 'string' && typeof err.message === 'string' && 'detail' in err) {
        return err;
      }
      if (typeof d.normalizeError === 'function') {
        return d.normalizeError(err, '3D 实体干涉核验失败');
      }
      const raw = String((err && (err.user_message || err.message)) || err || '').trim();
      return {
        title: '3D 实体干涉核验失败',
        message: raw || '3D 实体干涉核验未能完成，请重试。',
        hints: [],
        detail: raw && err && err.technical_detail ? String(err.technical_detail) : '',
        code: (err && (err.error_code || err.code)) || '',
        level: 'err',
      };
    }

    function boardKeyOf(st) {
      return JSON.stringify({
        t: (st && st.boardToken) || null,
        rev: st?.canvasRevision ?? null,
        dirty: Boolean(st?.boardDirty),
        p: (st && st.vcs && st.vcs.boardPath) || null,
        f: (st && st.filename) || null,
      });
    }

    function stopCollision3DTick() {
      if (collision3dTickTimer !== null) {
        clearInterval(collision3dTickTimer);
        collision3dTickTimer = null;
      }
    }

    function abortPending(deps) {
      const d = resolveDeps(deps);
      collision3dGen += 1;
      stopCollision3DTick();
      collision3dStartedAt = 0;
      if (collision3dController) {
        try { collision3dController.abort(); } catch (_e) { /* ignore */ }
        collision3dController = null;
      }
      if (d.ui) d.ui.collision3dBusy = false;
    }

    function cancelCollision3DCheck(deps) {
      const d = resolveDeps(deps);
      if (!d.ui?.collision3dBusy && !collision3dController) return false;
      abortPending(d);
      if (d.ui) d.ui.collision3dError = null;
      d.Router?.updateToolbar?.();
      d.Router?.refreshActive?.();
      d.showBanner?.('已取消 3D 实体干涉核验。', 'info');
      return true;
    }

    function paintCollision3DProgress(panel, deps) {
      const d = resolveDeps(deps);
      const ui = d.ui || {};
      const host = panel && typeof panel.querySelector === 'function'
        ? panel.querySelector('[data-c3d-progress]')
        : collision3dProgressHost;
      if (host) collision3dProgressHost = host;
      if (!host || (host.isConnected === false)) {
        if (!ui.collision3dBusy) stopCollision3DTick();
        return;
      }
      if (!ui.collision3dBusy) {
        stopCollision3DTick();
        if (d.ProgressiveRunner && typeof d.ProgressiveRunner.paint === 'function') {
          d.ProgressiveRunner.paint(host, null);
        }
        return;
      }
      const elapsedMs = collision3dStartedAt > 0 ? Math.max(0, Date.now() - collision3dStartedAt) : 0;
      const pct = Math.min(95, Math.max(8, Math.round(10 + 85 * (1 - Math.exp(-elapsedMs / 15000)))));
      if (d.ProgressiveRunner && typeof d.ProgressiveRunner.paint === 'function') {
        d.ProgressiveRunner.paint(host, {
          state: 'running',
          current_label_zh: '3D 实体干涉核验',
          current_detail_zh: '正在采集 3D 模型网格并执行三维几何求交…',
          percent: pct,
          elapsed_ms: elapsedMs,
          eta_ms: null,
        }, {
          onCancel: () => cancelCollision3DCheck(d),
        });
      }
      if (collision3dTickTimer === null) {
        collision3dTickTimer = setInterval(() => {
          if (!d.ui?.collision3dBusy || !collision3dProgressHost || collision3dProgressHost.isConnected === false) {
            stopCollision3DTick();
            return;
          }
          paintCollision3DProgress(null, d);
        }, 1000);
      }
    }

    function resetForBoardChange(deps) {
      const d = resolveDeps(deps);
      const nextKey = boardKeyOf(d.state);
      if (collision3dBoardKey != null && collision3dBoardKey !== nextKey) {
        abortPending(d);
        cachedHostMesh = null;
        if (d.ui) {
          d.ui.collision3dResult = null;
          d.ui.collision3dError = null;
          d.ui.collision3dFilter = 'all';
        }
      }
      collision3dBoardKey = nextKey;
    }

    function classifyCollision3DCategory(f) {
      const m = f && f.metrics && typeof f.metrics === 'object' ? f.metrics : null;
      if (m && m.category && ['overlap', 'contact', 'missing_model', 'unmapped'].includes(String(m.category))) {
        return String(m.category);
      }
      const code = String((f && (f.code || f.rule_id)) || '').toUpperCase().replace(/^COLLISION3D_/, '');
      if (code === 'INTERSECTION') return 'overlap';
      if (code === 'NO_3D_MODEL') return 'missing_model';
      if (code === 'UNMAPPED') return 'unmapped';
      return 'contact'; // TOUCH, HEIGHT, OUT_OF_BOARD
    }

    function normalizeCollision3DFinding(f, idx, deps, opts) {
      const d = resolveDeps(deps);
      const numFn = d.edsNum;
      const r = f && typeof f === 'object' ? f : {};
      const m = r.metrics && typeof r.metrics === 'object' ? r.metrics : {};
      const isWaived = Boolean((opts && opts.waived) || r._waived || r.waived_by);
      const rowKey = isWaived ? ('w_' + idx) : String(idx);
      const code = String(r.code || r.rule_id || 'COLLISION3D').toUpperCase().replace(/^COLLISION3D_/, '');
      const category = classifyCollision3DCategory(r);
      const refs = typeof d.extractFindingRefdesList === 'function'
        ? d.extractFindingRefdesList(r)
        : (Array.isArray(r.refs) ? r.refs.map(String).filter(Boolean) : []);
      const coords = typeof d.extractFindingCoordsMm === 'function'
        ? d.extractFindingCoordsMm(r)
        : (Array.isArray(r.location_mm) && r.location_mm.length >= 2 && numFn(r.location_mm[0]) != null && numFn(r.location_mm[1]) != null
            ? [Number(r.location_mm[0]), Number(r.location_mm[1])]
            : null);
      const loc3 = Array.isArray(r.location_mm) && r.location_mm.length >= 3 && numFn(r.location_mm[2]) != null
        ? Number(r.location_mm[2])
        : (numFn(m.z_mm) != null ? Number(m.z_mm) : null);
      const coordText = coords
        ? ('(' + coords[0].toFixed(2) + ', ' + coords[1].toFixed(2) + (loc3 != null ? (', ' + loc3.toFixed(2)) : '') + ' mm)')
        : '';

      const catTitles = {
        overlap: '实体交叠干涉',
        contact: '安全间距/接触告警',
        missing_model: '3D 模型缺失/未绑定',
        unmapped: '未归属实体',
      };
      const codeTitles = {
        INTERSECTION: '三维实体交叠穿透',
        TOUCH: '三维表面零间隙接触',
        HEIGHT: m.kind === 'sink' ? '器件三维模型下沉侵入板面' : '器件三维模型悬空浮高',
        OUT_OF_BOARD: '器件三维外壳超出板边',
        NO_3D_MODEL: m.reason === 'not-exported' ? '已绑 3D 模型未导出实体' : '器件未绑定 3D 模型',
        UNMAPPED: '独立未归属 3D 实体网格',
      };
      const titleZh = codeTitles[code] || catTitles[category] || code;
      let msgZh = String(m.message_zh || '').trim();
      if (!msgZh) {
        const rawMsg = String(r.message || r.headline || '').trim();
        if (/[\u4e00-\u9fff]/.test(rawMsg)) {
          msgZh = rawMsg;
        } else if (code === 'INTERSECTION') {
          const vol = numFn(m.shared_volume_mm3);
          msgZh = '器件 ' + (refs.join(' 与 ') || '实体') + ' 发生三维实体交叠穿透' +
            (coordText ? ('，位置 ' + coordText) : '') +
            (vol != null ? ('，共享干涉体积约 ' + vol.toFixed(4) + ' mm³') : '') + '。';
        } else if (code === 'TOUCH') {
          msgZh = '器件 ' + (refs.join(' 与 ') || '实体') + ' 三维外壳表面接触或装配间隙不足' +
            (coordText ? ('，位置 ' + coordText) : '') + '。';
        } else if (code === 'HEIGHT') {
          const clr = numFn(m.clearance_mm);
          msgZh = '器件 ' + (refs[0] || '') + (m.kind === 'sink'
            ? (' 下沉侵入板面 ' + (clr != null ? Math.abs(clr).toFixed(3) + ' mm' : ''))
            : (' 悬空浮高 ' + (clr != null ? clr.toFixed(3) + ' mm' : ''))) +
            (coordText ? ('，位置 ' + coordText) : '') + '。';
        } else if (code === 'OUT_OF_BOARD') {
          const ov = numFn(m.overhang_mm);
          msgZh = '器件 ' + (refs[0] || '') + ' 三维外壳超出板框边界' +
            (ov != null ? (' ' + ov.toFixed(3) + ' mm') : '') +
            (coordText ? ('，位置 ' + coordText) : '') + '。';
        } else if (code === 'NO_3D_MODEL') {
          msgZh = '器件 ' + (refs[0] || '') + (m.reason === 'not-exported'
            ? ' 已登记 3D 模型标识，但导出网格中未找到对应实体'
            : ' 未绑定 3D 模型，未纳入三维干涉覆盖') +
            (coordText ? ('（坐标 ' + coordText + '）') : '') + '。';
        } else if (code === 'UNMAPPED') {
          const sid = m.solid_id != null ? ('#' + m.solid_id) : '';
          msgZh = '独立 3D 实体网格 ' + sid + ' 未能归属到任何已贴装器件' +
            (coordText ? ('（中心 ' + coordText + '）') : '') + '。';
        } else {
          msgZh = rawMsg || titleZh;
        }
      }
      const fixZh = String(m.fix_zh || r.fix_hint || (/[\u4e00-\u9fff]/.test(String(r.fix || '')) ? r.fix : '') || '').trim();
      const sev = String(r.severity || 'warning').toLowerCase();
      return Object.assign({}, r, {
        _fid: r._fid || ((isWaived ? 'c3d_w_' : 'c3d_') + idx + '_' + code),
        _c3dIdx: rowKey,
        _waived: isWaived,
        waived_by: r.waived_by || undefined,
        _category: category,
        _categoryLabelZh: catTitles[category] || category,
        code,
        rule_id: 'COLLISION3D_' + code,
        rule_name: code + ' · ' + titleZh,
        titleZh,
        headline: msgZh,
        displayMessage: msgZh,
        coordText,
        x_mm: coords ? coords[0] : null,
        y_mm: coords ? coords[1] : null,
        refdes: refs.join(','),
        refdes_list: refs,
        fix_hint: fixZh || r.fix || undefined,
        blocks_signoff: isWaived ? false : sev === 'error',
        blocking_reason: isWaived ? 'waived' : (sev === 'error' ? 'severity_error' : 'severity_below_error'),
      });
    }

    function summarizeCollision3D(res, deps) {
      const d = resolveDeps(deps);
      const numFn = d.edsNum;
      const r = res && typeof res === 'object' ? res : {};
      const sum = r.summary && typeof r.summary === 'object' ? r.summary : {};
      const rawFindings = Array.isArray(r.findings) ? r.findings : [];
      const rawWaived = Array.isArray(r.waived_findings) ? r.waived_findings : [];
      const normalized = rawFindings.map((f, idx) => normalizeCollision3DFinding(f, idx, d, { waived: false }));
      const waivedNormalized = rawWaived.map((f, idx) => normalizeCollision3DFinding(f, idx, d, { waived: true }));
      const waivedCount = waivedNormalized.length || (numFn(r.waived_count) != null ? Number(r.waived_count) : 0);
      const buckets = {
        overlap: normalized.filter((f) => f._category === 'overlap'),
        contact: normalized.filter((f) => f._category === 'contact'),
        missing_model: normalized.filter((f) => f._category === 'missing_model'),
        unmapped: normalized.filter((f) => f._category === 'unmapped'),
      };
      const cc = (r.category_counts && typeof r.category_counts === 'object')
        ? r.category_counts
        : (sum.category_counts && typeof sum.category_counts === 'object' ? sum.category_counts : null);

      const overlapCount = buckets.overlap.length || (cc && numFn(cc.overlap) != null ? Number(cc.overlap) : 0);
      const contactCount = buckets.contact.length || (cc && numFn(cc.contact) != null ? Number(cc.contact) : 0);
      const missingRefsTotal = (Array.isArray(r.missing_model_refs) ? r.missing_model_refs.length : 0)
        + (Array.isArray(r.not_exported_refs) ? r.not_exported_refs.length : 0);
      const missingModelCount = buckets.missing_model.length
        || (cc && numFn(cc.missing_model) != null ? Number(cc.missing_model) : missingRefsTotal);
      const unmappedCount = buckets.unmapped.length
        || (cc && numFn(cc.unmapped) != null
            ? Number(cc.unmapped)
            : (Array.isArray(r.unmapped_solid_ids) ? r.unmapped_solid_ids.length : (numFn(sum.unmapped_solids) || 0)));

      const noModelSubCount = Array.isArray(r.missing_model_refs)
        ? r.missing_model_refs.length
        : (numFn(sum.missing_no_model) != null
            ? Number(sum.missing_no_model)
            : buckets.missing_model.filter((f) => f.metrics && f.metrics.reason === 'no-model').length);
      const notExportedSubCount = Array.isArray(r.not_exported_refs)
        ? r.not_exported_refs.length
        : (numFn(sum.missing_not_exported) != null
            ? Number(sum.missing_not_exported)
            : buckets.missing_model.filter((f) => f.metrics && f.metrics.reason === 'not-exported').length);

      const covRaw = numFn(r.coverage_ratio != null ? r.coverage_ratio : sum.coverage_ratio);
      const totalComps = numFn(r.total_components != null ? r.total_components : sum.components);
      const coveredComps = numFn(r.covered_components != null ? r.covered_components : sum.matched);
      let covPctNum = covRaw != null
        ? Math.round(covRaw <= 1 ? covRaw * 100 : covRaw)
        : (totalComps != null && totalComps > 0 && coveredComps != null
            ? Math.round((coveredComps / totalComps) * 100)
            : null);
      if (covPctNum != null) covPctNum = Math.max(0, Math.min(100, covPctNum));
      const fullCoverage = totalComps > 0 && coveredComps === totalComps &&
        (covRaw == null || covRaw === 1 || covRaw === 100);
      const covPctText = !fullCoverage && covPctNum === 100 ? '未确认全覆盖' :
        covPctNum != null ? (covPctNum + '%') : '—';

      const labels = {
        overlap: '实体交叠干涉 ' + overlapCount + ' 项',
        contact: '安全间距/接触告警 ' + contactCount + ' 项',
        missing_model: '3D 模型缺失/未绑定 ' + missingModelCount + ' 项（模型覆盖率 ' + covPctText + '）',
        unmapped: '未归属实体 ' + unmappedCount + ' 个',
      };
      return {
        normalized,
        waivedNormalized,
        waivedCount,
        buckets,
        overlapCount,
        contactCount,
        missingModelCount,
        unmappedCount,
        noModelSubCount,
        notExportedSubCount,
        totalComps,
        coveredComps,
        fullCoverage,
        covPctNum,
        covPctText,
        labels,
      };
    }

    function syncSelected3DFinding(stats, d) {
      const sel = d.AppStore && d.AppStore.selection;
      if (!sel || sel.ws !== 'signoff' || sel.kind !== 'check_finding' || !sel.item) return;
      const prev = sel.item;
      if (!String(prev._fid || '').startsWith('c3d_')) return;
      const all = stats.normalized.concat(stats.waivedNormalized);
      const match = all.find((it) => it._fid === prev._fid)
        || all.find((it) => it.rule_id === prev.rule_id && String(it.refdes || '') === String(prev.refdes || ''));
      if (match) {
        const buildLabel = typeof d.buildFindingLocateLabel === 'function'
          ? d.buildFindingLocateLabel
          : (norm) => norm.rule_name || norm.code || '';
        d.AppStore?.select?.({ ws: 'signoff', kind: 'check_finding', id: match._fid, item: match, label: buildLabel(match, match.refdes_list || []) });
      }
    }

    async function runCollision3DCheck(deps, opts) {
      const d = resolveDeps(deps);
      const st = d.state || {};
      const ui = d.ui || {};
      const reqBoardKey = boardKeyOf(st);
      const force = Boolean(opts && opts.force);
      if (ui.collision3dBusy) {
        if (!force && collision3dBoardKey === reqBoardKey) return;
        abortPending(d);
      }
      const hasBoard = Boolean(st.boardToken || String((st.vcs && st.vcs.boardPath) || st.filename || '').trim());
      const inEda = typeof d.hasEda === 'function' && d.hasEda();
      if (!hasBoard && !inEda) {
        if (d.EDS && typeof d.EDS.openConnectWizard === 'function') d.EDS.openConnectWizard();
        return;
      }
      if (typeof d.bridgeRequest !== 'function') return;

      const reqGen = ++collision3dGen;
      const reqBoardToken = st.boardToken || null;
      const controller = typeof AbortController === 'function' ? new AbortController() : null;
      collision3dController = controller;
      collision3dBoardKey = reqBoardKey;

      const isCurrent = () => (
        reqGen === collision3dGen
        && ((d.state && d.state.boardToken) || null) === reqBoardToken
        && boardKeyOf(d.state) === reqBoardKey
        && (!controller || !controller.signal.aborted)
      );

      ui.collision3dBusy = true;
      ui.collision3dResult = null;
      ui.collision3dError = null;
      ui.collision3dFilter = 'all';
      ui.collision3dCollapsed = false;
      const t0 = Date.now();
      collision3dStartedAt = t0;
      d.Router?.updateToolbar?.();
      d.Router?.refreshActive?.();
      if (d.EpTelemetry && typeof d.EpTelemetry.track === 'function') {
        d.EpTelemetry.track('signoff.collision3d_run', {
          ws: 'signoff',
          strict: Boolean(ui.collision3dStrict),
          in_eda: Boolean(inEda),
        }, { status: 'ok' });
      }
      try {
        const body = { strict: Boolean(ui.collision3dStrict) };
        if (st.boardToken) {
          body.board_ref = st.boardToken;
        } else if (st.vcs && st.vcs.boardPath) {
          body.board_path = st.vcs.boardPath;
        }
        if (st.vcs && st.vcs.repoRoot) {
          body.repo_root = st.vcs.repoRoot;
        }
        if (st.vcs && st.vcs.manifestPath) {
          body.manifest_path = st.vcs.manifestPath;
        }
        if (inEda) {
          const reuseMesh = Boolean(opts && opts.reuseMesh);
          let hostMesh = null;
          if (reuseMesh && cachedHostMesh && cachedHostMesh.boardKey === reqBoardKey && !st.boardDirty) {
            hostMesh = cachedHostMesh.mesh;
          } else {
            hostMesh = await d.collectHost3DMeshForCollision?.();
            if (!isCurrent()) return;
            // Never substitute an unverified project cache for a failed live export.
            if (!hostMesh?.ok || !(hostMesh.obj_zip_base64 || hostMesh.obj_text)) {
              throw new Error(hostMesh?.message || '未取得活动 PCB 的原生器件网格，无法核验干涉。请检查嘉立创版本与模型绑定。');
            }
            cachedHostMesh = { boardKey: reqBoardKey, mesh: hostMesh };
          }
          if (hostMesh.obj_zip_base64) body.obj_zip_base64 = hostMesh.obj_zip_base64;
          else body.obj_text = hostMesh.obj_text;
          if (Array.isArray(hostMesh.eda_components) && hostMesh.eda_components.length > 0) {
            body.eda_components = hostMesh.eda_components;
          }
        }
        if (!isCurrent()) return;
        const reqOpts = controller ? { timeoutMs: 120000, signal: controller.signal } : { timeoutMs: 120000 };
        const resp = await d.bridgeRequest('/api/v1/gate/collision', 'POST', body, reqOpts);
        if (!isCurrent()) return;
        // Older summary responses omit mesh counts, but still identify covered
        // components and findings. An explicit empty mesh is never a valid pass.
        const summary = resp?.covered_components > 0 || resp?.findings?.length > 0 || resp?.waived_findings?.length > 0;
        if (resp?.ok !== true || !(resp.face_count == null ? summary : resp.face_count > 0) ||
          !(resp.solids_count == null ? summary : resp.solids_count > 0)) {
          throw new Error(resp?.message || '未读取到可用的器件实体，无法核验干涉。');
        }
        ui.collision3dResult = resp;
        const stats = summarizeCollision3D(ui.collision3dResult, d);
        syncSelected3DFinding(stats, d);
        const errCnt = stats.normalized.filter((x) => String(x.severity || '').toLowerCase() === 'error').length;
        if (d.EpTelemetry && typeof d.EpTelemetry.track === 'function') {
          d.EpTelemetry.track('signoff.collision3d_done', {
            ws: 'signoff',
            finding_count: stats.normalized.length,
            error_count: errCnt,
            overlap_count: stats.overlapCount,
            contact_count: stats.contactCount,
            missing_model_count: stats.missingModelCount,
            unmapped_count: stats.unmappedCount,
          }, { status: errCnt > 0 ? 'warn' : 'ok', duration_ms: Date.now() - t0 });
        }
        const breakdownSummary = [
          stats.labels.overlap,
          stats.labels.contact,
          stats.labels.missing_model,
          stats.labels.unmapped,
        ].join(' · ');
        if (stats.overlapCount > 0 || errCnt > 0 || resp.verdict_status === 'fail') {
          d.showBanner?.('3D 实体干涉核验完成：' + breakdownSummary + '。点击条目可在画布定位。', 'warn');
        } else if (stats.contactCount > 0 || stats.missingModelCount > 0 || stats.unmappedCount > 0 ||
          resp.verdict_status !== 'pass' || !stats.fullCoverage) {
          d.showBanner?.('3D 实体干涉核验完成（未发现硬穿透）：' + breakdownSummary + '。', 'info');
        } else {
          d.showBanner?.('3D 实体干涉核验通过：' + breakdownSummary + '。', 'ok');
        }
      } catch (err) {
        if (!isCurrent() || (err && (err.cancelled || err.canceled || err.name === 'AbortError'))) return;
        const normErr = normalizeCollision3DError(err, d);
        if (normErr && normErr.code === 'CANCELLED') return;
        ui.collision3dError = normErr;
        if (d.EpTelemetry && typeof d.EpTelemetry.track === 'function') {
          d.EpTelemetry.track('signoff.collision3d_done', { ws: 'signoff' }, { status: 'error', duration_ms: Date.now() - t0 });
        }
        d.showErrorBanner?.(err, '3D 实体干涉核验失败');
      } finally {
        if (reqGen === collision3dGen) {
          stopCollision3DTick();
          collision3dStartedAt = 0;
          ui.collision3dBusy = false;
          if (collision3dController === controller) collision3dController = null;
          d.Router?.updateToolbar?.();
          d.Router?.refreshActive?.();
        }
      }
    }

    function renderCollision3DRow(norm, deps) {
      const d = resolveDeps(deps);
      const esc = d.escapeHtml;
      const ui = d.ui || {};
      const isWaived = Boolean(norm._waived);
      const sev = String(norm.severity || 'warning').toLowerCase();
      const strictPromoted = !isWaived && Boolean(ui.collision3dStrict) && COLLISION3D_STRICT_CODES.has(String(norm.code || '').toUpperCase());
      const isErr = !isWaived && (sev === 'error' || strictPromoted);
      const rowCls = isWaived ? 'is-waived' : (isErr ? 'is-blocker' : 'is-warn');
      const badgeLvl = isWaived ? 'waived' : (isErr ? 'fail' : 'warn');
      const badgeLabel = isWaived ? '已豁免' : (isErr ? '阻断' : '警告');
      const isSel = Boolean(d.AppStore && d.AppStore.selection && d.AppStore.selection.ws === 'signoff' && d.AppStore.selection.id === norm._fid);
      const refs = norm.refdes_list || [];
      const refText = refs.length > 0 ? refs.join(' ↔ ') : '';
      const expText = isWaived && norm.waived_by && norm.waived_by.expires_on
        ? ('到期 ' + norm.waived_by.expires_on)
        : '';
      const canLoc = typeof d.canCrossProbeFinding === 'function' ? d.canCrossProbeFinding(norm) : false;
      const locBtn = canLoc
        ? '<button type="button" class="btn btn-xs so-c3d-locate-btn" data-c3d-idx="' + esc(String(norm._c3dIdx)) + '">画布定位</button>'
        : '';
      return '<div class="so-finding-row ' + rowCls + (isSel ? ' selected' : '') + '" data-c3d-idx="' + esc(String(norm._c3dIdx)) + '" data-fid="' + esc(norm._fid) + '" tabindex="0" role="button">' +
        '<div class="so-finding-head">' +
          '<div class="so-finding-title">' +
            d.EDS.VerdictBadge(badgeLvl, { label: badgeLabel }) +
            '<span class="so-finding-rule mono">' + esc(norm.code) + '</span>' +
            '<span>' + esc(norm.titleZh || norm._categoryLabelZh) + '</span>' +
            (refText ? '<span class="so-verdict-chip mono">' + esc(refText) + '</span>' : '') +
            (norm.coordText ? '<span class="so-verdict-chip mono">' + esc(norm.coordText) + '</span>' : '') +
            (expText ? '<span class="so-verdict-chip mono">' + esc(expText) + '</span>' : '') +
          '</div>' +
          '<span class="so-finding-links">' + locBtn + '</span>' +
        '</div>' +
        '<div class="so-finding-msg">' + esc(norm.displayMessage) + '</div>' +
      '</div>';
    }

    function renderCollision3DSection(deps) {
      const d = resolveDeps(deps);
      resetForBoardChange(d);
      const ui = d.ui || {};
      const esc = d.escapeHtml;
      if (!ui.collision3dResult && !ui.collision3dError && !ui.collision3dBusy) return '';
      if (ui.collision3dBusy && !ui.collision3dResult) {
        return '<section class="so-section" id="soCollision3dSection">' +
          '<div class="so-section-head">' +
            '<h3 class="so-section-title">3D 实体干涉核验</h3>' +
          '</div>' +
          '<div class="prog-bar" id="soCollision3dProgress" data-c3d-progress></div>' +
        '</section>';
      }
      if (ui.collision3dError && !ui.collision3dResult) {
        const errObj = normalizeCollision3DError(ui.collision3dError, d);
        /** @type {Array<{ id?: string, label: string, primary?: boolean, dataAction?: string }>} */
        const actions = [
          { id: 'btnSoCollision3dRetry', label: '重试 3D 核验', primary: true, dataAction: 'retry-3d' },
        ];
        if (errObj.code === 'NO_OPEN_PROJECT') {
          actions.push({ label: '连接工程', primary: false, dataAction: 'connect' });
        } else if (errObj.code === 'CONNECTION_FAILED') {
          actions.push({ label: '检查引擎状态', primary: false, dataAction: 'engine' });
        }
        const errorCardHtml = d.EDS && typeof d.EDS.ErrorState === 'function'
          ? d.EDS.ErrorState(errObj, { compact: true, actions })
          : '<div class="so-finding-msg">' + esc(errObj.message || errObj.title) +
              ' <button type="button" class="btn btn-xs btn-primary" id="btnSoCollision3dRetry" data-error-action="retry-3d">重试 3D 核验</button></div>';
        return '<section class="so-section" id="soCollision3dSection">' +
          '<div class="so-section-head">' +
            '<h3 class="so-section-title">3D 实体干涉核验</h3>' +
            (d.EDS && typeof d.EDS.VerdictBadge === 'function' ? d.EDS.VerdictBadge('error', { label: '核验未完成' }) : '') +
          '</div>' +
          errorCardHtml +
        '</section>';
      }
      const res = ui.collision3dResult || {};
      const stats = summarizeCollision3D(res, d);
      const errCnt = stats.normalized.filter((f) =>
        String(f.severity || '').toLowerCase() === 'error'
        || (Boolean(ui.collision3dStrict) && COLLISION3D_STRICT_CODES.has(String(f.code || '').toUpperCase()))
      ).length;
      const hasAnyWarn = stats.contactCount > 0 || stats.missingModelCount > 0 || stats.unmappedCount > 0;
      const strictFail = (Boolean(ui.collision3dStrict) && hasAnyWarn) || res.verdict_status === 'fail';
      const hasWaived = stats.waivedCount > 0 || res.verdict_status === 'waived';
      const partial = stats.missingModelCount > 0 || stats.unmappedCount > 0 ||
        (res.verdict_status !== 'pass' && res.verdict_status !== 'waived') || !stats.fullCoverage;
      const verdictLvl = stats.overlapCount > 0
        ? 'fail'
        : ((errCnt > 0 || strictFail)
            ? 'fail'
            : (hasWaived
                ? 'waived'
                : (partial
                    ? 'conditional'
                    : (hasAnyWarn ? 'warn' : 'full'))));
      const verdictLabel = stats.overlapCount > 0
        ? '存在实体干涉'
        : ((errCnt > 0 || strictFail)
            ? '严格模式未通过'
            : (hasWaived
                ? '已豁免通过'
                : (partial
                    ? (stats.missingModelCount > 0 && stats.coveredComps > 0
                        ? '有条件通过（模型未全覆盖）' : '仅检查已匹配的模型')
                    : (hasAnyWarn ? '存在间距/归属告警' : '3D 核验通过'))));

      const validFilters = ['all', 'overlap', 'contact', 'missing_model', 'unmapped', 'waived'];
      const activeFilter = validFilters.includes(ui.collision3dFilter)
        ? ui.collision3dFilter
        : 'all';

      const missingSubParts = [];
      if (stats.coveredComps != null && stats.totalComps != null) {
        missingSubParts.push('已覆盖 ' + stats.coveredComps + '/' + stats.totalComps + ' 个器件');
      }
      if (stats.noModelSubCount > 0) missingSubParts.push('未绑模型 ' + stats.noModelSubCount + ' 项');
      if (stats.notExportedSubCount > 0) missingSubParts.push('已绑未导出 ' + stats.notExportedSubCount + ' 项');
      const missingSubText = missingSubParts.join(' · ') || '未取得完整的器件覆盖信息';

      const summaryCardsHtml = '<div class="so-c3d-summary-grid" role="group" aria-label="3D 核验分类统计">' +
        '<button type="button" class="so-c3d-stat-card ' + (stats.overlapCount > 0 ? 'is-fail' : 'is-ok') + (activeFilter === 'overlap' ? ' active' : '') + '" data-c3d-filter="overlap">' +
          '<span class="so-c3d-stat-title">' + esc(stats.labels.overlap) + '</span>' +
          '<span class="so-c3d-stat-sub">共享体积 &gt; 0.001 mm³ 的实体硬穿透</span>' +
        '</button>' +
        '<button type="button" class="so-c3d-stat-card ' + (stats.contactCount > 0 ? 'is-warn' : 'is-ok') + (activeFilter === 'contact' ? ' active' : '') + '" data-c3d-filter="contact">' +
          '<span class="so-c3d-stat-title">' + esc(stats.labels.contact) + '</span>' +
          '<span class="so-c3d-stat-sub">表面零间隙接触、浮高下沉或越出板边</span>' +
        '</button>' +
        '<button type="button" class="so-c3d-stat-card ' + (stats.missingModelCount > 0 ? 'is-warn' : 'is-ok') + (activeFilter === 'missing_model' ? ' active' : '') + '" data-c3d-filter="missing_model">' +
          '<span class="so-c3d-stat-title">' + esc(stats.labels.missing_model) + '</span>' +
          '<span class="so-c3d-stat-sub">' + esc(missingSubText) + '</span>' +
        '</button>' +
        '<button type="button" class="so-c3d-stat-card ' + (stats.unmappedCount > 0 ? 'is-warn' : 'is-ok') + (activeFilter === 'unmapped' ? ' active' : '') + '" data-c3d-filter="unmapped">' +
          '<span class="so-c3d-stat-title">' + esc(stats.labels.unmapped) + '</span>' +
          '<span class="so-c3d-stat-sub">未匹配到器件焊盘范围的独立三维网格</span>' +
        '</button>' +
      '</div>';

      const allCount = stats.normalized.length + stats.waivedCount;
      const filterPillsHtml = '<div class="so-findings-controls" role="tablist" aria-label="3D 核验分类筛选">' +
        '<button type="button" class="so-filter-pill' + (activeFilter === 'all' ? ' active' : '') + '" role="tab" aria-selected="' + (activeFilter === 'all' ? 'true' : 'false') + '" tabindex="' + (activeFilter === 'all' ? '0' : '-1') + '" data-c3d-filter="all">全部类别（' + allCount + '）</button>' +
        '<button type="button" class="so-filter-pill' + (activeFilter === 'overlap' ? ' active' : '') + '" role="tab" aria-selected="' + (activeFilter === 'overlap' ? 'true' : 'false') + '" tabindex="' + (activeFilter === 'overlap' ? '0' : '-1') + '" data-c3d-filter="overlap">' + esc(stats.labels.overlap) + '</button>' +
        '<button type="button" class="so-filter-pill' + (activeFilter === 'contact' ? ' active' : '') + '" role="tab" aria-selected="' + (activeFilter === 'contact' ? 'true' : 'false') + '" tabindex="' + (activeFilter === 'contact' ? '0' : '-1') + '" data-c3d-filter="contact">' + esc(stats.labels.contact) + '</button>' +
        '<button type="button" class="so-filter-pill' + (activeFilter === 'missing_model' ? ' active' : '') + '" role="tab" aria-selected="' + (activeFilter === 'missing_model' ? 'true' : 'false') + '" tabindex="' + (activeFilter === 'missing_model' ? '0' : '-1') + '" data-c3d-filter="missing_model">' + esc(stats.labels.missing_model) + '</button>' +
        '<button type="button" class="so-filter-pill' + (activeFilter === 'unmapped' ? ' active' : '') + '" role="tab" aria-selected="' + (activeFilter === 'unmapped' ? 'true' : 'false') + '" tabindex="' + (activeFilter === 'unmapped' ? '0' : '-1') + '" data-c3d-filter="unmapped">' + esc(stats.labels.unmapped) + '</button>' +
        (stats.waivedCount > 0
          ? '<button type="button" class="so-filter-pill' + (activeFilter === 'waived' ? ' active' : '') + '" role="tab" aria-selected="' + (activeFilter === 'waived' ? 'true' : 'false') + '" tabindex="' + (activeFilter === 'waived' ? '0' : '-1') + '" data-c3d-filter="waived">已豁免（' + stats.waivedCount + '）</button>'
          : '') +
      '</div>';

      const categorySections = [
        { key: 'overlap', title: stats.labels.overlap, blocking: true, items: stats.buckets.overlap },
        { key: 'contact', title: stats.labels.contact, blocking: Boolean(ui.collision3dStrict), items: stats.buckets.contact },
        { key: 'missing_model', title: stats.labels.missing_model, blocking: Boolean(ui.collision3dStrict), items: stats.buckets.missing_model },
        { key: 'unmapped', title: stats.labels.unmapped, blocking: Boolean(ui.collision3dStrict), items: stats.buckets.unmapped },
      ];

      const renderWaivedGroup = (openByDefault) => (
        '<details class="so-finding-group" data-c3d-group="waived"' + (openByDefault ? ' open' : '') + '>' +
          '<summary data-so-group-count="waived">已豁免（' + stats.waivedNormalized.length + '）</summary>' +
          '<div class="so-finding-list" data-so-finding-list="waived">' +
            stats.waivedNormalized.map((item) => renderCollision3DRow(item, d)).join('') +
          '</div>' +
        '</details>'
      );

      const totalCategoryCount = stats.overlapCount + stats.contactCount + stats.missingModelCount + stats.unmappedCount;
      let rowsHtml = '';
      if (activeFilter === 'waived') {
        if (stats.waivedNormalized.length === 0) {
          rowsHtml = '<div class="so-pass-notice"><span>当前无已豁免条目。</span><button type="button" class="btn btn-xs" data-c3d-filter="all">查看全部类别</button></div>';
        } else {
          rowsHtml = renderWaivedGroup(true);
        }
      } else if (stats.normalized.length === 0 && totalCategoryCount === 0 && !partial && !strictFail) {
        rowsHtml = '<div class="so-pass-notice"><span>✓ ' +
          (stats.waivedCount > 0
            ? ('无未豁免的 3D 干涉异常（已豁免 ' + stats.waivedCount + ' 项）。')
            : '所有贴装器件均已绑定并导出 3D 实体，无交叠干涉、表面接触、浮高下沉或未归属实体。') +
          '</span><span class="mono">' + esc('模型覆盖率 ' + stats.covPctText) + '</span></div>';
        if (stats.waivedNormalized.length > 0) {
          rowsHtml += renderWaivedGroup(true);
        }
      } else if (stats.normalized.length === 0 && stats.waivedNormalized.length === 0) {
        rowsHtml = '<div class="so-caveat-notice"><span>⚠ 当前核验汇总检出：' +
          esc([stats.labels.overlap, stats.labels.contact, stats.labels.missing_model, stats.labels.unmapped].join(' · ')) +
          '（当前结果未附带逐项明细条目，可重新点击「3D 干涉」获取完整明细列表）。</span></div>';
      } else if (activeFilter !== 'all') {
        const picked = categorySections.find((s) => s.key === activeFilter);
        if (!picked || picked.items.length === 0) {
          rowsHtml = '<div class="so-pass-notice"><span>✓ 当前分类（' + esc(picked ? picked.title : activeFilter) + '）无异常条目。</span><button type="button" class="btn btn-xs" data-c3d-filter="all">查看全部类别</button></div>';
        } else {
          rowsHtml = '<div class="so-finding-group">' +
            '<div class="so-group-label ' + (picked.blocking ? 'is-blocking' : 'is-nonblocking') + '">' +
              '<span>' + esc(picked.title) + '</span>' +
              '<span class="mono">' + picked.items.length + (picked.key === 'unmapped' ? ' 个' : ' 项') + '</span>' +
            '</div>' +
            '<div class="so-finding-list">' + picked.items.map((item) => renderCollision3DRow(item, d)).join('') + '</div>' +
          '</div>';
        }
      } else {
        rowsHtml = categorySections
          .filter((sec) => sec.items.length > 0)
          .map((sec) =>
            '<div class="so-finding-group" data-c3d-group="' + sec.key + '">' +
              '<div class="so-group-label ' + (sec.blocking ? 'is-blocking' : 'is-nonblocking') + '">' +
                '<span>' + esc(sec.title) + '</span>' +
                '<span class="mono">' + sec.items.length + (sec.key === 'unmapped' ? ' 个' : ' 项') + '</span>' +
              '</div>' +
              '<div class="so-finding-list">' + sec.items.map((item) => renderCollision3DRow(item, d)).join('') + '</div>' +
            '</div>'
          ).join('');
        if (stats.waivedNormalized.length > 0) {
          rowsHtml += renderWaivedGroup(false);
        }
      }

      return '<section class="so-section' + (ui.collision3dCollapsed ? ' is-collapsed' : '') + '" id="soCollision3dSection">' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">3D 实体干涉核验</h3>' +
          '<div class="so-verdict-meta">' +
            d.EDS.VerdictBadge(verdictLvl, { label: verdictLabel }) +
            '<span class="so-verdict-chip mono">模型覆盖率 ' + esc(stats.covPctText) + '</span>' +
            (stats.waivedCount > 0 ? '<span class="so-verdict-chip is-waived">已豁免 ' + stats.waivedCount + '</span>' : '') +
            '<label class="so-verdict-chip" style="cursor:pointer;"><input type="checkbox" id="chkSoCollisionStrict"' + (ui.collision3dStrict ? ' checked' : '') + '> 严格模式（缺模型/接触阻断）</label>' +
            '<button type="button" class="btn btn-xs" id="btnSo3dMechanicalExport" title="打开机械导出（3D 模型、顶/背板图纸与 1:1 尺寸预览）">机械导出</button>' +
            '<button type="button" class="btn btn-xs btn-ghost" id="btnSoToggleCollision3d" aria-expanded="' + String(!ui.collision3dCollapsed) + '" title="' + (ui.collision3dCollapsed ? '展开 3D 干涉核验明细' : '收起 3D 干涉核验明细') + '">' +
              (ui.collision3dCollapsed ? '展开 ▾' : '收起 ▴') +
            '</button>' +
          '</div>' +
        '</div>' +
        '<div class="so-c3d-body">' +
          summaryCardsHtml +
          (allCount > 0 ? filterPillsHtml : '') +
          rowsHtml +
        '</div>' +
      '</section>';
    }

    function bindCollision3DEvents(panel, deps) {
      const d = resolveDeps(deps);
      if (!panel) return;
      paintCollision3DProgress(panel, d);
      const ui = d.ui || {};
      const st = d.state || {};
      const mechExportBtn = typeof panel.querySelector === 'function' ? panel.querySelector('#btnSo3dMechanicalExport') : null;
      if (mechExportBtn) {
        mechExportBtn.addEventListener('click', () => {
          d.Router?.navigate?.('mechanical_export', { trigger: 'signoff_3d_link' });
        });
      }
      const retryBtn = typeof panel.querySelector === 'function'
        ? panel.querySelector('#btnSoCollision3dRetry, #soCollision3dSection [data-error-action="retry-3d"]')
        : null;
      if (retryBtn) {
        retryBtn.addEventListener('click', () => {
          runCollision3DCheck(d, { force: true });
        });
      }
      const connBtn = typeof panel.querySelector === 'function'
        ? panel.querySelector('#soCollision3dSection [data-error-action="connect"]')
        : null;
      if (connBtn) {
        connBtn.addEventListener('click', () => {
          d.EDS?.openConnectWizard?.();
        });
      }
      const engBtn = typeof panel.querySelector === 'function'
        ? panel.querySelector('#soCollision3dSection [data-error-action="engine"]')
        : null;
      if (engBtn) {
        engBtn.addEventListener('click', () => {
          if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.open === 'function') {
            EngineController.open();
          } else {
            d.EDS?.openConnectWizard?.();
          }
        });
      }
      const toggleC3d = typeof panel.querySelector === 'function' ? panel.querySelector('#btnSoToggleCollision3d') : null;
      if (toggleC3d) {
        toggleC3d.addEventListener('click', () => {
          ui.collision3dCollapsed = !ui.collision3dCollapsed;
          const sec = panel.querySelector('#soCollision3dSection');
          if (sec && sec.classList) sec.classList.toggle('is-collapsed', ui.collision3dCollapsed);
          toggleC3d.setAttribute('aria-expanded', String(!ui.collision3dCollapsed));
          toggleC3d.textContent = ui.collision3dCollapsed ? '展开 ▾' : '收起 ▴';
        });
      }
      const chk = typeof panel.querySelector === 'function' ? panel.querySelector('#chkSoCollisionStrict') : null;
      if (chk) {
        chk.addEventListener('change', () => {
          ui.collision3dStrict = Boolean(chk.checked);
          const hasBoard = Boolean(st.boardToken || String((st.vcs && st.vcs.boardPath) || st.filename || '').trim());
          const inEda = typeof d.hasEda === 'function' && d.hasEda();
          d.Router?.refreshActive?.();
          if (hasBoard || inEda) {
            runCollision3DCheck(d, { force: true });
          }
        });
      }
      panel.querySelectorAll('#soCollision3dSection [data-c3d-filter]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const next = btn.getAttribute('data-c3d-filter') || 'all';
          ui.collision3dFilter = (ui.collision3dFilter === next && next !== 'all') ? 'all' : next;
          d.Router?.refreshActive?.();
        });
      });
      const stats = summarizeCollision3D(ui.collision3dResult, d);
      const byIdx = new Map(
        stats.normalized.concat(stats.waivedNormalized).map((item) => [String(item._c3dIdx), item])
      );
      const buildLabel = typeof d.buildFindingLocateLabel === 'function'
        ? d.buildFindingLocateLabel
        : (norm) => norm.rule_name || norm.code || '';
      panel.querySelectorAll('.so-c3d-locate-btn[data-c3d-idx]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const idxKey = String(btn.getAttribute('data-c3d-idx') || '');
          const norm = byIdx.get(idxKey);
          if (norm) {
            d.AppStore?.select?.({ ws: 'signoff', kind: 'check_finding', id: norm._fid, item: norm, label: buildLabel(norm, norm.refdes_list || []) });
            d.locateSignoffFindingInEda?.(norm);
          }
        });
      });
      panel.querySelectorAll('#soCollision3dSection .so-finding-row[data-c3d-idx]').forEach((row) => {
        const idxKey = String(row.getAttribute('data-c3d-idx') || '');
        const selectC3DRow = () => {
          const norm = byIdx.get(idxKey);
          if (norm) {
            d.AppStore?.select?.({ ws: 'signoff', kind: 'check_finding', id: norm._fid, item: norm, label: buildLabel(norm, norm.refdes_list || []) });
            panel.querySelectorAll('#soCollision3dSection .so-finding-row').forEach((r) => r.classList.toggle('selected', r === row));
          }
        };
        row.addEventListener('click', (ev) => {
          if (ev.target && ev.target.closest('.so-c3d-locate-btn')) return;
          selectC3DRow();
        });
        row.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter' || ev.key === ' ') {
            ev.preventDefault();
            selectC3DRow();
          }
        });
      });
    }

    return {
      COLLISION3D_STRICT_CODES,
      classifyCollision3DCategory,
      normalizeCollision3DFinding,
      summarizeCollision3D,
      runCollision3DCheck,
      renderCollision3DRow,
      renderCollision3DSection,
      bindCollision3DEvents,
      abortPending,
      cancelCollision3DCheck,
      resetForBoardChange,
    };
  })();

  if (typeof module !== 'undefined' && module && module.exports && (typeof globalThis === 'undefined' || module !== globalThis.module)) {
    Object.assign(module, { exports: WsSignoff3d });
  }
  if (typeof globalThis !== 'undefined' && typeof process !== 'undefined' && process.versions && process.versions.node) {
    Object.assign(globalThis, { WsSignoff3d });
  }
