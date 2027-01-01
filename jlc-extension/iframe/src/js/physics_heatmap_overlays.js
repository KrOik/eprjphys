  // ===== Physics Heatmap Canvas Overlays (ROI Refinement, Line Patches, Layout Pitfalls) =====
  const PhysicsHeatmapOverlays = (() => {
    // Cache resolved CSS custom properties per theme attribute so mousemove/zoom
    // frames avoid repeated getComputedStyle() layout/style flushes.
    let cachedThemeKey = null;
    const tokenCache = new Map();

    function readEdsToken(name, fallbackName) {
      const root = typeof document !== 'undefined' ? document.documentElement : null;
      if (!root || typeof getComputedStyle !== 'function') return '';
      const themeKey = (typeof root.getAttribute === 'function' ? root.getAttribute('data-theme') : '') || 'default';
      if (themeKey !== cachedThemeKey) {
        cachedThemeKey = themeKey;
        tokenCache.clear();
      }
      const key = fallbackName ? (name + '|' + fallbackName) : name;
      if (tokenCache.has(key)) return tokenCache.get(key);
      const cs = getComputedStyle(root);
      let val = cs.getPropertyValue(name).trim();
      if (!val && fallbackName) {
        val = cs.getPropertyValue(fallbackName).trim();
      }
      tokenCache.set(key, val);
      return val;
    }

    function layerNamesMatch(a, b) {
      return LayerUtils.layerMatches(a, b);
    }

    function drawRefinementBoxesOverlay(canvas, engine, theme) {
      const rr = state.analysis && state.analysis.roi_refinement;
      if (!rr || typeof rr !== 'object' || !engine || !canvas) return;
      if (!state.showHeatmapOverlay || !$('chkRefinementOverlay')?.checked) return;
      if (state.highlightFilters && state.highlightFilters.modifiedPoints === false) return;

      const rawList = Array.isArray(rr.rois) && rr.rois.length > 0
        ? rr.rois
        : (Array.isArray(rr.boxes_mm) ? rr.boxes_mm : []);
      if (rawList.length === 0) return;

      const ctx = canvas.getContext('2d');
      if (!ctx) return;
      const dpr = (engine.viewport && engine.viewport.dpr) || 1;
      const isCoupled = rr.bc_mode === 'schur' || rr.coupled_sink_drop_mv != null;
      const accent = (theme && theme.accent) || readEdsToken('--accent');
      const accentOn = (theme && theme.accentOn) || readEdsToken('--accent-on');

      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.strokeStyle = accent;
      ctx.lineWidth = 1.75;
      ctx.setLineDash([6, 4]);
      ctx.font = '600 11px "Microsoft YaHei", "Segoe UI", sans-serif';
      ctx.textBaseline = 'middle';
      ctx.textAlign = 'left';

      for (let i = 0; i < rawList.length; i += 1) {
        const entry = rawList[i];
        let bounds = null;
        let idxLabel = i + 1;
        let fineDx = rr.dx_fine_mm;
        if (Array.isArray(entry) && entry.length >= 4) {
          bounds = entry;
        } else if (entry && typeof entry === 'object') {
          if (Array.isArray(entry.bounds_mm) && entry.bounds_mm.length >= 4) {
            bounds = entry.bounds_mm;
          } else if (
            entry.xmin_mm != null && entry.ymin_mm != null &&
            entry.xmax_mm != null && entry.ymax_mm != null
          ) {
            bounds = [entry.xmin_mm, entry.ymin_mm, entry.xmax_mm, entry.ymax_mm];
          }
          if (entry.roi_index != null) idxLabel = entry.roi_index;
          if (entry.dx_fine_mm != null) fineDx = entry.dx_fine_mm;
        }
        if (!bounds) continue;
        const xMin = Number(bounds[0]);
        const yMin = Number(bounds[1]);
        const xMax = Number(bounds[2]);
        const yMax = Number(bounds[3]);
        if (!Number.isFinite(xMin) || !Number.isFinite(yMin) || !Number.isFinite(xMax) || !Number.isFinite(yMax)) {
          continue;
        }

        const [sx0, sy0] = engine.worldToScreen(xMin, yMax);
        const [sx1, sy1] = engine.worldToScreen(xMax, yMin);
        const rx = Math.min(sx0, sx1);
        const ry = Math.min(sy0, sy1);
        const rw = Math.abs(sx1 - sx0);
        const rh = Math.abs(sy1 - sy0);
        if (rw < 2 || rh < 2) continue;

        ctx.strokeRect(rx, ry, rw, rh);

        const dxTag = fineDx != null && Number.isFinite(Number(fineDx))
          ? ' ' + Number(fineDx).toFixed(2) + 'mm'
          : '';
        const label = (isCoupled ? '双向精算 #' : '精算区 #') + idxLabel + dxTag;
        const padX = 5;
        const pillH = 16;
        const textW = ctx.measureText(label).width;
        const pillW = Math.ceil(textW + padX * 2);
        const pillX = rx;
        const pillY = Math.max(2, ry - pillH - 2);

        ctx.save();
        ctx.setLineDash([]);
        ctx.fillStyle = accent;
        ctx.fillRect(pillX, pillY, pillW, pillH);
        ctx.fillStyle = accentOn;
        ctx.fillText(label, pillX + padX, pillY + pillH / 2);
        ctx.restore();
      }

      ctx.restore();
    }

    function drawLinePatchGeometryOverlay(canvas, engine, theme) {
      if (!engine || !canvas) return;
      if (state.highlightFilters && state.highlightFilters.modifiedPoints === false) return;
      const patches = (state.analysis && state.analysis.patches) || [];
      if (!patches.length) return;

      const sel = (typeof AppStore !== 'undefined' && AppStore)
        ? (typeof AppStore.getSelection === 'function'
            ? AppStore.getSelection('physics')
            : (AppStore.selection && AppStore.selection.ws === 'physics' ? AppStore.selection : null))
        : null;
      const selPatchId = sel && sel.kind === 'patch' && sel.item ? sel.item.patch_id : null;
      const activeTargetId = state.activeTarget ? state.activeTarget.id : null;
      const drawPatches = state.showPatchOverlay && (typeof PhysicsPanel === 'undefined' || PhysicsPanel.showPatches());
      const hasFocusedPatch = Boolean(
        selPatchId != null || (activeTargetId && String(activeTargetId).startsWith('patch_'))
      );
      if (!drawPatches && !hasFocusedPatch) return;

      const ctx = canvas.getContext('2d');
      if (!ctx) return;
      const dpr = (engine.viewport && engine.viewport.dpr) || 1;
      const [ox0, oy0] = engine.worldToScreen(0, 0);
      const [ox1, oy1] = engine.worldToScreen(1, 0);
      const pxPerMm = Math.hypot(ox1 - ox0, oy1 - oy0) || 1;

      const colRemoved = readEdsToken('--change-removed', '--verdict-warn');
      const colAdded = readEdsToken('--change-added', '--verdict-pass');
      const colSelected = readEdsToken('--int-selected', '--accent') || (theme && theme.accent) || colAdded;
      const colAccentOn = readEdsToken('--accent-on', '--pcb-text') || (theme && theme.accentOn);
      const activeLayer = state.activeLayer || '';

      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.lineCap = 'round';
      ctx.lineJoin = 'round';

      for (let i = 0; i < patches.length; i += 1) {
        const p = patches[i];
        if (!p) continue;
        const kind = String(p.kind || '').toLowerCase();
        if (kind !== 'shove_trace' && kind !== 'add_copper_strap') continue;
        const isFocused = Boolean(
          (activeTargetId && activeTargetId === ('patch_' + (p.patch_id || i))) ||
          (selPatchId != null && selPatchId === p.patch_id)
        );
        if (!drawPatches && !isFocused) continue;
        if (state.hidePassed && state.appliedPatchIds.has(p.patch_id) && !isFocused) continue;
        if (activeLayer && p.layer && !layerNamesMatch(p.layer, activeLayer)) continue;

        const isChecked = state.selectedPatchIds.has(p.patch_id) && !state.appliedPatchIds.has(p.patch_id);
        const isHovered = state.hoveredPatchId != null && state.hoveredPatchId === p.patch_id;
        const active = isChecked || isHovered || isFocused;
        const params = p.params && typeof p.params === 'object' ? p.params : {};
        const routes = Array.isArray(p.routes_mm)
          ? p.routes_mm
          : (Array.isArray(params.routes_mm) ? params.routes_mm : []);

        if (kind === 'shove_trace') {
          for (let rIdx = 0; rIdx < routes.length; rIdx += 1) {
            const r = routes[rIdx];
            if (!r || typeof r !== 'object') continue;
            const isPureFillBridge =
              Array.isArray(r.chamfers) &&
              r.chamfers.length > 0 &&
              Array.isArray(r.points) &&
              r.points.length === 2 &&
              Array.isArray(r.widths) &&
              r.widths.length === 1 &&
              Array.isArray(r.original) &&
              r.original.length >= 5 &&
              Math.abs(Number(r.widths[0]) - Number(r.original[4])) < 1e-4 &&
              ((Math.hypot(Number(r.points[0][0]) - Number(r.original[0]), Number(r.points[0][1]) - Number(r.original[1])) < 1e-3 &&
                Math.hypot(Number(r.points[1][0]) - Number(r.original[2]), Number(r.points[1][1]) - Number(r.original[3])) < 1e-3) ||
               (Math.hypot(Number(r.points[0][0]) - Number(r.original[2]), Number(r.points[0][1]) - Number(r.original[3])) < 1e-3 &&
                Math.hypot(Number(r.points[1][0]) - Number(r.original[0]), Number(r.points[1][1]) - Number(r.original[1])) < 1e-3));
            if (!isPureFillBridge && Array.isArray(r.original) && r.original.length >= 5) {
              const [sx, sy] = engine.worldToScreen(Number(r.original[0]), Number(r.original[1]));
              const [ex, ey] = engine.worldToScreen(Number(r.original[2]), Number(r.original[3]));
              const origW = Math.max(1.5, Number(r.original[4]) * pxPerMm * 0.65);
              ctx.save();
              ctx.globalAlpha = active ? 0.85 : 0.55;
              ctx.strokeStyle = colRemoved;
              ctx.lineWidth = Math.min(origW, 4);
              ctx.setLineDash([6, 4]);
              ctx.beginPath();
              ctx.moveTo(sx, sy);
              ctx.lineTo(ex, ey);
              ctx.stroke();
              ctx.restore();
            }
            if (Array.isArray(r.chamfers) && r.chamfers.length > 0) {
              for (let cIdx = 0; cIdx < r.chamfers.length; cIdx += 1) {
                const ring = r.chamfers[cIdx];
                if (!Array.isArray(ring) || ring.length < 3) continue;
                ctx.save();
                ctx.setLineDash([]);
                ctx.beginPath();
                for (let vIdx = 0; vIdx < ring.length; vIdx += 1) {
                  const pt = ring[vIdx];
                  if (!Array.isArray(pt) || pt.length < 2) continue;
                  const [vx, vy] = engine.worldToScreen(Number(pt[0]), Number(pt[1]));
                  if (vIdx === 0) ctx.moveTo(vx, vy);
                  else ctx.lineTo(vx, vy);
                }
                ctx.closePath();
                ctx.globalAlpha = active ? 0.44 : 0.26;
                ctx.fillStyle = colAdded;
                ctx.fill();
                ctx.globalAlpha = active ? 0.96 : 0.78;
                ctx.strokeStyle = active ? colSelected : colAdded;
                ctx.lineWidth = active ? 2 : 1.5;
                ctx.stroke();
                ctx.restore();
              }
            }
            if (!isPureFillBridge && Array.isArray(r.points) && r.points.length >= 2 && Array.isArray(r.widths)) {
              for (let j = 0; j < r.widths.length; j += 1) {
                const a = r.points[j];
                const b = r.points[j + 1];
                if (!Array.isArray(a) || !Array.isArray(b)) continue;
                const [sx, sy] = engine.worldToScreen(Number(a[0]), Number(a[1]));
                const [ex, ey] = engine.worldToScreen(Number(b[0]), Number(b[1]));
                const wPx = Math.max(3, Number(r.widths[j]) * pxPerMm);
                ctx.save();
                ctx.setLineDash([]);
                ctx.globalAlpha = active ? 0.42 : 0.24;
                ctx.strokeStyle = colAdded;
                ctx.lineWidth = wPx;
                ctx.beginPath();
                ctx.moveTo(sx, sy);
                ctx.lineTo(ex, ey);
                ctx.stroke();

                ctx.globalAlpha = active ? 0.95 : 0.72;
                ctx.strokeStyle = active ? colSelected : colAdded;
                ctx.lineWidth = active ? 2 : 1.5;
                ctx.beginPath();
                ctx.moveTo(sx, sy);
                ctx.lineTo(ex, ey);
                ctx.stroke();
                ctx.restore();
              }
            }
          }
        } else if (kind === 'add_copper_strap') {
          const segs = [];
          const supports = [];
          for (let rIdx = 0; rIdx < routes.length; rIdx += 1) {
            const r = routes[rIdx];
            if (!r || typeof r !== 'object') continue;
            if (Array.isArray(r.support) && r.support.length >= 2) {
              supports.push([r.support[0], r.support[1]]);
            }
            if (Array.isArray(r.points) && r.points.length >= 2 && Array.isArray(r.widths)) {
              const segCount = Math.min(r.widths.length, r.points.length - 1);
              for (let j = 0; j < segCount; j += 1) {
                const a = r.points[j];
                const b = r.points[j + 1];
                if (!Array.isArray(a) || !Array.isArray(b) || a.length < 2 || b.length < 2) continue;
                if (
                  !Number.isFinite(Number(a[0])) || !Number.isFinite(Number(a[1])) ||
                  !Number.isFinite(Number(b[0])) || !Number.isFinite(Number(b[1]))
                ) continue;
                const wMm = Number(r.widths[j]);
                segs.push([a, b, Number.isFinite(wMm) && wMm > 0 ? wMm : 0.5]);
              }
            }
          }
          if (
            segs.length === 0 &&
            Array.isArray(p.start_mm) && p.start_mm.length >= 2 &&
            Array.isArray(p.end_mm) && p.end_mm.length >= 2 &&
            Number.isFinite(Number(p.start_mm[0])) && Number.isFinite(Number(p.start_mm[1])) &&
            Number.isFinite(Number(p.end_mm[0])) && Number.isFinite(Number(p.end_mm[1]))
          ) {
            const rawW = Number(p.target_width_mm || params.target_width_mm || 0.5);
            segs.push([p.start_mm, p.end_mm, Number.isFinite(rawW) && rawW > 0 ? rawW : 0.5]);
          }
          for (let sIdx = 0; sIdx < supports.length; sIdx += 1) {
            const [a, b] = supports[sIdx];
            const [sx, sy] = engine.worldToScreen(Number(a[0]), Number(a[1]));
            const [ex, ey] = engine.worldToScreen(Number(b[0]), Number(b[1]));
            ctx.save();
            ctx.globalAlpha = active ? 0.75 : 0.45;
            ctx.strokeStyle = colRemoved;
            ctx.lineWidth = 1.5;
            ctx.setLineDash([4, 3]);
            ctx.beginPath();
            ctx.moveTo(sx, sy);
            ctx.lineTo(ex, ey);
            ctx.stroke();
            ctx.restore();
          }
          for (let sIdx = 0; sIdx < segs.length; sIdx += 1) {
            const [a, b, wMm] = segs[sIdx];
            const [sx, sy] = engine.worldToScreen(Number(a[0]), Number(a[1]));
            const [ex, ey] = engine.worldToScreen(Number(b[0]), Number(b[1]));
            const wPx = Math.max(4, wMm * pxPerMm);
            ctx.save();
            ctx.setLineDash([]);
            ctx.globalAlpha = active ? 0.48 : 0.28;
            ctx.strokeStyle = colAdded;
            ctx.lineWidth = wPx;
            ctx.beginPath();
            ctx.moveTo(sx, sy);
            ctx.lineTo(ex, ey);
            ctx.stroke();

            ctx.globalAlpha = active ? 0.95 : 0.75;
            ctx.strokeStyle = active ? colSelected : colAdded;
            ctx.lineWidth = active ? 2 : 1.5;
            ctx.beginPath();
            ctx.moveTo(sx, sy);
            ctx.lineTo(ex, ey);
            ctx.stroke();

            ctx.fillStyle = active ? colSelected : colAdded;
            ctx.beginPath();
            ctx.arc(sx, sy, 3.2, 0, Math.PI * 2);
            ctx.arc(ex, ey, 3.2, 0, Math.PI * 2);
            ctx.fill();
            ctx.restore();
          }
        }

        if (active && Number.isFinite(Number(p.x_mm)) && Number.isFinite(Number(p.y_mm))) {
          const [lx, ly] = engine.worldToScreen(Number(p.x_mm), Number(p.y_mm));
          const hasFills = routes.some((r) => r && Array.isArray(r.chamfers) && r.chamfers.length > 0);
          const tag = kind === 'shove_trace'
            ? ('P' + (i + 1) + (hasFills ? ' 泪滴铺铜' : ' 偏心让位'))
            : ('P' + (i + 1) + ' 咽喉补铜');
          ctx.save();
          ctx.setLineDash([]);
          ctx.font = '600 11px "Microsoft YaHei", "Segoe UI", sans-serif';
          ctx.textBaseline = 'middle';
          ctx.textAlign = 'left';
          const padX = 5;
          const pillH = 16;
          const pillW = Math.ceil(ctx.measureText(tag).width + padX * 2);
          const pillX = lx + 8;
          const pillY = Math.max(2, ly - pillH - 6);
          ctx.fillStyle = colSelected;
          ctx.fillRect(pillX, pillY, pillW, pillH);
          ctx.fillStyle = colAccentOn;
          ctx.fillText(tag, pillX + padX, pillY + pillH / 2);
          ctx.restore();
        }
      }

      ctx.restore();
    }

    function isLayoutPitfallFinding(f) {
      if (!f || typeof f !== 'object') return false;
      const ruleId = String(f.rule_id || f.ruleId || f.id || f.rule || '').trim().toUpperCase();
      if (ruleId.startsWith('LAY_')) return true;
      const cat = String(f.category || '').trim().toLowerCase();
      return cat === 'layout_pitfall' || cat === 'layout';
    }

    function getSelectedLayoutFinding() {
      const sel = (typeof AppStore !== 'undefined' && AppStore && typeof AppStore.getSelection === 'function')
        ? AppStore.getSelection('physics')
        : null;
      if (sel && sel.item && isLayoutPitfallFinding(sel.item)) {
        return sel.item;
      }
      const targetId = state.activeTarget && state.activeTarget.id ? String(state.activeTarget.id) : '';
      if (!targetId) return null;
      const findings = (state.analysis && Array.isArray(state.analysis.findings)) ? state.analysis.findings : [];
      for (let i = 0; i < findings.length; i += 1) {
        const f = findings[i];
        if (!isLayoutPitfallFinding(f)) continue;
        if (String(f.id || ('f_' + i)) === targetId || String(f.rule_id || '') === targetId) {
          return f;
        }
      }
      const auditFindings = (state.analysis && state.analysis.layout_audit && Array.isArray(state.analysis.layout_audit.findings))
        ? state.analysis.layout_audit.findings
        : [];
      for (let i = 0; i < auditFindings.length; i += 1) {
        const f = auditFindings[i];
        if (String(f.id || ('lay_' + i)) === targetId || String(f.rule_id || '') === targetId) {
          return f;
        }
      }
      return null;
    }

    function drawLayoutFindingOverlay(canvas, engine, theme) {
      if (!engine || !canvas) return;
      const f = getSelectedLayoutFinding();
      if (!f) return;
      const xMm = f.x_mm != null ? Number(f.x_mm) : NaN;
      const yMm = f.y_mm != null ? Number(f.y_mm) : NaN;
      if (!Number.isFinite(xMm) || !Number.isFinite(yMm)) return;
      if (state.activeLayer && f.layer && !layerNamesMatch(f.layer, state.activeLayer)) return;

      const ctx = canvas.getContext('2d');
      if (!ctx) return;
      const dpr = (engine.viewport && engine.viewport.dpr) || 1;
      const [sx, sy] = engine.worldToScreen(xMm, yMm);

      const sev = normalizeSeverity(f.severity_level || f.severity);
      const ringColor = sev === 'error'
        ? readEdsToken('--verdict-fail', '--accent')
        : sev === 'warn'
          ? readEdsToken('--verdict-warn', '--accent')
          : readEdsToken('--int-selected', '--accent') || (theme && theme.accent);
      const textOn = sev === 'error'
        ? readEdsToken('--verdict-fail-on', '--accent-on')
        : sev === 'warn'
          ? readEdsToken('--verdict-warn-on', '--accent-on')
          : readEdsToken('--accent-on', '--pcb-text') || (theme && theme.accentOn);

      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      ctx.strokeStyle = ringColor;
      ctx.lineWidth = 2;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.arc(sx, sy, 16, 0, Math.PI * 2);
      ctx.stroke();

      ctx.setLineDash([]);
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(sx, sy, 9.5, 0, Math.PI * 2);
      ctx.stroke();

      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(sx - 14, sy); ctx.lineTo(sx - 6, sy);
      ctx.moveTo(sx + 6, sy); ctx.lineTo(sx + 14, sy);
      ctx.moveTo(sx, sy - 14); ctx.lineTo(sx, sy - 6);
      ctx.moveTo(sx, sy + 6); ctx.lineTo(sx, sy + 14);
      ctx.stroke();

      const badgeLabel = String(f.rule_id || f.rule || '布线复核');
      ctx.font = '600 11px "Microsoft YaHei", "Segoe UI", sans-serif';
      ctx.textBaseline = 'middle';
      ctx.textAlign = 'left';
      const padX = 6;
      const pillH = 18;
      const pillW = Math.ceil(ctx.measureText(badgeLabel).width + padX * 2);
      const pillX = sx + 18;
      const pillY = Math.max(4, sy - pillH - 4);
      ctx.fillStyle = ringColor;
      ctx.fillRect(pillX, pillY, pillW, pillH);
      ctx.fillStyle = textOn;
      ctx.fillText(badgeLabel, pillX + padX, pillY + pillH / 2);

      ctx.restore();
    }

    const CURRENT_VECTOR_LIMITS = { minPitch: 26, maxPitch: 64, maxCount: 960 };
    const CURRENT_VECTOR_TOOLTIP_ENABLED = '叠加显示缩放自适应 DC 电流流向矢量箭头';
    const CURRENT_VECTOR_TOOLTIP_MISSING = '当前热图快照不含电流矢量数据，请重新运行 DC IR 检查';
    const vectorPeakCache = new WeakMap();
    let vectorScratchCanvas = null;

    function getVectorPeakMagnitude(hm) {
      if (!hm || !Array.isArray(hm.jx_a_mm2) || !Array.isArray(hm.jy_a_mm2)) return 0;
      const nx = Number(hm.nx) || 0;
      const ny = Number(hm.ny) || 0;
      const expected = nx * ny;
      if (expected <= 0 || hm.jx_a_mm2.length !== expected || hm.jy_a_mm2.length !== expected) return 0;
      const cached = vectorPeakCache.get(hm.jx_a_mm2);
      if (cached && cached.jy === hm.jy_a_mm2 && cached.len === expected) return cached.peak;
      let peak = 0;
      const jx = hm.jx_a_mm2;
      const jy = hm.jy_a_mm2;
      for (let i = 0; i < expected; i += 1) {
        const vx = jx[i];
        const vy = jy[i];
        if (vx == null || vy == null) continue;
        const mag = Math.hypot(vx, vy);
        if (Number.isFinite(mag) && mag > peak) peak = mag;
      }
      vectorPeakCache.set(hm.jx_a_mm2, { jy: hm.jy_a_mm2, len: expected, peak });
      return peak;
    }

    function hasCurrentVectorData(hm) {
      return getVectorPeakMagnitude(hm) > 1e-12;
    }

    function syncCurrentVectorsToggle(hm) {
      const chk = /** @type {HTMLInputElement|null} */ (typeof $ === 'function' ? $('chkCurrentVectors') : null);
      if (!chk) return false;
      const lbl = (typeof $ === 'function' ? $('lblCurrentVectors') : null) || chk.closest?.('label') || null;
      const available = hasCurrentVectorData(hm);
      const legacyMissing = Boolean(hm) && !available;
      chk.disabled = !available;
      const tip = legacyMissing ? CURRENT_VECTOR_TOOLTIP_MISSING : CURRENT_VECTOR_TOOLTIP_ENABLED;
      chk.title = tip;
      if (lbl) {
        lbl.title = tip;
        lbl.classList?.toggle('is-disabled', !available);
      }
      return available;
    }

    function computeCurrentVectorPitch(width, height, hm, scale) {
      const { minPitch, maxPitch, maxCount } = CURRENT_VECTOR_LIMITS;
      const dx = Number(hm && hm.dx_mm) || 0.5;
      const dy = Number(hm && hm.dy_mm) || dx;
      const stepMm = Math.max(0.45, Math.max(dx, dy) / 2);
      const pitch = Math.max(minPitch, Math.min(maxPitch, stepMm * scale));
      const safeH = Math.max(1, height);
      const cols = Math.max(1, Math.min(maxCount, Math.round(Math.sqrt(maxCount * width / safeH))));
      const rows = Math.max(1, Math.floor(maxCount / cols));
      return Math.max(pitch, Math.ceil(width / cols), Math.ceil(height / rows));
    }

    function sampleVectorGrid(arr, nx, ny, gx, gy) {
      if (typeof PcbCanvasEngine !== 'undefined' && PcbCanvasEngine && typeof PcbCanvasEngine.sampleScalar === 'function') {
        return PcbCanvasEngine.sampleScalar(arr, nx, ny, gx, gy);
      }
      const col = Math.floor(gx + 0.5);
      const row = Math.floor(gy + 0.5);
      if (col < 0 || row < 0 || col >= nx || row >= ny) return NaN;
      const v = arr[row * nx + col];
      return v == null ? NaN : Number(v);
    }

    function sampleCurrentVectorAt(hm, xMm, yMm) {
      if (!hasCurrentVectorData(hm)) return null;
      const [ox, oy] = hm.origin_mm || [0, 0];
      const dx = Number(hm.dx_mm);
      const dy = Number(hm.dy_mm || hm.dx_mm);
      if (!(dx > 0) || !(dy > 0)) return null;
      const gx = (xMm - ox) / dx - 0.5;
      const gy = (yMm - oy) / dy - 0.5;
      if (gx < -0.5 || gy < -0.5 || gx >= hm.nx - 0.5 || gy >= hm.ny - 0.5) return null;
      const jx = sampleVectorGrid(hm.jx_a_mm2, hm.nx, hm.ny, gx, gy);
      const jy = sampleVectorGrid(hm.jy_a_mm2, hm.nx, hm.ny, gx, gy);
      if (!Number.isFinite(jx) || !Number.isFinite(jy)) return null;
      const mag = Math.hypot(jx, jy);
      if (!(mag > 1e-9)) return null;
      return { jx, jy, mag, angleDeg: Math.atan2(jy, jx) * (180 / Math.PI) };
    }

    function drawCurrentVectorsOverlay(canvas, engine, hm, _theme) {
      const chk = /** @type {HTMLInputElement|null} */ (typeof $ === 'function' ? $('chkCurrentVectors') : null);
      if (!chk || !chk.checked || chk.disabled) return 0;
      if (!canvas || !engine || !hasCurrentVectorData(hm)) return 0;
      const vp = engine.viewport;
      if (!vp || !(vp.width > 0) || !(vp.height > 0)) return 0;
      const width = vp.width;
      const height = vp.height;
      const dpr = vp.dpr || 1;
      const scale = engine.cam && engine.cam.scale;
      if (!(scale > 0)) return 0;

      const [ox, oy] = hm.origin_mm || [0, 0];
      const dxMm = Number(hm.dx_mm);
      const dyMm = Number(hm.dy_mm || hm.dx_mm);
      if (!(dxMm > 0) || !(dyMm > 0)) return 0;
      const [left, bottom] = engine.worldToScreen(ox, oy);
      const sx = dxMm * scale;
      const sy = dyMm * scale;
      if (!(sx > 0) || !(sy > 0)) return 0;

      const jMax = getVectorPeakMagnitude(hm);
      if (!(jMax > 1e-12)) return 0;

      const pitch = computeCurrentVectorPitch(width, height, hm, scale);
      const mask = typeof engine.getCopperMask === 'function' ? engine.getCopperMask() : null;
      const maskSample = mask && typeof engine.copperMaskSample === 'function'
        ? engine.copperMaskSample()
        : null;
      let coverage = null;

      const isCopperSite = (x, y) => {
        if (x < 0 || y < 0 || x >= width || y >= height) return false;
        const col = Math.floor((x - left) / sx);
        const row = Math.floor((bottom - y) / sy);
        if (col < 0 || row < 0 || col >= hm.nx || row >= hm.ny) return false;
        const idx = row * hm.nx + col;
        if (hm.jx_a_mm2[idx] == null || hm.jy_a_mm2[idx] == null) return false;
        if (!mask) return true;
        if (maskSample) {
          const mx = Math.floor((x / width) * maskSample.width);
          const my = Math.floor((y / height) * maskSample.height);
          if (mx < 0 || my < 0 || mx >= maskSample.width || my >= maskSample.height) return false;
          return maskSample.data[((my * maskSample.width + mx) << 2) + 3] > 100;
        }
        if (typeof engine.isCopperAt === 'function') {
          return engine.isCopperAt(x, y);
        }
        if (!coverage && typeof engine.copperPixels === 'function') coverage = engine.copperPixels();
        if (!coverage) return true;
        const px = Math.floor(x * dpr);
        const py = Math.floor(y * dpr);
        if (px < 0 || py < 0 || px >= mask.width || py >= mask.height) return false;
        const offset = 4 * (py * mask.width + px) + 3;
        return offset >= 0 && offset < coverage.length && coverage[offset] > 100;
      };

      // Anchor the sampling lattice to board coordinates so panning never shifts sites.
      const first = (start, span) => {
        const center = start + Math.min(pitch, span) / 2;
        return center + pitch * Math.max(0, Math.ceil(-center / pitch));
      };
      const x0 = first(left, hm.nx * sx);
      const y0 = first(bottom - hm.ny * sy, hm.ny * sy);
      const xMax = Math.min(width, left + hm.nx * sx);
      const yMax = Math.min(height, bottom);

      // Bucket arrows into 3 magnitude tiers so high-current paths stand out cleanly at 60 FPS.
      const tiers = [
        { alpha: 0.64, strokeW: 1.35, items: [] },
        { alpha: 0.84, strokeW: 1.75, items: [] },
        { alpha: 0.98, strokeW: 2.25, items: [] },
      ];
      let drawnCount = 0;

      for (let y = y0; y < yMax && drawnCount < CURRENT_VECTOR_LIMITS.maxCount; y += pitch) {
        for (let x = x0; x < xMax && drawnCount < CURRENT_VECTOR_LIMITS.maxCount; x += pitch) {
          if (!isCopperSite(x, y)) continue;
          const gx = (x - left) / sx - 0.5;
          const gy = (bottom - y) / sy - 0.5;
          const jx = sampleVectorGrid(hm.jx_a_mm2, hm.nx, hm.ny, gx, gy);
          const jy = sampleVectorGrid(hm.jy_a_mm2, hm.nx, hm.ny, gx, gy);
          if (!Number.isFinite(jx) || !Number.isFinite(jy)) continue;
          const mag = Math.hypot(jx, jy);
          if (!(mag > 1e-12)) continue;
          const strength = Math.cbrt(mag / jMax);
          if (!(strength > 0.036)) continue;
          // Screen Y points down while board Y points up.
          const u = jx / mag;
          const v = -jy / mag;
          const length = Math.min(pitch * 0.78, 28) * (0.45 + 0.55 * Math.min(1, strength));
          const tierIdx = strength >= 0.72 ? 2 : strength >= 0.45 ? 1 : 0;
          tiers[tierIdx].items.push(x, y, u, v, length);
          drawnCount += 1;
        }
      }

      if (drawnCount === 0) return 0;

      const mainCtx = canvas.getContext('2d');
      if (!mainCtx) return 0;

      // Render onto a reusable offscreen scratch canvas when copper masking is active so
      // destination-in clips only the vector arrows without erasing the board background.
      let targetCtx = mainCtx;
      let useScratch = false;
      if (mask && typeof document !== 'undefined' && typeof document.createElement === 'function') {
        if (!vectorScratchCanvas) vectorScratchCanvas = document.createElement('canvas');
        const cw = Math.max(1, canvas.width || Math.round(width * dpr));
        const ch = Math.max(1, canvas.height || Math.round(height * dpr));
        if (vectorScratchCanvas.width !== cw) vectorScratchCanvas.width = cw;
        if (vectorScratchCanvas.height !== ch) vectorScratchCanvas.height = ch;
        const sctx = vectorScratchCanvas.getContext('2d');
        if (sctx) {
          sctx.setTransform(1, 0, 0, 1, 0, 0);
          sctx.clearRect(0, 0, cw, ch);
          targetCtx = sctx;
          useScratch = true;
        }
      }

      targetCtx.save();
      targetCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
      targetCtx.lineCap = 'round';
      targetCtx.lineJoin = 'round';

      for (let t = 0; t < tiers.length; t += 1) {
        const tier = tiers[t];
        const items = tier.items;
        if (!items.length) continue;

        // Pass 1: subtle dark halo for legibility over bright yellow/red hotspots.
        targetCtx.globalAlpha = tier.alpha * 0.65;
        targetCtx.strokeStyle = 'rgba(15, 23, 42, 0.72)';
        targetCtx.lineWidth = tier.strokeW + 1.6;
        targetCtx.beginPath();
        for (let i = 0; i < items.length; i += 5) {
          const cx = items[i];
          const cy = items[i + 1];
          const u = items[i + 2];
          const v = items[i + 3];
          const len = items[i + 4];
          const half = len * 0.5;
          const tipX = cx + u * half;
          const tipY = cy + v * half;
          const tailX = cx - u * half;
          const tailY = cy - v * half;
          const head = Math.min(len * 0.42, 6.2);
          const wing = head * 0.52;
          const baseX = tipX - u * head;
          const baseY = tipY - v * head;
          targetCtx.moveTo(tailX, tailY);
          targetCtx.lineTo(tipX, tipY);
          targetCtx.moveTo(baseX - v * wing, baseY + u * wing);
          targetCtx.lineTo(tipX, tipY);
          targetCtx.lineTo(baseX + v * wing, baseY - u * wing);
        }
        targetCtx.stroke();

        // Pass 2: crisp white shaft and filled arrowhead.
        targetCtx.globalAlpha = tier.alpha;
        targetCtx.strokeStyle = '#ffffff';
        targetCtx.fillStyle = '#ffffff';
        targetCtx.lineWidth = tier.strokeW;
        targetCtx.beginPath();
        for (let i = 0; i < items.length; i += 5) {
          const cx = items[i];
          const cy = items[i + 1];
          const u = items[i + 2];
          const v = items[i + 3];
          const len = items[i + 4];
          const half = len * 0.5;
          const head = Math.min(len * 0.42, 6.2);
          const tipX = cx + u * half;
          const tipY = cy + v * half;
          const tailX = cx - u * half;
          const tailY = cy - v * half;
          targetCtx.moveTo(tailX, tailY);
          targetCtx.lineTo(tipX - u * (head * 0.7), tipY - v * (head * 0.7));
        }
        targetCtx.stroke();

        targetCtx.beginPath();
        for (let i = 0; i < items.length; i += 5) {
          const cx = items[i];
          const cy = items[i + 1];
          const u = items[i + 2];
          const v = items[i + 3];
          const len = items[i + 4];
          const half = len * 0.5;
          const head = Math.min(len * 0.42, 6.2);
          const wing = head * 0.54;
          const tipX = cx + u * half;
          const tipY = cy + v * half;
          const baseX = tipX - u * head;
          const baseY = tipY - v * head;
          targetCtx.moveTo(tipX, tipY);
          targetCtx.lineTo(baseX - v * wing, baseY + u * wing);
          targetCtx.lineTo(baseX + v * wing, baseY - u * wing);
          targetCtx.closePath();
        }
        targetCtx.fill();
      }

      targetCtx.restore();

      if (useScratch && vectorScratchCanvas) {
        targetCtx.save();
        targetCtx.setTransform(1, 0, 0, 1, 0, 0);
        targetCtx.globalCompositeOperation = 'destination-in';
        targetCtx.globalAlpha = 1;
        targetCtx.drawImage(mask, 0, 0, vectorScratchCanvas.width, vectorScratchCanvas.height);
        targetCtx.restore();

        mainCtx.save();
        mainCtx.setTransform(1, 0, 0, 1, 0, 0);
        mainCtx.drawImage(vectorScratchCanvas, 0, 0);
        mainCtx.restore();
      }

      return drawnCount;
    }

    return {
      readEdsToken,
      layerNamesMatch,
      drawRefinementBoxesOverlay,
      drawLinePatchGeometryOverlay,
      isLayoutPitfallFinding,
      getSelectedLayoutFinding,
      drawLayoutFindingOverlay,
      CURRENT_VECTOR_LIMITS,
      hasCurrentVectorData,
      syncCurrentVectorsToggle,
      computeCurrentVectorPitch,
      sampleCurrentVectorAt,
      drawCurrentVectorsOverlay,
    };
  })();
