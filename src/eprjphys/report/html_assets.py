"""Offline CSS and interactive canvas/table JS assets for interactive HTML reports.

Guarantees:
- 100% offline: zero external URLs, fonts, or CDN references.
- High-performance offscreen `ImageData` + 256-entry `Uint32Array` LUT heatmap
  rendering (single GPU-accelerated `drawImage` per frame) with smooth wheel
  zoom, drag pan, `requestAnimationFrame` coalescing, overlay toggles, click-to-
  locate reticles, and `DocumentFragment`-batched table filtering/sorting.
"""

from __future__ import annotations

from eprjphys.report.design_tokens import EDS_TOKENS_CSS

HTML_REPORT_CSS: str = (
    EDS_TOKENS_CSS
    + r"""
    * { box-sizing: border-box; }
    html {
      scroll-behavior: smooth;
      scroll-padding-top: var(--report-nav-offset, 4.5rem);
    }
    @media (prefers-reduced-motion: reduce) {
      html { scroll-behavior: auto; }
    }
    body {
      margin: 0;
      padding: 18px 24px 48px;
      max-width: 1320px;
      margin-left: auto;
      margin-right: auto;
      font-family: var(--font-ui);
      background: var(--bg-dialog);
      color: var(--text-primary);
      line-height: var(--lh-body);
      font-variant-numeric: var(--num-variant);
    }
    header.report-header {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      border-bottom: 1px solid var(--border-seam);
      padding-bottom: 12px;
      margin-bottom: 14px;
    }
    .header-actions {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }
    h1 { margin: 0; font-size: 1.38rem; color: var(--text-primary); letter-spacing: -0.01em; }
    h2 {
      margin: 0 0 12px;
      font-size: 1.08rem;
      color: var(--text-primary);
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }
    h3 { margin: 16px 0 8px; font-size: 0.94rem; color: var(--text-primary); }
    .meta { font-size: 0.84rem; color: var(--text-muted); }
    .tier-tag {
      display: inline-block;
      font-size: 0.7rem;
      font-weight: 700;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      padding: 2px 7px;
      border-radius: var(--radius);
      background: var(--int-hover-bg);
      color: var(--accent-fg);
      border: 1px solid var(--border-seam);
    }
    nav.report-nav {
      position: sticky;
      top: 0;
      z-index: 20;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 6px;
      padding: 8px 12px;
      margin-bottom: 16px;
      background: var(--bg-recessed);
      border: 1px solid var(--border-seam);
      border-radius: var(--radius);
      box-shadow: var(--shadow-pop);
    }
    nav.report-nav a {
      color: var(--text-primary);
      text-decoration: none;
      font-size: 0.82rem;
      padding: 4px 10px;
      border-radius: var(--radius);
      background: var(--bg-control);
      border: 1px solid var(--border-control);
      transition: border-color var(--dur-fast) ease, background var(--dur-fast) ease;
    }
    nav.report-nav a:hover {
      border-color: var(--accent);
      color: var(--accent-fg);
    }
    .panel {
      background: var(--bg-recessed);
      border: 1px solid var(--border-seam);
      border-radius: var(--radius);
      padding: 16px;
      margin-bottom: 16px;
      scroll-margin-top: var(--report-nav-offset, 4.5rem);
    }
    .exec-head {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      margin-bottom: 12px;
    }
    .verdict-pill {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 12px;
      border-radius: 999px;
      font-size: 0.78rem;
      font-weight: 700;
      letter-spacing: 0.04em;
    }
    .verdict-pill.ok {
      background: var(--verdict-pass-bg);
      color: var(--verdict-pass-fg);
      border: 1px solid var(--verdict-pass-border);
    }
    .verdict-pill.warn {
      background: var(--verdict-warn-bg);
      color: var(--verdict-warn-fg);
      border: 1px solid var(--verdict-warn-border);
    }
    .verdict-pill.error {
      background: var(--verdict-fail-bg);
      color: var(--verdict-fail-fg);
      border: 1px solid var(--verdict-fail-border);
    }
    .toolbar {
      display: flex;
      flex-wrap: wrap;
      gap: 10px 14px;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 12px;
    }
    .tab-group {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      align-items: center;
    }
    .tab-label {
      font-size: 0.76rem;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: var(--text-muted);
      margin-right: 4px;
      font-weight: 600;
    }
    button.tab-btn, button.ctrl-btn {
      background: var(--bg-control);
      color: var(--text-primary);
      border: 1px solid var(--border-control);
      border-radius: var(--radius);
      padding: 5px 11px;
      font-size: 0.82rem;
      cursor: pointer;
      transition: background var(--dur-fast) ease, border-color var(--dur-fast) ease;
    }
    button.tab-btn:hover, button.ctrl-btn:hover { border-color: var(--accent); }
    button.tab-btn.active {
      background: var(--accent-active);
      border-color: var(--accent-active);
      color: var(--accent-on);
      font-weight: 600;
    }
    button.tab-btn:disabled {
      background: var(--bg-control-disabled);
      color: var(--text-muted);
      border-color: var(--border-seam);
      border-style: dashed;
      cursor: not-allowed;
    }
    button.tab-btn:disabled:hover {
      border-color: var(--border-seam);
    }
    .overlay-toggles {
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      align-items: center;
      font-size: 0.82rem;
      color: var(--text-muted);
    }
    .overlay-toggles label {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      cursor: pointer;
      user-select: none;
    }
    .canvas-stage {
      display: grid;
      grid-template-columns: minmax(320px, 1fr) 268px;
      gap: 16px;
      align-items: start;
    }
    @media (max-width: 880px) {
      .canvas-stage { grid-template-columns: 1fr; }
    }
    .canvas-wrap {
      position: relative;
      background: var(--pcb-bg);
      border: 1px solid var(--border-seam);
      border-radius: var(--radius);
      padding: 10px;
      overflow: hidden;
    }
    canvas#heatmap-canvas {
      display: block;
      width: 100%;
      max-width: 100%;
      height: auto;
      cursor: crosshair;
      image-rendering: pixelated;
      touch-action: none;
    }
    .canvas-footer {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-top: 8px;
      font-size: 0.78rem;
      color: var(--pcb-text);
    }
    .canvas-footer .meta {
      color: var(--pcb-text);
    }
    .side-box {
      background: var(--bg-dialog);
      border: 1px solid var(--border-seam);
      border-radius: var(--radius);
      padding: 12px;
      font-size: 0.84rem;
    }
    .readout-row {
      display: flex;
      justify-content: space-between;
      gap: 8px;
      padding: 5px 0;
      border-bottom: 1px dashed var(--border-seam);
    }
    .readout-row:last-of-type { border-bottom: none; }
    .colorbar {
      height: 14px;
      border-radius: var(--radius);
      margin: 10px 0 4px;
      background: var(--heat-gradient);
    }
    .cb-labels {
      display: flex;
      justify-content: space-between;
      font-size: 0.76rem;
      color: var(--text-muted);
    }
    .split-legend {
      margin: 10px 0 4px;
      padding: 8px 10px;
      border: 1px solid var(--border-seam);
      border-radius: var(--radius);
      background: var(--bg-recessed);
      font-size: 0.78rem;
      color: var(--text-secondary);
    }
    .split-legend-row {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 6px 10px;
    }
    .split-legend-items {
      display: inline-flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 6px 12px;
    }
    .split-legend-item {
      display: inline-flex;
      align-items: center;
      gap: 5px;
    }
    .split-swatch {
      display: inline-block;
      flex: 0 0 auto;
    }
    .split-swatch-line {
      width: 14px;
      height: 3px;
      border-radius: 2px;
      background: #f87171;
    }
    .split-swatch-via {
      width: 9px;
      height: 9px;
      border-radius: 50%;
      background: #38bdf8;
      border: 1.5px solid #0f172a;
    }
    #split-count {
      color: var(--text-primary);
    }
    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
      gap: 10px;
      margin-bottom: 12px;
    }
    .kpi-card {
      background: var(--bg-dialog);
      border: 1px solid var(--border-seam);
      border-radius: var(--radius);
      padding: 10px 12px;
    }
    .kpi-card.accent-good { border-top: 3px solid var(--verdict-pass); }
    .kpi-card.accent-warn { border-top: 3px solid var(--verdict-warn); }
    .kpi-card.accent-bad { border-top: 3px solid var(--verdict-fail); }
    .kpi-label { font-size: 0.76rem; color: var(--text-muted); }
    .kpi-val {
      font-size: 1.06rem;
      font-weight: 700;
      margin: 4px 0 6px;
      color: var(--text-primary);
    }
    .badge {
      display: inline-block;
      font-size: 0.75rem;
      padding: 2px 7px;
      border-radius: 999px;
      font-weight: 600;
    }
    .badge.good { background: var(--verdict-pass-bg); color: var(--verdict-pass-fg); }
    .badge.warn { background: var(--verdict-warn-bg); color: var(--verdict-warn-fg); }
    .badge.bad { background: var(--verdict-fail-bg); color: var(--verdict-fail-fg); }
    .badge.muted { background: var(--verdict-skipped-bg); color: var(--verdict-skipped-fg); }
    .comp-meta { display: inline-flex; gap: 6px; margin-left: 8px; vertical-align: middle; }
    .delta-bar {
      margin-top: 7px;
      height: 5px;
      border-radius: var(--radius);
      background: var(--border-subtle);
      overflow: hidden;
    }
    .delta-fill { height: 100%; border-radius: var(--radius); }
    .delta-fill.good { background: var(--verdict-pass); }
    .delta-fill.bad { background: var(--verdict-fail); }
    .delta-fill.muted { background: var(--accent); }
    .table-tools {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
      margin-bottom: 8px;
    }
    .table-search {
      background: var(--bg-control);
      color: var(--text-primary);
      border: 1px solid var(--border-control);
      border-radius: var(--radius);
      padding: 5px 10px;
      font-size: 0.82rem;
      min-width: 210px;
    }
    .table-search:focus { border-color: var(--accent); }
    a:focus-visible,
    button:focus-visible,
    input:focus-visible,
    summary:focus-visible,
    .table-wrap:focus-visible,
    tbody tr.locatable:focus-visible,
    canvas#heatmap-canvas:focus-visible {
      outline: 2px solid var(--int-focus);
      outline-offset: 2px;
    }
    tbody tr.locatable:focus-visible {
      outline-offset: -2px;
      background: var(--int-hover-bg);
    }
    .table-wrap {
      overflow-x: auto;
      max-height: 520px;
      overflow-y: auto;
      border: 1px solid var(--border-subtle);
      border-radius: var(--radius);
    }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.84rem;
    }
    th, td {
      padding: 7px 9px;
      border-bottom: 1px solid var(--border-seam);
      text-align: left;
      vertical-align: top;
    }
    th {
      position: sticky;
      top: 0;
      z-index: 2;
      color: var(--text-secondary);
      font-weight: 600;
      background: var(--bg-header);
    }
    tbody tr.locatable { cursor: pointer; }
    tbody tr.locatable:hover { background: var(--int-hover-bg); }
    tbody tr.located-active {
      outline: 1px solid var(--accent);
      background: var(--int-selected-bg);
    }
    code {
      font-family: var(--font-mono);
      font-size: 0.81rem;
      color: var(--accent-fg);
    }
    .advice-list { margin: 6px 0 0; padding-left: 18px; font-size: 0.85rem; }
    .advice-list li { margin-bottom: 6px; }
    .disclaimer {
      border-left: 3px solid var(--verdict-warn);
      background: var(--verdict-warn-bg);
      padding: 12px 14px;
      border-radius: var(--radius);
      font-size: 0.84rem;
      color: var(--text-primary);
    }
    .muted { color: var(--text-muted); }
    .parse-warnings {
      border-color: var(--verdict-warn-border);
      background: var(--verdict-warn-bg);
    }
    .parse-warnings summary { cursor: pointer; color: var(--verdict-warn-fg); }
    .warn-list {
      margin: 8px 0 0;
      padding-left: 18px;
      font-size: 0.84rem;
      color: var(--text-primary);
    }
    .warn-list li { margin-bottom: 4px; word-break: break-word; }
    table.si-sortable th[data-sort] { padding: 0; user-select: none; }
    table.si-sortable th[data-sort] .sort-btn {
      display: flex;
      align-items: center;
      gap: 4px;
      width: 100%;
      padding: 7px 9px;
      background: transparent;
      border: none;
      color: inherit;
      font: inherit;
      text-align: left;
      cursor: pointer;
    }
    table.si-sortable th[data-sort] .sort-btn::after { content: "\2195"; color: var(--text-muted); }
    table.si-sortable th[data-dir="asc"] .sort-btn::after {
      content: "\2191"; color: var(--accent-fg);
    }
    table.si-sortable th[data-dir="desc"] .sort-btn::after {
      content: "\2193"; color: var(--accent-fg);
    }
    table.si-sortable th[data-sort] .sort-btn:focus-visible { outline-offset: -2px; }
    tr.row-fail td:first-child { box-shadow: inset 3px 0 0 var(--verdict-fail); }
    tr.row-pass td:first-child { box-shadow: inset 3px 0 0 var(--verdict-pass); }
    td.filter-empty-cell {
      text-align: center;
      padding: 14px 12px;
    }
    .filter-reset-btn {
      margin-left: 10px;
      padding: 3px 10px;
      font-size: 0.8rem;
    }
    @media print {
      body {
        background: var(--bg-recessed);
        color: var(--text-primary);
        padding: 0;
        max-width: none;
      }
      nav.report-nav, .header-actions, .table-tools, .canvas-footer { display: none !important; }
      .panel, .kpi-card { break-inside: avoid; border-color: var(--border-seam); }
      .table-wrap { max-height: none; overflow: visible; }
    }
"""
)

