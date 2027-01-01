  async function applyWidenTracePatch(p, undoLog) {
    const kind = WIDEN_TRACE_KIND;
    const routed = parseRouteListMil(p);
    if (routed && routed.some((r) => r.pieces.length > 1 || r.chamfers.length > 0)) {
      return await applyShoveTracePatch(p, undoLog);
    }
    if (!hasTraceApi()) {
      return { status: 'skipped', kind, reason: 'PRIMITIVE_LINE_API_UNAVAILABLE' };
    }
    const params = p && p.params && typeof p.params === 'object' ? p.params : null;
    let targetW = toFiniteNum(
      p.target_width_mil !== undefined ? p.target_width_mil : p.line_width_mil,
    );
    if (!isFiniteNum(targetW)) {
      const targetWMm = toFiniteNum(
        p.target_width_mm !== undefined
          ? p.target_width_mm
          : (params ? params.target_width_mm : undefined),
      );
      if (isFiniteNum(targetWMm)) targetW = targetWMm * MM_TO_MIL;
    }
    if (!isFiniteNum(targetW) || targetW <= 0 || targetW > MAX_TRACE_WIDTH_MIL) {
      return { status: 'skipped', kind, reason: 'INVALID_TARGET_WIDTH' };
    }
    const segList = [];
    if (Array.isArray(p.segments_mil) && p.segments_mil.length > 0) {
      for (let i = 0; i < p.segments_mil.length; i += 1) {
        const s = p.segments_mil[i];
        const p0 = Array.isArray(s) ? readPoint(s[0]) : null;
        const p1 = Array.isArray(s) ? readPoint(s[1]) : null;
        if (p0 && p1) segList.push({ start_mil: p0, end_mil: p1 });
      }
    } else if (Array.isArray(p.segments_mm) && p.segments_mm.length > 0) {
      for (let i = 0; i < p.segments_mm.length; i += 1) {
        const s = p.segments_mm[i];
        const p0 = Array.isArray(s) ? readPointScaled(s[0], MM_TO_MIL) : null;
        const p1 = Array.isArray(s) ? readPointScaled(s[1], MM_TO_MIL) : null;
        if (p0 && p1) segList.push({ start_mil: p0, end_mil: p1 });
      }
    }
    const start = readPoint(p.start_mil) || readPointScaled(p.start_mm, MM_TO_MIL);
    const end = readPoint(p.end_mil) || readPointScaled(p.end_mm, MM_TO_MIL);
    const mid = readPoint({ x: p.x_mil, y: p.y_mil }) ||
      readPointScaled({ x: p.x_mm, y: p.y_mm }, MM_TO_MIL);
    if (segList.length === 0 && ((start && end) || mid)) {
      segList.push({
        start_mil: start,
        end_mil: end,
        x_mil: mid ? mid.x : undefined,
        y_mil: mid ? mid.y : undefined,
      });
    }
    if (typeof p.net !== 'string' || !p.net || segList.length === 0) {
      return { status: 'skipped', kind, reason: 'INVALID_WIDEN_TRACE_PATCH' };
    }
    const layerId = resolveLayerId(p);
    assertCanExecute();
    let lines;
    try {
      lines = await eda.pcb_PrimitiveLine.getAll(p.net, layerId);
    } catch (err) {
      if (isGuardFailureError(err)) throw err;
      return {
        status: 'error',
        kind,
        reason: 'TRACE_LOOKUP_FAILED',
        detail: err && err.message ? err.message : String(err),
      };
    }
    assertCanExecute();
    const lineIndex = indexLines(Array.isArray(lines) ? lines : []);
    const seenIds = new Set();
    const matches = [];
    for (let i = 0; i < segList.length; i += 1) {
      const seg = segList[i];
      const q = {
        net: p.net,
        match_tol_mil: p.match_tol_mil,
        start_mil: seg.start_mil,
        end_mil: seg.end_mil,
        x_mil: seg.x_mil,
        y_mil: seg.y_mil,
      };
      const m = findMatchingLine(lineIndex, q, layerId);
      if (m && !seenIds.has(m.id)) {
        seenIds.add(m.id);
        matches.push(m);
      }
    }
    if (matches.length === 0) {
      return { status: 'skipped', kind, reason: 'TRACE_SEGMENT_NOT_FOUND' };
    }
    const toWiden = matches.filter((m) => !isFiniteNum(m.width) || targetW > m.width + 1e-6);
    if (toWiden.length === 0) {
      return {
        status: 'skipped',
        kind,
        reason: 'NOT_A_WIDENING',
        primitiveId: matches[0].id,
        currentWidthMil: matches[0].width,
      };
    }
    const widenedIds = [];
    for (let i = 0; i < toWiden.length; i += 1) {
      const m = toWiden[i];
      await assertWriteAllowed();
      try {
        const modRes = await eda.pcb_PrimitiveLine.modify(m.id, { lineWidth: targetW });
        if (modRes === false) {
          throw new Error('TRACE_MODIFY_UNCONFIRMED');
        }
        if (undoLog && isFiniteNum(m.width)) {
          undoLog.push({ op: 'restore_line', id: m.id, prev: { lineWidth: m.width } });
        }
        widenedIds.push(m.id);
      } catch (err) {
        if (isGuardFailureError(err)) throw err;
        return {
          status: 'error',
          kind,
          reason: 'TRACE_MODIFY_FAILED',
          primitiveId: m.id,
          detail: err && err.message ? err.message : String(err),
        };
      }
      assertCanExecute();
    }
    return {
      status: 'applied',
      kind,
      primitiveId: widenedIds[0],
      primitiveIds: widenedIds,
      segmentCount: widenedIds.length,
      fromWidthMil: isFiniteNum(toWiden[0].width) ? toWiden[0].width : null,
      toWidthMil: targetW,
    };
  }

  async function applyShoveTracePatch(p, undoLog) {
    const kind = SHOVE_TRACE_KIND;
    if (!hasTraceApi() || !hasTraceCreateApi()) {
      return { status: 'skipped', kind, reason: 'PRIMITIVE_LINE_API_UNAVAILABLE' };
    }
    const layerId = resolveLayerId(p);
    if (typeof p.net !== 'string' || !p.net || layerId === undefined) {
      return { status: 'skipped', kind, reason: 'INVALID_SHOVE_TRACE_PATCH' };
    }
    const routes = parseRouteListMil(p);
    if (!routes || routes.length === 0 || routes.some((r) => !r.original)) {
      return { status: 'skipped', kind, reason: 'INVALID_SHOVE_TRACE_PATCH' };
    }
    assertCanExecute();
    let lines;
    try {
      lines = await eda.pcb_PrimitiveLine.getAll(p.net, layerId);
    } catch (err) {
      if (isGuardFailureError(err)) throw err;
      return {
        status: 'error',
        kind,
        reason: 'TRACE_LOOKUP_FAILED',
        detail: err && err.message ? err.message : String(err),
      };
    }
    assertCanExecute();
    const safeLines = indexLines(Array.isArray(lines) ? lines : []);
    const usedIds = new Set();
    const matchedPlan = [];
    for (let i = 0; i < routes.length; i += 1) {
      const r = routes[i];
      const probe = {
        net: p.net,
        start_mil: [r.original.sx, r.original.sy],
        end_mil: [r.original.ex, r.original.ey],
        match_tol_mil: p.match_tol_mil,
      };
      const match = findMatchingLine(safeLines, probe, layerId, usedIds);
      if (!match) {
        return { status: 'skipped', kind, reason: 'TRACE_SEGMENT_NOT_FOUND' };
      }
      usedIds.add(match.id);
      if (r.chamfers.length && (!eda.pcb_PrimitiveFill?.create || !eda.pcb_MathPolygon?.createPolygon)) {
        return {status:'skipped', kind, reason:'CHAMFER_FILL_UNAVAILABLE'};
      }
      matchedPlan.push({ route: r, match });
    }

    // Apply in line_edits order: create shoulder/extra pieces + solid copper fills first,
    // then modify main span (skipping modify when Mode A pure-fill bridge leaves LINE unchanged).
    const createdIds = [];
    const createdFillIds = [];
    const modifiedIds = [];
    let maxWidthMil = 0;
    for (let i = 0; i < matchedPlan.length; i += 1) {
      const { route, match } = matchedPlan[i];
      let mainIdx = 0;
      for (let j = 1; j < route.pieces.length; j += 1) {
        if (route.pieces[j].len > route.pieces[mainIdx].len) mainIdx = j;
      }
      for (let j = 0; j < route.pieces.length; j += 1) {
        const piece = route.pieces[j];
        if (piece.width > maxWidthMil) maxWidthMil = piece.width;
        if (j === mainIdx) continue;
        await assertWriteAllowed();
        const created = await eda.pcb_PrimitiveLine.create(
          p.net,
          layerId,
          piece.sx,
          piece.sy,
          piece.ex,
          piece.ey,
          piece.width,
          false,
        );
        if (created === false || created === null) {
          throw new Error('SHOVE_SEGMENT_CREATE_FAILED');
        }
        const cid = callState(created, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
        if (cid !== undefined && cid !== null && cid !== '') {
          createdIds.push(cid);
          if (undoLog) undoLog.push({ op: 'delete_line', id: cid });
        }
        assertCanExecute();
      }
      for (const polygon of route.chamfers) {
        const fid = await createSolidCopperFillMil(layerId, p.net, polygon, undoLog);
        createdIds.push(fid);
        createdFillIds.push(fid);
      }
      const mainPiece = route.pieces[mainIdx];
      const pureFillBridge =
        route.pieces.length === 1 &&
        route.chamfers.length > 0 &&
        Boolean(route.original) &&
        isSameLineMil(mainPiece, route.original, 1e-2);
      if (!pureFillBridge) {
        await assertWriteAllowed();
        const modRes = await eda.pcb_PrimitiveLine.modify(match.id, {
          startX: mainPiece.sx,
          startY: mainPiece.sy,
          endX: mainPiece.ex,
          endY: mainPiece.ey,
          lineWidth: mainPiece.width,
        });
        if (modRes === false) {
          throw new Error('SHOVE_TRACE_MODIFY_FAILED');
        }
        modifiedIds.push(match.id);
        if (undoLog) {
          undoLog.push({
            op: 'restore_line',
            id: match.id,
            prev: {
              startX: match.sx,
              startY: match.sy,
              endX: match.ex,
              endY: match.ey,
              lineWidth: isFiniteNum(match.width) ? match.width : route.original.width,
            },
          });
        }
        assertCanExecute();
      }
    }
    const targetW = toFiniteNum(
      p.target_width_mil !== undefined
        ? p.target_width_mil
        : p.target_width_mm !== undefined
          ? Number(p.target_width_mm) * MM_TO_MIL
          : undefined,
    );
    return {
      status: 'applied',
      kind,
      primitiveId: modifiedIds[0] || createdIds[0] || null,
      primitiveIds: modifiedIds.concat(createdIds),
      modifiedIds,
      createdIds,
      createdFillIds,
      segmentCount: matchedPlan.length,
      fromWidthMil: isFiniteNum(matchedPlan[0].match.width) ? matchedPlan[0].match.width : null,
      toWidthMil: isFiniteNum(targetW) ? Math.max(maxWidthMil, targetW) : maxWidthMil,
    };
  }

  async function applyCopperStrapPatch(p, undoLog) {
    const kind = ADD_COPPER_STRAP_KIND;
    if (!hasTraceCreateApi()) {
      return { status: 'skipped', kind, reason: 'PRIMITIVE_LINE_API_UNAVAILABLE' };
    }
    const layerId = resolveLayerId(p);
    if (typeof p.net !== 'string' || !p.net || layerId === undefined) {
      return { status: 'skipped', kind, reason: 'INVALID_COPPER_STRAP_PATCH' };
    }
    const pieces = [];
    const routes = parseRouteListMil(p);
    if (routes && routes.length > 0) {
      for (let i = 0; i < routes.length; i += 1) {
        for (let j = 0; j < routes[i].pieces.length; j += 1) {
          pieces.push(routes[i].pieces[j]);
        }
      }
    } else {
      const sMil = readPoint(p.start_mil);
      const eMil = readPoint(p.end_mil);
      const sMm = !sMil ? readPoint(p.start_mm) : null;
      const eMm = !eMil ? readPoint(p.end_mm) : null;
      const a = sMil || (sMm ? { x: sMm.x * MM_TO_MIL, y: sMm.y * MM_TO_MIL } : null);
      const b = eMil || (eMm ? { x: eMm.x * MM_TO_MIL, y: eMm.y * MM_TO_MIL } : null);
      let wMil = toFiniteNum(
        p.target_width_mil !== undefined ? p.target_width_mil : p.line_width_mil,
      );
      if (!isFiniteNum(wMil)) {
        const wMm = toFiniteNum(
          p.target_width_mm !== undefined
            ? p.target_width_mm
            : p.params && p.params.target_width_mm,
        );
        if (isFiniteNum(wMm)) wMil = wMm * MM_TO_MIL;
      }
      if (a && b && isFiniteNum(wMil) && wMil > 0 && wMil <= MAX_TRACE_WIDTH_MIL) {
        const len = Math.hypot(b.x - a.x, b.y - a.y);
        if (len > 1e-4) {
          pieces.push({ sx: a.x, sy: a.y, ex: b.x, ey: b.y, width: wMil, len });
        }
      }
    }
    if (pieces.length === 0) {
      return { status: 'skipped', kind, reason: 'INVALID_COPPER_STRAP_PATCH' };
    }
    const createdIds = [];
    let maxWidthMil = 0;
    for (let i = 0; i < pieces.length; i += 1) {
      const piece = pieces[i];
      if (piece.width > maxWidthMil) maxWidthMil = piece.width;
      await assertWriteAllowed();
      const created = await eda.pcb_PrimitiveLine.create(
        p.net,
        layerId,
        piece.sx,
        piece.sy,
        piece.ex,
        piece.ey,
        piece.width,
        false,
      );
      if (created === false || created === null) {
        throw new Error('STRAP_CREATE_FAILED');
      }
      const cid = callState(created, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
      if (cid !== undefined && cid !== null && cid !== '') {
        createdIds.push(cid);
        if (undoLog) undoLog.push({ op: 'delete_line', id: cid });
      }
      assertCanExecute();
    }
    return {
      status: 'applied',
      kind,
      primitiveId: createdIds[0] || null,
      primitiveIds: createdIds,
      createdIds,
      segmentCount: pieces.length,
      toWidthMil: maxWidthMil,
    };
  }

