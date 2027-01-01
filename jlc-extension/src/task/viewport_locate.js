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

  async function readHostThemeSafe() {
    try {
      const theme = await raceWithTimeout(eda.sys_Window.getCurrentTheme(), 1500);
      return theme === 'dark' || theme === 'light' ? theme : null;
    } catch (_) {
      return null;
    }
  }

  const projectSchematicCache = new Map();

  function isGroundPourNetName(netName) {
    const s = String(netName || '').trim();
    if (!s) return false;
    return /(?:^|[_-])(?:GND|AGND|DGND|PGND|VSS|GNDA|GNDD|GROUND)(?:$|[_-\d])/i.test(s);
  }

  function orient2d(ax, ay, bx, by, cx, cy) {
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
  }

  function onSegment2d(ax, ay, bx, by, px, py) {
    return (
      px >= Math.min(ax, bx) - 1e-6 &&
      px <= Math.max(ax, bx) + 1e-6 &&
      py >= Math.min(ay, by) - 1e-6 &&
      py <= Math.max(ay, by) + 1e-6
    );
  }

  function segmentsIntersect2d(ax, ay, bx, by, cx, cy, dx, dy) {
    const o1 = orient2d(ax, ay, bx, by, cx, cy);
    const o2 = orient2d(ax, ay, bx, by, dx, dy);
    const o3 = orient2d(cx, cy, dx, dy, ax, ay);
    const o4 = orient2d(cx, cy, dx, dy, bx, by);
    if (((o1 > 0 && o2 < 0) || (o1 < 0 && o2 > 0)) && ((o3 > 0 && o4 < 0) || (o3 < 0 && o4 > 0))) {
      return true;
    }
    if (Math.abs(o1) <= 1e-6 && onSegment2d(ax, ay, bx, by, cx, cy)) return true;
    if (Math.abs(o2) <= 1e-6 && onSegment2d(ax, ay, bx, by, dx, dy)) return true;
    if (Math.abs(o3) <= 1e-6 && onSegment2d(cx, cy, dx, dy, ax, ay)) return true;
    if (Math.abs(o4) <= 1e-6 && onSegment2d(cx, cy, dx, dy, bx, by)) return true;
    return false;
  }

  function segmentToSegmentDistanceMil(ax, ay, bx, by, cx, cy, dx, dy) {
    if (segmentsIntersect2d(ax, ay, bx, by, cx, cy, dx, dy)) return 0;
    const seg1 = { sx: ax, sy: ay, ex: bx, ey: by };
    const seg2 = { sx: cx, sy: cy, ex: dx, ey: dy };
    return Math.min(
      pointSegmentDistance(cx, cy, seg1),
      pointSegmentDistance(dx, dy, seg1),
      pointSegmentDistance(ax, ay, seg2),
      pointSegmentDistance(bx, by, seg2),
    );
  }

  function resolveTargetLayerIds(rawLayer) {
    if (rawLayer === undefined || rawLayer === null || rawLayer === '') return [];
    if (typeof rawLayer === 'number' && Number.isFinite(rawLayer)) return [rawLayer];
    const parts = String(rawLayer)
      .split(/->|,|\||\//)
      .map((s) => s.trim())
      .filter(Boolean);
    const ids = [];
    for (let i = 0; i < parts.length; i += 1) {
      const lid = resolveLayerId({ layer: parts[i] });
      if (isFiniteNum(lid) && ids.indexOf(lid) < 0) ids.push(lid);
    }
    return ids;
  }

  function readPointAnyMil(rawMil, rawMm) {
    const ptMil = readPoint(rawMil);
    if (ptMil) return ptMil;
    const ptMm = readPoint(rawMm);
    if (ptMm) return { x: ptMm.x * MM_TO_MIL, y: ptMm.y * MM_TO_MIL };
    return null;
  }

  function normalizeLocateViewport(req) {
    const hasRawXMil = req.x_mil !== undefined && req.x_mil !== null && req.x_mil !== '';
    const hasRawXMilCamel = req.xMil !== undefined && req.xMil !== null && req.xMil !== '';
    const hasRawYMil = req.y_mil !== undefined && req.y_mil !== null && req.y_mil !== '';
    const hasRawYMilCamel = req.yMil !== undefined && req.yMil !== null && req.yMil !== '';
    const hasRawXMm = (req.x_mm !== undefined && req.x_mm !== null && req.x_mm !== '') ||
      (req.xMm !== undefined && req.xMm !== null && req.xMm !== '');
    const hasRawYMm = (req.y_mm !== undefined && req.y_mm !== null && req.y_mm !== '') ||
      (req.yMm !== undefined && req.yMm !== null && req.yMm !== '');

    let xMil = toFiniteNum(hasRawXMil ? req.x_mil : (hasRawXMilCamel ? req.xMil : NaN));
    let yMil = toFiniteNum(hasRawYMil ? req.y_mil : (hasRawYMilCamel ? req.yMil : NaN));
    const xMmIn = toFiniteNum(req.x_mm !== undefined ? req.x_mm : req.xMm);
    const yMmIn = toFiniteNum(req.y_mm !== undefined ? req.y_mm : req.yMm);
    if (!isFiniteNum(xMil) && isFiniteNum(xMmIn)) xMil = xMmIn * MM_TO_MIL;
    if (!isFiniteNum(yMil) && isFiniteNum(yMmIn)) yMil = yMmIn * MM_TO_MIL;

    const startPt = readPointAnyMil(
      req.start_mil !== undefined ? req.start_mil : req.startMil,
      req.start_mm !== undefined ? req.start_mm : req.startMm,
    );
    const endPt = readPointAnyMil(
      req.end_mil !== undefined ? req.end_mil : req.endMil,
      req.end_mm !== undefined ? req.end_mm : req.endMm,
    );
    if ((!isFiniteNum(xMil) || !isFiniteNum(yMil)) && startPt && endPt) {
      xMil = 0.5 * (startPt.x + endPt.x);
      yMil = 0.5 * (startPt.y + endPt.y);
    }

    const rawBox = Array.isArray(req.zoom_box_mil) && req.zoom_box_mil.length === 4
      ? req.zoom_box_mil
      : (Array.isArray(req.zoomBoxMil) && req.zoomBoxMil.length === 4 ? req.zoomBoxMil : null);
    let parsedBox = null;
    if (rawBox) {
      const nums = rawBox.map(toFiniteNum);
      if (nums.every(isFiniteNum)) {
        parsedBox = [
          Math.min(nums[0], nums[1]),
          Math.max(nums[0], nums[1]),
          Math.max(nums[2], nums[3]),
          Math.min(nums[2], nums[3]),
        ];
      }
    }

    if ((!isFiniteNum(xMil) || !isFiniteNum(yMil)) && parsedBox) {
      xMil = 0.5 * (parsedBox[0] + parsedBox[1]);
      yMil = 0.5 * (parsedBox[2] + parsedBox[3]);
    }

    const hasExplicitCoords =
      (hasRawXMil || hasRawXMilCamel || hasRawXMm) &&
      (hasRawYMil || hasRawYMilCamel || hasRawYMm) &&
      isFiniteNum(xMil) &&
      isFiniteNum(yMil);
    const hasSegmentCoords = Boolean(startPt && endPt);
    const hasLocalRoi = Boolean(hasExplicitCoords || hasSegmentCoords || parsedBox);

    const lengthMmRaw = toFiniteNum(req.length_mm !== undefined ? req.length_mm : req.lengthMm);
    const segSpanMm = startPt && endPt
      ? Math.hypot(endPt.x - startPt.x, endPt.y - startPt.y) * MIL_TO_MM
      : NaN;
    const lengthMm = isFiniteNum(lengthMmRaw) && lengthMmRaw > 0
      ? lengthMmRaw
      : (isFiniteNum(segSpanMm) && segSpanMm > 0 ? segSpanMm : NaN);

    const kindLow = typeof req.kind === 'string' ? req.kind.trim().toLowerCase() : '';
    const isReturnDefect =
      kindLow === 'split' ||
      kindLow === 'split_crossing' ||
      kindLow === 'antipad_void' ||
      kindLow === 'layer_transition' ||
      (isFiniteNum(lengthMm) && lengthMm > 0);

    const maxViewportMil = 960; // ~24.4 mm max local ROI; prevents whole-board net bbox zoom-out
    let box = null;
    if (parsedBox) {
      const bw = parsedBox[1] - parsedBox[0];
      const bh = parsedBox[2] - parsedBox[3];
      if (bw <= maxViewportMil && bh <= maxViewportMil && bw >= 20 && bh >= 20) {
        box = parsedBox;
      }
    }

    const cx = isFiniteNum(xMil) ? xMil : 0;
    const cy = isFiniteNum(yMil) ? yMil : 0;
    if (isReturnDefect && isFiniteNum(xMil) && isFiniteNum(yMil)) {
      const gapMm = isFiniteNum(lengthMm) && lengthMm > 0 ? lengthMm : 0;
      const desiredSpanMm = Math.min(24.0, Math.max(9.5, gapMm * 2.5));
      const desiredHalfMil = 0.5 * desiredSpanMm * MM_TO_MIL;
      const segHalfX = startPt && endPt ? 0.5 * Math.abs(endPt.x - startPt.x) + 80 : 0;
      const segHalfY = startPt && endPt ? 0.5 * Math.abs(endPt.y - startPt.y) + 80 : 0;
      const halfX = Math.min(0.5 * maxViewportMil, Math.max(desiredHalfMil, segHalfX));
      const halfY = Math.min(0.5 * maxViewportMil, Math.max(desiredHalfMil, segHalfY));
      const curW = box ? box[1] - box[0] : 0;
      const curH = box ? box[2] - box[3] : 0;
      if (!box || Math.max(curW, curH) < desiredHalfMil * 1.6 || Math.max(curW, curH) > maxViewportMil) {
        box = [cx - halfX, cx + halfX, cy + halfY, cy - halfY];
      }
    }

    if (!box) {
      box = [
        cx - ZOOM_HALF_MIL,
        cx + ZOOM_HALF_MIL,
        cy + ZOOM_HALF_MIL,
        cy - ZOOM_HALF_MIL,
      ];
    }

    return {
      xMil: cx,
      yMil: cy,
      xMm: isFiniteNum(xMil) ? Number((cx * MIL_TO_MM).toFixed(3)) : null,
      yMm: isFiniteNum(yMil) ? Number((cy * MIL_TO_MM).toFixed(3)) : null,
      hasCoords: isFiniteNum(xMil) && isFiniteNum(yMil),
      hasLocalRoi,
      startPt,
      endPt,
      lengthMm: isFiniteNum(lengthMm) ? lengthMm : null,
      box,
    };
  }

  async function queryPrimitivesForNetsSafe(apiObj, netSet, netList) {
    if (!apiObj || typeof apiObj.getAll !== 'function') return [];
    const collected = [];
    const seenIds = new Set();
    const pushFiltered = (arr) => {
      if (!Array.isArray(arr)) return;
      for (let i = 0; i < arr.length; i += 1) {
        const item = arr[i];
        if (!item) continue;
        const rawNet = String(firstDefined(callState(item, 'getState_Net', ['net', 'netName']), '')).trim();
        if (netSet.size > 0 && (!rawNet || !netSet.has(rawNet))) continue;
        const id = callState(item, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
        if (id === undefined || id === null || id === '') continue;
        const key = String(id);
        if (seenIds.has(key)) continue;
        seenIds.add(key);
        collected.push(item);
      }
    };

    // Prefer unfiltered getAll() first (EasyEDA browser edition can miss items on filtered getAll),
    // then fall back to per-net getAll(net) if unfiltered getAll() returned empty or threw.
    try {
      const allItems = await apiObj.getAll();
      pushFiltered(allItems);
    } catch (_eAll) {
      // Fall back to net-filtered getAll below.
    }
    if (collected.length === 0 && netList.length > 0) {
      for (let n = 0; n < netList.length; n += 4) {
        const batch = await Promise.all(netList.slice(n, n + 4).map(async name => {
          try { return await apiObj.getAll(name); } catch (_) { return []; }
        }));
        batch.forEach(pushFiltered);
      }
    }
    return collected;
  }

  async function collectLocalPcbPrimitivesForLocate(probeNets, targetLayerIds, xMil, yMil, startPt, endPt, box) {
    const netList = probeNets.filter((n) => typeof n === 'string' && n.trim() && !isGroundPourNetName(n));
    if (netList.length === 0) {
      return { selectedIds: [], totalNetPrimitives: 0, selectionMode: 'none', nearestDistMil: null };
    }
    const netSet = new Set(netList);
    const hasTargetSeg = Boolean(
      startPt &&
      endPt &&
      Math.hypot(endPt.x - startPt.x, endPt.y - startPt.y) > 1e-3,
    );
    const candidates = [];
    const seenGlobalIds = new Set();

    const distToPoint = (px, py) => {
      if (hasTargetSeg) {
        return pointSegmentDistance(px, py, { sx: startPt.x, sy: startPt.y, ex: endPt.x, ey: endPt.y });
      }
      return Math.hypot(px - xMil, py - yMil);
    };
    const distToSeg = (sx, sy, ex, ey) => {
      if (hasTargetSeg) {
        return segmentToSegmentDistanceMil(sx, sy, ex, ey, startPt.x, startPt.y, endPt.x, endPt.y);
      }
      return pointSegmentDistance(xMil, yMil, { sx, sy, ex, ey });
    };
    const matchesLayer = (layerVal, isMultiLayerObj) => {
      if (!targetLayerIds || targetLayerIds.length === 0) return true;
      if (isMultiLayerObj) return true;
      if (!isFiniteNum(layerVal)) return true;
      return targetLayerIds.indexOf(layerVal) >= 0;
    };

    const [lines, arcs, vias, pads] = await Promise.all([
      eda.pcb_PrimitiveLine, eda.pcb_PrimitiveArc, eda.pcb_PrimitiveVia, eda.pcb_PrimitivePad,
    ].map(api => queryPrimitivesForNetsSafe(api, netSet, netList)));
    for (let i = 0; i < lines.length; i += 1) {
      const g = readLineGeometry(lines[i]);
      if (!g) continue;
      const idKey = String(g.id);
      if (seenGlobalIds.has(idKey)) continue;
      seenGlobalIds.add(idKey);
      const halfSize = isFiniteNum(g.width) && g.width > 0 ? 0.5 * g.width : 4;
      candidates.push({
        id: g.id,
        kind: 'line',
        kindRank: 0,
        layerMatch: matchesLayer(g.layer, false),
        halfSizeMil: halfSize,
        distMil: distToSeg(g.sx, g.sy, g.ex, g.ey),
      });
    }

    for (let i = 0; i < arcs.length; i += 1) {
      const arc = arcs[i];
      const id = callState(arc, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
      if (id === undefined || id === null || id === '') continue;
      const idKey = String(id);
      if (seenGlobalIds.has(idKey)) continue;
      const sx = toFiniteNum(callState(arc, 'getState_StartX', ['startX', 'start_x', 'x']));
      const sy = toFiniteNum(callState(arc, 'getState_StartY', ['startY', 'start_y', 'y']));
      const ex = toFiniteNum(callState(arc, 'getState_EndX', ['endX', 'end_x']));
      const ey = toFiniteNum(callState(arc, 'getState_EndY', ['endY', 'end_y']));
      const layer = toFiniteNum(callState(arc, 'getState_Layer', ['layer', 'layerId']));
      const width = toFiniteNum(callState(arc, 'getState_LineWidth', ['lineWidth', 'width']));
      let d = Infinity;
      if ([sx, sy, ex, ey].every(isFiniteNum)) {
        d = distToSeg(sx, sy, ex, ey);
      } else if (isFiniteNum(sx) && isFiniteNum(sy)) {
        d = distToPoint(sx, sy);
      }
      if (!isFiniteNum(d)) continue;
      seenGlobalIds.add(idKey);
      candidates.push({
        id,
        kind: 'arc',
        kindRank: 0,
        layerMatch: matchesLayer(layer, false),
        halfSizeMil: isFiniteNum(width) && width > 0 ? 0.5 * width : 4,
        distMil: d,
      });
    }

    for (let i = 0; i < vias.length; i += 1) {
      const via = vias[i];
      const id = callState(via, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
      if (id === undefined || id === null || id === '') continue;
      const idKey = String(id);
      if (seenGlobalIds.has(idKey)) continue;
      const vx = toFiniteNum(callState(via, 'getState_X', ['x', 'x_mil']));
      const vy = toFiniteNum(callState(via, 'getState_Y', ['y', 'y_mil']));
      if (!isFiniteNum(vx) || !isFiniteNum(vy)) continue;
      const dia = toFiniteNum(callState(via, 'getState_Diameter', ['diameter', 'diameter_mil']));
      seenGlobalIds.add(idKey);
      candidates.push({
        id,
        kind: 'via',
        kindRank: 1,
        layerMatch: matchesLayer(undefined, true),
        halfSizeMil: isFiniteNum(dia) && dia > 0 ? 0.5 * dia : 12,
        distMil: distToPoint(vx, vy),
      });
    }

    for (let i = 0; i < pads.length; i += 1) {
      const pad = pads[i];
      const id = callState(pad, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
      if (id === undefined || id === null || id === '') continue;
      const idKey = String(id);
      if (seenGlobalIds.has(idKey)) continue;
      const px = toFiniteNum(callState(pad, 'getState_X', ['x', 'x_mil']));
      const py = toFiniteNum(callState(pad, 'getState_Y', ['y', 'y_mil']));
      if (!isFiniteNum(px) || !isFiniteNum(py)) continue;
      const layer = toFiniteNum(callState(pad, 'getState_Layer', ['layer', 'layerId']));
      const pw = toFiniteNum(callState(pad, 'getState_Width', ['width']));
      const ph = toFiniteNum(callState(pad, 'getState_Height', ['height']));
      const halfPad = Math.max(isFiniteNum(pw) ? 0.5 * pw : 10, isFiniteNum(ph) ? 0.5 * ph : 10);
      seenGlobalIds.add(idKey);
      candidates.push({
        id,
        kind: 'pad',
        kindRank: 2,
        layerMatch: matchesLayer(layer, layer === 12),
        halfSizeMil: halfPad,
        distMil: distToPoint(px, py),
      });
    }

    const totalNetPrimitives = candidates.length;
    if (totalNetPrimitives === 0) {
      return { selectedIds: [], totalNetPrimitives: 0, selectionMode: 'no_net_primitives', nearestDistMil: null };
    }

    const boxW = box ? Math.abs(box[1] - box[0]) : ZOOM_HALF_MIL * 2;
    const boxH = box ? Math.abs(box[2] - box[3]) : ZOOM_HALF_MIL * 2;
    const maxLocalRadiusMil = Math.max(120, 0.72 * Math.max(boxW, boxH));

    const layerMatchedLocal = candidates.filter((c) => c.layerMatch && c.distMil <= maxLocalRadiusMil);
    const pool = (layerMatchedLocal.length > 0 ? layerMatchedLocal : candidates).slice();
    pool.sort((a, b) => {
      const effA = Math.max(0, a.distMil - Math.min(a.halfSizeMil, 24));
      const effB = Math.max(0, b.distMil - Math.min(b.halfSizeMil, 24));
      if (Math.abs(effA - effB) > 1.5) return effA - effB;
      if (a.kindRank !== b.kindRank) return a.kindRank - b.kindRank;
      return a.distMil - b.distMil;
    });

    const touchTolMil = 18;
    const touching = pool.filter((c) => c.distMil <= c.halfSizeMil + touchTolMil);
    let selectedIds = [];
    let selectionMode = 'out_of_roi';
    if (touching.length > 0) {
      // Cap localized selection to at most 3 segments directly crossing/touching the defect
      // so EasyEDA never selects all 18 objects of the net across the whole PCB.
      const maxLocalSelect = Math.min(3, Math.max(1, totalNetPrimitives > 3 ? 2 : touching.length));
      selectedIds = touching.slice(0, maxLocalSelect).map((c) => c.id);
      selectionMode = 'defect_intersecting_primitives';
    } else if (pool.length > 0 && pool[0].distMil <= maxLocalRadiusMil) {
      selectedIds = [pool[0].id];
      selectionMode = 'nearest_local_primitive';
    }

    return {
      selectedIds,
      totalNetPrimitives,
      selectionMode,
      nearestDistMil: pool.length > 0 ? Number(pool[0].distMil.toFixed(2)) : null,
    };
  }

  // Multiple of 3 keeps base64 padding confined to the final chunk while
  // staying well under JS apply() argument limits (matching BridgeProtocol).
