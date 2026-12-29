  // One complex phasor per active cell. Frequencies are solver samples; fractional
  // slider positions interpolate the components, never wrapped phase angles.
  const GndField = (() => {
    const TAU = 2 * Math.PI;
    const clamp = (x, min, max) => Math.max(min, Math.min(max, x));
    const magnitude = (a, i) => Math.hypot(a[i + 1], a[i + 2], a[i + 3], a[i + 4]);
    function getFieldPalette() {
      if (typeof getCssToken === 'undefined') return {};
      return {
        paper: [getCssToken('--field-paper-top'), getCssToken('--field-paper-bottom')],
        bg: getCssToken('--field-backdrop'), grid: 'rgba(50,78,76,0.065)', edge: getCssToken('--field-edge'),
        cool: getCssToken('--field-cool'), warm: getCssToken('--field-warm'), ink: getCssToken('--field-plot-text'),
        white: getCssToken('--field-white'),
      };
    }
    // Uniform steps in the selected linear or logarithmic coordinate.
    const spectrum = [
      [0, 45, 226], [0, 132, 255], [0, 219, 255], [0, 232, 166],
      [60, 222, 43], [164, 240, 0], [255, 238, 0], [255, 126, 0], [238, 12, 0],
    ];

    function heat(t) {
      const u = t * (spectrum.length - 1);
      const i = Math.min(spectrum.length - 2, Math.floor(u));
      return spectrum[i].map((v, c) => v + (spectrum[i + 1][c] - v) * (u - i));
    }

    function diverging(t) {
      const k = Math.abs(2 * t - 1);
      const end = t < 0.5 ? [0, 171, 202] : [245, 104, 4];
      return [246, 247, 238].map((v, i) => v + (end[i] - v) * k);
    }

    function plotRange(field, log, locked) {
      const max = locked ? locked.max : field.max || 1;
      const logScale = !field.delta && log && max > 0;
      const min = field.delta ? -max : locked ? locked.min : logScale ? max / 1000 : 0;
      return { min, max, logScale };
    }

    const IS_LITTLE_ENDIAN = (() => {
      const probe = new ArrayBuffer(4);
      new Uint32Array(probe)[0] = 0x01020304;
      return new Uint8Array(probe)[0] === 0x04;
    })();

    function unpack(str) {
      if (!str) return new Float32Array(0);
      const binary = atob(str);
      const count = binary.length >>> 2;
      if (count === 0) return new Float32Array(0);
      const alignedLen = count << 2;
      const buf = new ArrayBuffer(alignedLen);
      const bytes = new Uint8Array(buf);
      for (let i = 0; i < alignedLen; i++) bytes[i] = binary.charCodeAt(i);
      if (IS_LITTLE_ENDIAN) return new Float32Array(buf);
      const view = new DataView(buf);
      const floats = new Float32Array(count);
      for (let i = 0; i < count; i++) floats[i] = view.getFloat32(i << 2, true);
      return floats;
    }

    // Keep only the two endpoints per series and one interpolation buffer.
    // Never interpolate in place on a decoded solver sample.
    function interpolate(frames, position, layer, cache) {
      const lo = Math.floor(position), f = position - lo;
      const decode = frame => {
        if (!frame || frame.lazy === true) return new Float32Array(0);
        if (layer == null) return unpack(frame.via_a);
        return unpack(frame.layers && frame.layers[layer]);
      };
      if (cache.layer !== layer || cache.frames !== frames) {
        cache.layer = layer;
        cache.frames = frames;
        cache.index = -2;
        cache.leftFrame = null;
        cache.rightFrame = null;
      }
      const leftFrame = frames[lo];
      const rightFrame = f ? frames[lo + 1] : null;
      if (lo !== cache.index || cache.leftFrame !== leftFrame) {
        const left = lo === cache.index + 1 && cache.right && cache.rightFrame === leftFrame
          ? cache.right
          : decode(leftFrame);
        cache.right = lo === cache.index - 1 && cache.leftFrame === frames[lo + 1] ? cache.left : null;
        cache.rightFrame = cache.right ? frames[lo + 1] : null;
        cache.left = left;
        cache.leftFrame = leftFrame;
        cache.index = lo;
      }
      const a = cache.left;
      if (!f) return a;
      if (!cache.right || cache.rightFrame !== rightFrame) {
        cache.right = decode(rightFrame);
        cache.rightFrame = rightFrame;
      }
      const b = cache.right;
      if (b.length !== a.length) return a.length ? a : b;
      if (cache.mix?.length !== a.length) cache.mix = new Float32Array(a.length);
      const mix = cache.mix;
      for (let i = 0; i < a.length; i++) mix[i] = a[i] + f * (b[i] - a[i]);
      return mix;
    }

    function viaFlows(grid, frames, position, layer, before, cache) {
      const amps = interpolate(frames, position, null, cache.amps ??= {});
      const base = before === frames ? amps : before && interpolate(before, position, null, cache.base ??= {});
      const barrelPeak = new Map();
      grid.via_segments.forEach((seg, i) => {
        const segRe = amps[2 * i] || 0;
        const segIm = amps[2 * i + 1] || 0;
        const segMag = Math.hypot(segRe, segIm);
        const bRe = base ? (base[2 * i] || 0) : 0;
        const bIm = base ? (base[2 * i + 1] || 0) : 0;
        const bMag = Math.hypot(bRe, bIm);
        const prev = barrelPeak.get(seg.id);
        if (!prev) {
          barrelPeak.set(seg.id, { mag: segMag, re: segRe, im: segIm, baseMag: bMag });
        } else {
          if (segMag > prev.mag) {
            prev.mag = segMag;
            prev.re = segRe;
            prev.im = segIm;
          }
          if (bMag > prev.baseMag) prev.baseMag = bMag;
        }
      });
      let totalBarrelMag = 0;
      for (const pk of barrelPeak.values()) totalBarrelMag += pk.mag;

      const byBarrel = new Map();
      // Positive is leaving the displayed sheet. On an inner plane subtract
      // incoming barrel current from outgoing, including the relative phase,
      // while also preserving physical through-barrel magnitude & share %.
      grid.via_segments.forEach((seg, i) => {
        const sign = seg.from_layer === layer ? 1 : seg.to_layer === layer ? -1 : 0;
        if (!sign) return;
        if (!byBarrel.has(seg.id)) {
          byBarrel.set(seg.id, { ...seg, re: 0, im: 0, baseRe: 0, baseIm: 0, other: [] });
        }
        const v = byBarrel.get(seg.id);
        v.other.push(sign > 0 ? seg.to_layer : seg.from_layer);
        v.re += sign * amps[2 * i];
        v.im += sign * amps[2 * i + 1];
        if (base) {
          v.baseRe += sign * base[2 * i];
          v.baseIm += sign * base[2 * i + 1];
        }
      });
      return Array.from(byBarrel.values(), v => {
        const tapAbs = Math.hypot(v.re, v.im);
        const pk = barrelPeak.get(v.id) || { mag: tapAbs, re: v.re, im: v.im, baseMag: 0 };
        const barrelAbs = Math.max(tapAbs, pk.mag);
        const barrelBase = Math.max(Math.hypot(v.baseRe, v.baseIm), pk.baseMag);
        return {
          ...v,
          abs: tapAbs,
          baseline: Math.hypot(v.baseRe, v.baseIm),
          barrelAbs,
          barrelBase,
          barrelRe: pk.re,
          barrelIm: pk.im,
          barrelSharePct: totalBarrelMag > 1e-12 ? (100 * barrelAbs / totalBarrelMag) : 0,
        };
      });
    }

    function read(fs, layer, position, mode, view, cache = {}) {
      const grid = fs.grid;
      const cells = grid.cells[layer];
      const before = fs.before || fs.frames;
      const frames = view === 'before' ? before : fs.after;
      const delta = view === 'delta';
      const a = interpolate(before, position, layer, cache.before ??= {});
      const b = fs.after ? interpolate(fs.after, position, layer, cache.after ??= {}) : a;
      const data = view === 'before' ? a : b;
      const hm = { ...grid, layer };
      if (cache.cells !== cells || cache.grid !== grid) {
        cache.cells = cells;
        cache.grid = grid;
        cache.values = new Float32Array(grid.nx * grid.ny).fill(NaN);
        cache.components = Array.from({ length: 4 }, () => new Float32Array(cache.values.length).fill(NaN));
      }
      const { values, components } = cache;
      let peak = 0, range = 0, jMax = 0;
      for (let k = 0; k < cells.length; k++) {
        const i = k * 5, idx = cells[k];
        const v0 = mode === 'v_mv' ? a[i] : magnitude(a, i);
        const v1 = b === a ? v0 : mode === 'v_mv' ? b[i] : magnitude(b, i);
        const v = delta ? v1 - v0 : view === 'before' ? v0 : v1;
        values[idx] = v;
        peak = Math.max(peak, Math.abs(v));
        range = Math.max(range, v0, v1);
        for (let c = 0; c < 4; c++) components[c][idx] = data[i + c + 1];
        jMax = Math.max(jMax, mode === 'v_mv' ? magnitude(data, i) : data === a ? v0 : v1);
      }
      const max = delta ? peak : range;
      const vias = viaFlows(grid, frames, position, layer, fs.before, cache);
      return {
        hm, values, components, cells, jMax, peak, max, min: delta ? -max : 0,
        ramp: delta ? diverging : heat, delta,
        vias: view === 'before' ? vias.filter(v => !v.candidate) : vias,
      };
    }

    // Support old bridge results without pretending the static arrows contain phase.
    function legacy(fs, layer, position, mode) {
      if (!fs || !fs.available_indices || !fs.available_indices.length) return null;
      const index = fs.available_indices.reduce((a, b) => Math.abs(a - position) <= Math.abs(b - position) ? a : b);
      const snap = fs.snapshots[index], data = snap.layers[layer];
      if (!data || !data[mode] || !data[mode].length) return null;
      const ny = data[mode].length, nx = data[mode][0].length;
      const [x, y, right, top] = fs.bounds_mm;
      const hm = { nx, ny, layer, origin_mm: [x, y], dx_mm: (right - x) / nx, dy_mm: (top - y) / ny };
      const values = data[mode].flat();
      const peak = values.reduce((m, v) => Math.max(m, v || 0), 0);
      return { hm, values, min: 0, max: peak, peak, ramp: heat, vias: [], legacy: snap.freq_label };
    }

    function project(field, phase, vx, vy) {
      const c = Math.cos(phase), s = Math.sin(phase);
      const [xr, xi, yr, yi] = field.components;
      for (let k = 0; k < field.cells.length; k++) {
        const i = field.cells[k];
        vx[i] = xr[i] * c - xi[i] * s;
        vy[i] = yr[i] * c - yi[i] * s;
      }
    }

    // Spacing is in CSS pixels. Moving arrows need room for their trails.
    const arrowLimits = {
      stream: { minPitch: 32, maxPitch: 80, maxCount: 640 },
      vectors: { minPitch: 26, maxPitch: 64, maxCount: 960 },
    };
    const TRAIL_ALPHA_BUCKETS = 10;

    function arrowPitch(mode, width, height, hm, scale) {
      const { minPitch, maxPitch, maxCount } = arrowLimits[mode];
      // Follow the board at high zoom, even when the solver mesh is very fine.
      const stepMm = Math.max(0.45, Math.max(hm.dx_mm, hm.dy_mm) / 2);
      const pitch = clamp(stepMm * scale, minPitch, maxPitch);
      // Budget whole rows and columns, including partial ones after a pan.
      // On oversized canvases the count limit takes priority over maxPitch.
      const cols = clamp(Math.round(Math.sqrt(maxCount * width / height)), 1, maxCount);
      const rows = Math.floor(maxCount / cols);
      return Math.max(pitch, Math.ceil(width / cols), Math.ceil(height / rows));
    }

    class Flow {
      constructor() {
        this.phase = 0;
        this.points = [];
        this.labels = [];
        this.warm = true;
        this.maskSample = undefined;
        this._projectedDcField = null;
        this._trailBuckets = Array.from({ length: TRAIL_ALPHA_BUCKETS }, () => /** @type {any[]} */ ([]));
      }

      setField(engine, field, ac, mode = 'none', selectedId = null, palette = getFieldPalette()) {
        this.engine = engine;
        this.palette = palette;
        this.mode = mode;
        if (this.field !== field) {
          this.fresh = true;
          this._projectedDcField = null;
        }
        this.field = field;
        this.ac = ac;
        const { width, height, dpr } = engine.viewport;
        const { hm } = field;
        this.width = width;
        this.height = height;
        const [left, bottom] = engine.worldToScreen(...hm.origin_mm);
        const sx = hm.dx_mm * engine.cam.scale, sy = hm.dy_mm * engine.cam.scale;
        // The board already supplies the holes. Project only the active probe.
        this.selectedVia = null;
        const via = selectedId == null ? null : field.vias.find(v => v.id === selectedId);
        if (via) {
          const [x, y] = engine.worldToScreen(via.x_mm, via.y_mm);
          if (x >= 0 && y >= 0 && x < width && y < height) this.selectedVia = { ...via, x, y };
        }
        this.dpr = dpr;
        if (mode === 'none') {
          this.mask = undefined;
          this.maskSample = undefined;
        } else {
          this.mask = engine.getCopperMask();
          this.maskSample = this.mask && typeof engine.copperMaskSample === 'function'
            ? engine.copperMaskSample()
            : null;
        }
        this.coverage = null;
        const key = [width, height, left, bottom, sx, sy, hm.layer, hm.nx, hm.ny, !!this.mask, mode].join('|');
        if (this.key === key && this.grid === hm.cells) return;
        this.fresh = true;
        this.warm = true;
        this.key = key;
        this.grid = hm.cells;
        this.left = left;
        this.bottom = bottom;
        this.sx = sx;
        this.sy = sy;
        this.points = [];
        this.headBins = null;
        if (mode === 'none' || field.legacy || width <= 0 || height <= 0) return;
        this.vx = new Float32Array(hm.nx * hm.ny).fill(NaN);
        this.vy = new Float32Array(hm.nx * hm.ny).fill(NaN);
        this._projectedDcField = null;
        const pitch = arrowPitch(mode, width, height, hm, engine.cam.scale);
        this.speed = clamp(height * 0.28, 62, 140);
        this.pitch = pitch;
        if (mode === 'stream') {
          this.trailLimit = Math.min(0.72 * pitch, 40);
          this.stride = Math.ceil(width / pitch) + 2;
          this.headBins = new Array(this.stride * (Math.ceil(height / pitch) + 2));
        }
        // Anchor the lattice to the board so that a pan cannot change the sample sites.
        const first = (start, span) => {
          const center = start + Math.min(pitch, span) / 2;
          return center + pitch * Math.max(0, Math.ceil(-center / pitch));
        };
        const x0 = first(left, hm.nx * sx), y0 = first(bottom - hm.ny * sy, hm.ny * sy);
        for (let y = y0; y < Math.min(height, bottom); y += pitch) {
          for (let x = x0; x < Math.min(width, left + hm.nx * sx); x += pitch) {
            if (!this.valid(x, y)) continue;
            if (mode === 'vectors') {
              this.points.push({ x, y });
            } else {
              const index = this.points.length;
              const p = { homeX: x, homeY: y, start: 5 + (index * 17) % 21, tail: new Float32Array(126), dirX: 0, dirY: 0 };
              this.seed(p);
              this.points.push(p);
            }
          }
        }
      }

      valid(x, y) {
        if (x < 0 || y < 0 || x >= this.width || y >= this.height) return false;
        const { hm, values } = this.field;
        const col = Math.floor((x - this.left) / this.sx);
        const row = Math.floor((this.bottom - y) / this.sy);
        if (col < 0 || row < 0 || col >= hm.nx || row >= hm.ny || !Number.isFinite(values[row * hm.nx + col])) return false;
        // A static map only needs pixel readback when placing a trial via.
        if (this.mask === undefined) {
          this.mask = this.engine.getCopperMask();
          this.maskSample = this.mask && typeof this.engine.copperMaskSample === 'function'
            ? this.engine.copperMaskSample()
            : null;
        }
        if (!this.mask) return true;
        const sample = this.maskSample;
        if (sample) {
          const sx = Math.floor((x / this.width) * sample.width);
          const sy = Math.floor((y / this.height) * sample.height);
          if (sx < 0 || sy < 0 || sx >= sample.width || sy >= sample.height) return false;
          return sample.data[((sy * sample.width + sx) << 2) + 3] > 100;
        }
        if (this.maskSample === null && typeof this.engine.isCopperAt !== 'function') return true;
        if (typeof this.engine.isCopperAt === 'function') {
          return this.engine.isCopperAt(x, y);
        }
        if (!this.coverage) this.coverage = this.engine.copperPixels();
        const px = Math.floor(x * this.dpr), py = Math.floor(y * this.dpr);
        if (px < 0 || py < 0 || px >= this.mask.width) return false;
        const offset = 4 * (py * this.mask.width + px) + 3;
        return offset >= 0 && offset < this.coverage.length && this.coverage[offset] > 100;
      }

      seed(p) {
        p.x = p.homeX;
        p.y = p.homeY;
        p.age = 0;
        p.life = 1.15 + p.start * 0.039;
        p.count = 0;
        return true;
      }

      velocity(x, y) {
        const { hm, jMax } = this.field;
        const gx = (x - this.left) / this.sx - 0.5, gy = (this.bottom - y) / this.sy - 0.5;
        const u = PcbCanvasEngine.sampleScalar(this.vx, hm.nx, hm.ny, gx, gy);
        const v = -PcbCanvasEngine.sampleScalar(this.vy, hm.nx, hm.ny, gx, gy);
        const magnitude = Math.sqrt(u * u + v * v);
        // Compress dynamic range only for display. Retain direction and zero crossings.
        this.strength = Math.cbrt(magnitude / jMax);
        const scale = magnitude > 0 ? this.speed * this.strength / magnitude : 0;
        this.u = u * scale;
        this.v = v * scale;
      }

      // Keep a half second of world-aligned motion. A time window keeps streaks
      // the same length on 60 Hz and high-refresh displays.
      advance(p, dt) {
        p.age += dt;
        if (p.age > p.life) return this.seed(p);
        this.velocity(p.x, p.y);
        this.velocity(p.x + this.u * dt / 2, p.y + this.v * dt / 2);
        const dx = this.u * dt, dy = this.v * dt;
        if (!Number.isFinite(dx + dy)) return this.seed(p);
        const steps = Math.max(1, Math.ceil(Math.max(Math.abs(dx), Math.abs(dy)) * this.dpr));
        for (let k = 1; k <= steps; k++) {
          if (!this.valid(p.x + dx * k / steps, p.y + dy * k / steps)) return this.seed(p);
        }
        // Drop the old tail at a direction reversal, without losing phase.
        if (p.count && dx * (p.x - p.tail[0]) + dy * (p.y - p.tail[1]) < 0) p.count = 0;
        if (!p.count || p.age - p.tail[2] >= 0.014) {
          p.tail.copyWithin(3, 0, p.count);
          p.tail[0] = p.x;
          p.tail[1] = p.y;
          p.tail[2] = p.age;
          p.count = Math.min(p.tail.length, p.count + 3);
        }
        while (p.count && p.age - p.tail[p.count - 1] > 0.58) p.count -= 3;
        p.x += dx;
        p.y += dy;
        const fade = clamp(Math.min(p.age * 1.7, p.life - p.age) / 0.32, 0, 1);
        p.light = clamp((this.strength - 0.04) * 1.72, 0, 1) * fade * fade * (3 - 2 * fade);
        return true;
      }

      // Fixed sampling sites show phase rotation without advecting or reseeding
      // glyphs. Their length is compressed relative to the layer peak.
      drawVectors(ctx) {
        ctx.beginPath();
        for (const p of this.points) {
          this.velocity(p.x, p.y);
          const s = this.strength;
          if (!(s > 0.036)) continue;
          const u = this.u / (this.speed * s), v = this.v / (this.speed * s);
          const length = Math.min(this.pitch * 0.84, 26) * Math.min(1, 1.54 * s);
          const head = Math.min(length * 0.48, 5.2);
          const wing = head * 0.5, shaft = Math.min(0.85, length * 0.078);
          const x = p.x + u * length * 0.5, y = p.y + v * length * 0.5;
          const a = x - u * head, b = y - v * head;
          const tx = x - u * length, ty = y - v * length;
          ctx.moveTo(x, y);
          ctx.lineTo(a - v * wing, b + u * wing);
          ctx.lineTo(a - v * shaft, b + u * shaft);
          ctx.lineTo(tx - v * shaft, ty + u * shaft);
          ctx.lineTo(tx + v * shaft, ty - u * shaft);
          ctx.lineTo(a + v * shaft, b - u * shaft);
          ctx.lineTo(a + v * wing, b - u * wing);
          ctx.closePath();
        }
        ctx.strokeStyle = 'rgba(255,255,255,0.54)';
        ctx.lineWidth = 1.25;
        ctx.stroke();
        ctx.fillStyle = 'rgba(7,20,34,0.9)';
        ctx.fill();
      }

      // Paths can converge near vias. Fade crowded heads without stopping the
      // particles. One empty border around the bins keeps all nine lookups valid.
      headOpacity(p) {
        const { pitch, stride, headBins, trailLimit } = this;
        const bin = (1 + Math.floor(p.y / pitch)) * stride + 1 + Math.floor(p.x / pitch);
        let nearest2 = trailLimit ** 2;
        for (let row = bin - stride; row <= bin + stride; row += stride) {
          for (let i = row - 1; i <= row + 1; i++) {
            for (let q = headBins[i]; q; q = q.next) {
              nearest2 = Math.min(nearest2, (p.x - q.x) ** 2 + (p.y - q.y) ** 2);
            }
          }
        }
        const opacity = clamp((Math.sqrt(nearest2) / trailLimit - 0.6) / 0.4, 0, 1);
        if (opacity > 0) {
          p.next = headBins[bin];
          headBins[bin] = p;
        }
        return opacity;
      }

      _appendTrailPath(ctx, p, u, v) {
        ctx.moveTo(p.x, p.y);
        let remaining = this.trailLimit;
        let x = p.x, y = p.y;
        for (let i = 0; i < p.count; i += 3) {
          const tx = p.tail[i], ty = p.tail[i + 1];
          const segment = Math.hypot(tx - x, ty - y);
          if (segment > remaining) {
            ctx.lineTo(x + (tx - x) * remaining / segment, y + (ty - y) * remaining / segment);
            break;
          }
          ctx.lineTo(tx, ty);
          remaining -= segment;
          x = tx;
          y = ty;
        }
        ctx.moveTo(p.x - 3 * u - 2.2 * v, p.y - 3 * v + 2.2 * u);
        ctx.lineTo(p.x, p.y);
        ctx.lineTo(p.x - 3 * u + 2.2 * v, p.y - 3 * v - 2.2 * u);
      }

      drawTrail(ctx, p, buckets) {
        if (p.count < 6 || p.light < 0.035) return;
        const dx = p.x - p.tail[3], dy = p.y - p.tail[4];
        const len = Math.hypot(dx, dy);
        if (len < 0.1) return;
        const opacity = this.headOpacity(p);
        if (!opacity) return;
        const u = dx / len, v = dy / len;
        const alpha = Math.sqrt(p.light) * opacity;
        if (buckets) {
          p.dirX = u;
          p.dirY = v;
          const idx = clamp(Math.round(alpha * TRAIL_ALPHA_BUCKETS) - 1, 0, TRAIL_ALPHA_BUCKETS - 1);
          buckets[idx].push(p);
          return;
        }
        ctx.beginPath();
        this._appendTrailPath(ctx, p, u, v);
        ctx.globalAlpha = alpha;
        ctx.strokeStyle = 'rgba(255,255,255,0.7)';
        ctx.lineWidth = 2.4;
        ctx.stroke();
        ctx.strokeStyle = this.palette.ink;
        ctx.lineWidth = 1.15;
        ctx.stroke();
      }

      _flushTrailBuckets(ctx, buckets) {
        for (let i = 0; i < buckets.length; i++) {
          const bucket = buckets[i];
          if (!bucket.length) continue;
          ctx.beginPath();
          for (let j = 0; j < bucket.length; j++) {
            const p = bucket[j];
            this._appendTrailPath(ctx, p, p.dirX, p.dirY);
          }
          ctx.globalAlpha = (i + 1) / TRAIL_ALPHA_BUCKETS;
          ctx.strokeStyle = 'rgba(255,255,255,0.7)';
          ctx.lineWidth = 2.4;
          ctx.stroke();
          ctx.strokeStyle = this.palette.ink;
          ctx.lineWidth = 1.15;
          ctx.stroke();
          bucket.length = 0;
        }
      }

      nearestVia(x, y) {
        const [wx, wy] = this.engine.screenToWorld(x, y);
        let best = null, distance2 = (6 / this.engine.cam.scale) ** 2;
        for (const v of this.field.vias) {
          const dx = v.x_mm - wx, dy = v.y_mm - wy;
          const d2 = dx * dx + dy * dy;
          if (d2 < distance2) { best = v; distance2 = d2; }
        }
        return best;
      }

      drawViaSelection(ctx) {
        if (!this.selectedVia) return;
        const { x, y } = this.selectedVia;
        ctx.save();
        ctx.beginPath();
        for (const dx of [-1, 1]) {
          for (const dy of [-1, 1]) {
            ctx.moveTo(x + 3 * dx, y + 8 * dy);
            ctx.lineTo(x + 8 * dx, y + 8 * dy);
            ctx.lineTo(x + 8 * dx, y + 3 * dy);
          }
        }
        ctx.strokeStyle = 'rgba(10,29,47,0.8)';
        ctx.lineWidth = 2.5;
        ctx.stroke();
        ctx.strokeStyle = this.palette.white || 'white';
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.restore();
      }

      viaDirection() {
        const v = this.selectedVia;
        if (!v) return '';
        const phase = this.ac ? this.phase : 0;
        const current = v.re * Math.cos(phase) - v.im * Math.sin(phase);
        if (Math.abs(current) <= 1e-6 && (v.barrelAbs || 0) > 1e-5) return '穿层直通';
        return current > 1e-10 ? '入孔' : current < -1e-10 ? '出孔' : '近零';
      }

      advancePhase(dt) {
        if (this.ac) this.phase = (this.phase + dt * TAU / 6) % TAU;
      }

      draw(ctx, dt) {
        const phase = this.ac ? this.phase : 0;
        ctx.clearRect(0, 0, this.width, this.height);
        if (this.points.length && this.field.jMax > 0) {
          if (this.mode !== 'none' && this.engine) {
            this.mask = this.engine.getCopperMask();
            this.maskSample = this.mask && typeof this.engine.copperMaskSample === 'function'
              ? this.engine.copperMaskSample()
              : null;
          }
          if (this.ac || this._projectedDcField !== this.field) {
            project(this.field, phase, this.vx, this.vy);
            this._projectedDcField = this.ac ? null : this.field;
          }
          ctx.save();
          ctx.lineCap = ctx.lineJoin = 'round';
          if (this.mode === 'vectors') {
            this.drawVectors(ctx);
          } else {
            if (this.mask && this.engine && typeof this.engine.copperMaskSample === 'function') {
              this.maskSample = this.engine.copperMaskSample();
            }
            this.headBins.fill(null);
            const buckets = this._trailBuckets;
            for (const p of this.points) {
              if (this.warm || (!dt && this.fresh)) {
                this.seed(p);
                for (let i = 0; i < p.start; i++) this.advance(p, 1 / 30);
              } else if (dt && !this.advance(p, dt)) continue;
              this.drawTrail(ctx, p, buckets);
            }
            this._flushTrailBuckets(ctx, buckets);
          }
          if (this.mask) {
            ctx.globalCompositeOperation = 'destination-in';
            ctx.globalAlpha = 1;
            ctx.drawImage(this.mask, 0, 0, this.width, this.height);
          }
          ctx.restore();
          this.warm = false;
        }
        this.fresh = false;
        // Keep static port labels unobstructed by passing streamlines.
        for (const box of this.labels) ctx.clearRect(...box);
      }
    }

    // Place port markers (源1 / 敏1 / 0 V) slightly offset from their anchor and away from
    // nearby via dots/hotspots and existing labels so they remain unobstructed and legible.
    function placePortLabel(x, y, w, h, viewport, labels, vias) {
      const pad = 4;
      const viaClear = 12;
      const candidates = [
        [22, -34], [-22 - w, -34],
        [22, 16], [-22 - w, 16],
        [28, -9], [-28 - w, -9],
        [14, -48], [-14 - w, -48],
        [14, 28], [-14 - w, 28],
        [34, -28], [-34 - w, -28],
        [34, 14], [-34 - w, 14],
      ];
      const inBounds = (ox, oy) => ox >= pad && oy >= pad
        && ox + w <= viewport.width - pad && oy + h <= viewport.height - pad;
      const hitsLabel = (ox, oy) => labels.some(([lx, ly, lw, lh]) =>
        ox < lx + lw + 3 && ox + w + 3 > lx && oy < ly + (lh || 18) + 3 && oy + h + 3 > ly);
      const viaPenalty = (ox, oy) => {
        if (!Array.isArray(vias) || !vias.length) return 0;
        let score = 0;
        for (const v of vias) {
          const cx = clamp(v.x, ox, ox + w);
          const cy = clamp(v.y, oy, oy + h);
          const dist = Math.hypot(v.x - cx, v.y - cy);
          if (dist < viaClear) score += (viaClear - dist) + 10;
        }
        return score;
      };
      let best = null;
      let bestScore = Infinity;
      for (let i = 0; i < candidates.length; i++) {
        const [dx, dy] = candidates[i];
        const ox = x + dx, oy = y + dy;
        if (!inBounds(ox, oy) || hitsLabel(ox, oy)) continue;
        const score = viaPenalty(ox, oy) + i * 0.15;
        if (score < bestScore) {
          bestScore = score;
          best = [dx, dy];
          if (score < 1) break;
        }
      }
      return best;
    }

    return { read, legacy, project, plotRange, placePortLabel, Flow, getFieldPalette, unpack };
  })();
