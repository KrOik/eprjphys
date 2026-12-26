  // Shares the same PcbCanvasEngine viewport & interaction pipeline as the voltage-drop panel.
  function createThermalCanvas(select, hooks) {
    const canvas = $('thCanvas');
    const engine = getPcbCanvasEngine();
    const cb = hooks || {};
    const stops = PcbCanvasEngine.PHYSICS_HEAT_STOPS || [
      [68, 104, 214], [98, 88, 216], [134, 72, 206], [168, 62, 180],
      [198, 62, 142], [224, 78, 102], [242, 112, 64], [250, 168, 48], [254, 244, 152],
    ];
    /** @type {Partial<typeof PcbCanvasEngine.SUBSTRATE_STYLE>} */
    const style = PcbCanvasEngine.SUBSTRATE_STYLE || {};
    const verticalGrad = 'linear-gradient(to top,' + stops.map(c => 'rgb(' + c.join(',') + ')').join(',') + ')';
    const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
    const IDLE_HINT = '滚轮缩放 · 拖动平移 · K 适配居中 · 单击选器件，双击在嘉立创 EDA 中定位';

    function paintScaleGradient() {
      const scaleEl = $('thScale');
      const barEl = $('thScaleBar') || scaleEl;
      if (barEl) barEl.style.background = verticalGrad;
      if (scaleEl && barEl !== scaleEl) scaleEl.style.background = '';
    }
    paintScaleGradient();

    let scene = null, result = null, field = null, face = 0, devices = [], selected = null;
    let scaleLow = 25, scaleHigh = 26, texLow = 25, texHigh = 26;
    let cachedHm = null, cachedHmField = null, cachedHmLayer = '';
    let frame = 0, hits = [], hoveredRef = null, externalHoverTemp = null;

    function isVisible() {
      return Boolean(canvas && canvas.offsetParent !== null);
    }

    function resolveLayer() {
      if (field?.layer) return field.layer;
      const layers = Array.isArray(scene?.layers) ? scene.layers : [];
      if (!layers.length) return null;
      return layers[face ? layers.length - 1 : 0]?.name || layers[0]?.name || null;
    }

    function syncScaleRange() {
      if (!field || !result) return;
      const fMin = Number.isFinite(result.min_temp_c) ? result.min_temp_c : 25;
      let fMax = Number.isFinite(result.peak_temp_c) ? result.peak_temp_c : fMin + 0.2;
      for (const r of result.devices || []) {
        if (Number.isFinite(r?.board_temp_c) && r.board_temp_c > fMax) fMax = r.board_temp_c;
      }
      scaleLow = fMin;
      scaleHigh = Math.max(scaleLow + 0.2, fMax);
      texLow = scaleLow;
      texHigh = scaleHigh;

      const ticksEl = $('thTicks');
      if (ticksEl) {
        ticksEl.innerHTML = Array.from({ length: 5 }, (_, i) => {
          const val = scaleHigh - (scaleHigh - scaleLow) * (i / 4);
          return '<span title="' + val.toFixed(1) + ' °C">' + val.toFixed(1) + '</span>';
        }).join('');
      }
    }

    function paintPointer(tempC) {
      const pointer = $('thPointer');
      if (!pointer) return;
      if (!field || !Number.isFinite(tempC)) {
        pointer.hidden = true;
        return;
      }
      const span = Math.max(0.1, scaleHigh - scaleLow);
      const norm = clamp((tempC - scaleLow) / span, 0, 1);
      const pct = (1 - norm) * 100;
      pointer.style.left = '';
      pointer.style.top = pct.toFixed(2) + '%';
      pointer.dataset.temp = tempC.toFixed(1) + ' °C';
      pointer.hidden = false;
    }

    function sampleBoardTemp(xMm, yMm) {
      if (!field || !result || !Array.isArray(result.origin_mm) || !(result.dx_mm > 0)) return NaN;
      const [ox, oy] = result.origin_mm;
      const dx = result.dx_mm;
      return PcbCanvasEngine.sampleScalar(
        field.temp_c,
        result.nx,
        result.ny,
        (xMm - ox) / dx - 0.5,
        (yMm - oy) / dx - 0.5,
      );
    }

    function measureRightReserve(cw) {
      if (cw <= 280) return 22;
      const scaleEl = $('thScale');
      if (scaleEl && !scaleEl.hidden && scaleEl.offsetWidth > 0) {
        const parent = canvas.parentElement || canvas;
        const pRect = typeof parent.getBoundingClientRect === 'function' ? parent.getBoundingClientRect() : null;
        const sRect = typeof scaleEl.getBoundingClientRect === 'function' ? scaleEl.getBoundingClientRect() : null;
        const fromRight = (pRect && sRect && pRect.width > 0 && sRect.width > 0)
          ? Math.ceil((pRect.right - sRect.left) * (cw / pRect.width))
          : (scaleEl.offsetWidth + 14);
        return clamp(fromRight + 22, 86, 132);
      }
      return 84;
    }

    function buildViewOptions(cw) {
      const showTraces = !$('thTraces') || $('thTraces').checked;
      return {
        profile: 'standard',
        hideCopper: !showTraces,
        suppressRefText: true,
        rightInsetPx: measureRightReserve(cw || canvas.clientWidth || 640),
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
          ? d.ref + ' ' + row.junction_temp_c.toFixed(1) + '°C' + hsTag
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
      const boxes = typeof engine.getComponentHitboxes === 'function' ? engine.getComponentHitboxes() : [];
      for (let i = 0; i < boxes.length; i += 1) {
        const hb = boxes[i];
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
      if (!isVisible()) return;
      const parent = canvas.parentElement;
      const rect = parent ? parent.getBoundingClientRect() : canvas.getBoundingClientRect();
      const cw = Math.floor(rect.width || canvas.clientWidth || 0);
      const ch = Math.floor(rect.height || canvas.clientHeight || 0);
      if (cw < 10 || ch < 10) return;

      if (typeof state !== 'undefined' && state?.edaLayerColors) {
        engine.setLayerColors(state.edaLayerColors);
      }
      const theme = typeof getCanvasThemeTokens === 'function' ? getCanvasThemeTokens() : {};
      const layer = resolveLayer();
      const showTraces = !$('thTraces') || $('thTraces').checked;
      const showContours = Boolean($('thContours') && $('thContours').checked);
      const viewOptions = buildViewOptions(cw);
      let metaByRef = new Map();
      let plot = null;
      let highlights = {};

      if (scene) {
        const built = buildComponentHighlightsAndMeta(layer, theme);
        metaByRef = built.metaByRef;
        highlights = { components: built.compHighlights };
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
          plot = {
            hm: cachedHm,
            mode: 'temp_c',
            maskMode: 'outline',
            fieldArr: field.temp_c,
            vmin: texLow,
            vmax: texHigh,
            unit: '°C',
            visible: true,
            opacity: showTraces ? 0.78 : 0.94,
            contours: showContours,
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
      if (!rendered || !scene) {
        hits = [];
        return;
      }
      syncHitTargets(metaByRef);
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
        engine.setViewOptions(buildViewOptions(cw));
        engine.pushCameraHistory?.();
        engine.resetView(cw, ch);
        engine.pushCameraHistory?.();
      } else {
        engine.cam.isFitted = true;
      }
      redraw();
    }

    const point = ev => {
      const r = canvas.getBoundingClientRect();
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
        tip.hidden = true;
        return;
      }
      tip.innerHTML = parts.map((text, idx) =>
        '<div class="' + (idx === 0 ? 'th-tip-main' : 'th-tip-sub') + '">' + escapeHtml(String(text)) + '</div>'
      ).join('');
      tip.hidden = false;
      const rBand = (cw >= 120 && ch >= 80) ? 20 : 4;
      const rightEdge = Math.max(rBand + 80, cw - measureRightReserve(cw) + 10);
      const tw = tip.offsetWidth || 180;
      const th = tip.offsetHeight || 26;
      const boxes = typeof engine.getComponentHitboxes === 'function' ? engine.getComponentHitboxes() : [];
      const badgeRects = [];
      for (let i = 0; i < boxes.length; i += 1) {
        if (boxes[i]?.badgeRect) badgeRects.push(boxes[i].badgeRect);
      }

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
      tip.style.left = fx + 'px';
      tip.style.top = fy + 'px';
    }

    function leave(keepExternal = true) {
      const tip = $('thTip');
      if (tip) tip.hidden = true;
      const readout = $('thReadout');
      if (readout) readout.textContent = IDLE_HINT;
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
      if (action === 'clear_selection') {
        if ($('thTip')) $('thTip').hidden = true;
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
    bindPcbViewport(canvas, redraw, handleThermalDblClick, handleThermalAction);

    canvas.addEventListener('mousemove', ev => {
      if (!scene || !isVisible()) return;
      if (ev.buttons) {
        if ($('thTip')) $('thTip').hidden = true;
        return;
      }
      const [px, py] = point(ev);
      const cw = engine.viewport.width || canvas.clientWidth || 640;
      const ch = engine.viewport.height || canvas.clientHeight || 420;
      const inRuler = cw >= 120 && ch >= 80 && (px < 18 || py < 18);
      const hit = inRuler ? null : targetAt(px, py);
      const nextHover = hit ? hit.ref : null;
      if (nextHover !== hoveredRef) {
        hoveredRef = nextHover;
        draw();
      }
      canvas.style.cursor = hit ? 'pointer' : 'crosshair';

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
        const hsReadout = hs
          ? '  ·  散热器片 ' + hs.finDensity.toFixed(1) + ' 片/cm · 热导率 ' + hs.conductivity.toFixed(0) + ' W/(m·K) · 热阻 ' + hs.rth.toFixed(1) + ' K/W' +
            (Number.isFinite(hs.ratioPct) ? ' · 散热率 ' + hs.ratioPct.toFixed(1) + '%' : '')
          : '';
        if (readout) {
          readout.textContent = 'X ' + qx.toFixed(2) + '  Y ' + qy.toFixed(2) + ' mm  ·  ' + hit.ref +
            (hasTj ? '  Tj ' + row.junction_temp_c.toFixed(1) + ' °C'
              : (hasTb ? '  Tb ' + row.board_temp_c.toFixed(1) + ' °C' : '')) + hsReadout;
        }
        const tipLines = [];
        if (hasTj || hasTb) {
          tipLines.push(hasTj
            ? hit.ref + ' · 结温 ' + row.junction_temp_c.toFixed(1) + ' °C' +
              (hasTb ? ' (板温 ' + row.board_temp_c.toFixed(1) + ' °C)' : '')
            : hit.ref + ' · 板温 ' + row.board_temp_c.toFixed(1) + ' °C');
        } else {
          tipLines.push(hit.ref + (hit.device?.name ? ' · ' + hit.device.name : ''));
        }
        if (Number.isFinite(row?.selected_temp_c)) {
          tipLines.push('器件读数取最细网格 · 所选网格' + (hasTj ? '结温 ' : '板温 ') + row.selected_temp_c.toFixed(1) + ' °C');
        }
        if (hs) {
          tipLines.push(
            '散热器片 · 片密度 ' + hs.finDensity.toFixed(1) + ' 片/cm · 热导率 ' + hs.conductivity.toFixed(0) + ' W/(m·K)'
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
        } else if ($('thTip')) {
          $('thTip').hidden = true;
        }
        return;
      }

      if (!inRuler && engine.isPointOnBoard(qx, qy)) {
        if (field) {
          const value = sampleBoardTemp(qx, qy);
          if (Number.isFinite(value)) {
            if (readout) {
              readout.textContent = 'X ' + qx.toFixed(2) + '  Y ' + qy.toFixed(2) + ' mm  ·  Tb ' + value.toFixed(1) + ' °C';
            }
            paintPointer(value);
            showTooltip(['板温 ' + value.toFixed(1) + ' °C'], px, py, cw, ch, null);
            return;
          }
        }
        if (readout) {
          readout.textContent = 'X ' + qx.toFixed(2) + '  Y ' + qy.toFixed(2) + ' mm';
        }
        if ($('thTip')) $('thTip').hidden = true;
        paintPointer(externalHoverTemp !== null && Number.isFinite(externalHoverTemp) ? externalHoverTemp : NaN);
        return;
      }

      if ($('thTip')) $('thTip').hidden = true;
      if (readout) readout.textContent = IDLE_HINT;
      paintPointer(externalHoverTemp !== null && Number.isFinite(externalHoverTemp) ? externalHoverTemp : NaN);
    });

    canvas.addEventListener('mouseleave', () => leave(true));

    canvas.addEventListener('click', ev => {
      if (!scene || !isVisible()) return;
      if (typeof engine.wasRecentDrag === 'function' && engine.wasRecentDrag()) return;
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
    if ($('thContours')) $('thContours').onchange = redraw;
    if ($('thTraces')) $('thTraces').onchange = redraw;
    if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
      Bus.on('theme', redraw);
    }

    return {
      fit,
      setHoverTemp(tempC) {
        const num = (tempC === null || tempC === undefined || tempC === '' || typeof tempC === 'boolean')
          ? NaN
          : Number(tempC);
        externalHoverTemp = Number.isFinite(num) ? num : null;
        paintPointer(externalHoverTemp !== null ? externalHoverTemp : NaN);
      },
      update(board, data, side, items, ref) {
        const boardChanged = scene !== board;
        scene = board || null;
        result = data || null;
        face = side ? 1 : 0;
        devices = Array.isArray(items) ? items : [];
        selected = ref || null;
        field = result?.fields ? (result.fields[face] ?? (face === 0 ? result.fields[0] : null)) : null;

        if (boardChanged) {
          hits = [];
          hoveredRef = null;
        }
        if (!field) {
          externalHoverTemp = null;
          cachedHm = null;
          cachedHmField = null;
        }
        paintScaleGradient();
        const scaleEl = $('thScale');
        if (scaleEl) scaleEl.hidden = !field;
        const mapLbl = $('thMapLabel');
        if (mapLbl) {
          mapLbl.textContent = '';
          mapLbl.hidden = true;
        }
        const gridEl = $('thGrid');
        if (gridEl) {
          gridEl.textContent = (field && Number.isFinite(result?.dx_mm)) ? result.dx_mm.toFixed(2) + ' mm 网格' : '';
        }
        if (field) {
          syncScaleRange();
        }
        if ($('thTip')) $('thTip').hidden = true;
        if ($('thReadout')) $('thReadout').textContent = IDLE_HINT;
        paintPointer(externalHoverTemp !== null ? externalHoverTemp : NaN);
        if (frame) {
          cancelAnimationFrame(frame);
          frame = 0;
        }
        draw();
      },
    };
  }
