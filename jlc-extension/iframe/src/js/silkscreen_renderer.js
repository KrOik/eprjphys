  // Pure-vector strip composer, silkscreen line-width estimator, PNG rasterizer,
  // and custom monochrome image dithering engine (offline, zero dependencies).
  const SilkscreenRenderer = (() => {
    const PX_PER_MM = 20;
    const JLC_MIN_STROKE_MM = 0.15;
    let maskSeq = 0;

    function round2(n) {
      return Math.round(n * 100) / 100;
    }

    function round3(n) {
      return Math.round(n * 1000) / 1000;
    }

    function clampNum(val, fallback, min, max) {
      const n = Number(val);
      if (!Number.isFinite(n)) return fallback;
      if (min != null && n < min) return min;
      if (max != null && n > max) return max;
      return n;
    }

    function resolveItem(entry) {
      if (!entry) return null;
      if (entry.mark && typeof entry.mark.renderSvg === 'function') {
        return { mark: entry.mark, params: entry.params || {} };
      }
      if (typeof entry.renderSvg === 'function') {
        return { mark: entry, params: {} };
      }
      if (entry.markId && typeof SilkscreenCatalog !== 'undefined') {
        const found = SilkscreenCatalog.getMarkById(entry.markId);
        if (found) return { mark: found, params: entry.params || {} };
      }
      return null;
    }

    function namespaceSvgIds(markup, suffix) {
      const str = String(markup || '');
      const ids = [];
      str.replace(/\bid\s*=\s*["']([^"']+)["']/g, (_, id) => {
        if (ids.indexOf(id) === -1) ids.push(id);
        return _;
      });
      if (ids.length === 0) return str;
      let out = str;
      for (let i = 0; i < ids.length; i++) {
        const oldId = ids[i];
        const newId = oldId + '-' + suffix;
        const escaped = oldId.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        out = out.replace(new RegExp('(\\bid\\s*=\\s*["\'])' + escaped + '(["\'])', 'g'), '$1' + newId + '$2');
        out = out.replace(new RegExp('(url\\(\\s*["\']?#)' + escaped + '(["\']?\\s*\\))', 'g'), '$1' + newId + '$2');
        out = out.replace(new RegExp('((?:xlink:)?href\\s*=\\s*["\']#)' + escaped + '(["\'])', 'g'), '$1' + newId + '$2');
        out = out.replace(new RegExp('#' + escaped + '(?![A-Za-z0-9_-])', 'g'), '#' + newId);
      }
      return out;
    }

    function parseSvgFragment(svgText, fallbackAspect) {
      const str = String(svgText || '');
      const vbMatch = str.match(/viewBox\s*=\s*["']\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*["']/i);
      const vbW = vbMatch ? Number(vbMatch[3]) : round2((fallbackAspect || 1) * 100);
      const vbH = vbMatch ? Number(vbMatch[4]) : 100;
      const vb = vbMatch
        ? vbMatch[1] + ' ' + vbMatch[2] + ' ' + vbMatch[3] + ' ' + vbMatch[4]
        : '0 0 ' + round2((fallbackAspect || 1) * 100) + ' 100';
      const innerMatch = str.match(/<svg\b[^>]*>([\s\S]*?)<\/svg>/i);
      const inner = innerMatch ? innerMatch[1] : str;
      return { viewBox: vb, inner, vbW, vbH };
    }

    function composeStripSvg(items, opts) {
      const o = opts || {};
      const list = (Array.isArray(items) ? items : []).map(resolveItem).filter(Boolean);
      const itemH = clampNum(o.heightMm, 6, 0.5, 500);
      const gapMm = clampNum(o.gapMm, 1.5, 0, 100);
      const orientation = o.orientation === 'vertical'
        ? 'vertical'
        : (o.orientation === 'grid_2x2' ? 'grid_2x2' : 'horizontal');
      const border = Boolean(o.border);
      const inverted = Boolean(o.inverted);
      const paddingMm = clampNum(o.paddingMm, 0.8, 0, 50);

      if (list.length === 0) {
        return {
          svg: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="100" height="100"></svg>',
          widthMm: 0,
          heightMm: 0,
          viewBoxW: 100,
          viewBoxH: 100,
        };
      }

      const padMm = (border || inverted) ? paddingMm : 0;
      const measured = list.map(entry => {
        const params = entry.params || {};
        const rawSvg = entry.mark.renderSvg(params);
        const fallbackAspect = (typeof entry.mark.getAspect === 'function')
          ? clampNum(entry.mark.getAspect(params), entry.mark.aspect || 1, 0.1, 20)
          : clampNum(entry.mark.aspect, 1, 0.1, 20);
        const frag = parseSvgFragment(rawSvg, fallbackAspect);
        const aspect = (entry.mark.dynamicAspect && frag.vbW > 0 && frag.vbH > 0)
          ? clampNum(frag.vbW / frag.vbH, fallbackAspect, 0.1, 20)
          : fallbackAspect;
        const wMm = itemH * aspect;
        return { wMm, hMm: itemH, frag };
      });

      let contentWMm = 0;
      let contentHMm = 0;
      const colW = [0, 0];
      if (orientation === 'horizontal') {
        contentWMm = measured.reduce((sum, m) => sum + m.wMm, 0) + gapMm * Math.max(0, measured.length - 1);
        contentHMm = itemH;
      } else if (orientation === 'grid_2x2') {
        for (let i = 0; i < measured.length; i++) {
          const c = i % 2;
          if (measured[i].wMm > colW[c]) colW[c] = measured[i].wMm;
        }
        const rows = Math.ceil(measured.length / 2);
        contentWMm = colW[0] + (colW[1] > 0 ? gapMm + colW[1] : 0);
        contentHMm = rows * itemH + gapMm * Math.max(0, rows - 1);
      } else {
        contentWMm = measured.reduce((max, m) => Math.max(max, m.wMm), 0);
        contentHMm = measured.length * itemH + gapMm * Math.max(0, measured.length - 1);
      }

      const widthMm = round2(contentWMm + padMm * 2);
      const heightMm = round2(contentHMm + padMm * 2);
      const viewBoxW = round2(widthMm * PX_PER_MM);
      const viewBoxH = round2(heightMm * PX_PER_MM);

      maskSeq += 1;
      const stripSeq = maskSeq;
      const parts = [];
      let cursor = padMm;
      for (let i = 0; i < measured.length; i++) {
        const m = measured[i];
        let xMm;
        let yMm;
        if (orientation === 'horizontal') {
          xMm = cursor;
          yMm = padMm;
          cursor += m.wMm + gapMm;
        } else if (orientation === 'grid_2x2') {
          const col = i % 2;
          const row = Math.floor(i / 2);
          xMm = padMm + (col === 0 ? (colW[0] - m.wMm) / 2 : colW[0] + gapMm + (colW[1] - m.wMm) / 2);
          yMm = padMm + row * (itemH + gapMm);
        } else {
          xMm = padMm + (contentWMm - m.wMm) / 2;
          yMm = cursor;
          cursor += m.hMm + gapMm;
        }
        const xPx = round2(xMm * PX_PER_MM);
        const yPx = round2(yMm * PX_PER_MM);
        const wPx = round2(m.wMm * PX_PER_MM);
        const hPx = round2(m.hMm * PX_PER_MM);
        const scopedInner = namespaceSvgIds(m.frag.inner, 's' + stripSeq + '-' + i);
        parts.push(
          '<svg x="' + xPx + '" y="' + yPx + '" width="' + wPx + '" height="' + hPx +
          '" viewBox="' + m.frag.viewBox + '" preserveAspectRatio="xMidYMid meet" overflow="visible">' + scopedInner + '</svg>'
        );
      }

      const itemsMarkup = parts.join('');
      const cornerR = round2(Math.min(viewBoxW, viewBoxH) * 0.06);
      let body = '';

      if (inverted) {
        const maskId = 'silk-inv-mask-' + stripSeq;
        body =
          '<defs><mask id="' + maskId + '">' +
          '<rect x="0" y="0" width="' + viewBoxW + '" height="' + viewBoxH + '" fill="white"/>' +
          '<g color="black" fill="black">' + itemsMarkup + '</g>' +
          '</mask></defs>' +
          '<rect x="0" y="0" width="' + viewBoxW + '" height="' + viewBoxH +
          '" rx="' + cornerR + '" fill="currentColor" mask="url(#' + maskId + ')"/>';
      } else {
        if (border) {
          const sw = round2(Math.max(0.2 * PX_PER_MM, Math.min(viewBoxW, viewBoxH) * 0.025));
          const half = round2(sw / 2);
          body +=
            '<rect x="' + half + '" y="' + half + '" width="' + round2(viewBoxW - sw) +
            '" height="' + round2(viewBoxH - sw) + '" rx="' + cornerR +
            '" fill="none" stroke="currentColor" stroke-width="' + sw + '"/>';
        }
        body += '<g>' + itemsMarkup + '</g>';
      }

      const svg =
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' + viewBoxW + ' ' + viewBoxH +
        '" width="' + viewBoxW + '" height="' + viewBoxH + '" preserveAspectRatio="xMidYMid meet">' + body + '</svg>';

      return { svg, widthMm, heightMm, viewBoxW, viewBoxH };
    }

    function evaluateDfm(items, heightMm, opts) {
      const o = opts || {};
      const hMm = clampNum(heightMm, 6, 0.1, 1000);
      const minStrokeLimit = clampNum(o.minStrokeMm, JLC_MIN_STROKE_MM, 0.05, 2);
      const checkStatutory = o.checkStatutoryMinHeight !== false;
      const statutoryOverride = (o.statutoryMinHeightOverrideMm != null && String(o.statutoryMinHeightOverrideMm).trim() !== '' && Number.isFinite(Number(o.statutoryMinHeightOverrideMm)) && Number(o.statutoryMinHeightOverrideMm) > 0)
        ? Number(o.statutoryMinHeightOverrideMm)
        : null;
      const list = (Array.isArray(items) ? items : []).map(resolveItem).filter(Boolean);

      if (list.length === 0) {
        return { level: 'pass', minStrokeMm: 0, checks: [] };
      }

      const checks = [];
      let minStroke = Infinity;

      for (let i = 0; i < list.length; i++) {
        const mark = list[i].mark;
        const params = list[i].params || {};
        const minH = statutoryOverride != null ? statutoryOverride : (Number(mark.minHeightMm) || 0);
        const ratio = (typeof mark.getMinStrokeRatio === 'function')
          ? clampNum(mark.getMinStrokeRatio(params), Number(mark.minStrokeRatio) || 0.04, 0.002, 1)
          : (Number(mark.minStrokeRatio) || 0.04);
        const estStroke = hMm * ratio;
        if (estStroke < minStroke) minStroke = estStroke;

        if (checkStatutory && minH > 0 && hMm < minH) {
          checks.push({
            markId: mark.id,
            markName: mark.name,
            level: 'warn',
            code: 'STATUTORY_MIN_HEIGHT',
            message: mark.name + ' 法规/标准要求最小高度 ' + minH + ' mm（当前 ' + round2(hMm) + ' mm）',
          });
        }
        if (estStroke < minStrokeLimit) {
          checks.push({
            markId: mark.id,
            markName: mark.name,
            level: 'warn',
            code: 'JLC_MIN_STROKE_015MM',
            message: mark.name + ' 估算最细线宽 ' + estStroke.toFixed(3) +
              ' mm，低于 ' + minStrokeLimit.toFixed(2) + ' mm（线宽过小，印制可能模糊）',
          });
        }
      }

      return {
        level: checks.length > 0 ? 'warn' : 'pass',
        minStrokeMm: Number.isFinite(minStroke) ? round3(minStroke) : 0,
        checks,
      };
    }

    function ensureSvgForegroundColor(svgText, fgColor) {
      const fg = fgColor || 'black';
      const str = String(svgText || '');
      if (/<svg\b[^>]*\bcolor\s*=/i.test(str)) {
        return str.replace(/(<svg\b[^>]*\bcolor\s*=\s*["'])[^"']*(["'])/i, '$1' + fg + '$2');
      }
      return str.replace(/<svg\b/i, '<svg color="' + fg + '"');
    }

    function dataUrlToBlob(dataUrl, mimeType) {
      const parts = String(dataUrl).split(',');
      const b64 = parts[1] || '';
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) {
        bytes[i] = bin.charCodeAt(i);
      }
      return new Blob([bytes], { type: mimeType || 'image/png' });
    }

    function rasterizeSvgToPng(svgText, widthMm, heightMm, opts) {
      const o = opts || {};
      const targetDpi = clampNum(o.dpi, 600, 72, 2400);
      const maxPixels = clampNum(o.maxPixels, 2048, 64, 4096);
      const wMm = clampNum(widthMm, 10, 0.5, 1000);
      const hMm = clampNum(heightMm, 6, 0.5, 1000);
      const fgColor = o.fgColor || 'black';
      const bgColor = o.bgColor || 'white';

      const rawW = UnitUtils.mmToPxAtDpi(wMm, targetDpi);
      const rawH = UnitUtils.mmToPxAtDpi(hMm, targetDpi);
      const maxRaw = Math.max(rawW, rawH, 1);
      const scale = maxRaw > maxPixels ? (maxPixels / maxRaw) : 1;
      const dpi = Math.round(targetDpi * scale);
      const pixelWidth = Math.max(16, Math.round(rawW * scale));
      const pixelHeight = Math.max(16, Math.round(rawH * scale));

      const normalizedSvg = ensureSvgForegroundColor(svgText, fgColor);

      return new Promise((resolve, reject) => {
        if (typeof document === 'undefined' || typeof Image === 'undefined') {
          reject(new Error('Canvas / Image API is unavailable in this runtime.'));
          return;
        }
        const svgBlob = new Blob([normalizedSvg], { type: 'image/svg+xml;charset=utf-8' });
        const url = URL.createObjectURL(svgBlob);
        const img = new Image();
        img.onload = () => {
          try {
            const canvas = document.createElement('canvas');
            canvas.width = pixelWidth;
            canvas.height = pixelHeight;
            const ctx = canvas.getContext('2d');
            ctx.fillStyle = bgColor;
            ctx.fillRect(0, 0, pixelWidth, pixelHeight);
            ctx.drawImage(img, 0, 0, pixelWidth, pixelHeight);
            URL.revokeObjectURL(url);

            const dataUrl = canvas.toDataURL('image/png');
            const base64 = dataUrl.split(',')[1] || '';
            if (typeof canvas.toBlob === 'function') {
              canvas.toBlob(blob => {
                resolve({
                  blob: blob || dataUrlToBlob(dataUrl, 'image/png'),
                  base64,
                  dataUrl,
                  pixelWidth,
                  pixelHeight,
                  dpi,
                });
              }, 'image/png');
            } else {
              resolve({
                blob: dataUrlToBlob(dataUrl, 'image/png'),
                base64,
                dataUrl,
                pixelWidth,
                pixelHeight,
                dpi,
              });
            }
          } catch (err) {
            URL.revokeObjectURL(url);
            reject(err);
          }
        };
        img.onerror = () => {
          URL.revokeObjectURL(url);
          reject(new Error('Failed to decode SVG for PNG rasterization.'));
        };
        img.src = url;
      });
    }

    const customGrayCache = new WeakMap();

    function processCustomImage(imgEl, opts) {
      const o = opts || {};
      const mode = (o.mode === 'floyd' || o.mode === 'atkinson') ? o.mode : 'threshold';
      const threshold = clampNum(o.threshold, 128, 0, 255);
      const invert = Boolean(o.invert);
      const maxWidth = clampNum(o.maxWidth, 640, 32, 2048);

      const srcW = (imgEl && (imgEl.naturalWidth || imgEl.width)) || 0;
      const srcH = (imgEl && (imgEl.naturalHeight || imgEl.height)) || 0;
      if (srcW <= 0 || srcH <= 0) {
        throw new Error('Invalid source image dimensions.');
      }

      const scale = srcW > maxWidth ? (maxWidth / srcW) : 1;
      const width = Math.max(1, Math.round(srcW * scale));
      const height = Math.max(1, Math.round(srcH * scale));

      const canvas = document.createElement('canvas');
      canvas.width = width;
      canvas.height = height;
      const ctx = canvas.getContext('2d');

      const srcKey = (imgEl && typeof imgEl.src === 'string') ? imgEl.src : '';
      let byWidth = (imgEl && typeof imgEl === 'object') ? customGrayCache.get(imgEl) : null;
      const cached = byWidth ? byWidth.get(maxWidth) : null;
      let imgData;
      let baseGray;
      if (cached && cached.srcW === srcW && cached.srcH === srcH &&
          cached.src === srcKey && cached.width === width && cached.height === height) {
        baseGray = cached.gray;
        imgData = typeof ctx.createImageData === 'function'
          ? ctx.createImageData(width, height)
          : /** @type {ImageData} */ ({ data: new Uint8ClampedArray(width * height * 4), width, height });
      } else {
        ctx.fillStyle = 'white';
        ctx.fillRect(0, 0, width, height);
        ctx.drawImage(imgEl, 0, 0, width, height);

        imgData = ctx.getImageData(0, 0, width, height);
        const srcData = imgData.data;
        baseGray = new Float32Array(width * height);
        for (let i = 0, p = 0; i < baseGray.length; i++, p += 4) {
          baseGray[i] = 0.299 * srcData[p] + 0.587 * srcData[p + 1] + 0.114 * srcData[p + 2];
        }
        if (imgEl && typeof imgEl === 'object') {
          if (!byWidth) {
            byWidth = new Map();
            customGrayCache.set(imgEl, byWidth);
          }
          byWidth.set(maxWidth, { srcW, srcH, src: srcKey, width, height, gray: baseGray });
        }
      }

      const data = imgData.data;
      const gray = mode === 'threshold' ? baseGray : new Float32Array(baseGray);

      const out = new Uint8Array(width * height);
      for (let y = 0; y < height; y++) {
        for (let x = 0; x < width; x++) {
          const idx = y * width + x;
          const oldVal = gray[idx];
          const newVal = oldVal < threshold ? 0 : 255;
          out[idx] = newVal;
          const err = oldVal - newVal;

          if (mode === 'floyd') {
            if (x + 1 < width) gray[idx + 1] += err * (7 / 16);
            if (y + 1 < height) {
              if (x - 1 >= 0) gray[idx + width - 1] += err * (3 / 16);
              gray[idx + width] += err * (5 / 16);
              if (x + 1 < width) gray[idx + width + 1] += err * (1 / 16);
            }
          } else if (mode === 'atkinson') {
            const share = err / 8;
            if (x + 1 < width) gray[idx + 1] += share;
            if (x + 2 < width) gray[idx + 2] += share;
            if (y + 1 < height) {
              if (x - 1 >= 0) gray[idx + width - 1] += share;
              gray[idx + width] += share;
              if (x + 1 < width) gray[idx + width + 1] += share;
            }
            if (y + 2 < height) {
              gray[idx + width * 2] += share;
            }
          }
        }
      }

      for (let i = 0, p = 0; i < out.length; i++, p += 4) {
        const v = invert ? (255 - out[i]) : out[i];
        data[p] = v;
        data[p + 1] = v;
        data[p + 2] = v;
        data[p + 3] = 255;
      }

      ctx.putImageData(imgData, 0, 0);

      /** @type {string | null} */
      let cachedDataUrl = null;
      let cachedBase64 = '';
      function ensurePngEncoded() {
        if (cachedDataUrl === null) {
          cachedDataUrl = canvas.toDataURL('image/png');
          cachedBase64 = cachedDataUrl.split(',')[1] || '';
        }
      }

      return {
        canvas,
        width,
        height,
        get dataUrl() {
          ensurePngEncoded();
          return cachedDataUrl || '';
        },
        get base64() {
          ensurePngEncoded();
          return cachedBase64;
        },
      };
    }

    return {
      composeStripSvg,
      evaluateDfm,
      rasterizeSvgToPng,
      processCustomImage,
    };
  })();
