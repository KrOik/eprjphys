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

    // Upsample the scalar before applying the nonlinear colour ramp. GPU filtering
    // handles the remaining fractional scale without allocating a board-sized bitmap.
    const textureBuffers = new WeakMap();
    function fieldTexture(hm, values, min, max, ramp, vectorMask, reuse, maxCap) {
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
      const stepX = nx / outW;
      const stepY = ny / outH;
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
          lut: Array.from({ length: 1025 }, (_, i) => ramp(i / 1024)),
        };
        textureBuffers.set(off, buffer);
      } else {
        // Missing cells must stay transparent when changing layers or boards.
        buffer.img.data.fill(0);
      }
      const { img, lut } = buffer;
      const log = hm.logScale && min > 0;
      const scale = max > min ? 1024 / (log ? Math.log(max / min) : max - min) : 0;
      for (let py = 0; py < off.height; py++) {
        const y = (py + 0.5) * stepY - 0.5;
        const ry = Math.max(0, Math.min(ny - 1, Math.round(y)));
        let k = (off.height - 1 - py) * off.width * 4;
        for (let px = 0; px < off.width; px++, k += 4) {
          const x = (px + 0.5) * stepX - 0.5;
          const rx = Math.max(0, Math.min(nx - 1, Math.round(x)));
          if (!vectorMask && !Number.isFinite(values[ry * nx + rx])) continue;
          const v = sampleScalar(values, nx, ny, x, y);
          if (!Number.isFinite(v)) continue;
          const t = Math.max(0, Math.min(1024, (log ? Math.log(Math.max(min, v) / min) : v - min) * scale));
          const lo = Math.min(1023, Math.floor(t)), f = t - lo;
          const a = lut[lo], b = lut[lo + 1];
          img.data[k] = a[0] + (b[0] - a[0]) * f;
          img.data[k + 1] = a[1] + (b[1] - a[1]) * f;
          img.data[k + 2] = a[2] + (b[2] - a[2]) * f;
          img.data[k + 3] = 255;
        }
      }
      ctx.putImageData(img, 0, 0);
      return off;
    }

    // Marching squares in cell-centre coordinates, using the bilinear saddle
    // determinant for ambiguous cases. A contour never bridges a missing corner,
    // skips negligible-gradient cells, and prunes tiny isolated pad-edge stubs.
    function isoSegments(values, nx, ny, level, minGrad) {
      const raw = [];
      const gradFloor = Number.isFinite(minGrad) && minGrad > 0 ? minGrad : 0;
      for (let y = 0; y < ny - 1; y++) {
        for (let x = 0; x < nx - 1; x++) {
          const i = y * nx + x;
          const a = values[i], b = values[i + 1], c = values[i + nx + 1], d = values[i + nx];
          if (!Number.isFinite(a) || !Number.isFinite(b) || !Number.isFinite(c) || !Number.isFinite(d)) continue;
          const lo = Math.min(a, b, c, d);
          const hi = Math.max(a, b, c, d);
          if (level < lo || level > hi || (hi - lo) <= gradFloor) continue;
          const edges = [];
          if ((a >= level) !== (b >= level)) edges.push([x + (level - a) / (b - a), y]);
          if ((b >= level) !== (c >= level)) edges.push([x + 1, y + (level - b) / (c - b)]);
          if ((d >= level) !== (c >= level)) edges.push([x + (level - d) / (c - d), y + 1]);
          if ((a >= level) !== (d >= level)) edges.push([x, y + (level - a) / (d - a)]);
          if (edges.length === 4 && (a - level) * (c - level) < (b - level) * (d - level)) {
            edges.push(edges.shift());
          }
          for (let j = 0; j < edges.length; j += 2) {
            const p0 = edges[j], p1 = edges[j + 1];
            const len = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]);
            if (len > 1e-4) raw.push([p0[0], p0[1], p1[0], p1[1], len]);
          }
        }
      }
      if (raw.length === 0) return [];
      if (nx <= 4 || ny <= 4 || !(gradFloor > 0)) {
        const direct = [];
        for (let i = 0; i < raw.length; i++) {
          const s = raw[i];
          direct.push(s[0], s[1], s[2], s[3]);
        }
        return direct;
      }

      // Group connected segments into chains and prune tiny isolated 1-2 segment noise fragments
      const keyOf = (px, py) => Math.round(px * 512) + ',' + Math.round(py * 512);
      const adj = new Map();
      const addAdj = (k, idx) => {
        let bucket = adj.get(k);
        if (!bucket) { bucket = []; adj.set(k, bucket); }
        bucket.push(idx);
      };
      for (let idx = 0; idx < raw.length; idx++) {
        addAdj(keyOf(raw[idx][0], raw[idx][1]), idx);
        addAdj(keyOf(raw[idx][2], raw[idx][3]), idx);
      }

      const visited = new Uint8Array(raw.length);
      const lines = [];
      for (let idx = 0; idx < raw.length; idx++) {
        if (visited[idx]) continue;
        const comp = [];
        const stack = [idx];
        visited[idx] = 1;
        let totalLen = 0;
        while (stack.length) {
          const cur = stack.pop();
          const seg = raw[cur];
          comp.push(cur);
          totalLen += seg[4];
          const k0 = keyOf(seg[0], seg[1]);
          const k1 = keyOf(seg[2], seg[3]);
          for (const nb of (adj.get(k0) || [])) {
            if (!visited[nb]) { visited[nb] = 1; stack.push(nb); }
          }
          for (const nb of (adj.get(k1) || [])) {
            if (!visited[nb]) { visited[nb] = 1; stack.push(nb); }
          }
        }
        // Keep meaningful contours (>= 3 segments or total length >= 2.2 grid cells)
        if (comp.length >= 3 || totalLen >= 2.2) {
          for (let c = 0; c < comp.length; c++) {
            const s = raw[comp[c]];
            lines.push(s[0], s[1], s[2], s[3]);
          }
        }
      }
      return lines;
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

    // Cache marching-squares contour geometry per scalar buffer & value range so
    // pan/zoom/hover redraws reproject existing segments without re-running marching squares.
    const contourCache = new WeakMap();
    function getCachedContourSegments(hm, values, min, max) {
      const logFlag = Boolean(hm.logScale && min > 0);
      const cacheKey = hm.nx + 'x' + hm.ny + '|' + min + '|' + max + '|' + (logFlag ? '1' : '0');
      const canCache = values && typeof values === 'object' && !hm.streaming && !hm.scrubbing;
      // Guard against in-place mutation of reused Float32Array buffers (e.g. GndField playback)
      const sampleSig = canCache ? sampleValuesSignature(values) : '';
      if (canCache) {
        const hit = contourCache.get(values);
        if (hit && hit.key === cacheKey && hit.sampleSig === sampleSig) {
          return hit.segments;
        }
      }
      const minGrad = (max - min) * 1e-4;
      const levels = [];
      let totalCoords = 0;
      for (let n = 1; n < 8; n++) {
        const segs = isoSegments(values, hm.nx, hm.ny, levelAt(min, max, hm.logScale, n / 8), minGrad);
        if (segs.length > 0) {
          levels.push(segs);
          totalCoords += segs.length;
        }
      }
      const flat = new Float32Array(totalCoords);
      let cursor = 0;
      for (let l = 0; l < levels.length; l += 1) {
        const segs = levels[l];
        for (let i = 0; i < segs.length; i += 1) {
          flat[cursor++] = segs[i];
        }
      }
      if (canCache) {
        contourCache.set(values, { key: cacheKey, sampleSig, segments: flat });
      }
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
      fieldTexture,
      isoSegments,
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
