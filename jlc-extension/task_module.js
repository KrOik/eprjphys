var eprjphysTaskModule = (() => {
  'use strict';

  const ABI_VERSION = 1;
  const ZOOM_HALF_MIL = 120;

  let activeTasks = 0;
  let ownershipGuard = null;
  let executionGuard = null;
  let writing = false;
  let externalExecutionDeadline = null;
  const activeScopedDeadlines = new Set();

  function makeCodedError(code, message) {
    return Object.assign(new Error(message || code), { code });
  }

  function isGuardFailureError(err) {
    return Boolean(
      err &&
        (err.code === 'BRIDGE_OWNERSHIP_LOST' ||
          err.code === 'EXECUTION_DEADLINE_EXCEEDED' ||
          err.message === 'BRIDGE_OWNERSHIP_LOST' ||
          err.message === 'EXECUTION_DEADLINE_EXCEEDED'),
    );
  }

  function isIdle() {
    return activeTasks === 0 && !writing;
  }

  function setOwnershipGuard(fn) {
    if (fn !== null && fn !== undefined && typeof fn !== 'function') {
      throw new TypeError('ownershipGuard must be a function or null');
    }
    ownershipGuard = typeof fn === 'function' ? fn : null;
  }

  // The host's active document can change at every await, including during DRC.
  function setExecutionGuard(fn) {
    if (fn != null && typeof fn !== 'function') {
      throw new TypeError('executionGuard must be a function or null');
    }
    if (writing) throw makeCodedError('TASK_MODULE_BUSY', 'TASK_MODULE_BUSY');
    executionGuard = fn || null;
  }

  function getEffectiveExecutionDeadline() {
    let minDeadline = externalExecutionDeadline;
    if (activeScopedDeadlines.size > 0) {
      for (const entry of activeScopedDeadlines) {
        if (minDeadline === null || entry.deadline < minDeadline) {
          minDeadline = entry.deadline;
        }
      }
    }
    return minDeadline;
  }

  function checkOwnershipGuardSync() {
    if (!ownershipGuard) return true;
    try {
      return Boolean(ownershipGuard());
    } catch (guardErr) {
      if (isGuardFailureError(guardErr)) throw guardErr;
      throw makeCodedError('BRIDGE_OWNERSHIP_LOST', 'BRIDGE_OWNERSHIP_LOST');
    }
  }

  async function assertWriteAllowed() {
    assertCanExecute();
    if (executionGuard) {
      let allowed = false;
      try {
        allowed = (await executionGuard()) === true;
      } catch (guardErr) {
        if (isGuardFailureError(guardErr)) throw guardErr;
        throw makeCodedError('BRIDGE_OWNERSHIP_LOST', 'BRIDGE_OWNERSHIP_LOST');
      }
      if (!allowed) {
        throw makeCodedError('BRIDGE_OWNERSHIP_LOST', 'BRIDGE_OWNERSHIP_LOST');
      }
    }
    assertCanExecute();
  }

  function normalizeOptionalDeadline(deadlineOpt) {
    if (deadlineOpt === null || deadlineOpt === undefined) return null;
    if (typeof deadlineOpt === 'number' && Number.isFinite(deadlineOpt)) return deadlineOpt;
    return null;
  }

  async function runGuarded(taskFn, deadlineOpt) {
    const reqDeadline = normalizeOptionalDeadline(deadlineOpt);
    assertCanExecute();
    if (reqDeadline !== null && Date.now() > reqDeadline) {
      throw makeCodedError('EXECUTION_DEADLINE_EXCEEDED', 'EXECUTION_DEADLINE_EXCEEDED');
    }
    const deadlineToken = reqDeadline !== null ? { deadline: reqDeadline } : null;
    activeTasks += 1;
    if (deadlineToken) activeScopedDeadlines.add(deadlineToken);
    let finished = false;
    try {
      return await taskFn();
    } finally {
      if (!finished) {
        finished = true;
        activeTasks = Math.max(0, activeTasks - 1);
        if (deadlineToken) activeScopedDeadlines.delete(deadlineToken);
        if (activeTasks === 0) activeScopedDeadlines.clear();
      }
    }
  }

  async function runWrite(taskFn, deadlineOpt) {
    if (writing) throw makeCodedError('TASK_MODULE_BUSY', 'TASK_MODULE_BUSY');
    assertCanExecute();
    writing = true;
    try {
      return await runGuarded(taskFn, deadlineOpt);
    } finally {
      writing = false;
    }
  }

  function setExecutionDeadline(ts) {
    if (ts === null || ts === undefined) {
      externalExecutionDeadline = null;
      return;
    }
    if (typeof ts !== 'number' || !Number.isFinite(ts)) {
      throw new TypeError('executionDeadline must be a finite timestamp or null');
    }
    externalExecutionDeadline = ts;
  }

  function assertCanExecute() {
    if (!checkOwnershipGuardSync()) {
      throw makeCodedError('BRIDGE_OWNERSHIP_LOST', 'BRIDGE_OWNERSHIP_LOST');
    }
    const effectiveDeadline = getEffectiveExecutionDeadline();
    if (effectiveDeadline !== null && Date.now() > effectiveDeadline) {
      throw makeCodedError('EXECUTION_DEADLINE_EXCEEDED', 'EXECUTION_DEADLINE_EXCEEDED');
    }
  }

  async function rollbackPrimitives(undoLog, canContinueFn) {
    const report = {
      ok: true,
      attempted: 0,
      succeeded: 0,
      failed: 0,
      errors: [],
    };
    if (!Array.isArray(undoLog) || undoLog.length === 0) return report;
    for (let i = undoLog.length - 1; i >= 0; i -= 1) {
      const entry = undoLog[i];
      if (!entry || typeof entry !== 'object') continue;
      if (typeof canContinueFn === 'function') {
        let allowed = false;
        try {
          allowed = Boolean(await canContinueFn());
        } catch (_guardErr) {
          allowed = false;
        }
        if (!allowed) {
          report.failed += 1;
          report.errors.push(
            entry.op + ':' + String(entry.id != null ? entry.id : i) + ':BRIDGE_OWNERSHIP_LOST',
          );
          break;
        }
      }
      report.attempted += 1;
      try {
        let stepOk = false;
        if (entry.op === 'delete_via') {
          if (eda && eda.pcb_PrimitiveVia && typeof eda.pcb_PrimitiveVia.delete === 'function') {
            stepOk = (await eda.pcb_PrimitiveVia.delete(entry.id)) !== false;
          }
        } else if (entry.op === 'delete_line') {
          if (eda && eda.pcb_PrimitiveLine && typeof eda.pcb_PrimitiveLine.delete === 'function') {
            stepOk = (await eda.pcb_PrimitiveLine.delete(entry.id)) !== false;
          }
        } else if (entry.op === 'delete_arc') {
          if (eda && eda.pcb_PrimitiveArc && typeof eda.pcb_PrimitiveArc.delete === 'function') {
            stepOk = (await eda.pcb_PrimitiveArc.delete(entry.id)) !== false;
          }
        } else if (entry.op === 'delete_fill') {
          if (eda && eda.pcb_PrimitiveFill && typeof eda.pcb_PrimitiveFill.delete === 'function') {
            stepOk = (await eda.pcb_PrimitiveFill.delete(entry.id)) !== false;
          }
        } else if (entry.op === 'delete_region') {
          const api =
            entry.backend === 'pcb_PrimitiveRegion'
              ? eda && eda.pcb_PrimitiveRegion
              : entry.backend === 'pcb_PrimitivePour'
                ? eda && eda.pcb_PrimitivePour
                : entry.backend === 'pcb_PrimitivePolyline'
                  ? eda && eda.pcb_PrimitivePolyline
                  : null;
          if (api && typeof api.delete === 'function') {
            stepOk = (await api.delete(entry.id)) !== false;
          }
        } else if (entry.op === 'restore_line') {
          if (eda && eda.pcb_PrimitiveLine && typeof eda.pcb_PrimitiveLine.modify === 'function') {
            stepOk = (await eda.pcb_PrimitiveLine.modify(entry.id, entry.prev)) !== false;
          }
        } else if (entry.op === 'restore_via') {
          if (eda && eda.pcb_PrimitiveVia && typeof eda.pcb_PrimitiveVia.modify === 'function') {
            stepOk = (await eda.pcb_PrimitiveVia.modify(entry.id, entry.prev)) !== false;
          }
        } else if (entry.op === 'recreate_line') {
          if (eda && eda.pcb_PrimitiveLine && typeof eda.pcb_PrimitiveLine.create === 'function') {
            const created = await eda.pcb_PrimitiveLine.create(
              entry.net,
              entry.layerId,
              entry.sx,
              entry.sy,
              entry.ex,
              entry.ey,
              entry.width,
              Boolean(entry.lock),
            );
            stepOk = created !== false && created !== null;
          }
        } else if (entry.op === 'recreate_via') {
          if (eda && eda.pcb_PrimitiveVia && typeof eda.pcb_PrimitiveVia.create === 'function') {
            const created = await eda.pcb_PrimitiveVia.create(
              entry.net,
              entry.x,
              entry.y,
              entry.hole,
              entry.diameter,
              entry.viaType,
              null,
              null,
              false,
            );
            stepOk = created !== false && created !== null;
          }
        }
        if (stepOk) {
          report.succeeded += 1;
        } else {
          report.failed += 1;
          report.errors.push(entry.op + ':' + String(entry.id != null ? entry.id : i) + ':FAILED');
        }
      } catch (stepErr) {
        report.failed += 1;
        report.errors.push(
          entry.op +
            ':' +
            String(entry.id != null ? entry.id : i) +
            ':' +
            (stepErr && stepErr.message ? stepErr.message : String(stepErr)),
        );
      }
    }
    report.ok = report.failed === 0;
    return report;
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
          throw makeCodedError('BRIDGE_RESPONSE_ENVELOPE_INVALID');
        }
      }
    }
    return raw;
  }

  const ADD_PAD_VIA_KIND = 'add_pad_via';
  const VIA_PATCH_KINDS = [ADD_PAD_VIA_KIND, 'add_current_via', 'add_thermal_via', 'add_stitching_via'];
  const TRACE_WIDENING_ENABLED = false;
  const WIDEN_TRACE_KIND = 'widen_trace';
  const SHOVE_TRACE_KIND = 'shove_trace';
  const ADD_COPPER_STRAP_KIND = 'add_copper_strap';
  const MEANDER_TRACE_KIND = 'meander_trace';
  const MOVE_STITCHING_VIA_KIND = 'move_stitching_via';
  const ADD_KEEPOUT_REGION_KIND = 'add_keepout_region';
  const SPLIT_ESD_BYPASS_KIND = 'split_esd_bypass';
  const ADD_TEARDROP_POUR_KIND = 'add_teardrop_pour';
  const ROUTE_ANCHOR_SPAN_KIND = 'route_anchor_span';
  const MM_TO_MIL = 1 / 0.0254;
  const MIL_TO_MM = 0.0254;
  const DEFAULT_TRACE_MATCH_TOL_MIL = 2.0;
  const DEFAULT_VIA_MATCH_TOL_MIL = 4.0;
  const DEFAULT_ESD_BOX_MARGIN_MIL = 45.0;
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
    const layer = firstDefined(item.layer, item.layerName, item.layerId,
      Array.isArray(item.layerIds) ? item.layerIds.map(String).sort().join(',') : '');
    const net = firstDefined(item.net, item.netName);
    const x = roundDrcCoord(firstDefined(item.x, item.centerX, pos ? pos.x : undefined));
    const y = roundDrcCoord(firstDefined(item.y, item.centerY, pos ? pos.y : undefined));
    if (rule === '' && msg === '' && layer === '' && x === '' && y === '') {
      return canonicalFallbackKey(item);
    }
    return JSON.stringify([String(rule), String(msg), String(layer), String(net), x, y]);
  }

  function fingerprintMultiset(list) {
    const fpMap = new Map();
    for (let i = 0; i < list.length; i += 1) {
      const fp = buildDrcFingerprint(list[i]);
      fpMap.set(fp, (fpMap.get(fp) || 0) + 1);
    }
    return fpMap;
  }

  function completeRoutingDrc(raw) {
    if (Array.isArray(raw)) return true;
    if (!raw || typeof raw !== 'object') return false;
    if (raw.ok === false || raw.complete === false || raw.drcComplete === false ||
        raw.drcIncomplete || raw.cancelled || raw.error || raw.truncated || raw.hasMore ||
        (raw.state !== undefined && !['passed', 'failed'].includes(raw.state))) return false;
    return raw.result === undefined || completeRoutingDrc(raw.result);
  }

  function extractDrcInfo(drcResult) {
    if (drcResult === null || drcResult === undefined) {
      return { count: 0, incomplete: true, hasCount: false, fingerprints: null, items: null };
    }
    if (typeof drcResult === 'number') {
      if (!Number.isSafeInteger(drcResult) || drcResult < 0) {
        return { count: 0, incomplete: true, hasCount: false, fingerprints: null, items: null };
      }
      return { count: drcResult, incomplete: false, hasCount: true, fingerprints: null, items: null };
    }
    if (Array.isArray(drcResult)) {
      return {
        count: drcResult.length,
        incomplete: false,
        hasCount: true,
        fingerprints: fingerprintMultiset(drcResult),
        items: drcResult,
      };
    }
    if (typeof drcResult === 'object') {
      let incomplete = Boolean(
        drcResult.ok === false ||
        drcResult.complete === false ||
        drcResult.drcComplete === false ||
        drcResult.incomplete ||
        drcResult.drcIncomplete ||
        drcResult.cancelled ||
        drcResult.error ||
        drcResult.truncated ||
        drcResult.hasMore ||
        Number(drcResult.failedItems || 0) > 0 ||
        (drcResult.state != null && !['passed', 'failed'].includes(drcResult.state)),
      );
      const list = Array.isArray(drcResult.violations)
        ? drcResult.violations
        : Array.isArray(drcResult.errors)
          ? drcResult.errors
          : Array.isArray(drcResult.items)
            ? drcResult.items
            : Array.isArray(drcResult.list)
              ? drcResult.list
              : null;
      const countKeys = ['totalCount', 'errorCount', 'count', 'total'];
      let explicitCount = null;
      for (let i = 0; i < countKeys.length; i += 1) {
        const rawVal = drcResult[countKeys[i]];
        if (rawVal !== undefined && rawVal !== null) {
          if (typeof rawVal !== 'number' || !Number.isSafeInteger(rawVal) || rawVal < 0) {
            incomplete = true;
          } else if (explicitCount === null) {
            explicitCount = rawVal;
          } else if (rawVal !== explicitCount) {
            incomplete = true;
            if (rawVal > explicitCount) explicitCount = rawVal;
          }
        }
      }
      if (list) {
        if (
          (drcResult.state === 'failed' && list.length === 0) ||
          (explicitCount !== null && explicitCount !== list.length)
        ) {
          incomplete = true;
        }
        return {
          count: list.length,
          incomplete,
          hasCount: true,
          fingerprints: fingerprintMultiset(list),
          items: list,
        };
      }
      // Some hosts put summary counts on the envelope and details under result.
      if (drcResult.result !== undefined) {
        const inner = extractDrcInfo(drcResult.result);
        return {
          ...inner,
          incomplete: incomplete || inner.incomplete ||
            (drcResult.state === 'failed' && inner.count === 0) ||
            (explicitCount !== null && explicitCount !== inner.count),
        };
      }
      if (explicitCount !== null) {
        if (drcResult.state === 'failed' && explicitCount === 0) {
          incomplete = true;
        }
        return {
          count: explicitCount,
          incomplete,
          hasCount: true,
          fingerprints: null,
          items: null,
        };
      }
    }
    return { count: 0, incomplete: true, hasCount: false, fingerprints: null, items: null };
  }

  const NON_WAIVABLE_ESD_DRC_RE =
    /(safe\s*spacing|clearance|short|bridge|bridging|overlap|collision|differential|diff[_\s-]*pair|skew|equal[_\s-]*length|width|annular|drill|hole|keepout|keep[_\s-]*out|silk|solder|courtyard|outline|edge|间距|安全间距|净距|短路|重叠|差分|等长|线宽|孔径|禁布|丝印|阻焊|板框)/i;
  const WAIVABLE_ESD_UNROUTED_DRC_RE =
    /(unrouted|ratline|ratsnest|connection|connectivity|incomplete\s*net|broken\s*net|open\s*net|unconnected|floating\s*net|netlist|未连接|飞线|连接错误|网络未连通|未布通|断路|开路)/i;

  function parseEsdPinPairBoxesMil(req, patches) {
    const boxes = [];
    function pushBox(x0, y0, x1, y1, margin, net, refdes) {
      if (![x0, y0, x1, y1].every(isFiniteNum)) return;
      const padM = isFiniteNum(margin) && margin >= 0 ? margin : DEFAULT_ESD_BOX_MARGIN_MIL;
      boxes.push({
        minX: Math.min(x0, x1) - padM,
        maxX: Math.max(x0, x1) + padM,
        minY: Math.min(y0, y1) - padM,
        maxY: Math.max(y0, y1) + padM,
        net: typeof net === 'string' ? net.trim() : '',
        refdes: typeof refdes === 'string' ? refdes.trim() : '',
      });
    }
    function consumeList(list, scale) {
      if (!Array.isArray(list)) return;
      for (let i = 0; i < list.length; i += 1) {
        const entry = list[i];
        if (!entry) continue;
        if (Array.isArray(entry) && entry.length >= 4) {
          pushBox(
            toFiniteNum(entry[0]) * scale,
            toFiniteNum(entry[1]) * scale,
            toFiniteNum(entry[2]) * scale,
            toFiniteNum(entry[3]) * scale,
            DEFAULT_ESD_BOX_MARGIN_MIL,
            '',
            '',
          );
          continue;
        }
        if (typeof entry !== 'object') continue;
        const net = firstDefined(entry.net, entry.netName);
        const refdes = firstDefined(entry.refdes, entry.designator, entry.ref);
        const marginRaw =
          entry.margin_mil !== undefined
            ? toFiniteNum(entry.margin_mil)
            : entry.margin_mm !== undefined
              ? toFiniteNum(entry.margin_mm) * MM_TO_MIL
              : NaN;
        const rawBbox = Array.isArray(entry.bbox_mil)
          ? { arr: entry.bbox_mil, k: 1 }
          : Array.isArray(entry.bbox_mm)
            ? { arr: entry.bbox_mm, k: MM_TO_MIL }
            : Array.isArray(entry.bbox)
              ? { arr: entry.bbox, k: scale }
              : null;
        if (rawBbox && rawBbox.arr.length >= 4) {
          pushBox(
            toFiniteNum(rawBbox.arr[0]) * rawBbox.k,
            toFiniteNum(rawBbox.arr[1]) * rawBbox.k,
            toFiniteNum(rawBbox.arr[2]) * rawBbox.k,
            toFiniteNum(rawBbox.arr[3]) * rawBbox.k,
            marginRaw,
            net,
            refdes,
          );
          continue;
        }
        const pa =
          (entry.pad_a_mil && readPoint(entry.pad_a_mil)) ||
          (entry.pad_a_mm && (function (p) { return p ? { x: p.x * MM_TO_MIL, y: p.y * MM_TO_MIL } : null; })(readPoint(entry.pad_a_mm))) ||
          (entry.pad_a && (function (p) { return p ? { x: p.x * scale, y: p.y * scale } : null; })(readPoint(entry.pad_a)));
        const pb =
          (entry.pad_b_mil && readPoint(entry.pad_b_mil)) ||
          (entry.pad_b_mm && (function (p) { return p ? { x: p.x * MM_TO_MIL, y: p.y * MM_TO_MIL } : null; })(readPoint(entry.pad_b_mm))) ||
          (entry.pad_b && (function (p) { return p ? { x: p.x * scale, y: p.y * scale } : null; })(readPoint(entry.pad_b)));
        if (pa && pb) {
          pushBox(pa.x, pa.y, pb.x, pb.y, marginRaw, net, refdes);
          continue;
        }
        if ([entry.x0, entry.y0, entry.x1, entry.y1].map(toFiniteNum).every(isFiniteNum)) {
          pushBox(
            toFiniteNum(entry.x0) * scale,
            toFiniteNum(entry.y0) * scale,
            toFiniteNum(entry.x1) * scale,
            toFiniteNum(entry.y1) * scale,
            marginRaw,
            net,
            refdes,
          );
        }
      }
    }
    if (req && typeof req === 'object') {
      consumeList(req.esd_pin_pairs_mil || req.esdPinPairsMil, 1);
      consumeList(req.esd_pin_pairs_mm || req.esdPinPairsMm, MM_TO_MIL);
    }
    if (Array.isArray(patches)) {
      for (let i = 0; i < patches.length; i += 1) {
        const p = patches[i];
        if (!p || normalizePatchKind(p) !== SPLIT_ESD_BYPASS_KIND) continue;
        const params = p.params && typeof p.params === 'object' ? p.params : {};
        const segs = parseEsdSegmentsMil(p);
        if (segs && segs.length > 0) {
          let minX = Infinity;
          let minY = Infinity;
          let maxX = -Infinity;
          let maxY = -Infinity;
          for (let j = 0; j < segs.length; j += 1) {
            minX = Math.min(minX, segs[j].sx, segs[j].ex);
            maxX = Math.max(maxX, segs[j].sx, segs[j].ex);
            minY = Math.min(minY, segs[j].sy, segs[j].ey);
            maxY = Math.max(maxY, segs[j].sy, segs[j].ey);
          }
          pushBox(
            minX,
            minY,
            maxX,
            maxY,
            DEFAULT_ESD_BOX_MARGIN_MIL,
            firstDefined(p.net, params.net),
            firstDefined(p.refdes, params.refdes),
          );
        }
      }
    }
    return boxes;
  }

  function pointInBoxMil(pt, box) {
    return (
      Boolean(pt) &&
      pt.x >= box.minX &&
      pt.x <= box.maxX &&
      pt.y >= box.minY &&
      pt.y <= box.maxY
    );
  }

  function isWaivableEsdUnroutedItem(item, esdBoxes) {
    if (!item || typeof item !== 'object' || !Array.isArray(esdBoxes) || esdBoxes.length === 0) {
      return false;
    }
    const textParts = [
      item.rule,
      item.ruleName,
      item.errorType,
      item.errorCode,
      item.code,
      item.type,
      item.category,
      item.message,
      item.description,
      item.detail,
      item.desc,
      item.title,
      item.name,
      item.explanation,
    ];
    const fullText = textParts.filter((v) => v !== undefined && v !== null && v !== '').join(' ');
    if (!fullText) return false;
    if (NON_WAIVABLE_ESD_DRC_RE.test(fullText)) return false;
    if (!WAIVABLE_ESD_UNROUTED_DRC_RE.test(fullText)) return false;

    const pos = item.position && typeof item.position === 'object' ? item.position : null;
    const pt =
      readPoint(pos) ||
      readPoint({
        x: firstDefined(item.x, item.centerX, item.x_mil),
        y: firstDefined(item.y, item.centerY, item.y_mil),
      });
    const pt1 =
      readPoint(item.start || item.p1) ||
      readPoint({ x: item.x1 ?? item.startX, y: item.y1 ?? item.startY });
    const pt2 =
      readPoint(item.end || item.p2) ||
      readPoint({ x: item.x2 ?? item.endX, y: item.y2 ?? item.endY });
    if (!pt && !(pt1 && pt2)) return false;

    const itemNet = String(firstDefined(item.net, item.netName)).trim();
    for (let i = 0; i < esdBoxes.length; i += 1) {
      const box = esdBoxes[i];
      if (box.net && itemNet && box.net !== itemNet) continue;
      if (pt && pointInBoxMil(pt, box)) return true;
      if (pt1 && pt2 && pointInBoxMil(pt1, box) && pointInBoxMil(pt2, box)) return true;
    }
    return false;
  }

  // Multiset diff: an error is "new" when its fingerprint occurs more often after
  // patching than before. Fixing one error while introducing a different one
  // therefore yields newErrors === 1 even though the total count is unchanged.
  function diffDrcInfo(beforeInfo, afterInfo, options) {
    const waiveEsd = Boolean(options && options.waiveEsdUnrouted);
    const esdBoxes = options && Array.isArray(options.esdBoxes) ? options.esdBoxes : [];
    if (beforeInfo && afterInfo && beforeInfo.fingerprints && afterInfo.fingerprints) {
      let resolved = 0;
      beforeInfo.fingerprints.forEach((beforeCnt, fp) => {
        const afterCnt = afterInfo.fingerprints.get(fp) || 0;
        if (beforeCnt > afterCnt) resolved += beforeCnt - afterCnt;
      });
      if (waiveEsd && esdBoxes.length > 0 && Array.isArray(afterInfo.items)) {
        const remainingBefore = new Map(beforeInfo.fingerprints);
        let added = 0;
        let waivedEsdErrors = 0;
        const samples = [];
        const waivedEsdSamples = [];
        for (let i = 0; i < afterInfo.items.length; i += 1) {
          const item = afterInfo.items[i];
          const fp = buildDrcFingerprint(item);
          const rem = remainingBefore.get(fp) || 0;
          if (rem > 0) {
            remainingBefore.set(fp, rem - 1);
            continue;
          }
          if (isWaivableEsdUnroutedItem(item, esdBoxes)) {
            waivedEsdErrors += 1;
            if (waivedEsdSamples.length < MAX_NEW_ERROR_SAMPLES) waivedEsdSamples.push(fp);
          } else {
            added += 1;
            if (samples.length < MAX_NEW_ERROR_SAMPLES) samples.push(fp);
          }
        }
        return {
          mode: 'fingerprint',
          newErrors: added,
          resolvedErrors: resolved,
          samples,
          waivedEsdErrors,
          waivedEsdSamples,
        };
      }
      let added = 0;
      const samples = [];
      afterInfo.fingerprints.forEach((afterCnt, fp) => {
        const beforeCnt = beforeInfo.fingerprints.get(fp) || 0;
        if (afterCnt > beforeCnt) {
          added += afterCnt - beforeCnt;
          if (samples.length < MAX_NEW_ERROR_SAMPLES) samples.push(fp);
        }
      });
      return {
        mode: 'fingerprint',
        newErrors: added,
        resolvedErrors: resolved,
        samples,
        waivedEsdErrors: 0,
        waivedEsdSamples: [],
      };
    }
    const b = beforeInfo ? Number(beforeInfo.count) || 0 : 0;
    const a = afterInfo ? Number(afterInfo.count) || 0 : 0;
    return {
      mode: 'count',
      newErrors: Math.max(0, a - b),
      resolvedErrors: Math.max(0, b - a),
      samples: [],
      waivedEsdErrors: 0,
      waivedEsdSamples: [],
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

  async function syncDiffRules(diffPairs, equalGroups) {
    return runWrite(() => syncBoundRules(diffPairs, equalGroups));
  }

  async function syncBoundRules(diffPairs, equalGroups) {
    await assertWriteAllowed();
    const out = {
      ok: true,
      diffPairsCreated: [],
      diffPairsExisting: [],
      equalGroupsCreated: [],
      equalGroupsExisting: [],
      equalGroupNetsAdded: [],
      errors: [],
    };
    if (typeof eda === 'undefined' || !eda || !eda.pcb_Drc) {
      out.ok = false;
      out.errors.push('EDA_DRC_API_UNAVAILABLE');
      return out;
    }

    const pairsList = Array.isArray(diffPairs) ? diffPairs : [];
    if (pairsList.length > 0) {
      const existingNames = new Set();
      const existingNetKeys = new Set();
      try {
        if (typeof eda.pcb_Drc.getAllDifferentialPairs === 'function') {
          const existing = await eda.pcb_Drc.getAllDifferentialPairs();
          assertCanExecute();
          if (Array.isArray(existing)) {
            for (let i = 0; i < existing.length; i += 1) {
              const item = existing[i];
              if (typeof item === 'string' && item) {
                existingNames.add(item);
              } else if (item && typeof item === 'object') {
                const nm = firstDefined(item.name, item.pairName, item.id);
                if (nm) existingNames.add(String(nm));
                const pn = firstDefined(item.positiveNet, item.positive_net, item.positive, item.posNet, item.p);
                const nn = firstDefined(item.negativeNet, item.negative_net, item.negative, item.negNet, item.n);
                if (pn && nn) {
                  existingNetKeys.add([String(pn), String(nn)].sort().join('\0'));
                }
              }
            }
          }
        }
      } catch (err) {
        if (isGuardFailureError(err)) throw err;
        out.errors.push('getAllDifferentialPairs: ' + (err && err.message ? err.message : String(err)));
      }

      for (let i = 0; i < pairsList.length; i += 1) {
        const pair = pairsList[i];
        if (!pair || typeof pair !== 'object') continue;
        const pos = String(firstDefined(pair.positive_net, pair.positiveNet, pair.positive, pair.pos_net, pair.p)).trim();
        const neg = String(firstDefined(pair.negative_net, pair.negativeNet, pair.negative, pair.neg_net, pair.n)).trim();
        const name = String(firstDefined(pair.name, pair.pair, pos && neg ? pos + '_' + neg : '')).trim();
        if (!name || !pos || !neg) continue;
        const netKey = [pos, neg].sort().join('\0');
        if (existingNames.has(name) || existingNetKeys.has(netKey)) {
          out.diffPairsExisting.push(name);
          continue;
        }
        if (typeof eda.pcb_Drc.createDifferentialPair !== 'function') {
          out.errors.push('createDifferentialPair unavailable');
          continue;
        }
        await assertWriteAllowed();
        try {
          if (await eda.pcb_Drc.createDifferentialPair(name, pos, neg) === false) throw new Error('RULE_WRITE_REJECTED');
          assertCanExecute();
          existingNames.add(name);
          existingNetKeys.add(netKey);
          out.diffPairsCreated.push(name);
        } catch (err) {
          if (isGuardFailureError(err)) throw err;
          out.errors.push('createDifferentialPair(' + name + '): ' + (err && err.message ? err.message : String(err)));
        }
      }
    }

    const groupsList = Array.isArray(equalGroups) ? equalGroups : [];
    if (groupsList.length > 0) {
      const existingGroups = new Map();
      try {
        if (typeof eda.pcb_Drc.getAllEqualLengthNetGroups === 'function') {
          const existing = await eda.pcb_Drc.getAllEqualLengthNetGroups();
          assertCanExecute();
          if (Array.isArray(existing)) {
            for (let i = 0; i < existing.length; i += 1) {
              const item = existing[i];
              if (typeof item === 'string' && item) {
                existingGroups.set(item, new Set());
              } else if (item && typeof item === 'object') {
                const nm = firstDefined(item.name, item.groupName, item.id);
                if (nm) {
                  const nets = Array.isArray(item.nets)
                    ? item.nets
                    : Array.isArray(item.netNames)
                      ? item.netNames
                      : [];
                  existingGroups.set(String(nm), new Set(nets.map((n) => String(n))));
                }
              }
            }
          }
        }
      } catch (err) {
        if (isGuardFailureError(err)) throw err;
        out.errors.push('getAllEqualLengthNetGroups: ' + (err && err.message ? err.message : String(err)));
      }

      for (let i = 0; i < groupsList.length; i += 1) {
        const grp = groupsList[i];
        if (!grp || typeof grp !== 'object') continue;
        const name = String(firstDefined(grp.name, grp.groupName)).trim();
        const nets = Array.isArray(grp.nets)
          ? grp.nets.map((n) => String(n).trim()).filter(Boolean)
          : [];
        if (!name) continue;
        let memberSet = existingGroups.get(name);
        if (memberSet) {
          out.equalGroupsExisting.push(name);
        } else {
          if (typeof eda.pcb_Drc.createEqualLengthNetGroup !== 'function') {
            out.errors.push('createEqualLengthNetGroup unavailable');
            continue;
          }
          await assertWriteAllowed();
          try {
            if (await eda.pcb_Drc.createEqualLengthNetGroup(name) === false) throw new Error('RULE_WRITE_REJECTED');
            assertCanExecute();
            memberSet = new Set();
            existingGroups.set(name, memberSet);
            out.equalGroupsCreated.push(name);
          } catch (err) {
            if (isGuardFailureError(err)) throw err;
            out.errors.push('createEqualLengthNetGroup(' + name + '): ' + (err && err.message ? err.message : String(err)));
            continue;
          }
        }
        if (typeof eda.pcb_Drc.addNetToEqualLengthNetGroup === 'function') {
          for (let j = 0; j < nets.length; j += 1) {
            const netName = nets[j];
            if (memberSet.has(netName)) continue;
            await assertWriteAllowed();
            try {
              if (await eda.pcb_Drc.addNetToEqualLengthNetGroup(name, netName) === false) throw new Error('RULE_WRITE_REJECTED');
              assertCanExecute();
              memberSet.add(netName);
              out.equalGroupNetsAdded.push({ group: name, net: netName });
            } catch (err) {
              if (isGuardFailureError(err)) throw err;
              out.errors.push(
                'addNetToEqualLengthNetGroup(' + name + ',' + netName + '): ' +
                  (err && err.message ? err.message : String(err)),
              );
            }
          }
        }
      }
    }

    if (out.errors.length > 0) out.ok = false;
    return out;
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
  const BASE64_CHUNK_BYTES = 12288;

  function uint8ToBase64Safe(bytes) {
    const u8 = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
    if (typeof Buffer !== 'undefined' && Buffer && typeof Buffer.from === 'function') {
      return Buffer.from(u8.buffer, u8.byteOffset, u8.byteLength).toString('base64');
    }
    if (typeof btoa === 'function') {
      if (u8.length === 0) return '';
      const parts = [];
      for (let i = 0; i < u8.length; i += BASE64_CHUNK_BYTES) {
        const slice = u8.subarray(i, Math.min(i + BASE64_CHUNK_BYTES, u8.length));
        parts.push(btoa(String.fromCharCode.apply(null, slice)));
      }
      return parts.join('');
    }
    throw new Error('BASE64_ENCODER_UNAVAILABLE');
  }

  async function readExportedBytesSafe(fileLike) {
    if (!fileLike) return null;
    const raw = typeof fileLike.arrayBuffer === 'function' ? await fileLike.arrayBuffer() : fileLike;
    if (raw instanceof Uint8Array) return raw;
    if (ArrayBuffer.isView(raw)) return new Uint8Array(raw.buffer, raw.byteOffset, raw.byteLength);
    if (typeof raw === 'string') {
      if (typeof TextEncoder === 'function') return new TextEncoder().encode(raw);
      const arr = new Uint8Array(raw.length);
      for (let i = 0; i < raw.length; i += 1) arr[i] = raw.charCodeAt(i) & 0xff;
      return arr;
    }
    try {
      const desc = Object.getOwnPropertyDescriptor(ArrayBuffer.prototype, 'byteLength');
      if (desc && typeof desc.get === 'function') {
        const length = desc.get.call(raw);
        return new Uint8Array(raw, 0, length);
      }
    } catch (_e) {
      // Fall through
    }
    if (typeof fileLike.text === 'function') {
      const txt = await fileLike.text();
      if (typeof txt === 'string') {
        return typeof TextEncoder === 'function' ? new TextEncoder().encode(txt) : null;
      }
    }
    return null;
  }

  function asciiToBytes(str) {
    const out = new Uint8Array(str.length);
    for (let i = 0; i < str.length; i += 1) {
      out[i] = str.charCodeAt(i) & 0xff;
    }
    return out;
  }

  const SCHEMATIC_PAYLOAD_MARKERS = [
    '.esch2',
    '.esch',
    'SHEET/',
    'SCH_PAGE',
    '"docType":"SCHEMATIC"',
    '"SCHEMATIC"',
  ].map(asciiToBytes);

  function buildSkipTable(needle) {
    const table = new Uint8Array(256);
    const len = needle.length;
    table.fill(len);
    for (let i = 0; i < len - 1; i += 1) {
      table[needle[i]] = len - 1 - i;
    }
    return table;
  }

  const SCHEMATIC_MARKER_SKIP_TABLES = SCHEMATIC_PAYLOAD_MARKERS.map(buildSkipTable);

  function bytesContainSequence(haystack, maxScan, needle, skipTable) {
    const nLen = needle.length;
    if (nLen === 0) return true;
    if (nLen > maxScan) return false;
    const last = nLen - 1;
    const lastByte = needle[last];
    const limit = maxScan - nLen;
    let i = 0;
    while (i <= limit) {
      const c = haystack[i + last];
      if (c === lastByte) {
        let j = last - 1;
        while (j >= 0 && haystack[i + j] === needle[j]) j -= 1;
        if (j < 0) return true;
      }
      i += skipTable[c];
    }
    return false;
  }

  function bytesContainSchematicPayload(bytes) {
    if (!bytes || !(bytes.length > 0)) return false;
    // ZIP local/central directory headers in .epro2 keep entry filenames (.esch2, .esch, SHEET/)
    // in uncompressed ASCII, while raw JSON/NDJSON exports contain SCH_PAGE / "SCHEMATIC".
    const u8 = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
    const maxScan = Math.min(u8.length, 4 * 1024 * 1024);
    if (typeof Buffer !== 'undefined' && Buffer && typeof Buffer.from === 'function') {
      const buf = Buffer.from(u8.buffer, u8.byteOffset, maxScan);
      for (let m = 0; m < SCHEMATIC_PAYLOAD_MARKERS.length; m += 1) {
        if (buf.indexOf(SCHEMATIC_PAYLOAD_MARKERS[m]) !== -1) return true;
      }
      return false;
    }
    for (let m = 0; m < SCHEMATIC_PAYLOAD_MARKERS.length; m += 1) {
      if (bytesContainSequence(u8, maxScan, SCHEMATIC_PAYLOAD_MARKERS[m], SCHEMATIC_MARKER_SKIP_TABLES[m])) {
        return true;
      }
    }
    return false;
  }

  function isMeaningfulNetlistPayload(parsed) {
    if (!parsed) return false;
    if (typeof parsed === 'string') {
      const trimmed = parsed.trim();
      if (!trimmed) return false;
      if (/^PROTEL\s+NETLIST\s+2\.0\s*$/i.test(trimmed)) return false;
      return trimmed.indexOf('(') >= 0 || trimmed.indexOf('[') >= 0 || trimmed.indexOf('{') >= 0;
    }
    if (typeof parsed !== 'object') return false;
    if (Array.isArray(parsed)) return parsed.length > 0;

    if (typeof parsed.archive_base64 === 'string' && parsed.archive_base64.trim()) return true;
    if (Array.isArray(parsed.sheets_source) && parsed.sheets_source.length > 0) return true;
    if (typeof parsed.netlist_text === 'string') {
      return isMeaningfulNetlistPayload(parsed.netlist_text);
    }

    const keys = Object.keys(parsed);
    if (keys.length === 0) return false;

    const hasPrimPins = Object.prototype.hasOwnProperty.call(parsed, 'primitive_pins');
    const hasComponents = Object.prototype.hasOwnProperty.call(parsed, 'components');
    const hasNets = Object.prototype.hasOwnProperty.call(parsed, 'nets');

    if (hasPrimPins || hasComponents || hasNets) {
      if (Array.isArray(parsed.primitive_pins) && parsed.primitive_pins.length > 0) return true;
      if (Array.isArray(parsed.components) && parsed.components.length > 0) return true;
      if (parsed.components && typeof parsed.components === 'object' && !Array.isArray(parsed.components)) {
        if (Object.keys(parsed.components).length > 0) return true;
      }
      if (Array.isArray(parsed.nets) && parsed.nets.length > 0) return true;
      if (parsed.nets && typeof parsed.nets === 'object' && !Array.isArray(parsed.nets)) {
        if (Object.keys(parsed.nets).length > 0) return true;
      }
      const knownEmptyKeys = {
        primitive_pins: true,
        components: true,
        nets: true,
        version: true,
        format: true,
        meta: true,
        sheet_names: true,
      };
      const extraNonEmpty = keys.some((k) => !knownEmptyKeys[k] && parsed[k] != null && parsed[k] !== '');
      return extraNonEmpty;
    }

    return true;
  }

  async function parseNetlistCandidate(raw, sheetNames) {
    if (!raw) return null;
    let text = null;
    if (typeof raw === 'string') {
      text = raw;
    } else if (typeof raw.text === 'function') {
      text = await raw.text();
    } else if (typeof raw.arrayBuffer === 'function' || raw instanceof Uint8Array || ArrayBuffer.isView(raw)) {
      const bytes = await readExportedBytesSafe(raw);
      if (bytes && bytes.length > 0 && typeof TextDecoder === 'function') {
        text = new TextDecoder('utf-8').decode(bytes);
      }
    } else if (typeof raw === 'object') {
      return isMeaningfulNetlistPayload(raw) ? raw : null;
    }

    if (typeof text !== 'string') return null;
    const trimmed = text.replace(/^\uFEFF/, '').trim();
    if (!trimmed) return null;
    if (trimmed[0] === '{' || trimmed[0] === '[') {
      try {
        const obj = JSON.parse(trimmed);
        return isMeaningfulNetlistPayload(obj) ? obj : null;
      } catch (_eJson) {
        // Might be Protel2 netlist starting with `[` component block!
      }
    }
    if (isMeaningfulNetlistPayload(trimmed)) {
      return {
        netlist_text: trimmed,
        format: 'Protel2',
        sheet_names: Array.isArray(sheetNames) ? sheetNames : [],
      };
    }
    return null;
  }

  function raceWithTimeout(promise, timeoutMs) {
    const inner = Promise.resolve(promise);
    if (typeof setTimeout !== 'function') return inner;
    const ms = toFiniteNum(timeoutMs);
    if (!isFiniteNum(ms) || ms <= 0) {
      inner.catch(() => {});
      return Promise.resolve({ __timedOut: true });
    }
    return new Promise((resolve, reject) => {
      let settled = false;
      let timer = null;
      function clearTimerSafe() {
        if (timer !== null) {
          const handle = timer;
          timer = null;
          if (typeof clearTimeout === 'function') {
            try {
              clearTimeout(handle);
            } catch (_eClear) {
              // Ignore host clearTimeout errors
            }
          }
        }
      }
      function finishResolve(val) {
        if (settled) return;
        settled = true;
        clearTimerSafe();
        resolve(val);
      }
      function finishReject(err) {
        if (settled) return;
        settled = true;
        clearTimerSafe();
        reject(err);
      }
      try {
        timer = setTimeout(() => {
          finishResolve({ __timedOut: true });
        }, ms);
        if (timer && typeof timer.unref === 'function') {
          timer.unref();
        }
      } catch (_eTimer) {
        clearTimerSafe();
      }
      inner.then(finishResolve, finishReject);
    });
  }

  async function probeSchematicProjectTree() {
    const info = {
      projectUuid: '',
      projectName: '',
      activeDocUuid: '',
      activeTabId: '',
      activeDocName: '',
      activeDocType: '',
      activeIsPcb: false,
      activeIsSchematic: false,
      schematicCount: 0,
      pages: [],
    };

    try {
      if (eda.dmt_Project && typeof eda.dmt_Project.getCurrentProjectInfo === 'function') {
        const pInfo = await eda.dmt_Project.getCurrentProjectInfo();
        if (pInfo && typeof pInfo === 'object') {
          info.projectUuid = String(pInfo.uuid || pInfo.projectUuid || '').trim();
          info.projectName = String(pInfo.friendlyName || pInfo.name || pInfo.title || '').trim();
        }
      }
    } catch (_eProj) {
      // Optional host metadata
    }

    try {
      if (eda.dmt_SelectControl && typeof eda.dmt_SelectControl.getCurrentDocumentInfo === 'function') {
        const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
        if (doc && typeof doc === 'object') {
          info.activeDocUuid = String(doc.uuid || doc.pageUuid || doc.documentUuid || '').trim();
          info.activeTabId = String(doc.tabId || doc.id || '').trim();
          info.activeDocName = String(doc.name || doc.title || doc.friendlyName || '').trim();
          if (!info.projectUuid && doc.parentProjectUuid) {
            info.projectUuid = String(doc.parentProjectUuid).trim();
          }
          const dtRaw = doc.documentType !== undefined ? doc.documentType : doc.docType;
          info.activeDocType = dtRaw !== undefined && dtRaw !== null ? String(dtRaw) : '';
          const dtLow = info.activeDocType.toLowerCase();
          if (dtRaw === 3 || dtLow.indexOf('pcb') >= 0) {
            info.activeIsPcb = true;
          } else if (dtRaw === 1 || dtRaw === 2 || dtLow.indexOf('sch') >= 0 || dtLow.indexOf('page') >= 0) {
            info.activeIsSchematic = true;
          }
        }
      }
    } catch (_eDoc) {
      // Optional host metadata
    }

    if (!info.activeDocUuid && !info.activeIsSchematic) {
      try {
        if (eda.dmt_Pcb && typeof eda.dmt_Pcb.getCurrentPcbInfo === 'function') {
          const pcb = await eda.dmt_Pcb.getCurrentPcbInfo();
          if (pcb && typeof pcb === 'object' && pcb.uuid) {
            info.activeDocUuid = String(pcb.uuid).trim();
            info.activeIsPcb = true;
            if (!info.activeDocType) info.activeDocType = 'PCB';
            if (!info.projectUuid && pcb.parentProjectUuid) {
              info.projectUuid = String(pcb.parentProjectUuid).trim();
            }
          }
        }
      } catch (_ePcb) {
        // Optional host metadata
      }
    }

    const seenPageUuids = new Set();
    const pushPage = (rawPage, fallbackIdx) => {
      if (!rawPage) return;
      if (typeof rawPage === 'string') {
        const u = rawPage.trim();
        if (u && !seenPageUuids.has(u)) {
          seenPageUuids.add(u);
          info.pages.push({ uuid: u, name: 'Sheet' + fallbackIdx, parentUuid: '' });
        }
        return;
      }
      if (typeof rawPage !== 'object') return;
      const uuid = String(rawPage.uuid || rawPage.pageUuid || rawPage.id || '').trim();
      const name = String(
        rawPage.name || rawPage.title || rawPage.friendlyName || rawPage.pageName || ('Sheet' + fallbackIdx),
      ).trim();
      const parentUuid = String(rawPage.parentSchematicUuid || rawPage.schematicUuid || rawPage.parentUuid || '').trim();
      if (uuid && !seenPageUuids.has(uuid)) {
        seenPageUuids.add(uuid);
        info.pages.push({ uuid, name: name || uuid, parentUuid });
      }
    };

    if (eda.dmt_Schematic && typeof eda.dmt_Schematic === 'object') {
      try {
        if (typeof eda.dmt_Schematic.getAllSchematicsInfo === 'function') {
          const schs = await eda.dmt_Schematic.getAllSchematicsInfo();
          if (Array.isArray(schs)) {
            info.schematicCount = schs.length;
            for (let i = 0; i < schs.length; i += 1) {
              const s = schs[i];
              if (s && Array.isArray(s.pages)) {
                for (let j = 0; j < s.pages.length; j += 1) {
                  pushPage(s.pages[j], info.pages.length + 1);
                }
              } else if (s && Array.isArray(s.schematicPages)) {
                for (let j = 0; j < s.schematicPages.length; j += 1) {
                  pushPage(s.schematicPages[j], info.pages.length + 1);
                }
              }
            }
          }
        }
      } catch (_eSchs) {
        // Optional in some EasyEDA versions
      }

      try {
        if (typeof eda.dmt_Schematic.getAllSchematicPagesInfo === 'function') {
          const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
          if (Array.isArray(pages)) {
            for (let i = 0; i < pages.length; i += 1) {
              pushPage(pages[i], info.pages.length + 1);
            }
          }
        }
      } catch (_ePages) {
        // Optional
      }

      if (info.pages.length === 0) {
        try {
          if (typeof eda.dmt_Schematic.getCurrentSchematicAllSchematicPagesInfo === 'function') {
            const curPages = await eda.dmt_Schematic.getCurrentSchematicAllSchematicPagesInfo();
            if (Array.isArray(curPages)) {
              for (let i = 0; i < curPages.length; i += 1) {
                pushPage(curPages[i], info.pages.length + 1);
              }
            }
          }
        } catch (_eCurPages) {
          // Optional
        }
      }
    }

    if (info.schematicCount === 0 && info.pages.length > 0) {
      info.schematicCount = 1;
    }
    if (info.activeDocUuid && info.pages.some((p) => p.uuid === info.activeDocUuid)) {
      info.activeIsSchematic = true;
      info.activeIsPcb = false;
    }
    return info;
  }

  async function harvestCanvasPinsFromActiveContext(allPages, pageNameHint) {
    if (
      !eda.sch_PrimitiveComponent ||
      typeof eda.sch_PrimitiveComponent.getAll !== 'function' ||
      typeof eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId !== 'function'
    ) {
      return [];
    }

    let comps = await eda.sch_PrimitiveComponent.getAll(undefined, Boolean(allPages));
    assertCanExecute();
    if ((!Array.isArray(comps) || comps.length === 0) && allPages) {
      comps = await eda.sch_PrimitiveComponent.getAll();
      assertCanExecute();
    }
    if (!Array.isArray(comps) || comps.length === 0) return [];

    // Optional wire endpoint coordinate -> net lookup for pins whose getState_Net is empty
    const wireEndpointNets = new Map();
    try {
      if (eda.sch_PrimitiveWire && typeof eda.sch_PrimitiveWire.getAll === 'function') {
        const wires = await eda.sch_PrimitiveWire.getAll();
        if (Array.isArray(wires)) {
          const addPtNet = (xVal, yVal, netVal) => {
            const xn = toFiniteNum(xVal);
            const yn = toFiniteNum(yVal);
            if (!isFiniteNum(xn) || !isFiniteNum(yn) || !netVal) return;
            wireEndpointNets.set(Math.round(xn * 10) + ',' + Math.round(yn * 10), netVal);
          };
          for (let w = 0; w < wires.length; w += 1) {
            const wire = wires[w];
            if (!wire) continue;
            const wNet = String(firstDefined(callState(wire, 'getState_Net', ['net', 'netName']), '')).trim();
            if (!wNet) continue;
            const line = callState(wire, 'getState_Line', ['line', 'points', 'dots']);
            if (Array.isArray(line)) {
              for (let k = 0; k < line.length; k += 1) {
                const seg = line[k];
                if (Array.isArray(seg)) {
                  if (seg.length >= 4 && typeof seg[0] === 'number') {
                    addPtNet(seg[0], seg[1], wNet);
                    addPtNet(seg[seg.length - 2], seg[seg.length - 1], wNet);
                  } else if (seg.length >= 2 && typeof seg[0] === 'number') {
                    addPtNet(seg[0], seg[1], wNet);
                  }
                } else if (seg && typeof seg === 'object') {
                  addPtNet(seg.x, seg.y, wNet);
                }
              }
            }
          }
        }
      }
    } catch (_eWire) {
      // Best-effort wire coordinate fallback
    }

    const primitivePins = [];
    for (let i = 0; i < comps.length; i += 4) {
      const batches = await Promise.all(comps.slice(i, i + 4).map(async comp => {
        assertCanExecute();
        const records = [];
        const primId = callState(comp, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
        if (primId === undefined || primId === null || primId === '') return records;
        const designator = String(
          firstDefined(callState(comp, 'getState_Designator', ['designator', 'name']), ''),
        ).trim();
        if (!designator || designator.slice(-1) === '?') return records;
        const compType = String(
          firstDefined(callState(comp, 'getState_ComponentType', ['componentType', 'type']), ''),
        ).trim().toLowerCase();
        if (compType === 'netflag' || compType === 'netport' || compType === 'net_flag' || compType === 'sheet') {
          return records;
        }
        const value = String(
          firstDefined(callState(comp, 'getState_Name', ['value', 'name']), ''),
        ).trim();
        const pageFromComp = String(
          firstDefined(callState(comp, 'getState_SchematicPageUuid', ['pageName', 'page', 'sheetName']), pageNameHint || ''),
        ).trim();
        const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(primId);
        assertCanExecute();
        if (!Array.isArray(pins)) return records;
        for (let j = 0; j < pins.length; j += 1) {
          const pin = pins[j];
          if (!pin) continue;
          const pinNum = String(
            firstDefined(callState(pin, 'getState_PinNumber', ['pinNumber', 'number', 'pin']), ''),
          ).trim();
          if (!pinNum) continue;
          const pinName = String(
            firstDefined(callState(pin, 'getState_PinName', ['pinName', 'name']), ''),
          ).trim();
          let net = String(
            firstDefined(callState(pin, 'getState_Net', ['net', 'netName']), ''),
          ).trim();
          if (!net && wireEndpointNets.size > 0) {
            const px = toFiniteNum(callState(pin, 'getState_X', ['x']));
            const py = toFiniteNum(callState(pin, 'getState_Y', ['y']));
            if (isFiniteNum(px) && isFiniteNum(py)) {
              net = wireEndpointNets.get(Math.round(px * 10) + ',' + Math.round(py * 10)) || '';
            }
          }
          const elec = firstDefined(
            callState(pin, 'getState_ElectricalType', ['electricalType', 'electric']),
            '',
          );
          const rawNc = callState(pin, 'getState_NoConnect', ['noConnect', 'no_connect', 'isNoConnect']);
          const noConnect = Boolean(rawNc === true || rawNc === 1 || rawNc === 'true' || rawNc === '1');
          records.push({
            designator,
            pin: pinNum,
            pin_name: pinName,
            net,
            electrical_type: elec,
            no_connect: noConnect,
            value,
            page: pageNameHint || pageFromComp || '',
          });
        }
        return records;
      }));
      for (const batch of batches) for (const pin of batch) primitivePins.push(pin);
    }
    return primitivePins;
  }

  function deduplicatePrimitivePins(pins) {
    const byKey = new Map();
    for (let i = 0; i < pins.length; i += 1) {
      const p = pins[i];
      if (!p || !p.designator || !p.pin) continue;
      const key = String(p.designator).trim() + '::' + String(p.pin).trim();
      const prev = byKey.get(key);
      if (!prev) {
        byKey.set(key, p);
      } else {
        // Prefer non-empty net and preserve no_connect=true across multi-part or duplicate reads
        byKey.set(key, {
          designator: p.designator,
          pin: p.pin,
          pin_name: p.pin_name || prev.pin_name || '',
          net: p.net || prev.net || '',
          electrical_type: p.electrical_type || prev.electrical_type || '',
          no_connect: Boolean(p.no_connect || prev.no_connect),
          value: p.value || prev.value || '',
          page: prev.page || p.page || '',
        });
      }
    }
    return Array.from(byKey.values());
  }

  async function tryReadAuthoritativeNetlist(sheetNames, attempts) {
    // 1a. sch_Netlist.getNetlist (supported across EasyEDA Pro v3.2 and v4.1+)
    if (eda.sch_Netlist && typeof eda.sch_Netlist.getNetlist === 'function') {
      const formats = ['JLCEDA_PRO', 'Protel2', undefined];
      for (let i = 0; i < formats.length; i += 1) {
        assertCanExecute();
        const fmt = formats[i];
        const label = 'sch_Netlist.getNetlist(' + (fmt || 'default') + ')';
        try {
          const raw = fmt !== undefined
            ? await eda.sch_Netlist.getNetlist(fmt)
            : await eda.sch_Netlist.getNetlist();
          assertCanExecute();
          const parsed = await parseNetlistCandidate(raw, sheetNames);
          assertCanExecute();
          if (parsed) {
            attempts.push({ step: label, status: 'ok' });
            return { source: 'sch_netlist', eda_netlist: parsed };
          }
          attempts.push({ step: label, status: 'empty' });
        } catch (err) {
          if (isGuardFailureError(err)) throw err;
          attempts.push({
            step: label,
            status: 'error',
            detail: err && err.message ? String(err.message).slice(0, 160) : String(err).slice(0, 160),
          });
        }
      }
    }

    // 1b. sch_ManufactureData.getNetlistFile(fileName?, netlistType?)
    if (eda.sch_ManufactureData && typeof eda.sch_ManufactureData.getNetlistFile === 'function') {
      const argSets = [
        { args: [], label: 'sch_ManufactureData.getNetlistFile()' },
        { args: ['eprjphys_netlist', 'JLCEDA_PRO'], label: 'sch_ManufactureData.getNetlistFile(JLCEDA_PRO)' },
        { args: ['eprjphys_netlist', 'Protel2'], label: 'sch_ManufactureData.getNetlistFile(Protel2)' },
      ];
      for (let i = 0; i < argSets.length; i += 1) {
        assertCanExecute();
        const entry = argSets[i];
        try {
          const raw = await eda.sch_ManufactureData.getNetlistFile.apply(eda.sch_ManufactureData, entry.args);
          assertCanExecute();
          const parsed = await parseNetlistCandidate(raw, sheetNames);
          assertCanExecute();
          if (parsed) {
            attempts.push({ step: entry.label, status: 'ok' });
            return { source: 'sch_netlist_file', eda_netlist: parsed };
          }
          attempts.push({ step: entry.label, status: 'empty' });
        } catch (err) {
          if (isGuardFailureError(err)) throw err;
          attempts.push({
            step: entry.label,
            status: 'error',
            detail: err && err.message ? String(err.message).slice(0, 160) : String(err).slice(0, 160),
          });
        }
      }
    }
    return null;
  }

  async function saveSchematicCacheRecord(projectKey, record) {
    if (!projectKey || !record) return;
    const prev = projectSchematicCache.get(projectKey) || { sheetsByUuid: {} };
    const mergedSheets = Object.assign({}, prev.sheetsByUuid || {}, record.sheetsByUuid || {});
    const next = {
      projectKey,
      projectUuid: record.projectUuid || prev.projectUuid || '',
      projectName: record.projectName || prev.projectName || '',
      source: record.source || prev.source || 'cached_schematic',
      sheetNames: Array.isArray(record.sheetNames) && record.sheetNames.length > 0
        ? record.sheetNames
        : (prev.sheetNames || []),
      eda_netlist: record.eda_netlist || prev.eda_netlist || null,
      sheetsByUuid: mergedSheets,
      updatedAtMs: Date.now(),
    };
    projectSchematicCache.set(projectKey, next);

    // Best-effort EasyEDA extension user config persistence (for lightweight pin payloads)
    try {
      if (
        eda.sys_Storage &&
        typeof eda.sys_Storage.setExtensionUserConfig === 'function' &&
        next.eda_netlist &&
        !next.eda_netlist.archive_base64
      ) {
        const key = 'eprjphys_sch_cache_' + String(projectKey).replace(/[^A-Za-z0-9_.-]/g, '_').slice(0, 48);
        const serialized = JSON.stringify(next);
        if (serialized.length <= 512 * 1024) {
          await eda.sys_Storage.setExtensionUserConfig(key, serialized);
        }
      }
    } catch (_eStore) {
      // Optional storage API
    }
  }

  async function loadSchematicCacheRecord(projectKey, expectedPages) {
    if (!projectKey) return null;
    let rec = projectSchematicCache.get(projectKey) || null;
    if (!rec) {
      try {
        if (eda.sys_Storage && typeof eda.sys_Storage.getExtensionUserConfig === 'function') {
          const key = 'eprjphys_sch_cache_' + String(projectKey).replace(/[^A-Za-z0-9_.-]/g, '_').slice(0, 48);
          const raw = await eda.sys_Storage.getExtensionUserConfig(key);
          if (typeof raw === 'string' && raw.trim()) {
            rec = JSON.parse(raw);
            if (rec && typeof rec === 'object') projectSchematicCache.set(projectKey, rec);
          } else if (raw && typeof raw === 'object') {
            rec = raw;
            projectSchematicCache.set(projectKey, rec);
          }
        }
      } catch (_eLoad) {
        rec = null;
      }
    }
    if (!rec || typeof rec !== 'object') return null;

    // Merge per-sheet snapshots if multiple sheets were visited individually (e.g., 1.core then 2.interface)
    const sheetEntries = rec.sheetsByUuid && typeof rec.sheetsByUuid === 'object'
      ? Object.values(rec.sheetsByUuid)
      : [];
    if (sheetEntries.length > 0) {
      const combinedPins = [];
      const combinedNames = [];
      for (let i = 0; i < sheetEntries.length; i += 1) {
        const se = sheetEntries[i];
        if (!se || !Array.isArray(se.pins)) continue;
        if (se.name && combinedNames.indexOf(se.name) < 0) combinedNames.push(se.name);
        for (let j = 0; j < se.pins.length; j += 1) combinedPins.push(se.pins[j]);
      }
      const deduped = deduplicatePrimitivePins(combinedPins);
      if (
        deduped.length > 0 &&
        (!rec.eda_netlist ||
          (Array.isArray(expectedPages) &&
            expectedPages.length > 0 &&
            sheetEntries.length >= expectedPages.length))
      ) {
        return {
          source: 'cached_multi_sheet_pins',
          sheetNames: combinedNames.length > 0 ? combinedNames : (rec.sheetNames || []),
          eda_netlist: { primitive_pins: deduped, sheet_names: combinedNames },
        };
      }
    }

    if (rec.eda_netlist && isMeaningfulNetlistPayload(rec.eda_netlist)) {
      return {
        source: rec.source ? 'cached_' + rec.source : 'cached_schematic',
        sheetNames: rec.sheetNames || [],
        eda_netlist: rec.eda_netlist,
      };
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
        assertCanExecute();
        const hostTheme = hasEdaHost ? await readHostThemeSafe() : null;
        assertCanExecute();
        const capabilities = {
          hasEda: hasEdaHost,
          canReadTheme: hostTheme !== null,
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
        const net = typeof req.net === 'string' ? req.net.trim() : '';
        const vp = normalizeLocateViewport(req);
        const box = vp.box;

        const hasEdaHost = typeof eda !== 'undefined' && eda !== null;
        if (!hasEdaHost) {
          return packEnvelope(
            'eprjphysLocateJson',
            { ok: false, error: 'EDA_HOST_UNAVAILABLE', box, net },
            false,
          );
        }

        // Clear residual whole-net highlights, selections, and markers unless caller already cleared them.
        if (req.clear_previous !== false) {
          try {
            if (eda.pcb_Net && typeof eda.pcb_Net.unhighlightAllNets === 'function') {
              await eda.pcb_Net.unhighlightAllNets();
            }
          } catch (_e1) {
            // Best-effort clear
          }
          try {
            if (eda.pcb_SelectControl && typeof eda.pcb_SelectControl.clearSelected === 'function') {
              await eda.pcb_SelectControl.clearSelected();
            }
          } catch (_e2) {
            // Best-effort clear
          }
          try {
            if (eda.pcb_Net && typeof eda.pcb_Net.unselectAllNets === 'function') {
              await eda.pcb_Net.unselectAllNets();
            }
          } catch (_e3) {
            // Best-effort clear
          }
          try {
            if (eda.dmt_EditorControl && typeof eda.dmt_EditorControl.removeIndicatorMarkers === 'function') {
              await eda.dmt_EditorControl.removeIndicatorMarkers();
            }
          } catch (_e4) {
            // Best-effort clear
          }
        }

        const rawNetList = Array.isArray(req.net_list)
          ? req.net_list
          : (Array.isArray(req.netList) ? req.netList : (net ? [net] : []));
        const probeNets = [];
        for (let i = 0; i < rawNetList.length; i += 1) {
          const n = typeof rawNetList[i] === 'string' ? rawNetList[i].trim() : '';
          if (n && !isGroundPourNetName(n) && probeNets.indexOf(n) < 0) probeNets.push(n);
        }
        const rawRefdes = Array.isArray(req.refdes_list)
          ? req.refdes_list
          : (Array.isArray(req.refdesList) ? req.refdesList : (req.refdes ? [req.refdes] : []));
        const refdesList = rawRefdes
          .map((r) => String(r || '').trim())
          .filter(Boolean);
        const targetLayerIds = resolveTargetLayerIds(
          req.layer !== undefined ? req.layer : (req.layer_id !== undefined ? req.layer_id : req.layerId),
        );

        let selectedPrimitiveIds = [];
        let totalNetPrimitives = 0;
        let selectionMode = 'none';

        if (vp.hasLocalRoi) {
          // Localized ROI / gap / hotspot jump: NEVER select or highlight every primitive of the whole net!
          if (probeNets.length > 0) {
            const localMatch = await collectLocalPcbPrimitivesForLocate(
              probeNets,
              targetLayerIds,
              vp.xMil,
              vp.yMil,
              vp.startPt,
              vp.endPt,
              box,
            );
            selectedPrimitiveIds = localMatch.selectedIds;
            totalNetPrimitives = localMatch.totalNetPrimitives;
            selectionMode = localMatch.selectionMode;
            assertCanExecute();
            if (
              selectedPrimitiveIds.length > 0 &&
              eda.pcb_SelectControl &&
              typeof eda.pcb_SelectControl.doSelectPrimitives === 'function'
            ) {
              try {
                await eda.pcb_SelectControl.doSelectPrimitives(selectedPrimitiveIds);
              } catch (_eSel) {
                // Keep selection non-fatal; viewport zoom still focuses the exact ROI.
              }
            }
          }

          if (selectedPrimitiveIds.length === 0 && refdesList.length > 0) {
            const refSet = new Set(refdesList.map((r) => r.toUpperCase()));
            if (eda.pcb_PrimitiveComponent && typeof eda.pcb_PrimitiveComponent.getAll === 'function') {
              try {
                const comps = await eda.pcb_PrimitiveComponent.getAll();
                assertCanExecute();
                const compIds = [];
                if (Array.isArray(comps)) {
                  for (let i = 0; i < comps.length; i += 1) {
                    const c = comps[i];
                    const des = String(
                      firstDefined(callState(c, 'getState_Designator', ['designator', 'refdes']), ''),
                    ).trim().toUpperCase();
                    if (!des || !refSet.has(des)) continue;
                    const cid = callState(c, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
                    if (cid !== undefined && cid !== null && cid !== '') compIds.push(cid);
                  }
                }
                if (
                  compIds.length > 0 &&
                  eda.pcb_SelectControl &&
                  typeof eda.pcb_SelectControl.doSelectPrimitives === 'function'
                ) {
                  await eda.pcb_SelectControl.doSelectPrimitives(compIds);
                  selectedPrimitiveIds = compIds;
                  selectionMode = 'component_primitives';
                }
              } catch (_eComp) {
                // Fallback below
              }
            }
            if (
              selectedPrimitiveIds.length === 0 &&
              eda.pcb_SelectControl &&
              typeof eda.pcb_SelectControl.doCrossProbeSelect === 'function'
            ) {
              try {
                await eda.pcb_SelectControl.doCrossProbeSelect(refdesList, [], [], true, false);
                selectionMode = 'component_cross_probe_no_zoom';
              } catch (_eCp) {
                // Ignore
              }
            }
          }
        } else {
          // Non-localized net jump (no coordinates and no zoomBox given): legacy net highlight allowed.
          if (net && !isGroundPourNetName(net) && eda.pcb_Net && typeof eda.pcb_Net.highlightNet === 'function') {
            await eda.pcb_Net.highlightNet(net);
            selectionMode = 'whole_net_highlight';
          }
        }

        assertCanExecute();
        // Explicitly pan & zoom EasyEDA PCB viewport to the tight defect zoomBox AFTER selection
        // so EasyEDA never stays zoomed out to the whole board.
        // Skip zoomToRegion on pure net highlights without coordinates (!vp.hasLocalRoi) so the
        // viewport never zooms to (0, 0).
        let zoomed = false;
        if (
          vp.hasLocalRoi &&
          box &&
          eda.dmt_EditorControl &&
          typeof eda.dmt_EditorControl.zoomToRegion === 'function'
        ) {
          try {
            const zRes = await eda.dmt_EditorControl.zoomToRegion(box[0], box[1], box[2], box[3]);
            zoomed = zRes !== false;
          } catch (_eZoomReg) {
            zoomed = false;
          }
        }
        if (
          !zoomed &&
          vp.hasCoords &&
          eda.dmt_EditorControl &&
          typeof eda.dmt_EditorControl.zoomTo === 'function'
        ) {
          try {
            const zRes2 = await eda.dmt_EditorControl.zoomTo(vp.xMil, vp.yMil, 8);
            zoomed = zRes2 !== false;
          } catch (_eZoomPt) {
            zoomed = false;
          }
        }

        let markerPlaced = false;
        if (
          vp.hasLocalRoi &&
          vp.hasCoords &&
          eda.dmt_EditorControl &&
          typeof eda.dmt_EditorControl.generateIndicatorMarkers === 'function'
        ) {
          try {
            const markerPt = [{ x: vp.xMil, y: vp.yMil }];
            const mRes = await eda.dmt_EditorControl.generateIndicatorMarkers(markerPt);
            markerPlaced = mRes !== false;
          } catch (_eMarker1) {
            try {
              const mRes2 = await eda.dmt_EditorControl.generateIndicatorMarkers(vp.xMil, vp.yMil);
              markerPlaced = mRes2 !== false;
            } catch (_eMarker2) {
              markerPlaced = false;
            }
          }
        }

        let toastShown = false;
        if (
          req.show_toast &&
          vp.hasCoords &&
          vp.xMm !== null &&
          vp.yMm !== null &&
          eda.sys_Message &&
          typeof eda.sys_Message.showToastMessage === 'function'
        ) {
          try {
            const layerText = typeof req.layer === 'string' && req.layer.trim() ? ' [' + req.layer.trim() + ']' : '';
            const netText = net ? net : (probeNets[0] || (typeof req.label === 'string' ? req.label : '缺陷位置'));
            const countText = selectedPrimitiveIds.length > 0 && totalNetPrimitives > selectedPrimitiveIds.length
              ? ' · 局部图元 ' + selectedPrimitiveIds.length + '/' + totalNetPrimitives
              : '';
            const msg =
              'EprjPhys 定位: ' +
              netText +
              layerText +
              ' (' +
              vp.xMm.toFixed(2) +
              ', ' +
              vp.yMm.toFixed(2) +
              ' mm)' +
              countText;
            eda.sys_Message.showToastMessage(msg, 'info', 4);
            toastShown = true;
          } catch (_eToast) {
            toastShown = false;
          }
        }

        return packEnvelope(
          'eprjphysLocateJson',
          {
            ok: true,
            net,
            box,
            xMil: vp.xMil,
            yMil: vp.yMil,
            xMm: vp.xMm,
            yMm: vp.yMm,
            selectedPrimitiveIds,
            selectedCount: selectedPrimitiveIds.length,
            totalNetPrimitives,
            selectionMode,
            zoomed,
            markerPlaced,
            toastShown,
          },
          false,
        );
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
      return await runWrite(async () => {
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
        const atomic = kinds.some(k => k === ROUTE_ANCHOR_SPAN_KIND || k === MEANDER_TRACE_KIND);
        if (!TRACE_WIDENING_ENABLED && kinds.some(k => k === WIDEN_TRACE_KIND || k === SHOVE_TRACE_KIND)) {
          return packEnvelope('eprjphysPatchJson', { ok: false, committed: false, error: 'UNSUPPORTED_PATCH_KIND' }, false);
        }
        const needsVia = kinds.some((k) => VIA_PATCH_KINDS.indexOf(k) >= 0);
        if (
          typeof eda === 'undefined' ||
          !eda ||
          !eda.pcb_Drc ||
          !eda.pcb_Document ||
          (atomic && (typeof eda.pcb_Document.rollbackCommandGroup !== 'function' ||
            typeof eda.pcb_Document.commitCommandGroup !== 'function')) ||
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
        let groupStarted = false;
        let ownershipLost = false;
        const roundUndoLog = [];
        async function canAttemptCompensatingRollback() {
          if (ownershipLost) return false;
          try {
            if (!checkOwnershipGuardSync()) return false;
            if (executionGuard) {
              return (await executionGuard()) === true;
            }
            return true;
          } catch (_eOwn) {
            return false;
          }
        }
        async function rollbackGroup() {
          // A failed host reply does not establish that a second undo is safe.
          const id = groupId;
          groupId = null;
          let groupRollbackOk = false;
          let groupErr = null;
          try {
            if (typeof eda.pcb_Document.rollbackCommandGroup !== 'function') {
              throw new Error('ROLLBACK_FAILED');
            }
            const rbRes = await eda.pcb_Document.rollbackCommandGroup(id);
            if (atomic ? rbRes !== true : rbRes === false) {
              throw new Error('ROLLBACK_FAILED');
            }
            groupRollbackOk = true;
          } catch (rbErr) {
            groupErr = rbErr;
          }
          if (groupRollbackOk) {
            roundUndoLog.length = 0;
            return;
          }
          let compReport = null;
          // A lost rollback acknowledgement may mean the host already restored
          // the original tracks. Recreating them again could duplicate copper.
          if (!atomic && roundUndoLog.length > 0 && (await canAttemptCompensatingRollback())) {
            compReport = await rollbackPrimitives(roundUndoLog, canAttemptCompensatingRollback);
          }
          roundUndoLog.length = 0;
          const failErr = makeCodedError('ROLLBACK_FAILED', 'ROLLBACK_FAILED');
          if (groupErr && groupErr.message && groupErr.message !== 'ROLLBACK_FAILED') {
            failErr.cause = groupErr;
          }
          if (compReport) {
            Object.assign(failErr, { compensation: compReport });
          }
          throw failErr;
        }
        const results = [];
        try {
          await assertWriteAllowed();
          const beforeDrc = await eda.pcb_Drc.checkDetailed();
          assertCanExecute();
          const beforeInfo = extractDrcInfo(beforeDrc);
          const stitch = kinds.some(k => k === ADD_PAD_VIA_KIND || k === 'add_stitching_via');
          const prune = !atomic && (req.pruneOnDrcError === true || (stitch && req.pruneOnDrcError !== false));
          const waiveEsdUnrouted =
            !atomic && req.waiveEsdUnrouted !== false && req.waive_esd_unrouted !== false;
          const esdBoxes = waiveEsdUnrouted ? parseEsdPinPairBoxesMil(req, patches) : [];
          const excluded = new Set();
          const missingStubs = new Set();
          const incomplete = (raw, info) =>
            !info ||
            info.incomplete ||
            !info.hasCount ||
            raw == null ||
            (typeof raw === 'object' &&
              !Array.isArray(raw) &&
              ((raw.state === 'failed' && !info.count) ||
                Number(raw.errorCount || 0) > info.count ||
                Number(raw.totalCount || 0) > info.count)) ||
            // A count alone cannot distinguish a resolved violation from a new one.
            (!info.fingerprints && (info.count > 0 || ((atomic || stitch) && raw.state !== 'passed'))) ||
            (atomic && !completeRoutingDrc(raw));
          if (incomplete(beforeDrc, beforeInfo)) {
            return packEnvelope(
              'eprjphysPatchJson',
              { ok: false, committed: false, drcIncomplete: true, error: 'BASELINE_DRC_INCOMPLETE' },
              false,
            );
          }
          for (let round = 0; ; round++) {
            results.length = 0;
            roundUndoLog.length = 0;
            await assertWriteAllowed();
            const groupRes = await eda.pcb_Document.beginCommandGroup('EprjPhys Additive Via Patch');
            groupId = typeof groupRes === 'object' ? groupRes?.groupId : groupRes;
            if (groupId == null || groupId === false || groupId === '' ||
                (atomic && (typeof groupId !== 'string' || !groupId.trim()))) {
              groupId = null;
              throw new Error('COMMAND_GROUP_UNAVAILABLE');
            }
            groupStarted = true;
            assertCanExecute();

            for (let i = 0; i < patches.length; i += 1) {
              assertCanExecute();
              const p = patches[i] && typeof patches[i] === 'object' ? patches[i] : {};
              const kind = kinds[i];
              /** @type {{ status: string, kind: string, reason?: string, index?: number, patchId?: string, net?: string, nets?: string[] }} */
              let res;
              if (excluded.has(i)) {
                res = { status: 'skipped', kind,
                  reason: missingStubs.has(i) ? 'STUB_READBACK_FAILED' : 'PRUNED_DRC' };
              } else if (kind === ADD_PAD_VIA_KIND) {
                try {
                  res = await applyPadViaPatch(p, roundUndoLog);
                } catch (err) {
                  if (!prune || round >= 3 || err.message !== 'STUB_READBACK_FAILED') throw err;
                  missingStubs.add(i);
                  res = { status: 'skipped', kind, reason: err.message };
                }
              } else if (VIA_PATCH_KINDS.indexOf(kind) >= 0) {
                res = await applyViaPatch(p, kind, roundUndoLog);
              } else if (kind === WIDEN_TRACE_KIND) {
                res = await applyWidenTracePatch(p, roundUndoLog);
              } else if (kind === SHOVE_TRACE_KIND) {
                res = await applyShoveTracePatch(p, roundUndoLog);
              } else if (kind === ADD_COPPER_STRAP_KIND) {
                res = await applyCopperStrapPatch(p, roundUndoLog);
              } else if (kind === MEANDER_TRACE_KIND) {
                res = await applyMeanderTracePatch(p, roundUndoLog);
              } else if (kind === MOVE_STITCHING_VIA_KIND) {
                res = await applyMoveStitchingViaPatch(p, roundUndoLog);
              } else if (kind === ADD_KEEPOUT_REGION_KIND) {
                res = await applyKeepoutRegionPatch(p, roundUndoLog);
              } else if (kind === SPLIT_ESD_BYPASS_KIND) {
                res = await applySplitEsdBypassPatch(p, roundUndoLog);
              } else if (kind === ADD_TEARDROP_POUR_KIND) {
                res = await applyTeardropPourPatch(p, roundUndoLog);
              } else if (kind === ROUTE_ANCHOR_SPAN_KIND) {
                res = await applyRouteAnchorSpanPatch(p, roundUndoLog);
              } else {
                res = { status: 'skipped', kind, reason: 'UNSUPPORTED_PATCH_KIND' };
              }
              res.index = i;
              if (typeof p.patch_id === 'string' && p.patch_id) res.patchId = p.patch_id;
              results.push(res);
              if (atomic && res.status !== 'applied') {
                throw new Error(res.reason || 'INCOMPLETE_PATCH_BATCH');
              }
            }

            if ([...missingStubs].some(i => !excluded.has(i))) {
              await rollbackGroup();
              missingStubs.forEach(i => excluded.add(i));
              continue;
            }
            const appliedCount = results.filter((r) => r.status === 'applied').length;
            const skippedCount = results.length - appliedCount;
            if (appliedCount === 0) {
              await rollbackGroup();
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

            await assertWriteAllowed();
            const poured = await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
            if (atomic ? poured !== true : poured === false) {
              throw new Error('REPOUR_FAILED');
            }
            assertCanExecute();
            await assertWriteAllowed();
            const afterDrc = await eda.pcb_Drc.checkDetailed();
            assertCanExecute();
            const afterInfo = extractDrcInfo(afterDrc);
            const diff = diffDrcInfo(beforeInfo, afterInfo, {
              waiveEsdUnrouted,
              esdBoxes,
            });

            const invalid = incomplete(afterDrc, afterInfo);
            if (invalid || diff.newErrors > 0) {
              await rollbackGroup();
              if (!invalid && prune && round < 3 && diff.mode === 'fingerprint') {
                const bad = attributeNewErrors(beforeInfo, afterInfo.items, patches, results, diff.newErrors);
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
                  waivedEsdErrors: diff.waivedEsdErrors || 0,
                  drcDiffMode: diff.mode,
                  newErrorSamples: diff.samples,
                  drcIncomplete: invalid,
                  drcComplete: !invalid,
                  appliedCount: 0,
                  skippedCount,
                  results,
                },
                false,
              );
            }

            await assertWriteAllowed();
            const committed = await eda.pcb_Document.commitCommandGroup(groupId);
            if (atomic ? committed !== true : committed === false) {
              throw new Error('COMMIT_FAILED');
            }
            groupId = null;
            roundUndoLog.length = 0;

            const netsToMeasure = new Set();
            for (let i = 0; i < results.length; i += 1) {
              const r = results[i];
              if (
                !r ||
                r.status !== 'applied' ||
                (r.kind !== MEANDER_TRACE_KIND && r.kind !== ROUTE_ANCHOR_SPAN_KIND)
              ) {
                continue;
              }
              if (Array.isArray(r.nets)) {
                for (let j = 0; j < r.nets.length; j += 1) {
                  if (r.nets[j]) netsToMeasure.add(r.nets[j]);
                }
              } else if (r.net) {
                netsToMeasure.add(r.net);
              }
            }
            const measuredLengthsMm = {};
            if (
              netsToMeasure.size > 0 &&
              eda.pcb_Net &&
              typeof eda.pcb_Net.getNetLength === 'function'
            ) {
              for (const netName of netsToMeasure) {
                try {
                  assertCanExecute();
                  const rawLen = await eda.pcb_Net.getNetLength(netName);
                  const lenMil = toFiniteNum(
                    rawLen && typeof rawLen === 'object'
                      ? firstDefined(rawLen.length, rawLen.totalLength, rawLen.value)
                      : rawLen,
                  );
                  if (isFiniteNum(lenMil)) {
                    measuredLengthsMm[netName] = Number((lenMil * MIL_TO_MM).toFixed(4));
                  }
                } catch (_lenErr) {
                  // Best-effort readback after commit
                }
              }
            }

            const committedPayload = {
              ok: true,
              committed: true,
              drcComplete: atomic ? true : undefined,
              prunedCount: excluded.size,
              rounds: round + 1,
              appliedCount,
              skippedCount,
              beforeErrors: beforeInfo.count,
              afterErrors: afterInfo.count,
              newErrors: 0,
              resolvedErrors: diff.resolvedErrors,
              waivedEsdErrors: diff.waivedEsdErrors || 0,
              drcDiffMode: diff.mode,
              results,
            };
            if (diff.waivedEsdSamples && diff.waivedEsdSamples.length > 0) {
              committedPayload.waivedEsdSamples = diff.waivedEsdSamples;
            }
            if (
              kinds.indexOf(MEANDER_TRACE_KIND) >= 0 ||
              kinds.indexOf(ROUTE_ANCHOR_SPAN_KIND) >= 0 ||
              Object.keys(measuredLengthsMm).length > 0
            ) {
              committedPayload.measuredLengthsMm = measuredLengthsMm;
            }
            return packEnvelope('eprjphysPatchJson', committedPayload, false);
          }
        } catch (err) {
          if (err && (err.code === 'BRIDGE_OWNERSHIP_LOST' || err.message === 'BRIDGE_OWNERSHIP_LOST')) {
            ownershipLost = true;
          }
          let rolledBack = false;
          let rollbackCompensation = err && err.compensation ? err.compensation : null;
          if (groupId != null) {
            try {
              await rollbackGroup();
              rolledBack = true;
            } catch (rbErr) {
              rolledBack = false;
              if (rbErr && rbErr.compensation) rollbackCompensation = rbErr.compensation;
            }
          }
          const errPayload = {
            ok: false,
            committed: false,
            rolledBack,
            error: err && err.message ? err.message : String(err),
            results,
          };
          if (err && typeof err.code === 'string' && err.code) {
            errPayload.errorCode = err.code;
          }
          if (groupStarted && !rolledBack) errPayload.uncertain = true;
          if (atomic && groupStarted) {
            if (rolledBack) errPayload.appliedCount = 0;
            errPayload.skippedCount = results.filter(r => r.status === 'skipped').length;
          }
          if (rollbackCompensation) {
            errPayload.rollbackCompensation = rollbackCompensation;
          }
          return packEnvelope('eprjphysPatchJson', errPayload, false);
        }
      });
    },

    '/bridge/eprjphys/read-project-pinout': async function handleReadProjectPinout(params) {
      return await runGuarded(async () => {
        const req = params && typeof params === 'object' ? params : {};
        const hasEdaHost = typeof eda !== 'undefined' && eda !== null;
        if (!hasEdaHost) {
          return packEnvelope(
            'eprjphysPinoutJson',
            {
              ok: false,
              error: 'EDA_HOST_UNAVAILABLE',
              diag: {
                reason_code: 'eda_host_unavailable',
                reason_zh: '当前未连接到嘉立创 EDA 宿主环境。',
                attempts: [],
              },
            },
            false,
          );
        }

        const tree = await probeSchematicProjectTree();
        assertCanExecute();
        const projectName = tree.projectName || (typeof req.projectName === 'string' ? req.projectName.trim() : '');
        const projectUuid = tree.projectUuid || (typeof req.projectUuid === 'string' ? req.projectUuid.trim() : '');
        const projectKey = projectUuid || projectName || 'default_project';
        const sheetNames = tree.pages.map((p) => p.name);
        const sheetUuids = tree.pages.map((p) => p.uuid);
        const attempts = [];
        const diag = {
          project_uuid: projectUuid || null,
          project_name: projectName || null,
          active_doc_uuid: tree.activeDocUuid || null,
          active_doc_type: tree.activeDocType || null,
          active_is_pcb: Boolean(tree.activeIsPcb),
          active_is_schematic: Boolean(tree.activeIsSchematic),
          schematic_count: tree.schematicCount,
          sheet_count: tree.pages.length,
          sheet_names: sheetNames,
          sheet_uuids: sheetUuids,
          attempts,
        };

        const finalizeSuccess = async (source, edaNetlist, sheetsByUuidPatch) => {
          await saveSchematicCacheRecord(projectKey, {
            projectUuid,
            projectName,
            source,
            sheetNames,
            eda_netlist: edaNetlist,
            sheetsByUuid: sheetsByUuidPatch || undefined,
          });
          diag.source = source;
          diag.reason_code = 'ok';
          return packEnvelope(
            'eprjphysPinoutJson',
            {
              ok: true,
              source,
              projectName,
              projectUuid,
              sheet_names: sheetNames,
              eda_netlist: edaNetlist,
              diag,
            },
            false,
          );
        };

        // Path 1: Authoritative EasyEDA schematic netlist APIs (sch_Netlist / sch_ManufactureData)
        const directNetlist = await tryReadAuthoritativeNetlist(sheetNames, attempts);
        if (directNetlist) {
          return await finalizeSuccess(directNetlist.source, directNetlist.eda_netlist);
        }

        // Path 2: Project / Schematic Archive Export (.epro2 / .esch2) via sys_FileManager.
        // Crucial when PCB tab is active: getDocumentFile() only exports the active PCB, whereas
        // getSchematicFile / getProjectFile / getProjectFileByProjectUuid exports ALL schematic sheets!
        if (req.allowProjectExport !== false && eda.sys_FileManager && typeof eda.sys_FileManager === 'object') {
          const fm = eda.sys_FileManager;
          const baseName = projectName ? projectName.replace(/[^\w.-]+/g, '_') : 'eprjphys_project';
          const exportCandidates = [];
          if (typeof fm.getSchematicFile === 'function') {
            exportCandidates.push({
              label: 'sys_FileManager.getSchematicFile',
              filename: baseName + '.esch2',
              call: () => fm.getSchematicFile(baseName, undefined, 'esch2'),
              fallbackCall: () => fm.getSchematicFile(baseName),
            });
          }
          if (typeof fm.getProjectFile === 'function') {
            exportCandidates.push({
              label: 'sys_FileManager.getProjectFile',
              filename: baseName + '.epro2',
              call: () => fm.getProjectFile(baseName, undefined, 'epro2'),
              fallbackCall: () => fm.getProjectFile(baseName),
            });
          }
          if (projectUuid && typeof fm.getProjectFileByProjectUuid === 'function') {
            exportCandidates.push({
              label: 'sys_FileManager.getProjectFileByProjectUuid',
              filename: baseName + '.epro2',
              call: () => fm.getProjectFileByProjectUuid(projectUuid, baseName),
              fallbackCall: () => fm.getProjectFileByProjectUuid(projectUuid),
            });
          }

          for (let i = 0; i < exportCandidates.length; i += 1) {
            assertCanExecute();
            const cand = exportCandidates[i];
            try {
              let exported = await cand.call();
              if (!exported && typeof cand.fallbackCall === 'function') {
                exported = await cand.fallbackCall();
              }
              assertCanExecute();
              const bytes = await readExportedBytesSafe(exported);
              assertCanExecute();
              if (bytes && bytes.length > 0 && bytesContainSchematicPayload(bytes)) {
                const archiveB64 = uint8ToBase64Safe(bytes);
                attempts.push({ step: cand.label, status: 'ok', bytes: bytes.length });
                return await finalizeSuccess('sys_project_archive', {
                  archive_base64: archiveB64,
                  archive_filename: (exported && exported.name) ? String(exported.name) : cand.filename,
                  sheet_names: sheetNames,
                });
              }
              attempts.push({
                step: cand.label,
                status: bytes && bytes.length > 0 ? 'pcb_only_no_schematic_entries' : 'empty',
              });
            } catch (err) {
              if (isGuardFailureError(err)) throw err;
              attempts.push({
                step: cand.label,
                status: 'error',
                detail: err && err.message ? String(err.message).slice(0, 160) : String(err).slice(0, 160),
              });
            }
          }
        }

        // Path 3: Live schematic component + pin scan on current context (allPages=true)
        let primitiveReadError = null;
        try {
          assertCanExecute();
          const activePageEntry = tree.activeDocUuid
            ? tree.pages.find((p) => p.uuid === tree.activeDocUuid)
            : null;
          const activePageHint = activePageEntry ? activePageEntry.name : (tree.activeIsSchematic ? tree.activeDocName : '');
          const livePins = await harvestCanvasPinsFromActiveContext(true, activePageHint);
          if (livePins.length > 0) {
            const deduped = deduplicatePrimitivePins(livePins);
            const sheetsPatch = {};
            if (activePageEntry) {
              // Also capture per-page pins when user is currently viewing one of a multi-sheet project's tabs
              const singleSheetPins = tree.pages.length > 1
                ? await harvestCanvasPinsFromActiveContext(false, activePageEntry.name)
                : deduped;
              sheetsPatch[activePageEntry.uuid] = {
                uuid: activePageEntry.uuid,
                name: activePageEntry.name,
                pins: singleSheetPins.length > 0 ? singleSheetPins : deduped,
              };
            }
            const distinctPages = new Set(deduped.map((p) => p.page).filter(Boolean));
            attempts.push({
              step: 'sch_PrimitiveComponent.getAll(allPages=true)',
              status: 'ok',
              pin_count: deduped.length,
              distinct_pages: distinctPages.size,
            });
            // If project only has <=1 sheet, or allPages=true already captured multiple pages, return immediately!
            // Otherwise (e.g. EasyEDA returned only the active sheet when sheet_count > 1), merge with remaining sheets below.
            if (tree.pages.length <= 1 || distinctPages.size >= tree.pages.length || req.allowTabHarvest === false) {
              if (tree.pages.length > 1 && req.allowTabHarvest === false) {
                // Passive capture of currently active schematic sheet: merge with any already-cached sheets!
                await saveSchematicCacheRecord(projectKey, {
                  projectUuid,
                  projectName,
                  source: 'sch_primitive_pins',
                  sheetNames,
                  sheetsByUuid: sheetsPatch,
                });
                const mergedCached = await loadSchematicCacheRecord(projectKey, tree.pages);
                if (mergedCached) {
                  diag.source = mergedCached.source;
                  diag.reason_code = 'ok';
                  return packEnvelope(
                    'eprjphysPinoutJson',
                    {
                      ok: true,
                      source: mergedCached.source,
                      projectName,
                      projectUuid,
                      sheet_names: mergedCached.sheetNames,
                      eda_netlist: mergedCached.eda_netlist,
                      diag,
                    },
                    false,
                  );
                }
              }
              return await finalizeSuccess(
                'sch_primitive_pins',
                { primitive_pins: deduped, sheet_names: sheetNames },
                sheetsPatch,
              );
            }
          } else {
            attempts.push({ step: 'sch_PrimitiveComponent.getAll(allPages=true)', status: 'empty' });
          }
        } catch (err) {
          if (isGuardFailureError(err)) throw err;
          primitiveReadError = err;
          attempts.push({
            step: 'sch_PrimitiveComponent.getAll(allPages=true)',
            status: 'error',
            detail: err && err.message ? String(err.message).slice(0, 160) : String(err).slice(0, 160),
          });
        }

        // Path 4: Multi-sheet page iteration via dmt_EditorControl.openDocument(pageUuid)
        // When the PCB tab is active (or allPages=true only read 1 sheet), iterate each schematic sheet
        // (e.g. `1.core` and `2.interface`), harvest pins/netlist across ALL sheets, and restore the PCB tab!
        if (
          req.allowTabHarvest !== false &&
          !writing &&
          tree.pages.length > 0 &&
          eda.dmt_EditorControl &&
          typeof eda.dmt_EditorControl.openDocument === 'function'
        ) {
          const origDocUuid = tree.activeDocUuid;
          const origTabId = tree.activeTabId;
          const harvestedPins = [];
          const sheetsByUuid = {};
          let netlistFromOpenedSheet = null;
          let switchedTab = false;

          try {
            for (let i = 0; i < tree.pages.length; i += 1) {
              assertCanExecute();
              const page = tree.pages[i];
              if (!page.uuid) continue;
              try {
                switchedTab = true;
                const openedTabId = await eda.dmt_EditorControl.openDocument(page.uuid);
                assertCanExecute();
                if (typeof eda.dmt_EditorControl.waitForDocumentReady === 'function') {
                  await raceWithTimeout(
                    eda.dmt_EditorControl.waitForDocumentReady(openedTabId || page.uuid),
                    1200,
                  );
                }
                assertCanExecute();
              } catch (openErr) {
                if (isGuardFailureError(openErr)) throw openErr;
                attempts.push({
                  step: 'openDocument(' + page.name + ')',
                  status: 'error',
                  detail: openErr && openErr.message ? String(openErr.message).slice(0, 120) : String(openErr).slice(0, 120),
                });
                continue;
              }

              // On the first opened schematic tab, retry project-wide authoritative netlist once
              if (i === 0 && !netlistFromOpenedSheet) {
                netlistFromOpenedSheet = await tryReadAuthoritativeNetlist(sheetNames, attempts);
                if (netlistFromOpenedSheet) break;
              }

              try {
                const sheetPins = await harvestCanvasPinsFromActiveContext(false, page.name);
                attempts.push({
                  step: 'harvestSheet(' + page.name + ')',
                  status: sheetPins.length > 0 ? 'ok' : 'empty',
                  pin_count: sheetPins.length,
                });
                if (sheetPins.length > 0) {
                  sheetsByUuid[page.uuid] = { uuid: page.uuid, name: page.name, pins: sheetPins };
                  for (let k = 0; k < sheetPins.length; k += 1) harvestedPins.push(sheetPins[k]);
                }
              } catch (sheetErr) {
                if (isGuardFailureError(sheetErr)) throw sheetErr;
                attempts.push({
                  step: 'harvestSheet(' + page.name + ')',
                  status: 'error',
                  detail: sheetErr && sheetErr.message ? String(sheetErr.message).slice(0, 120) : String(sheetErr).slice(0, 120),
                });
              }
            }
          } finally {
            if (switchedTab) {
              let restoredTabOk = false;
              if (origTabId && typeof eda.dmt_EditorControl.activateDocument === 'function') {
                try {
                  const actRes = await eda.dmt_EditorControl.activateDocument(origTabId);
                  restoredTabOk = actRes !== false;
                } catch (_eRestoreAct) {
                  restoredTabOk = false;
                }
              }
              if (!restoredTabOk && origDocUuid) {
                try {
                  const restoredTab = await eda.dmt_EditorControl.openDocument(origDocUuid);
                  if (typeof eda.dmt_EditorControl.waitForDocumentReady === 'function') {
                    await raceWithTimeout(
                      eda.dmt_EditorControl.waitForDocumentReady(restoredTab || origDocUuid),
                      1200,
                    );
                  }
                } catch (_eRestoreOpen) {
                  // Best-effort restore of original PCB tab
                }
              }
            }
          }

          if (netlistFromOpenedSheet) {
            return await finalizeSuccess(
              netlistFromOpenedSheet.source + '_via_sheet_tab',
              netlistFromOpenedSheet.eda_netlist,
            );
          }
          const dedupedMulti = deduplicatePrimitivePins(harvestedPins);
          if (dedupedMulti.length > 0) {
            return await finalizeSuccess(
              'sch_multi_sheet_pins',
              { primitive_pins: dedupedMulti, sheet_names: sheetNames },
              sheetsByUuid,
            );
          }
        }

        // Path 5: Persistent per-project cache fallback (populated when schematic tabs were previously visited)
        const forceFresh = Boolean(req.force || req.forceRefresh);
        const cached = forceFresh ? null : await loadSchematicCacheRecord(projectKey, tree.pages);
        if (cached) {
          attempts.push({ step: 'projectSchematicCache', status: 'hit', source: cached.source });
          diag.source = cached.source;
          diag.reason_code = 'ok';
          return packEnvelope(
            'eprjphysPinoutJson',
            {
              ok: true,
              source: cached.source,
              projectName,
              projectUuid,
              sheet_names: cached.sheetNames.length > 0 ? cached.sheetNames : sheetNames,
              eda_netlist: cached.eda_netlist,
              diag,
            },
            false,
          );
        }

        // If none of the paths succeeded and Path 3 threw an explicit exception with no other APIs available,
        // preserve structured error + diagnostic detail.
        if (tree.pages.length === 0 && tree.schematicCount === 0 && (tree.activeIsPcb || projectUuid || projectName)) {
          diag.reason_code = 'project_has_no_schematics';
          diag.reason_zh = '当前嘉立创工程仅包含独立 PCB 文档，未检测到任何原理图图页。';
        } else if (tree.activeIsPcb && tree.pages.length > 0) {
          diag.reason_code = 'pcb_tab_active_schematic_api_inaccessible';
          diag.reason_zh =
            '检测到工程内含 ' +
            tree.pages.length +
            ' 张原理图图页（' +
            sheetNames.join('、') +
            '），但当前宿主在 PCB 标签页下未能读取原理图网表或图元引脚。';
        } else if (tree.pages.length > 0) {
          diag.reason_code = 'schematic_sheets_empty';
          diag.reason_zh =
            '工程包含原理图图页（' + sheetNames.join('、') + '），但未提取到任何带位号的有效器件引脚。';
        } else {
          diag.reason_code = 'schematic_api_unavailable';
          diag.reason_zh = '当前嘉立创 EDA 宿主未返回原理图网表或器件引脚数据。';
        }

        if (primitiveReadError && attempts.length === 1) {
          return packEnvelope(
            'eprjphysPinoutJson',
            {
              ok: false,
              error: 'SCHEMATIC_PINOUT_READ_FAILED',
              detail: primitiveReadError && primitiveReadError.message
                ? primitiveReadError.message
                : String(primitiveReadError),
              projectName,
              projectUuid,
              diag,
            },
            false,
          );
        }

        return packEnvelope(
          'eprjphysPinoutJson',
          {
            ok: false,
            error: 'SCHEMATIC_PINOUT_UNAVAILABLE',
            projectName,
            projectUuid,
            diag,
          },
          false,
        );
      });
    },

    '/bridge/eprjphys/silkscreen/place': async function handleSilkscreenPlace(params) {
      return await runWrite(async () => {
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
          await assertWriteAllowed();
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
          await assertWriteAllowed();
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
      return await runWrite(async () => {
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
          await assertWriteAllowed();
          const id = ids[i];
          try {
            const res = await eda.pcb_PrimitiveImage.delete(id);
            if (res === false) {
              failedIds.push(id);
            } else {
              deletedIds.push(id);
            }
          } catch (_delErr) {
            if (isGuardFailureError(_delErr)) throw _delErr;
            failedIds.push(id);
          }
          assertCanExecute();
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
    setExecutionGuard,
    setExecutionDeadline,
    packEnvelope,
    unpackEnvelope,
    extractDrcErrorCount,
    extractDrcInfo,
    diffDrcInfo,
    buildDrcFingerprint,
    resolveLayerId,
    syncDiffRules,
    handlers,
  };
})();
