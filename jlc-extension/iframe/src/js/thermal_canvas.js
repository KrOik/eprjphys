  // Shares the same PcbCanvasEngine viewport & interaction pipeline as the voltage-drop panel.
  function createThermalCanvas(select, hooks) {
    const canvas = $('thCanvas');
    const engine = getPcbCanvasEngine();
    const cb = hooks || {};
    /** @type {Partial<typeof PcbCanvasEngine.SUBSTRATE_STYLE>} */
    const style = PcbCanvasEngine.SUBSTRATE_STYLE || {};
    const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
    const IDLE_HINT = '滚轮缩放 · 拖动平移 · K 居中 · 双击定位器件';

    let scene = null, result = null, field = null, face = 0, devices = [], selected = null;
    let scaleLow = 25, scaleHigh = 26, texLow = 25, texHigh = 26;
    let scaleLog = false, overlayOpacity = 0.78, overlayRamp = null;
    let cachedHm = null, cachedHmField = null, cachedHmLayer = '';
    let scrubbing = false;
    let frame = 0, hits = [], hoveredRef = null, externalHoverTemp = null;
    let moveFrame = 0, pendingMove = null;
    let cachedCanvasRect = null, cachedBadgeRects = [];
    let lastTipSig = '', tipWidth = 0, tipHeight = 0, lastTipLeft = null, lastTipTop = null;
    let lastCursor = '';
    let probeReadoutDirty = true;
    let lastViewportW = 0, lastViewportH = 0;

    function markProbeReadoutDirty() {
      probeReadoutDirty = true;
    }
    /** @type {{ kind: string, name: string } | null} */
    let searchHighlight = null;

    function invalidateCanvasRect() {
      cachedCanvasRect = null;
    }

    function handleWindowResize() {
      invalidateCanvasRect();
      if (sectionDrawer && sectionDrawer.isOpen()) {
        sectionDrawer.draw();
      }
    }

    function hideTooltip() {
      const tip = $('thTip');
      if (tip && !tip.hidden) tip.hidden = true;
    }

    const getDefaultOpacity = () => (!$('thTraces') || $('thTraces').checked ? 0.78 : 0.94);
    const scaleCtrl = (typeof CanvasScaleController !== 'undefined' && CanvasScaleController)
      ? CanvasScaleController.create({
          id: 'thScale',
          getTrigger: () => $('thScaleBtn'),
          getLegendGrad: () => $('thScale')?.querySelector('.legend-grad') || null,
          defaultOpacity: getDefaultOpacity,
          onChange: () => {
            syncScaleRange();
            markProbeReadoutDirty();
            paintPointer(externalHoverTemp !== null && Number.isFinite(externalHoverTemp) ? externalHoverTemp : NaN);
            draw();
          },
        })
      : null;

    const searchApi = (typeof EDS !== 'undefined' && EDS && EDS.CanvasSearch)
      || (typeof globalThis !== 'undefined' && globalThis.__EDS_CANVAS_SEARCH__)
      || null;
    const searchCtrl = searchApi && typeof searchApi.create === 'function'
      ? searchApi.create({
          id: 'thCanvasSearch',
          getTrigger: () => $('thSearch'),
          getEngine: () => engine,
          onSelect: (item) => {
            if (!item || !engine) return;
            searchHighlight = { kind: item.kind, name: item.name };
            if (item.kind === 'component' && typeof select === 'function' && devices.some((d) => d && d.ref === item.name)) {
              select(item.name);
            }
            if (typeof engine.focusPoint === 'function') {
              engine.focusPoint(item.xMm, item.yMm, item.spanMm);
            }
            if (typeof engine.setHighlights === 'function') {
              engine.setHighlights(
                item.kind === 'net'
                  ? { copperNets: [item.name] }
                  : { components: [{ ref: item.name, label: item.name, active: true, priority: 10 }] },
              );
            }
            redraw();
          },
        })
      : null;

    function isVisible() {
      return Boolean(canvas && canvas.offsetParent !== null);
    }

    function resolveLayer() {
      if (field?.layer) return field.layer;
      const layers = Array.isArray(scene?.layers) ? scene.layers : [];
      if (!layers.length) return null;
      const idx = Number.isInteger(face) && face >= 0 && face < layers.length
        ? face
        : (face ? layers.length - 1 : 0);
      return layers[idx]?.name || layers[0]?.name || null;
    }

    function syncScaleRange() {
      if (!field || !result) return;
      const hasLockedScale = Number.isFinite(result._locked_scale_min_c)
        && Number.isFinite(result._locked_scale_max_c)
        && result._locked_scale_max_c > result._locked_scale_min_c;
      let fMin = hasLockedScale
        ? result._locked_scale_min_c
        : (Number.isFinite(result.min_temp_c) ? result.min_temp_c : Infinity);
      let fMax = hasLockedScale
        ? result._locked_scale_max_c
        : (Number.isFinite(result.peak_temp_c) ? result.peak_temp_c : -Infinity);
      if (!hasLockedScale && (!Number.isFinite(fMin) || !Number.isFinite(fMax))) {
        for (const lf of result.fields || []) {
          for (const v of lf?.temp_c || []) {
            if (!Number.isFinite(v)) continue;
            if (v < fMin) fMin = v;
            if (v > fMax) fMax = v;
          }
        }
      }
      if (!Number.isFinite(fMin)) fMin = 25;
      if (!Number.isFinite(fMax)) fMax = fMin + 0.2;
      if (!hasLockedScale) {
        for (const r of result.devices || []) {
          if (Number.isFinite(r?.board_temp_c) && r.board_temp_c > fMax) fMax = r.board_temp_c;
        }
      }
      const defOpacity = getDefaultOpacity();
      if (scaleCtrl) {
        const resolved = scaleCtrl.resolve({
          mode: 'temp_c',
          fieldArr: field.temp_c,
          rawMin: fMin,
          rawMax: fMax,
          hasData: true,
          unit: '°C',
          defaultOpacity: defOpacity,
          minSpan: 0.2,
        });
        scaleLow = resolved.vmin;
        scaleHigh = resolved.vmax;
        scaleLog = resolved.logScale;
        overlayOpacity = resolved.opacity;
        overlayRamp = resolved.colorRamp;
      } else {
        scaleLow = fMin;
        scaleHigh = Math.max(scaleLow + 0.2, fMax);
        scaleLog = false;
        overlayOpacity = defOpacity;
        overlayRamp = null;
      }
      texLow = scaleLow;
      texHigh = scaleHigh;

      $('thScaleMin').textContent = scaleLow.toFixed(1) + ' °C';
      $('thScaleMax').textContent = scaleHigh.toFixed(1) + ' °C';
    }

    function paintPointer(tempC) {
      const pointer = $('thPointer');
      const scaleEl = $('thScale');
      if (!pointer) return;
      if (!field || !Number.isFinite(tempC)) {
        pointer.hidden = true;
        pointer.classList.remove('is-overflow');
        if (scaleEl) {
          scaleEl.classList.remove('has-overflow');
          delete scaleEl.dataset.overflow;
        }
        return;
      }
      const isLog = Boolean(scaleLog && scaleLow > 0 && scaleHigh > scaleLow);
      const span = Math.max(1e-6, scaleHigh - scaleLow);
      const isOverflow = tempC > scaleHigh + 0.05;
      let frac = 0;
      if (scaleHigh > scaleLow) {
        frac = isLog
          ? Math.log(Math.max(scaleLow, tempC) / scaleLow) / Math.log(scaleHigh / scaleLow)
          : (tempC - scaleLow) / span;
      }
      const norm = clamp(frac, 0, 1);
      pointer.style.setProperty('--legend-position', (norm * 100).toFixed(2) + '%');
      pointer.classList.toggle('is-overflow', isOverflow);
      const overflowText = '读数 ' + tempC.toFixed(1) + ' °C (>板温图上限 ' + scaleHigh.toFixed(1) + ' °C)';
      pointer.dataset.temp = isOverflow ? overflowText : (tempC.toFixed(1) + ' °C');
      pointer.title = pointer.dataset.temp;
      if (scaleEl) {
        scaleEl.classList.toggle('has-overflow', isOverflow);
        if (isOverflow) scaleEl.dataset.overflow = '>Tb_max · ' + tempC.toFixed(1) + ' °C';
        else delete scaleEl.dataset.overflow;
      }
      pointer.hidden = false;
    }

    const coords = document.createElement('span');
    const reading = document.createElement('span');
    function showReading(readout, x, y, value) {
      coords.textContent = 'X ' + x.toFixed(2) + '  Y ' + y.toFixed(2) + ' mm';
      reading.textContent = value;
      if (readout.firstChild !== coords) readout.replaceChildren(coords, reading);
    }
    function boardReading(value) {
      const ambient=result?.solved_ambient_c;
      const rise=Number.isFinite(ambient)?Number((value-ambient).toFixed(1)):null;
      return '板温 ' + value.toFixed(1) + ' °C' + (rise==null?'':' · 相对环境温升 '+(rise>0?'+':'')+rise.toFixed(1)+' °C');
    }

    function resolveFieldForLayer(layerName, layerIndex) {
      const fields = Array.isArray(result?.fields) ? result.fields : [];
      if (!fields.length) return field;
      if (layerName) {
        const byName = fields.find(f =>
          f && f.layer && (f.layer === layerName || engine._matchLayer(f.layer, layerName)),
        );
        if (byName) return byName;
      }
      if (Number.isInteger(layerIndex) && layerIndex >= 0 && layerIndex < fields.length) {
        return fields[layerIndex];
      }
      return field;
    }

    function resolveFieldZ(f, idx, total) {
      if (f && Number.isFinite(Number(f.z_mm))) return Number(f.z_mm);
      const zArr = Array.isArray(result?.layer_z_mm) ? result.layer_z_mm : null;
      const names = Array.isArray(result?.layer_names) ? result.layer_names : null;
      if (zArr && names && f && f.layer) {
        const mi = names.indexOf(f.layer);
        if (mi >= 0 && Number.isFinite(Number(zArr[mi]))) return Number(zArr[mi]);
      }
      if (zArr && idx < zArr.length && Number.isFinite(Number(zArr[idx]))) return Number(zArr[idx]);
      return total > 1 ? (idx * 1.6) / (total - 1) : 0;
    }

    function sampleFieldGrid(targetField, xMm, yMm) {
      if (!targetField || !result || !Array.isArray(result.origin_mm) || !(result.dx_mm > 0)) return NaN;
      const [ox, oy] = result.origin_mm;
      const dx = result.dx_mm;
      if (xMm < ox || xMm > ox + result.nx * dx || yMm < oy || yMm > oy + result.ny * dx) return NaN;
      return PcbCanvasEngine.sampleScalar(
        targetField.temp_c,
        result.nx,
        result.ny,
        (xMm - ox) / dx - 0.5,
        (yMm - oy) / dx - 0.5,
      );
    }

    function sampleBoardStack(xMm, yMm) {
      const fields = Array.isArray(result?.fields) ? result.fields : [];
      const layers = [];
      for (let i = 0; i < fields.length; i += 1) {
        const lf = fields[i];
        if (!lf || !lf.temp_c) continue;
        const tempC = sampleFieldGrid(lf, xMm, yMm);
        layers.push({
          index: i,
          layer: lf.layer || ('L' + (i + 1)),
          zMm: resolveFieldZ(lf, i, fields.length),
          tempC: Number.isFinite(tempC) ? tempC : null,
        });
      }
      const valid = layers.filter(l => l.tempC !== null);
      const top = valid.length ? valid[0] : null;
      const bot = valid.length ? valid[valid.length - 1] : null;
      const deltaZ = (top && bot && valid.length >= 2) ? (top.tempC - bot.tempC) : null;
      const dzMm = (top && bot && valid.length >= 2) ? Math.abs(bot.zMm - top.zMm) : 0;
      const gradZ = (deltaZ !== null && dzMm > 1e-6) ? (deltaZ / dzMm) : null;
      return {
        activeTemp: sampleFieldGrid(field, xMm, yMm),
        layers,
        topTemp: top ? top.tempC : null,
        bottomTemp: bot ? bot.tempC : null,
        deltaZ,
        gradZ,
      };
    }

    function formatZStackReadout(stack) {
      if (!stack || !Array.isArray(stack.layers)) return '';
      const valid = stack.layers.filter(l => l.tempC !== null);
      if (valid.length < 2) {
        return Number.isFinite(stack.activeTemp) ? ('Tb ' + stack.activeTemp.toFixed(1) + ' °C') : '';
      }
      const parts = valid.map((l, idx) => 'L' + (idx + 1) + ' ' + l.tempC.toFixed(1) + '°');
      let tail = '';
      if (stack.deltaZ !== null && Number.isFinite(stack.deltaZ)) {
        const sign = stack.deltaZ > 0 ? '+' : '';
        tail = ' · ΔZ ' + sign + stack.deltaZ.toFixed(1) + ' °C';
        if (stack.gradZ !== null && Number.isFinite(stack.gradZ)) {
          tail += ' (' + stack.gradZ.toFixed(1) + ' °C/mm)';
        }
      }
      return parts.join(' ') + tail;
    }

    function sampleBoardTemp(xMm, yMm, opts) {
      const target = (opts && (opts.layer || Number.isInteger(opts.layerIndex)))
        ? resolveFieldForLayer(opts.layer, opts.layerIndex)
        : field;
      return sampleFieldGrid(target, xMm, yMm);
    }

    const sectionDrawer = typeof createThermalSectionDrawer === 'function'
      ? createThermalSectionDrawer({
          isPointOnBoard: (xMm, yMm) => Boolean(engine && engine.isPointOnBoard(xMm, yMm)),
          fetchServerCrossSection: typeof bridgeRequest === 'function'
            ? (reqBody) => {
                if (typeof state === 'undefined' || !state?.boardToken) return Promise.resolve(null);
                return bridgeRequest('/api/v1/board/thermal/cross_section', {
                  board_token: state.boardToken,
                  ...reqBody,
                });
              }
            : null,
          onRemovePin: (id) => {
            if (engine && typeof engine.removeProbePin === 'function') {
              engine.removeProbePin(id);
              markProbeReadoutDirty();
              redraw();
            }
          },
        })
      : null;

    let viewMode = '2d';
    const viewer3d = typeof createThermalViewer3D === 'function'
      ? createThermalViewer3D({
          isPointOnBoard: (xMm, yMm) => Boolean(engine && engine.isPointOnBoard(xMm, yMm)),
          onFallbackTo2D: (reason) => {
            viewMode = '2d';
            const btn = $('thView3dToggle');
            if (btn) btn.setAttribute('aria-pressed', 'false');
            const wrap = $('th3dWrap');
            if (wrap) wrap.hidden = true;
            if (reason && $('thReadout')) $('thReadout').textContent = reason;
            redraw();
          },
        })
      : null;

    function setViewMode(nextMode) {
      const want3d = nextMode === '3d';
      const btn = $('thView3dToggle');
      if (want3d && viewer3d) {
        const ok = viewer3d.setActive(true);
        viewMode = ok ? '3d' : '2d';
      } else {
        viewMode = '2d';
        if (viewer3d) viewer3d.setActive(false);
        const wrap = $('th3dWrap');
        if (wrap) wrap.hidden = true;
        redraw();
      }
      if (btn) btn.setAttribute('aria-pressed', String(viewMode === '3d'));
      return viewMode;
    }

    if ($('thView3dToggle')) {
      $('thView3dToggle').onclick = () => setViewMode(viewMode === '3d' ? '2d' : '3d');
    }

    function buildViewOptions() {
      const showTraces = !$('thTraces') || $('thTraces').checked;
      return {
        profile: 'standard',
        hideCopper: !showTraces,
        suppressRefText: true,
      };
    }

    function rectsOverlap(a, b, pad) {
      return (
        a[0] < b[0] + b[2] + pad &&
        a[0] + a[2] + pad > b[0] &&
        a[1] < b[1] + b[3] + pad &&
        a[1] + a[3] + pad > b[1]
      );
    }

    function describeHeatsink(d, row) {
      const spec = d && d.spec;
      if (!spec || !(Number(spec.heatsink_rth_c_per_w) > 0)) return null;
      if (typeof cb.getHeatsinkInfo === 'function') {
        return cb.getHeatsinkInfo(d, row);
      }
      const rth = Number(spec.heatsink_rth_c_per_w);
      const finDensity = Number(spec.heatsink_fin_density_per_cm) > 0 ? Number(spec.heatsink_fin_density_per_cm) : 4.0;
      const conductivity = Number(spec.heatsink_conductivity_w_per_mk) > 0 ? Number(spec.heatsink_conductivity_w_per_mk) : 200;
      const finHeightMm = Number(spec.heatsink_fin_height_mm) > 0 ? Number(spec.heatsink_fin_height_mm) : 6.0;
      const topW = Number.isFinite(row?.heat_to_top_w) ? Number(row.heat_to_top_w) : NaN;
      const totalW = Number.isFinite(row?.power_w) && row.power_w > 0 ? Number(row.power_w) : Number(spec.dissipation_w || 0);
      const ratioPct = Number.isFinite(topW) && totalW > 0 ? (topW / totalW) * 100 : NaN;
      return { rth, finDensity, conductivity, finHeightMm, topW, totalW, ratioPct };
    }

    function buildComponentHighlightsAndMeta(layer, theme) {
      const metaByRef = new Map();
      if (!scene || !Array.isArray(devices) || !devices.length) {
        return { compHighlights: [], metaByRef };
      }
      const rows = new Map((result?.devices || []).map(r => [r.refdes, r]));
      const visible = devices.filter(d =>
        d && engine._matchLayer(d.layer, layer) && (d.enabled || d.ref === selected),
      );

      const focusCol = style.modFocus || 'rgb(0, 229, 255)';
      const okCol = style.compHi || 'rgb(82, 232, 152)';
      const warnCol = (theme && theme.verdictWarn) || style.modWarn || 'rgb(250, 173, 20)';
      const failCol = (theme && theme.verdictFail) || style.modErr || 'rgb(255, 77, 79)';
      const compFillDefault = style.compHiFill || 'rgba(82, 232, 152, 0.16)';

      const compHighlights = visible.map(d => {
        const row = rows.get(d.ref) || null;
        const isSelected = d.ref === selected;
        const isHovered = d.ref === hoveredRef;
        const isActive = isSelected || isHovered;
        const sev = cb.severity?.(row) || 'warn';
        const statusCol = sev === 'fail' ? failCol : (sev === 'warn' ? warnCol : okCol);
        const color = isActive && sev === 'ok' ? focusCol : statusCol;
        const fillColor = sev === 'fail'
          ? 'rgba(255, 77, 79, 0.16)'
          : (sev === 'warn'
              ? 'rgba(250, 173, 20, 0.15)'
              : (isActive ? 'rgba(0, 229, 255, 0.16)' : compFillDefault));
        const hasTj = Number.isFinite(row?.junction_temp_c);
        const hasTb = Number.isFinite(row?.board_temp_c);
        const tempC = hasTj ? row.junction_temp_c : (hasTb ? row.board_temp_c : NaN);
        const hs = describeHeatsink(d, row);
        const hsTag = hs ? ' [散热片]' : '';
        const label = hasTj
          ? d.ref + ' Tj≈' + row.junction_temp_c.toFixed(1) + '°C' + hsTag
          : (hasTb ? d.ref + ' Tb ' + row.board_temp_c.toFixed(1) + '°C' + hsTag : d.ref + hsTag);
        const reg = row?.region;
        metaByRef.set(d.ref, { device: d, row, tempC, heatsink: hs });
        return {
          ref: d.ref,
          label,
          color,
          fillColor,
          textColor: color,
          active: isActive,
          priority: isSelected ? 200 : (isHovered ? 100 : (Number.isFinite(tempC) ? tempC : 0)),
          wMm: reg ? reg[2] : d.w,
          hMm: reg ? reg[3] : d.h,
          heatsink: hs,
        };
      });
      return { compHighlights, metaByRef };
    }

    function syncHitTargets(metaByRef) {
      hits = [];
      cachedBadgeRects = [];
      const boxes = typeof engine.getComponentHitboxes === 'function' ? engine.getComponentHitboxes() : [];
      for (let i = 0; i < boxes.length; i += 1) {
        const hb = boxes[i];
        if (hb?.badgeRect) cachedBadgeRects.push(hb.badgeRect);
        const meta = metaByRef.get(hb.ref);
        if (!meta) continue;
        hits.push({
          x: hb.cx,
          y: hb.cy,
          hw: hb.hw + 2,
          hh: hb.hh + 2,
          cx: hb.cx,
          cy: hb.cy,
          badgeRect: hb.badgeRect,
          courtyardRect: hb.courtyardRect,
          ref: hb.ref,
          tempC: meta.tempC,
          row: meta.row,
          device: meta.device,
          heatsink: meta.heatsink,
        });
      }
      for (let i = 0; i < boxes.length; i += 1) {
        const hb = boxes[i];
        const meta = metaByRef.get(hb.ref);
        if (!meta || !hb.badgeRect) continue;
        const [bx, by, tw, th] = hb.badgeRect;
        hits.push({
          x: bx + tw * 0.5,
          y: by + th * 0.5,
          hw: tw * 0.5 + 2,
          hh: th * 0.5 + 2,
          cx: hb.cx,
          cy: hb.cy,
          courtyardHw: hb.hw,
          courtyardHh: hb.hh,
          badgeRect: hb.badgeRect,
          courtyardRect: hb.courtyardRect,
          ref: hb.ref,
          tempC: meta.tempC,
          row: meta.row,
          device: meta.device,
          heatsink: meta.heatsink,
        });
      }
    }

    function draw() {
      frame = 0;
      invalidateCanvasRect();
      if (!isVisible()) return;
      const parent = canvas.parentElement;
      const rect = parent ? parent.getBoundingClientRect() : canvas.getBoundingClientRect();
      const cw = Math.floor(rect.width || canvas.clientWidth || 0);
      const ch = Math.floor(rect.height || canvas.clientHeight || 0);
      if (cw < 10 || ch < 10) return;
      const viewportResized = cw !== lastViewportW || ch !== lastViewportH;
      lastViewportW = cw;
      lastViewportH = ch;

      if (typeof state !== 'undefined' && state?.edaLayerColors) {
        engine.setLayerColors(state.edaLayerColors);
      }
      const theme = typeof getCanvasThemeTokens === 'function' ? getCanvasThemeTokens() : {};
      const layer = resolveLayer();
      const showTraces = !$('thTraces') || $('thTraces').checked;
      const showContours = Boolean($('thContours') && $('thContours').checked);
      const viewOptions = buildViewOptions();
      let metaByRef = new Map();
      let plot = null;
      let highlights = {};

      if (scene) {
        const built = buildComponentHighlightsAndMeta(layer, theme);
        metaByRef = built.metaByRef;
        const compHighlights = built.compHighlights.slice();
        const copperNets = [];
        if (searchHighlight) {
          if (searchHighlight.kind === 'component') {
            const ref = String(searchHighlight.name || '').trim();
            if (ref) {
              const idx = compHighlights.findIndex((c) => c && c.ref === ref);
              if (idx >= 0) {
                compHighlights[idx] = Object.assign({}, compHighlights[idx], { active: true });
              } else {
                compHighlights.push({
                  ref,
                  label: ref,
                  color: null,
                  fillColor: '',
                  textColor: null,
                  active: true,
                  priority: 10,
                  wMm: null,
                  hMm: null,
                  heatsink: null,
                });
              }
            }
          } else if (searchHighlight.kind === 'net') {
            const net = String(searchHighlight.name || '').trim();
            if (net) copperNets.push(net);
          }
        }
        highlights = { components: compHighlights, copperNets };
        if (field && result) {
          if (!cachedHm || cachedHmField !== field || cachedHmLayer !== (layer || '')) {
            cachedHmField = field;
            cachedHmLayer = layer || '';
            cachedHm = {
              layer: layer || '',
              nx: result.nx,
              ny: result.ny,
              dx_mm: result.dx_mm,
              dy_mm: result.dx_mm,
              origin_mm: result.origin_mm,
            };
          }
          cachedHm.logScale = scaleLog;
          cachedHm.scrubbing = scrubbing;
          plot = {
            hm: cachedHm,
            mode: 'temp_c',
            maskMode: 'outline',
            fieldArr: field.temp_c,
            vmin: texLow,
            vmax: texHigh,
            unit: '°C',
            visible: true,
            opacity: overlayOpacity,
            contours: showContours,
            colorRamp: overlayRamp || undefined,
          };
        }
      }

      const rendered = renderPcbViewport(canvas, {
        scene,
        layer,
        plot,
        theme,
        highlights,
        target: null,
        viewOptions,
      });
      if (probeReadoutDirty) {
        probeReadoutDirty = false;
        syncThermalProbeReadout();
      } else if (viewportResized && sectionDrawer && sectionDrawer.isOpen()) {
        sectionDrawer.draw();
      }
      if (!rendered || !scene) {
        hits = [];
        return;
      }
      syncHitTargets(metaByRef);
    }

    function syncThermalProbeReadout() {
      if (!engine) return false;
      const sampleFn = (xMm, yMm, pt) => {
        if (!field || !engine.isPointOnBoard(xMm, yMm)) {
          return { value: null, unit: '°C', onCopper: false };
        }
        const v = sampleBoardTemp(xMm, yMm, pt ? { layer: pt.layer, layerIndex: pt.layerIndex } : null);
        return { value: Number.isFinite(v) ? v : null, unit: '°C', onCopper: true };
      };
      const meas = typeof engine.getProbeMeasurement === 'function'
        ? engine.getProbeMeasurement({ unit: '°C', sampleFn })
        : null;
      const pinMeas = typeof engine.getProbePinMeasurements === 'function'
        ? engine.getProbePinMeasurements({ unit: '°C', sampleFn })
        : [];
      if (sectionDrawer) {
        sectionDrawer.update({
          result,
          activeLayer: resolveLayer() || '',
          measurement: meas,
          pins: pinMeas,
          scaleLow,
          scaleHigh,
          colorRamp: overlayRamp,
        });
      }
      if (typeof renderProbeFooter !== 'function') return false;
      return renderProbeFooter({
        container: $('thProbeReadout'),
        metricsEl: $('thProbeMetrics'),
        hoverEl: $('thReadout'),
        measurement: meas,
        variant: 'thermal',
      });
    }

    function redraw() {
      if (!isVisible()) return;
      if (!frame) frame = requestAnimationFrame(draw);
    }

    function fit() {
      if (!isVisible()) return;
      const rect = canvas.parentElement ? canvas.parentElement.getBoundingClientRect() : null;
      const cw = rect ? rect.width : canvas.clientWidth;
      const ch = rect ? rect.height : canvas.clientHeight;
      if (cw >= 10 && ch >= 10) {
        engine.setViewOptions(buildViewOptions());
        engine.pushCameraHistory?.();
        engine.resetView(cw, ch);
        engine.pushCameraHistory?.();
      } else {
        engine.cam.isFitted = true;
      }
      redraw();
    }

    const point = ev => {
      const r = cachedCanvasRect || (cachedCanvasRect = canvas.getBoundingClientRect());
      const cw = engine.viewport.width || canvas.clientWidth || r.width || 1;
      const ch = engine.viewport.height || canvas.clientHeight || r.height || 1;
      return [
        r.width > 0 ? (ev.clientX - r.left) * cw / r.width : 0,
        r.height > 0 ? (ev.clientY - r.top) * ch / r.height : 0,
      ];
    };

    function targetAt(x, y) {
      for (let i = hits.length - 1; i >= 0; i--) {
        const t = hits[i];
        if (Math.abs(x - t.x) <= t.hw && Math.abs(y - t.y) <= t.hh) return t;
      }
    }

    function showTooltip(lines, px, py, cw, ch, activeHit) {
      const tip = $('thTip');
      if (!tip) return;
      const parts = Array.isArray(lines) ? lines.filter(Boolean) : [lines].filter(Boolean);
      if (!parts.length) {
        hideTooltip();
        return;
      }
      const sig = parts.join('\n');
      const contentChanged = sig !== lastTipSig;
      if (contentChanged) {
        tip.innerHTML = parts.map((text, idx) =>
          '<div class="' + (idx === 0 ? 'th-tip-main' : 'th-tip-sub') + '">' + escapeHtml(String(text)) + '</div>'
        ).join('');
        lastTipSig = sig;
        tipWidth = 0;
        tipHeight = 0;
      }
      if (tip.hidden) tip.hidden = false;
      const rBand = (cw >= 120 && ch >= 80) ? 20 : 4;
      const rightEdge = cw - 4;
      if (!(tipWidth > 0 && tipHeight > 0)) {
        tipWidth = tip.offsetWidth || 180;
        tipHeight = tip.offsetHeight || 26;
      }
      const tw = tipWidth;
      const th = tipHeight;
      const badgeRects = cachedBadgeRects;

      const candidates = [
        [px + 14, py + 18],
      ];
      if (activeHit) {
        const cr = activeHit.courtyardRect;
        const br = activeHit.badgeRect;
        if (cr) {
          candidates.push([px + 14, Math.max(py + 18, cr[1] + cr[3] + 8)]);
          const maxRight = Math.max(cr[0] + cr[2], br ? br[0] + br[2] : 0);
          const minLeft = Math.min(cr[0], br ? br[0] : cr[0]);
          candidates.push([maxRight + 10, py + 8]);
          candidates.push([minLeft - tw - 10, py + 8]);
        }
        if (br) {
          candidates.push([br[0], br[1] - th - 10]);
        }
      }
      candidates.push(
        [px - tw - 14, py + 18],
        [px + 14, py - th - 14],
        [px - tw - 14, py - th - 14],
        [px + 16, py + 32],
      );

      const minX = rBand + 4;
      const minY = rBand + 4;
      const maxX = Math.max(minX, rightEdge - tw);
      const maxY = Math.max(minY, ch - th - 4);
      let best = null;
      let bestPenalty = Infinity;
      for (let i = 0; i < candidates.length; i += 1) {
        const [rx, ry] = candidates[i];
        const lx = clamp(Math.round(rx), minX, maxX);
        const ty = clamp(Math.round(ry), minY, maxY);
        const cand = [lx, ty, tw, th];
        let penalty = i * 0.5 + Math.hypot(lx - rx, ty - ry) * 0.25;
        if (px >= lx - 4 && px <= lx + tw + 4 && py >= ty - 4 && py <= ty + th + 4) {
          penalty += 300;
        }
        for (let j = 0; j < badgeRects.length; j += 1) {
          if (rectsOverlap(cand, badgeRects[j], 6)) {
            penalty += 500;
          }
        }
        if (penalty < bestPenalty) {
          bestPenalty = penalty;
          best = [lx, ty];
          if (penalty < 1) break;
        }
      }
      const [fx, fy] = best || [clamp(Math.round(px + 14), minX, maxX), clamp(Math.round(py + 18), minY, maxY)];
      if (fx !== lastTipLeft) {
        tip.style.left = fx + 'px';
        lastTipLeft = fx;
      }
      if (fy !== lastTipTop) {
        tip.style.top = fy + 'px';
        lastTipTop = fy;
      }
    }

    function leave(keepExternal = true) {
      if (moveFrame) {
        cancelAnimationFrame(moveFrame);
        moveFrame = 0;
      }
      pendingMove = null;
      invalidateCanvasRect();
      hideTooltip();
      const clearedCursor = Boolean(engine && typeof engine.setProbeCursor === 'function' && engine.setProbeCursor(null));
      if (clearedCursor) {
        markProbeReadoutDirty();
        redraw();
      }
      const readout = $('thReadout');
      if (readout && !(engine && typeof engine.hasProbe === 'function' && engine.hasProbe())) {
        readout.textContent = IDLE_HINT;
      }
      if (hoveredRef !== null) {
        hoveredRef = null;
        redraw();
      }
      if (keepExternal && externalHoverTemp !== null && Number.isFinite(externalHoverTemp)) {
        paintPointer(externalHoverTemp);
      } else {
        paintPointer(NaN);
      }
    }

    function handleThermalAction(action) {
      if (!isVisible()) return;
      if (action === 'toggle_probe') {
        if (typeof syncProbeUiState === 'function') syncProbeUiState(engine);
        markProbeReadoutDirty();
        redraw();
        return;
      }
      if (action === 'open_search') {
        if (searchCtrl) searchCtrl.open();
        return;
      }
      if (action === 'clear_selection') {
        searchHighlight = null;
        if ($('thTip')) $('thTip').hidden = true;
        if (engine && typeof engine.hasProbe === 'function' && engine.hasProbe()) {
          engine.clearProbe();
          markProbeReadoutDirty();
          if ($('thReadout')) $('thReadout').textContent = IDLE_HINT;
          redraw();
        } else if (engine && typeof engine.isProbeMode === 'function' && engine.isProbeMode()) {
          engine.setInteractionMode('select');
          if (typeof syncProbeUiState === 'function') syncProbeUiState(engine);
          redraw();
        }
        if (typeof cb.onClear === 'function') cb.onClear();
        return;
      }
      if (action === 'prev_layer' || action === 'next_layer') {
        if (typeof cb.onCycleLayer === 'function') cb.onCycleLayer(action === 'next_layer' ? 1 : -1);
        return;
      }
      if (action === 'prev_finding' || action === 'next_finding') {
        if (typeof cb.onCycleDevice === 'function') cb.onCycleDevice(action === 'next_finding' ? 1 : -1);
      }
    }

    function handleThermalDblClick(info) {
      if (!isVisible() || !scene || !info) return;
      if (engine && typeof engine.isProbeMode === 'function' && engine.isProbeMode()) return;
      const hit = targetAt(info.px, info.py);
      const xMm = hit && Number.isFinite(hit.device?.x) ? Number(hit.device.x) : info.xMm;
      const yMm = hit && Number.isFinite(hit.device?.y) ? Number(hit.device.y) : info.yMm;
      if (hit) select(hit.ref);
      if (typeof locateInEda === 'function' && Number.isFinite(xMm) && Number.isFinite(yMm)) {
        const netName = $('railSelect')?.value || '';
        const refdes = hit ? hit.ref : null;
        locateInEda(netName, refdes, xMm * MIL_PER_MM, yMm * MIL_PER_MM, {
          targetId: refdes ? ('thermal_' + refdes) : 'thermal_canvas_dblclick',
          layer: resolveLayer() || '',
          xMm,
          yMm,
          label: refdes ? ('发热器件 ' + refdes) : '发热画布定位',
        });
      }
    }

    // Bind the exact same PcbCanvasEngine viewport interactions as the voltage-drop panel
    // (K = fit_view, Escape = clear_selection, mouse pan/zoom/history, ResizeObserver, Bus).
    const disposeViewport = bindPcbViewport(canvas, redraw, handleThermalDblClick, handleThermalAction);
    let offTheme = null;
    let disposed = false;
    function dispose() {
      if (disposed) return;
      disposed = true;
      if (frame) {
        cancelAnimationFrame(frame);
        frame = 0;
      }
      if (moveFrame) {
        cancelAnimationFrame(moveFrame);
        moveFrame = 0;
      }
      pendingMove = null;
      scrubbing = false;
      if (cachedHm) cachedHm.scrubbing = false;
      if (typeof offTheme === 'function') {
        offTheme();
        offTheme = null;
      }
      if (typeof disposeViewport === 'function') disposeViewport();
      if (searchCtrl && typeof searchCtrl.destroy === 'function') searchCtrl.destroy();
      if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
        window.removeEventListener('resize', handleWindowResize);
        window.removeEventListener('scroll', invalidateCanvasRect, { capture: true });
        window.removeEventListener('pagehide', dispose);
      }
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('pagehide', dispose);
    }

    function processMouseMove(ev) {
      if (!scene || !isVisible()) return;
      if (ev.buttons) {
        hideTooltip();
        return;
      }
      const [px, py] = point(ev);
      if (engine && typeof engine.isProbeMode === 'function' && engine.isProbeMode()) {
        if ($('thTip')) $('thTip').hidden = true;
        if (hoveredRef !== null) hoveredRef = null;
        canvas.style.cursor = 'crosshair';
        const resolved = engine.resolveProbePoint(px, py);
        engine.setProbeCursor(resolved.xMm, resolved.yMm, resolved);
        const onBoard = engine.isPointOnBoard(resolved.xMm, resolved.yMm);
        const val = field && onBoard ? sampleBoardTemp(resolved.xMm, resolved.yMm) : NaN;
        paintPointer(val);
        if (engine.hasProbe()) {
          markProbeReadoutDirty();
        } else {
          const readout = $('thReadout');
          if (readout) {
            const valText = Number.isFinite(val) ? ('Tb ' + val.toFixed(1) + ' °C · 单击固定 A 点') : 'N/A · 单击固定 A 点';
            showReading(readout, resolved.xMm, resolved.yMm, valText);
          }
        }
        redraw();
        return;
      }
      const cw = engine.viewport.width || canvas.clientWidth || 640;
      const ch = engine.viewport.height || canvas.clientHeight || 420;
      const inRuler = cw >= 120 && ch >= 80 && (px < 18 || py < 18);
      const hit = inRuler ? null : targetAt(px, py);
      const nextHover = hit ? hit.ref : null;
      if (nextHover !== hoveredRef) {
        hoveredRef = nextHover;
        redraw();
      }
      const nextCursor = hit ? 'pointer' : 'crosshair';
      if (nextCursor !== lastCursor) {
        canvas.style.cursor = nextCursor;
        lastCursor = nextCursor;
      }

      const [qx, qy] = engine.screenToWorld(px, py);
      const readout = $('thReadout');

      if (hit) {
        const localTb = field ? sampleBoardTemp(qx, qy) : NaN;
        const devTemp = Number.isFinite(hit.tempC) ? hit.tempC : localTb;
        paintPointer(devTemp);
        const row = hit.row;
        const hs = hit.heatsink;
        const hasTj = Number.isFinite(row?.junction_temp_c);
        const hasTb = Number.isFinite(row?.board_temp_c);
        if (readout) {
          showReading(readout, qx, qy, hit.ref +
            (hasTj ? '  估算结温 ' + row.junction_temp_c.toFixed(1) + ' °C'
              : (hasTb ? '  板温 ' + row.board_temp_c.toFixed(1) + ' °C' : '')));
        }
        const tipLines = [];
        if (hasTj || hasTb) {
          if (hasTb) tipLines.push(hit.ref+' · 附近'+boardReading(row.board_temp_c));
          if (hasTj) tipLines.push((hasTb?'':hit.ref+' · ')+'估算结温 '+row.junction_temp_c.toFixed(1)+' °C');
        } else {
          tipLines.push(hit.ref + (hit.device?.name ? ' · ' + hit.device.name : ''));
        }
        if (Number.isFinite(row?.selected_temp_c)) {
          tipLines.push('器件读数取最细网格 · 所选网格' + (hasTj ? '结温 ' : '板温 ') + row.selected_temp_c.toFixed(1) + ' °C');
        }
        if (hs) {
          tipLines.push(
            '散热片 · 鳍片密度 ' + hs.finDensity.toFixed(1) + ' 片/cm · 热导率 ' + hs.conductivity.toFixed(0) + ' W/(m·K)'
          );
          tipLines.push(
            '热阻 ' + hs.rth.toFixed(1) + ' K/W' +
            (Number.isFinite(hs.topW)
              ? ' · 散热率 ' + (Number.isFinite(hs.ratioPct) ? hs.ratioPct.toFixed(1) + '% (' + hs.topW.toFixed(3) + ' W)' : hs.topW.toFixed(3) + ' W')
              : ' · 鳍高 ' + hs.finHeightMm.toFixed(1) + ' mm')
          );
        }
        if (tipLines.length) {
          showTooltip(tipLines, px, py, cw, ch, hit);
        } else {
          hideTooltip();
        }
        return;
      }

      if (!inRuler && engine.isPointOnBoard(qx, qy)) {
        if (field) {
          const stack = sampleBoardStack(qx, qy);
          const value = stack.activeTemp;
          if (Number.isFinite(value)) {
            const zText = formatZStackReadout(stack);
            if (readout) {
              showReading(readout, qx, qy, zText || ('Tb ' + value.toFixed(1) + ' °C'));
            }
            paintPointer(value);
            const tipLines = [boardReading(value)];
            if (stack.layers.length >= 2 && zText) {
              tipLines.push('Z向叠层 · ' + zText);
            }
            showTooltip(tipLines, px, py, cw, ch, null);
            return;
          }
        }
        if (readout) {
          readout.textContent = 'X ' + qx.toFixed(2) + '  Y ' + qy.toFixed(2) + ' mm';
        }
        hideTooltip();
        paintPointer(externalHoverTemp !== null && Number.isFinite(externalHoverTemp) ? externalHoverTemp : NaN);
        return;
      }

      hideTooltip();
      if (readout) readout.textContent = IDLE_HINT;
      paintPointer(externalHoverTemp !== null && Number.isFinite(externalHoverTemp) ? externalHoverTemp : NaN);
    }

    canvas.addEventListener('mouseenter', invalidateCanvasRect);
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      window.addEventListener('resize', handleWindowResize, { passive: true });
      window.addEventListener('scroll', invalidateCanvasRect, { passive: true, capture: true });
    }

    canvas.addEventListener('mousemove', ev => {
      if (!scene || !isVisible()) return;
      if (ev.buttons) {
        if (moveFrame) {
          cancelAnimationFrame(moveFrame);
          moveFrame = 0;
        }
        pendingMove = null;
        hideTooltip();
        return;
      }
      pendingMove = { clientX: ev.clientX, clientY: ev.clientY, buttons: ev.buttons };
      if (!moveFrame) {
        moveFrame = requestAnimationFrame(() => {
          moveFrame = 0;
          const next = pendingMove;
          pendingMove = null;
          if (next) processMouseMove(next);
        });
      }
    });

    canvas.addEventListener('mouseleave', () => leave(true));

    canvas.addEventListener('click', ev => {
      if (!scene || !isVisible()) return;
      if (typeof engine.wasRecentDrag === 'function' && engine.wasRecentDrag()) return;
      if (engine && typeof engine.isProbeMode === 'function' && engine.isProbeMode()) {
        const [px, py] = point(ev);
        const resolved = engine.resolveProbePoint(px, py);
        engine.setProbePoint(resolved.xMm, resolved.yMm, resolved);
        markProbeReadoutDirty();
        redraw();
        return;
      }
      const ctrl = typeof getCanvasControls === 'function' ? getCanvasControls() : { leftClick: 'select' };
      if (ctrl.leftClick === 'none') return;
      if (ctrl.leftClick === 'fit_view') {
        fit();
        return;
      }
      if (ctrl.leftClick === 'clear_selection') {
        handleThermalAction('clear_selection');
        return;
      }
      const [px, py] = point(ev);
      const hit = targetAt(px, py);
      if (ctrl.leftClick === 'locate_eda') {
        const [xMm, yMm] = engine.screenToWorld(px, py);
        handleThermalDblClick({ px, py, xMm, yMm, event: ev });
        return;
      }
      if (hit) select(hit.ref);
    });

    if ($('thFit')) $('thFit').onclick = fit;
    if ($('thSearch')) {
      $('thSearch').onclick = () => {
        if (searchCtrl) searchCtrl.toggle();
      };
    }
    if ($('thProbe')) {
      $('thProbe').onclick = () => {
        if (!engine || typeof engine.toggleProbeMode !== 'function') return;
        engine.toggleProbeMode();
        if (typeof syncProbeUiState === 'function') syncProbeUiState(engine);
        if (!engine.isProbeMode()) markProbeReadoutDirty();
        redraw();
      };
    }
    if ($('btnThPinProbe')) {
      $('btnThPinProbe').onclick = () => {
        if (!engine || typeof engine.getProbeState !== 'function' || typeof engine.addProbePin !== 'function') return;
        const ps = engine.getProbeState();
        if (ps.a) engine.addProbePin(ps.a.xMm, ps.a.yMm, ps.a);
        if (ps.b) engine.addProbePin(ps.b.xMm, ps.b.yMm, ps.b);
        probeReadoutDirty = false;
        syncThermalProbeReadout();
        if (sectionDrawer && !sectionDrawer.isOpen()) sectionDrawer.setOpen(true);
        redraw();
      };
    }
    if ($('btnThProbeCopy')) {
      $('btnThProbeCopy').onclick = async () => {
        const btn = $('btnThProbeCopy');
        const box = $('thProbeReadout');
        const text = box && box.dataset ? (box.dataset.copyText || '') : '';
        if (!text) return;
        const ok = typeof copyTextToClipboard === 'function'
          ? await copyTextToClipboard(text, { skipWatermark: true })
          : false;
        if (btn && ok) {
          const orig = btn.textContent;
          btn.textContent = '已复制';
          setTimeout(() => { if (btn.textContent === '已复制') btn.textContent = orig; }, 1400);
        }
      };
    }
    if ($('btnThProbeClear')) {
      $('btnThProbeClear').onclick = () => {
        if (engine && typeof engine.clearProbe === 'function') engine.clearProbe();
        markProbeReadoutDirty();
        if ($('thReadout')) $('thReadout').textContent = IDLE_HINT;
        redraw();
      };
    }
    if ($('thContours')) $('thContours').onchange = redraw;
    if ($('thTraces')) $('thTraces').onchange = () => {
      syncScaleRange();
      markProbeReadoutDirty();
      redraw();
    };
    if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
      offTheme = Bus.on('theme', () => {
        if (sectionDrawer && typeof sectionDrawer.invalidateTheme === 'function') {
          sectionDrawer.invalidateTheme();
        }
        markProbeReadoutDirty();
        redraw();
      });
    }

    return {
      fit,
      sampleBoardTemp,
      sampleBoardStack,
      sectionDrawer,
      viewer3d,
      setViewMode,
      getViewMode: () => viewMode,
      getExportContext() {
        return {
          canvas,
          hasField: Boolean(field && result),
          scaleLow,
          scaleHigh,
          scaleLog,
          colorRamp: overlayRamp,
          layerName: resolveLayer(),
        };
      },
      setHoverTemp(tempC) {
        const num = (tempC === null || tempC === undefined || tempC === '' || typeof tempC === 'boolean')
          ? NaN
          : Number(tempC);
        externalHoverTemp = Number.isFinite(num) ? num : null;
        paintPointer(externalHoverTemp !== null ? externalHoverTemp : NaN);
      },
      update(board, data, side, items, ref, opts) {
        const nextBoard = board || null;
        const boardChanged = scene !== nextBoard;
        scene = nextBoard;
        result = data || null;
        scrubbing = Boolean(opts && opts.scrubbing);
        const layers = Array.isArray(scene?.layers) ? scene.layers : [];
        const layerCount = layers.length;
        face = (Number.isInteger(side) && side >= 0 && (!layerCount || side < layerCount))
          ? side
          : (side ? Math.max(0, layerCount - 1) : 0);
        devices = Array.isArray(items) ? items : [];
        selected = ref || null;
        const fields = Array.isArray(result?.fields) ? result.fields : null;
        const targetLayerName = layers[face]?.name || '';
        if (fields && fields.length) {
          const hasNamedFields = fields.some(f => f && typeof f.layer === 'string' && f.layer.trim());
          const byName = targetLayerName
            ? fields.find(f => f && (f.layer === targetLayerName || (f.layer && engine._matchLayer(f.layer, targetLayerName))))
            : null;
          if (byName) {
            field = byName;
          } else if (!targetLayerName || !hasNamedFields) {
            field = fields[face] || (face === 0 ? fields[0] : null);
          } else if (face > 0 && layerCount >= 2 && face === layerCount - 1 && fields.length >= 2) {
            field = fields[fields.length - 1];
          } else {
            field = face === 0 ? fields[0] : null;
          }
        } else {
          field = null;
        }

        if (boardChanged) {
          hits = [];
          hoveredRef = null;
          if (engine && typeof engine.clearProbePins === 'function') {
            engine.clearProbePins();
          }
        }
        if (!field) {
          externalHoverTemp = null;
          cachedHm = null;
          cachedHmField = null;
        }
        const scaleEl = $('thScale');
        if (scaleEl) {
          scaleEl.hidden = !field;
          if (!field) {
            scaleEl.classList.remove('has-overflow');
            delete scaleEl.dataset.overflow;
          }
        }
        if (field) {
          syncScaleRange();
        }
        if (boardChanged || !field) {
          if (engine && typeof engine.clearProbe === 'function') {
            engine.clearProbe();
          }
          probeReadoutDirty = false;
          syncThermalProbeReadout();
        } else {
          markProbeReadoutDirty();
        }
        if (moveFrame) {
          cancelAnimationFrame(moveFrame);
          moveFrame = 0;
        }
        pendingMove = null;
        invalidateCanvasRect();
        hideTooltip();
        if ($('thReadout') && !(engine && typeof engine.hasProbe === 'function' && engine.hasProbe())) {
          $('thReadout').textContent = IDLE_HINT;
        }
        paintPointer(externalHoverTemp !== null ? externalHoverTemp : NaN);
        if (frame) {
          cancelAnimationFrame(frame);
          frame = 0;
        }
        if (viewer3d) {
          viewer3d.update({
            result,
            scaleLow,
            scaleHigh,
            colorRamp: overlayRamp,
            isPointOnBoard: (xMm, yMm) => Boolean(engine && engine.isPointOnBoard(xMm, yMm)),
          });
        }
        draw();
      },
      dispose() {
        if (viewer3d) viewer3d.dispose();
        dispose();
      },
    };
  }
