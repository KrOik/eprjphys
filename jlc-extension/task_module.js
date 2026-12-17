var eprjphysTaskModule = (() => {
  'use strict';

  const ABI_VERSION = 1;
  const ZOOM_HALF_MIL = 120;

  let activeTasks = 0;
  let ownershipGuard = null;
  let executionDeadline = null;

  function isIdle() {
    return activeTasks === 0;
  }

  function setOwnershipGuard(fn) {
    if (fn !== null && fn !== undefined && typeof fn !== 'function') {
      throw new TypeError('ownershipGuard must be a function or null');
    }
    ownershipGuard = typeof fn === 'function' ? fn : null;
  }

  function setExecutionDeadline(ts) {
    if (ts === null || ts === undefined) {
      executionDeadline = null;
      return;
    }
    if (typeof ts !== 'number' || !Number.isFinite(ts)) {
      throw new TypeError('executionDeadline must be a finite timestamp or null');
    }
    executionDeadline = ts;
  }

  function assertCanExecute() {
    if (ownershipGuard && !ownershipGuard()) {
      const err = new Error('BRIDGE_OWNERSHIP_LOST');
      err.code = 'BRIDGE_OWNERSHIP_LOST';
      throw err;
    }
    if (executionDeadline !== null && Date.now() > executionDeadline) {
      const err = new Error('EXECUTION_DEADLINE_EXCEEDED');
      err.code = 'EXECUTION_DEADLINE_EXCEEDED';
      throw err;
    }
  }

  function packEnvelope(key, payload, statusOnly) {
    const serialized = JSON.stringify(payload);
    if (statusOnly) {
      const out = {};
      out[key] = serialized;
      return out;
    }
    const base =
      payload && typeof payload === 'object' && !Array.isArray(payload)
        ? Object.assign({}, payload)
        : { value: payload };
    base[key] = serialized;
    return base;
  }

  function unpackEnvelope(raw) {
    if (!raw || typeof raw !== 'object') {
      return raw;
    }
    for (let i = 1; i < arguments.length; i += 1) {
      const key = arguments[i];
      if (Object.prototype.hasOwnProperty.call(raw, key) && typeof raw[key] === 'string') {
        try {
          return JSON.parse(raw[key]);
        } catch (_parseErr) {
          const err = new Error('BRIDGE_RESPONSE_ENVELOPE_INVALID');
          err.code = 'BRIDGE_RESPONSE_ENVELOPE_INVALID';
          throw err;
        }
      }
    }
    return raw;
  }

  const ADD_PAD_VIA_KIND = 'add_pad_via';
  const VIA_PATCH_KINDS = [ADD_PAD_VIA_KIND, 'add_current_via', 'add_thermal_via', 'add_stitching_via'];
  const WIDEN_TRACE_KIND = 'widen_trace';
  const SHOVE_TRACE_KIND = 'shove_trace';
  const ADD_COPPER_STRAP_KIND = 'add_copper_strap';
  const MM_TO_MIL = 1 / 0.0254;
  const DEFAULT_TRACE_MATCH_TOL_MIL = 2.0;
  const MAX_TRACE_WIDTH_MIL = 2000;
  const DRC_COORD_ROUND_MIL = 1;
  const MAX_NEW_ERROR_SAMPLES = 5;
  const MAX_PATCHES_PER_GROUP = 256;

  function extractDrcErrorCount(drcResult) {
    const info = extractDrcInfo(drcResult);
    return { count: info.count, incomplete: info.incomplete };
  }

  function firstDefined() {
    for (let i = 0; i < arguments.length; i += 1) {
      const v = arguments[i];
      if (v !== undefined && v !== null && v !== '') return v;
    }
    return '';
  }

  function roundDrcCoord(raw) {
    if (raw === undefined || raw === null || raw === '') return '';
    const n = Number(raw);
    if (!Number.isFinite(n)) return '';
    const r = Math.round(n / DRC_COORD_ROUND_MIL) * DRC_COORD_ROUND_MIL;
    return String(Object.is(r, -0) ? 0 : r);
  }

  const VOLATILE_DRC_KEYS = {
    id: true,
    uuid: true,
    primitiveId: true,
    primitive_id: true,
    objectId: true,
    object_id: true,
    timestamp: true,
  };

  function canonicalFallbackKey(obj) {
    const keys = Object.keys(obj).sort();
    const pairs = [];
    for (let i = 0; i < keys.length; i += 1) {
      const k = keys[i];
      if (VOLATILE_DRC_KEYS[k]) continue;
      const val = obj[k];
      if (val === undefined || val === null) continue;
      if (typeof val === 'number' && Number.isFinite(val)) {
        pairs.push(k + ':' + roundDrcCoord(val));
      } else if (typeof val === 'object') {
        try {
          pairs.push(k + ':' + JSON.stringify(val));
        } catch (_e) {
          pairs.push(k + ':' + String(val));
        }
      } else {
        pairs.push(k + ':' + String(val));
      }
    }
    return pairs.length > 0 ? 'raw|' + pairs.join('|') : 'raw|empty';
  }

  // Stable structural fingerprint for a single DRC error item. Volatile primitive
  // IDs are intentionally excluded (pour rebuilds re-issue them). Unrecognized
  // object schemas fall back to a sorted non-volatile key digest so distinct
  // errors never collapse to an empty key.
  function buildDrcFingerprint(item) {
    if (item === null || item === undefined) return '';
    if (typeof item !== 'object') return String(item);
    const pos = item.position && typeof item.position === 'object' ? item.position : null;
    const rule = firstDefined(
      item.rule,
      item.ruleName,
      item.errorType,
      item.errorCode,
      item.code,
      item.type,
      item.category,
    );
    const msg = firstDefined(
      item.message,
      item.description,
      item.detail,
      item.desc,
      item.title,
      item.name,
    );
    const layer = firstDefined(item.layer, item.layerName, item.layerId);
    const x = roundDrcCoord(firstDefined(item.x, item.centerX, pos ? pos.x : undefined));
    const y = roundDrcCoord(firstDefined(item.y, item.centerY, pos ? pos.y : undefined));
    if (rule === '' && msg === '' && layer === '' && x === '' && y === '') {
      return canonicalFallbackKey(item);
    }
    return [String(rule), String(msg), String(layer), x, y].join('|');
  }

  function fingerprintMultiset(list) {
    const fpMap = new Map();
    for (let i = 0; i < list.length; i += 1) {
      const fp = buildDrcFingerprint(list[i]);
      fpMap.set(fp, (fpMap.get(fp) || 0) + 1);
    }
    return fpMap;
  }

  function extractDrcInfo(drcResult) {
    if (drcResult === null || drcResult === undefined) {
      return { count: 0, incomplete: false, fingerprints: null };
    }
    if (typeof drcResult === 'number') {
      return { count: drcResult, incomplete: false, fingerprints: null };
    }
    if (Array.isArray(drcResult)) {
      return {
        count: drcResult.length,
        incomplete: false,
        fingerprints: fingerprintMultiset(drcResult),
      };
    }
    if (typeof drcResult === 'object') {
      const incomplete =
        drcResult.state === 'incomplete' || Number(drcResult.failedItems || 0) > 0;
      const list = Array.isArray(drcResult.violations)
        ? drcResult.violations
        : Array.isArray(drcResult.errors)
          ? drcResult.errors
        : Array.isArray(drcResult.items)
          ? drcResult.items
          : Array.isArray(drcResult.list)
            ? drcResult.list
            : null;
      if (list) {
        return { count: list.length, incomplete, fingerprints: fingerprintMultiset(list) };
      }
      if (typeof drcResult.totalCount === 'number') {
        return { count: drcResult.totalCount, incomplete, fingerprints: null };
      }
      if (typeof drcResult.errorCount === 'number') {
        return { count: drcResult.errorCount, incomplete, fingerprints: null };
      }
      if (typeof drcResult.count === 'number') {
        return { count: drcResult.count, incomplete, fingerprints: null };
      }
      if (typeof drcResult.total === 'number') {
        return { count: drcResult.total, incomplete, fingerprints: null };
      }
      if (drcResult.result) {
        const inner = extractDrcInfo(drcResult.result);
        return {
          count: inner.count,
          incomplete: incomplete || inner.incomplete,
          fingerprints: inner.fingerprints,
        };
      }
    }
    return { count: 0, incomplete: false, fingerprints: null };
  }

  // Multiset diff: an error is "new" when its fingerprint occurs more often after
  // patching than before. Fixing one error while introducing a different one
  // therefore yields newErrors === 1 even though the total count is unchanged.
  function diffDrcInfo(beforeInfo, afterInfo) {
    if (beforeInfo && afterInfo && beforeInfo.fingerprints && afterInfo.fingerprints) {
      let added = 0;
      let resolved = 0;
      const samples = [];
      afterInfo.fingerprints.forEach((afterCnt, fp) => {
        const beforeCnt = beforeInfo.fingerprints.get(fp) || 0;
        if (afterCnt > beforeCnt) {
          added += afterCnt - beforeCnt;
          if (samples.length < MAX_NEW_ERROR_SAMPLES) samples.push(fp);
        }
      });
      beforeInfo.fingerprints.forEach((beforeCnt, fp) => {
        const afterCnt = afterInfo.fingerprints.get(fp) || 0;
        if (beforeCnt > afterCnt) resolved += beforeCnt - afterCnt;
      });
      return { mode: 'fingerprint', newErrors: added, resolvedErrors: resolved, samples };
    }
    const b = beforeInfo ? Number(beforeInfo.count) || 0 : 0;
    const a = afterInfo ? Number(afterInfo.count) || 0 : 0;
    return {
      mode: 'count',
      newErrors: Math.max(0, a - b),
      resolvedErrors: Math.max(0, b - a),
      samples: [],
    };
  }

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
    const low = typeof p.layer === 'string' ? p.layer.trim().toLowerCase() : '';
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
    const m = /inner\s*_?(\d+)/.exec(low);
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

  function findMatchingLine(lines, p, layerId) {
    const tolRaw = toFiniteNum(p.match_tol_mil);
    const tol = isFiniteNum(tolRaw) && tolRaw > 0 ? Math.min(tolRaw, 50) : DEFAULT_TRACE_MATCH_TOL_MIL;
    const start = readPoint(p.start_mil);
    const end = readPoint(p.end_mil);
    const mid = readPoint({ x: p.x_mil, y: p.y_mil });
    const net = typeof p.net === 'string' ? p.net : '';
    let best = null;
    let bestScore = Infinity;
    for (let i = 0; i < lines.length; i += 1) {
      const g = readLineGeometry(lines[i]);
      if (!g) continue;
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
      routes.push({ pieces, original });
    }
    return routes;
  }

  async function applyViaPatch(p, kind) {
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
    const via = await eda.pcb_PrimitiveVia.create(p.net, x, y, hole, dia, viaType, null, null, false);
    if (via === false || via === null ||
        (!via && (kind === ADD_PAD_VIA_KIND || kind === 'add_stitching_via'))) {
      throw new Error('VIA_CREATION_FAILED');
    }
    const id = callState(via, 'getState_PrimitiveId', ['primitiveId']);
    return { status: 'applied', kind, primitiveIds: id == null ? [] : [id] };
  }

  async function applyPadViaPatch(p) {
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
      const line = await eda.pcb_PrimitiveLine.create(
        p.net, layer, a.x, a.y, b.x, b.y, width, false);
      if (!line) throw new Error('STUB_CREATION_FAILED');
      const id = callState(line, 'getState_PrimitiveId', ['primitiveId']);
      if (typeof eda.pcb_PrimitiveLine.get === 'function' &&
          (id == null || !await eda.pcb_PrimitiveLine.get(id))) {
        throw new Error('STUB_READBACK_FAILED');
      }
      if (id != null) ids.push(id);
    }
    const result = await applyViaPatch(p, ADD_PAD_VIA_KIND);
    if (result.status !== 'applied') throw new Error(result.reason);
    result.primitiveIds = ids.concat(result.primitiveIds);
    return result;
  }

  function attributeNewErrors(before, after, patches, results, expected) {
    const base = new Map(before.fingerprints || []);
    const bad = new Set();
    let count = 0;
    const list = Array.isArray(after) ? after : (after.violations || after.errors || []);
    for (const item of list) {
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
        if (d <= (thermal ? 2.5/0.0254 : p.diameter_mil/2+0.5/0.0254) && d < best) {
          best = d; victim = res.index;
        }
        const points = p.stub_points_mil || [];
        for (let i = 1; i < points.length; i++) {
          const a = readPoint(points[i-1]), b = readPoint(points[i]);
          const dx = b.x-a.x, dy = b.y-a.y;
          const t = Math.min(1, Math.max(0,
            ((pt.x-a.x)*dx+(pt.y-a.y)*dy)/(dx*dx+dy*dy)));
          d = Math.hypot(a.x+t*dx-pt.x,a.y+t*dy-pt.y);
          if (d <= p.stub_width_mil/2+0.5/0.0254 && d < best) {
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

  async function applyWidenTracePatch(p) {
    const kind = WIDEN_TRACE_KIND;
    if (!hasTraceApi()) {
      return { status: 'skipped', kind, reason: 'PRIMITIVE_LINE_API_UNAVAILABLE' };
    }
    const targetW = toFiniteNum(
      p.target_width_mil !== undefined ? p.target_width_mil : p.line_width_mil,
    );
    if (!isFiniteNum(targetW) || targetW <= 0 || targetW > MAX_TRACE_WIDTH_MIL) {
      return { status: 'skipped', kind, reason: 'INVALID_TARGET_WIDTH' };
    }
    const hasEndpoints = readPoint(p.start_mil) && readPoint(p.end_mil);
    const hasMid = readPoint({ x: p.x_mil, y: p.y_mil });
    if (typeof p.net !== 'string' || !p.net || (!hasEndpoints && !hasMid)) {
      return { status: 'skipped', kind, reason: 'INVALID_WIDEN_TRACE_PATCH' };
    }
    const layerId = resolveLayerId(p);
    let lines;
    try {
      lines = await eda.pcb_PrimitiveLine.getAll(p.net, layerId);
    } catch (err) {
      return {
        status: 'error',
        kind,
        reason: 'TRACE_LOOKUP_FAILED',
        detail: err && err.message ? err.message : String(err),
      };
    }
    const match = findMatchingLine(Array.isArray(lines) ? lines : [], p, layerId);
    if (!match) {
      return { status: 'skipped', kind, reason: 'TRACE_SEGMENT_NOT_FOUND' };
    }
    if (isFiniteNum(match.width) && targetW <= match.width + 1e-6) {
      return {
        status: 'skipped',
        kind,
        reason: 'NOT_A_WIDENING',
        primitiveId: match.id,
        currentWidthMil: match.width,
      };
    }
    try {
      await eda.pcb_PrimitiveLine.modify(match.id, { lineWidth: targetW });
    } catch (err) {
      return {
        status: 'error',
        kind,
        reason: 'TRACE_MODIFY_FAILED',
        primitiveId: match.id,
        detail: err && err.message ? err.message : String(err),
      };
    }
    return {
      status: 'applied',
      kind,
      primitiveId: match.id,
      fromWidthMil: isFiniteNum(match.width) ? match.width : null,
      toWidthMil: targetW,
    };
  }

  async function applyShoveTracePatch(p) {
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
    let lines;
    try {
      lines = await eda.pcb_PrimitiveLine.getAll(p.net, layerId);
    } catch (err) {
      return {
        status: 'error',
        kind,
        reason: 'TRACE_LOOKUP_FAILED',
        detail: err && err.message ? err.message : String(err),
      };
    }
    const safeLines = Array.isArray(lines) ? lines : [];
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
      const remaining = safeLines.filter((ln) => {
        const g = readLineGeometry(ln);
        return g && !usedIds.has(g.id);
      });
      const match = findMatchingLine(remaining, probe, layerId);
      if (!match) {
        return { status: 'skipped', kind, reason: 'TRACE_SEGMENT_NOT_FOUND' };
      }
      usedIds.add(match.id);
      matchedPlan.push({ route: r, match });
    }

    // Apply in line_edits order: create shoulder/extra pieces first, then modify main span.
    const createdIds = [];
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
        if (cid !== undefined && cid !== null && cid !== '') createdIds.push(cid);
      }
      const mainPiece = route.pieces[mainIdx];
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
    }
    return {
      status: 'applied',
      kind,
      primitiveId: modifiedIds[0] || null,
      primitiveIds: modifiedIds.concat(createdIds),
      modifiedIds,
      createdIds,
      segmentCount: matchedPlan.length,
      fromWidthMil: isFiniteNum(matchedPlan[0].match.width) ? matchedPlan[0].match.width : null,
      toWidthMil: maxWidthMil,
    };
  }

  async function applyCopperStrapPatch(p) {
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
      if (cid !== undefined && cid !== null && cid !== '') createdIds.push(cid);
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

  async function runGuarded(taskFn) {
    assertCanExecute();
    activeTasks += 1;
    try {
      return await taskFn();
    } finally {
      activeTasks = Math.max(0, activeTasks - 1);
    }
  }

  async function readDocumentUuidSafe() {
    if (typeof eda === 'undefined' || !eda) {
      return null;
    }
    try {
      if (eda.dmt_Pcb && typeof eda.dmt_Pcb.getCurrentPcbInfo === 'function') {
        const info = await eda.dmt_Pcb.getCurrentPcbInfo();
        if (info && typeof info.uuid === 'string' && info.uuid) {
          return info.uuid;
        }
      }
    } catch (_e) {
      // Ignore host API unavailability.
    }
    try {
      if (eda.dmt_SelectControl && typeof eda.dmt_SelectControl.getCurrentDocumentInfo === 'function') {
        const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
        if (doc && typeof doc.uuid === 'string' && doc.uuid) {
          return doc.uuid;
        }
      }
    } catch (_e2) {
      // Ignore host API unavailability.
    }
    return null;
  }

  function normalizeHostTheme(raw) {
    if (raw == null) {
      return null;
    }
    const text = String(raw).trim().toLowerCase();
    if (!text) {
      return null;
    }
    if (text === 'dark' || text.indexOf('dark') >= 0 || text.indexOf('night') >= 0 || text === 'black') {
      return 'dark';
    }
    if (text === 'light' || text.indexOf('light') >= 0 || text.indexOf('day') >= 0 || text === 'white') {
      return 'light';
    }
    return null;
  }

  async function readHostThemeSafe() {
    if (typeof eda === 'undefined' || !eda) {
      return null;
    }
    try {
      if (eda.sys_Window && typeof eda.sys_Window.getCurrentTheme === 'function') {
        const res = await eda.sys_Window.getCurrentTheme();
        const norm = normalizeHostTheme(res);
        if (norm) {
          return norm;
        }
      }
    } catch (_e) {
      // Ignore host API unavailability.
    }
    try {
      if (eda.sys_Environment && typeof eda.sys_Environment.getTheme === 'function') {
        const res = await eda.sys_Environment.getTheme();
        const norm = normalizeHostTheme(res);
        if (norm) {
          return norm;
        }
      }
    } catch (_e2) {
      // Ignore host API unavailability.
    }
    return null;
  }

  const handlers = {
    '/bridge/eprjphys/ping': async function handlePing(params) {
      return await runGuarded(async () => {
        const res = {
          ok: true,
          abi: ABI_VERSION,
          idle: activeTasks <= 1,
          echo: params && typeof params === 'object' && params.echo !== undefined ? params.echo : null,
          timestampMs: Date.now(),
        };
        return packEnvelope('eprjphysPingJson', res, false);
      });
    },

    '/bridge/eprjphys/context': async function handleContext() {
      return await runGuarded(async () => {
        const hasEdaHost = typeof eda !== 'undefined' && eda !== null;
        const documentUuid = hasEdaHost ? await readDocumentUuidSafe() : null;
        const hostTheme = hasEdaHost ? await readHostThemeSafe() : null;
        const capabilities = {
          hasEda: hasEdaHost,
          canReadTheme: Boolean(
            hasEdaHost &&
              ((eda.sys_Window && typeof eda.sys_Window.getCurrentTheme === 'function') ||
                (eda.sys_Environment && typeof eda.sys_Environment.getTheme === 'function')),
          ),
          canExportDocument: Boolean(
            hasEdaHost &&
              eda.sys_FileManager &&
              typeof eda.sys_FileManager.getDocumentFile === 'function',
          ),
          canZoom: Boolean(
            hasEdaHost &&
              eda.dmt_EditorControl &&
              typeof eda.dmt_EditorControl.zoomToRegion === 'function',
          ),
          canApplyPatches: Boolean(
            hasEdaHost &&
              eda.pcb_Drc &&
              eda.pcb_Document &&
              eda.pcb_PrimitiveVia &&
              eda.pcb_PrimitivePour,
          ),
        };
        return packEnvelope(
          'eprjphysContextJson',
          { ok: true, abi: ABI_VERSION, documentUuid, hostTheme, capabilities },
          false,
        );
      });
    },

    '/bridge/eprjphys/locate': async function handleLocate(params) {
      return await runGuarded(async () => {
        const req = params && typeof params === 'object' ? params : {};
        const net = typeof req.net === 'string' ? req.net : '';
        const xMil = Number(req.x_mil != null ? req.x_mil : req.xMil || 0);
        const yMil = Number(req.y_mil != null ? req.y_mil : req.yMil || 0);
        const box =
          Array.isArray(req.zoom_box_mil) && req.zoom_box_mil.length === 4
            ? req.zoom_box_mil
            : [
                xMil - ZOOM_HALF_MIL,
                xMil + ZOOM_HALF_MIL,
                yMil + ZOOM_HALF_MIL,
                yMil - ZOOM_HALF_MIL,
              ];

        const hasEdaHost = typeof eda !== 'undefined' && eda !== null;
        if (!hasEdaHost) {
          return packEnvelope(
            'eprjphysLocateJson',
            { ok: false, error: 'EDA_HOST_UNAVAILABLE', box, net },
            false,
          );
        }
        if (net && eda.pcb_Net && typeof eda.pcb_Net.highlightNet === 'function') {
          await eda.pcb_Net.highlightNet(net);
        }
        assertCanExecute();
        if (eda.dmt_EditorControl && typeof eda.dmt_EditorControl.zoomToRegion === 'function') {
          await eda.dmt_EditorControl.zoomToRegion(box[0], box[1], box[2], box[3]);
        }
        return packEnvelope('eprjphysLocateJson', { ok: true, net, box }, false);
      });
    },

    '/bridge/eprjphys/export-document': async function handleExportDocument(params) {
      return await runGuarded(async () => {
        const req = params && typeof params === 'object' ? params : {};
        const name = typeof req.name === 'string' && req.name ? req.name : 'eprjphys_current';
        const format = typeof req.format === 'string' && req.format ? req.format : 'epro2';
        if (
          typeof eda === 'undefined' ||
          !eda ||
          !eda.sys_FileManager ||
          typeof eda.sys_FileManager.getDocumentFile !== 'function'
        ) {
          return packEnvelope(
            'eprjphysExportJson',
            { ok: false, error: 'EDA_FILE_MANAGER_UNAVAILABLE' },
            false,
          );
        }
        const docFile = await eda.sys_FileManager.getDocumentFile(name, undefined, format);
        assertCanExecute();
        if (!docFile) {
          return packEnvelope(
            'eprjphysExportJson',
            { ok: false, error: 'DOCUMENT_EXPORT_EMPTY' },
            false,
          );
        }
        return packEnvelope(
          'eprjphysExportJson',
          {
            ok: true,
            filename: docFile.name || name + '.' + format,
            hasFile: true,
          },
          false,
        );
      });
    },

    '/bridge/eprjphys/apply-patches': async function handleApplyPatches(params) {
      return await runGuarded(async () => {
        const req = params && typeof params === 'object' ? params : {};
        const patches = Array.isArray(req.patches) ? req.patches : [];
        if (patches.length === 0) {
          return packEnvelope(
            'eprjphysPatchJson',
            { ok: false, committed: false, error: 'NO_PATCHES_PROVIDED' },
            false,
          );
        }
        if (patches.length > MAX_PATCHES_PER_GROUP) {
          return packEnvelope(
            'eprjphysPatchJson',
            {
              ok: false,
              committed: false,
              error: 'TOO_MANY_PATCHES',
              maxPatches: MAX_PATCHES_PER_GROUP,
            },
            false,
          );
        }
        const kinds = patches.map((p) => normalizePatchKind(p));
        const needsVia = kinds.some((k) => VIA_PATCH_KINDS.indexOf(k) >= 0);
        if (
          typeof eda === 'undefined' ||
          !eda ||
          !eda.pcb_Drc ||
          !eda.pcb_Document ||
          (needsVia && !eda.pcb_PrimitiveVia) ||
          !eda.pcb_PrimitivePour
        ) {
          return packEnvelope(
            'eprjphysPatchJson',
            { ok: false, committed: false, error: 'EDA_NATIVE_PCB_API_UNAVAILABLE' },
            false,
          );
        }

        let groupId = null;
        const results = [];
        try {
          const beforeDrc = await eda.pcb_Drc.checkDetailed();
          const beforeInfo = extractDrcInfo(beforeDrc);
          const stitch = kinds.some(k => k === ADD_PAD_VIA_KIND || k === 'add_stitching_via');
          const prune = req.pruneOnDrcError === true || (stitch && req.pruneOnDrcError !== false);
          const excluded = new Set();
          const missingStubs = new Set();
          const incomplete = (raw, info) => info.incomplete || raw == null || (stitch &&
            ((!info.fingerprints && !(raw.state === 'passed' && !info.count)) ||
              (raw.state === 'failed' && !info.count) ||
              Number(raw.errorCount || 0) > info.count));
          if (incomplete(beforeDrc, beforeInfo)) {
            return packEnvelope(
              'eprjphysPatchJson',
              { ok: false, committed: false, error: 'BASELINE_DRC_INCOMPLETE' },
              false,
            );
          }
          for (let round = 0; ; round++) {
            results.length = 0;
            assertCanExecute();
            const groupRes = await eda.pcb_Document.beginCommandGroup('EprjPhys Additive Via Patch');
            groupId = groupRes && typeof groupRes === 'object' ? groupRes.groupId : groupRes;
            if (groupId == null || groupId === false || groupId === '') {
              groupId = null;
              throw new Error('COMMAND_GROUP_UNAVAILABLE');
            }

            for (let i = 0; i < patches.length; i += 1) {
              assertCanExecute();
              const p = patches[i] && typeof patches[i] === 'object' ? patches[i] : {};
              const kind = kinds[i];
              let res;
              if (excluded.has(i)) {
                res = { status: 'skipped', kind,
                  reason: missingStubs.has(i) ? 'STUB_READBACK_FAILED' : 'PRUNED_DRC' };
              } else if (kind === ADD_PAD_VIA_KIND) {
                try {
                  res = await applyPadViaPatch(p);
                } catch (err) {
                  if (!prune || round >= 3 || err.message !== 'STUB_READBACK_FAILED') throw err;
                  missingStubs.add(i);
                  res = { status: 'skipped', kind, reason: err.message };
                }
              } else if (VIA_PATCH_KINDS.indexOf(kind) >= 0) {
                res = await applyViaPatch(p, kind);
              } else if (kind === WIDEN_TRACE_KIND) {
                res = await applyWidenTracePatch(p);
              } else if (kind === SHOVE_TRACE_KIND) {
                res = await applyShoveTracePatch(p);
              } else if (kind === ADD_COPPER_STRAP_KIND) {
                res = await applyCopperStrapPatch(p);
              } else {
                res = { status: 'skipped', kind, reason: 'UNSUPPORTED_PATCH_KIND' };
              }
              res.index = i;
              if (typeof p.patch_id === 'string' && p.patch_id) res.patchId = p.patch_id;
              results.push(res);
            }

            if ([...missingStubs].some(i => !excluded.has(i))) {
              if (await eda.pcb_Document.rollbackCommandGroup(groupId) === false) {
                throw new Error('ROLLBACK_FAILED');
              }
              groupId = null;
              missingStubs.forEach(i => excluded.add(i));
              continue;
            }
            const appliedCount = results.filter((r) => r.status === 'applied').length;
            const skippedCount = results.length - appliedCount;
            if (appliedCount === 0) {
              await eda.pcb_Document.rollbackCommandGroup(groupId);
              groupId = null;
              return packEnvelope(
                'eprjphysPatchJson',
                {
                  ok: false,
                  committed: false,
                  rolledBack: true,
                  error: 'NO_PATCHES_APPLIED',
                  appliedCount: 0,
                  skippedCount,
                  results,
                },
                false,
              );
            }

            assertCanExecute();
            if (await eda.pcb_PrimitivePour.rebuildAllCopperRegions() === false) {
              throw new Error('REPOUR_FAILED');
            }
            assertCanExecute();
            const afterDrc = await eda.pcb_Drc.checkDetailed();
            const afterInfo = extractDrcInfo(afterDrc);
            const diff = diffDrcInfo(beforeInfo, afterInfo);

            const invalid = incomplete(afterDrc, afterInfo);
            if (invalid || diff.newErrors > 0) {
              if (await eda.pcb_Document.rollbackCommandGroup(groupId) === false) {
                throw new Error('ROLLBACK_FAILED');
              }
              groupId = null;
              if (!invalid && prune && round < 3 && diff.mode === 'fingerprint') {
                const bad = attributeNewErrors(beforeInfo, afterDrc, patches, results, diff.newErrors);
                if (bad && bad.size && bad.size < appliedCount) {
                  bad.forEach(i => excluded.add(i));
                  continue;
                }
              }
              return packEnvelope(
                'eprjphysPatchJson',
                {
                  ok: false,
                  committed: false,
                  rolledBack: true,
                  beforeErrors: beforeInfo.count,
                  afterErrors: afterInfo.count,
                  newErrors: diff.newErrors,
                  resolvedErrors: diff.resolvedErrors,
                  drcDiffMode: diff.mode,
                  newErrorSamples: diff.samples,
                  drcIncomplete: invalid,
                  appliedCount: 0,
                  skippedCount,
                  results,
                },
                false,
              );
            }

            assertCanExecute();
            if (await eda.pcb_Document.commitCommandGroup(groupId) === false) {
              throw new Error('COMMIT_FAILED');
            }
            groupId = null;
            return packEnvelope(
              'eprjphysPatchJson',
              {
                ok: true,
                committed: true,
                prunedCount: excluded.size,
                rounds: round + 1,
                appliedCount,
                skippedCount,
                beforeErrors: beforeInfo.count,
                afterErrors: afterInfo.count,
                newErrors: 0,
                resolvedErrors: diff.resolvedErrors,
                drcDiffMode: diff.mode,
                results,
              },
              false,
            );
          }
        } catch (err) {
          let rolledBack = false;
          if (groupId != null) {
            try {
              rolledBack = await eda.pcb_Document.rollbackCommandGroup(groupId) !== false;
            } catch (_rbErr) {
              rolledBack = false;
            }
          }
          return packEnvelope(
            'eprjphysPatchJson',
            {
              ok: false,
              committed: false,
              rolledBack,
              error: err && err.message ? err.message : String(err),
              results,
            },
            false,
          );
        }
      });
    },

    '/bridge/eprjphys/read-project-pinout': async function handleReadProjectPinout() {
      return await runGuarded(async () => {
        const hasEdaHost = typeof eda !== 'undefined' && eda !== null;
        if (!hasEdaHost) {
          return packEnvelope(
            'eprjphysPinoutJson',
            { ok: false, error: 'EDA_HOST_UNAVAILABLE' },
            false,
          );
        }

        let projectName = '';
        try {
          if (eda.dmt_Project && typeof eda.dmt_Project.getCurrentProjectInfo === 'function') {
            const pInfo = await eda.dmt_Project.getCurrentProjectInfo();
            if (pInfo && typeof pInfo === 'object') {
              projectName = String(pInfo.friendlyName || pInfo.name || pInfo.title || '').trim();
            }
          }
        } catch (_eProj) {
          // Optional project metadata
        }

        // Path 1: Authoritative JLC EDA schematic netlist file
        try {
          if (
            eda.sch_ManufactureData &&
            typeof eda.sch_ManufactureData.getNetlistFile === 'function'
          ) {
            const netlistFile = await eda.sch_ManufactureData.getNetlistFile();
            assertCanExecute();
            if (netlistFile) {
              let parsed = null;
              if (typeof netlistFile === 'string') {
                parsed = JSON.parse(netlistFile);
              } else if (typeof netlistFile.text === 'function') {
                const text = await netlistFile.text();
                if (text && text.trim()) parsed = JSON.parse(text);
              } else if (typeof netlistFile === 'object') {
                parsed = netlistFile;
              }
              if (parsed) {
                return packEnvelope(
                  'eprjphysPinoutJson',
                  {
                    ok: true,
                    source: 'sch_netlist_file',
                    projectName,
                    eda_netlist: parsed,
                  },
                  false,
                );
              }
            }
          }
        } catch (_eNetlist) {
          // Fall through to live schematic primitive pin scan
        }

        // Path 2: Live schematic component + pin fallback
        try {
          if (
            eda.sch_PrimitiveComponent &&
            typeof eda.sch_PrimitiveComponent.getAll === 'function' &&
            typeof eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId === 'function'
          ) {
            const comps = await eda.sch_PrimitiveComponent.getAll(undefined, true);
            assertCanExecute();
            if (Array.isArray(comps) && comps.length > 0) {
              const primitivePins = [];
              for (let i = 0; i < comps.length; i += 1) {
                assertCanExecute();
                const comp = comps[i];
                const primId = callState(comp, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
                if (primId === undefined || primId === null || primId === '') continue;
                const designator = String(
                  firstDefined(
                    callState(comp, 'getState_Designator', ['designator', 'name']),
                    '',
                  ),
                ).trim();
                if (!designator) continue;
                const value = String(
                  firstDefined(
                    callState(comp, 'getState_Name', ['value', 'name']),
                    '',
                  ),
                ).trim();
                const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(primId);
                if (!Array.isArray(pins)) continue;
                for (let j = 0; j < pins.length; j += 1) {
                  const pin = pins[j];
                  if (!pin) continue;
                  const pinNum = String(
                    firstDefined(
                      callState(pin, 'getState_PinNumber', ['pinNumber', 'number', 'pin']),
                      '',
                    ),
                  ).trim();
                  if (!pinNum) continue;
                  const pinName = String(
                    firstDefined(
                      callState(pin, 'getState_PinName', ['pinName', 'name']),
                      '',
                    ),
                  ).trim();
                  const net = String(
                    firstDefined(
                      callState(pin, 'getState_Net', ['net', 'netName']),
                      '',
                    ),
                  ).trim();
                  const elec = firstDefined(
                    callState(pin, 'getState_ElectricalType', ['electricalType', 'electric']),
                    '',
                  );
                  primitivePins.push({
                    designator,
                    pin: pinNum,
                    pin_name: pinName,
                    net,
                    electrical_type: elec,
                    value,
                  });
                }
              }
              if (primitivePins.length > 0) {
                return packEnvelope(
                  'eprjphysPinoutJson',
                  {
                    ok: true,
                    source: 'sch_primitive_pins',
                    projectName,
                    eda_netlist: { primitive_pins: primitivePins },
                  },
                  false,
                );
              }
            }
          }
        } catch (err) {
          return packEnvelope(
            'eprjphysPinoutJson',
            {
              ok: false,
              error: 'SCHEMATIC_PINOUT_READ_FAILED',
              detail: err && err.message ? err.message : String(err),
            },
            false,
          );
        }

        return packEnvelope(
          'eprjphysPinoutJson',
          { ok: false, error: 'SCHEMATIC_PINOUT_UNAVAILABLE', projectName },
          false,
        );
      });
    },

    '/bridge/eprjphys/silkscreen/place': async function handleSilkscreenPlace(params) {
      return await runGuarded(async () => {
        const req = params && typeof params === 'object' ? params : {};
        const pngBase64 = typeof req.pngBase64 === 'string' ? req.pngBase64.trim() : '';
        const widthMm = toFiniteNum(req.widthMm);
        const heightMm = toFiniteNum(req.heightMm);
        const xMm = toFiniteNum(req.xMm);
        const yMm = toFiniteNum(req.yMm);
        const hasLayerInput =
          req.layerId !== undefined || req.layer_id !== undefined || req.layer !== undefined;
        const targetLayer = hasLayerInput ? resolveLayerId(req) : 3;

        if (
          !pngBase64 ||
          !isFiniteNum(widthMm) ||
          widthMm <= 0 ||
          !isFiniteNum(heightMm) ||
          heightMm <= 0 ||
          !isFiniteNum(xMm) ||
          !isFiniteNum(yMm) ||
          !isFiniteNum(targetLayer) ||
          !Number.isInteger(targetLayer) ||
          targetLayer <= 0
        ) {
          return packEnvelope(
            'eprjphysSilkscreenJson',
            {
              ok: false,
              error: 'INVALID_SILKSCREEN_PARAMS',
              detail: 'pngBase64, widthMm > 0, heightMm > 0, finite xMm/yMm, and valid layerId are required.',
            },
            false,
          );
        }

        const hasSilkscreenApi = Boolean(
          typeof eda !== 'undefined' &&
            eda &&
            eda.pcb_MathPolygon &&
            typeof eda.pcb_MathPolygon.convertImageToComplexPolygon === 'function' &&
            eda.pcb_PrimitiveImage &&
            typeof eda.pcb_PrimitiveImage.create === 'function',
        );
        if (!hasSilkscreenApi) {
          return packEnvelope(
            'eprjphysSilkscreenJson',
            {
              ok: false,
              error: 'SILKSCREEN_IMAGE_API_UNAVAILABLE',
              detail:
                '当前嘉立创 EDA 宿主未提供 pcb_MathPolygon / pcb_PrimitiveImage 接口，请升级专业版或使用离线导出功能。',
            },
            false,
          );
        }

        let imageBlob;
        try {
          imageBlob = base64ToBlob(pngBase64, 'image/png');
        } catch (decodeErr) {
          return packEnvelope(
            'eprjphysSilkscreenJson',
            {
              ok: false,
              error: 'INVALID_BASE64_IMAGE',
              detail: decodeErr && decodeErr.message ? decodeErr.message : String(decodeErr),
            },
            false,
          );
        }

        const widthMil = widthMm * MM_TO_MIL;
        const heightMil = heightMm * MM_TO_MIL;
        const xMil = xMm * MM_TO_MIL;
        const yMil = yMm * MM_TO_MIL;
        const rotRaw = toFiniteNum(req.rotation);
        const rotationDeg = isFiniteNum(rotRaw) ? rotRaw : 0;
        const tolerance = clampNum(req.tolerance, 0, 1, 0.4);
        const simplification = clampNum(req.simplification, 0, 1, 0.46);
        const smoothing = clampNum(req.smoothing, 0, 1.33, 0);
        const despeckling = clampNum(req.despeckling, 0, 5, 0);
        const whiteAsBackground =
          req.whiteAsBackground !== undefined ? Boolean(req.whiteAsBackground) : true;
        const inversion = req.inversion !== undefined ? Boolean(req.inversion) : false;
        const vectorizeParams = {
          tolerance,
          simplification,
          smoothing,
          despeckling,
          whiteAsBackground,
          inversion,
        };

        try {
          const complexPolygon = await eda.pcb_MathPolygon.convertImageToComplexPolygon(
            imageBlob,
            widthMil,
            heightMil,
            tolerance,
            simplification,
            smoothing,
            despeckling,
            whiteAsBackground,
            inversion,
          );
          assertCanExecute();
          if (!complexPolygon) {
            return packEnvelope(
              'eprjphysSilkscreenJson',
              {
                ok: false,
                error: 'SILKSCREEN_VECTORIZE_FAILED',
                detail: 'Failed to vectorize silkscreen image into complex polygon.',
              },
              false,
            );
          }

          const img = await eda.pcb_PrimitiveImage.create(
            xMil,
            yMil,
            complexPolygon,
            targetLayer,
            widthMil,
            heightMil,
            rotationDeg,
            Boolean(req.mirror),
            Boolean(req.lock),
          );
          assertCanExecute();
          if (!img) {
            return packEnvelope(
              'eprjphysSilkscreenJson',
              {
                ok: false,
                error: 'SILKSCREEN_CREATE_FAILED',
                detail: 'pcb_PrimitiveImage.create returned an empty result.',
              },
              false,
            );
          }

          const primitiveId = callState(img, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);

          if (req.zoomToPlaced !== false) {
            try {
              if (
                primitiveId !== undefined &&
                primitiveId !== null &&
                primitiveId !== '' &&
                eda.pcb_SelectControl &&
                typeof eda.pcb_SelectControl.doSelectPrimitives === 'function'
              ) {
                await eda.pcb_SelectControl.doSelectPrimitives([primitiveId]);
              }
            } catch (_selErr) {
              // Best-effort selection.
            }
            try {
              if (
                eda.dmt_EditorControl &&
                typeof eda.dmt_EditorControl.zoomToRegion === 'function'
              ) {
                const halfX = Math.max(ZOOM_HALF_MIL, widthMil);
                const halfY = Math.max(ZOOM_HALF_MIL, heightMil);
                await eda.dmt_EditorControl.zoomToRegion(
                  xMil - halfX,
                  xMil + halfX,
                  yMil + halfY,
                  yMil - halfY,
                );
              }
            } catch (_zoomErr) {
              // Best-effort zoom.
            }
          }

          return packEnvelope(
            'eprjphysSilkscreenJson',
            {
              ok: true,
              primitiveId: primitiveId !== undefined ? primitiveId : null,
              layerId: targetLayer,
              xMm,
              yMm,
              widthMm,
              heightMm,
              xMil,
              yMil,
              widthMil,
              heightMil,
              vectorizeParams,
            },
            false,
          );
        } catch (err) {
          if (
            err &&
            (err.code === 'BRIDGE_OWNERSHIP_LOST' || err.code === 'EXECUTION_DEADLINE_EXCEEDED')
          ) {
            throw err;
          }
          return packEnvelope(
            'eprjphysSilkscreenJson',
            {
              ok: false,
              error: 'SILKSCREEN_PLACE_FAILED',
              detail: err && err.message ? err.message : String(err),
            },
            false,
          );
        }
      });
    },

    '/bridge/eprjphys/silkscreen/delete': async function handleSilkscreenDelete(params) {
      return await runGuarded(async () => {
        const req = params && typeof params === 'object' ? params : {};
        let rawIds = [];
        if (Array.isArray(req.primitiveIds)) {
          rawIds = req.primitiveIds;
        } else if (req.primitiveId !== undefined && req.primitiveId !== null && req.primitiveId !== '') {
          rawIds = [req.primitiveId];
        }
        const ids = rawIds.filter((id) => id !== undefined && id !== null && String(id).trim() !== '');
        if (ids.length === 0) {
          return packEnvelope(
            'eprjphysSilkscreenJson',
            {
              ok: false,
              error: 'NO_PRIMITIVE_IDS_PROVIDED',
              deletedIds: [],
              failedIds: [],
            },
            false,
          );
        }

        if (
          typeof eda === 'undefined' ||
          !eda ||
          !eda.pcb_PrimitiveImage ||
          typeof eda.pcb_PrimitiveImage.delete !== 'function'
        ) {
          return packEnvelope(
            'eprjphysSilkscreenJson',
            {
              ok: false,
              error: 'SILKSCREEN_IMAGE_API_UNAVAILABLE',
              detail:
                '当前嘉立创 EDA 宿主未提供 pcb_PrimitiveImage.delete 接口，请升级专业版或手动删除图元。',
              deletedIds: [],
              failedIds: ids,
            },
            false,
          );
        }

        const deletedIds = [];
        const failedIds = [];
        for (let i = 0; i < ids.length; i += 1) {
          assertCanExecute();
          const id = ids[i];
          try {
            const res = await eda.pcb_PrimitiveImage.delete(id);
            if (res === false) {
              failedIds.push(id);
            } else {
              deletedIds.push(id);
            }
          } catch (_delErr) {
            failedIds.push(id);
          }
        }
        return packEnvelope(
          'eprjphysSilkscreenJson',
          {
            ok: failedIds.length === 0,
            deletedIds,
            failedIds,
          },
          false,
        );
      });
    },

    '/bridge/eprjphys/envelope/roundtrip': async function handleEnvelopeRoundtrip(params) {
      return await runGuarded(async () => {
        const req = params && typeof params === 'object' ? params : {};
        const key = typeof req.envelopeKey === 'string' && req.envelopeKey ? req.envelopeKey : 'eprjphysResultJson';
        const decoded = unpackEnvelope(req, key);
        return packEnvelope(key, { ok: true, decoded }, Boolean(req.statusOnly));
      });
    },
  };

  return {
    abi: ABI_VERSION,
    isIdle,
    setOwnershipGuard,
    setExecutionDeadline,
    packEnvelope,
    unpackEnvelope,
    extractDrcErrorCount,
    extractDrcInfo,
    diffDrcInfo,
    buildDrcFingerprint,
    handlers,
  };
})();
