"""Offline CSS and interactive canvas/table JS assets for interactive HTML reports.

Guarantees:
- 100% offline: zero external URLs, fonts, or CDN references.
- High-performance offscreen `ImageData` + 256-entry `Uint32Array` LUT heatmap
  rendering (single GPU-accelerated `drawImage` per frame) with smooth wheel
  zoom, drag pan, `requestAnimationFrame` coalescing, overlay toggles, click-to-
  locate reticles, and `DocumentFragment`-batched table filtering/sorting.
"""

from __future__ import annotations

HTML_REPORT_CSS: str = r"""
    :root, [data-theme="dark"] {
      --bg: #0b1220;
      --surface: #111c33;
      --card: #172542;
      --card-elev: #1c2d4f;
      --canvas-bg: #070d1a;
      --border: #263659;
      --border-soft: rgba(148, 163, 184, 0.16);
      --text: #e2e8f0;
      --heading: #f8fafc;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-solid: #0369a1;
      --good: #22c55e;
      --good-fg: #86efac;
      --good-bg: rgba(34, 197, 94, 0.16);
      --warn: #f59e0b;
      --warn-fg: #fcd34d;
      --warn-bg: rgba(245, 158, 11, 0.18);
      --bad: #ef4444;
      --bad-fg: #fca5a5;
      --bad-bg: rgba(239, 68, 68, 0.18);
      --code-fg: #7dd3fc;
    }
    [data-theme="light"] {
      --bg: #f1f5f9;
      --surface: #ffffff;
      --card: #f8fafc;
      --card-elev: #eef2f7;
      --canvas-bg: #101828;
      --border: #cbd5e1;
      --border-soft: rgba(15, 23, 42, 0.08);
      --text: #0f172a;
      --heading: #020617;
      --muted: #475569;
      --accent: #0369a1;
      --accent-solid: #0369a1;
      --good: #16a34a;
      --good-fg: #15803d;
      --good-bg: rgba(22, 163, 74, 0.12);
      --warn: #d97706;
      --warn-fg: #b45309;
      --warn-bg: rgba(217, 119, 6, 0.13);
      --bad: #dc2626;
      --bad-fg: #b91c1c;
      --bad-bg: rgba(220, 38, 38, 0.12);
      --code-fg: #0369a1;
    }
    * { box-sizing: border-box; }
    html { scroll-behavior: smooth; }
    body {
      margin: 0;
      padding: 18px 24px 48px;
      max-width: 1320px;
      margin-left: auto;
      margin-right: auto;
      font-family:
        ui-sans-serif, system-ui, -apple-system, "Segoe UI",
        "PingFang SC", "Microsoft YaHei", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.48;
      font-variant-numeric: tabular-nums;
    }
    header.report-header {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 12px;
      margin-bottom: 14px;
    }
    .header-actions {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }
    h1 { margin: 0; font-size: 1.38rem; color: var(--heading); letter-spacing: -0.01em; }
    h2 {
      margin: 0 0 12px;
      font-size: 1.08rem;
      color: var(--heading);
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }
    h3 { margin: 16px 0 8px; font-size: 0.94rem; color: var(--text); }
    .meta { font-size: 0.84rem; color: var(--muted); }
    .tier-tag {
      display: inline-block;
      font-size: 0.7rem;
      font-weight: 700;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      padding: 2px 7px;
      border-radius: 4px;
      background: var(--card-elev);
      color: var(--accent);
      border: 1px solid var(--border);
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
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      box-shadow: 0 4px 14px rgba(0, 0, 0, 0.16);
    }
    nav.report-nav a {
      color: var(--text);
      text-decoration: none;
      font-size: 0.82rem;
      padding: 4px 10px;
      border-radius: 6px;
      background: var(--card);
      border: 1px solid var(--border);
      transition: border-color 120ms ease, background 120ms ease;
    }
    nav.report-nav a:hover {
      border-color: var(--accent);
      color: var(--accent);
    }
    .panel {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px;
      margin-bottom: 16px;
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
      background: var(--good-bg); color: var(--good-fg); border: 1px solid var(--good);
    }
    .verdict-pill.warn {
      background: var(--warn-bg); color: var(--warn-fg); border: 1px solid var(--warn);
    }
    .verdict-pill.error {
      background: var(--bad-bg); color: var(--bad-fg); border: 1px solid var(--bad);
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
      color: var(--muted);
      margin-right: 4px;
      font-weight: 600;
    }
    button.tab-btn, button.ctrl-btn {
      background: var(--card);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 5px 11px;
      font-size: 0.82rem;
      cursor: pointer;
      transition: background 110ms ease, border-color 110ms ease;
    }
    button.tab-btn:hover, button.ctrl-btn:hover { border-color: var(--accent); }
    button.tab-btn.active {
      background: var(--accent-solid);
      border-color: var(--accent);
      color: #ffffff;
      font-weight: 600;
    }
    .overlay-toggles {
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      align-items: center;
      font-size: 0.82rem;
      color: var(--muted);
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
      background: var(--canvas-bg);
      border: 1px solid var(--border);
      border-radius: 8px;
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
      color: var(--muted);
    }
    .side-box {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 12px;
      font-size: 0.84rem;
    }
    .readout-row {
      display: flex;
      justify-content: space-between;
      gap: 8px;
      padding: 5px 0;
      border-bottom: 1px dashed var(--border);
    }
    .readout-row:last-of-type { border-bottom: none; }
    .colorbar {
      height: 14px;
      border-radius: 4px;
      margin: 10px 0 4px;
      background: linear-gradient(90deg, #160b39, #420a68, #932667, #dd513a, #f37819, #fcffa4);
    }
    .cb-labels {
      display: flex;
      justify-content: space-between;
      font-size: 0.76rem;
      color: var(--muted);
    }
    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
      gap: 10px;
      margin-bottom: 12px;
    }
    .kpi-card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 10px 12px;
    }
    .kpi-card.accent-good { border-top: 3px solid var(--good); }
    .kpi-card.accent-warn { border-top: 3px solid var(--warn); }
    .kpi-card.accent-bad { border-top: 3px solid var(--bad); }
    .kpi-label { font-size: 0.76rem; color: var(--muted); }
    .kpi-val { font-size: 1.06rem; font-weight: 700; margin: 4px 0 6px; color: var(--heading); }
    .badge {
      display: inline-block;
      font-size: 0.75rem;
      padding: 2px 7px;
      border-radius: 999px;
      font-weight: 600;
    }
    .badge.good { background: var(--good-bg); color: var(--good-fg); }
    .badge.warn { background: var(--warn-bg); color: var(--warn-fg); }
    .badge.bad { background: var(--bad-bg); color: var(--bad-fg); }
    .badge.muted { background: rgba(148, 163, 184, 0.16); color: var(--muted); }
    .comp-meta { display: inline-flex; gap: 6px; margin-left: 8px; vertical-align: middle; }
    .delta-bar {
      margin-top: 7px;
      height: 5px;
      border-radius: 3px;
      background: rgba(148, 163, 184, 0.2);
      overflow: hidden;
    }
    .delta-fill { height: 100%; border-radius: 3px; }
    .delta-fill.good { background: var(--good); }
    .delta-fill.bad { background: var(--bad); }
    .delta-fill.muted { background: var(--accent); }
    .table-tools {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
      margin-bottom: 8px;
    }
    .table-search {
      background: var(--card);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 5px 10px;
      font-size: 0.82rem;
      min-width: 210px;
    }
    .table-search:focus { border-color: var(--accent); }
    a:focus-visible,
    button:focus-visible,
    input:focus-visible,
    summary:focus-visible,
    tbody tr.locatable:focus-visible,
    canvas#heatmap-canvas:focus-visible {
      outline: 2px solid var(--accent);
      outline-offset: 2px;
    }
    tbody tr.locatable:focus-visible {
      outline-offset: -2px;
      background: var(--card-elev);
    }
    .table-wrap {
      overflow-x: auto;
      max-height: 520px;
      overflow-y: auto;
      border: 1px solid var(--border-soft);
      border-radius: 6px;
    }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.84rem;
    }
    th, td {
      padding: 7px 9px;
      border-bottom: 1px solid var(--border);
      text-align: left;
      vertical-align: top;
    }
    th {
      position: sticky;
      top: 0;
      z-index: 2;
      color: var(--muted);
      font-weight: 600;
      background: var(--card);
    }
    tbody tr.locatable { cursor: pointer; }
    tbody tr.locatable:hover { background: var(--card-elev); }
    tbody tr.located-active { outline: 1px solid var(--accent); background: var(--card-elev); }
    code {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.81rem;
      color: var(--code-fg);
    }
    .advice-list { margin: 6px 0 0; padding-left: 18px; font-size: 0.85rem; }
    .advice-list li { margin-bottom: 6px; }
    .disclaimer {
      border-left: 3px solid var(--warn);
      background: var(--warn-bg);
      padding: 12px 14px;
      border-radius: 6px;
      font-size: 0.84rem;
      color: var(--text);
    }
    .muted { color: var(--muted); }
    .parse-warnings {
      border-color: rgba(245, 158, 11, 0.55);
      background: var(--warn-bg);
    }
    .parse-warnings summary { cursor: pointer; color: var(--warn-fg); }
    .warn-list { margin: 8px 0 0; padding-left: 18px; font-size: 0.84rem; color: var(--text); }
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
    table.si-sortable th[data-sort] .sort-btn::after { content: "\2195"; color: var(--muted); }
    table.si-sortable th[data-dir="asc"] .sort-btn::after {
      content: "\2191"; color: var(--accent);
    }
    table.si-sortable th[data-dir="desc"] .sort-btn::after {
      content: "\2193"; color: var(--accent);
    }
    table.si-sortable th[data-sort] .sort-btn:focus-visible { outline-offset: -2px; }
    tr.row-fail td:first-child { box-shadow: inset 3px 0 0 var(--bad); }
    tr.row-pass td:first-child { box-shadow: inset 3px 0 0 var(--good); }
    @media print {
      body { background: #fff; color: #000; padding: 0; max-width: none; }
      nav.report-nav, .header-actions, .table-tools, .canvas-footer { display: none !important; }
      .panel, .kpi-card { break-inside: avoid; border-color: #cbd5e1; }
      .table-wrap { max-height: none; overflow: visible; }
    }
"""

