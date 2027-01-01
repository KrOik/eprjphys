  // Lightweight zero-dependency WebGL2 3D thermal viewer for multi-layer PCBs and 3D solid voxels.
  // Renders PCB copper layers as masked textured planes and 3D solid voxels as instanced boxes,
  // with interactive X/Y/Z clipping planes, orbit/pan/zoom camera, 3D ray picking, transient sync,
  // and automatic fallback to the 2D Canvas workbench when WebGL2 is unavailable or lost.
  function createThermalViewer3D(opts) {
    const cfg = opts || {};
    const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

    const PLANE_VS = `#version 300 es
      precision highp float;
      in vec2 aPos;
      in vec2 aUv;
      uniform mat4 uMvp;
      uniform vec2 uOrigin;
      uniform vec2 uSize;
      uniform float uZ;
      out vec2 vUv;
      out vec3 vWorld;
      void main() {
        vec3 wp = vec3(uOrigin.x + aPos.x * uSize.x, uOrigin.y + aPos.y * uSize.y, uZ);
        vUv = aUv;
        vWorld = wp;
        gl_Position = uMvp * vec4(wp, 1.0);
      }
    `;

    const PLANE_FS = `#version 300 es
      precision highp float;
      in vec2 vUv;
      in vec3 vWorld;
      uniform sampler2D uTex;
      uniform vec3 uClipMax;
      uniform float uAlpha;
      out vec4 outColor;
      void main() {
        if (vWorld.x > uClipMax.x || vWorld.y > uClipMax.y || vWorld.z > uClipMax.z) discard;
        vec4 tex = texture(uTex, vUv);
        if (tex.a < 0.05) discard;
        outColor = vec4(tex.rgb, tex.a * uAlpha);
      }
    `;

    const VOXEL_VS = `#version 300 es
      precision highp float;
      in vec3 aPos;
      in vec3 aNormal;
      in vec3 aInstCenter;
      in vec3 aInstSize;
      in vec3 aInstColor;
      uniform mat4 uMvp;
      uniform float uZScale;
      out vec3 vNormal;
      out vec3 vColor;
      out vec3 vWorld;
      void main() {
        vec3 center = vec3(aInstCenter.x, aInstCenter.y, aInstCenter.z * uZScale);
        vec3 size = vec3(aInstSize.x * 0.96, aInstSize.y * 0.96, aInstSize.z * uZScale * 0.96);
        vec3 wp = center + aPos * size;
        vWorld = wp;
        vNormal = aNormal;
        vColor = aInstColor;
        gl_Position = uMvp * vec4(wp, 1.0);
      }
    `;

    const VOXEL_FS = `#version 300 es
      precision highp float;
      in vec3 vNormal;
      in vec3 vColor;
      in vec3 vWorld;
      uniform vec3 uClipMax;
      out vec4 outColor;
      void main() {
        if (vWorld.x > uClipMax.x || vWorld.y > uClipMax.y || vWorld.z > uClipMax.z) discard;
        vec3 lightDir = normalize(vec3(0.45, -0.55, 0.72));
        float ndl = max(dot(normalize(vNormal), lightDir), 0.0);
        float shade = 0.56 + 0.44 * ndl;
        outColor = vec4(vColor * shade, 0.94);
      }
    `;

    // Unit cube centered at origin (-0.5..+0.5) with per-face normals (24 verts, 36 indices)
    const CUBE_VERTS = new Float32Array([
      // +Z
      -0.5, -0.5, 0.5, 0, 0, 1, 0.5, -0.5, 0.5, 0, 0, 1, 0.5, 0.5, 0.5, 0, 0, 1, -0.5, 0.5, 0.5, 0, 0, 1,
      // -Z
      -0.5, -0.5, -0.5, 0, 0, -1, -0.5, 0.5, -0.5, 0, 0, -1, 0.5, 0.5, -0.5, 0, 0, -1, 0.5, -0.5, -0.5, 0, 0, -1,
      // +X
      0.5, -0.5, -0.5, 1, 0, 0, 0.5, 0.5, -0.5, 1, 0, 0, 0.5, 0.5, 0.5, 1, 0, 0, 0.5, -0.5, 0.5, 1, 0, 0,
      // -X
      -0.5, -0.5, -0.5, -1, 0, 0, -0.5, -0.5, 0.5, -1, 0, 0, -0.5, 0.5, 0.5, -1, 0, 0, -0.5, 0.5, -0.5, -1, 0, 0,
      // +Y
      -0.5, 0.5, -0.5, 0, 1, 0, -0.5, 0.5, 0.5, 0, 1, 0, 0.5, 0.5, 0.5, 0, 1, 0, 0.5, 0.5, -0.5, 0, 1, 0,
      // -Y
      -0.5, -0.5, -0.5, 0, -1, 0, 0.5, -0.5, -0.5, 0, -1, 0, 0.5, -0.5, 0.5, 0, -1, 0, -0.5, -0.5, 0.5, 0, -1, 0,
    ]);
    const CUBE_INDICES = new Uint16Array([
      0, 1, 2, 0, 2, 3,
      4, 5, 6, 4, 6, 7,
      8, 9, 10, 8, 10, 11,
      12, 13, 14, 12, 14, 15,
      16, 17, 18, 16, 18, 19,
      20, 21, 22, 20, 22, 23,
    ]);
    const QUAD_VERTS = new Float32Array([
      0, 0, 0, 0,
      1, 0, 1, 0,
      1, 1, 1, 1,
      0, 1, 0, 1,
    ]);
    const QUAD_INDICES = new Uint16Array([0, 1, 2, 0, 2, 3]);

    // Minimal column-major 4x4 matrix helpers
    function mat4Perspective(fovRad, aspect, near, far) {
      const f = 1.0 / Math.tan(fovRad * 0.5);
      const nf = 1.0 / (near - far);
      const out = new Float32Array(16);
      out[0] = f / Math.max(1e-4, aspect);
      out[5] = f;
      out[10] = (far + near) * nf;
      out[11] = -1;
      out[14] = 2 * far * near * nf;
      return out;
    }

    function mat4LookAt(eye, target, up) {
      let zx = eye[0] - target[0];
      let zy = eye[1] - target[1];
      let zz = eye[2] - target[2];
      const zLen = Math.hypot(zx, zy, zz) || 1;
      zx /= zLen; zy /= zLen; zz /= zLen;

      let xx = up[1] * zz - up[2] * zy;
      let xy = up[2] * zx - up[0] * zz;
      let xz = up[0] * zy - up[1] * zx;
      const xLen = Math.hypot(xx, xy, xz) || 1;
      xx /= xLen; xy /= xLen; xz /= xLen;

      const yx = zy * xz - zz * xy;
      const yy = zz * xx - zx * xz;
      const yz = zx * xy - zy * xx;

      const out = new Float32Array(16);
      out[0] = xx; out[1] = yx; out[2] = zx; out[3] = 0;
      out[4] = xy; out[5] = yy; out[6] = zy; out[7] = 0;
      out[8] = xz; out[9] = yz; out[10] = zz; out[11] = 0;
      out[12] = -(xx * eye[0] + xy * eye[1] + xz * eye[2]);
      out[13] = -(yx * eye[0] + yy * eye[1] + yz * eye[2]);
      out[14] = -(zx * eye[0] + zy * eye[1] + zz * eye[2]);
      out[15] = 1;
      return out;
    }

    function mat4Multiply(a, b) {
      const out = new Float32Array(16);
      for (let c = 0; c < 4; c += 1) {
        const b0 = b[c * 4];
        const b1 = b[c * 4 + 1];
        const b2 = b[c * 4 + 2];
        const b3 = b[c * 4 + 3];
        out[c * 4] = a[0] * b0 + a[4] * b1 + a[8] * b2 + a[12] * b3;
        out[c * 4 + 1] = a[1] * b0 + a[5] * b1 + a[9] * b2 + a[13] * b3;
        out[c * 4 + 2] = a[2] * b0 + a[6] * b1 + a[10] * b2 + a[14] * b3;
        out[c * 4 + 3] = a[3] * b0 + a[7] * b1 + a[11] * b2 + a[15] * b3;
      }
      return out;
    }

    function sampleThermalColor(tempC, tMin, tMax, rampId) {
      const norm = clamp((tempC - tMin) / Math.max(1e-6, tMax - tMin), 0, 1);
      if (typeof PcbCanvasEngine !== 'undefined' && PcbCanvasEngine && typeof PcbCanvasEngine.getScalarPalette === 'function') {
        const pal = PcbCanvasEngine.getScalarPalette(rampId || 'physics_heat');
        if (pal && typeof pal.sample === 'function') {
          return pal.sample(norm);
        }
      }
      const stops = [
        [68, 104, 214],
        [168, 62, 180],
        [224, 78, 102],
        [250, 168, 48],
        [254, 244, 152],
      ];
      const scaled = norm * (stops.length - 1);
      const i = Math.min(stops.length - 2, Math.floor(scaled));
      const u = scaled - i;
      return [
        Math.round(stops[i][0] + (stops[i + 1][0] - stops[i][0]) * u),
        Math.round(stops[i][1] + (stops[i + 1][1] - stops[i][1]) * u),
        Math.round(stops[i][2] + (stops[i + 1][2] - stops[i][2]) * u),
      ];
    }

    let canvas = /** @type {HTMLCanvasElement | null} */ (cfg.canvas || $('th3dCanvas'));
    /** @type {WebGL2RenderingContext | null} */
    let gl = null;
    let supported = true;
    let active = false;
    let disposed = false;

    let planeProg = null;
    let voxelProg = null;
    let quadVao = null;
    let quadVbo = null;
    let quadIbo = null;
    let cubeVao = null;
    let cubeVbo = null;
    let cubeIbo = null;
    let instCenterVbo = null;
    let instSizeVbo = null;
    let instColorVbo = null;
    /** @type {Array<{tex: WebGLTexture | null, zMm: number, layer: string, ox: number, oy: number, w: number, h: number, nx: number, ny: number, dx: number, tempArr: ArrayLike<number>}>} */
    let layerMeshes = [];
    /** @type {Array<{solidId: string, name: string, refdes: string | null, cx: number, cy: number, cz: number, sx: number, sy: number, sz: number, tempC: number}>} */
    let voxelItems = [];
    let voxelCount = 0;

    let result = null;
    let scaleLow = 25;
    let scaleHigh = 85;
    let colorRamp = 'physics_heat';
    let isPointOnBoard = typeof cfg.isPointOnBoard === 'function' ? cfg.isPointOnBoard : null;
    let bounds = { minX: 0, maxX: 50, minY: 0, maxY: 40, minZ: 0, maxZ: 2 };

    const cam = {
      yaw: -0.68,
      pitch: 0.58,
      dist: 95,
      target: [25, 20, 1],
    };
    const clipFrac = { x: 1.0, y: 1.0, z: 1.0 };
    let zScale = 4.0;
    let pinnedPick = null;
    let hoverPick = null;
    let dragMode = '';
    let dragX = 0;
    let dragY = 0;
    let movedDuringDrag = false;
    let rafId = 0;

    function compileShader(ctx, type, src) {
      const sh = ctx.createShader(type);
      if (!sh) return null;
      ctx.shaderSource(sh, src);
      ctx.compileShader(sh);
      if (!ctx.getShaderParameter(sh, ctx.COMPILE_STATUS)) {
        ctx.deleteShader(sh);
        return null;
      }
      return sh;
    }

    function createProgram(ctx, vsSrc, fsSrc) {
      const vs = compileShader(ctx, ctx.VERTEX_SHADER, vsSrc);
      const fs = compileShader(ctx, ctx.FRAGMENT_SHADER, fsSrc);
      if (!vs || !fs) {
        if (vs) ctx.deleteShader(vs);
        if (fs) ctx.deleteShader(fs);
        return null;
      }
      const prog = ctx.createProgram();
      if (!prog) return null;
      ctx.attachShader(prog, vs);
      ctx.attachShader(prog, fs);
      ctx.linkProgram(prog);
      ctx.deleteShader(vs);
      ctx.deleteShader(fs);
      if (!ctx.getProgramParameter(prog, ctx.LINK_STATUS)) {
        ctx.deleteProgram(prog);
        return null;
      }
      return prog;
    }

    function clearLayerTextures() {
      if (gl) {
        for (let i = 0; i < layerMeshes.length; i += 1) {
          if (layerMeshes[i].tex) gl.deleteTexture(layerMeshes[i].tex);
        }
      }
      layerMeshes = [];
    }

    function teardownGl() {
      clearLayerTextures();
      if (gl) {
        if (quadVao) gl.deleteVertexArray(quadVao);
        if (quadVbo) gl.deleteBuffer(quadVbo);
        if (quadIbo) gl.deleteBuffer(quadIbo);
        if (cubeVao) gl.deleteVertexArray(cubeVao);
        if (cubeVbo) gl.deleteBuffer(cubeVbo);
        if (cubeIbo) gl.deleteBuffer(cubeIbo);
        if (instCenterVbo) gl.deleteBuffer(instCenterVbo);
        if (instSizeVbo) gl.deleteBuffer(instSizeVbo);
        if (instColorVbo) gl.deleteBuffer(instColorVbo);
        if (planeProg) gl.deleteProgram(planeProg);
        if (voxelProg) gl.deleteProgram(voxelProg);
      }
      gl = null;
      planeProg = null;
      voxelProg = null;
      quadVao = null;
      quadVbo = null;
      quadIbo = null;
      cubeVao = null;
      cubeVbo = null;
      cubeIbo = null;
      instCenterVbo = null;
      instSizeVbo = null;
      instColorVbo = null;
    }

    function initGl() {
      if (gl) return true;
      canvas = /** @type {HTMLCanvasElement | null} */ (cfg.canvas || $('th3dCanvas'));
      if (!canvas || typeof canvas.getContext !== 'function') {
        supported = false;
        return false;
      }
      let ctx = null;
      try {
        ctx = /** @type {WebGL2RenderingContext | null} */ (
          canvas.getContext('webgl2', { antialias: true, alpha: false, preserveDrawingBuffer: true })
        );
      } catch (_) {
        ctx = null;
      }
      if (!ctx) {
        supported = false;
        if (typeof cfg.onFallbackTo2D === 'function') {
          cfg.onFallbackTo2D('当前环境不支持 WebGL2，已自动回退至 2D 视图。');
        }
        return false;
      }
      planeProg = createProgram(ctx, PLANE_VS, PLANE_FS);
      voxelProg = createProgram(ctx, VOXEL_VS, VOXEL_FS);
      if (!planeProg || !voxelProg) {
        supported = false;
        gl = ctx;
        teardownGl();
        if (typeof cfg.onFallbackTo2D === 'function') {
          cfg.onFallbackTo2D('WebGL2 着色器编译失败，已自动回退至 2D 视图。');
        }
        return false;
      }
      gl = ctx;
      supported = true;

      // Quad VAO for PCB copper layers
      quadVao = gl.createVertexArray();
      gl.bindVertexArray(quadVao);
      quadVbo = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, quadVbo);
      gl.bufferData(gl.ARRAY_BUFFER, QUAD_VERTS, gl.STATIC_DRAW);
      const pPos = gl.getAttribLocation(planeProg, 'aPos');
      const pUv = gl.getAttribLocation(planeProg, 'aUv');
      if (pPos >= 0) {
        gl.enableVertexAttribArray(pPos);
        gl.vertexAttribPointer(pPos, 2, gl.FLOAT, false, 16, 0);
      }
      if (pUv >= 0) {
        gl.enableVertexAttribArray(pUv);
        gl.vertexAttribPointer(pUv, 2, gl.FLOAT, false, 16, 8);
      }
      quadIbo = gl.createBuffer();
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, quadIbo);
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, QUAD_INDICES, gl.STATIC_DRAW);

      // Instanced Cube VAO for 3D solid voxels
      cubeVao = gl.createVertexArray();
      gl.bindVertexArray(cubeVao);
      cubeVbo = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, cubeVbo);
      gl.bufferData(gl.ARRAY_BUFFER, CUBE_VERTS, gl.STATIC_DRAW);
      const vPos = gl.getAttribLocation(voxelProg, 'aPos');
      const vNorm = gl.getAttribLocation(voxelProg, 'aNormal');
      if (vPos >= 0) {
        gl.enableVertexAttribArray(vPos);
        gl.vertexAttribPointer(vPos, 3, gl.FLOAT, false, 24, 0);
      }
      if (vNorm >= 0) {
        gl.enableVertexAttribArray(vNorm);
        gl.vertexAttribPointer(vNorm, 3, gl.FLOAT, false, 24, 12);
      }
      instCenterVbo = gl.createBuffer();
      const vCenter = gl.getAttribLocation(voxelProg, 'aInstCenter');
      if (vCenter >= 0) {
        gl.bindBuffer(gl.ARRAY_BUFFER, instCenterVbo);
        gl.enableVertexAttribArray(vCenter);
        gl.vertexAttribPointer(vCenter, 3, gl.FLOAT, false, 0, 0);
        gl.vertexAttribDivisor(vCenter, 1);
      }
      instSizeVbo = gl.createBuffer();
      const vSize = gl.getAttribLocation(voxelProg, 'aInstSize');
      if (vSize >= 0) {
        gl.bindBuffer(gl.ARRAY_BUFFER, instSizeVbo);
        gl.enableVertexAttribArray(vSize);
        gl.vertexAttribPointer(vSize, 3, gl.FLOAT, false, 0, 0);
        gl.vertexAttribDivisor(vSize, 1);
      }
      instColorVbo = gl.createBuffer();
      const vColor = gl.getAttribLocation(voxelProg, 'aInstColor');
      if (vColor >= 0) {
        gl.bindBuffer(gl.ARRAY_BUFFER, instColorVbo);
        gl.enableVertexAttribArray(vColor);
        gl.vertexAttribPointer(vColor, 3, gl.FLOAT, false, 0, 0);
        gl.vertexAttribDivisor(vColor, 1);
      }
      cubeIbo = gl.createBuffer();
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, cubeIbo);
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, CUBE_INDICES, gl.STATIC_DRAW);
      gl.bindVertexArray(null);
      return true;
    }

    function resolveLayerZ(res, fieldObj, idx, total) {
      if (fieldObj && Number.isFinite(Number(fieldObj.z_mm))) return Number(fieldObj.z_mm);
      const zArr = Array.isArray(res && res.layer_z_mm) ? res.layer_z_mm : null;
      const names = Array.isArray(res && res.layer_names) ? res.layer_names : null;
      if (zArr && names && fieldObj && fieldObj.layer) {
        const matchIdx = names.indexOf(fieldObj.layer);
        if (matchIdx >= 0 && Number.isFinite(Number(zArr[matchIdx]))) return Number(zArr[matchIdx]);
      }
      if (zArr && idx < zArr.length && Number.isFinite(Number(zArr[idx]))) return Number(zArr[idx]);
      return total > 1 ? (idx * 1.6) / (total - 1) : 0;
    }

    function rebuildGeometry() {
      clearLayerTextures();
      voxelItems = [];
      voxelCount = 0;
      if (!result) return;

      const ox = Array.isArray(result.origin_mm) ? Number(result.origin_mm[0]) : 0;
      const oy = Array.isArray(result.origin_mm) ? Number(result.origin_mm[1]) : 0;
      const dx = Number(result.dx_mm) || 1;
      const nx = Number(result.nx) || 0;
      const ny = Number(result.ny) || 0;
      const fields = Array.isArray(result.fields) ? result.fields : [];

      let minX = nx > 0 ? ox : Infinity;
      let maxX = nx > 0 ? ox + nx * dx : -Infinity;
      let minY = ny > 0 ? oy : Infinity;
      let maxY = ny > 0 ? oy + ny * dx : -Infinity;
      let minZ = Infinity;
      let maxZ = -Infinity;

      for (let i = 0; i < fields.length; i += 1) {
        const f = fields[i];
        if (!f || !Array.isArray(f.temp_c) || !(nx > 0) || !(ny > 0)) continue;
        const zMm = resolveLayerZ(result, f, i, fields.length);
        minZ = Math.min(minZ, zMm);
        maxZ = Math.max(maxZ, zMm);
        let tex = null;
        if (gl) {
          const rgba = new Uint8Array(nx * ny * 4);
          for (let iy = 0; iy < ny; iy += 1) {
            const wy = oy + (iy + 0.5) * dx;
            for (let ix = 0; ix < nx; ix += 1) {
              const wx = ox + (ix + 0.5) * dx;
              const idx = iy * nx + ix;
              const off = idx * 4;
              const onBoard = !isPointOnBoard || isPointOnBoard(wx, wy);
              const tv = Number(f.temp_c[idx]);
              if (!onBoard || !Number.isFinite(tv)) {
                rgba[off + 3] = 0;
              } else {
                const rgb = sampleThermalColor(tv, scaleLow, scaleHigh, colorRamp);
                rgba[off] = rgb[0];
                rgba[off + 1] = rgb[1];
                rgba[off + 2] = rgb[2];
                rgba[off + 3] = 235;
              }
            }
          }
          tex = gl.createTexture();
          gl.bindTexture(gl.TEXTURE_2D, tex);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
          gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
          gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, nx, ny, 0, gl.RGBA, gl.UNSIGNED_BYTE, rgba);
        }
        layerMeshes.push({
          tex,
          zMm,
          layer: String(f.layer || ('L' + (i + 1))),
          ox,
          oy,
          w: nx * dx,
          h: ny * dx,
          nx,
          ny,
          dx,
          tempArr: f.temp_c,
        });
      }

      const solids = Array.isArray(result.solid_voxels) ? result.solid_voxels : [];
      const centersList = [];
      const sizesList = [];
      const colorsList = [];
      for (let si = 0; si < solids.length; si += 1) {
        const s = solids[si];
        if (!s || !Array.isArray(s.centers_mm) || !Array.isArray(s.cell_sizes_mm) || !Array.isArray(s.temperatures_c)) {
          continue;
        }
        const n = s.temperatures_c.length;
        const solidId = String(s.solid_id || s.name || ('solid_' + (si + 1)));
        const solidName = String(s.name || solidId);
        const refdes = s.refdes ? String(s.refdes) : null;
        for (let k = 0; k < n; k += 1) {
          const cx = Number(s.centers_mm[k * 3]);
          const cy = Number(s.centers_mm[k * 3 + 1]);
          const cz = Number(s.centers_mm[k * 3 + 2]);
          const sx = Math.max(1e-4, Number(s.cell_sizes_mm[k * 3]));
          const sy = Math.max(1e-4, Number(s.cell_sizes_mm[k * 3 + 1]));
          const sz = Math.max(1e-4, Number(s.cell_sizes_mm[k * 3 + 2]));
          const tv = Number(s.temperatures_c[k]);
          if (!Number.isFinite(cx) || !Number.isFinite(cy) || !Number.isFinite(cz) || !Number.isFinite(tv)) continue;
          minX = Math.min(minX, cx - sx * 0.5);
          maxX = Math.max(maxX, cx + sx * 0.5);
          minY = Math.min(minY, cy - sy * 0.5);
          maxY = Math.max(maxY, cy + sy * 0.5);
          minZ = Math.min(minZ, cz - sz * 0.5);
          maxZ = Math.max(maxZ, cz + sz * 0.5);
          const rgb = sampleThermalColor(tv, scaleLow, scaleHigh, colorRamp);
          centersList.push(cx, cy, cz);
          sizesList.push(sx, sy, sz);
          colorsList.push(rgb[0] / 255, rgb[1] / 255, rgb[2] / 255);
          voxelItems.push({ solidId, name: solidName, refdes, cx, cy, cz, sx, sy, sz, tempC: tv });
        }
      }
      voxelCount = voxelItems.length;
      if (gl && voxelCount > 0 && instCenterVbo && instSizeVbo && instColorVbo) {
        gl.bindBuffer(gl.ARRAY_BUFFER, instCenterVbo);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(centersList), gl.DYNAMIC_DRAW);
        gl.bindBuffer(gl.ARRAY_BUFFER, instSizeVbo);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(sizesList), gl.DYNAMIC_DRAW);
        gl.bindBuffer(gl.ARRAY_BUFFER, instColorVbo);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(colorsList), gl.DYNAMIC_DRAW);
      }
      if (Number.isFinite(minX) && Number.isFinite(maxX)) {
        bounds = {
          minX,
          maxX: Math.max(minX + 1, maxX),
          minY,
          maxY: Math.max(minY + 1, maxY),
          minZ: Number.isFinite(minZ) ? minZ : 0,
          maxZ: Number.isFinite(maxZ) ? Math.max((Number.isFinite(minZ) ? minZ : 0) + 0.5, maxZ) : 2,
        };
      }
    }

    function resetCamera() {
      const cx = (bounds.minX + bounds.maxX) * 0.5;
      const cy = (bounds.minY + bounds.maxY) * 0.5;
      const cz = ((bounds.minZ + bounds.maxZ) * 0.5) * zScale;
      const span = Math.hypot(bounds.maxX - bounds.minX, bounds.maxY - bounds.minY, (bounds.maxZ - bounds.minZ) * zScale);
      cam.target = [cx, cy, cz];
      cam.yaw = -0.68;
      cam.pitch = 0.58;
      cam.dist = clamp(span * 1.18, 12, 1600);
      scheduleRender();
    }

    function getClipMaxWorld() {
      const pad = 0.05;
      const cx = bounds.minX + (bounds.maxX - bounds.minX) * clipFrac.x + (clipFrac.x >= 0.999 ? pad : 0);
      const cy = bounds.minY + (bounds.maxY - bounds.minY) * clipFrac.y + (clipFrac.y >= 0.999 ? pad : 0);
      const cz = (bounds.minZ + (bounds.maxZ - bounds.minZ) * clipFrac.z + (clipFrac.z >= 0.999 ? pad : 0)) * zScale;
      return [cx, cy, cz];
    }

    function computeCameraBasis() {
      const cp = Math.cos(cam.pitch);
      const sp = Math.sin(cam.pitch);
      const cy = Math.cos(cam.yaw);
      const sy = Math.sin(cam.yaw);
      const eye = [
        cam.target[0] + cam.dist * cp * cy,
        cam.target[1] + cam.dist * cp * sy,
        cam.target[2] + cam.dist * sp,
      ];
      const fx = cam.target[0] - eye[0];
      const fy = cam.target[1] - eye[1];
      const fz = cam.target[2] - eye[2];
      const fl = Math.hypot(fx, fy, fz) || 1;
      const forward = [fx / fl, fy / fl, fz / fl];
      const upRef = [0, 0, 1];
      let rx = forward[1] * upRef[2] - forward[2] * upRef[1];
      let ry = forward[2] * upRef[0] - forward[0] * upRef[2];
      let rz = forward[0] * upRef[1] - forward[1] * upRef[0];
      const rl = Math.hypot(rx, ry, rz) || 1;
      const right = [rx / rl, ry / rl, rz / rl];
      const up = [
        right[1] * forward[2] - right[2] * forward[1],
        right[2] * forward[0] - right[0] * forward[2],
        right[0] * forward[1] - right[1] * forward[0],
      ];
      return { eye, forward, right, up };
    }

    function rayBoxIntersect(ro, rd, bmin, bmax) {
      let tmin = -Infinity;
      let tmax = Infinity;
      for (let i = 0; i < 3; i += 1) {
        if (Math.abs(rd[i]) < 1e-9) {
          if (ro[i] < bmin[i] || ro[i] > bmax[i]) return null;
        } else {
          let t1 = (bmin[i] - ro[i]) / rd[i];
          let t2 = (bmax[i] - ro[i]) / rd[i];
          if (t1 > t2) { const tmp = t1; t1 = t2; t2 = tmp; }
          if (t1 > tmin) tmin = t1;
          if (t2 < tmax) tmax = t2;
          if (tmin > tmax) return null;
        }
      }
      return tmax >= 0 ? (tmin >= 0 ? tmin : tmax) : null;
    }

    function pickAtCanvasPos(px, py, width, height) {
      if (!(width > 0) || !(height > 0)) return null;
      const aspect = width / height;
      const fovRad = (42 * Math.PI) / 180;
      const tanHalf = Math.tan(fovRad * 0.5);
      const ndcX = (px / width) * 2 - 1;
      const ndcY = 1 - (py / height) * 2;
      const basis = computeCameraBasis();
      const dx = basis.forward[0] + ndcX * aspect * tanHalf * basis.right[0] + ndcY * tanHalf * basis.up[0];
      const dy = basis.forward[1] + ndcX * aspect * tanHalf * basis.right[1] + ndcY * tanHalf * basis.up[1];
      const dz = basis.forward[2] + ndcX * aspect * tanHalf * basis.right[2] + ndcY * tanHalf * basis.up[2];
      const dl = Math.hypot(dx, dy, dz) || 1;
      const rd = [dx / dl, dy / dl, dz / dl];
      const ro = basis.eye;
      const clipMax = getClipMaxWorld();

      let bestT = Infinity;
      let best = null;

      // 1. Check 3D solid voxels
      for (let i = 0; i < voxelItems.length; i += 1) {
        const v = voxelItems[i];
        const bmin = [v.cx - v.sx * 0.5, v.cy - v.sy * 0.5, (v.cz - v.sz * 0.5) * zScale];
        const bmax = [
          Math.min(v.cx + v.sx * 0.5, clipMax[0]),
          Math.min(v.cy + v.sy * 0.5, clipMax[1]),
          Math.min((v.cz + v.sz * 0.5) * zScale, clipMax[2]),
        ];
        if (bmin[0] > bmax[0] || bmin[1] > bmax[1] || bmin[2] > bmax[2]) continue;
        const t = rayBoxIntersect(ro, rd, bmin, bmax);
        if (t !== null && t < bestT) {
          bestT = t;
          best = {
            kind: 'solid_3d',
            label: v.refdes ? (v.refdes + ' · ' + v.name) : v.name,
            solidId: v.solidId,
            xMm: v.cx,
            yMm: v.cy,
            zMm: v.cz,
            tempC: v.tempC,
          };
        }
      }

      // 2. Check PCB copper layer planes
      if (Math.abs(rd[2]) > 1e-7) {
        for (let i = 0; i < layerMeshes.length; i += 1) {
          const lm = layerMeshes[i];
          const wz = lm.zMm * zScale;
          if (wz > clipMax[2]) continue;
          const t = (wz - ro[2]) / rd[2];
          if (!(t > 0) || t >= bestT) continue;
          const hx = ro[0] + rd[0] * t;
          const hy = ro[1] + rd[1] * t;
          if (hx < lm.ox || hx > lm.ox + lm.w || hy < lm.oy || hy > lm.oy + lm.h) continue;
          if (hx > clipMax[0] || hy > clipMax[1]) continue;
          if (isPointOnBoard && !isPointOnBoard(hx, hy)) continue;
          const tv = typeof PcbCanvasEngine !== 'undefined' && PcbCanvasEngine && typeof PcbCanvasEngine.sampleScalar === 'function'
            ? PcbCanvasEngine.sampleScalar(lm.tempArr, lm.nx, lm.ny, (hx - lm.ox) / lm.dx - 0.5, (hy - lm.oy) / lm.dx - 0.5)
            : NaN;
          if (!Number.isFinite(tv)) continue;
          bestT = t;
          best = {
            kind: 'pcb_layer',
            label: lm.layer,
            xMm: hx,
            yMm: hy,
            zMm: lm.zMm,
            tempC: tv,
          };
        }
      }
      return best;
    }

    function syncReadoutUi() {
      const el = $('th3dReadout');
      if (!el) return;
      const pick = hoverPick || pinnedPick;
      if (!pick) {
        el.textContent = voxelCount > 0
          ? ('3D 视图 · ' + layerMeshes.length + ' 铜层 · ' + voxelCount + ' 体素 · 左键旋转 / 右键平移 / 滚轮缩放 / 点击测温')
          : ('3D 视图 · ' + layerMeshes.length + ' 铜层 · 左键旋转 / 右键平移 / 滚轮缩放 / 点击测温');
        return;
      }
      const pinTag = pinnedPick && pick === pinnedPick ? '[已锁定] ' : '';
      el.textContent = pinTag + pick.label + ' · (' +
        pick.xMm.toFixed(1) + ', ' + pick.yMm.toFixed(1) + ', Z ' + pick.zMm.toFixed(2) + ' mm) · ' +
        pick.tempC.toFixed(1) + ' °C';
    }

    function render() {
      rafId = 0;
      if (disposed || !active || !canvas) return;
      if (!gl && !initGl()) return;
      if (!gl) return;

      const dpr = (typeof window !== 'undefined' && window.devicePixelRatio) ? Math.min(2, window.devicePixelRatio) : 1;
      const cssW = Math.max(120, canvas.clientWidth || 400);
      const cssH = Math.max(100, canvas.clientHeight || 300);
      const pw = Math.round(cssW * dpr);
      const ph = Math.round(cssH * dpr);
      if (canvas.width !== pw || canvas.height !== ph) {
        canvas.width = pw;
        canvas.height = ph;
      }

      gl.viewport(0, 0, pw, ph);
      gl.clearColor(0.11, 0.13, 0.17, 1.0);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      gl.enable(gl.DEPTH_TEST);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);

      const basis = computeCameraBasis();
      const proj = mat4Perspective((42 * Math.PI) / 180, pw / Math.max(1, ph), 0.1, 4000);
      const view = mat4LookAt(basis.eye, cam.target, [0, 0, 1]);
      const mvp = mat4Multiply(proj, view);
      const clipMax = getClipMaxWorld();

      // 1. Draw instanced 3D solid voxels (opaque-ish, write depth first)
      if (voxelCount > 0 && voxelProg && cubeVao) {
        gl.useProgram(voxelProg);
        gl.uniformMatrix4fv(gl.getUniformLocation(voxelProg, 'uMvp'), false, mvp);
        gl.uniform1f(gl.getUniformLocation(voxelProg, 'uZScale'), zScale);
        gl.uniform3f(gl.getUniformLocation(voxelProg, 'uClipMax'), clipMax[0], clipMax[1], clipMax[2]);
        gl.bindVertexArray(cubeVao);
        gl.drawElementsInstanced(gl.TRIANGLES, CUBE_INDICES.length, gl.UNSIGNED_SHORT, 0, voxelCount);
        gl.bindVertexArray(null);
      }

      // 2. Draw PCB copper layer planes
      if (layerMeshes.length > 0 && planeProg && quadVao) {
        gl.useProgram(planeProg);
        gl.uniformMatrix4fv(gl.getUniformLocation(planeProg, 'uMvp'), false, mvp);
        gl.uniform3f(gl.getUniformLocation(planeProg, 'uClipMax'), clipMax[0], clipMax[1], clipMax[2]);
        gl.uniform1f(gl.getUniformLocation(planeProg, 'uAlpha'), layerMeshes.length > 2 ? 0.88 : 0.96);
        gl.uniform1i(gl.getUniformLocation(planeProg, 'uTex'), 0);
        gl.bindVertexArray(quadVao);
        for (let i = 0; i < layerMeshes.length; i += 1) {
          const lm = layerMeshes[i];
          if (!lm.tex) continue;
          gl.activeTexture(gl.TEXTURE0);
          gl.bindTexture(gl.TEXTURE_2D, lm.tex);
          gl.uniform2f(gl.getUniformLocation(planeProg, 'uOrigin'), lm.ox, lm.oy);
          gl.uniform2f(gl.getUniformLocation(planeProg, 'uSize'), lm.w, lm.h);
          gl.uniform1f(gl.getUniformLocation(planeProg, 'uZ'), lm.zMm * zScale);
          gl.drawElements(gl.TRIANGLES, QUAD_INDICES.length, gl.UNSIGNED_SHORT, 0);
        }
        gl.bindVertexArray(null);
      }
      syncReadoutUi();
    }

    function scheduleRender() {
      if (disposed || !active) return;
      if (!rafId && typeof requestAnimationFrame === 'function') {
        rafId = requestAnimationFrame(render);
      }
    }

    function onContextLost(ev) {
      if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
      teardownGl();
      active = false;
      if (typeof cfg.onFallbackTo2D === 'function') {
        cfg.onFallbackTo2D('WebGL2 上下文已丢失，已自动回退至 2D 视图。');
      }
    }

    function onMouseDown(ev) {
      if (!active || !canvas) return;
      dragMode = (ev.button === 2 || ev.shiftKey) ? 'pan' : 'orbit';
      dragX = ev.clientX;
      dragY = ev.clientY;
      movedDuringDrag = false;
    }

    function onMouseMove(ev) {
      if (!active || !canvas) return;
      if (dragMode) {
        const dxPx = ev.clientX - dragX;
        const dyPx = ev.clientY - dragY;
        if (Math.hypot(dxPx, dyPx) > 2) movedDuringDrag = true;
        dragX = ev.clientX;
        dragY = ev.clientY;
        if (dragMode === 'orbit') {
          cam.yaw -= dxPx * 0.008;
          cam.pitch = clamp(cam.pitch + dyPx * 0.008, -1.48, 1.48);
        } else {
          const basis = computeCameraBasis();
          const panScale = cam.dist * 0.0018;
          cam.target[0] += (-dxPx * basis.right[0] + dyPx * basis.up[0]) * panScale;
          cam.target[1] += (-dxPx * basis.right[1] + dyPx * basis.up[1]) * panScale;
          cam.target[2] += (-dxPx * basis.right[2] + dyPx * basis.up[2]) * panScale;
        }
        scheduleRender();
        return;
      }
      const rect = canvas.getBoundingClientRect();
      hoverPick = pickAtCanvasPos(ev.clientX - rect.left, ev.clientY - rect.top, rect.width || canvas.clientWidth, rect.height || canvas.clientHeight);
      syncReadoutUi();
    }

    function onMouseUp(ev) {
      if (!active || !canvas) return;
      const wasDrag = movedDuringDrag;
      dragMode = '';
      if (!wasDrag) {
        const rect = canvas.getBoundingClientRect();
        pinnedPick = pickAtCanvasPos(ev.clientX - rect.left, ev.clientY - rect.top, rect.width || canvas.clientWidth, rect.height || canvas.clientHeight);
        syncReadoutUi();
        if (pinnedPick && typeof cfg.onPick === 'function') cfg.onPick(pinnedPick);
      }
    }

    function onMouseLeave() {
      dragMode = '';
      hoverPick = null;
      syncReadoutUi();
    }

    function onWheel(ev) {
      if (!active) return;
      ev.preventDefault();
      const factor = ev.deltaY > 0 ? 1.12 : 0.89;
      cam.dist = clamp(cam.dist * factor, 8, 2200);
      scheduleRender();
    }

    function onContextMenu(ev) {
      if (active) ev.preventDefault();
    }

    function bindEvents() {
      if (canvas) {
        canvas.addEventListener('webglcontextlost', onContextLost);
        canvas.addEventListener('mousedown', onMouseDown);
        canvas.addEventListener('mousemove', onMouseMove);
        canvas.addEventListener('mouseup', onMouseUp);
        canvas.addEventListener('mouseleave', onMouseLeave);
        canvas.addEventListener('wheel', onWheel, { passive: false });
        canvas.addEventListener('contextmenu', onContextMenu);
      }
      const bindClip = (id, axis) => {
        const el = /** @type {HTMLInputElement | null} */ ($(id));
        if (!el) return;
        el.oninput = () => {
          clipFrac[axis] = clamp(Number(el.value) / 100, 0.05, 1.0);
          scheduleRender();
        };
      };
      bindClip('th3dClipX', 'x');
      bindClip('th3dClipY', 'y');
      bindClip('th3dClipZ', 'z');
      const zEl = /** @type {HTMLInputElement | null} */ ($('th3dZScale'));
      if (zEl) {
        zEl.oninput = () => {
          zScale = clamp(Number(zEl.value) || 4, 1, 20);
          scheduleRender();
        };
      }
      const resetBtn = $('th3dResetCam');
      if (resetBtn) {
        resetBtn.onclick = () => resetCamera();
      }
    }

    bindEvents();

    function setActive(next) {
      active = Boolean(next);
      const wrap = $('th3dWrap');
      if (wrap) wrap.hidden = !active;
      if (active) {
        if (!initGl()) {
          active = false;
          if (wrap) wrap.hidden = true;
          return false;
        }
        rebuildGeometry();
        resetCamera();
        render();
      }
      return active;
    }

    function setClip(axis, frac) {
      if (axis in clipFrac) {
        clipFrac[axis] = clamp(Number(frac), 0.05, 1.0);
        const idMap = { x: 'th3dClipX', y: 'th3dClipY', z: 'th3dClipZ' };
        const el = /** @type {HTMLInputElement | null} */ ($(idMap[axis]));
        if (el) el.value = String(Math.round(clipFrac[axis] * 100));
        scheduleRender();
      }
    }

    function update(next) {
      const s = next || {};
      const prevRes = result;
      if ('result' in s) result = s.result || null;
      if (Number.isFinite(s.scaleLow)) scaleLow = s.scaleLow;
      if (Number.isFinite(s.scaleHigh)) scaleHigh = s.scaleHigh;
      if (typeof s.colorRamp === 'string' && s.colorRamp) colorRamp = s.colorRamp;
      if (typeof s.isPointOnBoard === 'function') isPointOnBoard = s.isPointOnBoard;
      rebuildGeometry();
      if (!prevRes && result) {
        resetCamera();
      }
      if (active) scheduleRender();
    }

    function dispose() {
      disposed = true;
      if (rafId && typeof cancelAnimationFrame === 'function') {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
      if (canvas) {
        canvas.removeEventListener('webglcontextlost', onContextLost);
        canvas.removeEventListener('mousedown', onMouseDown);
        canvas.removeEventListener('mousemove', onMouseMove);
        canvas.removeEventListener('mouseup', onMouseUp);
        canvas.removeEventListener('mouseleave', onMouseLeave);
        canvas.removeEventListener('wheel', onWheel);
        canvas.removeEventListener('contextmenu', onContextMenu);
      }
      teardownGl();
    }

    return {
      isSupported: () => supported,
      isActive: () => active,
      setActive,
      setClip,
      getClip: () => ({ ...clipFrac }),
      setZScale(v) { zScale = clamp(Number(v) || 4, 1, 20); scheduleRender(); },
      getZScale: () => zScale,
      resetCamera,
      pickAtCanvasPos,
      getVoxelCount: () => voxelCount,
      getLayerCount: () => layerMeshes.length,
      update,
      render,
      dispose,
    };
  }
