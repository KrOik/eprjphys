  // The only mesh source is a parsed OBJ. No footprint-based substitutions.
  function createAboutExport3DMesh(AboutExport3DIO, AboutGeometryUtils) {
    const MAX_FACES = 1000000;
    const MAX_VERTICES = 1200000;
    const tooLarge = 'OBJ 网格超过面板内存预算，请在机械 CAD 中分件检查。';
    const wrongIndex = 'OBJ 引用了不存在的顶点，已停止导出。';
    const XML_HTTP_PREFIX = 'ht' + 'tp://';

    // Keep cancellation responsive in hosts where a Worker cannot be started.
    function checkpoints(check) {
      let last = Date.now();
      return async () => {
        check();
        if (Date.now() - last >= 12) {
          await new Promise(resolve => setTimeout(resolve, 0));
          check();
          last = Date.now();
        }
      };
    }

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

    // Index equal coordinates across material seams. Hash the numeric values
    // without building decimal strings for every vertex. A hash collision must
    // never weld two distinct points, even at very small separations.
    function vertexTable(ArrayType) {
      const vertices = triples(ArrayType, MAX_VERTICES);
      const ids = new Map();
      const xyz = new Float64Array(3), words = new Uint32Array(xyz.buffer);
      function intern(x, y, z) {
        if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) throw new Error('OBJ 顶点坐标无效。');
        xyz[0] = x || 0; xyz[1] = y || 0; xyz[2] = z || 0; // canonicalize signed zero
        let key = 0;
        for (let i = 0; i < 6; ++i) key = Math.imul(key ^ words[i], 16777619);
        const index = ids.get(key);
        if (index != null) {
          const v = vertices.data, a = index * 3;
          if (v[a] === x && v[a + 1] === y && v[a + 2] === z) return index;
          const exact = x + ',' + y + ',' + z;
          const other = ids.get(exact);
          if (other != null) return other;
          const id = vertices.append(x, y, z);
          ids.set(exact, id);
          return id;
        }
        const id = vertices.append(x, y, z);
        ids.set(key, id);
        return id;
      }
      return { intern, vertices };
    }

    function normal(v, a, b, c, out = [0, 0, 0]) {
      const ux = v[b] - v[a], uy = v[b + 1] - v[a + 1], uz = v[b + 2] - v[a + 2];
      const vx = v[c] - v[a], vy = v[c + 1] - v[a + 1], vz = v[c + 2] - v[a + 2];
      out[0] = uy * vz - uz * vy;
      out[1] = uz * vx - ux * vz;
      out[2] = ux * vy - uy * vx;
      return out;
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

    const vertexLine = /^v\s+(\S+)\s+(\S+)\s+(\S+)(?:\s+(\S+))?(?:\s+(\S+).*)?$/;
    const number = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i;
    const triangleLine = /^f\s+(\d+)(?:\/\S*)?\s+(\d+)(?:\/\S*)?\s+(\d+)(?:\/\S*)?$/;

    async function parseMesh(files, check = () => {}, { progress = null } = {}) {
      check();
      progress?.('parse');
      const pause = checkpoints(check);
      const { vertices, intern } = vertexTable(Float64Array);
      const faces = triples(Uint32Array, MAX_FACES);
      const names = new Set(), materials = new Set();
      const warnings = [];
      const fileEnds = [];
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
          // Native exports interleave a normal with almost every triangle.
          if (raw.startsWith('vn ') || raw.startsWith('vt ')) return;
          const comment = raw.indexOf('#');
          const s = (comment < 0 ? raw : raw.slice(0, comment)).trim();
          if (!s) return;
          if (/^v\s/.test(s)) {
            if (slots.length >= 3 * MAX_FACES) throw new Error(tooLarge);
            const coords = vertexLine.exec(s);
            if (!coords || !number.test(coords[1]) || !number.test(coords[2]) || !number.test(coords[3])) {
              throw new Error('OBJ 顶点坐标无效。');
            }
            if (coords[4] && !coords[5] && Number(coords[4]) !== 1) {
              throw new Error('OBJ 含带权齐次坐标，请先在 CAD 中转换为笛卡尔坐标。');
            }
            slots.push(intern(Number(coords[1]), Number(coords[2]), Number(coords[3])));
          } else if (/^f\s/.test(s)) {
            // Native OBJ uses positive, already defined triangle indices.
            // Avoid arrays of tokens, indices and mapped ids on this hot path.
            const tri = triangleLine.exec(s);
            if (tri) {
              const a = Number(tri[1]), b = Number(tri[2]), c = Number(tri[3]);
              if (a && b && c && Math.max(a, b, c) <= slots.length) {
                faces.append(slots[a - 1], slots[b - 1], slots[c - 1]);
                return;
              }
            }
            const tokens = s.split(/\s+/).slice(1);
            if (tokens.length < 3 || tokens.length > 8192) throw new Error('OBJ 面的顶点数无效。');
            const indices = tokens.map(token => {
              const slash = token.indexOf('/');
              const label = slash < 0 ? token : token.slice(0, slash);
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
        for (let i = 0; i < pending.length; ++i) {
          if (!(i % 4096)) await pause();
          emit(pending[i]);
        }
        if (oldCount === faces.count) throw new Error('OBJ 中未读取到有效的三角面。');
        fileEnds.push(faces.count);
      }
      check();
      if (!faces.count) throw new Error('OBJ 中未读取到有效的三角面。');
      const missing = [...materials].filter(name => !entries.has(name)).length;
      if (missing) warnings.push('缺少 ' + missing + ' 个引用的材质文件。几何检查不读取外部路径。');
      return { v: vertices.data.subarray(0, vertices.count * 3), f: faces.data.subarray(0, faces.count * 3), names, warnings, fileEnds };
    }

    // An STL can collapse vertices that remain distinct in OBJ and 3MF.
    // Remap at output precision without touching the cached source arrays.
    async function stlPrecision(mesh, pause) {
      const { vertices, intern } = vertexTable(Float32Array);
      const { v, f } = mesh;
      const ids = new Uint32Array(v.length / 3);
      for (let i = 0; i < ids.length; ++i) {
        if (!(i % 8192)) await pause();
        const a = i * 3;
        ids[i] = intern(Math.fround(v[a]), Math.fround(v[a + 1]), Math.fround(v[a + 2]));
      }
      let faces = f;
      if (vertices.count !== ids.length) {
        faces = new Uint32Array(f.length);
        for (let i = 0; i < f.length; ++i) {
          if (!(i % 65536)) await pause();
          faces[i] = ids[f[i]];
        }
      }
      return { ...mesh, v: vertices.data.subarray(0, vertices.count * 3), f: faces };
    }

    async function checkMesh(mesh, drills, pause, skipped, quick) {
      const { f, v } = mesh;
      const names = new Set(mesh.names), warnings = mesh.warnings.slice();
      const n = v.length / 3, count = f.length / 3;
      const edges = quick ? null : new Map();
      const twin = quick ? null : new Int32Array(f.length).fill(-1);
      const used = new Uint8Array(n);
      const cross = [0, 0, 0];
      let open = 0, shared = 0, conflicts = 0, degenerate = 0, pinched = 0;
      const next = e => e % 3 === 2 ? e - 2 : e + 1;
      const minimum = [Infinity, Infinity, Infinity], maximum = [-Infinity, -Infinity, -Infinity];
      for (let i = 0; i < f.length; ++i) {
        if (!(i % 8192)) await pause();
        const a = f[i], b = f[next(i)];
        if (i % 3 === 0) {
          normal(v, 3 * a, 3 * b, 3 * f[i + 2], cross);
          const area = Math.hypot(cross[0], cross[1], cross[2]);
          if (!Number.isFinite(area)) throw new Error('OBJ 三角面面积超出数值范围，请核对坐标和单位。');
          if (area <= 1e-14) {
            degenerate++;
            if (skipped) skipped[i / 3] = 1;
          }
        }
        // Preserve source defects in the audit, but measure only the vertices
        // retained in the output, including when matching mounting holes.
        if (!used[a] && !skipped?.[Math.floor(i / 3)]) {
          used[a] = 1;
          for (let k = 0; k < 3; ++k) {
            minimum[k] = Math.min(minimum[k], v[3 * a + k]);
            maximum[k] = Math.max(maximum[k], v[3 * a + k]);
          }
        }
        if (quick) continue;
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
      edges?.clear();
      // Exactly two faces per edge is not sufficient: two solids may share a
      // single vertex. Half-edge circulation detects multiple fans at that vertex.
      const paired = !quick && !(open || shared || conflicts || degenerate);
      const components = paired ? new Int32Array(count).fill(-1) : null;
      if (paired) {
        const seen = new Uint8Array(f.length), fans = new Uint8Array(n);
        for (let i = 0; i < f.length; i++) {
          if (!(i % 32768)) await pause();
          if (seen[i]) continue;
          if (fans[f[i]] === 1) pinched++;
          fans[f[i]] = Math.min(2, fans[f[i]] + 1);
          for (let j = i; !seen[j]; j = next(twin[j])) seen[j] = 1;
        }
      }

      // On ambiguous edges, arbitrary pairings create thousands of spurious
      // "shells". Never use those to infer volumes or split the assembly.
      let shells = 0, badVolume = 0, processed = 0;
      const pending = [];
      for (let i = 0; paired && i < count; ++i) {
        if (components[i] >= 0) continue;
        const origin = 3 * f[3 * i];
        let sixVolume = 0;
        components[i] = shells;
        pending.push(i);
        while (pending.length) {
          if (!(processed++ % 8192)) await pause();
          const base = pending.pop() * 3;
          const a = f[base] * 3;
          normal(v, a, f[base + 1] * 3, f[base + 2] * 3, cross);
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
      const printableTopology = paired && !pinched && !badVolume;
      if (quick) {
        warnings.push('快速转换未检查网格闭合、边方向和实体体积。');
      } else if (!printableTopology) {
        warnings.push('源网格未通过闭合实体检查。开放边 ' + open + '，多重共边 ' + shared + '，边方向冲突 ' + conflicts +
          '，退化面 ' + degenerate + '，非流形顶点 ' + (paired ? pinched : '未检查') +
          '，非正体积壳 ' + (paired ? badVolume : '未检查') + '。');
      }
      const matchedDrills = new Set();
      const inspectDrills = n * drills.length <= 30000000;
      if (!inspectDrills) warnings.push('钻孔与网格数量较多，已跳过圆环位置匹配。');
      for (const h of inspectDrills ? drills : []) {
        // Report ring evidence only, never infer a through hole from a footprint name.
        let mask = 0, bottom = Infinity, top = -Infinity;
        for (let i = 0; i < v.length; i += 3) {
          if (!(i % 98304)) await pause();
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
        names, warnings, matchedDrills, spans, components, vertexCount: n, triangleCount: count, shellCount: paired ? shells : null,
        quick, topologyChecked: !quick, printableTopology, degenerate,
        open: quick ? null : open, shared: quick ? null : shared, conflicts: quick ? null : conflicts,
        pinched: paired ? pinched : null, badVolume: paired ? badVolume : null,
        referenceOnly: false, removedDegenerate: 0, removedInternalFaces: 0, sourceTopology: null, outputTriangleCount: null,
        summary: count + ' 个三角面' + (paired ? ' · ' + shells + ' 个连通分量' : '') +
          ' · 范围 ' + spans.join(' × ') + '（OBJ 坐标）',
      };
    }

    // Native bare boards may contain many copies of both sides of a layer
    // interface. Cancel only exact, opposite pairs in the original OBJ. A
    // nonzero balance anywhere or any orphaned vertex rejects the whole edit.
    async function boardExterior({ v, f }, pause) {
      const n = v.length / 3;
      const orphan = new Uint8Array(n);
      let min = Infinity, max = -Infinity;
      for (let i = 0; i < f.length; i++) {
        if (!(i % 65536)) await pause();
        const a = f[i];
        if (orphan[a]) continue;
        orphan[a] = 1;
        min = Math.min(min, v[3 * a + 2]);
        max = Math.max(max, v[3 * a + 2]);
      }
      const balance = new Map();
      const kept = new Uint32Array(f.length);
      let out = 0;
      for (let i = 0; i < f.length; i += 3) {
        if (!(i % 24576)) await pause();
        const a = f[i], b = f[i + 1], c = f[i + 2], z = v[3 * a + 2];
        if (z > min && z < max && z === v[3 * b + 2] && z === v[3 * c + 2]) {
          const lo = Math.min(a, b, c), hi = Math.max(a, b, c);
          const pair = lo * n + (a + b + c - lo - hi);
          const key = Number.isSafeInteger(pair * n + hi) ? pair * n + hi : BigInt(pair) * BigInt(n) + BigInt(hi);
          const forward = a === lo ? b < c : b === lo ? c < a : a < b;
          const net = (balance.get(key) || 0) + (forward ? 1 : -1);
          if (net) balance.set(key, net);
          else balance.delete(key);
        } else {
          orphan[a] = orphan[b] = orphan[c] = 0;
          kept[out++] = a; kept[out++] = b; kept[out++] = c;
        }
      }
      if (balance.size || !out || out === f.length || orphan.includes(1)) return null;
      return kept.subarray(0, out);
    }

    async function inspectBoardExterior(source, target, original, drills, pause) {
      if (source.fileEnds.length !== 1 || source.names.size > 1 || source.v.length !== target.v.length) return null;
      const audit = source === target ? original : await checkMesh(source, [], pause, null, false);
      const { open, shared, conflicts, degenerate, pinched, badVolume, shellCount, printableTopology, triangleCount } = audit;
      if (!shared || open || degenerate) return null;
      const f = await boardExterior(source, pause);
      if (!f) return null;
      // No indices change when the STL precision pass preserves vertex count.
      // Require a single closed solid at both source and destination precision.
      if (source !== target) {
        const exact = await checkMesh({ ...source, f }, [], pause, null, false);
        if (!exact.printableTopology || exact.shellCount !== 1) return null;
      }
      const mesh = { ...target, f, fileEnds: [f.length / 3] };
      const report = await checkMesh(mesh, drills, pause, null, false);
      if (!report.printableTopology || report.shellCount !== 1) return null;
      report.sourceTopology = { open, shared, conflicts, degenerate, pinched, badVolume, shellCount, printableTopology, triangleCount };
      report.removedInternalFaces = triangleCount - report.triangleCount;
      report.triangleCount = triangleCount;
      report.warnings.push('已消除 ' + report.removedInternalFaces + ' 个重复内层面，板体闭合检查通过。');
      return { mesh, report };
    }

    // Compact only after auditing the original mesh. Never fabricate closure,
    // move vertices, or silently discard an entire OBJ from an assembly.
    async function removeDegenerate({ f, fileEnds }, skipped, count, pause) {
      const retained = new Uint32Array(f.length - 3 * count);
      let offset = 0, out = 0;
      for (const end of fileEnds) {
        const before = out;
        for (; offset < 3 * end; offset += 3) {
          if (!(offset % 24576)) await pause();
          if (skipped[offset / 3]) continue;
          retained[out++] = f[offset]; retained[out++] = f[offset + 1]; retained[out++] = f[offset + 2];
        }
        if (out === before) throw new Error('存在仅含退化面的 OBJ，无法保留装配几何。请检查源模型及坐标精度。');
      }
      return retained;
    }

    async function binaryStl({ v, f }, referenceOnly, pause) {
      const data = new Uint8Array(84 + f.length / 3 * 50);
      data.set(AboutGeometryUtils.encodeUtf8('EprjPhys - imported OBJ - millimeters' + (referenceOnly ? ' - reference only' : '')));
      const view = new DataView(data.buffer);
      view.setUint32(80, f.length / 3, true);
      const norm = [0, 0, 0];
      let offset = 84;
      function write(n) { view.setFloat32(offset, n, true); offset += 4; }
      for (let i = 0; i < f.length; i += 3) {
        if (!(i % 24576)) await pause();
        normal(v, f[i] * 3, f[i + 1] * 3, f[i + 2] * 3, norm);
        const len = Math.hypot(norm[0], norm[1], norm[2]);
        write(norm[0] / len); write(norm[1] / len); write(norm[2] / len);
        for (let k = 0; k < 3; k++) {
          const b = f[i + k] * 3;
          write(v[b]); write(v[b + 1]); write(v[b + 2]);
        }
        offset += 2;
      }
      return data;
    }

    async function model3mf({ v, f }, { shellCount, components, referenceOnly }, pause, progress) {
      const objectCount = referenceOnly ? 1 : shellCount;
      const overBudget = '3MF 转换超过面板内存预算，请在 CAD 中分件转换。';
      if (objectCount > 10000) throw new Error(overBudget);
      const schema = XML_HTTP_PREFIX + 'schemas.microsoft.com/';
      const opc = XML_HTTP_PREFIX + 'schemas.openxmlformats.org/package/2006/';
      const count = f.length / 3;
      // A reference surface retains the original face order. For multiple
      // verified shells a single packed index replaces per-object JS arrays.
      const starts = new Uint32Array(objectCount + 1);
      const order = objectCount > 1 ? new Uint32Array(count) : null;
      if (order) {
        for (let j = 0; j < count; j++) starts[components[j] + 1]++;
        for (let i = 1; i <= objectCount; i++) starts[i] += starts[i - 1];
        const cursor = starts.slice();
        for (let j = 0; j < count; j++) order[cursor[components[j]]++] = 3 * j;
      } else starts[1] = count;

      const limit = 64 * 1024 * 1024;
      let compressor;
      if (count >= 1024 && typeof globalThis.CompressionStream === 'function' &&
        typeof globalThis.ReadableStream === 'function' && typeof globalThis.WritableStream === 'function') {
        try {
          compressor = new globalThis.CompressionStream('deflate-raw');
        } catch (err) {
          // Some older hosts provide only gzip and zlib-wrapped deflate.
          if (!(err instanceof TypeError)) throw err;
        }
      }
      const packed = { method: compressor ? 8 : 0, crc: 0, size: 0, chunks: [] };
      async function* xmlChunks() {
        const lines = ['<?xml version="1.0" encoding="UTF-8"?>',
          '<model unit="millimeter" xml:lang="zh-CN" xmlns="' + schema + '3dmanufacturing/core/2015/02"><resources>'];
        function flush() {
          const chunk = AboutGeometryUtils.encodeUtf8(lines.join('\n') + '\n');
          lines.length = 0;
          packed.size += chunk.length;
          if (packed.size > (compressor ? 3 * limit : limit)) throw new Error(overBudget);
          packed.crc = AboutGeometryUtils.crc32Bytes(chunk, packed.crc);
          return chunk;
        }
        // 3MF Core §4.1 permits open/non-manifold surfaces. Each object has
        // local vertex indices. An increasing base avoids clearing ids per shell.
        const type = referenceOnly ? 'surface' : 'model';
        const ids = new Uint32Array(v.length / 3);
        let next = 1;
        for (let i = 0; i < objectCount; i++) {
          const first = next;
          lines.push('<object id="' + (i + 1) + '" type="' + type + '"><mesh><vertices>');
          for (let j = starts[i]; j < starts[i + 1]; j++) {
            if (!(j % 16384)) await pause();
            const base = order ? order[j] : 3 * j;
            for (let k = 0; k < 3; k++) {
              const a = f[base + k];
              if (ids[a] >= first) continue;
              ids[a] = next++;
              lines.push('<vertex x="' + v[3 * a] + '" y="' + v[3 * a + 1] + '" z="' + v[3 * a + 2] + '"/>');
            }
            if (lines.length >= 4096) { yield flush(); await pause(); }
          }
          lines.push('</vertices><triangles>');
          for (let j = starts[i]; j < starts[i + 1]; j++) {
            const base = order ? order[j] : 3 * j;
            lines.push('<triangle v1="' + (ids[f[base]] - first) + '" v2="' + (ids[f[base + 1]] - first) +
              '" v3="' + (ids[f[base + 2]] - first) + '"/>');
            if (lines.length >= 4096) { yield flush(); await pause(); }
          }
          lines.push('</triangles></mesh></object>');
        }
        lines.push('</resources><build>');
        for (let i = 1; i <= objectCount; i++) lines.push('<item objectid="' + i + '"/>');
        lines.push('</build></model>');
        yield flush();
      }
      const chunks = xmlChunks();
      if (compressor) {
        progress?.('compress');
        // Pull XML only as the compressor drains. pipeTo propagates errors and
        // cancellation in both directions, including a rejected pause().
        let stored = 0;
        const stream = new globalThis.ReadableStream({
          async pull(controller) {
            const { value, done } = await chunks.next();
            if (done) controller.close();
            else controller.enqueue(value);
          },
          async cancel() { await chunks.return(undefined); },
        });
        await stream.pipeThrough(compressor).pipeTo(new globalThis.WritableStream({
          write(chunk) {
            stored += chunk.length;
            if (stored > limit) throw new Error(overBudget);
            packed.chunks.push(chunk);
          },
        }));
      } else {
        for await (const chunk of chunks) packed.chunks.push(chunk);
      }
      await pause();
      return AboutGeometryUtils.buildZip([
        { name: '[Content_Types].xml', data: '<Types xmlns="' + opc + 'content-types">' +
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>' +
          '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>' },
        { name: '_rels/.rels', data: '<Relationships xmlns="' + opc + 'relationships">' +
          '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="' + schema + '3dmanufacturing/2013/01/3dmodel"/></Relationships>' },
        { name: '3D/3dmodel.model', packed },
      ]);
    }

    async function inspectParsed(source, format, drills = [], check = () => {}, options = {}) {
      const { allowReference = false, progress = null } = options;
      const pause = checkpoints(check);
      check();
      let mesh = source;
      if (format === 'stl') {
        progress?.('precision');
        mesh = await stlPrecision(source, pause);
      }
      const converting = format === 'stl' || format === '3mf';
      const quick = converting && allowReference === true && options.quick === true;
      progress?.(quick ? 'measure' : 'audit');
      const skipped = converting && allowReference === true ? new Uint8Array(mesh.f.length / 3) : null;
      let report = await checkMesh(mesh, drills, pause, skipped, quick);
      let converted = null;
      if (converting) {
        if (options.nativeBoardOnly === true && !quick && report.shared && !report.open && !report.degenerate) {
          const exterior = await inspectBoardExterior(source, mesh, report, drills, pause);
          if (exterior) ({ mesh, report } = exterior);
        }
        if (!report.printableTopology) {
          if (allowReference !== true) throw new Error(report.warnings.join(' ') + ' 已阻止转换。');
          report.referenceOnly = true;
          if (report.degenerate) {
            mesh = { ...mesh, f: await removeDegenerate(mesh, skipped, report.degenerate, pause) };
            report.removedDegenerate = report.degenerate;
            report.warnings.push('已跳过 ' + report.degenerate + ' 个退化面，部分细节可能缺失。');
          }
          report.warnings.push('仅供外形参考，未修复网格，不可直接打印或签核。');
        }
        report.outputTriangleCount = mesh.f.length / 3;
        report.summary = '输出 ' + report.outputTriangleCount + ' 个三角面 · 范围 ' + report.spans.join(' × ') + ' mm';
        progress?.(format);
        check();
        converted = format === 'stl' ? await binaryStl(mesh, report.referenceOnly, pause) :
          await model3mf(mesh, report, pause, progress);
      }
      check();
      const { components, ...quality } = report;
      return { quality, converted };
    }

    async function inspect(entries, format, drills = [], check = () => {}, options = {}) {
      return inspectParsed(await parseMesh(entries, check, options), format, drills, check, options);
    }

    return { inspect, parseMesh, inspectParsed };
  }
  const AboutExport3DMesh = createAboutExport3DMesh(AboutExport3DIO, AboutGeometryUtils);
