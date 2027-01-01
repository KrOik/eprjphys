  function readViaGeometry(via) {
    const x = toFiniteNum(callState(via, 'getState_X', ['x', 'centerX', 'x_mil']));
    const y = toFiniteNum(callState(via, 'getState_Y', ['y', 'centerY', 'y_mil']));
    if (!isFiniteNum(x) || !isFiniteNum(y)) return null;
    const id = callState(via, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
    if (id === undefined || id === null || id === '') return null;
    const net = callState(via, 'getState_Net', ['net', 'netName']);
    const hole = toFiniteNum(
      callState(via, 'getState_HoleDiameter', ['holeDiameter', 'hole', 'hole_mil', 'drill']),
    );
    const diameter = toFiniteNum(
      callState(via, 'getState_Diameter', ['diameter', 'padDiameter', 'diameter_mil', 'pad']),
    );
    const viaType = toFiniteNum(callState(via, 'getState_ViaType', ['viaType', 'type']));
    return { id, x, y, net, hole, diameter, viaType };
  }

  async function fetchViasForNet(net) {
    if (!eda || !eda.pcb_PrimitiveVia || typeof eda.pcb_PrimitiveVia.getAll !== 'function') {
      return [];
    }
    assertCanExecute();
    let vias = [];
    if (net) {
      const byNet = await eda.pcb_PrimitiveVia.getAll(net);
      assertCanExecute();
      if (Array.isArray(byNet) && byNet.length > 0) {
        vias = byNet;
      }
    }
    if (vias.length === 0) {
      const all = await eda.pcb_PrimitiveVia.getAll();
      assertCanExecute();
      if (Array.isArray(all)) vias = all;
    }
    return vias;
  }

  function scalePoint(raw, scale) {
    const pt = readPoint(raw);
    return pt ? { x: pt.x * scale, y: pt.y * scale } : null;
  }

  async function applyMoveStitchingViaPatch(p, undoLog) {
    const kind = MOVE_STITCHING_VIA_KIND;
    if (
      typeof eda === 'undefined' ||
      !eda ||
      !eda.pcb_PrimitiveVia ||
      typeof eda.pcb_PrimitiveVia.getAll !== 'function'
    ) {
      return { status: 'skipped', kind, reason: 'PRIMITIVE_VIA_API_UNAVAILABLE' };
    }
    const params = p && p.params && typeof p.params === 'object' ? p.params : {};
    const fromPt =
      scalePoint(p.from_mil !== undefined ? p.from_mil : params.from_mil, 1) ||
      scalePoint(p.from_mm !== undefined ? p.from_mm : params.from_mm, MM_TO_MIL);
    const toPt =
      scalePoint(p.to_mil !== undefined ? p.to_mil : params.to_mil, 1) ||
      scalePoint(p.to_mm !== undefined ? p.to_mm : params.to_mm, MM_TO_MIL);
    const rawAction = String(firstDefined(p.action, params.action, '')).trim().toLowerCase();
    const isDelete = rawAction === 'delete' || (!rawAction && !toPt && (p.to_mil === null || p.to_mm === null || params.to_mm === null));
    if (!fromPt || (!isDelete && !toPt)) {
      return { status: 'skipped', kind, reason: 'INVALID_MOVE_VIA_PATCH' };
    }
    const net = String(firstDefined(p.net, params.net, 'GND')).trim() || 'GND';
    const tolRaw = toFiniteNum(firstDefined(p.match_tol_mil, params.match_tol_mil));
    const tol = isFiniteNum(tolRaw) && tolRaw > 0 ? Math.min(tolRaw, 80) : DEFAULT_VIA_MATCH_TOL_MIL;

    assertCanExecute();
    let vias;
    try {
      vias = await fetchViasForNet(net);
    } catch (err) {
      if (isGuardFailureError(err)) throw err;
      return {
        status: 'error',
        kind,
        reason: 'VIA_LOOKUP_FAILED',
        detail: err && err.message ? err.message : String(err),
      };
    }
    assertCanExecute();

    let match = null;
    let bestDist = Infinity;
    const netUpper = net.toUpperCase();
    for (let i = 0; i < vias.length; i += 1) {
      const g = readViaGeometry(vias[i]);
      if (!g) continue;
      if (net && typeof g.net === 'string' && g.net && g.net.trim().toUpperCase() !== netUpper) {
        continue;
      }
      const d = Math.hypot(g.x - fromPt.x, g.y - fromPt.y);
      if (d <= tol && d < bestDist) {
        bestDist = d;
        match = g;
      }
    }
    if (!match) {
      return { status: 'skipped', kind, reason: 'STITCHING_VIA_NOT_FOUND' };
    }

    const origHoleMil = isFiniteNum(match.hole) ? match.hole : 12;
    const origDiaMil = isFiniteNum(match.diameter) ? match.diameter : Math.max(24, origHoleMil * 1.8);
    const origViaType = isFiniteNum(match.viaType) ? match.viaType : 2;

    if (isDelete) {
      if (typeof eda.pcb_PrimitiveVia.delete !== 'function') {
        return { status: 'skipped', kind, reason: 'PRIMITIVE_VIA_DELETE_UNAVAILABLE' };
      }
      await assertWriteAllowed();
      const delRes = await eda.pcb_PrimitiveVia.delete(match.id);
      if (delRes === false) {
        throw new Error('VIA_DELETE_FAILED');
      }
      if (undoLog) {
        undoLog.push({
          op: 'recreate_via',
          id: match.id,
          net,
          x: match.x,
          y: match.y,
          hole: origHoleMil,
          diameter: origDiaMil,
          viaType: origViaType,
        });
      }
      assertCanExecute();
      return {
        status: 'applied',
        kind,
        action: 'delete',
        net,
        primitiveId: match.id,
        primitiveIds: [],
        deletedIds: [match.id],
        fromMil: [match.x, match.y],
      };
    }

    if (typeof eda.pcb_PrimitiveVia.modify === 'function') {
      await assertWriteAllowed();
      try {
        const modRes = await eda.pcb_PrimitiveVia.modify(match.id, { x: toPt.x, y: toPt.y });
        if (modRes !== false && modRes !== null) {
          if (undoLog) {
            undoLog.push({ op: 'restore_via', id: match.id, prev: { x: match.x, y: match.y } });
          }
          assertCanExecute();
          return {
            status: 'applied',
            kind,
            action: 'move',
            method: 'modify',
            net,
            primitiveId: match.id,
            primitiveIds: [match.id],
            fromMil: [match.x, match.y],
            toMil: [toPt.x, toPt.y],
          };
        }
      } catch (_modErr) {
        if (isGuardFailureError(_modErr)) throw _modErr;
        // Fall through to delete + create when modify signature differs.
      }
    }

    if (
      typeof eda.pcb_PrimitiveVia.delete !== 'function' ||
      typeof eda.pcb_PrimitiveVia.create !== 'function'
    ) {
      return { status: 'skipped', kind, reason: 'PRIMITIVE_VIA_MODIFY_UNAVAILABLE' };
    }
    let holeMil = toFiniteNum(p.hole_mil !== undefined ? p.hole_mil : params.hole_mil);
    if (!isFiniteNum(holeMil)) {
      const drillMm = toFiniteNum(p.drill_mm !== undefined ? p.drill_mm : params.drill_mm);
      holeMil = isFiniteNum(drillMm) ? drillMm * MM_TO_MIL : origHoleMil;
    }
    let diaMil = toFiniteNum(p.diameter_mil !== undefined ? p.diameter_mil : params.diameter_mil);
    if (!isFiniteNum(diaMil)) {
      const padMm = toFiniteNum(p.pad_mm !== undefined ? p.pad_mm : params.pad_mm);
      diaMil = isFiniteNum(padMm)
        ? padMm * MM_TO_MIL
        : (isFiniteNum(match.diameter) ? match.diameter : Math.max(24, holeMil * 1.8));
    }
    const viaType = origViaType;
    await assertWriteAllowed();
    const delRes = await eda.pcb_PrimitiveVia.delete(match.id);
    if (delRes === false) {
      throw new Error('VIA_DELETE_FAILED');
    }
    if (undoLog) {
      undoLog.push({
        op: 'recreate_via',
        id: match.id,
        net,
        x: match.x,
        y: match.y,
        hole: origHoleMil,
        diameter: origDiaMil,
        viaType: origViaType,
      });
    }
    await assertWriteAllowed();
    const created = await eda.pcb_PrimitiveVia.create(
      net,
      toPt.x,
      toPt.y,
      holeMil,
      diaMil,
      viaType,
      null,
      null,
      false,
    );
    if (created === false || created === null || !created) {
      throw new Error('VIA_MOVE_CREATE_FAILED');
    }
    const cid = callState(created, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
    if (undoLog && cid != null && cid !== '') undoLog.push({ op: 'delete_via', id: cid });
    assertCanExecute();
    return {
      status: 'applied',
      kind,
      action: 'move',
      method: 'recreate',
      net,
      primitiveId: cid != null ? cid : null,
      primitiveIds: cid != null ? [cid] : [],
      deletedIds: [match.id],
      fromMil: [match.x, match.y],
      toMil: [toPt.x, toPt.y],
    };
  }

  function parsePolygonPointsMil(p, params) {
    const rawPoly = Array.isArray(p.polygon_mil)
      ? { list: p.polygon_mil, k: 1 }
      : Array.isArray(params.polygon_mil)
        ? { list: params.polygon_mil, k: 1 }
        : Array.isArray(p.polygon_mm)
          ? { list: p.polygon_mm, k: MM_TO_MIL }
          : Array.isArray(params.polygon_mm)
            ? { list: params.polygon_mm, k: MM_TO_MIL }
            : null;
    if (rawPoly && rawPoly.list.length >= 3) {
      const pts = [];
      for (let i = 0; i < rawPoly.list.length; i += 1) {
        const pt = scalePoint(rawPoly.list[i], rawPoly.k);
        if (!pt) return null;
        pts.push(pt);
      }
      return pts.length >= 3 ? pts : null;
    }
    const rawBbox = Array.isArray(p.bbox_mil)
      ? { arr: p.bbox_mil, k: 1 }
      : Array.isArray(params.bbox_mil)
        ? { arr: params.bbox_mil, k: 1 }
        : Array.isArray(p.bbox_mm)
          ? { arr: p.bbox_mm, k: MM_TO_MIL }
          : Array.isArray(params.bbox_mm)
            ? { arr: params.bbox_mm, k: MM_TO_MIL }
            : null;
    if (rawBbox && rawBbox.arr.length >= 4) {
      const x0 = toFiniteNum(rawBbox.arr[0]) * rawBbox.k;
      const y0 = toFiniteNum(rawBbox.arr[1]) * rawBbox.k;
      const x1 = toFiniteNum(rawBbox.arr[2]) * rawBbox.k;
      const y1 = toFiniteNum(rawBbox.arr[3]) * rawBbox.k;
      if ([x0, y0, x1, y1].every(isFiniteNum) && Math.abs(x1 - x0) > 1e-4 && Math.abs(y1 - y0) > 1e-4) {
        return [
          { x: x0, y: y0 },
          { x: x1, y: y0 },
          { x: x1, y: y1 },
          { x: x0, y: y1 },
        ];
      }
    }
    return null;
  }

  function buildHostPolygonArg(ptsMil) {
    const pairs = ptsMil.map((pt) => [pt.x, pt.y]);
    if (
      typeof eda !== 'undefined' &&
      eda &&
      eda.pcb_MathPolygon &&
      typeof eda.pcb_MathPolygon.createPolygon === 'function'
    ) {
      try {
        const pathTokens = [ptsMil[0].x, ptsMil[0].y, 'L'];
        for (let i = 1; i < ptsMil.length; i += 1) {
          pathTokens.push(ptsMil[i].x, ptsMil[i].y);
        }
        const mathPoly = eda.pcb_MathPolygon.createPolygon(pathTokens);
        if (mathPoly) return mathPoly;
      } catch (_e1) {
        try {
          const mathPoly2 = eda.pcb_MathPolygon.createPolygon(pairs);
          if (mathPoly2) return mathPoly2;
        } catch (_e2) {
          // Fall back to coordinate pairs array.
        }
      }
    }
    return pairs;
  }

  async function applyKeepoutRegionPatch(p, undoLog) {
    const kind = ADD_KEEPOUT_REGION_KIND;
    const params = p && p.params && typeof p.params === 'object' ? p.params : {};
    const polyPts = parsePolygonPointsMil(p, params);
    const rawRemoveVias = Array.isArray(p.remove_vias_mil)
      ? { list: p.remove_vias_mil, k: 1 }
      : Array.isArray(params.remove_vias_mil)
        ? { list: params.remove_vias_mil, k: 1 }
        : Array.isArray(p.remove_vias_mm)
          ? { list: p.remove_vias_mm, k: MM_TO_MIL }
          : Array.isArray(params.remove_vias_mm)
            ? { list: params.remove_vias_mm, k: MM_TO_MIL }
            : { list: [], k: 1 };
    const removeViasMil = [];
    for (let i = 0; i < rawRemoveVias.list.length; i += 1) {
      const pt = scalePoint(rawRemoveVias.list[i], rawRemoveVias.k);
      if (pt) removeViasMil.push(pt);
    }
    if ((!polyPts || polyPts.length < 3) && removeViasMil.length === 0) {
      return { status: 'skipped', kind, reason: 'INVALID_KEEPOUT_PATCH' };
    }

    const rawLayers = Array.isArray(p.layers)
      ? p.layers
      : Array.isArray(params.layers)
        ? params.layers
        : p.layer
          ? [p.layer]
          : ['TopLayer', 'BottomLayer'];
    const layerIds = [];
    for (let i = 0; i < rawLayers.length; i += 1) {
      const lid =
        typeof rawLayers[i] === 'number'
          ? rawLayers[i]
          : resolveLayerId({ layer: String(rawLayers[i]) });
      if (isFiniteNum(lid) && layerIds.indexOf(lid) < 0) layerIds.push(lid);
    }
    if (layerIds.length === 0) layerIds.push(1, 2);

    const prohibitTypes = Array.isArray(p.prohibit_types)
      ? p.prohibit_types
      : Array.isArray(params.prohibit_types)
        ? params.prohibit_types
        : ['copper_pour', 'via'];

    const deletedViaIds = [];
    if (
      removeViasMil.length > 0 &&
      typeof eda !== 'undefined' &&
      eda &&
      eda.pcb_PrimitiveVia &&
      typeof eda.pcb_PrimitiveVia.getAll === 'function' &&
      typeof eda.pcb_PrimitiveVia.delete === 'function'
    ) {
      assertCanExecute();
      const allVias = await fetchViasForNet('');
      assertCanExecute();
      const tolRaw = toFiniteNum(firstDefined(p.match_tol_mil, params.match_tol_mil));
      const tol = isFiniteNum(tolRaw) && tolRaw > 0 ? Math.min(tolRaw, 80) : DEFAULT_VIA_MATCH_TOL_MIL;
      const toDeleteById = new Map();
      for (let i = 0; i < removeViasMil.length; i += 1) {
        const target = removeViasMil[i];
        for (let j = 0; j < allVias.length; j += 1) {
          const g = readViaGeometry(allVias[j]);
          if (g && Math.hypot(g.x - target.x, g.y - target.y) <= tol && !toDeleteById.has(g.id)) {
            toDeleteById.set(g.id, g);
          }
        }
      }
      for (const [vid, viaGeom] of toDeleteById.entries()) {
        await assertWriteAllowed();
        const delRes = await eda.pcb_PrimitiveVia.delete(vid);
        if (delRes === false) {
          throw new Error('KEEPOUT_VIA_DELETE_FAILED');
        }
        deletedViaIds.push(vid);
        if (undoLog) {
          const h = isFiniteNum(viaGeom.hole) ? viaGeom.hole : 12;
          const d = isFiniteNum(viaGeom.diameter) ? viaGeom.diameter : Math.max(24, h * 1.8);
          undoLog.push({
            op: 'recreate_via',
            id: vid,
            net: typeof viaGeom.net === 'string' && viaGeom.net ? viaGeom.net : 'GND',
            x: viaGeom.x,
            y: viaGeom.y,
            hole: h,
            diameter: d,
            viaType: isFiniteNum(viaGeom.viaType) ? viaGeom.viaType : 0,
          });
        }
        assertCanExecute();
      }
    }

    const createdRegionIds = [];
    let backend = null;
    let degraded = false;
    const probeWarnings = [];

    if (polyPts && polyPts.length >= 3 && typeof eda !== 'undefined' && eda) {
      const polyArg = buildHostPolygonArg(polyPts);
      const coordPairs = polyPts.map((pt) => [pt.x, pt.y]);
      const closedPairs = coordPairs.concat([coordPairs[0]]);
      for (let i = 0; i < layerIds.length; i += 1) {
        assertCanExecute();
        const lid = layerIds[i];
        let created = null;
        let stepBackend = null;
        if (eda.pcb_PrimitiveRegion && typeof eda.pcb_PrimitiveRegion.create === 'function') {
          await assertWriteAllowed();
          try {
            created = await eda.pcb_PrimitiveRegion.create(lid, polyArg, prohibitTypes, false);
            if (created) {
              backend = 'pcb_PrimitiveRegion';
              stepBackend = 'pcb_PrimitiveRegion';
            }
          } catch (e1) {
            if (isGuardFailureError(e1)) throw e1;
            await assertWriteAllowed();
            try {
              created = await eda.pcb_PrimitiveRegion.create({
                layer: lid,
                polygon: coordPairs,
                prohibitTypes,
              });
              if (created) {
                backend = 'pcb_PrimitiveRegion';
                stepBackend = 'pcb_PrimitiveRegion';
              }
            } catch (e2) {
              if (isGuardFailureError(e2)) throw e2;
              probeWarnings.push(
                'pcb_PrimitiveRegion: ' + (e2 && e2.message ? e2.message : String(e1)),
              );
            }
          }
        }
        if (!created && eda.pcb_PrimitivePour) {
          const cutoutFn =
            typeof eda.pcb_PrimitivePour.createCutout === 'function'
              ? eda.pcb_PrimitivePour.createCutout.bind(eda.pcb_PrimitivePour)
              : typeof eda.pcb_PrimitivePour.createNoSolidRegion === 'function'
                ? eda.pcb_PrimitivePour.createNoSolidRegion.bind(eda.pcb_PrimitivePour)
                : null;
          if (cutoutFn) {
            await assertWriteAllowed();
            try {
              created = await cutoutFn(lid, polyArg);
              if (created) {
                backend = 'pcb_PrimitivePour';
                stepBackend = 'pcb_PrimitivePour';
              }
            } catch (ePour) {
              if (isGuardFailureError(ePour)) throw ePour;
              probeWarnings.push(
                'pcb_PrimitivePour: ' + (ePour && ePour.message ? ePour.message : String(ePour)),
              );
            }
          }
        }
        if (
          !created &&
          eda.pcb_PrimitivePolyline &&
          typeof eda.pcb_PrimitivePolyline.create === 'function'
        ) {
          await assertWriteAllowed();
          try {
            created = await eda.pcb_PrimitivePolyline.create('', lid, closedPairs, 4, false);
            if (created) {
              backend = 'pcb_PrimitivePolyline';
              stepBackend = 'pcb_PrimitivePolyline';
              degraded = true;
            }
          } catch (ePoly) {
            if (isGuardFailureError(ePoly)) throw ePoly;
            probeWarnings.push(
              'pcb_PrimitivePolyline: ' + (ePoly && ePoly.message ? ePoly.message : String(ePoly)),
            );
          }
        }
        if (created && created !== false) {
          const rid = callState(created, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
          const storedId = rid != null && rid !== '' ? rid : 'region_L' + lid;
          createdRegionIds.push(storedId);
          if (undoLog && rid != null && rid !== '') {
            undoLog.push({ op: 'delete_region', id: rid, backend: stepBackend });
          }
        }
        assertCanExecute();
      }
    }

    if (createdRegionIds.length === 0 && deletedViaIds.length === 0) {
      return {
        status: 'skipped',
        kind,
        reason: 'KEEPOUT_REGION_API_UNAVAILABLE',
        degraded: true,
        layers: layerIds,
        probeWarnings,
      };
    }

    return {
      status: 'applied',
      kind,
      refdes: String(firstDefined(p.refdes, params.refdes, '')),
      backend: backend || 'via_cleanup_only',
      degraded: degraded || (Boolean(polyPts) && createdRegionIds.length < layerIds.length),
      layers: layerIds,
      deletedViaIds,
      createdRegionIds,
      primitiveId: createdRegionIds[0] || deletedViaIds[0] || null,
      primitiveIds: createdRegionIds,
      probeWarnings: probeWarnings.length > 0 ? probeWarnings : undefined,
    };
  }

