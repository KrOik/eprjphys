  // STEP Part 21 structural audit. This does not evaluate NURBS or CAD tolerances.
  function createAboutExport3DStep(AboutExport3DIO) {
    const invalid = 'STEP 内容不完整或结构错误，请重新导出装配体。';
    const tooComplex = 'STEP 拓扑超过面板检查容量，请使用机械 CAD 检查。';

    // Split on record terminators outside strings and comments, including split chunks.
    function records(accept) {
      let rest = '', token = '', quoted = false, comment = false;
      function feed(part) {
        const s = rest + part;
        rest = '';
        let start = 0;
        for (let i = 0; i < s.length; i++) {
          const ch = s[i];
          if (comment) {
            if (ch === '*' && i + 1 === s.length) { rest = '*'; return; }
            if (ch === '*' && s[i + 1] === '/') {
              comment = false;
              start = ++i + 1;
            }
          } else if (ch === "'") {
            quoted = !quoted; // doubled quotes toggle twice
          } else if (!quoted && ch === '/') {
            if (i + 1 === s.length) {
              token += s.slice(start, i);
              rest = '/';
              return;
            }
            if (s[i + 1] === '*') {
              token += s.slice(start, i) + ' ';
              comment = true;
              i++;
            }
          } else if (!quoted && ch === ';') {
            accept((token + s.slice(start, i)).trim());
            start = i + 1;
            token = '';
          }
        }
        if (!comment) token += s.slice(start);
        if (token.length > 8 * 1024 * 1024) throw new Error(tooComplex);
      }
      function finish() {
        if (quoted || comment || rest || token.trim()) throw new Error(invalid);
      }
      return { feed, finish };
    }

    // A closed shell must be a connected set of faces. Track OCC-style edge loops
    // and faceted POLY_LOOPs separately, without coalescing faces from distinct solids.
    function checkShell(faceIds, topology) {
      const { faces, bounds, loops, oriented, curves } = topology;
      const owner = new Map();
      const parent = Int32Array.from(faceIds, (_, i) => i);
      let groups = faceIds.length;
      let open = 0, shared = 0, inconsistent = 0, complete = true;
      function find(i) {
        while (parent[i] !== i) {
          parent[i] = parent[parent[i]];
          i = parent[i];
        }
        return i;
      }
      function edge(key, i, direction) {
        const other = owner.get(key);
        if (other === undefined) {
          owner.set(key, (i + 1) * direction);
          open++;
          return;
        }
        if (other === 0) { shared++; return; }
        open--;
        if (Math.sign(other) === direction) inconsistent++;
        owner.set(key, 0);
        const a = find(i), b = find(Math.abs(other) - 1);
        if (a !== b) { parent[a] = b; groups--; }
      }
      for (let i = 0; i < faceIds.length; i++) {
        const face = faces.get(faceIds[i]);
        if (!face?.length) throw new Error('STEP 闭壳中的面引用无效。');
        for (const bound of face) {
          const ref = bounds.get(bound);
          const loop = loops.get(Math.abs(ref));
          if (!ref) throw new Error('STEP 面边界引用无效。');
          if (!loop) { complete = false; continue; }
          if (!loop.ids.length || (loop.polygon && loop.ids.length < 3)) throw new Error('STEP 面环引用不完整。');
          const ids = loop.ids;
          for (let j = 0; j < ids.length; j++) {
            const a = ids[j];
            if (loop.polygon) {
              const b = ids[(j + 1) % ids.length];
              if (a === b) throw new Error('STEP 面环包含零长度边。');
              edge(a < b ? a + '/' + b : b + '/' + a, i, (a < b ? 1 : -1) * Math.sign(ref));
            } else {
              const id = oriented.get(a);
              if (!id || !curves.has(Math.abs(id))) { complete = false; continue; }
              edge(Math.abs(id), i, Math.sign(id) * Math.sign(ref));
            }
          }
        }
      }
      return { complete, groups, open, shared, inconsistent };
    }

    // Count placed solids through the product graph. A resistor used twenty times
    // can have a single B-Rep definition and many assembly occurrences.
    function assemblyCounts(graph, names) {
      const { products, representations, links, uses, bodies } = graph;
      const represented = new Set(), own = new Map(), children = new Map(), instances = new Set();
      for (const [shape, representation] of links) {
        const product = products.get(shape);
        const geometry = representations.get(representation);
        if (product == null || !geometry) continue;
        if (!own.has(product)) own.set(product, new Set());
        for (const id of geometry) {
          if (bodies.has(id)) { own.get(product).add(id); represented.add(id); }
        }
      }
      for (const [parent, child] of uses) {
        if (parent == null || child == null) throw new Error('STEP 装配关系缺少父件或子件。');
        if (!children.has(parent)) children.set(parent, []);
        children.get(parent).push(child);
        instances.add(child);
      }
      const visiting = new Set(), counts = new Map();
      function expand(id) {
        if (counts.has(id)) return counts.get(id);
        if (visiting.has(id)) throw new Error('STEP 装配关系中存在循环。');
        if (visiting.size > 256) throw new Error(tooComplex);
        visiting.add(id);
        let n = own.get(id)?.size || 0;
        for (const child of children.get(id) || []) {
          n += expand(child);
          if (!Number.isSafeInteger(n)) throw new Error(tooComplex);
        }
        visiting.delete(id);
        counts.set(id, n);
        return n;
      }
      let placed = 0;
      for (const id of new Set([...children.keys(), ...own.keys()])) {
        const n = expand(id);
        if (!instances.has(id)) placed += n;
      }
      for (const [, child, label] of uses) {
        if (label && expand(child)) names.add(label);
      }
      const complete = represented.size === bodies.size && placed > 0 && Number.isSafeInteger(placed) &&
        uses.every(([parent, child]) => own.has(parent) && own.has(child));
      return complete ? placed : null;
    }

    async function inspect(entry, drills = [], check = () => {}) {
      let section = 0, schema = false, millimeters = false, unsupportedUnit = false;
      let entities = 0, unresolved = 0, openShells = 0;
      const graph = { products: new Map(), representations: new Map(), links: [], uses: [], bodies: new Set() };
      const idPages = new Map();
      const shells = new Map(), solids = new Set(), names = new Set();
      const topology = { faces: new Map(), bounds: new Map(), loops: new Map(), oriented: new Map(), curves: new Set() };
      const points = new Map(), axes = new Map(), cylinders = [];
      const vertical = new Set(), surfaces = new Map();
      const drillCells = new Map();
      const cell = (x, y) => Math.floor(x * 10) + '/' + Math.floor(y * 10);
      for (const h of drills) {
        for (const dx of [-0.05, 0, 0.05]) {
          for (const dy of [-0.05, 0, 0.05]) {
            const key = cell(h.x + dx, h.y + dy);
            if (!drillCells.has(key)) drillCells.set(key, new Set());
            drillCells.get(key).add(h);
          }
        }
      }
      const warnings = [];
      // Compact flags for defined / referenced IDs. Forward references are legal.
      function mark(id, define) {
        if (!Number.isSafeInteger(id) || id < 0 || id > 0x7fffffff) throw new Error(invalid);
        const key = id >>> 16;
        let page = idPages.get(key);
        if (!page) {
          if (idPages.size > 512) throw new Error(tooComplex);
          idPages.set(key, page = new Uint8Array(65536));
        }
        const slot = id & 65535, prior = page[slot];
        if (define) {
          if (prior === 2) throw new Error('STEP 含重复实体编号。');
          if (prior === 1) unresolved--;
          page[slot] = 2;
        } else if (!prior) {
          unresolved++;
          page[slot] = 1;
        }
      }

      function parse(record) {
        if (section === 0 && /^ISO-10303-21$/i.test(record)) { section++; return; }
        if (section === 1 && /^HEADER$/i.test(record)) { section++; return; }
        if (section === 2) {
          if (/^FILE_SCHEMA\s*\(/i.test(record)) schema = true;
          if (/^ENDSEC$/i.test(record)) section++;
          return;
        }
        if (section === 3 && /^DATA(?:\s*\(.*\))?$/is.test(record)) { section++; return; }
        if (section === 4 && /^ENDSEC$/i.test(record)) { section++; return; }
        if (section === 5 && /^END-ISO-10303-21$/i.test(record)) { section++; return; }
        const label = /^#(\d+)\s*=\s*([A-Z0-9_]*)\s*\(/i.exec(record);
        if (section !== 4 || !label || !record.endsWith(')')) throw new Error(invalid);
        if (++entities > 6000000 || topology.oriented.size > 1000000 || topology.faces.size > 300000) {
          throw new Error(tooComplex);
        }
        const id = Number(label[1]), type = label[2].toUpperCase();
        mark(id, true);
        const expr = record.slice(label[0].length, -1).replace(/'(?:''|[^'])*'/g, "''");
        const refs = [];
        for (const match of expr.matchAll(/#(\d+)/g)) {
          const ref = Number(match[1]);
          mark(ref, false);
          refs.push(ref);
        }
        if (type === 'CLOSED_SHELL') {
          if (!refs.length || new Set(refs).size !== refs.length) throw new Error('STEP 闭壳为空或包含重复面。');
          shells.set(id, refs);
        } else if (type === 'OPEN_SHELL') {
          openShells++;
        } else if (/^(?:MANIFOLD_SOLID_BREP|FACETED_BREP|BREP_WITH_VOIDS)$/.test(type)) {
          if (!refs.length || solids.has(refs[0])) throw new Error('STEP 实体缺少外壳或重复使用同一外壳。');
          solids.add(refs[0]);
          graph.bodies.add(id);
        } else if (type === 'ADVANCED_FACE' || type === 'FACE_SURFACE' || type === 'FACE') {
          topology.faces.set(id, type === 'FACE' ? refs : refs.slice(0, -1));
          if (drills.length && type !== 'FACE') surfaces.set(id, refs[refs.length - 1]);
        } else if (type === 'FACE_BOUND' || type === 'FACE_OUTER_BOUND') {
          topology.bounds.set(id, refs[0] * (/\.F\.\s*$/i.test(expr) ? -1 : 1));
        } else if (type === 'POLY_LOOP' || type === 'EDGE_LOOP') {
          topology.loops.set(id, { polygon: type === 'POLY_LOOP', ids: refs });
        } else if (type === 'ORIENTED_EDGE') {
          topology.oriented.set(id, refs[0] * (/\.F\.\s*$/i.test(expr) ? -1 : 1));
        } else if (type === 'EDGE_CURVE') {
          topology.curves.add(id);
        } else if (type === 'NEXT_ASSEMBLY_USAGE_OCCURRENCE') {
          const label = /'([^']{1,80})'/.exec(record)?.[1].trim().toUpperCase();
          graph.uses.push([refs[0], refs[1], label]);
        } else if (type === 'PRODUCT_DEFINITION_SHAPE') {
          graph.products.set(id, refs[0]);
        } else if (type === 'SHAPE_DEFINITION_REPRESENTATION') {
          graph.links.push(refs);
        } else if (type === 'SHAPE_REPRESENTATION' || type === 'ADVANCED_BREP_SHAPE_REPRESENTATION' ||
          type === 'FACETED_BREP_SHAPE_REPRESENTATION') {
          graph.representations.set(id, refs);
        } else if (type === 'CARTESIAN_POINT') {
          const values = /\(([^()]+)\)/.exec(expr)?.[1].split(',').map(v => v.trim() ? Number(v) : NaN);
          if (!values || values.length < 1 || values.length > 3 || values.some(v => !Number.isFinite(v))) {
            throw new Error('STEP 点坐标无效。');
          }
          if (drills.length && values.length === 3) {
            const candidates = drillCells.get(cell(values[0], values[1]));
            if (candidates) {
              for (const h of candidates) {
                if (Math.hypot(values[0] - h.x, values[1] - h.y) <= 0.05) points.set(id, h);
              }
            }
          }
        } else if (type === 'DIRECTION' && drills.length) {
          const v = /\(([^()]+)\)/.exec(expr)?.[1].split(',').map(Number);
          if (v?.length === 3 && Math.hypot(v[0], v[1]) <= 1e-6 && Math.abs(v[2]) > 0.99) vertical.add(id);
        } else if (type === 'AXIS2_PLACEMENT_3D' && drills.length) {
          axes.set(id, refs);
        } else if (type === 'CYLINDRICAL_SURFACE') {
          const r = Number(expr.slice(expr.lastIndexOf(',') + 1));
          if (!Number.isFinite(r) || r <= 0) throw new Error('STEP 圆柱面半径无效。');
          cylinders.push([refs[0], r, id]);
        } else if ((!type || type === 'SI_UNIT') && /LENGTH_UNIT\s*\(/i.test(expr)) {
          if (/SI_UNIT\s*\(\s*\.MILLI\.\s*,\s*\.METRE\.\s*\)/i.test(expr)) millimeters = true;
          else unsupportedUnit = true;
        }
      }

      const reader = records(parse);
      await AboutExport3DIO.consume(entry, reader.feed, check);
      reader.finish();
      if (section !== 6 || !schema) throw new Error(invalid);
      if (unresolved) throw new Error('STEP 存在 ' + unresolved + ' 个悬空实体引用。');
      if (!solids.size || !shells.size) throw new Error('未找到闭合边界实体。当前仅检查 B-Rep STEP，不支持仅含曲面或网格的文件。');
      const used = new Set();
      let unchecked = 0;
      for (const shell of solids) {
        const faces = shells.get(shell);
        if (!faces) throw new Error('STEP 实体未关联有效的闭合外壳。');
        for (const face of faces) {
          if (used.has(face)) throw new Error('STEP 中多个外壳共用同一个面，无法确认实体独立。');
          used.add(face);
        }
        const report = checkShell(faces, topology);
        if (!report.complete) { unchecked++; continue; }
        if (report.groups > 1) throw new Error('STEP 同一闭壳中有 ' + report.groups + ' 组不连通的面，请重新导出装配体。');
        if (report.open || report.shared || report.inconsistent) {
          throw new Error('STEP 外壳拓扑异常。开放边 ' + report.open + '，多重共边 ' +
            report.shared + '，边方向冲突 ' + report.inconsistent + '。');
        }
      }
      if (unchecked) warnings.push(unchecked + ' 个外壳含未支持的边界类型，未完成连通性检查。');
      if (openShells) warnings.push('另含 ' + openShells + ' 个开放壳，请核对曲面。');
      const occurrences = graph.uses.length;
      const placed = assemblyCounts(graph, names);
      if (!occurrences) warnings.push('未发现装配实例关系，请核对各零件是否独立。');
      else if (placed == null) warnings.push('未完整解析装配结构，无法推断展开后的实体总数。');
      if (!millimeters || unsupportedUnit) warnings.push('无法确认全文件统一使用毫米。');
      const matchedDrills = new Set();
      if (drills.length && millimeters && !unsupportedUnit) {
        const faceSurfaces = new Set(Array.from(used, face => surfaces.get(face)));
        for (const [axis, radius, id] of cylinders) {
          const ids = axes.get(axis);
          if (!ids || !vertical.has(ids[1]) || !faceSurfaces.has(id)) continue;
          const h = points.get(ids[0]);
          if (h && Math.abs(2 * radius - h.d) < 0.05) matchedDrills.add(h);
        }
      }
      return {
        solidCount: solids.size, shellCount: shells.size, faceCount: topology.faces.size, unchecked,
        openShells, unknownUnit: !millimeters || unsupportedUnit,
        occurrenceCount: occurrences, placedSolidCount: placed, cylinderCount: cylinders.length, matchedDrills, names, warnings,
        summary: solids.size + ' 个实体定义 · ' + shells.size + ' 个闭壳 · ' + occurrences + ' 条装配关系' +
          (placed == null ? '' : ' · 展开后 ' + placed + ' 个实体'),
      };
    }

    return { inspect };
  }
  const AboutExport3DStep = createAboutExport3DStep(AboutExport3DIO);
