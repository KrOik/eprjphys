  // ===== Native widen_trace / shove_trace / add_copper_strap support (mirrors task_module.js) =====
  const WIDEN_TRACE_KIND = 'widen_trace';
  const SHOVE_TRACE_KIND = 'shove_trace';
  const ADD_COPPER_STRAP_KIND = 'add_copper_strap';
  const MEANDER_TRACE_KIND = 'meander_trace';
  const MOVE_STITCHING_VIA_KIND = 'move_stitching_via';
  const ADD_KEEPOUT_REGION_KIND = 'add_keepout_region';
  const SPLIT_ESD_BYPASS_KIND = 'split_esd_bypass';
  const ADD_TEARDROP_POUR_KIND = 'add_teardrop_pour';
  const DEFAULT_TRACE_MATCH_TOL_MIL = 2.0;
  const MAX_TRACE_WIDTH_MIL = 2000;

  function blockedWidening(p) {
    return !traceWideningEnabled() && (isWidenPatch(p) || isShovePatch(p));
  }

  function isWidenPatch(p) {
    return Boolean(p) && String(p.kind || '').trim().toLowerCase() === WIDEN_TRACE_KIND;
  }

  function isShovePatch(p) {
    return Boolean(p) && String(p.kind || '').trim().toLowerCase() === SHOVE_TRACE_KIND;
  }

  function isCopperStrapPatch(p) {
    return Boolean(p) && String(p.kind || '').toLowerCase() === ADD_COPPER_STRAP_KIND;
  }

  function isMeanderPatch(p) {
    return Boolean(p) && String(p.kind || '').toLowerCase() === MEANDER_TRACE_KIND;
  }

  function isMoveStitchingViaPatch(p) {
    return Boolean(p) && String(p.kind || '').toLowerCase() === MOVE_STITCHING_VIA_KIND;
  }

  function isAddKeepoutRegionPatch(p) {
    return Boolean(p) && String(p.kind || '').toLowerCase() === ADD_KEEPOUT_REGION_KIND;
  }

  function isSplitEsdBypassPatch(p) {
    return Boolean(p) && String(p.kind || '').toLowerCase() === SPLIT_ESD_BYPASS_KIND;
  }

  function isAddTeardropPourPatch(p) {
    return Boolean(p) && String(p.kind || '').toLowerCase() === ADD_TEARDROP_POUR_KIND;
  }

  function isTaskDirectPatch(p) {
    return (
      isMeanderPatch(p) ||
      isMoveStitchingViaPatch(p) ||
      isAddKeepoutRegionPatch(p) ||
      isSplitEsdBypassPatch(p) ||
      isAddTeardropPourPatch(p)
    );
  }

  function isLinePatch(p) {
    return (
      isWidenPatch(p) ||
      isShovePatch(p) ||
      isCopperStrapPatch(p) ||
      isTaskDirectPatch(p)
    );
  }

  function hasTraceApi() {
    return Boolean(
      hasEda() &&
        eda.pcb_PrimitiveLine &&
        typeof eda.pcb_PrimitiveLine.getAll === 'function' &&
        typeof eda.pcb_PrimitiveLine.modify === 'function'
    );
  }

  function hasTraceCreateApi() {
    return Boolean(
      hasEda() &&
        eda.pcb_PrimitiveLine &&
        typeof eda.pcb_PrimitiveLine.create === 'function'
    );
  }

  function hasFillApi() {
    return Boolean(
      hasEda() &&
        eda.pcb_PrimitiveFill &&
        typeof eda.pcb_PrimitiveFill.create === 'function' &&
        eda.pcb_MathPolygon &&
        typeof eda.pcb_MathPolygon.createPolygon === 'function'
    );
  }

  function patchHasChamfers(p) {
    if (!p || typeof p !== 'object') return false;
    const routes = Array.isArray(p.routes_mm)
      ? p.routes_mm
      : Array.isArray(p.routes_mil)
        ? p.routes_mil
        : (p.params && Array.isArray(p.params.routes_mm)
          ? p.params.routes_mm
          : (p.params && Array.isArray(p.params.routes_mil) ? p.params.routes_mil : []));
    return routes.some((r) => r && Array.isArray(r.chamfers) && r.chamfers.length > 0);
  }

  /** A patch can be ticked for preview/transaction: vias (server-flagged) or line edits (widen/shove/strap). */
  function isPatchPreviewable(p) {
    if (blockedWidening(p)) return false;
    return Boolean(p && (p.native_supported || isLinePatch(p)));
  }

  function isPatchSelectable(p) {
    if (blockedWidening(p)) return false;
    if (!canLocateBoardInEda() || !p) return false;
    if (p.native_supported) return true;
    if (isWidenPatch(p)) return hasTraceApi();
    if (isShovePatch(p)) {
      if (patchHasChamfers(p) && !hasFillApi()) return false;
      return hasTraceApi() && hasTraceCreateApi();
    }
    if (isCopperStrapPatch(p)) return hasTraceCreateApi();
    if (isMeanderPatch(p)) return hasTraceApi() && hasTraceCreateApi();
    if (isMoveStitchingViaPatch(p)) {
      return Boolean(hasEda() && eda.pcb_PrimitiveVia && typeof eda.pcb_PrimitiveVia.getAll === 'function');
    }
    if (isAddKeepoutRegionPatch(p)) {
      return Boolean(
        hasEda() &&
          (eda.pcb_PrimitiveRegion ||
            eda.pcb_PrimitivePour ||
            eda.pcb_PrimitivePolyline ||
            eda.pcb_PrimitiveVia)
      );
    }
    if (isSplitEsdBypassPatch(p)) {
      return Boolean(
        hasEda() &&
          eda.pcb_PrimitiveLine &&
          typeof eda.pcb_PrimitiveLine.getAll === 'function' &&
          typeof eda.pcb_PrimitiveLine.delete === 'function'
      );
    }
    if (isAddTeardropPourPatch(p)) {
      return hasFillApi();
    }
    return false;
  }

  function wtNum(v) {
    if (v === null || v === undefined || v === '' || typeof v === 'boolean') return NaN;
    const n = Number(v);
    return Number.isFinite(n) ? n : NaN;
  }

  function wtPoint(raw, scale) {
    const k = scale || 1;
    if (Array.isArray(raw) && raw.length >= 2) {
      const x = wtNum(raw[0]);
      const y = wtNum(raw[1]);
      return Number.isFinite(x) && Number.isFinite(y) ? { x: x * k, y: y * k } : null;
    }
    if (raw && typeof raw === 'object') {
      const x = wtNum(raw.x !== undefined ? raw.x : raw.x_mil);
      const y = wtNum(raw.y !== undefined ? raw.y : raw.y_mil);
      return Number.isFinite(x) && Number.isFinite(y) ? { x: x * k, y: y * k } : null;
    }
    return null;
  }

  function wtLayerId(p) {
    const direct = wtNum(p.layer_id !== undefined ? p.layer_id : p.layerId);
    if (Number.isFinite(direct)) return direct;
    const low = typeof p.layer === 'string' ? p.layer.trim().toLowerCase() : '';
    if (!low) return undefined;
    if (/^\d+$/.test(low)) return Number(low);
    if (low === 'top' || low === 'toplayer' || low === 'top_layer' || low === 'f.cu') return 1;
    if (low === 'bottom' || low === 'bottomlayer' || low === 'bottom_layer' || low === 'b.cu') return 2;
    const m = /inner\s*_?(\d+)/.exec(low);
    if (m) return 14 + Number(m[1]);
    return undefined;
  }

  function wtState(obj, getterName, plainKeys) {
    if (!obj) return undefined;
    if (typeof obj[getterName] === 'function') {
      try {
        return obj[getterName]();
      } catch (_e) {
        return undefined;
      }
    }
    for (let i = 0; i < plainKeys.length; i += 1) {
      if (obj[plainKeys[i]] !== undefined) return obj[plainKeys[i]];
    }
    return undefined;
  }

  function wtLineGeometry(line) {
    const sx = wtNum(wtState(line, 'getState_StartX', ['startX', 'start_x']));
    const sy = wtNum(wtState(line, 'getState_StartY', ['startY', 'start_y']));
    const ex = wtNum(wtState(line, 'getState_EndX', ['endX', 'end_x']));
    const ey = wtNum(wtState(line, 'getState_EndY', ['endY', 'end_y']));
    if (![sx, sy, ex, ey].every(Number.isFinite)) return null;
    const id = wtState(line, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
    if (id === undefined || id === null || id === '') return null;
    const width = wtNum(wtState(line, 'getState_LineWidth', ['lineWidth', 'width']));
    const layer = wtNum(wtState(line, 'getState_Layer', ['layer', 'layerId']));
    const net = wtState(line, 'getState_Net', ['net', 'netName']);
    return { id, sx, sy, ex, ey, width, layer, net };
  }

  function wtPointSegDist(px, py, g) {
    const vx = g.ex - g.sx;
    const vy = g.ey - g.sy;
    const len2 = vx * vx + vy * vy;
    let t = len2 > 0 ? ((px - g.sx) * vx + (py - g.sy) * vy) / len2 : 0;
    t = Math.max(0, Math.min(1, t));
    return Math.hypot(px - (g.sx + t * vx), py - (g.sy + t * vy));
  }

  /** Resolve widen_trace geometry (mil) from either *_mil or *_mm patch fields. */
  function resolveWidenGeometry(p) {
    const start = wtPoint(p.start_mil) || wtPoint(p.start_mm, MIL_PER_MM);
    const end = wtPoint(p.end_mil) || wtPoint(p.end_mm, MIL_PER_MM);
    const mid = wtPoint({ x: p.x_mil, y: p.y_mil }) ||
      wtPoint({ x: p.x_mm, y: p.y_mm }, MIL_PER_MM);
    let targetW = wtNum(p.target_width_mil !== undefined ? p.target_width_mil : p.line_width_mil);
    if (!Number.isFinite(targetW)) {
      const wMm = wtNum(p.target_width_mm !== undefined ? p.target_width_mm : (p.params && p.params.target_width_mm));
      if (Number.isFinite(wMm)) targetW = wMm * MIL_PER_MM;
    }
    return { start, end, mid, targetW };
  }

  function findMatchingTraceLine(lines, p, geom, layerId) {
    const tolRaw = wtNum(p.match_tol_mil);
    const tol = Number.isFinite(tolRaw) && tolRaw > 0 ? Math.min(tolRaw, 50) : DEFAULT_TRACE_MATCH_TOL_MIL;
    const net = typeof p.net === 'string' ? p.net : '';
    let best = null;
    let bestScore = Infinity;
    for (let i = 0; i < lines.length; i += 1) {
      const g = wtLineGeometry(lines[i]);
      if (!g) continue;
      if (net && typeof g.net === 'string' && g.net && g.net !== net) continue;
      if (layerId !== undefined && Number.isFinite(g.layer) && g.layer !== layerId) continue;
      let score = Infinity;
      if (geom.start && geom.end) {
        const s = geom.start;
        const e = geom.end;
        const fwd = Math.max(Math.hypot(g.sx - s.x, g.sy - s.y), Math.hypot(g.ex - e.x, g.ey - e.y));
        const rev = Math.max(Math.hypot(g.sx - e.x, g.sy - e.y), Math.hypot(g.ex - s.x, g.ey - s.y));
        const d = Math.min(fwd, rev);
        if (d <= tol) score = d;
      } else if (geom.mid) {
        const halfW = Number.isFinite(g.width) ? g.width / 2 : 0;
        const d = wtPointSegDist(geom.mid.x, geom.mid.y, g);
        if (d <= tol + halfW) score = d;
      }
      if (score < bestScore) {
        bestScore = score;
        best = g;
      }
    }
    return best;
  }

  const WIDEN_SKIP_REASON_LABELS = {
    PRIMITIVE_LINE_API_UNAVAILABLE: '宿主缺少 pcb_PrimitiveLine 接口',
    INVALID_TARGET_WIDTH: '缺少有效目标线宽',
    INVALID_WIDEN_TRACE_PATCH: '缺少走线坐标或网络',
    INVALID_SHOVE_TRACE_PATCH: '缺少偏心让位路径或图层信息',
    INVALID_COPPER_STRAP_PATCH: '缺少咽喉补铜坐标或线宽信息',
    TRACE_LOOKUP_FAILED: '读取走线失败',
    TRACE_SEGMENT_NOT_FOUND: '未在画布上匹配到对应走线段',
    NOT_A_WIDENING: '当前线宽已不小于目标线宽',
    TRACE_MODIFY_FAILED: '修改线宽失败',
    SHOVE_SEGMENT_CREATE_FAILED: '创建让位过渡段失败',
    SHOVE_TRACE_MODIFY_FAILED: '更新让位主线段失败',
    STRAP_CREATE_FAILED: '创建咽喉补铜线段失败',
    PRIMITIVE_ARC_API_UNAVAILABLE: '宿主缺少 pcb_PrimitiveArc 圆弧接口',
    INVALID_MEANDER_TRACE_PATCH: '缺少等长蛇形几何或图层信息',
    MEANDER_DELETE_FAILED: '删除原始走线段失败',
    MEANDER_LINE_CREATE_FAILED: '创建等长蛇形直线段失败',
    MEANDER_ARC_CREATE_FAILED: '创建等长蛇形圆弧段失败',
    PRIMITIVE_VIA_API_UNAVAILABLE: '宿主缺少 pcb_PrimitiveVia 过孔查询接口',
    INVALID_MOVE_VIA_PATCH: '缺少缝合地孔原坐标或目标坐标',
    STITCHING_VIA_NOT_FOUND: '未在画布上匹配到对应 GND 缝合过孔',
    PRIMITIVE_VIA_DELETE_UNAVAILABLE: '宿主缺少过孔删除接口',
    PRIMITIVE_VIA_MODIFY_UNAVAILABLE: '宿主缺少过孔移位接口',
    INVALID_KEEPOUT_PATCH: '缺少禁布区多边形或内部过孔坐标',
    KEEPOUT_REGION_API_UNAVAILABLE: '当前宿主未提供禁布区创建接口（请手动放置晶振禁铺铜区域）',
    INVALID_SPLIT_ESD_PATCH: '缺少直通式 ESD 旁路铜线坐标',
    ESD_BYPASS_TRACE_NOT_FOUND: '未在画布上匹配到直通式 ESD 内部旁路走线',
    INVALID_TEARDROP_POUR_PATCH: '缺少泪滴铺铜几何或图层信息',
    TEARDROP_POUR_API_UNAVAILABLE: '当前宿主未提供泪滴铺铜接口',
    CHAMFER_FILL_UNAVAILABLE: '当前宿主缺少 pcb_PrimitiveFill / pcb_MathPolygon 实心铜区接口',
    CHAMFER_POLYGON_FAILED: '构造焊盘泪滴铜区多边形失败',
    CHAMFER_FILL_FAILED: '创建焊盘泪滴实心铜区失败或回读不一致',
  };

  /** Apply one widen_trace patch. A failed ownership check aborts the group. */
  async function applyWidenTracePatchNative(p) {
    const kind = WIDEN_TRACE_KIND;
    if (!traceWideningEnabled()) return { status: 'skipped', kind, reason: 'UNSUPPORTED_PATCH_KIND' };
    if (!hasTraceApi()) {
      return { status: 'skipped', kind, reason: 'PRIMITIVE_LINE_API_UNAVAILABLE' };
    }
    const geom = resolveWidenGeometry(p);
    if (!Number.isFinite(geom.targetW) || geom.targetW <= 0 || geom.targetW > MAX_TRACE_WIDTH_MIL) {
      return { status: 'skipped', kind, reason: 'INVALID_TARGET_WIDTH' };
    }
    if (typeof p.net !== 'string' || !p.net || (!(geom.start && geom.end) && !geom.mid)) {
      return { status: 'skipped', kind, reason: 'INVALID_WIDEN_TRACE_PATCH' };
    }
    const layerId = wtLayerId(p);
    let lines;
    try {
      lines = await eda.pcb_PrimitiveLine.getAll(p.net, layerId);
    } catch (err) {
      return { status: 'error', kind, reason: 'TRACE_LOOKUP_FAILED', detail: err && err.message ? err.message : String(err) };
    }
    const segList = [];
    if (Array.isArray(p.segments_mil) && p.segments_mil.length > 0) {
      for (let i = 0; i < p.segments_mil.length; i += 1) {
        const s = p.segments_mil[i];
        const p0 = Array.isArray(s) ? wtPoint(s[0]) : null;
        const p1 = Array.isArray(s) ? wtPoint(s[1]) : null;
        if (p0 && p1) segList.push({ start: p0, end: p1, mid: null, targetW: geom.targetW });
      }
    } else if (Array.isArray(p.segments_mm) && p.segments_mm.length > 0) {
      for (let i = 0; i < p.segments_mm.length; i += 1) {
        const s = p.segments_mm[i];
        const p0 = Array.isArray(s) ? wtPoint(s[0], MIL_PER_MM) : null;
        const p1 = Array.isArray(s) ? wtPoint(s[1], MIL_PER_MM) : null;
        if (p0 && p1) segList.push({ start: p0, end: p1, mid: null, targetW: geom.targetW });
      }
    }
    if (segList.length === 0) segList.push(geom);

    const safeLines = Array.isArray(lines) ? lines : [];
    const seenIds = new Set();
    const matches = [];
    for (let i = 0; i < segList.length; i += 1) {
      const m = findMatchingTraceLine(safeLines, p, segList[i], layerId);
      if (m && !seenIds.has(m.id)) {
        seenIds.add(m.id);
        matches.push(m);
      }
    }
    if (matches.length === 0) {
      return { status: 'skipped', kind, reason: 'TRACE_SEGMENT_NOT_FOUND' };
    }
    const toWiden = matches.filter((m) => !Number.isFinite(m.width) || geom.targetW > m.width + 1e-6);
    if (toWiden.length === 0) {
      return { status: 'skipped', kind, reason: 'NOT_A_WIDENING', primitiveId: matches[0].id, currentWidthMil: matches[0].width };
    }
    const widenedIds = [];
    for (let i = 0; i < toWiden.length; i += 1) {
      const m = toWiden[i];
      if (p.assertCurrent) await p.assertCurrent();
      try {
        if (await eda.pcb_PrimitiveLine.modify(m.id, { lineWidth: geom.targetW }) === false) {
          throw new Error('宿主未确认走线修改。');
        }
        widenedIds.push(m.id);
      } catch (err) {
        return {
          status: 'error',
          kind,
          reason: 'TRACE_MODIFY_FAILED',
          primitiveId: m.id,
          detail: err && err.message ? err.message : String(err),
        };
      }
    }
    return {
      status: 'applied',
      kind,
      primitiveId: widenedIds[0],
      primitiveIds: widenedIds,
      segmentCount: widenedIds.length,
      fromWidthMil: Number.isFinite(toWiden[0].width) ? toWiden[0].width : null,
      toWidthMil: geom.targetW,
    };
  }

  function renderRailScanProgress() {
    const run = state.railScanRun;
    const el = $('railProgressiveBar');
    if (!run || state.activeRightTab !== 'rails') {
      ProgressiveRunner.paint(el, null);
      return;
    }
    ProgressiveRunner.paint(el, run.progress, {
      label: '全板电源', count: '已完成 ' + run.done + ' / ' + run.total + ' 路',
      compact: true, onCancel: () => run.controller.abort(),
    });
  }

  function applyRailDelta(delta, progress) {
    const patch = delta.patch || {};
    const run = state.railScanRun;
    const report = state.railScanReport;
    run.progress = progress;
    if (delta.item_key === 'rails_init') {
      report.board_name = patch.board_name;
      report.skipped_envelopes = (patch.skipped_envelopes || []).slice();
    } else if (delta.item_key === 'rail_item') {
      const row = patch.rail || patch;
      if (!row.net) return;
      // Upsert by net. The source order is completion order, not risk order.
      report.rails = report.rails.filter((r) => r.net !== row.net);
      const nextRow = { ...row };
      if (typeof evaluateRailScanRow === 'function') evaluateRailScanRow(nextRow);
      report.rails.push(nextRow);
      if (typeof sortAndRankRailScanRows === 'function') {
        sortAndRankRailScanRows(report.rails);
      } else {
        const grade = { error: 0, warn: 1, ok: 2 };
        report.rails.sort((a, b) =>
          grade[normalizeSeverity(a.health_level)] - grade[normalizeSeverity(b.health_level)] ||
          b.severity_score - a.severity_score || b.max_drop_mv - a.max_drop_mv ||
          (a.net < b.net ? -1 : a.net > b.net ? 1 : 0));
        report.rails.forEach((r, i) => { r.rank = i + 1; });
      }
    } else if (delta.item_key === 'rail_skipped') {
      const item = patch.skipped_envelope;
      if (item) report.skipped_envelopes.push(item);
      run.skipped++;
    } else if (delta.item_key === 'rails_full') {
      // Only the final server ranking uses the unrounded solver values.
      state.railScanReport = patch;
      run.done = run.total;
    } else return;
    run.total = patch.total_rails ?? run.total;
    run.done = Math.max(run.done, patch.done_rails ?? (report.rails.length + run.skipped));
    updateRailsTabBadge();
    if (state.activeRightTab === 'rails') withInspectorScroll(renderRightPane);
  }

  async function handleScanAllRails() {
    if (state.boardDirty) return showBanner('画布已变更，请重新同步。', 'warn');
    if (state.txRunning || state.railScanRunning) return;
    if (!state.boardToken) {
      showBanner('请先读取 PCB 或打开本地工程文件后再扫描全部电源轨。', 'warn');
      return;
    }
    const dxMm = parseFloat($('dxSelect').value) || 0.5;
    const coupled = Boolean($('chkCoupled').checked);
    const includeLoopGnd = Boolean($('chkLoopGnd') && $('chkLoopGnd').checked);
    const pathInput = $('intentPathInput') ? $('intentPathInput').value.trim() : '';
    const req = { board_token: state.boardToken, dx_mm: dxMm, coupled, include_loop_gnd: includeLoopGnd };
    if (pathInput) req.intent_path = pathInput;

    // Capture the edited rail before the asynchronous performance prompt.
    // In particular a normalized 1 A trial must never become a declared load.
    const previousEdits = state.railScanEdits;
    const byNet = new Map(previousEdits?.board === state.boardToken && previousEdits?.intent === state.intentData
      ? previousEdits.byNet : []);
    const scanInputs = { net: $('railSelect')?.value };
    byNet.delete(scanInputs.net);
    for (const id of ['inputVoltage', 'inputCurrent']) {
      const field = /** @type {HTMLInputElement | null} */ ($(id));
      if (field?.dataset?.userEdited && (Number(field.value) > 0 || (id === 'inputCurrent' && field.value === ''))) {
        scanInputs[id] = field.value;
        byNet.set(scanInputs.net, scanInputs);
      }
    }
    if (typeof applyPhysicsOperatingPoint === 'function') {
      applyPhysicsOperatingPoint(req, byNet);
      const maxRails = getPhysicsAdvSolverOptions().max_rails;
      if (maxRails != null) req.max_rails = maxRails;
    }
    const scanEdits = { board: state.boardToken, intent: state.intentData, byNet };
    const board = state.boardToken;
    const guard = await PerformanceGuard.confirmBeforeSolve({
      taskLabel: '全板电源轨扫描',
      dxMm,
      triggerSource: 'manual',
      onResume: () => handleScanAllRails(),
    });
    if (!guard.allowed || state.boardDirty || state.railScanRunning || state.txRunning || board !== state.boardToken) return;
    const endPerfTask = PerformanceGuard.beginPerfTask(guard);
    const run = {
      controller: new AbortController(), progress: { percent: 0 }, done: 0, skipped: 0,
      total: state.rails.filter((r) => r.analyzable !== false).length,
    };
    const previousReport = state.railScanReport;
    state.railScanRun = run;
    state.railScanRunning = true;
    state.railScanReport = { rails: [], skipped_envelopes: [] };
    state.railScanEdits = scanEdits;
    state.railScanSort = { key: 'rank', dir: 'asc' };
    state.activeBusyTasks += 1;
    switchRightTab('rails');
    AppStore.refresh();
    if ($('btnScanRails')) $('btnScanRails').disabled = true;
    showBanner(
      '正在一键扫描全板电源轨（按压降超标 / 温升 / 过孔负载排序）' +
      (guard.performanceMode ? '（性能模式 · 全量求解）' : '') + '...',
      'info'
    );
    try {
      await ProgressiveRunner.run({
        endpoint: '/api/v1/scan-rails', payload: req, guard, signal: run.controller.signal,
        onProgress(progress) {
          if (state.railScanRun !== run) return;
          run.progress = progress;
          renderRailScanProgress();
        },
        onDelta(delta, progress) {
          if (state.railScanRun === run && state.railScanReport) applyRailDelta(delta, progress);
        },
        onDone(result, { fromDirect }) {
          if (state.railScanRun !== run || run.controller.signal.aborted) return;
          state.railScanReport = fromDirect ? result : { ...state.railScanReport, ...result };
        },
      });
      const data = state.railScanReport;
      if (!data || state.railScanRun !== run || board !== state.boardToken) return;
      if (run.controller.signal.aborted) {
        const abortErr = Object.assign(new Error('cancelled'), { cancelled: true });
        throw abortErr;
      }
      const railsList = Array.isArray(data.rails) ? data.rails : [];
      // Enrich rails lacking peak current density: reuse cached solves first, then bounded guarded DC solves
      let enrichedAny = false;
      const pendingEnrich = [];
      for (let i = 0; i < railsList.length; i += 1) {
        const r = railsList[i];
        if (!r || !r.net) continue;
        const existingJ = typeof resolveRailPeakCurrentDensity === 'function'
          ? resolveRailPeakCurrentDensity(r, { dxMm })
          : (r.peak_j_a_per_mm2 ?? r.max_current_density ?? null);
        if (existingJ != null && Number.isFinite(Number(existingJ))) {
          if (r.peak_j_a_per_mm2 == null) {
            r.peak_j_a_per_mm2 = Number(existingJ);
            enrichedAny = true;
          }
          continue;
        }
        if (
          typeof bridgeRequest === 'function' &&
          r.nominal_voltage_v != null && Number.isFinite(Number(r.nominal_voltage_v)) &&
          r.current_a != null && Number.isFinite(Number(r.current_a)) && Number(r.current_a) > 0
        ) {
          pendingEnrich.push(r);
        }
      }
      if (pendingEnrich.length > 0) {
        const sevOrder = { error: 0, warn: 1, ok: 2 };
        pendingEnrich.sort((a, b) =>
          ((sevOrder[normalizeSeverity(a.health_level)] ?? 2) - (sevOrder[normalizeSeverity(b.health_level)] ?? 2)) ||
          ((Number(b.current_a) || 0) - (Number(a.current_a) || 0)) ||
          ((Number(b.max_drop_mv) || 0) - (Number(a.max_drop_mv) || 0)) ||
          ((Number(b.severity_score) || 0) - (Number(a.severity_score) || 0))
        );
        const maxEnrich = Number.isFinite(Number(state.maxRailPeakJEnrich))
          ? Math.max(0, Number(state.maxRailPeakJEnrich))
          : 12;
        const toEnrich = pendingEnrich.slice(0, maxEnrich);
        const ruleOverrides = typeof buildRuleOverridesPayload === 'function' ? buildRuleOverridesPayload() : null;
        for (let idx = 0; idx < toEnrich.length; idx += 1) {
          if (state.railScanRun !== run || board !== state.boardToken || state.boardDirty) return;
          if (run.controller.signal.aborted) {
            const abortErr = Object.assign(new Error('cancelled'), { cancelled: true });
            throw abortErr;
          }
          const r = toEnrich[idx];
          run.progress = {
            percent: Math.round(85 + ((idx / Math.max(1, toEnrich.length)) * 14)),
            current_label_zh: '复核峰值电流密度（' + r.net + ' · ' + (idx + 1) + '/' + toEnrich.length + '）',
            current_detail_zh: '',
          };
          renderRailScanProgress();
          // Yield a macrotask between sequential rail solves so EasyEDA's shared UI thread paints & processes clicks
          await new Promise((resolve) => setTimeout(resolve, 0));
          if (state.railScanRun !== run || board !== state.boardToken || state.boardDirty) return;
          if (run.controller.signal.aborted) {
            const abortErr = Object.assign(new Error('cancelled'), { cancelled: true });
            throw abortErr;
          }
          try {
            const rawDcPayload = {
              board_token: state.boardToken,
              net: r.net,
              voltage_v: Number(r.nominal_voltage_v),
              current_a: Number(r.current_a),
              ambient_temp_c: req.ambient_temp_c,
              dx_mm: dxMm,
              coupled: false,
              include_loop_gnd: false,
              skip_return_path: true,
              skip_board_audits: true,
              top_n: 1,
              rule_overrides: req.rule_overrides || ruleOverrides || undefined,
            };
            const dcPayload = (typeof PerformanceGuard !== 'undefined' && PerformanceGuard && typeof PerformanceGuard.applyPayload === 'function')
              ? PerformanceGuard.applyPayload(rawDcPayload, guard)
              : rawDcPayload;
            const baseReqOpts = { signal: run.controller.signal, timeoutMs: 30000 };
            const reqOpts = (typeof PerformanceGuard !== 'undefined' && PerformanceGuard && typeof PerformanceGuard.mergeRequestOptions === 'function')
              ? PerformanceGuard.mergeRequestOptions(baseReqOpts, guard)
              : baseReqOpts;
            const dcRes = await bridgeRequest('/api/v1/analyze', 'POST', dcPayload, reqOpts);
            if (state.railScanRun !== run || board !== state.boardToken || state.boardDirty) return;
            if (run.controller.signal.aborted) {
              const abortErr = Object.assign(new Error('cancelled'), { cancelled: true });
              throw abortErr;
            }
            const pj = dcRes && dcRes.summary && dcRes.summary.peak_j_a_per_mm2;
            if (pj != null && Number.isFinite(Number(pj))) {
              r.peak_j_a_per_mm2 = Number(pj);
              if (!state.railPeakJByNet) state.railPeakJByNet = {};
              const bKey = String(state.geometryHash || state.boardToken || '') + '|' + r.net;
              state.railPeakJByNet[bKey] = {
                peak_j_a_per_mm2: Number(pj),
                current_a: Number(r.current_a),
                dx_mm: dxMm,
              };
              enrichedAny = true;
              if (typeof evaluateRailScanRow === 'function') evaluateRailScanRow(r);
              if (typeof sortAndRankRailScanRows === 'function') sortAndRankRailScanRows(railsList);
              updateRailsTabBadge();
              if (state.activeRightTab === 'rails') withInspectorScroll(renderRightPane);
            }
          } catch (eJ) {
            if (run.controller.signal.aborted || (eJ && (eJ.cancelled || eJ.name === 'AbortError'))) {
              throw eJ;
            }
            // Break gracefully if mock/legacy bridge lacks /api/v1/analyze so remaining rails are not retried futilely
            if (eJ && /Unexpected path|404|not found/i.test(String(eJ.message || eJ))) {
              break;
            }
          }
        }
      }
      if (typeof evaluateRailScanRow === 'function') {
        let changedAny = false;
        for (const r of railsList) {
          const prev = normalizeSeverity(r.health_level);
          const evRes = evaluateRailScanRow(r);
          if (evRes.sev !== prev) changedAny = true;
        }
        if ((enrichedAny || changedAny) && typeof sortAndRankRailScanRows === 'function') {
          sortAndRankRailScanRows(railsList);
        }
      }
      const errCnt = railsList.filter((r) => (
        typeof evaluateRailScanRow === 'function' ? evaluateRailScanRow(r).sev : normalizeSeverity(r.health_level)
      ) === 'error').length;
      const warnCnt = railsList.filter((r) => (
        typeof evaluateRailScanRow === 'function' ? evaluateRailScanRow(r).sev : normalizeSeverity(r.health_level)
      ) === 'warn').length;
      const perfTag = (guard.performanceMode || data.performance_mode) ? '（性能模式 · 全量求解）' : '';
      if (state.activeRightTab === 'rails') {
        showBanner(
          '全板电源体检完成' + perfTag + '：共扫描 ' + railsList.length + ' 路电源（高风险 ' + errCnt + ' · 待优化 ' + warnCnt + '），点击任意行可立即分析该电源轨。',
          errCnt > 0 ? 'warn' : 'ok'
        );
      }
    } catch (err) {
      if (state.railScanRun !== run || !state.railScanReport) return;
      const restorePrevious = previousReport && board === state.boardToken &&
        !state.boardDirty && !state.railScanReport.rails?.length;
      if (restorePrevious) {
        state.railScanReport = previousReport;
        state.railScanEdits = previousEdits;
      }
      else state.railScanReport.incomplete = true;
      if (run.controller.signal.aborted || err.cancelled) {
        showBanner('已停止扫描，已完成的电源轨仍可查看。', 'info');
      } else {
        showErrorBanner(err, restorePrevious ? '全板电源扫描失败，保留上次扫描结果' : '全板电源扫描失败', {
          onRetry: () => handleScanAllRails(),
        });
      }
    } finally {
      state.activeBusyTasks = Math.max(0, state.activeBusyTasks - 1);
      endPerfTask();
      if (state.railScanRun === run) {
        state.railScanRun = null;
        state.railScanRunning = false;
        renderRailScanProgress();
        updateRailsTabBadge();
        if (state.activeRightTab === 'rails') withInspectorScroll(renderRightPane);
        if (!state.txRunning && $('btnScanRails')) {
          $('btnScanRails').disabled = !state.boardToken || state.rails.length === 0;
        }
      }
      AppStore.refresh();
      EngineController.syncComputeHud();
    }
  }

  function renderComparisonCardHtml(compObj, mode) {
    if (!compObj) return '';
    const isWhatIf = mode === 'what_if';
    const before = compObj.before || {};
    const after = compObj.after || {};
    const delta = compObj.delta || {};

    const fmtDelta = (bVal, aVal, unit, dOverride, pctOverride) => {
      if (bVal == null || aVal == null || !Number.isFinite(Number(bVal)) || !Number.isFinite(Number(aVal))) {
        return { text: '--', cls: 'muted' };
      }
      const d = dOverride != null && Number.isFinite(Number(dOverride)) ? Number(dOverride) : (Number(aVal) - Number(bVal));
      const pct = pctOverride != null && Number.isFinite(Number(pctOverride))
        ? Number(pctOverride)
        : (Math.abs(Number(bVal)) > 1e-9 ? (d / Number(bVal)) * 100.0 : 0.0);
      const cls = d < -1e-6 ? 'good' : (d > 1e-6 ? 'bad' : 'muted');
      const sign = d > 0 ? '+' : '';
      const pctStr = unit === '个' || unit === 'K' || !Number(bVal) ? '' : (' (' + sign + fmtNum(pct, 1) + '%)');
      const digits = unit === '个' ? 0 : 1;
      return { text: sign + fmtNum(d, digits) + ' ' + unit + pctStr, cls };
    };

    // Counts from imported study responses must be numeric before entering markup.
    const countText = value => {
      const n = typeof value === 'number' || (typeof value === 'string' && value.trim()) ? Number(value) : NaN;
      return Number.isSafeInteger(n) && n >= 0 ? String(n) : '--';
    };
    const cards = [];
    const irD = fmtDelta(before.max_drop_mv, after.max_drop_mv, 'mV', delta.max_drop_mv, delta.max_drop_pct);
    cards.push(
      '<div class="compare-metric">' +
        '<div class="compare-metric-label">最大压降 ΔV</div>' +
        '<div class="compare-metric-val">' + fmtNum(before.max_drop_mv, 1) + ' → ' + fmtNum(after.max_drop_mv, 1) + ' mV</div>' +
        '<div class="compare-delta ' + irD.cls + '">' + escapeHtml(irD.text) + '</div>' +
      '</div>'
    );

    if (before.overloaded_vias_count != null && after.overloaded_vias_count != null) {
      const vD = fmtDelta(before.overloaded_vias_count, after.overloaded_vias_count, '个', delta.overloaded_vias_count, null);
      cards.push(
        '<div class="compare-metric">' +
          '<div class="compare-metric-label">过载过孔</div>' +
          '<div class="compare-metric-val">' + countText(before.overloaded_vias_count) + ' → ' + countText(after.overloaded_vias_count) + ' 个</div>' +
          '<div class="compare-delta ' + vD.cls + '">' + escapeHtml(vD.text) + '</div>' +
        '</div>'
      );
    }

    if (before.peak_temp_c != null && after.peak_temp_c != null) {
      const tD = fmtDelta(before.peak_temp_c, after.peak_temp_c, 'K', delta.peak_temp_c, null);
      cards.push(
        '<div class="compare-metric">' +
          '<div class="compare-metric-label">峰值温度</div>' +
          '<div class="compare-metric-val">' + fmtNum(before.peak_temp_c, 1) + ' → ' + fmtNum(after.peak_temp_c, 1) + ' °C</div>' +
          '<div class="compare-delta ' + tD.cls + '">' + escapeHtml(tD.text) + '</div>' +
        '</div>'
      );
    }

    if (before.peak_j_a_per_mm2 != null && after.peak_j_a_per_mm2 != null) {
      const jD = fmtDelta(before.peak_j_a_per_mm2, after.peak_j_a_per_mm2, 'A/mm²', delta.peak_j_a_per_mm2, null);
      cards.push(
        '<div class="compare-metric">' +
          '<div class="compare-metric-label">峰值电流密度</div>' +
          '<div class="compare-metric-val">' + fmtNum(before.peak_j_a_per_mm2, 1) + ' → ' + fmtNum(after.peak_j_a_per_mm2, 1) + ' A/mm²</div>' +
          '<div class="compare-delta ' + jD.cls + '">' + escapeHtml(jD.text) + '</div>' +
        '</div>'
      );
    }

    if (before.loop_drop_mv != null && after.loop_drop_mv != null) {
      const lD = fmtDelta(before.loop_drop_mv, after.loop_drop_mv, 'mV', delta.loop_drop_mv, null);
      cards.push(
        '<div class="compare-metric">' +
          '<div class="compare-metric-label">含地回路压降</div>' +
          '<div class="compare-metric-val">' + fmtNum(before.loop_drop_mv, 1) + ' → ' + fmtNum(after.loop_drop_mv, 1) + ' mV</div>' +
          '<div class="compare-delta ' + lD.cls + '">' + escapeHtml(lD.text) + '</div>' +
        '</div>'
      );
    }

    if (before.split_crossings_count != null && after.split_crossings_count != null) {
      const rD = fmtDelta(before.split_crossings_count, after.split_crossings_count, '个', delta.split_crossings_count, null);
      cards.push(
        '<div class="compare-metric"><div class="compare-metric-label">回流问题</div>' +
        '<div class="compare-metric-val">' + fmtNum(before.split_crossings_count, 0) + ' → ' +
        fmtNum(after.split_crossings_count, 0) + ' 个</div>' +
        '<div class="compare-delta ' + rD.cls + '">' + escapeHtml(rD.text) + '</div></div>'
      );
    }

    const titleBadge = isWhatIf
      ? '<span class="badge info">先试算</span>'
      : '<span class="badge ok">改板实测对比</span>';
    const titleExtra = isWhatIf
      ? ('已试算 ' + countText(compObj.applied_patches_count ?? compObj.injected_vias_count ?? 0) + ' 项建议' + (state.whatIfStale ? ' · 勾选已变化，建议重新试算' : ''))
      : ('网络 ' + escapeHtml(compObj.net || '') + ' · DRC 通过并已自动复检');
    const actionBtn = isWhatIf
      ? '<button type="button" class="btn btn-xs btn-ghost btn-clear-whatif">关闭预览</button>'
      : '<button type="button" id="btnExportComparisonHtml" class="btn btn-xs btn-primary btn-export-html"' + (state.exportingReport ? ' disabled' : '') + '>导出离线对比报告 (HTML)</button>';

    return '<div class="compare-card' + (isWhatIf ? ' whatif' : '') + '">' +
      '<div class="compare-card-head">' +
        '<span class="compare-card-title">' + titleBadge + '<span>' + titleExtra + '</span></span>' +
        actionBtn +
      '</div>' +
      '<div class="compare-metrics">' + cards.join('') + '</div>' +
      '</div>';
  }

  function widenAction(p) {
    if (blockedWidening(p)) return '';
    if (!p || !(isWidenPatch(p) || isShovePatch(p))) return '';
    const enabled = isPatchSelectable(p) && !state.boardDirty && !state.txRunning &&
      !state.appliedPatchIds.has(p.patch_id);
    return ' <button class="btn btn-xs apply-widen" type="button" data-pid="' +
      escapeHtml(p.patch_id) + '" title="仅应用这条建议并复检 DRC"' +
      (enabled ? '' : ' disabled') + '>加宽</button>';
  }

  function bindWidenActions(body) {
    const analysis = state.analysis;
    body.querySelectorAll('.apply-widen').forEach(btn => {
      btn.addEventListener('click', async ev => {
        ev.stopPropagation();
        if (state.analysis !== analysis) return;
        const patch = analysis.patches.find(p => p.patch_id === btn.dataset.pid);
        if (patch) await applyPhysicalPatches(patch);
      });
    });
  }

  async function handleApplySelectedPatches() {
    return applyPhysicalPatches(null);
  }

  async function applyPhysicalPatches(single) {
    if (state.boardDirty) return showBanner('画布已变更，请重新同步。', 'warn');
    if (state.analysisProgress || state.txRunning || !canLocateBoardInEda()) return;
    const identity = state.loadedBoardIdentity;
    const ctx = await readEdaProjectContext();
    if (state.boardDirty || state.analysisProgress || state.txRunning || identity !== state.loadedBoardIdentity) return;
    if ((identity.documentUuid && ctx.documentUuid !== identity.documentUuid) ||
        (identity.projectUuid && ctx.projectUuid !== identity.projectUuid)) {
      showBanner('请切回读取时的 PCB，或重新读取当前 PCB 后再修复。', 'warn');
      return;
    }
    const selected = single
      ? (state.analysis?.patches?.includes(single) && isPatchSelectable(single) &&
         !state.appliedPatchIds.has(single.patch_id) ? [single] : [])
      : getSelectedCandidatePatches();
    if (selected.length === 0) {
      showBanner('请至少勾选 1 个尚未应用的推荐补孔或走线/补铜建议。', 'warn');
      return;
    }
    const viaPatches = selected.filter((p) => !isLinePatch(p));
    const widenPatches = selected.filter((p) => isWidenPatch(p));
    const shovePatches = selected.filter((p) => isShovePatch(p));
    const strapPatches = selected.filter((p) => isCopperStrapPatch(p));
    const meanderPatches = selected.filter((p) => isMeanderPatch(p));
    const moveViaPatches = selected.filter((p) => isMoveStitchingViaPatch(p));
    const keepoutPatches = selected.filter((p) => isAddKeepoutRegionPatch(p));
    const splitEsdPatches = selected.filter((p) => isSplitEsdBypassPatch(p));
    const teardropPatches = selected.filter((p) => isAddTeardropPourPatch(p));
    const hasRoutedLinePatches =
      shovePatches.length > 0 ||
      strapPatches.length > 0 ||
      meanderPatches.length > 0 ||
      moveViaPatches.length > 0 ||
      keepoutPatches.length > 0 ||
      splitEsdPatches.length > 0 ||
      teardropPatches.length > 0;
    if (
      !hasEda() ||
      !eda.pcb_Drc ||
      !eda.pcb_Document ||
      (viaPatches.length > 0 && !eda.pcb_PrimitiveVia) ||
      !eda.pcb_PrimitivePour
    ) {
      showBanner('当前环境缺少嘉立创 EDA 原生改板接口（仅在嘉立创 EDA 专业版 PCB 窗口中可执行一键改板）。', 'warn');
      return;
    }
    if (widenPatches.length > 0 && viaPatches.length === 0 && !hasRoutedLinePatches && !hasTraceApi()) {
      showBanner('当前嘉立创 EDA 版本未提供 pcb_PrimitiveLine 走线接口，无法自动加宽走线，请按建议手动修改线宽。', 'warn');
      return;
    }
    if (hasRoutedLinePatches && viaPatches.length === 0 && widenPatches.length === 0) {
      if (shovePatches.length > 0 && (!hasTraceApi() || !hasTraceCreateApi())) {
        showBanner('当前嘉立创 EDA 版本缺少 pcb_PrimitiveLine 读写接口，无法自动执行偏心让位加宽。', 'warn');
        return;
      }
      if (shovePatches.some((p) => patchHasChamfers(p)) && !hasFillApi()) {
        showBanner('当前嘉立创 EDA 版本缺少 pcb_PrimitiveFill / pcb_MathPolygon 实心铜区接口，无法写入焊盘边界泪滴铺铜。', 'warn');
        return;
      }
      if (teardropPatches.length > 0 && !hasFillApi()) {
        showBanner('当前嘉立创 EDA 版本缺少 pcb_PrimitiveFill / pcb_MathPolygon 实心铜区接口，无法写入泪滴铺铜。', 'warn');
        return;
      }
      if (strapPatches.length > 0 && !hasTraceCreateApi()) {
        showBanner('当前嘉立创 EDA 版本缺少 pcb_PrimitiveLine 创建接口，无法自动执行局部咽喉补铜。', 'warn');
        return;
      }
      if (meanderPatches.length > 0 && (!hasTraceApi() || !hasTraceCreateApi())) {
        showBanner('当前嘉立创 EDA 版本缺少 pcb_PrimitiveLine 读写接口，无法自动执行等长蛇形绕线。', 'warn');
        return;
      }
    }
    const patches = viaPatches;

    const activeNet = (state.analysis && state.analysis.summary && state.analysis.summary.net) || $('railSelect').value;
    const elec = typeof resolveActiveElectricalInputs === 'function'
      ? resolveActiveElectricalInputs(activeNet)
      : {
          voltageV: parseFloat($('inputVoltage').value) || 3.3,
          currentA: parseFloat($('inputCurrent').value) || 1.0,
          dxMm: parseFloat($('dxSelect').value) || 0.5,
          analysisMode: undefined,
        };
    const beforeSnap = {
      boardToken: state.boardToken,
      identity,
      summary: state.analysis && state.analysis.summary ? Object.assign({}, state.analysis.summary) : null,
      net: activeNet,
      voltageV: elec.voltageV,
      currentA: elec.currentA,
      analysisMode: elec.analysisMode,
      dxMm: elec.dxMm,
      coupled: Boolean($('chkCoupled').checked),
      includeLoopGnd: Boolean($('chkLoopGnd') && $('chkLoopGnd').checked),
      roiZoom: Boolean($('chkRoiZoom') && $('chkRoiZoom').checked),
      overrides: getActiveBoundaryOverrides(activeNet),
    };

    state.txRunning = true;
    setControlsLocked(true);
    const btn = $('btnApplyTransaction');
    if (btn) btn.disabled = true;
    const btnWi = $('btnWhatIf');
    if (btnWi) btnWi.disabled = true;
    /** @type {NodeListOf<HTMLInputElement>} */ (document.querySelectorAll('.chk-patch')).forEach((c) => { c.disabled = true; });
    state.activeBusyTasks += 1;
    let groupId = null;
    let write;
    try {
      write = await beginCanvasWrite(() => identity === state.loadedBoardIdentity &&
        beforeSnap.boardToken === state.boardToken);
      const handler = write.task.handlers?.['/bridge/eprjphys/apply-patches'];
      if (typeof handler === 'function') {
        const parts = [];
        if (viaPatches.length > 0) parts.push(viaPatches.length + ' 个过孔');
        if (widenPatches.length > 0) parts.push(widenPatches.length + ' 段加宽走线');
        if (shovePatches.length > 0) parts.push(shovePatches.length + ' 处偏心让位加宽');
        if (strapPatches.length > 0) parts.push(strapPatches.length + ' 处局部咽喉补铜');
        if (meanderPatches.length > 0) parts.push(meanderPatches.length + ' 处等长蛇形绕线');
        if (moveViaPatches.length > 0) parts.push(moveViaPatches.length + ' 个缝合地孔移让');
        if (keepoutPatches.length > 0) parts.push(keepoutPatches.length + ' 处晶振禁布区');
        if (splitEsdPatches.length > 0) parts.push(splitEsdPatches.length + ' 处直通式 ESD 旁路断开');
        if (teardropPatches.length > 0) parts.push(teardropPatches.length + ' 处泪滴铺铜过渡');
        showBanner('正在执行原生改板事务（' + parts.join('、') + '）+ 重铺铜 + DRC 校验…', 'info');
        const txReq = {
          patches: selected.map((p) => (
            isTaskDirectPatch(p)
              ? Object.assign({}, p, { layer_id: p.layer_id != null ? p.layer_id : wtLayerId(p) })
              : buildNativeApplyPatchPayload(p)
          )),
          waiveEsdUnrouted: state.waiveEsdUnrouted !== false,
        };
        const esdPairsMm =
          (state.analysis && Array.isArray(state.analysis.esd_pin_pairs_mm) && state.analysis.esd_pin_pairs_mm) ||
          (Array.isArray(state.esdPinPairsMm) ? state.esdPinPairsMm : null);
        if (esdPairsMm) txReq.esd_pin_pairs_mm = esdPairsMm;
        if (Array.isArray(state.esdPinPairsMil)) txReq.esd_pin_pairs_mil = state.esdPinPairsMil;
        await write.assertCurrent();
        const txResult = write.readResult(await handler(txReq), txReq.patches);
        await write.assertCurrent();
        const resList = Array.isArray(txResult && txResult.results) ? txResult.results : [];
        const skippedItems = resList.filter((r) => r && r.status !== 'applied');
        const skippedNoteTx = skippedItems.length > 0
          ? ' 已跳过 ' + skippedItems.length + ' 项（' +
            skippedItems.map((r) => (r.patchId || ('#' + (r.index + 1))) + ': ' + (WIDEN_SKIP_REASON_LABELS[r.reason] || r.reason || '已跳过')).join('；') + '）。'
          : '';
        if (!isConfirmedPatchResult(txResult, txReq.patches)) {
          const rolledBack = txResult?.rolledBack === true && !txResult.committed && !txResult.uncertain;
          const skipped = rolledBack && txResult.error === 'NO_PATCHES_APPLIED';
          const msg = skipped
            ? '未能自动应用所选改板建议。' + skippedNoteTx
            : (rolledBack ? '宿主已撤销本次改板。' : '无法确认改板结果，请核对画布并重新同步 PCB。') +
              (txResult?.error ? ' ' + txResult.error : '') +
              (txResult?.drcIncomplete ? ' DRC 检查未完整完成。' :
                txResult?.newErrors > 0 ? ' 新增 ' + txResult.newErrors + ' 项 DRC 错误。' : '');
          if (!rolledBack && typeof markCanvasDirty === 'function') markCanvasDirty();
          state.lastDrcReport = { passed: false, message: msg };
          showBanner(msg, skipped ? 'warn' : 'err', {
            title: skipped ? '改板建议已跳过' : rolledBack ? '改板已撤销' : '改板状态待核对',
          });
          return;
        }
        const appliedEntries = [];
        for (let i = 0; i < resList.length; i += 1) {
          const r = resList[i];
          if (!r || r.status !== 'applied') continue;
          const p = selected[r.index];
          if (!p) continue;
          state.appliedPatchIds.add(p.patch_id);
          state.selectedPatchIds.delete(p.patch_id);
          appliedEntries.push({
            patch_id: p.patch_id,
            kind: p.kind || r.kind,
            net: p.net || activeNet,
            layer: p.layer || '',
            status: 'applied',
            new_drc_errors: 0,
            summary: isLinePatch(p)
              ? formatLinePatchSpec(p)
              : (p.explanation || p.description || ('已放置过孔 @ (' + fmtNum(p.x_mm, 2) + ', ' + fmtNum(p.y_mm, 2) + ') mm')),
          });
        }
        invalidateBoardClientCache(state.geometryHash || state.boardToken);
        markCanvasDirty();
        state.lastBeforeSnapshot = Object.assign({}, beforeSnap, { appliedPatches: appliedEntries });
        updateDirtyUi();
        updateCachePill(null);
        state.lastDrcReport = {
          passed: true,
          message:
            'DRC 校验通过！已成功应用 ' + appliedEntries.length + ' 项改板建议（' + parts.join('、') +
            '）并重铺铜（改板前/后 DRC 错误：' + (txResult.beforeErrors ?? 0) + ' → ' + (txResult.afterErrors ?? 0) +
            '，0 新增错误，支持 Ctrl+Z 撤销）。' + skippedNoteTx,
        };
        try {
          if (!await runPostPatchAutoRecheck(beforeSnap, appliedEntries)) throw new Error('请重新同步 PCB。');
        } catch (recheckErr) {
          const recInfo = normalizeError(recheckErr, '自动复检未能完成');
          showBanner(
            (state.lastDrcReport?.message || '已提交改板。') + ' 自动复检未能完成（' + recInfo.message + '），请点击右侧按钮重新读取并复检。',
            'warn',
            {
              title: '改板已应用，等待复检',
              detail: recInfo.detail,
              actionLabel: '重新读取并复检',
              onAction: async () => {
                try {
                  if (!await runPostPatchAutoRecheck(beforeSnap, appliedEntries)) throw new Error('请重新同步 PCB。');
                } catch (e2) {
                  showErrorBanner(e2, '改板复检失败');
                }
              },
            }
          );
        }
        return;
      }

      if (hasRoutedLinePatches) throw new Error('当前任务模块不支持所选改板操作。');
      showBanner('步骤 1/5：正在运行改板前 DRC 基线检查...', 'info');
      const beforeDrc = await eda.pcb_Drc.checkDetailed();
      const beforeInfo = extractDrcInfo(beforeDrc);
      if (beforeInfo.incomplete) {
        throw new Error('改板前 DRC 检查未完整完成，已取消修改。');
      }

      showBanner(
        '步骤 2/5：正在放置 ' + patches.length + ' 个推荐过孔' +
          (widenPatches.length > 0 ? '、加宽 ' + widenPatches.length + ' 段走线' : '') +
          '...',
        'info'
      );
      await write.assertCurrent();
      const groupRes = await eda.pcb_Document.beginCommandGroup('EprjPhys 缝合地过孔');
      groupId = typeof groupRes === 'string' ? groupRes : groupRes ? groupRes.groupId : null;

      if (!groupId) throw new Error('无法开启改板事务。');
      for (const p of patches) {
        await write.assertCurrent();
        const via = await eda.pcb_PrimitiveVia.create(p.net, p.x_mil, p.y_mil, p.hole_mil, p.diameter_mil);
        if (!via) throw new Error('嘉立创 EDA 未能放置建议过孔。');
      }

      // widen_trace: same command group / DRC gate; unmatched segments are skipped, not fatal.
      const appliedWiden = [];
      const skippedWiden = [];
      for (const patch of widenPatches) {
        const p = { ...patch, assertCurrent: write.assertCurrent };
        const res = await applyWidenTracePatchNative(p);
        if (res.status === 'error') throw new Error(res.detail || res.reason);
        if (res.status === 'applied') {
          appliedWiden.push({ patch: p, res });
        } else {
          skippedWiden.push({ patch: p, res });
        }
      }
      const skippedNote = skippedWiden.length > 0
        ? ' 已跳过 ' + skippedWiden.length + ' 条加宽走线（' +
          skippedWiden.map((s) => (s.patch.patch_id || '?') + ': ' + (WIDEN_SKIP_REASON_LABELS[s.res.reason] || s.res.reason)).join('；') +
          '），请按建议手动修改线宽。'
        : '';

      if (patches.length === 0 && appliedWiden.length === 0) {
        const rollbackId = groupId;
        groupId = null;
        if (await eda.pcb_Document.rollbackCommandGroup(rollbackId) === false) {
          throw new Error('宿主未确认撤销，请核对画布并重新同步 PCB。');
        }
        state.lastDrcReport = {
          passed: false,
          message: '未能自动加宽任何走线，PCB 未做修改。' + skippedNote,
        };
        showBanner(state.lastDrcReport.message, 'warn', { title: '加宽走线已跳过' });
        return;
      }

      showBanner('步骤 3/5：正在重建全板铺铜...', 'info');
      await write.assertCurrent();
      if (await eda.pcb_PrimitivePour.rebuildAllCopperRegions() === false) {
        throw new Error('宿主未确认重铺铜。');
      }

      showBanner('步骤 4/5：正在运行改板后 DRC 复核...', 'info');
      const afterDrc = await eda.pcb_Drc.checkDetailed();
      await write.assertCurrent();
      const afterInfo = extractDrcInfo(afterDrc);
      const newErrors = countNewlyIntroducedDrcErrors(beforeInfo, afterInfo);

      if (afterInfo.incomplete || newErrors > 0) {
        const rollbackId = groupId;
        groupId = null;
        if (await eda.pcb_Document.rollbackCommandGroup(rollbackId) === false) {
          throw new Error('宿主未确认撤销，请核对画布并重新同步 PCB。');
        }
        state.lastDrcReport = {
          passed: false,
          message:
            '已自动撤销本次补孔！改板前 DRC 错误 ' + beforeInfo.count +
            ' 项，改板后 ' + afterInfo.count + ' 项' +
            (afterInfo.incomplete ? '（DRC 检查未完整完成）' : '（检测到新增 ' + newErrors + ' 项 DRC 错误）') +
            '。PCB 已完整恢复至改板前状态。',
        };
        showBanner(state.lastDrcReport.message, 'err', { title: 'DRC 校验未通过，已安全回滚' });
      } else {
        if (await eda.pcb_Document.commitCommandGroup(groupId) === false) {
          throw new Error('宿主拒绝提交改板。');
        }
        groupId = null;
        const appliedEntries = patches.map((p) => ({
          patch_id: p.patch_id,
          kind: p.kind || 'add_current_via',
          net: p.net || activeNet,
          layer: p.layer || 'MultiLayer',
          status: 'applied',
          new_drc_errors: 0,
          summary: p.explanation || p.description || ('已放置过孔 @ (' + fmtNum(p.x_mm, 2) + ', ' + fmtNum(p.y_mm, 2) + ') mm'),
        }));
        for (const w of appliedWiden) {
          const p = w.patch;
          appliedEntries.push({
            patch_id: p.patch_id,
            kind: WIDEN_TRACE_KIND,
            net: p.net || activeNet,
            layer: p.layer || '',
            status: 'applied',
            new_drc_errors: 0,
            summary: '走线加宽 ' + (w.res.fromWidthMil != null ? fmtNum(w.res.fromWidthMil, 1) : '?') +
              ' → ' + fmtNum(w.res.toWidthMil, 1) + ' mil' + (p.description ? '：' + p.description : ''),
          });
        }
        for (const p of patches.concat(appliedWiden.map((w) => w.patch))) {
          state.appliedPatchIds.add(p.patch_id);
          state.selectedPatchIds.delete(p.patch_id);
        }
        invalidateBoardClientCache(state.geometryHash || state.boardToken);
        markCanvasDirty();
        state.lastBeforeSnapshot = Object.assign({}, beforeSnap, { appliedPatches: appliedEntries });
        updateDirtyUi();
        updateCachePill(null);

        state.lastDrcReport = {
          passed: true,
          message:
            'DRC 校验通过！已成功添加 ' + patches.length + ' 个过孔' +
            (appliedWiden.length > 0 ? '、加宽 ' + appliedWiden.length + ' 段走线' : '') +
            '并重铺铜（改板前/后 DRC 错误：' +
            beforeInfo.count + ' → ' + afterInfo.count + '，0 新增错误，支持 Ctrl+Z 撤销）。' + skippedNote,
        };

        // Step 5/5: Automatic post-patch PCB re-read & /api/v1/recheck closed loop
        try {
          if (!await runPostPatchAutoRecheck(beforeSnap, appliedEntries)) throw new Error('请重新同步 PCB。');
        } catch (recheckErr) {
          const recInfo = normalizeError(recheckErr, '自动复检未能完成');
          showBanner(
            (state.lastDrcReport?.message || '已提交改板。') + ' 自动复检未能完成（' + recInfo.message + '），请点击右侧按钮重新读取并复检。',
            'warn',
            {
              title: '补孔已应用，等待复检',
              detail: recInfo.detail,
              actionLabel: '重新读取并复检',
              onAction: async () => {
                try {
                  if (!await runPostPatchAutoRecheck(beforeSnap, appliedEntries)) throw new Error('请重新同步 PCB。');
                } catch (e2) {
                  showErrorBanner(e2, '改板复检失败');
                }
              },
            }
          );
        }
      }
    } catch (err) {
      if (beforeSnap.boardToken === state.boardToken) markCanvasDirty();
      let rollbackNote = '';
      if (groupId != null) {
        try {
          if (await eda.pcb_Document.rollbackCommandGroup(groupId) === false) {
            throw new Error('宿主未确认撤销，请核对画布并重新同步 PCB。');
          }
          rollbackNote = '（已自动撤销未完成的修改）';
        } catch (rbErr) {
          const rbInfo = normalizeError(rbErr, '自动撤销异常');
          rollbackNote = '（注意：自动撤销异常，请核对画布：' + rbInfo.message + '）';
        }
      }
      const errInfo = normalizeError(err, '补孔流程中止');
      state.lastDrcReport = {
        passed: false,
        message: '补孔流程中止' + rollbackNote + '：' + errInfo.message,
      };
      showErrorBanner(err, '一键补孔失败' + rollbackNote);
    } finally {
      try { write?.release(); } finally { state.txRunning = false; }
      state.activeBusyTasks = Math.max(0, state.activeBusyTasks - 1);
      setControlsLocked(false);
      renderRightPane();
      scheduleHeatmapRender();
    }
  }

