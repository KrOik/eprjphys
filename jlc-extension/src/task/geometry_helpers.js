  function normalizePatchKind(p) {
    const raw = p && typeof p.kind === 'string' ? p.kind.trim().toLowerCase() : '';
    return raw || 'add_current_via';
  }

  function isFiniteNum(v) {
    return typeof v === 'number' && Number.isFinite(v);
  }

  function toFiniteNum(v) {
    if (v === null || v === undefined || v === '' || typeof v === 'boolean') return NaN;
    const n = Number(v);
    return Number.isFinite(n) ? n : NaN;
  }

  function clampNum(raw, min, max, fallback) {
    const n = toFiniteNum(raw);
    if (!isFiniteNum(n)) return fallback;
    if (n < min) return min;
    if (n > max) return max;
    return n;
  }

  function readPoint(raw) {
    if (Array.isArray(raw) && raw.length >= 2) {
      const x = toFiniteNum(raw[0]);
      const y = toFiniteNum(raw[1]);
      return isFiniteNum(x) && isFiniteNum(y) ? { x, y } : null;
    }
    if (raw && typeof raw === 'object') {
      const x = toFiniteNum(raw.x !== undefined ? raw.x : raw.x_mil);
      const y = toFiniteNum(raw.y !== undefined ? raw.y : raw.y_mil);
      return isFiniteNum(x) && isFiniteNum(y) ? { x, y } : null;
    }
    return null;
  }

  function resolveLayerId(p) {
    if (!p || typeof p !== 'object') return undefined;
    const direct = toFiniteNum(p.layer_id !== undefined ? p.layer_id : p.layerId);
    if (isFiniteNum(direct)) return direct;
    const low = typeof p.layer === 'string' ? p.layer.replace(/\s+/g, '').toLowerCase() : '';
    if (!low) return undefined;
    if (/^\d+$/.test(low)) return Number(low);
    if (low === 'top' || low === 'toplayer' || low === 'top_layer' || low === 'f.cu') return 1;
    if (low === 'bottom' || low === 'bottomlayer' || low === 'bottom_layer' || low === 'b.cu') {
      return 2;
    }
    if (
      low === 'top_silk' ||
      low === 'top_silkscreen' ||
      low === 'topsilk' ||
      low === 'topsilkscreen' ||
      low === 'f.silks' ||
      low === 'f.silkscreen'
    ) {
      return 3;
    }
    if (
      low === 'bottom_silk' ||
      low === 'bottom_silkscreen' ||
      low === 'bottomsilk' ||
      low === 'bottomsilkscreen' ||
      low === 'b.silks' ||
      low === 'b.silkscreen'
    ) {
      return 4;
    }
    const m = /inner(?:_?layer)?_?(\d+)/.exec(low);
    if (m) return 14 + Number(m[1]);
    return undefined;
  }

  function base64ToBlob(b64, mimeType) {
    const type = typeof mimeType === 'string' && mimeType ? mimeType : 'image/png';
    let clean = typeof b64 === 'string' ? b64.trim() : '';
    const dataPrefixMatch = /^data:[^;]+;base64,/i.exec(clean);
    if (dataPrefixMatch) {
      clean = clean.slice(dataPrefixMatch[0].length);
    }
    clean = clean.replace(/\s+/g, '');
    if (!clean) {
      throw new Error('EMPTY_BASE64_DATA');
    }
    let bytes;
    if (typeof atob === 'function') {
      const bin = atob(clean);
      bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i += 1) {
        bytes[i] = bin.charCodeAt(i);
      }
    } else if (typeof Buffer !== 'undefined' && typeof Buffer.from === 'function') {
      const buf = Buffer.from(clean, 'base64');
      bytes = new Uint8Array(buf.buffer, buf.byteOffset, buf.byteLength);
    } else {
      throw new Error('BASE64_DECODER_UNAVAILABLE');
    }
    if (typeof Blob === 'function') {
      return new Blob([bytes], { type });
    }
    return bytes;
  }

  function callState(obj, getterName, plainKeys) {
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

  function readLineGeometry(line) {
    const sx = toFiniteNum(callState(line, 'getState_StartX', ['startX', 'start_x']));
    const sy = toFiniteNum(callState(line, 'getState_StartY', ['startY', 'start_y']));
    const ex = toFiniteNum(callState(line, 'getState_EndX', ['endX', 'end_x']));
    const ey = toFiniteNum(callState(line, 'getState_EndY', ['endY', 'end_y']));
    if (![sx, sy, ex, ey].every(isFiniteNum)) return null;
    const id = callState(line, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
    if (id === undefined || id === null || id === '') return null;
    const width = toFiniteNum(callState(line, 'getState_LineWidth', ['lineWidth', 'width']));
    const layer = toFiniteNum(callState(line, 'getState_Layer', ['layer', 'layerId']));
    const net = callState(line, 'getState_Net', ['net', 'netName']);
    return { id, sx, sy, ex, ey, width, layer, net };
  }

  function pointSegmentDistance(px, py, g) {
    const vx = g.ex - g.sx;
    const vy = g.ey - g.sy;
    const len2 = vx * vx + vy * vy;
    let t = len2 > 0 ? ((px - g.sx) * vx + (py - g.sy) * vy) / len2 : 0;
    t = Math.max(0, Math.min(1, t));
    return Math.hypot(px - (g.sx + t * vx), py - (g.sy + t * vy));
  }

  // Endpoint matches accept either orientation. Keep bucket entries in source
  // order so ties resolve exactly like the original linear scan.
  function indexLines(lines) {
    const all = [], buckets = new Map();
    const cell = 128;
    for (const line of lines) {
      const g = readLineGeometry(line);
      if (!g) continue;
      const pos = all.push(g) - 1;
      const keys = [Math.floor(g.sx / cell) + ',' + Math.floor(g.sy / cell),
        Math.floor(g.ex / cell) + ',' + Math.floor(g.ey / cell)];
      for (const key of keys) {
        if (!buckets.has(key)) buckets.set(key, []);
        buckets.get(key).push(pos);
      }
    }
    return { all, buckets, cell };
  }

  function findMatchingLine(lines, p, layerId, excluded) {
    const tolRaw = toFiniteNum(p.match_tol_mil);
    const tol = isFiniteNum(tolRaw) && tolRaw > 0 ? Math.min(tolRaw, 50) : DEFAULT_TRACE_MATCH_TOL_MIL;
    const start = readPoint(p.start_mil);
    const end = readPoint(p.end_mil);
    const mid = readPoint({ x: p.x_mil, y: p.y_mil });
    const net = typeof p.net === 'string' ? p.net : '';
    let best = null;
    let bestScore = Infinity;
    const index = Array.isArray(lines) ? indexLines(lines) : lines;
    let candidates = index.all;
    if (start && end) {
      const cx = Math.floor(start.x / index.cell), cy = Math.floor(start.y / index.cell);
      const hits = new Set();
      for (let dx = -1; dx <= 1; dx++) {
        for (let dy = -1; dy <= 1; dy++) {
          const bucket = index.buckets.get((cx + dx) + ',' + (cy + dy));
          if (bucket) for (const i of bucket) hits.add(i);
        }
      }
      candidates = Array.from(hits).sort((a, b) => a - b).map(i => index.all[i]);
    }
    for (const g of candidates) {
      if (excluded && excluded.has(g.id)) continue;
      if (net && typeof g.net === 'string' && g.net && g.net !== net) continue;
      if (layerId !== undefined && isFiniteNum(g.layer) && g.layer !== layerId) continue;
      let score = Infinity;
      if (start && end) {
        const fwd = Math.max(Math.hypot(g.sx - start.x, g.sy - start.y), Math.hypot(g.ex - end.x, g.ey - end.y));
        const rev = Math.max(Math.hypot(g.sx - end.x, g.sy - end.y), Math.hypot(g.ex - start.x, g.ey - start.y));
        const d = Math.min(fwd, rev);
        if (d <= tol) score = d;
      } else if (mid) {
        const halfW = isFiniteNum(g.width) ? g.width / 2 : 0;
        const d = pointSegmentDistance(mid.x, mid.y, g);
        if (d <= tol + halfW) score = d;
      }
      if (score < bestScore) {
        bestScore = score;
        best = g;
      }
    }
    return best;
  }

  function hasTraceApi() {
    return Boolean(
      typeof eda !== 'undefined' &&
        eda &&
        eda.pcb_PrimitiveLine &&
        typeof eda.pcb_PrimitiveLine.getAll === 'function' &&
        typeof eda.pcb_PrimitiveLine.modify === 'function',
    );
  }

  function hasTraceCreateApi() {
    return Boolean(
      typeof eda !== 'undefined' &&
        eda &&
        eda.pcb_PrimitiveLine &&
        typeof eda.pcb_PrimitiveLine.create === 'function',
    );
  }

  function hasTraceDeleteApi() {
    return Boolean(
      typeof eda !== 'undefined' &&
        eda &&
        eda.pcb_PrimitiveLine &&
        typeof eda.pcb_PrimitiveLine.delete === 'function',
    );
  }

  function hasArcCreateApi() {
    return Boolean(
      typeof eda !== 'undefined' &&
        eda &&
        eda.pcb_PrimitiveArc &&
        typeof eda.pcb_PrimitiveArc.create === 'function',
    );
  }

  function parseRouteListMil(p) {
    const params = p && p.params && typeof p.params === 'object' ? p.params : null;
    let rawRoutes = null;
    let scale = 1;
    if (Array.isArray(p.routes_mil) && p.routes_mil.length > 0) {
      rawRoutes = p.routes_mil;
      scale = 1;
    } else if (Array.isArray(p.routes_mm) && p.routes_mm.length > 0) {
      rawRoutes = p.routes_mm;
      scale = MM_TO_MIL;
    } else if (params && Array.isArray(params.routes_mil) && params.routes_mil.length > 0) {
      rawRoutes = params.routes_mil;
      scale = 1;
    } else if (params && Array.isArray(params.routes_mm) && params.routes_mm.length > 0) {
      rawRoutes = params.routes_mm;
      scale = MM_TO_MIL;
    }
    if (!rawRoutes) return null;
    const routes = [];
    for (let i = 0; i < rawRoutes.length; i += 1) {
      const raw = rawRoutes[i];
      if (!raw || typeof raw !== 'object') return null;
      const rawPts = raw.points;
      const rawWidths = raw.widths;
      if (
        !Array.isArray(rawPts) ||
        rawPts.length < 2 ||
        !Array.isArray(rawWidths) ||
        rawWidths.length !== rawPts.length - 1
      ) {
        return null;
      }
      const pts = [];
      for (let j = 0; j < rawPts.length; j += 1) {
        const pt = readPoint(rawPts[j]);
        if (!pt) return null;
        pts.push({ x: pt.x * scale, y: pt.y * scale });
      }
      const pieces = [];
      for (let j = 0; j < rawWidths.length; j += 1) {
        const w = toFiniteNum(rawWidths[j]) * scale;
        const a = pts[j];
        const b = pts[j + 1];
        const len = Math.hypot(b.x - a.x, b.y - a.y);
        if (!isFiniteNum(w) || w <= 0 || w > MAX_TRACE_WIDTH_MIL || !(len > 1e-4)) {
          return null;
        }
        pieces.push({ sx: a.x, sy: a.y, ex: b.x, ey: b.y, width: w, len });
      }
      let original = null;
      if (Array.isArray(raw.original) && raw.original.length >= 5) {
        const ox1 = toFiniteNum(raw.original[0]) * scale;
        const oy1 = toFiniteNum(raw.original[1]) * scale;
        const ox2 = toFiniteNum(raw.original[2]) * scale;
        const oy2 = toFiniteNum(raw.original[3]) * scale;
        const ow = toFiniteNum(raw.original[4]) * scale;
        if (![ox1, oy1, ox2, oy2, ow].every(isFiniteNum) || ow <= 0) return null;
        original = { sx: ox1, sy: oy1, ex: ox2, ey: oy2, width: ow };
      }
      const chamfers = [];
      if (raw.chamfers !== undefined) {
        if (!Array.isArray(raw.chamfers) || raw.chamfers.length > 4) return null;
        for (const ring of raw.chamfers) {
          if (!Array.isArray(ring) || ring.length < 3 || ring.length > 1024) return null;
          const polygon = [];
          for (const vertex of ring) {
            const pt = readPoint(vertex);
            if (!pt) return null;
            const xMil = pt.x * scale;
            const yMil = pt.y * scale;
            const prev = polygon.length > 0 ? polygon[polygon.length - 1] : null;
            if (!prev || Math.hypot(xMil - prev.x, yMil - prev.y) > 1e-3) {
              polygon.push({ x: xMil, y: yMil });
            }
          }
          if (
            polygon.length > 1 &&
            Math.hypot(
              polygon[0].x - polygon[polygon.length - 1].x,
              polygon[0].y - polygon[polygon.length - 1].y,
            ) <= 1e-3
          ) {
            polygon.pop();
          }
          if (polygon.length < 3) return null;
          chamfers.push(polygon);
        }
      }
      routes.push({ pieces, original, chamfers });
    }
    return routes;
  }

  async function applyViaPatch(p, kind, undoLog) {
    const x = toFiniteNum(p.x_mil);
    const y = toFiniteNum(p.y_mil);
    const hole = toFiniteNum(p.hole_mil);
    const dia = toFiniteNum(p.diameter_mil);
    if (
      typeof p.net !== 'string' ||
      !p.net ||
      ![x, y, hole, dia].every(isFiniteNum) ||
      hole <= 0 ||
      dia <= hole
    ) {
      return { status: 'skipped', kind, reason: 'INVALID_VIA_PATCH' };
    }
    // Via creation errors propagate so the whole command group is rolled back
    // (identical to the v0.1 contract).
    const viaType = kind === 'add_stitching_via' ? 2 : 0;
    await assertWriteAllowed();
    const via = await eda.pcb_PrimitiveVia.create(p.net, x, y, hole, dia, viaType, null, null, false);
    if (via === false || via === null ||
        (!via && (kind === ADD_PAD_VIA_KIND || kind === 'add_stitching_via'))) {
      throw new Error('VIA_CREATION_FAILED');
    }
    const id = callState(via, 'getState_PrimitiveId', ['primitiveId']);
    if (undoLog && id != null && id !== '') undoLog.push({ op: 'delete_via', id });
    assertCanExecute();
    return { status: 'applied', kind, primitiveIds: id == null ? [] : [id] };
  }

  async function applyPadViaPatch(p, undoLog) {
    const points = (p.stub_points_mil || []).map(readPoint);
    const width = toFiniteNum(p.stub_width_mil);
    const layer = resolveLayerId(p);
    const last = points[points.length - 1];
    if (!eda.pcb_PrimitiveLine || typeof eda.pcb_PrimitiveLine.create !== 'function' ||
        !eda.pcb_PrimitiveVia || typeof eda.pcb_PrimitiveVia.create !== 'function' ||
        ![1, 2].includes(layer) || !(width > 0) || ![2, 3].includes(points.length) ||
        points.some(pt => !pt) || Math.hypot(last.x-p.x_mil, last.y-p.y_mil) > 0.01) {
      throw new Error('INVALID_PAD_VIA_PATCH');
    }
    const ids = [];
    for (let i = 1; i < points.length; i++) {
      const a = points[i-1], b = points[i];
      const dx = Math.abs(a.x-b.x), dy = Math.abs(a.y-b.y);
      if (!Math.max(dx,dy) || Math.min(dx,dy,Math.abs(dx-dy)) > 0.01) {
        throw new Error('INVALID_STUB_ANGLE');
      }
      await assertWriteAllowed();
      const line = await eda.pcb_PrimitiveLine.create(
        p.net, layer, a.x, a.y, b.x, b.y, width, false);
      if (!line) throw new Error('STUB_CREATION_FAILED');
      const id = callState(line, 'getState_PrimitiveId', ['primitiveId']);
      if (undoLog && id != null && id !== '') undoLog.push({ op: 'delete_line', id });
      assertCanExecute();
      if (typeof eda.pcb_PrimitiveLine.get === 'function' &&
          (id == null || !await eda.pcb_PrimitiveLine.get(id))) {
        throw new Error('STUB_READBACK_FAILED');
      }
      assertCanExecute();
      if (id != null) ids.push(id);
    }
    const result = await applyViaPatch(p, ADD_PAD_VIA_KIND, undoLog);
    if (result.status !== 'applied') throw new Error(result.reason);
    result.primitiveIds = ids.concat(result.primitiveIds);
    return result;
  }

  function attributeNewErrors(before, after, patches, results, expected) {
    const base = new Map(before.fingerprints || []);
    const bad = new Set();
    let count = 0;
    for (const item of after) {
      const fp = buildDrcFingerprint(item);
      if (base.get(fp)) { base.set(fp, base.get(fp)-1); continue; }
      const pt = item && readPoint(item.position || item);
      if (!pt) return null;
      const thermal = /thermal|spoke|热焊|连接筋/i.test(
        [item.ruleName,item.errorType,item.explanation,item.message].join(' '));
      let best = Infinity, victim = -1;
      for (const res of results) {
        if (res.status !== 'applied' || !VIA_PATCH_KINDS.includes(res.kind)) continue;
        const p = patches[res.index];
        let d = Math.hypot(p.x_mil-pt.x,p.y_mil-pt.y);
        if (d <= (thermal ? 2.5 * MM_TO_MIL : p.diameter_mil / 2 + 0.5 * MM_TO_MIL) && d < best) {
          best = d; victim = res.index;
        }
        const points = p.stub_points_mil || [];
        for (let i = 1; i < points.length; i++) {
          const a = readPoint(points[i-1]), b = readPoint(points[i]);
          const dx = b.x-a.x, dy = b.y-a.y;
          const t = Math.min(1, Math.max(0,
            ((pt.x-a.x)*dx+(pt.y-a.y)*dy)/(dx*dx+dy*dy)));
          d = Math.hypot(a.x+t*dx-pt.x,a.y+t*dy-pt.y);
          if (d <= p.stub_width_mil / 2 + 0.5 * MM_TO_MIL && d < best) {
            best = d; victim = res.index;
          }
        }
      }
      if (victim < 0) return null;
      count++;
      bad.add(victim);
    }
    return count === expected ? bad : null;
  }

  async function createSolidCopperFillMil(layerId, net, ptsMil, undoLog) {
    if (!eda.pcb_PrimitiveFill || typeof eda.pcb_PrimitiveFill.create !== 'function' ||
        !eda.pcb_MathPolygon || typeof eda.pcb_MathPolygon.createPolygon !== 'function') {
      throw new Error('CHAMFER_FILL_UNAVAILABLE');
    }
    const shape = buildHostPolygonArg(ptsMil);
    if (!shape || Array.isArray(shape)) {
      throw new Error('CHAMFER_POLYGON_FAILED');
    }
    await assertWriteAllowed();
    let fill = null;
    try {
      fill = await eda.pcb_PrimitiveFill.create(layerId, shape, net, 0);
    } catch (_eNumericMode) {
      if (isGuardFailureError(_eNumericMode)) throw _eNumericMode;
      const solidMode =
        (eda.EPCB_PrimitiveFillMode && eda.EPCB_PrimitiveFillMode.SOLID !== undefined)
          ? eda.EPCB_PrimitiveFillMode.SOLID
          : 'solid';
      await assertWriteAllowed();
      fill = await eda.pcb_PrimitiveFill.create(layerId, shape, net, solidMode);
    }
    const id = callState(fill, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
    if (undoLog && id != null && id !== '') undoLog.push({ op: 'delete_fill', id });
    assertCanExecute();
    if (
      !id ||
      callState(fill, 'getState_Net', ['net']) !== net ||
      callState(fill, 'getState_Layer', ['layer']) !== layerId
    ) {
      throw new Error('CHAMFER_FILL_FAILED');
    }
    if (typeof eda.pcb_PrimitiveFill.get === 'function') {
      const check = await eda.pcb_PrimitiveFill.get(id);
      assertCanExecute();
      if (
        !check ||
        callState(check, 'getState_Net', ['net']) !== net ||
        callState(check, 'getState_Layer', ['layer']) !== layerId
      ) {
        throw new Error('CHAMFER_FILL_FAILED');
      }
    }
    return id;
  }

  function isSameLineMil(a, b, tol) {
    const t = tol || 1e-3;
    if (Math.abs(a.width - b.width) > t) return false;
    const fwd = Math.hypot(a.sx - b.sx, a.sy - b.sy) <= t && Math.hypot(a.ex - b.ex, a.ey - b.ey) <= t;
    const rev = Math.hypot(a.sx - b.ex, a.sy - b.ey) <= t && Math.hypot(a.ex - b.sx, a.ey - b.sy) <= t;
    return fwd || rev;
  }

  function readPointScaled(raw, scale) {
    const pt = readPoint(raw);
    return pt ? { x: pt.x * scale, y: pt.y * scale } : null;
  }

