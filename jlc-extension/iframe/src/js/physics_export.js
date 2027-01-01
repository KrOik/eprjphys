  // ===== Shared Client-Side CSV, Composite Heatmap PNG & SVG Export Utilities =====
  const PhysicsExport = (() => {
    const UTF8_BOM = '\uFEFF';
    const PURE_NUMBER_RE = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/;
    const FORMULA_PREFIX_RE = /^(?:[\t\r]|[ \u00A0]*[=+@-])/;

    function sanitizeFilenameSegment(raw, fallback = 'board') {
      const cleaned = String(raw == null ? '' : raw)
        .trim()
        .replace(/[^a-zA-Z0-9._-]+/g, '_')
        .replace(/^_+|_+$/g, '')
        .slice(0, 64);
      return cleaned || fallback;
    }

    function neutralizeFormulaCell(value) {
      if (value == null) return '';
      if (typeof value === 'number') {
        return Number.isFinite(value) ? String(value) : '';
      }
      if (typeof value === 'boolean') {
        return value ? 'true' : 'false';
      }
      const s = String(value);
      if (!s) return '';
      if (FORMULA_PREFIX_RE.test(s) && !PURE_NUMBER_RE.test(s.trim())) {
        return "'" + s;
      }
      return s;
    }

    function escapeCsvCell(value) {
      const safe = neutralizeFormulaCell(value);
      if (/[",\r\n]/.test(safe)) {
        return '"' + safe.replace(/"/g, '""') + '"';
      }
      return safe;
    }

    function buildCsvString(headers, rows) {
      const hdr = Array.isArray(headers) ? headers.map(escapeCsvCell).join(',') : '';
      const body = Array.isArray(rows)
        ? rows.map((row) => (Array.isArray(row) ? row.map(escapeCsvCell).join(',') : ''))
        : [];
      return UTF8_BOM + [hdr].concat(body).join('\r\n') + '\r\n';
    }

    function downloadBinaryBlob(blob, dataUrl, filename) {
      let url = '';
      let shouldRevoke = false;
      if (blob && typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
        url = URL.createObjectURL(blob);
        shouldRevoke = true;
      } else if (dataUrl) {
        url = dataUrl;
      }
      if (!url || typeof document === 'undefined' || !document.body) return false;
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      if (shouldRevoke) {
        setTimeout(() => {
          try { URL.revokeObjectURL(url); } catch (_e) {}
        }, 2500);
      }
      return true;
    }

    function notifyStatus(msg, level, onStatus) {
      if (typeof onStatus === 'function') {
        onStatus(msg, level);
      }
      if (typeof showBanner === 'function') {
        showBanner(msg, level || 'ok');
      }
    }

    function exportCsv(options) {
      const opts = options || {};
      const headers = Array.isArray(opts.headers) ? opts.headers : [];
      const rows = Array.isArray(opts.rows) ? opts.rows : [];
      if (!rows.length) {
        notifyStatus('当前列表没有可导出的数据。', 'warn', opts.onStatus);
        return null;
      }
      const filename = String(opts.filename || 'eprjphys_export.csv');
      const csvText = buildCsvString(headers, rows);
      if (typeof downloadTextBlob === 'function') {
        downloadTextBlob(csvText, filename, 'text/csv;charset=utf-8');
      } else if (typeof Blob !== 'undefined') {
        downloadBinaryBlob(new Blob([csvText], { type: 'text/csv;charset=utf-8' }), '', filename);
      }
      const note = opts.statusNote ? ('，' + opts.statusNote) : '';
      const msg = '已导出 ' + filename + '（共 ' + rows.length + ' 行' + note + '）';
      notifyStatus(msg, 'ok', opts.onStatus);
      return { filename, rowCount: rows.length, csv: csvText, message: msg };
    }

    function readCssVar(name, fallback) {
      try {
        if (typeof getComputedStyle === 'function' && typeof document !== 'undefined' && document.documentElement) {
          const val = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
          if (val) return val;
        }
      } catch (_e) {}
      return fallback;
    }

    function resolvePaletteSampler(legend) {
      if (legend && typeof legend.colorRamp === 'function') return legend.colorRamp;
      if (legend && legend.paletteId && typeof PcbCanvasEngine !== 'undefined' &&
          PcbCanvasEngine && typeof PcbCanvasEngine.getScalarPalette === 'function') {
        const pal = PcbCanvasEngine.getScalarPalette(legend.paletteId);
        if (pal && typeof pal.sample === 'function') return pal.sample;
      }
      if (typeof PcbCanvasEngine !== 'undefined' && PcbCanvasEngine &&
          typeof PcbCanvasEngine.samplePhysicsHeatRamp === 'function') {
        return PcbCanvasEngine.samplePhysicsHeatRamp;
      }
      return (t) => {
        const u = Math.max(0, Math.min(1, Number.isFinite(t) ? t : 0));
        return [
          Math.round(68 + (254 - 68) * u),
          Math.round(104 + (244 - 104) * u * (1 - 0.3 * u)),
          Math.round(214 * (1 - u) + 152 * u),
        ];
      };
    }

    function composeHeatmapPngCanvas(options) {
      const opts = options || {};
      const src = opts.canvas;
      if (!src || !(src.width > 0) || !(src.height > 0)) return null;
      const dpr = Math.max(1, Math.min(2, Number(opts.dpr) || (typeof window !== 'undefined' && Number(window.devicePixelRatio)) || 1));
      const legend = opts.legend || null;
      const showLegend = Boolean(legend && legend.visible !== false && (legend.minLabel || legend.maxLabel));
      const metadata = Array.isArray(opts.metadata) ? opts.metadata.filter(Boolean).map(String) : [];

      const legendW = showLegend ? Math.round(92 * dpr) : 0;
      const footerH = Math.round((metadata.length ? 34 : 24) * dpr);
      const outW = src.width + legendW;
      const outH = src.height + footerH;

      const out = document.createElement('canvas');
      out.width = outW;
      out.height = outH;
      const ctx = out.getContext('2d');
      if (!ctx) return null;

      const bgPanel = readCssVar('--bg-dialog', 'rgb(28, 33, 42)');
      const bgFooter = readCssVar('--bg-header', 'rgb(22, 27, 34)');
      const borderCol = readCssVar('--border-seam', 'rgb(64, 72, 86)');
      const textPrimary = readCssVar('--text-primary', 'rgb(232, 237, 243)');
      const textSecondary = readCssVar('--text-secondary', 'rgb(168, 178, 192)');

      ctx.fillStyle = bgPanel;
      ctx.fillRect(0, 0, outW, outH);
      ctx.drawImage(src, 0, 0, src.width, src.height);

      // Vertical color scale legend panel on the right
      if (showLegend) {
        const lx = src.width;
        ctx.fillStyle = bgFooter;
        ctx.fillRect(lx, 0, legendW, src.height);
        ctx.strokeStyle = borderCol;
        ctx.lineWidth = Math.max(1, dpr);
        ctx.beginPath();
        ctx.moveTo(lx + 0.5, 0);
        ctx.lineTo(lx + 0.5, src.height);
        ctx.stroke();

        const padTop = Math.round(16 * dpr);
        const padBot = Math.round(16 * dpr);
        const fontPx = Math.max(11, Math.round(11 * dpr));
        ctx.font = '600 ' + fontPx + 'px "JetBrains Mono", "Consolas", monospace';
        ctx.fillStyle = textPrimary;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'top';
        const maxLabel = String(legend.maxLabel || '');
        const minLabel = String(legend.minLabel || '');
        ctx.fillText(maxLabel, lx + legendW / 2, padTop, legendW - Math.round(8 * dpr));

        const barW = Math.round(16 * dpr);
        const barX = lx + Math.round((legendW - barW) / 2);
        const barTop = padTop + Math.round(22 * dpr);
        const barBot = src.height - padBot - Math.round(22 * dpr);
        const barH = Math.max(Math.round(24 * dpr), barBot - barTop);

        const sampler = resolvePaletteSampler(legend);
        const grad = ctx.createLinearGradient(0, barTop + barH, 0, barTop);
        const steps = 16;
        for (let i = 0; i <= steps; i += 1) {
          const t = i / steps;
          const rgb = sampler(t) || [128, 128, 128];
          grad.addColorStop(t, 'rgb(' + rgb[0] + ', ' + rgb[1] + ', ' + rgb[2] + ')');
        }
        ctx.fillStyle = grad;
        ctx.fillRect(barX, barTop, barW, barH);
        ctx.strokeStyle = borderCol;
        ctx.lineWidth = Math.max(1, dpr);
        ctx.strokeRect(barX + 0.5, barTop + 0.5, barW - 1, barH - 1);

        if (legend.logScale) {
          const logFontPx = Math.max(11, Math.round(11 * dpr));
          const pillW = Math.round(34 * dpr);
          const pillH = Math.round(18 * dpr);
          const pillX = Math.round(lx + (legendW - pillW) / 2);
          const pillY = Math.round(barTop + (barH - pillH) / 2);
          const pillR = Math.round(4 * dpr);
          ctx.fillStyle = bgFooter;
          ctx.strokeStyle = borderCol;
          ctx.lineWidth = Math.max(1, dpr);
          if (typeof ctx.roundRect === 'function' && typeof ctx.fill === 'function') {
            ctx.beginPath();
            ctx.roundRect(pillX + 0.5, pillY + 0.5, pillW - 1, pillH - 1, pillR);
            ctx.fill();
            ctx.stroke();
          } else if (typeof ctx.quadraticCurveTo === 'function' && typeof ctx.closePath === 'function' && typeof ctx.fill === 'function') {
            const rx = pillX + 0.5;
            const ry = pillY + 0.5;
            const rw = pillW - 1;
            const rh = pillH - 1;
            const rr = Math.min(pillR, rw / 2, rh / 2);
            ctx.beginPath();
            ctx.moveTo(rx + rr, ry);
            ctx.lineTo(rx + rw - rr, ry);
            ctx.quadraticCurveTo(rx + rw, ry, rx + rw, ry + rr);
            ctx.lineTo(rx + rw, ry + rh - rr);
            ctx.quadraticCurveTo(rx + rw, ry + rh, rx + rw - rr, ry + rh);
            ctx.lineTo(rx + rr, ry + rh);
            ctx.quadraticCurveTo(rx, ry + rh, rx, ry + rh - rr);
            ctx.lineTo(rx, ry + rr);
            ctx.quadraticCurveTo(rx, ry, rx + rr, ry);
            ctx.closePath();
            ctx.fill();
            ctx.stroke();
          } else {
            ctx.fillRect(pillX, pillY, pillW, pillH);
            ctx.strokeRect(pillX + 0.5, pillY + 0.5, pillW - 1, pillH - 1);
          }
          ctx.fillStyle = textPrimary;
          ctx.font = '600 ' + logFontPx + 'px "JetBrains Mono", "Consolas", monospace';
          ctx.textBaseline = 'middle';
          ctx.fillText('LOG', lx + legendW / 2, barTop + barH / 2);
        }

        ctx.fillStyle = textPrimary;
        ctx.font = '600 ' + fontPx + 'px "JetBrains Mono", "Consolas", monospace';
        ctx.textBaseline = 'bottom';
        ctx.fillText(minLabel, lx + legendW / 2, src.height - padBot, legendW - Math.round(8 * dpr));
      }

      // Compact metadata footer bar
      const fy = src.height;
      ctx.fillStyle = bgFooter;
      ctx.fillRect(0, fy, outW, footerH);
      ctx.strokeStyle = borderCol;
      ctx.lineWidth = Math.max(1, dpr);
      ctx.beginPath();
      ctx.moveTo(0, fy + 0.5);
      ctx.lineTo(outW, fy + 0.5);
      ctx.stroke();

      const footerFontPx = Math.max(11, Math.round(11 * dpr));
      ctx.font = footerFontPx + 'px "JetBrains Mono", "Segoe UI", "Microsoft YaHei", sans-serif';
      ctx.fillStyle = textSecondary;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      const footerText = metadata.length ? metadata.join('  |  ') : 'EprjPhys Snapshot';
      ctx.fillText(footerText, Math.round(10 * dpr), fy + footerH / 2, outW - Math.round(20 * dpr));

      if (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.applyToCanvas === 'function') {
        try { EpWatermark.applyToCanvas(out); } catch (_e) {}
      }
      return out;
    }

    function exportCanvasPngSnapshot(options) {
      const opts = options || {};
      const out = composeHeatmapPngCanvas(opts);
      if (!out) {
        notifyStatus('当前没有可导出的热图画面。', 'warn', opts.onStatus);
        return Promise.resolve(null);
      }
      const filename = String(opts.filename || 'eprjphys_heatmap.png');
      const finish = (blob, dataUrl) => {
        downloadBinaryBlob(blob, dataUrl, filename);
        const msg = '已导出热图快照 ' + filename + '（' + out.width + '×' + out.height + ' px）';
        notifyStatus(msg, 'ok', opts.onStatus);
        return { filename, width: out.width, height: out.height, message: msg, canvas: out };
      };
      if (typeof out.toBlob === 'function') {
        return new Promise((resolve) => {
          let settled = false;
          const done = (blob) => {
            if (settled) return;
            settled = true;
            if (blob) {
              resolve(finish(blob, ''));
            } else {
              let dataUrl = '';
              try { dataUrl = out.toDataURL('image/png'); } catch (_e) {}
              resolve(finish(null, dataUrl));
            }
          };
          try {
            out.toBlob(done, 'image/png');
          } catch (_e) {
            done(null);
          }
        });
      }
      let dataUrl = '';
      try { dataUrl = out.toDataURL('image/png'); } catch (_e) {}
      return Promise.resolve(finish(null, dataUrl));
    }

    function resolveInlineCssVars(text, fallbackColor) {
      return String(text || '').replace(/var\(\s*(--[a-zA-Z0-9_-]+)\s*\)/g, (_m, varName) => {
        return readCssVar(varName, fallbackColor || 'rgb(128, 128, 128)');
      });
    }

    const SVG_COMPUTED_STYLE_PROPS = [
      'fill',
      'stroke',
      'stroke-width',
      'stroke-dasharray',
      'stroke-linecap',
      'stroke-linejoin',
      'opacity',
      'font-family',
      'font-size',
      'font-weight',
    ];

    function inlineComputedSvgStyles(origRoot, cloneRoot, fgColor) {
      if (typeof window === 'undefined' || typeof window.getComputedStyle !== 'function') return;
      const origNodes = Array.from(origRoot.querySelectorAll('*'));
      const cloneNodes = Array.from(cloneRoot.querySelectorAll('*'));
      const len = Math.min(origNodes.length, cloneNodes.length);
      for (let i = 0; i < len; i += 1) {
        const origNode = origNodes[i];
        const cloneNode = cloneNodes[i];
        const tag = String(origNode.tagName || '').toLowerCase();
        if (tag === 'title' || tag === 'desc' || tag === 'defs') continue;
        let cs = null;
        try { cs = window.getComputedStyle(origNode); } catch (_e) { cs = null; }
        if (!cs) continue;
        for (const prop of SVG_COMPUTED_STYLE_PROPS) {
          if (cloneNode.getAttribute(prop)) continue;
          let rawVal = '';
          try { rawVal = String(cs.getPropertyValue(prop) || '').trim(); } catch (_e) { rawVal = ''; }
          if (!rawVal) continue;
          if (prop === 'stroke-dasharray' && rawVal === 'none') continue;
          if (prop === 'opacity' && rawVal === '1') continue;
          if (prop === 'font-weight' && (rawVal === 'normal' || rawVal === '400')) continue;
          if (prop === 'stroke-linecap' && rawVal === 'butt') continue;
          if (prop === 'stroke-linejoin' && rawVal === 'miter') continue;
          if ((prop === 'font-family' || prop === 'font-size' || prop === 'font-weight') && tag !== 'text' && tag !== 'tspan') {
            continue;
          }
          if (rawVal === 'currentColor') {
            rawVal = fgColor;
          } else if (rawVal.includes('var(')) {
            rawVal = resolveInlineCssVars(rawVal, fgColor);
          }
          cloneNode.setAttribute(prop, rawVal);
        }
      }
    }

    function serializeStandaloneSvg(svgEl) {
      if (!svgEl || typeof svgEl.cloneNode !== 'function') return null;
      const clone = /** @type {SVGSVGElement} */ (svgEl.cloneNode(true));
      const vb = String(svgEl.getAttribute('viewBox') || '0 0 460 132').trim().split(/\s+/).map(Number);
      const vbW = Number.isFinite(vb[2]) && vb[2] > 0 ? vb[2] : 460;
      const vbH = Number.isFinite(vb[3]) && vb[3] > 0 ? vb[3] : 132;
      const scale = 2;
      const width = Math.round(vbW * scale);
      const height = Math.round(vbH * scale);

      const bgColor = readCssVar('--bg-dialog', 'rgb(255, 255, 255)');
      const fgColor = readCssVar('--text-primary', 'rgb(30, 36, 48)');

      // Inline computed presentation styles before inserting synthetic background rect
      inlineComputedSvgStyles(svgEl, clone, fgColor);

      clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
      clone.setAttribute('width', String(width));
      clone.setAttribute('height', String(height));
      clone.setAttribute('viewBox', '0 0 ' + vbW + ' ' + vbH);
      clone.removeAttribute('style');
      clone.setAttribute('style', 'font-family:"JetBrains Mono","Segoe UI","Microsoft YaHei",sans-serif;font-size:11px;color:' + fgColor + ';');

      // Insert solid background rect so exported chart is readable on any viewer
      const ns = 'http://www.w3.org/2000/svg';
      const bgRect = document.createElementNS(ns, 'rect');
      bgRect.setAttribute('x', '0');
      bgRect.setAttribute('y', '0');
      bgRect.setAttribute('width', String(vbW));
      bgRect.setAttribute('height', String(vbH));
      bgRect.setAttribute('fill', bgColor);
      clone.insertBefore(bgRect, clone.firstChild);

      // Resolve CSS variables & currentColor in attributes
      const nodes = [clone].concat(Array.from(clone.querySelectorAll('*')));
      for (const node of nodes) {
        for (const attr of ['stroke', 'fill', 'color']) {
          const val = node.getAttribute(attr);
          if (!val) continue;
          if (val === 'currentColor') {
            node.setAttribute(attr, fgColor);
          } else if (val.includes('var(')) {
            node.setAttribute(attr, resolveInlineCssVars(val, fgColor));
          }
        }
      }

      const SerializerCtor = typeof globalThis !== 'undefined' ? globalThis.XMLSerializer : null;
      const rawSvg = typeof SerializerCtor === 'function'
        ? new SerializerCtor().serializeToString(clone)
        : clone.outerHTML;
      return { svg: '<?xml version="1.0" encoding="UTF-8"?>\n' + rawSvg, width, height };
    }

    function resolveSvgExportLabels(options) {
      const opts = typeof options === 'string'
        ? { chartLabel: options }
        : (options && typeof options === 'object' ? options : {});
      const customChart = typeof opts.chartLabel === 'string' && opts.chartLabel.trim() ? opts.chartLabel.trim() : '';
      const chartLabel = customChart || '热降额曲线';
      const svgLabel = typeof opts.svgLabel === 'string' && opts.svgLabel.trim()
        ? opts.svgLabel.trim()
        : (customChart ? customChart + '矢量图' : '热降额矢量图');
      const pngLabel = typeof opts.pngLabel === 'string' && opts.pngLabel.trim()
        ? opts.pngLabel.trim()
        : (customChart ? customChart + '图表' : '热降额图表');
      return { chartLabel, svgLabel, pngLabel };
    }

    function exportSvgAsSvg(svgEl, filename, onStatus, options) {
      const labels = resolveSvgExportLabels(options);
      const ser = serializeStandaloneSvg(svgEl);
      if (!ser) {
        notifyStatus('当前没有可导出的' + labels.chartLabel + '。', 'warn', onStatus);
        return null;
      }
      const fname = String(filename || 'eprjphys_derating.svg');
      if (typeof downloadTextBlob === 'function') {
        downloadTextBlob(ser.svg, fname, 'image/svg+xml;charset=utf-8');
      } else if (typeof Blob !== 'undefined') {
        downloadBinaryBlob(new Blob([ser.svg], { type: 'image/svg+xml;charset=utf-8' }), '', fname);
      }
      const msg = '已导出' + labels.svgLabel + ' ' + fname + '（' + ser.width + '×' + ser.height + ' px）';
      notifyStatus(msg, 'ok', onStatus);
      return { filename: fname, width: ser.width, height: ser.height, svg: ser.svg, message: msg };
    }

    function exportSvgAsPng(svgEl, filename, onStatus, options) {
      const labels = resolveSvgExportLabels(options);
      const ser = serializeStandaloneSvg(svgEl);
      if (!ser) {
        notifyStatus('当前没有可导出的' + labels.chartLabel + '。', 'warn', onStatus);
        return Promise.resolve(null);
      }
      const fname = String(filename || 'eprjphys_derating.png');
      const fallbackSvgName = fname.replace(/\.png$/i, '.svg');
      return new Promise((resolve) => {
        if (typeof Image === 'undefined' || typeof Blob === 'undefined' ||
            typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
          resolve(exportSvgAsSvg(svgEl, fallbackSvgName, onStatus, options));
          return;
        }
        const blob = new Blob([ser.svg], { type: 'image/svg+xml;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const img = new Image();
        img.onload = () => {
          try { URL.revokeObjectURL(url); } catch (_e) {}
          const canvas = document.createElement('canvas');
          canvas.width = ser.width;
          canvas.height = ser.height;
          const ctx = canvas.getContext('2d');
          if (!ctx) {
            resolve(exportSvgAsSvg(svgEl, fallbackSvgName, onStatus, options));
            return;
          }
          try {
            ctx.drawImage(img, 0, 0, ser.width, ser.height);
          } catch (_e) {
            resolve(exportSvgAsSvg(svgEl, fallbackSvgName, onStatus, options));
            return;
          }
          if (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.applyToCanvas === 'function') {
            try { EpWatermark.applyToCanvas(canvas); } catch (_e) {}
          }
          const done = (pngBlob, dataUrl) => {
            if (!pngBlob && !dataUrl) {
              resolve(exportSvgAsSvg(svgEl, fallbackSvgName, onStatus, options));
              return;
            }
            downloadBinaryBlob(pngBlob, dataUrl, fname);
            const msg = '已导出' + labels.pngLabel + ' ' + fname + '（' + ser.width + '×' + ser.height + ' px）';
            notifyStatus(msg, 'ok', onStatus);
            resolve({ filename: fname, width: ser.width, height: ser.height, message: msg });
          };
          if (typeof canvas.toBlob === 'function') {
            canvas.toBlob((pngBlob) => {
              if (pngBlob) done(pngBlob, '');
              else {
                let dUrl = '';
                try { dUrl = canvas.toDataURL('image/png'); } catch (_e) {}
                done(null, dUrl);
              }
            }, 'image/png');
          } else {
            let dUrl = '';
            try { dUrl = canvas.toDataURL('image/png'); } catch (_e) {}
            done(null, dUrl);
          }
        };
        img.onerror = () => {
          try { URL.revokeObjectURL(url); } catch (_e) {}
          resolve(exportSvgAsSvg(svgEl, fallbackSvgName, onStatus, options));
        };
        img.src = url;
      });
    }

    function openReportPrintPreview(htmlContent, title) {
      if (typeof window === 'undefined' || typeof window.open !== 'function') return false;
      let win = null;
      try {
        win = window.open('', '_blank');
      } catch (_e) {
        win = null;
      }
      if (!win || !win.document) return false;
      try {
        win.document.open();
        win.document.write(htmlContent);
        win.document.close();
        if (title) win.document.title = title;
        let printed = false;
        const triggerPrint = () => {
          if (printed) return;
          printed = true;
          try {
            if (typeof win.focus === 'function') win.focus();
            if (typeof win.print === 'function') win.print();
          } catch (_e) {}
        };
        if (typeof win.addEventListener === 'function') {
          win.addEventListener('load', () => setTimeout(triggerPrint, 120), { once: true });
        }
        setTimeout(triggerPrint, 350);
        return true;
      } catch (_e) {
        try { win.close(); } catch (_closeErr) {}
        return false;
      }
    }

    function setButtonsBusy(buttons, busy, restoreDisabled) {
      for (const btn of buttons) {
        if (!btn) continue;
        if (busy) {
          btn.disabled = true;
          btn.setAttribute('aria-busy', 'true');
        } else {
          btn.removeAttribute('aria-busy');
          if (typeof restoreDisabled === 'function') {
            btn.disabled = Boolean(restoreDisabled(btn));
          } else {
            btn.disabled = false;
          }
        }
      }
    }

    async function exportHtmlReport(options) {
      const opts = options || {};
      const payload = opts.payload && typeof opts.payload === 'object' ? { ...opts.payload } : {};
      const boardToken = String(payload.board_token || opts.boardToken || '').trim();
      if (!boardToken) {
        notifyStatus('请先完成分析后再导出报告。', 'warn', opts.onStatus);
        return null;
      }
      payload.board_token = boardToken;
      payload.format = 'json';

      const mode = opts.mode === 'print' ? 'print' : 'html';
      const buttons = [];
      if (opts.triggerButton) buttons.push(opts.triggerButton);
      if (Array.isArray(opts.buttons)) {
        for (const b of opts.buttons) {
          if (b && !buttons.includes(b)) buttons.push(b);
        }
      }

      if (typeof opts.onBusyChange === 'function') opts.onBusyChange(true);
      setButtonsBusy(buttons, true);
      notifyStatus(
        mode === 'print' ? '正在生成排版打印预览报告...' : '正在生成离线 HTML 报告...',
        'info',
        opts.onStatus
      );

      try {
        const reqFn = typeof opts.requestFn === 'function'
          ? opts.requestFn
          : (typeof bridgeRequest === 'function' ? bridgeRequest : null);
        if (!reqFn) {
          throw new Error('求解器桥接客户端未就绪');
        }
        const resp = await reqFn('/api/v1/report/physics', 'POST', payload);
        const htmlContent = resp && typeof resp.html === 'string' ? resp.html : '';
        if (!htmlContent) {
          throw new Error('服务端未返回离线报告内容');
        }
        const safeBoard = sanitizeFilenameSegment(opts.boardName || 'board', 'board');
        const safeNet = sanitizeFilenameSegment(payload.net || opts.net || 'rail', 'rail');
        const filename = (resp && typeof resp.filename === 'string' && resp.filename.trim())
          ? resp.filename.trim()
          : ('eprjphys_report_' + safeBoard + '_' + safeNet + '.html');

        if (mode === 'print') {
          const opened = openReportPrintPreview(htmlContent, filename);
          if (opened) {
            const msg = '已打开报告打印预览，可在系统打印窗口中选择「另存为 PDF」 · ' + filename;
            notifyStatus(msg, 'ok', opts.onStatus);
            return { filename, html: htmlContent, mode: 'print', opened: true, message: msg };
          }
          if (typeof downloadTextBlob === 'function') {
            downloadTextBlob(htmlContent, filename, 'text/html;charset=utf-8');
          } else if (typeof Blob !== 'undefined') {
            downloadBinaryBlob(new Blob([htmlContent], { type: 'text/html;charset=utf-8' }), '', filename);
          }
          const fallbackMsg = '打印预览弹窗被拦截，已下载离线报告 ' + filename + '（打开后可点击「打印 / PDF」）';
          notifyStatus(fallbackMsg, 'warn', opts.onStatus);
          return { filename, html: htmlContent, mode: 'print', opened: false, message: fallbackMsg };
        }

        if (typeof downloadTextBlob === 'function') {
          downloadTextBlob(htmlContent, filename, 'text/html;charset=utf-8');
        } else if (typeof Blob !== 'undefined') {
          downloadBinaryBlob(new Blob([htmlContent], { type: 'text/html;charset=utf-8' }), '', filename);
        }
        const msg = '已导出离线 HTML 报告 · ' + filename;
        notifyStatus(msg, 'ok', opts.onStatus);
        return { filename, html: htmlContent, mode: 'html', message: msg };
      } catch (err) {
        const prefix = mode === 'print' ? '打开报告打印预览失败' : '导出离线 HTML 报告失败';
        if (typeof showErrorBanner === 'function') {
          showErrorBanner(err, prefix);
        } else {
          const detail = err && typeof err === 'object' && 'message' in err ? String(err.message) : String(err || '');
          notifyStatus(detail ? (prefix + '：' + detail) : prefix, 'err', opts.onStatus);
        }
        if (typeof opts.onStatus === 'function') {
          const detail = err && typeof err === 'object' && 'message' in err ? String(err.message) : String(err || '');
          opts.onStatus(detail ? (prefix + '：' + detail) : prefix, 'err');
        }
        return null;
      } finally {
        if (typeof opts.onBusyChange === 'function') opts.onBusyChange(false);
        setButtonsBusy(buttons, false, opts.shouldKeepDisabled);
      }
    }

    function positionReportMenu(triggerBtn, menuEl) {
      if (!triggerBtn || !menuEl || typeof triggerBtn.getBoundingClientRect !== 'function') return;
      const rect = triggerBtn.getBoundingClientRect();
      const vw = typeof window !== 'undefined' && Number.isFinite(window.innerWidth) ? window.innerWidth : 1024;
      const vh = typeof window !== 'undefined' && Number.isFinite(window.innerHeight) ? window.innerHeight : 768;
      const menuW = menuEl.offsetWidth || 248;
      const menuH = menuEl.offsetHeight || 110;
      const pad = 8;
      let left = rect.right - menuW;
      if (left < pad) left = Math.max(pad, rect.left);
      if (left + menuW > vw - pad) left = Math.max(pad, vw - menuW - pad);
      let top = rect.bottom + 4;
      if (top + menuH > vh - pad && rect.top - menuH - 4 >= pad) {
        top = rect.top - menuH - 4;
      }
      menuEl.style.left = Math.round(left) + 'px';
      menuEl.style.top = Math.round(top) + 'px';
    }

    function bindReportExportMenu(options) {
      const opts = options || {};
      const triggerBtn = opts.triggerBtn;
      const menuEl = opts.menuEl;
      if (!triggerBtn || !menuEl) return null;
      if (triggerBtn.dataset && triggerBtn.dataset.reportMenuBound === '1') return null;
      if (triggerBtn.dataset) triggerBtn.dataset.reportMenuBound = '1';

      const useEdsMenu = typeof EDS !== 'undefined' && EDS && EDS.MenuButton;
      if (useEdsMenu) {
        EDS.MenuButton.configure(menuEl, {
          trigger: triggerBtn,
          visibility: 'hidden',
          onOpen: () => positionReportMenu(triggerBtn, menuEl),
        });
      }

      const closeMenu = (restoreFocus = false) => {
        if (useEdsMenu) {
          EDS.MenuButton.close(menuEl, { restoreFocus });
        } else {
          menuEl.hidden = true;
          triggerBtn.setAttribute('aria-expanded', 'false');
          if (restoreFocus && typeof triggerBtn.focus === 'function') {
            triggerBtn.focus({ preventScroll: true });
          }
        }
      };

      const toggleMenu = () => {
        if (triggerBtn.disabled) return;
        if (useEdsMenu) {
          if (EDS.MenuButton.isOpen(menuEl)) {
            EDS.MenuButton.close(menuEl, { restoreFocus: false });
          } else {
            EDS.MenuButton.open(menuEl, triggerBtn, { focus: 'first' });
          }
        } else {
          const nextOpen = menuEl.hidden;
          menuEl.hidden = !nextOpen;
          triggerBtn.setAttribute('aria-expanded', nextOpen ? 'true' : 'false');
          if (nextOpen) positionReportMenu(triggerBtn, menuEl);
        }
      };

      if (!useEdsMenu) {
        triggerBtn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          toggleMenu();
        });
      }

      menuEl.addEventListener('click', (ev) => {
        const target = ev.target instanceof Element ? ev.target.closest('[data-report-action]') : null;
        if (!target) return;
        const action = target.getAttribute('data-report-action');
        closeMenu(false);
        if (action === 'html' && typeof opts.onExportHtml === 'function') {
          void opts.onExportHtml();
        } else if (action === 'print' && typeof opts.onPrintPdf === 'function') {
          void opts.onPrintPdf();
        }
      });

      if (!useEdsMenu && typeof document !== 'undefined') {
        document.addEventListener('click', (ev) => {
          if (menuEl.hidden) return;
          const t = ev.target;
          if (t instanceof Node && (menuEl.contains(t) || triggerBtn.contains(t))) return;
          closeMenu(false);
        });
        document.addEventListener('keydown', (ev) => {
          if (ev.key === 'Escape' && !menuEl.hidden) {
            closeMenu(true);
          }
        });
      }

      return { close: closeMenu, toggle: toggleMenu };
    }

    return {
      UTF8_BOM,
      sanitizeFilenameSegment,
      neutralizeFormulaCell,
      escapeCsvCell,
      buildCsvString,
      exportCsv,
      composeHeatmapPngCanvas,
      exportCanvasPngSnapshot,
      serializeStandaloneSvg,
      exportSvgAsSvg,
      exportSvgAsPng,
      exportHtmlReport,
      bindReportExportMenu,
    };
  })();

  if (typeof module !== 'undefined' && module && module.exports && (typeof globalThis === 'undefined' || module !== globalThis.module)) {
    Object.assign(module, { exports: PhysicsExport });
  }
  if (typeof globalThis !== 'undefined' && typeof process !== 'undefined' && process.versions && process.versions.node) {
    Object.assign(globalThis, { PhysicsExport });
  }
