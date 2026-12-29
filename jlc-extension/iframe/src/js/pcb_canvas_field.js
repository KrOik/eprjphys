  // ===== 2D PCB Canvas Scalar Field Texture, Interpolation & Cached Contours =====
  const PcbCanvasField = (() => {
    // Grid origins denote the lower-left cell edge. All interpolation and contours
    // use cell centres. Renormalize the weights at missing copper, never inject 0 V.
    function sampleScalar(values, nx, ny, x, y) {
      x = Math.max(0, Math.min(nx - 1, x));
      y = Math.max(0, Math.min(ny - 1, y));
      const col = Math.floor(x), row = Math.floor(y);
      const tx = x - col, ty = y - row;
      const i = row * nx + col;
      const a = values[i], b = values[i + 1], c = values[i + nx], d = values[i + nx + 1];
      const wa = Number.isFinite(a) ? (1 - tx) * (1 - ty) : 0;
      const wb = Number.isFinite(b) ? tx * (1 - ty) : 0;
      const wc = Number.isFinite(c) ? (1 - tx) * ty : 0;
      const wd = Number.isFinite(d) ? tx * ty : 0;
      const total = wa + wb + wc + wd;
      return total > 0 ? ((wa ? a * wa : 0) + (wb ? b * wb : 0)
        + (wc ? c * wc : 0) + (wd ? d * wd : 0)) / total : NaN;
    }

    // Map the interpolated physical value, keeping legend ticks and iso-levels
    // on the very same scale. A signed difference always uses a linear axis.
    function levelAt(min, max, logScale, fraction) {
      return logScale && min > 0 ? min * Math.pow(max / min, fraction) : min + (max - min) * fraction;
    }

    function computeTextureDimensions(hm, maxCap) {
      const { nx, ny } = hm;
      // While dragging, streaming, or zoomed out use a bounded intermediate texture with
      // the same cell centres and bilinear weights so EasyEDA's main thread never stalls.
      const defaultCap = hm.scrubbing ? 320 : (hm.streaming || hm.interactive ? 512 : 768);
      const cap = (Number.isFinite(maxCap) && maxCap > 0) ? Math.min(defaultCap, maxCap) : defaultCap;
      const maxGrid = Math.max(1, nx, ny);
      let outW;
      let outH;
      if (maxGrid > cap) {
        const shrink = cap / maxGrid;
        outW = Math.max(1, Math.round(nx * shrink));
        outH = Math.max(1, Math.round(ny * shrink));
      } else {
        const maxFactor = cap <= 384 ? 4 : (maxGrid <= 32 ? 12 : 8);
        const factor = Math.max(1, Math.min(maxFactor, Math.floor(cap / maxGrid)));
        outW = nx * factor;
        outH = ny * factor;
      }
      return { outW, outH, cap };
    }

    const rampLutCache = new WeakMap();
    function buildColorLut(ramp) {
      if (typeof ramp === 'function') {
        const cached = rampLutCache.get(ramp);
        if (cached) return cached;
      }
      const lut = new Uint8Array(1025 * 3);
      for (let i = 0; i < 1025; i += 1) {
        const c = ramp(i / 1024);
        const off = i * 3;
        lut[off] = Math.max(0, Math.min(255, Math.round(c[0])));
        lut[off + 1] = Math.max(0, Math.min(255, Math.round(c[1])));
        lut[off + 2] = Math.max(0, Math.min(255, Math.round(c[2])));
      }
      if (typeof ramp === 'function') {
        rampLutCache.set(ramp, lut);
      }
      return lut;
    }

    function renderFieldPixels(values, nx, ny, outW, outH, min, max, logScale, vectorMask, lut, sampleFn, targetPixels) {
      const pixels = targetPixels || new Uint8ClampedArray(outW * outH * 4);
      const stepX = nx / outW;
      const stepY = ny / outH;
      const log = Boolean(logScale && min > 0);
      const scale = max > min ? 1024 / (log ? Math.log(max / min) : max - min) : 0;
      for (let py = 0; py < outH; py += 1) {
        const y = (py + 0.5) * stepY - 0.5;
        const ry = Math.max(0, Math.min(ny - 1, Math.round(y)));
        const rowOff = ry * nx;
        let k = (outH - 1 - py) * outW * 4;
        for (let px = 0; px < outW; px += 1, k += 4) {
          const x = (px + 0.5) * stepX - 0.5;
          const rx = Math.max(0, Math.min(nx - 1, Math.round(x)));
          if (!vectorMask && !Number.isFinite(values[rowOff + rx])) continue;
          const v = sampleFn(values, nx, ny, x, y);
          if (!Number.isFinite(v)) continue;
          const t = Math.max(0, Math.min(1024, (log ? Math.log(Math.max(min, v) / min) : v - min) * scale));
          const lo = Math.min(1023, Math.floor(t));
          const f = t - lo;
          const lo3 = lo * 3;
          const hi3 = lo3 + 3;
          pixels[k] = lut[lo3] + (lut[hi3] - lut[lo3]) * f;
          pixels[k + 1] = lut[lo3 + 1] + (lut[hi3 + 1] - lut[lo3 + 1]) * f;
          pixels[k + 2] = lut[lo3 + 2] + (lut[hi3 + 2] - lut[lo3 + 2]) * f;
          pixels[k + 3] = 255;
        }
      }
      return pixels;
    }

    // Upsample the scalar before applying the nonlinear colour ramp. GPU filtering
    // handles the remaining fractional scale without allocating a board-sized bitmap.
    const textureBuffers = new WeakMap();
    function fieldTexture(hm, values, min, max, ramp, vectorMask, reuse, maxCap) {
      const { nx, ny } = hm;
      const { outW, outH } = computeTextureDimensions(hm, maxCap);
      const off = reuse || document.createElement('canvas');
      if (off.width !== outW) off.width = outW;
      if (off.height !== outH) off.height = outH;
      const ctx = off.getContext('2d');
      // The sweep changes values, not the ramp or the texture dimensions.
      let buffer = textureBuffers.get(off);
      if (!buffer || buffer.width !== off.width || buffer.height !== off.height || buffer.ramp !== ramp) {
        buffer = {
          width: off.width, height: off.height, ramp,
          img: ctx.createImageData(off.width, off.height),
          lut: buildColorLut(ramp),
        };
        textureBuffers.set(off, buffer);
      } else {
        // Missing cells must stay transparent when changing layers or boards.
        buffer.img.data.fill(0);
      }
      const { img, lut } = buffer;
      renderFieldPixels(values, nx, ny, off.width, off.height, min, max, hm.logScale, vectorMask, lut, sampleScalar, img.data);
      ctx.putImageData(img, 0, 0);
      return off;
    }

    // Marching squares in cell-centre coordinates, using the bilinear saddle
    // determinant for ambiguous cases. A contour never bridges a missing corner,
    // skips negligible-gradient cells, and prunes tiny isolated pad-edge stubs.
    function isoSegments(values, nx, ny, level, minGrad) {
      const gradFloor = Number.isFinite(minGrad) && minGrad > 0 ? minGrad : 0;
      let cap = 256;
      let coords = new Float32Array(cap * 4);
      let lens = new Float32Array(cap);
      let segCount = 0;
      const edgeBuf = new Float64Array(8);

      for (let y = 0; y < ny - 1; y += 1) {
        const rowOff = y * nx;
        const nextRowOff = rowOff + nx;
        for (let x = 0; x < nx - 1; x += 1) {
          const i = rowOff + x;
          const jRow = nextRowOff + x;
          const a = values[i], b = values[i + 1], c = values[jRow + 1], d = values[jRow];
          if (!Number.isFinite(a) || !Number.isFinite(b) || !Number.isFinite(c) || !Number.isFinite(d)) continue;
          const lo = a < b ? (a < c ? (a < d ? a : d) : (c < d ? c : d)) : (b < c ? (b < d ? b : d) : (c < d ? c : d));
          const hi = a > b ? (a > c ? (a > d ? a : d) : (c > d ? c : d)) : (b > c ? (b > d ? b : d) : (c > d ? c : d));
          if (level < lo || level > hi || (hi - lo) <= gradFloor) continue;
          let eCount = 0;
          if ((a >= level) !== (b >= level)) {
            edgeBuf[eCount * 2] = x + (level - a) / (b - a);
            edgeBuf[eCount * 2 + 1] = y;
            eCount += 1;
          }
          if ((b >= level) !== (c >= level)) {
            edgeBuf[eCount * 2] = x + 1;
            edgeBuf[eCount * 2 + 1] = y + (level - b) / (c - b);
            eCount += 1;
          }
          if ((d >= level) !== (c >= level)) {
            edgeBuf[eCount * 2] = x + (level - d) / (c - d);
            edgeBuf[eCount * 2 + 1] = y + 1;
            eCount += 1;
          }
          if ((a >= level) !== (d >= level)) {
            edgeBuf[eCount * 2] = x;
            edgeBuf[eCount * 2 + 1] = y + (level - a) / (d - a);
            eCount += 1;
          }
          if (eCount === 4 && (a - level) * (c - level) < (b - level) * (d - level)) {
            const tx = edgeBuf[0];
            const ty = edgeBuf[1];
            edgeBuf[0] = edgeBuf[2]; edgeBuf[1] = edgeBuf[3];
            edgeBuf[2] = edgeBuf[4]; edgeBuf[3] = edgeBuf[5];
            edgeBuf[4] = edgeBuf[6]; edgeBuf[5] = edgeBuf[7];
            edgeBuf[6] = tx; edgeBuf[7] = ty;
          }
          for (let j = 0; j < eCount; j += 2) {
            const p0x = edgeBuf[j * 2];
            const p0y = edgeBuf[j * 2 + 1];
            const p1x = edgeBuf[(j + 1) * 2];
            const p1y = edgeBuf[(j + 1) * 2 + 1];
            const len = Math.hypot(p1x - p0x, p1y - p0y);
            if (len > 1e-4) {
              if (segCount >= cap) {
                cap *= 2;
                const nextCoords = new Float32Array(cap * 4);
                nextCoords.set(coords);
                coords = nextCoords;
                const nextLens = new Float32Array(cap);
                nextLens.set(lens);
                lens = nextLens;
              }
              const o = segCount * 4;
              coords[o] = p0x;
              coords[o + 1] = p0y;
              coords[o + 2] = p1x;
              coords[o + 3] = p1y;
              lens[segCount] = len;
              segCount += 1;
            }
          }
        }
      }
      if (segCount === 0) return new Float32Array(0);
      if (nx <= 4 || ny <= 4 || !(gradFloor > 0)) {
        return coords.slice(0, segCount * 4);
      }

      // Group connected segments into chains using integer-packed vertex keys and flat typed arrays
      const stride = Math.max(1, nx * 512 + 2);
      const k0Arr = new Float64Array(segCount);
      const k1Arr = new Float64Array(segCount);
      const headMap = new Map();
      const nextInc = new Int32Array(segCount * 2);
      for (let idx = 0; idx < segCount; idx += 1) {
        const o = idx * 4;
        const k0 = Math.round(coords[o + 1] * 512) * stride + Math.round(coords[o] * 512);
        const k1 = Math.round(coords[o + 3] * 512) * stride + Math.round(coords[o + 2] * 512);
        k0Arr[idx] = k0;
        k1Arr[idx] = k1;
        const inc0 = idx * 2;
        const prev0 = headMap.get(k0);
        nextInc[inc0] = prev0 === undefined ? -1 : prev0;
        headMap.set(k0, inc0);
        const inc1 = inc0 + 1;
        const prev1 = headMap.get(k1);
        nextInc[inc1] = prev1 === undefined ? -1 : prev1;
        headMap.set(k1, inc1);
      }

      const visited = new Uint8Array(segCount);
      const stack = new Int32Array(segCount);
      const comp = new Int32Array(segCount);
      const out = new Float32Array(segCount * 4);
      let outLen = 0;

      for (let idx = 0; idx < segCount; idx += 1) {
        if (visited[idx]) continue;
        let sp = 0;
        let compLen = 0;
        stack[sp++] = idx;
        visited[idx] = 1;
        let totalLen = 0;
        while (sp > 0) {
          const cur = stack[--sp];
          comp[compLen++] = cur;
          totalLen += lens[cur];
          let inc = headMap.get(k0Arr[cur]);
          while (inc !== undefined && inc !== -1) {
            const nb = inc >> 1;
            if (!visited[nb]) { visited[nb] = 1; stack[sp++] = nb; }
            inc = nextInc[inc];
          }
          inc = headMap.get(k1Arr[cur]);
          while (inc !== undefined && inc !== -1) {
            const nb = inc >> 1;
            if (!visited[nb]) { visited[nb] = 1; stack[sp++] = nb; }
            inc = nextInc[inc];
          }
        }
        // Keep meaningful contours (>= 3 segments or total length >= 2.2 grid cells)
        if (compLen >= 3 || totalLen >= 2.2) {
          for (let c = 0; c < compLen; c += 1) {
            const o = comp[c] * 4;
            out[outLen++] = coords[o];
            out[outLen++] = coords[o + 1];
            out[outLen++] = coords[o + 2];
            out[outLen++] = coords[o + 3];
          }
        }
      }
      return out.slice(0, outLen);
    }

    function extractAllContours(values, nx, ny, min, max, logScale, levelAtFn, isoSegmentsFn) {
      if (!(max > min)) return new Float32Array(0);
      const minGrad = (max - min) * 1e-4;
      const levels = [];
      let totalCoords = 0;
      for (let n = 1; n < 8; n += 1) {
        const segs = isoSegmentsFn(values, nx, ny, levelAtFn(min, max, logScale, n / 8), minGrad);
        if (segs.length > 0) {
          levels.push(segs);
          totalCoords += segs.length;
        }
      }
      const flat = new Float32Array(totalCoords);
      let cursor = 0;
      for (let l = 0; l < levels.length; l += 1) {
        const segs = levels[l];
        flat.set(segs, cursor);
        cursor += segs.length;
      }
      return flat;
    }

    function sampleValuesSignature(values) {
      const len = values ? values.length : 0;
      if (!len) return '0';
      const samples = 16;
      const step = len <= samples ? 1 : (len - 1) / (samples - 1);
      let h = len >>> 0;
      let finiteCount = 0;
      let sum = 0;
      for (let s = 0; s < samples && s < len; s += 1) {
        const idx = step === 1 ? s : Math.round(s * step);
        const v = values[idx];
        if (Number.isFinite(v)) {
          finiteCount += 1;
          sum += v * (s + 1);
          const q = Math.round(v * 1e4) | 0;
          h = Math.imul((h ^ q) >>> 0, 0x01000193) >>> 0;
        } else {
          h = Math.imul((h ^ (0x55aa0000 + s)) >>> 0, 0x01000193) >>> 0;
        }
      }
      return len + ':' + finiteCount + ':' + h.toString(16) + ':' + sum.toPrecision(8);
    }

    // Bounded LRU cache for marching-squares contour geometry keyed by grid
    // dimensions, value range, log scale, and sampleValuesSignature (active
    // during scrubbing and streaming as well as static views).
    const CONTOUR_LRU_MAX = 32;
    const contourLru = new Map();

    function contourCacheKey(hm, values, min, max) {
      const logFlag = Boolean(hm.logScale && min > 0);
      return hm.nx + 'x' + hm.ny + '|' + min + '|' + max + '|' + (logFlag ? '1' : '0')
        + '|' + sampleValuesSignature(values);
    }

    function getCachedContourSegmentsIfPresent(hm, values, min, max) {
      if (!hm || !values) return null;
      const key = contourCacheKey(hm, values, min, max);
      const hit = contourLru.get(key);
      if (hit === undefined) return null;
      contourLru.delete(key);
      contourLru.set(key, hit);
      return hit;
    }

    function putCachedContourSegments(key, segments) {
      if (!key || !segments) return;
      if (contourLru.has(key)) contourLru.delete(key);
      contourLru.set(key, segments);
      while (contourLru.size > CONTOUR_LRU_MAX) {
        const oldest = contourLru.keys().next().value;
        contourLru.delete(oldest);
      }
    }

    function getCachedContourSegments(hm, values, min, max) {
      const key = contourCacheKey(hm, values, min, max);
      const hit = contourLru.get(key);
      if (hit !== undefined) {
        contourLru.delete(key);
        contourLru.set(key, hit);
        return hit;
      }
      const flat = extractAllContours(values, hm.nx, hm.ny, min, max, hm.logScale, levelAt, isoSegments);
      putCachedContourSegments(key, flat);
      return flat;
    }

    function drawContours(ctx, hm, values, min, max, left, bottom, width, height) {
      if (!(max > min)) return;
      const sx = width / hm.nx, sy = height / hm.ny;
      const flat = getCachedContourSegments(hm, values, min, max);
      if (flat.length === 0) return;
      ctx.save();
      ctx.beginPath();
      for (let i = 0; i < flat.length; i += 4) {
        ctx.moveTo(left + (flat[i] + 0.5) * sx, bottom - (flat[i + 1] + 0.5) * sy);
        ctx.lineTo(left + (flat[i + 2] + 0.5) * sx, bottom - (flat[i + 3] + 0.5) * sy);
      }
      ctx.lineJoin = 'round';
      ctx.lineWidth = 2;
      ctx.strokeStyle = hm.cells ? 'rgba(255,255,255,0.66)' : 'rgba(12,18,28,0.58)';
      ctx.stroke();
      ctx.lineWidth = 0.9;
      ctx.strokeStyle = hm.cells ? 'rgba(10,29,47,0.74)' : 'rgba(255,255,255,0.94)';
      ctx.stroke();
      ctx.restore();
    }

    const api = {
      sampleScalar,
      levelAt,
      computeTextureDimensions,
      buildColorLut,
      renderFieldPixels,
      fieldTexture,
      isoSegments,
      extractAllContours,
      sampleValuesSignature,
      contourCacheKey,
      getCachedContourSegments,
      getCachedContourSegmentsIfPresent,
      putCachedContourSegments,
      drawContours,
    };

    if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
      Object.assign(globalThis, { PcbCanvasField: api });
    }
    if (typeof module !== 'undefined' && module.exports) {
      Object.assign(module, { exports: api });
    }
    return api;
  })();