HTML_REPORT_APP_JS: str = r"""
    (function () {
      "use strict";
      const data = JSON.parse(document.getElementById("eprjphys-data").textContent);
      const MODES = [
        { key: "ir_drop_mv", label: "DC IR-Drop", unit: "mV" },
        { key: "current_density_a_per_mm2", label: "Current Density |J|", unit: "A/mm^2" },
        { key: "temp_rise_c", label: "Temp Rise dT", unit: "C" },
        { key: "return_path_splits", label: "Return-Path Splits", unit: "mm" }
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

      let activeLayerIdx = 0;
      let activeMode = "ir_drop_mv";
      if (Array.isArray(data.layers) && data.layers.length > 0 && data.layers[0].fields) {
        const f0 = data.layers[0].fields;
        if (!isNonEmptyGrid(f0[activeMode])) {
          const firstPopulated = MODES.find(
            (m) => m.key !== "return_path_splits" && isNonEmptyGrid(f0[m.key])
          );
          if (firstPopulated) activeMode = firstPopulated.key;
        }
      }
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

      function setLiveStatus(msg) {
        if (roNoteEl) roNoteEl.textContent = msg;
      }

      function renderTabs() {
        const activeEl = document.activeElement;
        const focusLayer = Boolean(layerTabsEl && activeEl && layerTabsEl.contains(activeEl));
        const focusMode = Boolean(modeTabsEl && activeEl && modeTabsEl.contains(activeEl));

        layerTabsEl.setAttribute("role", "group");
        if (!layerTabsEl.getAttribute("aria-label")) {
          layerTabsEl.setAttribute("aria-label", "Copper Layer");
        }
        modeTabsEl.setAttribute("role", "group");
        if (!modeTabsEl.getAttribute("aria-label")) {
          modeTabsEl.setAttribute("aria-label", "Map Mode");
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
            activeLayerIdx = idx;
            renderTabs();
            scheduleDraw();
            const modeMeta = MODES.find((m) => m.key === activeMode) || MODES[0];
            setLiveStatus("Layer " + layer.layer + ", mode " + modeMeta.label + ".");
          });
          layerTabsEl.appendChild(btn);
          if (isActive) activeLayerBtn = btn;
        });

        let activeModeBtn = null;
        MODES.forEach((m) => {
          const btn = document.createElement("button");
          const isActive = m.key === activeMode;
          btn.type = "button";
          btn.className = "tab-btn" + (isActive ? " active" : "");
          btn.setAttribute("aria-pressed", isActive ? "true" : "false");
          btn.textContent = m.label;
          btn.addEventListener("click", () => {
            activeMode = m.key;
            renderTabs();
            scheduleDraw();
            const layerObj = activeLayerObj();
            setLiveStatus(
              "Layer " + (layerObj ? layerObj.layer : "None") + ", mode " + m.label + "."
            );
          });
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

        document.getElementById("ro-layer").textContent = layerObj ? layerObj.layer : "None";
        document.getElementById("ro-mode").textContent = modeMeta.label;
        document.getElementById("cb-unit").textContent = modeMeta.unit;

        if (!layerObj) {
          ctx.fillStyle = "#94a3b8";
          ctx.font = "14px sans-serif";
          ctx.fillText("No copper layer field maps provided.", 24, 40);
          canvas.setAttribute("aria-label", "Heatmap canvas: no copper layer field maps provided");
          return;
        }

        const grid =
          activeMode === "return_path_splits"
            ? null
            : (layerObj.fields && layerObj.fields[activeMode]);
        if (isNonEmptyGrid(grid)) {
          const raster = getRaster(activeLayerIdx, activeMode, grid);
          cachedStats = raster.stats;
          document.getElementById("cb-min").textContent = cachedStats.min.toFixed(2);
          document.getElementById("cb-max").textContent = cachedStats.max.toFixed(2);
          canvas.setAttribute(
            "aria-label",
            "Heatmap for " + layerObj.layer + ", " + modeMeta.label +
            ", range " + cachedStats.min.toFixed(2) + " to " + cachedStats.max.toFixed(2) +
            " " + modeMeta.unit + ", zoom " + zoom.toFixed(1) + "x"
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
        } else {
          document.getElementById("cb-min").textContent = "0";
          const nCrossings = Array.isArray(data.crossings) ? data.crossings.length : 0;
          document.getElementById("cb-max").textContent = String(nCrossings);
          canvas.setAttribute(
            "aria-label",
            "Heatmap for " + layerObj.layer + ", " + modeMeta.label +
            ", " + nCrossings + " crossings, zoom " + zoom.toFixed(1) + "x"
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
        }

        drawOverlays(layerObj);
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
              ? "No copper"
              : val.toFixed(3) + " " + modeMeta.unit;
        } else {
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
            ? nearest.net + " (" + nearest.kind + ", " + nearest.length_mm + " mm)"
            : "No crossing near cursor";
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
          actionLabel + ": " + info.layer + ", " + info.mode +
          ", zoom " + zoom.toFixed(1) + "x, center (" +
          info.xMm.toFixed(2) + ", " + info.yMm.toFixed(2) + ") mm, " + info.valText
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
        updateCenterReadout("View reset");
      });

      canvas.addEventListener("keydown", (evt) => {
        const step = Math.max(24, Math.round(canvas.width * 0.08));
        if (evt.key === "ArrowLeft") {
          evt.preventDefault();
          panX += step;
          clampView();
          scheduleDraw();
          updateCenterReadout("Panned left");
        } else if (evt.key === "ArrowRight") {
          evt.preventDefault();
          panX -= step;
          clampView();
          scheduleDraw();
          updateCenterReadout("Panned right");
        } else if (evt.key === "ArrowUp") {
          evt.preventDefault();
          panY += step;
          clampView();
          scheduleDraw();
          updateCenterReadout("Panned up");
        } else if (evt.key === "ArrowDown") {
          evt.preventDefault();
          panY -= step;
          clampView();
          scheduleDraw();
          updateCenterReadout("Panned down");
        } else if (evt.key === "+" || evt.key === "=") {
          evt.preventDefault();
          zoomBy(1.35);
          updateCenterReadout("Zoomed in");
        } else if (evt.key === "-" || evt.key === "_") {
          evt.preventDefault();
          zoomBy(1 / 1.35);
          updateCenterReadout("Zoomed out");
        } else if (evt.key === "0" || evt.key === "Home") {
          evt.preventDefault();
          zoom = 1.0;
          panX = 0.0;
          panY = 0.0;
          pinnedTarget = null;
          clampView();
          scheduleDraw();
          updateCenterReadout("View reset");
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

      function locateOnCanvas(layerName, xMm, yMm, label) {
        if (!data.layers.length) return;
        const foundIdx = data.layers.findIndex((l) => l.layer === layerName);
        if (foundIdx >= 0) {
          activeLayerIdx = foundIdx;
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
          "Located " + (label || "target") + " on " + layerObj.layer +
          " at (" + xMm.toFixed(2) + ", " + yMm.toFixed(2) + ") mm" +
          (info ? ", " + info.valText : "")
        );
        const panel = document.getElementById("heatmap-panel");
        if (panel && typeof panel.scrollIntoView === "function") {
          panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      }

      const btnZoomIn = document.getElementById("btn-zoom-in");
      const btnZoomOut = document.getElementById("btn-zoom-out");
      const btnZoomReset = document.getElementById("btn-zoom-reset");
      if (btnZoomIn) btnZoomIn.addEventListener("click", () => zoomBy(1.35));
      if (btnZoomOut) btnZoomOut.addEventListener("click", () => zoomBy(1 / 1.35));
      if (btnZoomReset) btnZoomReset.addEventListener("click", () => {
        zoom = 1.0; panX = 0.0; panY = 0.0; pinnedTarget = null; clampView(); scheduleDraw();
      });

      const bindToggle = (id, setter) => {
        const el = document.getElementById(id);
        if (!el) return;
        el.addEventListener("change", () => { setter(Boolean(el.checked)); scheduleDraw(); });
      };
      bindToggle("tog-hotspots", (v) => { showHotspots = v; });
      bindToggle("tog-splits", (v) => { showSplits = v; });
      bindToggle("tog-patch-vias", (v) => { showPatchVias = v; });

      const btnTheme = document.getElementById("btn-theme-toggle");
      if (btnTheme) {
        btnTheme.addEventListener("click", () => {
          const root = document.documentElement;
          const next = root.getAttribute("data-theme") === "light" ? "dark" : "light";
          root.setAttribute("data-theme", next);
          btnTheme.textContent = next === "light" ? "Dark Theme" : "Light Theme";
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
        const input = bar.querySelector("input.table-search");
        const failOnly = bar.querySelector("input[data-fail-only]");
        const countEl = bar.querySelector("[data-filter-count]");
        const applyFilter = () => {
          const q = (input ? input.value : "").trim().toLowerCase();
          const onlyBad = Boolean(failOnly && failOnly.checked);
          const rows = Array.from(table.tBodies[0].rows).filter((r) => r.cells.length > 1);
          let shown = 0;
          for (let i = 0; i < rows.length; i++) {
            const r = rows[i];
            const matchText = !q || (r.textContent || "").toLowerCase().indexOf(q) !== -1;
            const matchFail = !onlyBad || r.classList.contains("row-fail");
            const vis = matchText && matchFail;
            r.hidden = !vis;
            if (vis) shown++;
          }
          if (countEl) countEl.textContent = shown + " / " + rows.length + " rows";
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
            const rows = Array.from(tbody.rows).filter((r) => r.cells.length > 1);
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
            tbody.appendChild(frag);
          });
        });
      });

      renderTabs();
      clampView();
      draw();
    })();
"""