HTML_REPORT_APP_JS: str = r"""
    (function () {
      "use strict";
      const data = JSON.parse(document.getElementById("eprjphys-data").textContent);
      const MODES = [
        { key: "ir_drop_mv", label: "直流压降", unit: "mV" },
        { key: "current_density_a_per_mm2", label: "电流密度 |J|", unit: "A/mm²" },
        { key: "temp_rise_c", label: "温升 ΔT", unit: "°C" },
        { key: "return_path_splits", label: "回流跨分割", unit: "处" }
      ];

      // Precompute 256-entry little-endian RGBA LUT matching EDS Inferno heat ramp.
      const LUT_STOPS = [
        [0.00, [22, 11, 57]],
        [0.20, [66, 10, 104]],
        [0.42, [147, 38, 103]],
        [0.65, [221, 81, 58]],
        [0.84, [243, 120, 25]],
        [1.00, [252, 255, 164]]
      ];
      const COLOR_LUT = new Uint32Array(256);
      const lutBytes = new Uint8ClampedArray(COLOR_LUT.buffer);
      for (let i = 0; i < 256; i++) {
        const c = i / 255;
        let rgb = LUT_STOPS[LUT_STOPS.length - 1][1];
        for (let s = 0; s < LUT_STOPS.length - 1; s++) {
          const t0 = LUT_STOPS[s][0], c0 = LUT_STOPS[s][1];
          const t1 = LUT_STOPS[s + 1][0], c1 = LUT_STOPS[s + 1][1];
          if (c <= t1) {
            const f = (c - t0) / Math.max(1e-9, t1 - t0);
            rgb = [
              Math.round(c0[0] + f * (c1[0] - c0[0])),
              Math.round(c0[1] + f * (c1[1] - c0[1])),
              Math.round(c0[2] + f * (c1[2] - c0[2]))
            ];
            break;
          }
        }
        lutBytes[i * 4] = rgb[0];
        lutBytes[i * 4 + 1] = rgb[1];
        lutBytes[i * 4 + 2] = rgb[2];
        lutBytes[i * 4 + 3] = 255;
      }

      function isNonEmptyGrid(grid) {
        return (
          Array.isArray(grid) &&
          grid.length > 0 &&
          Array.isArray(grid[0]) &&
          grid[0].length > 0
        );
      }

      function isModeAvailable(layerObj, modeKey) {
        if (modeKey === "return_path_splits") return true;
        return Boolean(
          layerObj &&
          layerObj.fields &&
          isNonEmptyGrid(layerObj.fields[modeKey])
        );
      }

      function resolveAvailableMode(layerObj, preferredMode) {
        if (isModeAvailable(layerObj, preferredMode)) return preferredMode;
        const firstPopulated = MODES.find(
          (m) => m.key !== "return_path_splits" && isModeAvailable(layerObj, m.key)
        );
        return firstPopulated ? firstPopulated.key : "return_path_splits";
      }

      let activeLayerIdx = 0;
      let activeMode = resolveAvailableMode(
        Array.isArray(data.layers) && data.layers.length > 0 ? data.layers[0] : null,
        "ir_drop_mv"
      );
      let cachedStats = { min: 0, max: 1 };
      let zoom = 1.0;
      let panX = 0.0;
      let panY = 0.0;
      let pinnedTarget = null;
      let showHotspots = true;
      let showSplits = true;
      let showPatchVias = true;
      let rafPending = false;
      let hoverEvt = null;
      let hoverRaf = false;
      let dragging = false;
      let dragStartX = 0;
      let dragStartY = 0;
      let dragPanX = 0;
      let dragPanY = 0;

      const rasterCache = new Map();
      const canvas = document.getElementById("heatmap-canvas");
      const ctx = canvas.getContext("2d");
      const layerTabsEl = document.getElementById("layer-tabs");
      const modeTabsEl = document.getElementById("mode-tabs");
      const zoomLabelEl = document.getElementById("zoom-readout");

      function activeLayerObj() {
        return data.layers[activeLayerIdx] || null;
      }

      function getRaster(layerIdx, modeKey, grid) {
        const key = layerIdx + ":" + modeKey;
        if (rasterCache.has(key)) return rasterCache.get(key);
        const ny = grid.length;
        const nx = grid[0].length;
        let mn = Infinity, mx = -Infinity;
        for (let r = 0; r < ny; r++) {
          const row = grid[r];
          if (!Array.isArray(row)) continue;
          const cols = Math.min(nx, row.length);
          for (let c = 0; c < cols; c++) {
            const v = row[c];
            if (v !== null && Number.isFinite(v)) {
              if (v < mn) mn = v;
              if (v > mx) mx = v;
            }
          }
        }
        const stats = !Number.isFinite(mn)
          ? { min: 0, max: 1 }
          : (Math.abs(mx - mn) < 1e-9 ? { min: mn, max: mn + 1e-6 } : { min: mn, max: mx });
        const invSpan = 255.0 / Math.max(1e-9, stats.max - stats.min);

        const MAX_TEX = 4096;
        const stepX = nx > MAX_TEX ? Math.ceil(nx / MAX_TEX) : 1;
        const stepY = ny > MAX_TEX ? Math.ceil(ny / MAX_TEX) : 1;
        const outW = Math.max(1, Math.ceil(nx / stepX));
        const outH = Math.max(1, Math.ceil(ny / stepY));
        const off = document.createElement("canvas");
        off.width = outW;
        off.height = outH;
        const octx = off.getContext("2d");
        if (!octx) {
          const entry = { off, stats, nx: outW, ny: outH };
          rasterCache.set(key, entry);
          return entry;
        }
        const img = octx.createImageData(outW, outH);
        const words = new Uint32Array(img.data.buffer);
        // IR Y-up (`origin='lower'`): row 0 sits at bottom (`outH - 1`).
        if (stepX === 1 && stepY === 1) {
          for (let r = 0; r < ny; r++) {
            const row = grid[r];
            if (!Array.isArray(row)) continue;
            const cols = Math.min(nx, row.length);
            const dstOff = (ny - 1 - r) * nx;
            for (let c = 0; c < cols; c++) {
              const v = row[c];
              if (v === null || !Number.isFinite(v)) continue;
              let idx = Math.round((v - stats.min) * invSpan);
              if (idx < 0) idx = 0;
              else if (idx > 255) idx = 255;
              words[dstOff + c] = COLOR_LUT[idx];
            }
          }
        } else {
          for (let or = 0; or < outH; or++) {
            const r0 = or * stepY;
            const r1 = Math.min(ny, r0 + stepY);
            const dstOff = (outH - 1 - or) * outW;
            for (let oc = 0; oc < outW; oc++) {
              const c0 = oc * stepX;
              const c1 = Math.min(nx, c0 + stepX);
              let best = -Infinity;
              for (let r = r0; r < r1; r++) {
                const row = grid[r];
                if (!Array.isArray(row)) continue;
                const lim = Math.min(c1, row.length);
                for (let c = c0; c < lim; c++) {
                  const v = row[c];
                  if (v !== null && Number.isFinite(v) && v > best) best = v;
                }
              }
              if (!Number.isFinite(best)) continue;
              let idx = Math.round((best - stats.min) * invSpan);
              if (idx < 0) idx = 0;
              else if (idx > 255) idx = 255;
              words[dstOff + oc] = COLOR_LUT[idx];
            }
          }
        }
        octx.putImageData(img, 0, 0);
        const entry = { off, stats, nx: outW, ny: outH };
        rasterCache.set(key, entry);
        return entry;
      }

      function worldToCanvas(layerObj, xMm, yMm) {
        const dx = Math.max(1e-9, layerObj.x_max_mm - layerObj.x_min_mm);
        const dy = Math.max(1e-9, layerObj.y_max_mm - layerObj.y_min_mm);
        const u = (xMm - layerObj.x_min_mm) / dx;
        const v = (yMm - layerObj.y_min_mm) / dy;
        const bx = u * canvas.width;
        const by = (1.0 - v) * canvas.height;
        return [bx * zoom + panX, by * zoom + panY];
      }

      function canvasToWorld(layerObj, px, py) {
        const bx = (px - panX) / Math.max(1e-6, zoom);
        const by = (py - panY) / Math.max(1e-6, zoom);
        const u = bx / Math.max(1, canvas.width);
        const v = 1.0 - (by / Math.max(1, canvas.height));
        return [
          layerObj.x_min_mm + u * (layerObj.x_max_mm - layerObj.x_min_mm),
          layerObj.y_min_mm + v * (layerObj.y_max_mm - layerObj.y_min_mm)
        ];
      }

      function clampView() {
        zoom = Math.max(1.0, Math.min(16.0, zoom));
        if (zoom <= 1.0001) {
          zoom = 1.0;
          panX = 0.0;
          panY = 0.0;
        } else {
          const minX = canvas.width * (1.0 - zoom);
          const minY = canvas.height * (1.0 - zoom);
          panX = Math.min(0.0, Math.max(minX, panX));
          panY = Math.min(0.0, Math.max(minY, panY));
        }
        if (zoomLabelEl) zoomLabelEl.textContent = zoom.toFixed(1) + "x";
      }

      function scheduleDraw() {
        if (rafPending) return;
        rafPending = true;
        window.requestAnimationFrame(() => {
          rafPending = false;
          draw();
        });
      }

      const roNoteEl = document.getElementById("ro-note");
      const scalarLegendEl = document.getElementById("scalar-legend");
      const splitLegendEl = document.getElementById("split-legend");
      const splitCountEl = document.getElementById("split-count");

      function setLiveStatus(msg) {
        if (roNoteEl) roNoteEl.textContent = msg;
      }

      function resetHoverReadout() {
        hoverEvt = null;
        const rx = document.getElementById("ro-x");
        const ry = document.getElementById("ro-y");
        const rv = document.getElementById("ro-val");
        if (rx) rx.textContent = "-";
        if (ry) ry.textContent = "-";
        if (rv) rv.textContent = "-";
      }

      function ensureSplitsOverlayEnabled() {
        showSplits = true;
        const togSplitsEl = document.getElementById("tog-splits");
        if (togSplitsEl) togSplitsEl.checked = true;
      }

      function renderTabs() {
        const activeEl = document.activeElement;
        const focusLayer = Boolean(layerTabsEl && activeEl && layerTabsEl.contains(activeEl));
        const focusMode = Boolean(modeTabsEl && activeEl && modeTabsEl.contains(activeEl));

        layerTabsEl.setAttribute("role", "group");
        if (!layerTabsEl.getAttribute("aria-label")) {
          layerTabsEl.setAttribute("aria-label", "铜层");
        }
        modeTabsEl.setAttribute("role", "group");
        if (!modeTabsEl.getAttribute("aria-label")) {
          modeTabsEl.setAttribute("aria-label", "视图模式");
        }

        layerTabsEl.querySelectorAll("button").forEach((b) => b.remove());
        modeTabsEl.querySelectorAll("button").forEach((b) => b.remove());

        let activeLayerBtn = null;
        data.layers.forEach((layer, idx) => {
          const btn = document.createElement("button");
          const isActive = idx === activeLayerIdx;
          btn.type = "button";
          btn.className = "tab-btn" + (isActive ? " active" : "");
          btn.setAttribute("aria-pressed", isActive ? "true" : "false");
          btn.textContent = layer.layer;
          btn.addEventListener("click", () => {
            const prevMode = activeMode;
            activeLayerIdx = idx;
            activeMode = resolveAvailableMode(layer, activeMode);
            if (activeMode === "return_path_splits") ensureSplitsOverlayEnabled();
            resetHoverReadout();
            renderTabs();
            scheduleDraw();
            const modeMeta = MODES.find((m) => m.key === activeMode) || MODES[0];
            if (activeMode !== prevMode) {
              const prevMeta = MODES.find((m) => m.key === prevMode);
              setLiveStatus(
                "铜层 " + layer.layer + " 未计算" + (prevMeta ? prevMeta.label : prevMode) +
                "，已自动切换至模式 " + modeMeta.label + "。"
              );
            } else {
              setLiveStatus("铜层 " + layer.layer + "，模式 " + modeMeta.label + "。");
            }
          });
          layerTabsEl.appendChild(btn);
          if (isActive) activeLayerBtn = btn;
        });

        const currentLayer = activeLayerObj();
        let activeModeBtn = null;
        MODES.forEach((m) => {
          const btn = document.createElement("button");
          const available = isModeAvailable(currentLayer, m.key);
          const isActive = available && m.key === activeMode;
          btn.type = "button";
          btn.className = "tab-btn" + (isActive ? " active" : "");
          btn.setAttribute("aria-pressed", isActive ? "true" : "false");
          if (available) {
            btn.textContent = m.label;
            btn.addEventListener("click", () => {
              if (!isModeAvailable(activeLayerObj(), m.key)) return;
              activeMode = m.key;
              if (activeMode === "return_path_splits") ensureSplitsOverlayEnabled();
              resetHoverReadout();
              renderTabs();
              scheduleDraw();
              const layerObj = activeLayerObj();
              setLiveStatus(
                "铜层 " + (layerObj ? layerObj.layer : "无") + "，模式 " + m.label + "。"
              );
            });
          } else {
            btn.disabled = true;
            btn.setAttribute("aria-disabled", "true");
            btn.title = "当前铜层未计算" + m.label;
            btn.textContent = m.label + "（未计算）";
          }
          modeTabsEl.appendChild(btn);
          if (isActive) activeModeBtn = btn;
        });

        if (focusLayer && activeLayerBtn) activeLayerBtn.focus();
        else if (focusMode && activeModeBtn) activeModeBtn.focus();
      }

      function drawOverlays(layerObj) {
        if (showSplits && Array.isArray(data.crossings)) {
          for (let i = 0; i < data.crossings.length; i++) {
            const cr = data.crossings[i];
            if (
              activeMode !== "return_path_splits" &&
              cr.layer !== layerObj.layer &&
              cr.ref_layer !== layerObj.layer
            ) continue;
            const p0 = worldToCanvas(layerObj, cr.start_mm[0], cr.start_mm[1]);
            const p1 = worldToCanvas(layerObj, cr.end_mm[0], cr.end_mm[1]);
            ctx.strokeStyle = "#f87171";
            ctx.lineWidth = 2.6;
            ctx.beginPath();
            if (cr.kind === "layer_transition") {
              ctx.arc(p0[0], p0[1], 5, 0, Math.PI * 2);
            } else {
              ctx.moveTo(p0[0], p0[1]);
              ctx.lineTo(p1[0], p1[1]);
            }
            ctx.stroke();

            if (cr.stitch_mm) {
              const sp = worldToCanvas(layerObj, cr.stitch_mm[0], cr.stitch_mm[1]);
              ctx.fillStyle = "#38bdf8";
              ctx.beginPath();
              ctx.arc(sp[0], sp[1], 4.5, 0, Math.PI * 2);
              ctx.fill();
              ctx.strokeStyle = "#0f172a";
              ctx.lineWidth = 1.5;
              ctx.stroke();
            }
          }
        }

        if (showHotspots && Array.isArray(data.hotspots)) {
          for (let i = 0; i < data.hotspots.length; i++) {
            const hs = data.hotspots[i];
            if (hs.layer && hs.layer !== layerObj.layer && data.layers.length > 1) continue;
            const pt = worldToCanvas(layerObj, hs.x_mm, hs.y_mm);
            ctx.save();
            ctx.beginPath();
            ctx.arc(pt[0], pt[1], 5.5, 0, Math.PI * 2);
            ctx.strokeStyle = "#fbbf24";
            ctx.lineWidth = 1.8;
            ctx.stroke();
            ctx.fillStyle = "#fef08a";
            ctx.font = "bold 9px monospace";
            ctx.fillText("#" + hs.rank, pt[0] + 7, pt[1] - 4);
            ctx.restore();
          }
        }

        if (showPatchVias && Array.isArray(data.patch_vias)) {
          data.patch_vias.forEach((pv, idx) => {
            const pt = worldToCanvas(layerObj, pv.x_mm, pv.y_mm);
            ctx.save();
            ctx.beginPath();
            ctx.setLineDash(pv.status === "applied" ? [] : [3, 2]);
            ctx.arc(pt[0], pt[1], 7, 0, Math.PI * 2);
            ctx.strokeStyle =
              pv.status === "applied" ? "#22c55e" :
              pv.status === "rolled_back" ? "#ef4444" : "#38bdf8";
            ctx.lineWidth = 2;
            ctx.stroke();
            ctx.setLineDash([]);
            ctx.fillStyle = "#0f172a";
            ctx.beginPath();
            ctx.arc(pt[0], pt[1], 3.2, 0, Math.PI * 2);
            ctx.fill();
            ctx.fillStyle = "#f8fafc";
            ctx.font = "bold 9px monospace";
            ctx.fillText("P" + (idx + 1), pt[0] + 8, pt[1] - 5);
            ctx.restore();
          });
        }

        if (pinnedTarget) {
          const pt = worldToCanvas(layerObj, pinnedTarget.x, pinnedTarget.y);
          ctx.save();
          ctx.strokeStyle = "#38bdf8";
          ctx.lineWidth = 1.5;
          ctx.setLineDash([4, 3]);
          ctx.beginPath();
          ctx.moveTo(0, pt[1]); ctx.lineTo(canvas.width, pt[1]);
          ctx.moveTo(pt[0], 0); ctx.lineTo(pt[0], canvas.height);
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.beginPath();
          ctx.arc(pt[0], pt[1], 11, 0, Math.PI * 2);
          ctx.lineWidth = 2.2;
          ctx.stroke();
          if (pinnedTarget.label) {
            ctx.font = "600 11px sans-serif";
            const text = pinnedTarget.label;
            const tw = Math.min(260, ctx.measureText(text).width + 14);
            const lx = Math.max(6, Math.min(canvas.width - tw - 6, pt[0] + 14));
            const ly = Math.max(22, Math.min(canvas.height - 10, pt[1] - 10));
            ctx.fillStyle = "rgba(15, 23, 42, 0.88)";
            ctx.fillRect(lx, ly - 14, tw, 20);
            ctx.strokeStyle = "#38bdf8";
            ctx.lineWidth = 1;
            ctx.strokeRect(lx, ly - 14, tw, 20);
            ctx.fillStyle = "#f8fafc";
            ctx.fillText(text, lx + 6, ly, tw - 12);
          }
          ctx.restore();
        }
      }

      function draw() {
        const layerObj = activeLayerObj();
        const modeMeta = MODES.find((m) => m.key === activeMode) || MODES[0];
        ctx.fillStyle = "#070d1a";
        ctx.fillRect(0, 0, canvas.width, canvas.height);

        document.getElementById("ro-layer").textContent = layerObj ? layerObj.layer : "无";
        document.getElementById("ro-mode").textContent = modeMeta.label;
        document.getElementById("cb-unit").textContent = modeMeta.unit;

        if (!layerObj) {
          if (scalarLegendEl) scalarLegendEl.hidden = false;
          if (splitLegendEl) splitLegendEl.hidden = true;
          document.getElementById("cb-min").textContent = "-";
          document.getElementById("cb-max").textContent = "-";
          document.getElementById("cb-unit").textContent = "-";
          ctx.fillStyle = "#94a3b8";
          ctx.font = "14px sans-serif";
          ctx.fillText("未提供铜层物理场图。", 24, 40);
          canvas.setAttribute("aria-label", "热力图画布：未提供铜层物理场图");
          return;
        }

        const grid =
          activeMode === "return_path_splits"
            ? null
            : (layerObj.fields && layerObj.fields[activeMode]);
        const isSplitMode = activeMode === "return_path_splits";
        if (scalarLegendEl) scalarLegendEl.hidden = isSplitMode;
        if (splitLegendEl) splitLegendEl.hidden = !isSplitMode;
        let shouldDrawOverlays = true;
        if (isNonEmptyGrid(grid)) {
          const raster = getRaster(activeLayerIdx, activeMode, grid);
          cachedStats = raster.stats;
          document.getElementById("cb-min").textContent = cachedStats.min.toFixed(2);
          document.getElementById("cb-max").textContent = cachedStats.max.toFixed(2);
          canvas.setAttribute(
            "aria-label",
            layerObj.layer + " " + modeMeta.label + "热力图，范围 " +
            cachedStats.min.toFixed(2) + " 至 " + cachedStats.max.toFixed(2) +
            " " + modeMeta.unit + "，缩放 " + zoom.toFixed(1) + "x"
          );
          ctx.save();
          ctx.imageSmoothingEnabled = false;
          ctx.drawImage(
            raster.off,
            panX,
            panY,
            canvas.width * zoom,
            canvas.height * zoom
          );
          ctx.restore();
        } else if (isSplitMode) {
          document.getElementById("cb-min").textContent = "0";
          const nCrossings = Array.isArray(data.crossings) ? data.crossings.length : 0;
          document.getElementById("cb-max").textContent = String(nCrossings);
          if (splitCountEl) splitCountEl.textContent = nCrossings + " 处";
          canvas.setAttribute(
            "aria-label",
            showSplits
              ? layerObj.layer + " " + modeMeta.label + "视图，" +
                nCrossings + " 处跨分割，缩放 " + zoom.toFixed(1) + "x"
              : layerObj.layer + " " + modeMeta.label + "视图：已隐藏跨分割标记（共 " +
                nCrossings + " 处），请勾选跨分割以显示"
          );
          ctx.strokeStyle = "#1e293b";
          ctx.lineWidth = 1;
          for (let i = 1; i < 8; i++) {
            ctx.beginPath();
            ctx.moveTo((canvas.width * i) / 8, 0);
            ctx.lineTo((canvas.width * i) / 8, canvas.height);
            ctx.stroke();
          }
          for (let j = 1; j < 5; j++) {
            ctx.beginPath();
            ctx.moveTo(0, (canvas.height * j) / 5);
            ctx.lineTo(canvas.width, (canvas.height * j) / 5);
            ctx.stroke();
          }
          if (!showSplits) {
            ctx.save();
            const notice = "已隐藏跨分割标记，请勾选上方“跨分割”以显示";
            ctx.font = "14px sans-serif";
            const tw = ctx.measureText(notice).width + 28;
            const bx = (canvas.width - tw) * 0.5;
            const by = canvas.height * 0.5 - 18;
            ctx.fillStyle = "rgba(15, 23, 42, 0.9)";
            ctx.fillRect(bx, by, tw, 36);
            ctx.strokeStyle = "#475569";
            ctx.lineWidth = 1;
            ctx.strokeRect(bx, by, tw, 36);
            ctx.fillStyle = "#e2e8f0";
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            ctx.fillText(notice, canvas.width * 0.5, canvas.height * 0.5);
            ctx.restore();
          }
        } else {
          shouldDrawOverlays = false;
          document.getElementById("cb-min").textContent = "-";
          document.getElementById("cb-max").textContent = "-";
          document.getElementById("cb-unit").textContent = "-";
          canvas.setAttribute(
            "aria-label",
            layerObj.layer + " " + modeMeta.label + "：当前铜层未计算该物理场"
          );
          ctx.save();
          ctx.fillStyle = "#94a3b8";
          ctx.font = "15px sans-serif";
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText("当前铜层未计算该物理场", canvas.width * 0.5, canvas.height * 0.5);
          ctx.restore();
        }

        if (shouldDrawOverlays) {
          drawOverlays(layerObj);
        }
        if (typeof window.__epStampCanvas === "function") {
          window.__epStampCanvas(canvas);
        }
      }

      function updateReadoutAtCanvasPoint(px, py) {
        const layerObj = activeLayerObj();
        if (!layerObj) return null;
        const world = canvasToWorld(layerObj, px, py);
        const xMm = world[0], yMm = world[1];

        document.getElementById("ro-x").textContent = xMm.toFixed(2);
        document.getElementById("ro-y").textContent = yMm.toFixed(2);

        const modeMeta = MODES.find((m) => m.key === activeMode) || MODES[0];
        const grid =
          activeMode === "return_path_splits"
            ? null
            : (layerObj.fields && layerObj.fields[activeMode]);
        let valText = "";
        if (isNonEmptyGrid(grid)) {
          const ny = grid.length;
          const nx = grid[0].length;
          const bx = (px - panX) / Math.max(1e-6, zoom);
          const by = (py - panY) / Math.max(1e-6, zoom);
          const col = Math.max(0, Math.min(nx - 1, Math.floor((bx / canvas.width) * nx)));
          const row = Math.max(0, Math.min(ny - 1, ny - 1 - Math.floor((by / canvas.height) * ny)));
          const rowArr = Array.isArray(grid[row]) ? grid[row] : null;
          const val = rowArr && col < rowArr.length ? rowArr[col] : null;
          valText =
            val === null || val === undefined || !Number.isFinite(val)
              ? "无铜皮"
              : val.toFixed(3) + " " + modeMeta.unit;
        } else if (activeMode === "return_path_splits") {
          let nearest = null;
          let bestDist = 3.0;
          const crossings = Array.isArray(data.crossings) ? data.crossings : [];
          crossings.forEach((cr) => {
            const xy = cr.stitch_mm || cr.start_mm;
            const d = Math.hypot(xy[0] - xMm, xy[1] - yMm);
            if (d < bestDist) {
              bestDist = d;
              nearest = cr;
            }
          });
          valText = nearest
            ? nearest.net +
              " (" +
              (nearest.kind_label || "回流路径不连续") +
              ", " +
              nearest.length_mm +
              " mm)"
            : "附近无跨分割";
        } else {
          valText = "未计算";
        }
        document.getElementById("ro-val").textContent = valText;
        return { layer: layerObj.layer, mode: modeMeta.label, xMm, yMm, valText };
      }

      function updateHoverReadout(evt) {
        const rect = canvas.getBoundingClientRect();
        const px = ((evt.clientX - rect.left) / Math.max(1, rect.width)) * canvas.width;
        const py = ((evt.clientY - rect.top) / Math.max(1, rect.height)) * canvas.height;
        updateReadoutAtCanvasPoint(px, py);
      }

      function updateCenterReadout(actionLabel) {
        const info = updateReadoutAtCanvasPoint(canvas.width * 0.5, canvas.height * 0.5);
        if (!info) return;
        setLiveStatus(
          actionLabel + "：" + info.layer + "，" + info.mode +
          "，缩放 " + zoom.toFixed(1) + "x，中心 (" +
          info.xMm.toFixed(2) + ", " + info.yMm.toFixed(2) + ") mm，" + info.valText
        );
      }

      canvas.addEventListener("mousemove", (evt) => {
        if (dragging) {
          const rect = canvas.getBoundingClientRect();
          const sx = canvas.width / Math.max(1, rect.width);
          const sy = canvas.height / Math.max(1, rect.height);
          panX = dragPanX + (evt.clientX - dragStartX) * sx;
          panY = dragPanY + (evt.clientY - dragStartY) * sy;
          clampView();
          scheduleDraw();
          return;
        }
        hoverEvt = evt;
        if (!hoverRaf) {
          hoverRaf = true;
          window.requestAnimationFrame(() => {
            hoverRaf = false;
            if (hoverEvt) updateHoverReadout(hoverEvt);
          });
        }
      });

      canvas.addEventListener("mousedown", (evt) => {
        if (evt.button !== 0 || zoom <= 1.0) return;
        dragging = true;
        dragStartX = evt.clientX;
        dragStartY = evt.clientY;
        dragPanX = panX;
        dragPanY = panY;
        canvas.style.cursor = "grabbing";
      });

      window.addEventListener("mouseup", () => {
        if (!dragging) return;
        dragging = false;
        canvas.style.cursor = "crosshair";
      });

      canvas.addEventListener("wheel", (evt) => {
        evt.preventDefault();
        const rect = canvas.getBoundingClientRect();
        const px = ((evt.clientX - rect.left) / Math.max(1, rect.width)) * canvas.width;
        const py = ((evt.clientY - rect.top) / Math.max(1, rect.height)) * canvas.height;
        const factor = evt.deltaY < 0 ? 1.25 : 0.8;
        const nextZoom = Math.max(1.0, Math.min(16.0, zoom * factor));
        const ratio = nextZoom / zoom;
        panX = px - (px - panX) * ratio;
        panY = py - (py - panY) * ratio;
        zoom = nextZoom;
        clampView();
        scheduleDraw();
      }, { passive: false });

      canvas.addEventListener("dblclick", () => {
        zoom = 1.0;
        panX = 0.0;
        panY = 0.0;
        pinnedTarget = null;
        clampView();
        scheduleDraw();
        updateCenterReadout("已重置视图");
      });

      canvas.addEventListener("keydown", (evt) => {
        const step = Math.max(24, Math.round(canvas.width * 0.08));
        if (evt.key === "ArrowLeft") {
          evt.preventDefault();
          panX += step;
          clampView();
          scheduleDraw();
          updateCenterReadout("已向左平移");
        } else if (evt.key === "ArrowRight") {
          evt.preventDefault();
          panX -= step;
          clampView();
          scheduleDraw();
          updateCenterReadout("已向右平移");
        } else if (evt.key === "ArrowUp") {
          evt.preventDefault();
          panY += step;
          clampView();
          scheduleDraw();
          updateCenterReadout("已向上平移");
        } else if (evt.key === "ArrowDown") {
          evt.preventDefault();
          panY -= step;
          clampView();
          scheduleDraw();
          updateCenterReadout("已向下平移");
        } else if (evt.key === "+" || evt.key === "=") {
          evt.preventDefault();
          zoomBy(1.35);
          updateCenterReadout("已放大");
        } else if (evt.key === "-" || evt.key === "_") {
          evt.preventDefault();
          zoomBy(1 / 1.35);
          updateCenterReadout("已缩小");
        } else if (evt.key === "0" || evt.key === "Home") {
          evt.preventDefault();
          zoom = 1.0;
          panX = 0.0;
          panY = 0.0;
          pinnedTarget = null;
          clampView();
          scheduleDraw();
          updateCenterReadout("已重置视图");
        }
      });

      function zoomBy(factor) {
        const cx = canvas.width * 0.5;
        const cy = canvas.height * 0.5;
        const nextZoom = Math.max(1.0, Math.min(16.0, zoom * factor));
        const ratio = nextZoom / zoom;
        panX = cx - (cx - panX) * ratio;
        panY = cy - (cy - panY) * ratio;
        zoom = nextZoom;
        clampView();
        scheduleDraw();
      }

      function prefersReducedMotion() {
        if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
          return false;
        }
        const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
        return Boolean(mq && mq.matches);
      }

      function syncReportNavOffset() {
        const nav = document.querySelector("nav.report-nav");
        if (!nav || typeof nav.getBoundingClientRect !== "function") return;
        const height = Math.ceil(nav.getBoundingClientRect().height);
        if (height > 0) {
          document.documentElement.style.setProperty("--report-nav-offset", (height + 12) + "px");
        }
      }

      function locateOnCanvas(layerName, xMm, yMm, label) {
        if (!data.layers.length) return;
        const foundIdx = data.layers.findIndex((l) => l.layer === layerName);
        if (foundIdx >= 0) {
          activeLayerIdx = foundIdx;
          activeMode = resolveAvailableMode(data.layers[foundIdx], activeMode);
          renderTabs();
        }
        const layerObj = activeLayerObj();
        if (!layerObj) return;
        zoom = Math.max(zoom, 3.0);
        const dx = Math.max(1e-9, layerObj.x_max_mm - layerObj.x_min_mm);
        const dy = Math.max(1e-9, layerObj.y_max_mm - layerObj.y_min_mm);
        const bx = ((xMm - layerObj.x_min_mm) / dx) * canvas.width;
        const by = (1.0 - (yMm - layerObj.y_min_mm) / dy) * canvas.height;
        panX = canvas.width * 0.5 - bx * zoom;
        panY = canvas.height * 0.5 - by * zoom;
        pinnedTarget = { x: xMm, y: yMm, label: label || "" };
        clampView();
        scheduleDraw();
        const pt = worldToCanvas(layerObj, xMm, yMm);
        const info = updateReadoutAtCanvasPoint(pt[0], pt[1]);
        setLiveStatus(
          "已定位 " + (label || "目标") + "（" + layerObj.layer +
          "，坐标 " + xMm.toFixed(2) + ", " + yMm.toFixed(2) + " mm" +
          (info ? "，" + info.valText : "") + "）"
        );
        const panel = document.getElementById("heatmap-panel");
        if (panel && typeof panel.scrollIntoView === "function") {
          panel.scrollIntoView({
            behavior: prefersReducedMotion() ? "auto" : "smooth",
            block: "nearest"
          });
        }
      }

      const btnZoomIn = document.getElementById("btn-zoom-in");
      const btnZoomOut = document.getElementById("btn-zoom-out");
      const btnZoomReset = document.getElementById("btn-zoom-reset");
      if (btnZoomIn) {
        btnZoomIn.addEventListener("click", () => {
          zoomBy(1.35);
          setLiveStatus("已放大至 " + zoom.toFixed(1) + "x");
        });
      }
      if (btnZoomOut) {
        btnZoomOut.addEventListener("click", () => {
          zoomBy(1 / 1.35);
          setLiveStatus("已缩小至 " + zoom.toFixed(1) + "x");
        });
      }
      if (btnZoomReset) {
        btnZoomReset.addEventListener("click", () => {
          zoom = 1.0;
          panX = 0.0;
          panY = 0.0;
          pinnedTarget = null;
          clampView();
          scheduleDraw();
          setLiveStatus("已重置视图至 " + zoom.toFixed(1) + "x");
        });
      }

      const bindToggle = (id, setter) => {
        const el = document.getElementById(id);
        if (!el) return;
        el.addEventListener("change", () => { setter(Boolean(el.checked)); scheduleDraw(); });
      };
      bindToggle("tog-hotspots", (v) => { showHotspots = v; });
      bindToggle("tog-splits", (v) => {
        showSplits = v;
        if (activeMode === "return_path_splits") {
          setLiveStatus(
            v
              ? "已显示回流跨分割标记。"
              : "当前处于回流跨分割模式，已隐藏跨分割标记；请重新勾选“跨分割”以显示。"
          );
        }
      });
      bindToggle("tog-patch-vias", (v) => { showPatchVias = v; });

      const btnTheme = document.getElementById("btn-theme-toggle");
      if (btnTheme) {
        btnTheme.addEventListener("click", () => {
          const root = document.documentElement;
          const next = root.getAttribute("data-theme") === "light" ? "dark" : "light";
          root.setAttribute("data-theme", next);
          btnTheme.setAttribute("aria-pressed", next === "light" ? "true" : "false");
          btnTheme.textContent = next === "light" ? "深色主题" : "浅色主题";
          setLiveStatus(next === "light" ? "已切换至浅色主题" : "已切换至深色主题");
        });
      }
      const btnPrint = document.getElementById("btn-print-report");
      if (btnPrint) btnPrint.addEventListener("click", () => window.print());

      // Click- and keyboard-to-locate from Hotspot / Via table rows.
      function activateLocatableRow(tr) {
        const x = parseFloat(tr.getAttribute("data-locate-x") || "");
        const y = parseFloat(tr.getAttribute("data-locate-y") || "");
        if (!Number.isFinite(x) || !Number.isFinite(y)) return;
        document.querySelectorAll("tr.located-active").forEach(
          (r) => r.classList.remove("located-active")
        );
        tr.classList.add("located-active");
        locateOnCanvas(
          tr.getAttribute("data-locate-layer") || "",
          x,
          y,
          tr.getAttribute("data-locate-label") || ""
        );
      }
      document.querySelectorAll("tr.locatable[data-locate-x][data-locate-y]").forEach((tr) => {
        tr.addEventListener("click", () => activateLocatableRow(tr));
        tr.addEventListener("keydown", (evt) => {
          if (evt.key === "Enter" || evt.key === " " || evt.key === "Spacebar") {
            evt.preventDefault();
            activateLocatableRow(tr);
          }
        });
      });

      // Live search & fail-only filter for drill-down tables.
      document.querySelectorAll("[data-filter-table]").forEach((bar) => {
        const tableId = bar.getAttribute("data-filter-table");
        const table = tableId ? document.getElementById(tableId) : null;
        if (!table || !table.tBodies[0]) return;
        const tbody = table.tBodies[0];
        const input = bar.querySelector("input.table-search");
        const failOnly = bar.querySelector("input[data-fail-only]");
        const countEl = bar.querySelector("[data-filter-count]");
        const getColSpan = () => {
          const headerRow = table.tHead && table.tHead.rows[0];
          if (headerRow && headerRow.cells.length > 0) return headerRow.cells.length;
          const firstDataRow = Array.from(tbody.rows).find(
            (r) => !r.classList.contains("filter-empty-row") && r.cells.length > 1
          );
          return firstDataRow ? firstDataRow.cells.length : 1;
        };
        let emptyRow = tbody.querySelector("tr.filter-empty-row");
        const ensureEmptyRow = () => {
          if (emptyRow) return emptyRow;
          emptyRow = document.createElement("tr");
          emptyRow.className = "filter-empty-row";
          emptyRow.hidden = true;
          const td = document.createElement("td");
          td.colSpan = getColSpan();
          td.className = "filter-empty-cell";
          const msg = document.createElement("span");
          msg.className = "muted";
          msg.textContent = "没有符合当前筛选条件的行。";
          const resetBtn = document.createElement("button");
          resetBtn.type = "button";
          resetBtn.className = "ctrl-btn filter-reset-btn";
          resetBtn.textContent = "清除筛选";
          resetBtn.addEventListener("click", () => {
            if (input) input.value = "";
            if (failOnly) failOnly.checked = false;
            applyFilter();
            if (input) input.focus();
          });
          td.appendChild(msg);
          td.appendChild(resetBtn);
          emptyRow.appendChild(td);
          tbody.appendChild(emptyRow);
          return emptyRow;
        };
        const applyFilter = () => {
          const q = (input ? input.value : "").trim().toLowerCase();
          const onlyBad = Boolean(failOnly && failOnly.checked);
          const rows = Array.from(tbody.rows).filter(
            (r) => !r.classList.contains("filter-empty-row") && r.cells.length > 1
          );
          let shown = 0;
          for (let i = 0; i < rows.length; i++) {
            const r = rows[i];
            const matchText = !q || (r.textContent || "").toLowerCase().indexOf(q) !== -1;
            const matchFail = !onlyBad || r.classList.contains("row-fail");
            const vis = matchText && matchFail;
            r.hidden = !vis;
            if (vis) shown++;
          }
          if (rows.length > 0 && shown === 0) {
            const er = ensureEmptyRow();
            er.hidden = false;
            if (er.parentNode === tbody && tbody.lastElementChild !== er) {
              tbody.appendChild(er);
            }
          } else if (emptyRow) {
            emptyRow.hidden = true;
          }
          if (countEl) countEl.textContent = shown + " / " + rows.length + " 行";
        };
        if (input) input.addEventListener("input", applyFilter);
        if (failOnly) failOnly.addEventListener("change", applyFilter);
      });

      // Click- and keyboard-to-sort for SI tables using DocumentFragment batching.
      document.querySelectorAll("table.si-sortable").forEach((table) => {
        const headers = table.querySelectorAll("th[data-sort]");
        headers.forEach((th, fallbackIdx) => {
          const trigger = th.querySelector("button.sort-btn") || th;
          trigger.addEventListener("click", () => {
            const tbody = table.tBodies[0];
            if (!tbody) return;
            const colIdx = typeof th.cellIndex === "number" && th.cellIndex >= 0
              ? th.cellIndex
              : fallbackIdx;
            const emptyRow = tbody.querySelector("tr.filter-empty-row");
            const rows = Array.from(tbody.rows).filter(
              (r) => !r.classList.contains("filter-empty-row") && r.cells.length > 1
            );
            const numeric = th.getAttribute("data-sort") === "num";
            const dir = th.getAttribute("data-dir") === "asc" ? "desc" : "asc";
            headers.forEach((h) => {
              h.removeAttribute("data-dir");
              h.setAttribute("aria-sort", "none");
            });
            th.setAttribute("data-dir", dir);
            th.setAttribute("aria-sort", dir === "asc" ? "ascending" : "descending");
            const keyOf = (row) => {
              const cell = row.cells[colIdx];
              if (!cell) return numeric ? -Infinity : "";
              if (numeric) {
                const v = parseFloat(cell.getAttribute("data-sort-value") || "");
                return Number.isFinite(v) ? v : -Infinity;
              }
              return (cell.textContent || "").trim().toLowerCase();
            };
            rows.sort((a, b) => {
              const ka = keyOf(a);
              const kb = keyOf(b);
              const cmp = ka < kb ? -1 : (ka > kb ? 1 : 0);
              return dir === "asc" ? cmp : -cmp;
            });
            const frag = document.createDocumentFragment();
            rows.forEach((r) => frag.appendChild(r));
            if (emptyRow) frag.appendChild(emptyRow);
            tbody.appendChild(frag);
          });
        });
      });

      syncReportNavOffset();
      window.addEventListener("load", syncReportNavOffset);
      window.addEventListener("resize", syncReportNavOffset);
      renderTabs();
      clampView();
      draw();
    })();
"""
