  function parseMeanderSegment(raw, scale) {
    if (Array.isArray(raw) && raw.length >= 5) {
      const sx = toFiniteNum(raw[0]) * scale;
      const sy = toFiniteNum(raw[1]) * scale;
      const ex = toFiniteNum(raw[2]) * scale;
      const ey = toFiniteNum(raw[3]) * scale;
      const width = toFiniteNum(raw[4]) * scale;
      if (![sx, sy, ex, ey, width].every(isFiniteNum) || width <= 0 || width > MAX_TRACE_WIDTH_MIL) {
        return null;
      }
      if (!(Math.hypot(ex - sx, ey - sy) > 1e-4)) return null;
      return { sx, sy, ex, ey, width };
    }
    if (raw && typeof raw === 'object') {
      const s = readPoint(raw.start_mil || raw.start_mm || raw.start || { x: raw.sx ?? raw.startX ?? raw.x1, y: raw.sy ?? raw.startY ?? raw.y1 });
      const e = readPoint(raw.end_mil || raw.end_mm || raw.end || { x: raw.ex ?? raw.endX ?? raw.x2, y: raw.ey ?? raw.endY ?? raw.y2 });
      const wRaw = firstDefined(raw.width_mil, raw.width_mm, raw.width, raw.lineWidth);
      const width = toFiniteNum(wRaw) * scale;
      if (!s || !e || !isFiniteNum(width) || width <= 0 || width > MAX_TRACE_WIDTH_MIL) return null;
      const sx = s.x * scale;
      const sy = s.y * scale;
      const ex = e.x * scale;
      const ey = e.y * scale;
      if (!(Math.hypot(ex - sx, ey - sy) > 1e-4)) return null;
      return { sx, sy, ex, ey, width };
    }
    return null;
  }

  function parseMeanderArc(raw, scale) {
    if (Array.isArray(raw) && raw.length >= 6) {
      const sx = toFiniteNum(raw[0]) * scale;
      const sy = toFiniteNum(raw[1]) * scale;
      const ex = toFiniteNum(raw[2]) * scale;
      const ey = toFiniteNum(raw[3]) * scale;
      const arcAngle = toFiniteNum(raw[4]);
      const width = toFiniteNum(raw[5]) * scale;
      if (![sx, sy, ex, ey, arcAngle, width].every(isFiniteNum) || width <= 0 || width > MAX_TRACE_WIDTH_MIL) {
        return null;
      }
      if (Math.abs(arcAngle) < 1e-4) return null;
      return { sx, sy, ex, ey, arcAngle, width };
    }
    if (raw && typeof raw === 'object') {
      const s = readPoint(raw.start_mil || raw.start_mm || raw.start || { x: raw.sx ?? raw.startX ?? raw.x1, y: raw.sy ?? raw.startY ?? raw.y1 });
      const e = readPoint(raw.end_mil || raw.end_mm || raw.end || { x: raw.ex ?? raw.endX ?? raw.x2, y: raw.ey ?? raw.endY ?? raw.y2 });
      const arcAngle = toFiniteNum(firstDefined(raw.arcAngle, raw.arc_angle, raw.arc_angle_deg, raw.angle_deg, raw.angle));
      const wRaw = firstDefined(raw.width_mil, raw.width_mm, raw.width, raw.lineWidth);
      const width = toFiniteNum(wRaw) * scale;
      if (!s || !e || !isFiniteNum(arcAngle) || Math.abs(arcAngle) < 1e-4 || !isFiniteNum(width) || width <= 0 || width > MAX_TRACE_WIDTH_MIL) {
        return null;
      }
      return { sx: s.x * scale, sy: s.y * scale, ex: e.x * scale, ey: e.y * scale, arcAngle, width };
    }
    return null;
  }

  function parseMeanderEditsMil(p) {
    const params = p && p.params && typeof p.params === 'object' ? p.params : null;
    const rawList = Array.isArray(p.meander_edits)
      ? p.meander_edits
      : Array.isArray(p.edits)
        ? p.edits
        : params && Array.isArray(params.meander_edits)
          ? params.meander_edits
          : [p];
    const edits = [];
    for (let i = 0; i < rawList.length; i += 1) {
      const item = rawList[i];
      if (!item || typeof item !== 'object') return null;
      const net = typeof item.net === 'string' && item.net ? item.net : (typeof p.net === 'string' ? p.net : '');
      const layerId = resolveLayerId(item) !== undefined ? resolveLayerId(item) : resolveLayerId(p);
      if (!net || layerId === undefined) return null;

      let orig = null;
      if (item.original_mil !== undefined) {
        orig = parseMeanderSegment(item.original_mil, 1);
      } else if (item.original_mm !== undefined) {
        orig = parseMeanderSegment(item.original_mm, MM_TO_MIL);
      } else if (item.original !== undefined) {
        orig = parseMeanderSegment(item.original, 1);
      }
      if (!orig) return null;

      const rawLines = Array.isArray(item.lines_mil)
        ? { list: item.lines_mil, scale: 1 }
        : Array.isArray(item.lines_mm)
          ? { list: item.lines_mm, scale: MM_TO_MIL }
          : { list: [], scale: 1 };
      const lines = [];
      for (let j = 0; j < rawLines.list.length; j += 1) {
        const seg = parseMeanderSegment(rawLines.list[j], rawLines.scale);
        if (!seg) return null;
        lines.push(seg);
      }

      const rawArcs = Array.isArray(item.arcs_mil)
        ? { list: item.arcs_mil, scale: 1 }
        : Array.isArray(item.arcs_mm)
          ? { list: item.arcs_mm, scale: MM_TO_MIL }
          : { list: [], scale: 1 };
      const arcs = [];
      for (let j = 0; j < rawArcs.list.length; j += 1) {
        const arc = parseMeanderArc(rawArcs.list[j], rawArcs.scale);
        if (!arc) return null;
        arcs.push(arc);
      }

      if (lines.length === 0 && arcs.length === 0) return null;
      edits.push({ net, layerId, original: orig, lines, arcs });
    }
    return edits.length > 0 ? edits : null;
  }

  function requireCreatedId(created, error) {
    const id = typeof created === 'string' ? created :
      callState(created, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
    if (typeof id !== 'string' || !id.trim()) throw new Error(error);
    return id;
  }

  async function applyMeanderTracePatch(p, undoLog) {
    const kind = MEANDER_TRACE_KIND;
    if (
      typeof eda === 'undefined' ||
      !eda ||
      !eda.pcb_PrimitiveLine ||
      typeof eda.pcb_PrimitiveLine.getAll !== 'function' ||
      !hasTraceCreateApi() ||
      !hasTraceDeleteApi()
    ) {
      return { status: 'skipped', kind, reason: 'PRIMITIVE_LINE_API_UNAVAILABLE' };
    }
    const edits = parseMeanderEditsMil(p);
    if (!edits || edits.length === 0) {
      return { status: 'skipped', kind, reason: 'INVALID_MEANDER_TRACE_PATCH' };
    }
    const needsArc = edits.some((e) => e.arcs.length > 0);
    if (needsArc && !hasArcCreateApi()) {
      return { status: 'skipped', kind, reason: 'PRIMITIVE_ARC_API_UNAVAILABLE' };
    }

    const linesCache = new Map();
    const usedIds = new Set();
    const matchedPlan = [];
    for (let i = 0; i < edits.length; i += 1) {
      assertCanExecute();
      const edit = edits[i];
      const cacheKey = edit.net + '|' + edit.layerId;
      let netLines = linesCache.get(cacheKey);
      if (!netLines) {
        try {
          const fetched = await eda.pcb_PrimitiveLine.getAll(edit.net, edit.layerId);
          netLines = indexLines(Array.isArray(fetched) ? fetched : []);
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
        linesCache.set(cacheKey, netLines);
      }
      const match = findMatchingLine(
        netLines,
        {
          net: edit.net,
          start_mil: [edit.original.sx, edit.original.sy],
          end_mil: [edit.original.ex, edit.original.ey],
          match_tol_mil: p.match_tol_mil,
        },
        edit.layerId, usedIds,
      );
      if (!match) {
        return { status: 'skipped', kind, reason: 'TRACE_SEGMENT_NOT_FOUND' };
      }
      usedIds.add(match.id);
      matchedPlan.push({ edit, match });
    }

    const params = p && p.params && typeof p.params === 'object' ? p.params : {};
    const lock = p.lock === true || params.lock === true;
    const deletedIds = [];
    const createdLineIds = [];
    const createdArcIds = [];
    const touchedNets = new Set();
    for (let i = 0; i < matchedPlan.length; i += 1) {
      const { edit, match } = matchedPlan[i];
      touchedNets.add(edit.net);
      await assertWriteAllowed();
      const delRes = await eda.pcb_PrimitiveLine.delete(match.id);
      if (delRes !== true) {
        throw new Error('MEANDER_DELETE_FAILED');
      }
      deletedIds.push(match.id);
      if (undoLog) {
        undoLog.push({
          op: 'recreate_line',
          id: match.id,
          net: edit.net,
          layerId: isFiniteNum(match.layer) ? match.layer : edit.layerId,
          sx: match.sx,
          sy: match.sy,
          ex: match.ex,
          ey: match.ey,
          width: isFiniteNum(match.width) ? match.width : edit.original.width,
          lock: false,
        });
      }
      assertCanExecute();

      for (let j = 0; j < edit.lines.length; j += 1) {
        const seg = edit.lines[j];
        await assertWriteAllowed();
        const created = await eda.pcb_PrimitiveLine.create(
          edit.net,
          edit.layerId,
          seg.sx,
          seg.sy,
          seg.ex,
          seg.ey,
          seg.width,
          Boolean(lock),
        );
        const cid = requireCreatedId(created, 'MEANDER_LINE_CREATE_FAILED');
        createdLineIds.push(cid);
        if (undoLog) undoLog.push({ op: 'delete_line', id: cid });
        assertCanExecute();
      }

      for (let j = 0; j < edit.arcs.length; j += 1) {
        const arc = edit.arcs[j];
        await assertWriteAllowed();
        const createdArc = await eda.pcb_PrimitiveArc.create(
          edit.net,
          edit.layerId,
          arc.sx,
          arc.sy,
          arc.ex,
          arc.ey,
          arc.arcAngle,
          arc.width,
          1,
          Boolean(lock),
        );
        const aid = requireCreatedId(createdArc, 'MEANDER_ARC_CREATE_FAILED');
        createdArcIds.push(aid);
        if (undoLog) undoLog.push({ op: 'delete_arc', id: aid });
        assertCanExecute();
      }
    }

    const allCreated = createdLineIds.concat(createdArcIds);
    return {
      status: 'applied',
      kind,
      net: p.net || (matchedPlan[0] && matchedPlan[0].edit.net) || '',
      nets: Array.from(touchedNets),
      primitiveId: allCreated[0] || null,
      primitiveIds: allCreated,
      deletedIds,
      createdLineIds,
      createdArcIds,
      segmentCount: matchedPlan.length,
      lineCount: createdLineIds.length,
      arcCount: createdArcIds.length,
      locked: Boolean(lock),
    };
  }

