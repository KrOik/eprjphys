  function parseEsdSegmentsMil(p) {
    const params = p && p.params && typeof p.params === 'object' ? p.params : {};
    const rawSegs = Array.isArray(p.segments_mil)
      ? { list: p.segments_mil, k: 1 }
      : Array.isArray(params.segments_mil)
        ? { list: params.segments_mil, k: 1 }
        : Array.isArray(p.segments_mm)
          ? { list: p.segments_mm, k: MM_TO_MIL }
          : Array.isArray(params.segments_mm)
            ? { list: params.segments_mm, k: MM_TO_MIL }
            : null;
    const out = [];
    if (rawSegs) {
      for (let i = 0; i < rawSegs.list.length; i += 1) {
        const item = rawSegs.list[i];
        const k = rawSegs.k;
        if (Array.isArray(item) && item.length >= 4 && typeof item[0] === 'number') {
          const sx = toFiniteNum(item[0]) * k;
          const sy = toFiniteNum(item[1]) * k;
          const ex = toFiniteNum(item[2]) * k;
          const ey = toFiniteNum(item[3]) * k;
          if ([sx, sy, ex, ey].every(isFiniteNum) && Math.hypot(ex - sx, ey - sy) > 1e-4) {
            out.push({ sx, sy, ex, ey, net: '', layerId: undefined });
          }
        } else if (Array.isArray(item) && item.length >= 2 && Array.isArray(item[0])) {
          const a = scalePoint(item[0], k);
          const b = scalePoint(item[1], k);
          if (a && b && Math.hypot(b.x - a.x, b.y - a.y) > 1e-4) {
            out.push({ sx: a.x, sy: a.y, ex: b.x, ey: b.y, net: '', layerId: undefined });
          }
        } else if (item && typeof item === 'object') {
          const a =
            scalePoint(item.start_mil, 1) ||
            scalePoint(item.start_mm, MM_TO_MIL) ||
            scalePoint(item.start || { x: item.sx ?? item.x1, y: item.sy ?? item.y1 }, k);
          const b =
            scalePoint(item.end_mil, 1) ||
            scalePoint(item.end_mm, MM_TO_MIL) ||
            scalePoint(item.end || { x: item.ex ?? item.x2, y: item.ey ?? item.y2 }, k);
          if (a && b && Math.hypot(b.x - a.x, b.y - a.y) > 1e-4) {
            out.push({
              sx: a.x,
              sy: a.y,
              ex: b.x,
              ey: b.y,
              net: typeof item.net === 'string' ? item.net : '',
              layerId: resolveLayerId(item),
            });
          }
        }
      }
    }
    if (out.length === 0) {
      const a = scalePoint(p.start_mil, 1) || scalePoint(p.start_mm || params.start_mm, MM_TO_MIL);
      const b = scalePoint(p.end_mil, 1) || scalePoint(p.end_mm || params.end_mm, MM_TO_MIL);
      if (a && b && Math.hypot(b.x - a.x, b.y - a.y) > 1e-4) {
        out.push({ sx: a.x, sy: a.y, ex: b.x, ey: b.y, net: '', layerId: undefined });
      }
    }
    return out;
  }

  async function applySplitEsdBypassPatch(p, undoLog) {
    const kind = SPLIT_ESD_BYPASS_KIND;
    if (
      typeof eda === 'undefined' ||
      !eda ||
      !eda.pcb_PrimitiveLine ||
      typeof eda.pcb_PrimitiveLine.getAll !== 'function' ||
      !hasTraceDeleteApi()
    ) {
      return { status: 'skipped', kind, reason: 'PRIMITIVE_LINE_API_UNAVAILABLE' };
    }
    const params = p && p.params && typeof p.params === 'object' ? p.params : {};
    const segs = parseEsdSegmentsMil(p);
    if (!segs || segs.length === 0) {
      return { status: 'skipped', kind, reason: 'INVALID_SPLIT_ESD_PATCH' };
    }
    const baseNet = String(firstDefined(p.net, params.net, '')).trim();
    const baseLayerId =
      resolveLayerId(p) !== undefined ? resolveLayerId(p) : resolveLayerId(params);
    const tolRaw = toFiniteNum(firstDefined(p.match_tol_mil, params.match_tol_mil));
    const tol = isFiniteNum(tolRaw) && tolRaw > 0 ? Math.min(tolRaw, 50) : 4.0;

    const linesCache = new Map();
    const matchedLines = [];
    const seenIds = new Set();
    for (let i = 0; i < segs.length; i += 1) {
      assertCanExecute();
      const seg = segs[i];
      const net = seg.net || baseNet;
      const layerId = seg.layerId !== undefined ? seg.layerId : baseLayerId;
      const cacheKey = net + '|' + (layerId !== undefined ? layerId : 'all');
      let netLines = linesCache.get(cacheKey);
      if (!netLines) {
        try {
          const fetched = await eda.pcb_PrimitiveLine.getAll(net || undefined, layerId);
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
          net,
          start_mil: [seg.sx, seg.sy],
          end_mil: [seg.ex, seg.ey],
          match_tol_mil: tol,
        },
        layerId, seenIds,
      );
      if (match) {
        seenIds.add(match.id);
        matchedLines.push({ match, fallbackNet: net, fallbackLayerId: layerId });
      }
    }

    if (matchedLines.length === 0) {
      return { status: 'skipped', kind, reason: 'ESD_BYPASS_TRACE_NOT_FOUND' };
    }
    const matchedIds = [];
    for (let i = 0; i < matchedLines.length; i += 1) {
      const { match, fallbackNet, fallbackLayerId } = matchedLines[i];
      await assertWriteAllowed();
      const delRes = await eda.pcb_PrimitiveLine.delete(match.id);
      if (delRes === false) {
        throw new Error('ESD_BYPASS_DELETE_FAILED');
      }
      matchedIds.push(match.id);
      if (undoLog) {
        undoLog.push({
          op: 'recreate_line',
          id: match.id,
          net: typeof match.net === 'string' && match.net ? match.net : fallbackNet,
          layerId: isFiniteNum(match.layer) ? match.layer : (fallbackLayerId !== undefined ? fallbackLayerId : 1),
          sx: match.sx,
          sy: match.sy,
          ex: match.ex,
          ey: match.ey,
          width: isFiniteNum(match.width) && match.width > 0 ? match.width : 6,
          lock: false,
        });
      }
      assertCanExecute();
    }
    return {
      status: 'applied',
      kind,
      refdes: String(firstDefined(p.refdes, params.refdes, '')),
      net: baseNet,
      deletedIds: matchedIds,
      segmentCount: matchedIds.length,
      primitiveId: matchedIds[0],
      primitiveIds: [],
    };
  }

  async function applyTeardropPourPatch(p, undoLog) {
    const kind = ADD_TEARDROP_POUR_KIND;
    const params = p && p.params && typeof p.params === 'object' ? p.params : {};
    const net = String(firstDefined(p.net, params.net, '')).trim();
    const layerId = resolveLayerId(p) !== undefined ? resolveLayerId(p) : resolveLayerId(params);
    if (!net || layerId === undefined) {
      return { status: 'skipped', kind, reason: 'INVALID_TEARDROP_POUR_PATCH' };
    }
    const polyPts = parsePolygonPointsMil(p, params);
    if (!polyPts || polyPts.length < 3) {
      return { status: 'skipped', kind, reason: 'INVALID_TEARDROP_POUR_PATCH' };
    }
    if (
      typeof eda === 'undefined' ||
      !eda ||
      !eda.pcb_PrimitiveFill ||
      typeof eda.pcb_PrimitiveFill.create !== 'function' ||
      !eda.pcb_MathPolygon ||
      typeof eda.pcb_MathPolygon.createPolygon !== 'function'
    ) {
      return {
        status: 'skipped',
        kind,
        reason: 'TEARDROP_POUR_API_UNAVAILABLE',
        degraded: true,
      };
    }

    const fid = await createSolidCopperFillMil(layerId, net, polyPts, undoLog);
    return {
      status: 'applied',
      kind,
      net,
      layerId,
      backend: 'pcb_PrimitiveFill',
      degraded: false,
      createdFillIds: [fid],
      createdLineIds: [],
      primitiveId: fid,
      primitiveIds: [fid],
    };
  }

