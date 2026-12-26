  // ===== About Workbench: 3D Mesh Builders, Caching & Format Encoders (STL/OBJ/3MF/STEP) =====
  const AboutExport3DMesh = (() => {
    const STEP_HASH = String.fromCharCode(35);
    const XML_HTTP_PREFIX = 'ht' + 'tp://';
    const MAX_MESH_CACHE_ENTRIES = 8;
    const meshCache = new Map();

    function sanitize3dStem(name) {
      return AboutGeometryUtils.sanitizeFileStem(name, { asciiOnly: true, fallback: 'PCB_3D_Model' });
    }

    function mixFnv(h, v) {
      return Math.imul((h ^ v) >>> 0, 0x01000193) >>> 0;
    }

    function mixAlt(h, v) {
      const x = ((h << 5) - h + v) | 0;
      return (x ^ (x >>> 13)) >>> 0;
    }

    function hashStringPair(pair, str) {
      const s = String(str == null ? '' : str);
      let h1 = mixFnv(pair[0], s.length);
      let h2 = mixAlt(pair[1], s.length);
      for (let i = 0; i < s.length; i += 1) {
        const ch = s.charCodeAt(i);
        h1 = mixFnv(h1, ch);
        h2 = mixAlt(h2, ch);
      }
      pair[0] = h1;
      pair[1] = h2;
    }

    function hashNumPair(pair, num) {
      const n = Number(num);
      const q = Number.isFinite(n) ? Math.round(n * 10000) : 0x7fffffff;
      pair[0] = mixFnv(pair[0], q);
      pair[1] = mixAlt(pair[1], q);
    }

    function hashRingPair(pair, ring) {
      if (!Array.isArray(ring)) {
        hashNumPair(pair, -1);
        return;
      }
      hashNumPair(pair, ring.length);
      for (let i = 0; i < ring.length; i += 1) {
        const p = ring[i];
        if (Array.isArray(p) && p.length >= 2) {
          hashNumPair(pair, p[0]);
          hashNumPair(pair, p[1]);
        }
      }
    }

    function computeMeshSignature(board, autoBindEnabled, includeComponents, boardThicknessMm) {
      const pair = [0x811c9dc5, 0x9e3779b1];
      const loaded = Boolean(board && board.loaded);
      hashNumPair(pair, loaded ? 1 : 0);
      hashNumPair(pair, autoBindEnabled ? 1 : 0);
      hashNumPair(pair, includeComponents ? 1 : 0);
      hashNumPair(pair, boardThicknessMm);
      if (!loaded) {
        return 'empty|' + (autoBindEnabled ? 1 : 0) + '|' + (includeComponents ? 1 : 0) + '|' + boardThicknessMm.toFixed(4);
      }
      hashStringPair(pair, board.boardName);
      hashStringPair(pair, board.fileStem);
      hashNumPair(pair, board.widthMm);
      hashNumPair(pair, board.heightMm);
      hashRingPair(pair, board.exterior);

      const cuts = Array.isArray(board.cutouts) ? board.cutouts : [];
      hashNumPair(pair, cuts.length);
      for (let i = 0; i < cuts.length; i += 1) {
        hashRingPair(pair, cuts[i]);
      }

      const comps = Array.isArray(board.components) ? board.components : [];
      hashNumPair(pair, comps.length);
      for (let i = 0; i < comps.length; i += 1) {
        const c = comps[i];
        if (!c) continue;
        hashStringPair(pair, c.refdes);
        hashStringPair(pair, c.footprint);
        hashStringPair(pair, c.category);
        hashStringPair(pair, c.layer);
        hashStringPair(pair, c.fallbackMesh);
        hashStringPair(pair, c.nativeModelTitle);
        hashStringPair(pair, c.nativeModelUuid);
        hashStringPair(pair, c.matchedPackage);
        hashStringPair(pair, c.matchedUuid);
        hashNumPair(pair, c.originallyBound ? 1 : 0);
        hashNumPair(pair, c.straddlesBothSides ? 1 : 0);
        hashNumPair(pair, c.padCount);
        hashNumPair(pair, c.x);
        hashNumPair(pair, c.y);
        hashNumPair(pair, c.w);
        hashNumPair(pair, c.h);
        hashNumPair(pair, c.heightMm);
        hashNumPair(pair, c.angle);
      }

      return [
        board.fileStem || 'PCB',
        autoBindEnabled ? 1 : 0,
        includeComponents ? 1 : 0,
        boardThicknessMm.toFixed(4),
        Array.isArray(board.exterior) ? board.exterior.length : 0,
        cuts.length,
        comps.length,
        pair[0].toString(16),
        pair[1].toString(16),
      ].join('|');
    }

    function clearMeshCache() {
      meshCache.clear();
    }

    function pushTri(tris, group, v0, v1, v2) {
      if (
        !Number.isFinite(v0[0]) || !Number.isFinite(v0[1]) || !Number.isFinite(v0[2]) ||
        !Number.isFinite(v1[0]) || !Number.isFinite(v1[1]) || !Number.isFinite(v1[2]) ||
        !Number.isFinite(v2[0]) || !Number.isFinite(v2[1]) || !Number.isFinite(v2[2])
      ) {
        return;
      }
      const ux = v1[0] - v0[0];
      const uy = v1[1] - v0[1];
      const uz = v1[2] - v0[2];
      const vx = v2[0] - v0[0];
      const vy = v2[1] - v0[1];
      const vz = v2[2] - v0[2];
      const nx = uy * vz - uz * vy;
      const ny = uz * vx - ux * vz;
      const nz = ux * vy - uy * vx;
      const len = Math.hypot(nx, ny, nz);
      if (!(len > 1e-9)) return;
      tris.push({
        group: group,
        n: [nx / len, ny / len, nz / len],
        v0: v0,
        v1: v1,
        v2: v2,
      });
    }

    function extrudePolygonPrism(tris, group, rawRing2D, z0, z1, rawHoles2D) {
      const zLo = Math.min(z0, z1);
      const zHi = Math.max(z0, z1);
      if (zHi - zLo < 1e-5) return;
      const outerPts = AboutGeometryUtils.cleanPolygon2D(rawRing2D);
      if (outerPts.length < 3) return;

      const merged = AboutGeometryUtils.mergeHolesIntoPolygon2D(outerPts, rawHoles2D);
      const pts = merged.mergedRing;
      const capTris = AboutGeometryUtils.triangulatePolygon2D(pts);
      for (let i = 0; i < capTris.length; i += 1) {
        const t = capTris[i];
        const a = pts[t[0]];
        const b = pts[t[1]];
        const c = pts[t[2]];
        pushTri(tris, group, [a[0], a[1], zHi], [b[0], b[1], zHi], [c[0], c[1], zHi]);
        pushTri(tris, group, [a[0], a[1], zLo], [c[0], c[1], zLo], [b[0], b[1], zLo]);
      }
      for (let i = 0; i < outerPts.length; i += 1) {
        const p0 = outerPts[i];
        const p1 = outerPts[(i + 1) % outerPts.length];
        const b0 = [p0[0], p0[1], zLo];
        const b1 = [p1[0], p1[1], zLo];
        const t1 = [p1[0], p1[1], zHi];
        const t0 = [p0[0], p0[1], zHi];
        pushTri(tris, group, b0, b1, t1);
        pushTri(tris, group, b0, t1, t0);
      }
      for (let h = 0; h < merged.validHolesCW.length; h += 1) {
        const hole = merged.validHolesCW[h];
        for (let i = 0; i < hole.length; i += 1) {
          const p0 = hole[i];
          const p1 = hole[(i + 1) % hole.length];
          const b0 = [p0[0], p0[1], zLo];
          const b1 = [p1[0], p1[1], zLo];
          const t1 = [p1[0], p1[1], zHi];
          const t0 = [p0[0], p0[1], zHi];
          pushTri(tris, group, b0, b1, t1);
          pushTri(tris, group, b0, t1, t0);
        }
      }
    }

    function addOrientedBox(tris, group, cx, cy, zStart, zEnd, w, h, angleDeg) {
      const hw = Math.max(0.15, w * 0.5);
      const hh = Math.max(0.15, h * 0.5);
      const rad = (Number(angleDeg) || 0) * (Math.PI / 180);
      const cos = Math.cos(rad);
      const sin = Math.sin(rad);
      const local = [
        [-hw, -hh],
        [hw, -hh],
        [hw, hh],
        [-hw, hh],
      ];
      const ring = local.map(function (pt) {
        return [
          cx + pt[0] * cos - pt[1] * sin,
          cy + pt[0] * sin + pt[1] * cos,
        ];
      });
      extrudePolygonPrism(tris, group, ring, zStart, zEnd);
    }

    function addCylinderZ(tris, group, cx, cy, zStart, zEnd, radius, segments) {
      const r = Math.max(0.15, radius);
      const segs = segments || 12;
      const ring = [];
      for (let i = 0; i < segs; i += 1) {
        const theta = (2 * Math.PI * i) / segs;
        ring.push([cx + r * Math.cos(theta), cy + r * Math.sin(theta)]);
      }
      extrudePolygonPrism(tris, group, ring, zStart, zEnd);
    }

    function addComponent3dPackage(tris, row, boardThicknessMm, autoBindEnabled) {
      const c = row.comp;
      if (row.status === 'unbound' && !autoBindEnabled) {
        return;
      }
      const isBottom = c.layer === 'Bottom';
      const zBase = isBottom ? 0.0 : boardThicknessMm;
      const dir = isBottom ? -1 : 1;
      const zAt = function (offsetMm) {
        return zBase + dir * offsetMm;
      };
      const group = sanitize3dStem(c.refdes + '_' + c.footprint);

      if (row.status === 'fallback') {
        if (c.fallbackMesh === 'cylinder') {
          addCylinderZ(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm), Math.max(0.25, Math.min(c.w, c.h) * 0.5), 12);
        } else {
          addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm), c.w, c.h, c.angle);
        }
        return;
      }

      if (c.category === 'usb' || c.category === 'connector') {
        if (/IPEX|U\.FL|BWIPX/i.test(c.footprint)) {
          addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm * 0.45), c.w * 0.78, c.h * 0.78, c.angle);
          addCylinderZ(tris, group, c.x, c.y, zAt(c.heightMm * 0.45), zAt(c.heightMm), Math.min(c.w, c.h) * 0.28, 12);
        } else {
          addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm), c.w, c.h, c.angle);
          addOrientedBox(tris, group, c.x, c.y, zAt(c.heightMm * 0.30), zAt(c.heightMm * 0.70), c.w * 1.03, c.h * 0.74, c.angle);
        }
      } else if (c.category === 'display') {
        const frameH = c.heightMm * 0.58;
        addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(frameH), c.w, c.h, c.angle);
        addOrientedBox(tris, group, c.x, c.y, zAt(frameH), zAt(c.heightMm), c.w * 0.88, c.h * 0.82, c.angle);
      } else if (c.category === 'encoder' || c.category === 'pot') {
        const baseH = Math.min(6.5, c.heightMm * 0.45);
        addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(baseH), c.w, c.h, c.angle);
        const shaftR = Math.max(1.2, Math.min(3.2, Math.min(c.w, c.h) * 0.24));
        addCylinderZ(tris, group, c.x, c.y, zAt(baseH), zAt(c.heightMm), shaftR, 12);
      } else if (c.category === 'buzzer' || c.category === 'cap_cyl') {
        const cylR = Math.max(0.8, Math.min(c.w, c.h) * 0.45);
        if (/SMD/i.test(c.footprint)) {
          const plateH = Math.min(0.8, c.heightMm * 0.16);
          addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(plateH), cylR * 2.05, cylR * 2.05, c.angle);
          addCylinderZ(tris, group, c.x, c.y, zAt(plateH), zAt(c.heightMm), cylR, 14);
        } else {
          addCylinderZ(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm), cylR, 14);
        }
      } else if (c.category === 'header') {
        const baseH = Math.min(2.5, c.heightMm * 0.48);
        addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(baseH), c.w, c.h, c.angle);
        if (c.straddlesBothSides) {
          addOrientedBox(tris, group, c.x, c.y, 0.0, -Math.min(1.8, baseH * 0.75), c.w, c.h, c.angle);
        }
        const majorSpan = Math.max(c.w, c.h);
        const minorSpan = Math.min(c.w, c.h);
        const pitch = majorSpan > 8.0 ? 2.54 : 1.27;
        const cols = Math.max(1, Math.min(12, Math.round((majorSpan - 0.8) / pitch)));
        const rowsN = minorSpan >= pitch * 1.55 ? 2 : 1;
        const alongX = c.w >= c.h;
        const rad = (Number(c.angle) || 0) * (Math.PI / 180);
        const cos = Math.cos(rad);
        const sin = Math.sin(rad);
        const pinW = Math.min(0.64, pitch * 0.36);
        for (let r = 0; r < rowsN; r += 1) {
          const offMinor = rowsN === 1 ? 0 : (r - 0.5) * Math.min(pitch, minorSpan * 0.48);
          for (let k = 0; k < cols; k += 1) {
            const offMajor = cols === 1 ? 0 : (k - (cols - 1) * 0.5) * ((majorSpan * 0.74) / Math.max(1, cols - 1));
            const lx = alongX ? offMajor : offMinor;
            const ly = alongX ? offMinor : offMajor;
            const px = c.x + lx * cos - ly * sin;
            const py = c.y + lx * sin + ly * cos;
            addOrientedBox(tris, group, px, py, zAt(baseH), zAt(c.heightMm), pinW, pinW, c.angle);
          }
        }
      } else if (c.category === 'button' || c.category === 'switch') {
        const bodyH = c.heightMm * 0.62;
        addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(bodyH), c.w, c.h, c.angle);
        if (c.category === 'button') {
          const capR = Math.max(0.45, Math.min(c.w, c.h) * 0.26);
          addCylinderZ(tris, group, c.x, c.y, zAt(bodyH), zAt(c.heightMm), capR, 12);
        } else {
          addOrientedBox(tris, group, c.x, c.y, zAt(bodyH), zAt(c.heightMm), c.w * 0.35, c.h * 0.45, c.angle);
        }
      } else if (c.category === 'led') {
        if (/LED[-_]?TH|BD[35]\.0/i.test(c.footprint)) {
          const domeR = Math.max(1.4, Math.min(2.6, Math.min(c.w, c.h) * 0.38));
          addCylinderZ(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm * 0.22), domeR * 1.12, 12);
          addCylinderZ(tris, group, c.x, c.y, zAt(c.heightMm * 0.22), zAt(c.heightMm), domeR, 12);
        } else if (c.padCount >= 3 || /5050|3528|2020|1615|4P|RGB|WS2812|SK6812/i.test(c.footprint)) {
          const pkgH = c.heightMm * 0.72;
          addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(pkgH), c.w, c.h, c.angle);
          addCylinderZ(tris, group, c.x, c.y, zAt(pkgH), zAt(c.heightMm), Math.min(c.w, c.h) * 0.32, 12);
        } else {
          const subH = c.heightMm * 0.45;
          addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(subH), c.w, c.h, c.angle);
          addOrientedBox(tris, group, c.x, c.y, zAt(subH), zAt(c.heightMm), c.w * 0.62, c.h * 0.72, c.angle);
        }
      } else if (c.category === 'ic') {
        addOrientedBox(tris, group, c.x, c.y, zAt(0.1), zAt(c.heightMm), c.w * 0.82, c.h * 0.82, c.angle);
        addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm * 0.36), c.w, c.h * 0.72, c.angle);
        if (Math.abs(c.w - c.h) <= Math.max(c.w, c.h) * 0.25) {
          addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm * 0.36), c.w * 0.72, c.h, c.angle);
        }
      } else {
        addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm), c.w, c.h, c.angle);
      }
    }

    function buildMeshGeometry(boardData, opts) {
      const o = opts || {};
      if (o._geom) return o._geom;
      const board = boardData || {
        loaded: false,
        boardName: '未加载板卡',
        fileStem: 'PCB_3D_Model',
        widthMm: 0,
        heightMm: 0,
        thicknessMm: AboutExport3DCatalog.PCB_THICKNESS_MM,
        bboxMm: [0, 0, 0, 0],
        exterior: [],
        cutouts: [],
        components: [],
      };
      const useAuto = o.autoBind != null ? Boolean(o.autoBind) : true;
      const includeComponents = o.includeComponents !== false;
      const boardThicknessMm = Number(o.boardThicknessMm || board.thicknessMm || AboutExport3DCatalog.PCB_THICKNESS_MM) || AboutExport3DCatalog.PCB_THICKNESS_MM;

      const sig = computeMeshSignature(board, useAuto, includeComponents, boardThicknessMm);
      const cached = meshCache.get(sig);
      if (cached) {
        // Refresh LRU recency
        meshCache.delete(sig);
        meshCache.set(sig, cached);
        return cached;
      }

      const plan = AboutExport3DCatalog.computeBindingPlan(board, useAuto);
      const triangles = [];

      if (board.loaded && Array.isArray(board.exterior) && board.exterior.length >= 3) {
        extrudePolygonPrism(triangles, 'PCB_Substrate_1p6mm', board.exterior, 0.0, boardThicknessMm, board.cutouts);
        if (includeComponents) {
          for (let i = 0; i < plan.rows.length; i += 1) {
            addComponent3dPackage(triangles, plan.rows[i], boardThicknessMm, useAuto);
          }
        }
      }

      let minX = Infinity;
      let minY = Infinity;
      let minZ = Infinity;
      let maxX = -Infinity;
      let maxY = -Infinity;
      let maxZ = -Infinity;
      for (let i = 0; i < triangles.length; i += 1) {
        const t = triangles[i];
        const verts = [t.v0, t.v1, t.v2];
        for (let k = 0; k < 3; k += 1) {
          const v = verts[k];
          if (v[0] < minX) minX = v[0];
          if (v[1] < minY) minY = v[1];
          if (v[2] < minZ) minZ = v[2];
          if (v[0] > maxX) maxX = v[0];
          if (v[1] > maxY) maxY = v[1];
          if (v[2] > maxZ) maxZ = v[2];
        }
      }

      const geom = {
        board: board,
        thicknessMm: boardThicknessMm,
        includeComponents: includeComponents,
        plan: plan,
        triangles: triangles,
        triangleCount: triangles.length,
        vertexCount: triangles.length * 3,
        bbox3dMm: triangles.length ? [minX, minY, minZ, maxX, maxY, maxZ] : [0, 0, 0, board.widthMm, board.heightMm, boardThicknessMm],
      };

      if (meshCache.size >= MAX_MESH_CACHE_ENTRIES) {
        const oldestKey = meshCache.keys().next().value;
        if (oldestKey !== undefined) meshCache.delete(oldestKey);
      }
      meshCache.set(sig, geom);
      return geom;
    }

    // ===== File Format Encoders: Binary STL, ASCII STL, OBJ, 3MF (OPC ZIP + XML), STEP AP214 =====

    function generateBinaryStl(boardData, opts) {
      const geom = buildMeshGeometry(boardData, opts);
      const tris = geom.triangles;
      const totalBytes = 84 + tris.length * 50;
      const buf = new ArrayBuffer(totalBytes);
      const bytes = new Uint8Array(buf);
      const view = new DataView(buf);

      const headerText = (
        'EprjPhys Binary STL | Board: ' +
        geom.board.fileStem +
        ' | Unit: mm | Thickness: ' +
        geom.thicknessMm.toFixed(2) +
        'mm'
      ).slice(0, 80);
      for (let i = 0; i < 80; i += 1) {
        bytes[i] = i < headerText.length ? (headerText.charCodeAt(i) & 0x7f) : 0x20;
      }

      view.setUint32(80, tris.length, true);
      let offset = 84;
      for (let i = 0; i < tris.length; i += 1) {
        const t = tris[i];
        view.setFloat32(offset, t.n[0], true);
        view.setFloat32(offset + 4, t.n[1], true);
        view.setFloat32(offset + 8, t.n[2], true);
        view.setFloat32(offset + 12, t.v0[0], true);
        view.setFloat32(offset + 16, t.v0[1], true);
        view.setFloat32(offset + 20, t.v0[2], true);
        view.setFloat32(offset + 24, t.v1[0], true);
        view.setFloat32(offset + 28, t.v1[1], true);
        view.setFloat32(offset + 32, t.v1[2], true);
        view.setFloat32(offset + 36, t.v2[0], true);
        view.setFloat32(offset + 40, t.v2[1], true);
        view.setFloat32(offset + 44, t.v2[2], true);
        view.setUint16(offset + 48, 0, true);
        offset += 50;
      }
      return bytes;
    }

    function generateAsciiStl(boardData, opts) {
      const geom = buildMeshGeometry(boardData, opts);
      const name = geom.board.fileStem;
      const lines = ['solid ' + name];
      const tris = geom.triangles;
      for (let i = 0; i < tris.length; i += 1) {
        const t = tris[i];
        lines.push(
          '  facet normal ' +
          t.n[0].toFixed(6) + ' ' + t.n[1].toFixed(6) + ' ' + t.n[2].toFixed(6)
        );
        lines.push('    outer loop');
        lines.push('      vertex ' + t.v0[0].toFixed(4) + ' ' + t.v0[1].toFixed(4) + ' ' + t.v0[2].toFixed(4));
        lines.push('      vertex ' + t.v1[0].toFixed(4) + ' ' + t.v1[1].toFixed(4) + ' ' + t.v1[2].toFixed(4));
        lines.push('      vertex ' + t.v2[0].toFixed(4) + ' ' + t.v2[1].toFixed(4) + ' ' + t.v2[2].toFixed(4));
        lines.push('    endloop');
        lines.push('  endfacet');
      }
      lines.push('endsolid ' + name);
      return lines.join('\n') + '\n';
    }

    function generateObj(boardData, opts) {
      const geom = buildMeshGeometry(boardData, opts);
      const lines = [
        STEP_HASH + ' EprjPhys 3D PCB Assembly Wavefront OBJ',
        STEP_HASH + ' Board: ' + geom.board.boardName + ' (units: mm)',
        'o ' + geom.board.fileStem,
      ];
      let currentGroup = '';
      let vIdx = 1;
      let nIdx = 1;
      const tris = geom.triangles;
      for (let i = 0; i < tris.length; i += 1) {
        const t = tris[i];
        if (t.group !== currentGroup) {
          currentGroup = t.group;
          lines.push('g ' + currentGroup);
        }
        lines.push('v ' + t.v0[0].toFixed(4) + ' ' + t.v0[1].toFixed(4) + ' ' + t.v0[2].toFixed(4));
        lines.push('v ' + t.v1[0].toFixed(4) + ' ' + t.v1[1].toFixed(4) + ' ' + t.v1[2].toFixed(4));
        lines.push('v ' + t.v2[0].toFixed(4) + ' ' + t.v2[1].toFixed(4) + ' ' + t.v2[2].toFixed(4));
        lines.push('vn ' + t.n[0].toFixed(6) + ' ' + t.n[1].toFixed(6) + ' ' + t.n[2].toFixed(6));
        lines.push(
          'f ' +
          vIdx + '//' + nIdx + ' ' +
          (vIdx + 1) + '//' + nIdx + ' ' +
          (vIdx + 2) + '//' + nIdx
        );
        vIdx += 3;
        nIdx += 1;
      }
      return lines.join('\n') + '\n';
    }

    function generate3mfXml(boardData, opts) {
      const geom = buildMeshGeometry(boardData, opts);
      const vertMap = new Map();
      const vertices = [];
      const triIndices = [];

      function internVertex(v) {
        const kx = v[0].toFixed(4);
        const ky = v[1].toFixed(4);
        const kz = v[2].toFixed(4);
        const key = kx + ',' + ky + ',' + kz;
        let idx = vertMap.get(key);
        if (idx === undefined) {
          idx = vertices.length;
          vertMap.set(key, idx);
          vertices.push([kx, ky, kz]);
        }
        return idx;
      }

      for (let i = 0; i < geom.triangles.length; i += 1) {
        const t = geom.triangles[i];
        const i0 = internVertex(t.v0);
        const i1 = internVertex(t.v1);
        const i2 = internVertex(t.v2);
        if (i0 !== i1 && i1 !== i2 && i2 !== i0) {
          triIndices.push([i0, i1, i2]);
        }
      }

      const coreNs = XML_HTTP_PREFIX + 'schemas.microsoft.com/3dmanufacturing/core/2015/02';
      const xml = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<model unit="millimeter" xml:lang="zh-CN" xmlns="' + coreNs + '">',
        '  <metadata name="Title">' + AboutGeometryUtils.escapeHtmlText(geom.board.boardName) + '</metadata>',
        '  <metadata name="Application">EprjPhys</metadata>',
        '  <resources>',
        '    <object id="1" name="' + AboutGeometryUtils.escapeHtmlText(geom.board.fileStem) + '" type="model">',
        '      <mesh>',
        '        <vertices>',
      ];
      for (let i = 0; i < vertices.length; i += 1) {
        const v = vertices[i];
        xml.push('          <vertex x="' + v[0] + '" y="' + v[1] + '" z="' + v[2] + '" />');
      }
      xml.push('        </vertices>');
      xml.push('        <triangles>');
      for (let i = 0; i < triIndices.length; i += 1) {
        const tr = triIndices[i];
        xml.push('          <triangle v1="' + tr[0] + '" v2="' + tr[1] + '" v3="' + tr[2] + '" />');
      }
      xml.push('        </triangles>');
      xml.push('      </mesh>');
      xml.push('    </object>');
      xml.push('  </resources>');
      xml.push('  <build>');
      xml.push('    <item objectid="1" />');
      xml.push('  </build>');
      xml.push('</model>');
      return xml.join('\n') + '\n';
    }

    function generate3mf(boardData, opts) {
      const modelXml = generate3mfXml(boardData, opts);
      const ctNs = XML_HTTP_PREFIX + 'schemas.openxmlformats.org/package/2006/content-types';
      const relNs = XML_HTTP_PREFIX + 'schemas.openxmlformats.org/package/2006/relationships';
      const relType = XML_HTTP_PREFIX + 'schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel';
      const contentTypesXml = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<Types xmlns="' + ctNs + '">',
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml" />',
        '  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml" />',
        '</Types>',
      ].join('\n');
      const relsXml = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<Relationships xmlns="' + relNs + '">',
        '  <Relationship Target="/3D/3dmodel.model" Id="rel0" Type="' + relType + '" />',
        '</Relationships>',
      ].join('\n');

      return AboutGeometryUtils.buildStoreZip([
        { name: '[Content_Types].xml', data: contentTypesXml },
        { name: '_rels/.rels', data: relsXml },
        { name: '3D/3dmodel.model', data: modelXml },
      ]);
    }

    function generateStep(boardData, opts) {
      const geom = buildMeshGeometry(boardData, opts);
      const stem = geom.board.fileStem.replace(/'/g, '');
      const ref = function (n) {
        return STEP_HASH + String(n);
      };
      const lines = [
        'ISO-10303-21;',
        'HEADER;',
        "FILE_DESCRIPTION(('EprjPhys PCB Envelope B-Rep Model'),'2;1');",
        "FILE_NAME('" + stem + ".stp','2026-12-25T00:00:00',('EprjPhys'),('EprjPhys'),'EprjPhys','EprjPhys','');",
        "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));",
        'ENDSEC;',
        'DATA;',
        ref(1) + " = APPLICATION_CONTEXT('core data for automotive mechanical design processes');",
        ref(2) + " = APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000," + ref(1) + ');',
        ref(3) + " = PRODUCT_CONTEXT(''," + ref(1) + ",'mechanical');",
        ref(4) + " = PRODUCT('" + stem + "','" + stem + "','',(" + ref(3) + '));',
        ref(5) + " = PRODUCT_DEFINITION_FORMATION('',''," + ref(4) + ');',
        ref(6) + " = PRODUCT_DEFINITION_CONTEXT('part definition'," + ref(1) + ",'design');",
        ref(7) + " = PRODUCT_DEFINITION('design',''," + ref(5) + ',' + ref(6) + ');',
        ref(8) + " = PRODUCT_DEFINITION_SHAPE('',''," + ref(7) + ');',
        ref(9) + ' = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );',
        ref(10) + ' = ( NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.) );',
        ref(11) + ' = ( NAMED_UNIT(*) SOLID_ANGLE_UNIT() SI_UNIT($,.STERADIAN.) );',
        ref(12) + ' = UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-04),' + ref(9) + ",'distance_accuracy_value','confusion accuracy');",
        ref(13) + ' = ( GEOMETRIC_REPRESENTATION_CONTEXT(3) GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((' + ref(12) + ')) GLOBAL_UNIT_ASSIGNED_CONTEXT((' + ref(9) + ',' + ref(10) + ',' + ref(11) + ")) REPRESENTATION_CONTEXT('Context3D','3D') );",
      ];

      let nextId = 20;
      const alloc = function () {
        const id = nextId;
        nextId += 1;
        return id;
      };

      const ptMap = new Map();
      function internStepPoint(v) {
        const key = v[0].toFixed(4) + ',' + v[1].toFixed(4) + ',' + v[2].toFixed(4);
        let pid = ptMap.get(key);
        if (pid === undefined) {
          pid = alloc();
          ptMap.set(key, pid);
          lines.push(ref(pid) + " = CARTESIAN_POINT('',(" + key + '));');
        }
        return pid;
      }

      const faceIds = [];
      for (let i = 0; i < geom.triangles.length; i += 1) {
        const t = geom.triangles[i];
        const p0 = internStepPoint(t.v0);
        const p1 = internStepPoint(t.v1);
        const p2 = internStepPoint(t.v2);
        if (p0 === p1 || p1 === p2 || p2 === p0) continue;
        const loopId = alloc();
        const boundId = alloc();
        const dirNId = alloc();
        const axisId = alloc();
        const planeId = alloc();
        const faceId = alloc();
        lines.push(ref(loopId) + " = POLY_LOOP('',(" + ref(p0) + ',' + ref(p1) + ',' + ref(p2) + '));');
        lines.push(ref(boundId) + " = FACE_OUTER_BOUND(''," + ref(loopId) + ',.T.);');
        lines.push(ref(dirNId) + " = DIRECTION('',(" + t.n[0].toFixed(6) + ',' + t.n[1].toFixed(6) + ',' + t.n[2].toFixed(6) + '));');
        lines.push(ref(axisId) + " = AXIS2_PLACEMENT_3D(''," + ref(p0) + ',' + ref(dirNId) + ',$);');
        lines.push(ref(planeId) + " = PLANE(''," + ref(axisId) + ');');
        lines.push(ref(faceId) + " = FACE_SURFACE('',(" + ref(boundId) + '),' + ref(planeId) + ',.T.);');
        faceIds.push(ref(faceId));
      }

      const shellId = alloc();
      const brepId = alloc();
      const shapeRepId = alloc();
      const sdrId = alloc();
      lines.push(ref(shellId) + " = CLOSED_SHELL('',(" + faceIds.join(',') + '));');
      lines.push(ref(brepId) + " = FACETED_BREP('" + stem + "'," + ref(shellId) + ');');
      lines.push(ref(shapeRepId) + " = SHAPE_REPRESENTATION('" + stem + "',(" + ref(brepId) + '),' + ref(13) + ');');
      lines.push(ref(sdrId) + ' = SHAPE_DEFINITION_REPRESENTATION(' + ref(8) + ',' + ref(shapeRepId) + ');');
      lines.push('ENDSEC;');
      lines.push('END-ISO-10303-21;');
      return lines.join('\n') + '\n';
    }

    function generateFilePayload(format, boardData, opts) {
      const fmtId = AboutExport3DCatalog.normalizeFormat(format);
      const fmt = AboutExport3DCatalog.FORMAT_MAP[fmtId];
      const o = Object.assign({}, opts || {});
      const geom = buildMeshGeometry(boardData, o);
      const encOpts = Object.assign({}, o, { _geom: geom });
      let data = null;
      if (fmtId === 'stl') {
        data = o.ascii === true ? generateAsciiStl(boardData, encOpts) : generateBinaryStl(boardData, encOpts);
      } else if (fmtId === 'obj') {
        data = generateObj(boardData, encOpts);
      } else if (fmtId === '3mf') {
        data = generate3mf(boardData, encOpts);
      } else if (fmtId === 'stp' || fmtId === 'step') {
        data = generateStep(boardData, encOpts);
      }
      const byteLength = data instanceof Uint8Array
        ? data.byteLength
        : AboutGeometryUtils.encodeUtf8(String(data || '')).byteLength;

      return {
        format: fmtId,
        ext: fmt.ext,
        mime: fmt.mime,
        filename: geom.board.fileStem + fmt.ext,
        data: data,
        byteLength: byteLength,
        triangleCount: geom.triangleCount,
        plan: geom.plan,
      };
    }

    return {
      pushTri: pushTri,
      extrudePolygonPrism: extrudePolygonPrism,
      addOrientedBox: addOrientedBox,
      addCylinderZ: addCylinderZ,
      addComponent3dPackage: addComponent3dPackage,
      buildMeshGeometry: buildMeshGeometry,
      generateBinaryStl: generateBinaryStl,
      generateAsciiStl: generateAsciiStl,
      generateObj: generateObj,
      generate3mfXml: generate3mfXml,
      generate3mf: generate3mf,
      generateStep: generateStep,
      generateFilePayload: generateFilePayload,
      clearMeshCache: clearMeshCache,
    };
  })();
