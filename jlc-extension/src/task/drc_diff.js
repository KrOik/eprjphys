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

