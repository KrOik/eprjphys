  function parseAnchorSpanLine(raw, defaultWidthMil, scale) {
    if (Array.isArray(raw) && raw.length >= 4) {
      const sx = toFiniteNum(raw[0]) * scale;
      const sy = toFiniteNum(raw[1]) * scale;
      const ex = toFiniteNum(raw[2]) * scale;
      const ey = toFiniteNum(raw[3]) * scale;
      const width =
        raw.length >= 5 && isFiniteNum(toFiniteNum(raw[4]))
          ? toFiniteNum(raw[4]) * scale
          : defaultWidthMil;
      if (![sx, sy, ex, ey, width].every(isFiniteNum) || width <= 0 || width > MAX_TRACE_WIDTH_MIL) {
        return null;
      }
      if (!(Math.hypot(ex - sx, ey - sy) > 1e-4)) return null;
      return { sx, sy, ex, ey, width };
    }
    if (raw && typeof raw === 'object') {
      const s =
        scalePoint(raw.start_mil, 1) ||
        scalePoint(raw.start_mm, MM_TO_MIL) ||
        scalePoint(raw.start || { x: raw.sx ?? raw.startX ?? raw.x1, y: raw.sy ?? raw.startY ?? raw.y1 }, scale);
      const e =
        scalePoint(raw.end_mil, 1) ||
        scalePoint(raw.end_mm, MM_TO_MIL) ||
        scalePoint(raw.end || { x: raw.ex ?? raw.endX ?? raw.x2, y: raw.ey ?? raw.endY ?? raw.y2 }, scale);
      let width = toFiniteNum(raw.width_mil);
      if (!isFiniteNum(width)) {
        const wMm = toFiniteNum(raw.width_mm);
        width = isFiniteNum(wMm)
          ? wMm * MM_TO_MIL
          : isFiniteNum(toFiniteNum(firstDefined(raw.width, raw.lineWidth)))
            ? toFiniteNum(firstDefined(raw.width, raw.lineWidth)) * scale
            : defaultWidthMil;
      }
      if (!s || !e || !isFiniteNum(width) || width <= 0 || width > MAX_TRACE_WIDTH_MIL) return null;
      if (!(Math.hypot(e.x - s.x, e.y - s.y) > 1e-4)) return null;
      return { sx: s.x, sy: s.y, ex: e.x, ey: e.y, width };
    }
    return null;
  }

  function parseAnchorSpanArc(raw, defaultWidthMil, scale) {
    if (Array.isArray(raw) && raw.length >= 5) {
      const sx = toFiniteNum(raw[0]) * scale;
      const sy = toFiniteNum(raw[1]) * scale;
      const ex = toFiniteNum(raw[2]) * scale;
      const ey = toFiniteNum(raw[3]) * scale;
      const arcAngle = toFiniteNum(raw[4]);
      const width =
        raw.length >= 6 && isFiniteNum(toFiniteNum(raw[5]))
          ? toFiniteNum(raw[5]) * scale
          : defaultWidthMil;
      if (![sx, sy, ex, ey, arcAngle, width].every(isFiniteNum) || width <= 0 || width > MAX_TRACE_WIDTH_MIL) {
        return null;
      }
      if (Math.abs(arcAngle) < 1e-4) return null;
      return { sx, sy, ex, ey, arcAngle, width };
    }
    if (raw && typeof raw === 'object') {
      const s =
        scalePoint(raw.start_mil, 1) ||
        scalePoint(raw.start_mm, MM_TO_MIL) ||
        scalePoint(raw.start || { x: raw.sx ?? raw.startX ?? raw.x1, y: raw.sy ?? raw.startY ?? raw.y1 }, scale);
      const e =
        scalePoint(raw.end_mil, 1) ||
        scalePoint(raw.end_mm, MM_TO_MIL) ||
        scalePoint(raw.end || { x: raw.ex ?? raw.endX ?? raw.x2, y: raw.ey ?? raw.endY ?? raw.y2 }, scale);
      const arcAngle = toFiniteNum(
        firstDefined(raw.angleDeg, raw.arcAngle, raw.arc_angle, raw.arc_angle_deg, raw.angle_deg, raw.angle),
      );
      let width = toFiniteNum(raw.width_mil);
      if (!isFiniteNum(width)) {
        const wMm = toFiniteNum(raw.width_mm);
        width = isFiniteNum(wMm)
          ? wMm * MM_TO_MIL
          : isFiniteNum(toFiniteNum(firstDefined(raw.width, raw.lineWidth)))
            ? toFiniteNum(firstDefined(raw.width, raw.lineWidth)) * scale
            : defaultWidthMil;
      }
      if (!s || !e || !isFiniteNum(arcAngle) || Math.abs(arcAngle) < 1e-4 || !isFiniteNum(width) || width <= 0 || width > MAX_TRACE_WIDTH_MIL) {
        return null;
      }
      return { sx: s.x, sy: s.y, ex: e.x, ey: e.y, arcAngle, width };
    }
    return null;
  }

  function parseAnchorSpanOldSegmentsMil(p, params) {
    const rawSegs = Array.isArray(p.old_segments_mil)
      ? { list: p.old_segments_mil, k: 1 }
      : Array.isArray(params.old_segments_mil)
        ? { list: params.old_segments_mil, k: 1 }
        : Array.isArray(p.old_segments_mm)
          ? { list: p.old_segments_mm, k: MM_TO_MIL }
          : Array.isArray(params.old_segments_mm)
            ? { list: params.old_segments_mm, k: MM_TO_MIL }
            : null;
    if (!rawSegs || rawSegs.list.length === 0) return [];
    const out = [];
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
      } else if (item && typeof item === 'object') {
        const a =
          scalePoint(item.start_mil, 1) ||
          scalePoint(item.start_mm, MM_TO_MIL) ||
          scalePoint(item.start || { x: item.sx ?? item.startX ?? item.x1, y: item.sy ?? item.startY ?? item.y1 }, k);
        const b =
          scalePoint(item.end_mil, 1) ||
          scalePoint(item.end_mm, MM_TO_MIL) ||
          scalePoint(item.end || { x: item.ex ?? item.endX ?? item.x2, y: item.ey ?? item.endY ?? item.y2 }, k);
        if (a && b && Math.hypot(b.x - a.x, b.y - a.y) > 1e-4) {
          out.push({
            sx: a.x,
            sy: a.y,
            ex: b.x,
            ey: b.y,
            net: typeof item.net === 'string' ? item.net.trim() : '',
            layerId: resolveLayerId(item),
          });
        }
      }
    }
    return out.length === rawSegs.list.length ? out : [];
  }

  function parseAnchorSpanTracksMil(p, params) {
    const rawTracks = Array.isArray(p.tracks_mil)
      ? { list: p.tracks_mil, k: 1 }
      : Array.isArray(params.tracks_mil)
        ? { list: params.tracks_mil, k: 1 }
        : Array.isArray(p.tracks_mm)
          ? { list: p.tracks_mm, k: MM_TO_MIL }
          : Array.isArray(params.tracks_mm)
            ? { list: params.tracks_mm, k: MM_TO_MIL }
            : null;
    if (!rawTracks) return [];
    const baseNet = String(firstDefined(p.net, params.net, '')).trim();
    const baseLayerId =
      resolveLayerId(p) !== undefined ? resolveLayerId(p) : resolveLayerId(params);
    const tracks = [];
    for (let i = 0; i < rawTracks.list.length; i += 1) {
      const tr = rawTracks.list[i];
      if (!tr || typeof tr !== 'object') return null;
      const net = String(firstDefined(tr.net, baseNet, '')).trim();
      const layerId = resolveLayerId(tr) !== undefined ? resolveLayerId(tr) : baseLayerId;
      if (!net || layerId === undefined) return null;

      let defaultWidthMil = toFiniteNum(tr.width_mil);
      if (!isFiniteNum(defaultWidthMil)) {
        const wMm = toFiniteNum(tr.width_mm);
        if (isFiniteNum(wMm)) {
          defaultWidthMil = wMm * MM_TO_MIL;
        } else {
          const wFallback = toFiniteNum(firstDefined(tr.width, tr.lineWidth));
          if (isFiniteNum(wFallback)) defaultWidthMil = wFallback * rawTracks.k;
        }
      }

      const rawLines = Array.isArray(tr.lines_mil)
        ? { list: tr.lines_mil, k: 1 }
        : Array.isArray(tr.lines_mm)
          ? { list: tr.lines_mm, k: MM_TO_MIL }
          : Array.isArray(tr.lines)
            ? { list: tr.lines, k: rawTracks.k }
            : { list: [], k: rawTracks.k };
      const lines = [];
      for (let j = 0; j < rawLines.list.length; j += 1) {
        const seg = parseAnchorSpanLine(rawLines.list[j], defaultWidthMil, rawLines.k);
        if (!seg) return null;
        lines.push(seg);
      }

      const rawArcs = Array.isArray(tr.arcs_mil)
        ? { list: tr.arcs_mil, k: 1 }
        : Array.isArray(tr.arcs_mm)
          ? { list: tr.arcs_mm, k: MM_TO_MIL }
          : Array.isArray(tr.arcs)
            ? { list: tr.arcs, k: rawTracks.k }
            : { list: [], k: rawTracks.k };
      const arcs = [];
      for (let j = 0; j < rawArcs.list.length; j += 1) {
        const arc = parseAnchorSpanArc(rawArcs.list[j], defaultWidthMil, rawArcs.k);
        if (!arc) return null;
        arcs.push(arc);
      }

      if (lines.length === 0 && arcs.length === 0) return null;
      tracks.push({ net, layerId, lines, arcs });
    }
    return tracks;
  }

  function parseAnchorSpanViasMil(p, params) {
    const rawVias = Array.isArray(p.vias_mil)
      ? { list: p.vias_mil, k: 1 }
      : Array.isArray(params.vias_mil)
        ? { list: params.vias_mil, k: 1 }
        : Array.isArray(p.vias_mm)
          ? { list: p.vias_mm, k: MM_TO_MIL }
          : Array.isArray(params.vias_mm)
            ? { list: params.vias_mm, k: MM_TO_MIL }
            : null;
    if (!rawVias) return [];
    const baseNet = String(firstDefined(p.net, params.net, '')).trim();
    const vias = [];
    for (let i = 0; i < rawVias.list.length; i += 1) {
      const v = rawVias.list[i];
      if (!v || typeof v !== 'object') return null;
      const net = String(firstDefined(v.net, baseNet, '')).trim();
      const x = isFiniteNum(toFiniteNum(v.x_mil))
        ? toFiniteNum(v.x_mil)
        : isFiniteNum(toFiniteNum(v.x_mm))
          ? toFiniteNum(v.x_mm) * MM_TO_MIL
          : toFiniteNum(v.x) * rawVias.k;
      const y = isFiniteNum(toFiniteNum(v.y_mil))
        ? toFiniteNum(v.y_mil)
        : isFiniteNum(toFiniteNum(v.y_mm))
          ? toFiniteNum(v.y_mm) * MM_TO_MIL
          : toFiniteNum(v.y) * rawVias.k;
      const drill = isFiniteNum(toFiniteNum(firstDefined(v.drill_mil, v.hole_mil)))
        ? toFiniteNum(firstDefined(v.drill_mil, v.hole_mil))
        : isFiniteNum(toFiniteNum(firstDefined(v.drill_mm, v.hole_mm)))
          ? toFiniteNum(firstDefined(v.drill_mm, v.hole_mm)) * MM_TO_MIL
          : toFiniteNum(firstDefined(v.drill, v.hole)) * rawVias.k;
      const pad = isFiniteNum(toFiniteNum(firstDefined(v.pad_mil, v.diameter_mil)))
        ? toFiniteNum(firstDefined(v.pad_mil, v.diameter_mil))
        : isFiniteNum(toFiniteNum(firstDefined(v.pad_mm, v.diameter_mm)))
          ? toFiniteNum(firstDefined(v.pad_mm, v.diameter_mm)) * MM_TO_MIL
          : toFiniteNum(firstDefined(v.pad, v.diameter)) * rawVias.k;
      if (!net || ![x, y, drill, pad].every(isFiniteNum) || drill <= 0 || pad <= drill) {
        return null;
      }
      const viaTypeRaw = toFiniteNum(firstDefined(v.viaType, v.via_type));
      const viaType = isFiniteNum(viaTypeRaw) ? viaTypeRaw : 0;
      const startLayerId = toFiniteNum(firstDefined(v.startLayerId, v.start_layer_id));
      const endLayerId = toFiniteNum(firstDefined(v.endLayerId, v.end_layer_id));
      vias.push({
        net,
        x,
        y,
        drill,
        pad,
        viaType,
        startLayerId: isFiniteNum(startLayerId) ? startLayerId : null,
        endLayerId: isFiniteNum(endLayerId) ? endLayerId : null,
      });
    }
    return vias;
  }

  async function applyRouteAnchorSpanPatch(p, undoLog) {
    const kind = ROUTE_ANCHOR_SPAN_KIND;
    const params = p && p.params && typeof p.params === 'object' ? p.params : {};
    const lock =
      p.lock !== undefined
        ? Boolean(p.lock)
        : params.lock !== undefined
          ? Boolean(params.lock)
          : true;
    const replaceExisting =
      p.replace_existing_span !== undefined
        ? Boolean(p.replace_existing_span)
        : Boolean(params.replace_existing_span);

    const tracks = parseAnchorSpanTracksMil(p, params);
    const vias = parseAnchorSpanViasMil(p, params);
    if (tracks === null || vias === null || (tracks.length === 0 && vias.length === 0)) {
      return { status: 'skipped', kind, reason: 'INVALID_ROUTE_ANCHOR_SPAN_PATCH' };
    }

    const needsLines = tracks.some((t) => t.lines.length > 0);
    const needsArcs = tracks.some((t) => t.arcs.length > 0);
    const needsVias = vias.length > 0;
    const oldSegments = replaceExisting ? parseAnchorSpanOldSegmentsMil(p, params) : [];
    if (replaceExisting && !oldSegments.length) {
      return { status: 'skipped', kind, reason: 'INVALID_ROUTE_ANCHOR_SPAN_PATCH' };
    }

    if (needsLines && !hasTraceCreateApi()) {
      return { status: 'skipped', kind, reason: 'PRIMITIVE_LINE_API_UNAVAILABLE' };
    }
    if (needsArcs && !hasArcCreateApi()) {
      return { status: 'skipped', kind, reason: 'PRIMITIVE_ARC_API_UNAVAILABLE' };
    }
    if (
      needsVias &&
      (typeof eda === 'undefined' ||
        !eda ||
        !eda.pcb_PrimitiveVia ||
        typeof eda.pcb_PrimitiveVia.create !== 'function')
    ) {
      return { status: 'skipped', kind, reason: 'PRIMITIVE_VIA_API_UNAVAILABLE' };
    }
    if (
      oldSegments.length > 0 &&
      (typeof eda === 'undefined' ||
        !eda ||
        !eda.pcb_PrimitiveLine ||
        typeof eda.pcb_PrimitiveLine.getAll !== 'function' ||
        !hasTraceDeleteApi())
    ) {
      return { status: 'skipped', kind, reason: 'PRIMITIVE_LINE_API_UNAVAILABLE' };
    }

    const deletedIds = [];
    if (oldSegments.length > 0) {
      const baseNet = String(firstDefined(p.net, params.net, '')).trim();
      const baseLayerId =
        resolveLayerId(p) !== undefined ? resolveLayerId(p) : resolveLayerId(params);
      const tolRaw = toFiniteNum(firstDefined(p.match_tol_mil, params.match_tol_mil));
      const tol = isFiniteNum(tolRaw) && tolRaw > 0 ? Math.min(tolRaw, 50) : DEFAULT_TRACE_MATCH_TOL_MIL;
      const linesCache = new Map();
      const seenIds = new Set();
      const toDeleteEntries = [];
      for (let i = 0; i < oldSegments.length; i += 1) {
        assertCanExecute();
        const seg = oldSegments[i];
        const segNet = seg.net || baseNet;
        const segLayerId = seg.layerId !== undefined ? seg.layerId : baseLayerId;
        const cacheKey = segNet + '|' + (segLayerId !== undefined ? segLayerId : 'all');
        let netLines = linesCache.get(cacheKey);
        if (!netLines) {
          try {
            const fetched = await eda.pcb_PrimitiveLine.getAll(segNet || undefined, segLayerId);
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
            net: segNet,
            start_mil: [seg.sx, seg.sy],
            end_mil: [seg.ex, seg.ey],
            match_tol_mil: tol,
          },
          segLayerId, seenIds,
        );
        if (!match) return { status: 'skipped', kind, reason: 'TRACE_SEGMENT_NOT_FOUND' };
        seenIds.add(match.id);
        toDeleteEntries.push({ match, fallbackNet: segNet, fallbackLayerId: segLayerId });
      }
      for (let i = 0; i < toDeleteEntries.length; i += 1) {
        const { match, fallbackNet, fallbackLayerId } = toDeleteEntries[i];
        await assertWriteAllowed();
        const delRes = await eda.pcb_PrimitiveLine.delete(match.id);
        if (delRes !== true) {
          throw new Error('ANCHOR_SPAN_DELETE_FAILED');
        }
        deletedIds.push(match.id);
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
    }

    const createdLineIds = [];
    const createdArcIds = [];
    const createdViaIds = [];
    const touchedNets = new Set();

    for (let i = 0; i < tracks.length; i += 1) {
      const tr = tracks[i];
      touchedNets.add(tr.net);
      for (let j = 0; j < tr.lines.length; j += 1) {
        const seg = tr.lines[j];
        await assertWriteAllowed();
        const created = await eda.pcb_PrimitiveLine.create(
          tr.net,
          tr.layerId,
          seg.sx,
          seg.sy,
          seg.ex,
          seg.ey,
          seg.width,
          Boolean(lock),
        );
        const cid = requireCreatedId(created, 'ANCHOR_SPAN_LINE_CREATE_FAILED');
        createdLineIds.push(cid);
        if (undoLog) undoLog.push({ op: 'delete_line', id: cid });
        assertCanExecute();
      }
      for (let j = 0; j < tr.arcs.length; j += 1) {
        const arc = tr.arcs[j];
        await assertWriteAllowed();
        const createdArc = await eda.pcb_PrimitiveArc.create(
          tr.net,
          tr.layerId,
          arc.sx,
          arc.sy,
          arc.ex,
          arc.ey,
          arc.arcAngle,
          arc.width,
          1,
          Boolean(lock),
        );
        const aid = requireCreatedId(createdArc, 'ANCHOR_SPAN_ARC_CREATE_FAILED');
        createdArcIds.push(aid);
        if (undoLog) undoLog.push({ op: 'delete_arc', id: aid });
        assertCanExecute();
      }
    }

    for (let i = 0; i < vias.length; i += 1) {
      const v = vias[i];
      touchedNets.add(v.net);
      await assertWriteAllowed();
      const createdVia = await eda.pcb_PrimitiveVia.create(
        v.net,
        v.x,
        v.y,
        v.drill,
        v.pad,
        v.viaType,
        null,
        null,
        Boolean(lock),
      );
      const vid = requireCreatedId(createdVia, 'ANCHOR_SPAN_VIA_CREATE_FAILED');
      createdViaIds.push(vid);
      if (undoLog) undoLog.push({ op: 'delete_via', id: vid });
      assertCanExecute();
    }

    const allCreated = createdLineIds.concat(createdArcIds, createdViaIds);
    const netsList = Array.from(touchedNets);
    const primaryNet = String(firstDefined(p.net, params.net, netsList[0], '')).trim();
    const spanId = String(firstDefined(p.span_id, p.spanId, params.span_id, params.spanId, '')).trim();
    return {
      status: 'applied',
      kind,
      spanId,
      net: primaryNet,
      nets: netsList,
      primitiveId: allCreated[0] || null,
      primitiveIds: allCreated,
      deletedIds,
      createdLineIds,
      createdArcIds,
      createdViaIds,
      lineCount: createdLineIds.length,
      arcCount: createdArcIds.length,
      viaCount: createdViaIds.length,
      locked: Boolean(lock),
    };
  }

