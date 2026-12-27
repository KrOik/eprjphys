  // The only mesh source is a parsed OBJ. No footprint-based substitutions.
  const AboutExport3DMesh = (() => {
    const MAX_FACES = 1000000;
    const MAX_VERTICES = 1200000;
    const tooLarge = 'OBJ 网格超过面板内存预算，请在机械 CAD 中分件检查。';
    const wrongIndex = 'OBJ 引用了不存在的顶点，已停止导出。';
    const XML_HTTP_PREFIX = 'ht' + 'tp://';

    function triples(ArrayType, limit) {
      let data = new ArrayType(3072);
      let count = 0;
      function append(x, y, z) {
        if (count >= limit) throw new Error(tooLarge);
        if (count * 3 === data.length) {
          const grown = new ArrayType(Math.min(data.length * 2, limit * 3));
          grown.set(data);
          data = grown;
        }
        data[count * 3] = x;
        data[count * 3 + 1] = y;
        data[count * 3 + 2] = z;
        return count++;
      }
      return { append, get data() { return data; }, get count() { return count; } };
    }

    function normal(v, a, b, c) {
      const ux = v[b] - v[a], uy = v[b + 1] - v[a + 1], uz = v[b + 2] - v[a + 2];
      const vx = v[c] - v[a], vy = v[c + 1] - v[a + 1], vz = v[c + 2] - v[a + 2];
      return [uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx];
    }

    // Triangles and planar convex faces have an unambiguous fan triangulation.
    // Do not silently close a hole or bridge a concave face during conversion.
    function triangulate(ids, vertices, faces) {
      if (ids.length > 3) {
        const [nx, ny, nz] = normal(vertices, ids[0] * 3, ids[1] * 3, ids[2] * 3);
        const len = Math.hypot(nx, ny, nz);
        const a = 3 * ids[0];
        for (let k = 1; k < ids.length; ++k) {
          const b = ids[k] * 3;
          const [x, y, z] = normal(vertices, b, 3 * ids[(k + 1) % ids.length], 3 * ids[(k + 2) % ids.length]);
          const h = nx * (vertices[b] - vertices[a]) + ny * (vertices[b + 1] - vertices[a + 1]) +
            nz * (vertices[b + 2] - vertices[a + 2]);
          if (Math.abs(h) > len * 1e-6 || nx * x + ny * y + nz * z <= 0) {
            throw new Error('OBJ 含非凸、退化或非平面多边形，请先在 CAD 中三角化。');
          }
        }
      }
      for (let k = 2; k < ids.length; k++) faces.append(ids[0], ids[k - 1], ids[k]);
    }

    async function parse(files, forStl, check) {
      const vertices = triples(Float64Array, MAX_VERTICES);
      const faces = triples(Uint32Array, MAX_FACES);
      const interned = new Map();
      const names = new Set(), materials = new Set();
      const warnings = [];
      const entries = new Set(files.map(item => item.name.toLowerCase()));
      for (const item of files) {
        if (!/\.obj$/i.test(item.name)) {
          await AboutExport3DIO.consume(item, null, check);
          continue;
        }
        const slots = [], pending = [];
        let pendingTriangles = 0;
        const oldCount = faces.count;
        let rest = '';
        function emit(indices) {
          const ids = indices.map(idx => {
            if (idx < 0 || idx >= slots.length) throw new Error(wrongIndex);
            return slots[idx];
          });
          triangulate(ids, vertices.data, faces);
        }
        function line(raw) {
          const s = raw.split('#', 1)[0].trim();
          if (!s) return;
          if (/^v\s/.test(s)) {
            if (slots.length >= 3 * MAX_FACES) throw new Error(tooLarge);
            const coords = s.split(/\s+/, 6).slice(1);
            if (coords.length === 4 && Number(coords[3]) !== 1) {
              throw new Error('OBJ 含带权齐次坐标，请先在 CAD 中转换为笛卡尔坐标。');
            }
            const xyz = coords.slice(0, 3).map(n => {
              if (!/^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(n)) return NaN;
              return forStl ? Math.fround(Number(n)) : Number(n);
            });
            if (xyz.length !== 3 || !xyz.every(Number.isFinite)) throw new Error('OBJ 顶点坐标无效。');
            // STL is float32. Audit at output precision, including coincident vertices
            // created by rounding, and weld duplicate OBJ indexes across material seams.
            const key = xyz.join(',');
            let index = interned.get(key);
            if (index == null) {
              index = vertices.append(xyz[0], xyz[1], xyz[2]);
              interned.set(key, index);
            }
            slots.push(index);
          } else if (/^f\s/.test(s)) {
            const tokens = s.split(/\s+/).slice(1);
            if (tokens.length < 3 || tokens.length > 8192) throw new Error('OBJ 面的顶点数无效。');
            const indices = tokens.map(token => {
              const label = token.split('/', 1)[0];
              const n = Number(label);
              if (!/^[+-]?\d+$/.test(label) || !Number.isSafeInteger(n) || !n) throw new Error(wrongIndex);
              return n > 0 ? n - 1 : slots.length + n;
            });
            if (indices.some(n => n >= slots.length)) {
              pendingTriangles += indices.length - 2;
              if (pending.length >= 100000 || pendingTriangles + faces.count > MAX_FACES) throw new Error(tooLarge);
              pending.push(indices);
            } else emit(indices);
          } else if (/^[og]\s/.test(s)) {
            if (names.size < 100000) names.add(s.slice(2).trim().toUpperCase());
          } else if (/^mtllib\s/.test(s)) {
            const name = s.slice(6).trim().replace(/\\/g, '/').replace(/^\.\//, '');
            const folder = item.name.slice(0, item.name.lastIndexOf('/') + 1);
            if (materials.size > 8192) throw new Error(tooLarge);
            materials.add((folder + name).toLowerCase());
          } else if (/^(?:curv2?|surf|l|p|call|csh)\s/.test(s)) {
            throw new Error('OBJ 含未支持的曲面、线段、点或外部指令，无法可靠转换为整板网格。');
          }
        }
        await AboutExport3DIO.consume(item, chunk => {
          const s = rest + chunk;
          let start = 0;
          for (let end = s.indexOf('\n'); end >= 0; end = s.indexOf('\n', start)) {
            line(s.slice(start, end));
            start = end + 1;
          }
          rest = s.slice(start);
          if (rest.length > 1024 * 1024) throw new Error('OBJ 单行过长，请先检查文件格式。');
        }, check);
        if (rest) line(rest);
        for (const indices of pending) emit(indices);
        if (oldCount === faces.count) throw new Error('OBJ 中未读取到有效的三角面。');
      }
      interned.clear();
      const missing = [...materials].filter(name => !entries.has(name)).length;
      if (missing) warnings.push('缺少 ' + missing + ' 个引用的材质文件。几何检查不读取外部路径。');
      return { v: vertices.data.subarray(0, vertices.count * 3), f: faces.data.subarray(0, faces.count * 3), names, warnings };
    }

    function checkMesh(mesh, drills) {
      const { f, v, names, warnings } = mesh;
      const n = v.length / 3, count = f.length / 3;
      const edges = new Map();
      const twin = new Int32Array(f.length).fill(-1);
      const seen = new Uint8Array(f.length);
      const fans = new Uint8Array(n), used = new Uint8Array(n);
      const components = new Int32Array(count).fill(-1);
      let open = 0, shared = 0, conflicts = 0, degenerate = 0, pinched = 0;
      const next = e => e % 3 === 2 ? e - 2 : e + 1;
      const minimum = [Infinity, Infinity, Infinity], maximum = [-Infinity, -Infinity, -Infinity];
      for (let i = 0; i < f.length; ++i) {
        const a = f[i], b = f[next(i)];
        used[a] = 1;
        for (let k = 0; k < 3; ++k) {
          minimum[k] = Math.min(minimum[k], v[3 * a + k]);
          maximum[k] = Math.max(maximum[k], v[3 * a + k]);
        }
        if (i % 3 === 0) {
          const area = Math.hypot(...normal(v, 3 * a, 3 * b, 3 * f[i + 2]));
          if (!Number.isFinite(area) || area <= 1e-14) degenerate++;
        }
        const key = a < b ? a * n + b : b * n + a;
        const j = edges.get(key);
        if (j == null) {
          edges.set(key, i);
          open++;
        } else if (j < 0) {
          if (j === -1) shared++;
          edges.set(key, -2);
        } else {
          open--;
          if (f[j] === a) conflicts++;
          twin[i] = j; twin[j] = i;
          edges.set(key, -1);
        }
      }
      edges.clear();
      // Exactly two faces per edge is not sufficient: two solids may share a
      // single vertex. Half-edge circulation detects multiple fans at that vertex.
      if (!open && !shared && !conflicts && !degenerate) {
        for (let i = 0; i < f.length; i++) {
          if (seen[i]) continue;
          if (fans[f[i]] === 1) pinched++;
          fans[f[i]] = Math.min(2, fans[f[i]] + 1);
          for (let j = i; !seen[j]; j = next(twin[j])) seen[j] = 1;
        }
      }

      let shells = 0, badVolume = 0;
      const pending = [];
      for (let i = 0; i < count; ++i) {
        if (components[i] >= 0) continue;
        const origin = 3 * f[3 * i];
        let sixVolume = 0;
        components[i] = shells;
        pending.push(i);
        while (pending.length) {
          const base = pending.pop() * 3;
          const a = f[base] * 3;
          const cross = normal(v, a, f[base + 1] * 3, f[base + 2] * 3);
          for (let k = 0; k < 3; ++k) {
            sixVolume += (v[a + k] - v[origin + k]) * cross[k];
            const j = Math.floor(twin[base + k] / 3);
            if (j >= 0 && components[j] < 0) {
              components[j] = shells;
              pending.push(j);
            }
          }
        }
        if (!Number.isFinite(sixVolume) || sixVolume <= 1e-12) badVolume++;
        shells++;
      }
      const printableTopology = !(open || shared || conflicts || degenerate || pinched || badVolume);
      if (!printableTopology) {
        warnings.push('网格未通过转换检查。开放边 ' + open + '，多重共边 ' + shared + '，边方向冲突 ' + conflicts +
          '，退化面 ' + degenerate + '，非流形顶点 ' + (open || shared || conflicts || degenerate ? '未检查' : pinched) +
          '，非正体积壳 ' + (open || shared || conflicts || degenerate ? '未检查' : badVolume) + '。');
      }
      const matchedDrills = new Set();
      const inspectDrills = n * drills.length <= 30000000;
      if (!inspectDrills) warnings.push('钻孔与网格数量较多，已跳过圆环位置匹配。');
      for (const h of inspectDrills ? drills : []) {
        // Report ring evidence only, never infer a through hole from a footprint name.
        let mask = 0, bottom = Infinity, top = -Infinity;
        for (let i = 0; i < v.length; i += 3) {
          if (!used[i / 3]) continue;
          const x = v[i] - h.x, y = v[i + 1] - h.y;
          if (Math.abs(x) > h.d / 2 + 0.05 || Math.abs(Math.hypot(x, y) - h.d / 2) > 0.05) continue;
          mask |= 1 << (Math.floor(4 * Math.atan2(y, x) / Math.PI) + 4 & 7);
          bottom = Math.min(bottom, v[i + 2]);
          top = Math.max(top, v[i + 2]);
        }
        if (mask === 255 && top - bottom > 0.05) matchedDrills.add(h);
      }
      const spans = maximum.map((m, i) => +(m - minimum[i]).toFixed(4));
      return {
        names, warnings, matchedDrills, spans, components, vertexCount: n, triangleCount: count, shellCount: shells,
        printableTopology, open, shared, conflicts, degenerate, pinched, badVolume,
        summary: count + ' 个三角面 · ' + shells + ' 个连通分量 · 范围 ' + spans.join(' × ') + '（OBJ 坐标）',
      };
    }

    function binaryStl({ v, f }) {
      const data = new Uint8Array(84 + f.length / 3 * 50);
      data.set(AboutGeometryUtils.encodeUtf8('EprjPhys - imported OBJ - millimeters'));
      const view = new DataView(data.buffer);
      view.setUint32(80, f.length / 3, true);
      let offset = 84;
      function write(n) { view.setFloat32(offset, n, true); offset += 4; }
      for (let i = 0; i < f.length; i += 3) {
        const norm = normal(v, f[i] * 3, f[i + 1] * 3, f[i + 2] * 3);
        const len = Math.hypot(...norm);
        for (const value of norm) write(value / len);
        for (let k = 0; k < 3; k++) {
          const b = f[i + k] * 3;
          write(v[b]); write(v[b + 1]); write(v[b + 2]);
        }
        offset += 2;
      }
      return data;
    }

    function model3mf({ v, f }, { shellCount, components }) {
      if (f.length > 900000 || shellCount > 10000) throw new Error('3MF 转换超过面板内存预算，请在 CAD 中分件转换。');
      const schema = XML_HTTP_PREFIX + 'schemas.microsoft.com/';
      const opc = XML_HTTP_PREFIX + 'schemas.openxmlformats.org/package/2006/';
      const lines = ['<?xml version="1.0" encoding="UTF-8"?>',
        '<model unit="millimeter" xml:lang="zh-CN" xmlns="' + schema + '3dmanufacturing/core/2015/02"><resources>'];
      const groups = Array.from({ length: shellCount }, () => []);
      for (let i = 0; i < components.length; ++i) groups[components[i]].push(i * 3);
      // An independent object and a private vertex index space for every closed shell.
      for (let i = 0; i < groups.length; i++) {
        const ids = new Map();
        lines.push('<object id="' + (i + 1) + '" type="model"><mesh><vertices>');
        for (const base of groups[i]) {
          for (let k = 0; k < 3; k++) {
            const a = f[base + k];
            if (ids.has(a)) continue;
            ids.set(a, ids.size);
            lines.push('<vertex x="' + v[3 * a] + '" y="' + v[3 * a + 1] + '" z="' + v[3 * a + 2] + '"/>');
          }
        }
        lines.push('</vertices><triangles>');
        for (const base of groups[i]) {
          lines.push('<triangle v1="' + ids.get(f[base]) + '" v2="' + ids.get(f[base + 1]) + '" v3="' + ids.get(f[base + 2]) + '"/>');
        }
        lines.push('</triangles></mesh></object>');
      }
      lines.push('</resources><build>');
      for (let i = 1; i <= shellCount; i++) lines.push('<item objectid="' + i + '"/>');
      lines.push('</build></model>');
      return AboutGeometryUtils.buildStoreZip([
        { name: '[Content_Types].xml', data: '<Types xmlns="' + opc + 'content-types">' +
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>' +
          '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>' },
        { name: '_rels/.rels', data: '<Relationships xmlns="' + opc + 'relationships">' +
          '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="' + schema + '3dmanufacturing/2013/01/3dmodel"/></Relationships>' },
        { name: '3D/3dmodel.model', data: lines.join('\n') },
      ]);
    }

    async function inspect(entries, format, drills = [], check = () => {}) {
      const mesh = await parse(entries, format === 'stl', check);
      check();
      const report = checkMesh(mesh, drills);
      let converted = null;
      if (format === 'stl' || format === '3mf') {
        if (!report.printableTopology) throw new Error(report.warnings.join(' ') + ' 已阻止转换。');
        converted = format === 'stl' ? binaryStl(mesh) : model3mf(mesh, report);
      }
      const { components, ...quality } = report;
      return { quality, converted };
    }

    return { inspect };
  })();
