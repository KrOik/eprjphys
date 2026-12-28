  // ===== About Workbench: Shared 2D/3D Geometry, Escaping, ZIP & Download Utilities =====
  function createAboutGeometryUtils() {
    let CRC32_TABLE = null;
    let UTF8_ENCODER = null;

    function clampNum(v, lo, hi) {
      const n = Number(v);
      if (!Number.isFinite(n)) return lo;
      return Math.max(lo, Math.min(hi, n));
    }

    function roundN(v, digits) {
      const p = Math.pow(10, digits);
      return Math.round((Number(v) || 0) * p) / p;
    }

    function sanitizeAsciiText(str) {
      return String(str == null ? '' : str).replace(/[^\x20-\x7E]/g, '').trim();
    }

    function sanitizeFileStem(name, opts) {
      const o = (opts && typeof opts === 'object') ? opts : {};
      const asciiOnly = Boolean(o.asciiOnly);
      const fallback = o.fallback || (asciiOnly ? 'PCB_3D_Model' : 'PCB_Board');
      const raw = String(name || '')
        .trim()
        .replace(/\.(epcb2|epcb|epro2|epro|eprj3|kicad_pcb|json|pcbdoc)$/i, '');
      if (asciiOnly) {
        const ascii = raw
          .replace(/[^A-Za-z0-9._-]+/g, '_')
          .replace(/^_+|_+$/g, '');
        return ascii || fallback;
      }
      const cleaned = raw
        .replace(/[<>:"/\\|?*\x00-\x1F]+/g, '_')
        .replace(/\s+/g, '_');
      return cleaned || fallback;
    }

    function escapeHtmlText(str) {
      return String(str == null ? '' : str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }

    function escHtml(str) {
      if (typeof escapeHtml === 'function') return escapeHtml(String(str == null ? '' : str));
      return escapeHtmlText(str);
    }

    function escXml(str) {
      return String(str == null ? '' : str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&apos;');
    }

    function polygonSignedArea(pts) {
      if (!Array.isArray(pts) || pts.length < 3) return 0;
      let sum = 0;
      for (let i = 0; i < pts.length; i += 1) {
        const a = pts[i];
        const b = pts[(i + 1) % pts.length];
        sum += a[0] * b[1] - b[0] * a[1];
      }
      return sum * 0.5;
    }

    function dedupePolygon(pts, eps) {
      const tol = eps || 1e-4;
      if (!Array.isArray(pts)) return [];
      const out = [];
      for (let i = 0; i < pts.length; i += 1) {
        const p = pts[i];
        if (!Array.isArray(p) || p.length < 2) continue;
        const x = Number(p[0]);
        const y = Number(p[1]);
        if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
        if (out.length > 0) {
          const prev = out[out.length - 1];
          if (Math.hypot(x - prev[0], y - prev[1]) <= tol) continue;
        }
        out.push([x, y]);
      }
      while (
        out.length > 2 &&
        Math.hypot(out[0][0] - out[out.length - 1][0], out[0][1] - out[out.length - 1][1]) <= tol
      ) {
        out.pop();
      }
      return out;
    }

    function ensureCCW(pts) {
      let clean = dedupePolygon(pts, 1e-4);
      if (clean.length < 3) return clean;
      if (polygonSignedArea(clean) < 0) {
        clean = clean.slice().reverse();
      }
      return clean;
    }

    function cleanPolygon2D(rawPts) {
      const pts = dedupePolygon(rawPts, 1e-4);
      const simplified = [];
      const n = pts.length;
      for (let i = 0; i < n; i += 1) {
        const prev = pts[(i + n - 1) % n];
        const curr = pts[i];
        const next = pts[(i + 1) % n];
        const cross = (curr[0] - prev[0]) * (next[1] - curr[1]) - (curr[1] - prev[1]) * (next[0] - curr[0]);
        if (Math.abs(cross) > 1e-6) {
          simplified.push(curr);
        }
      }
      const out = simplified.length >= 3 ? simplified : pts;
      if (out.length >= 3 && polygonSignedArea(out) < 0) {
        out.reverse();
      }
      return out;
    }

    function pointInTriangle2D(px, py, ax, ay, bx, by, cx, cy) {
      const pad = 1e-4;
      const minX = ax < bx ? (ax < cx ? ax : cx) : (bx < cx ? bx : cx);
      if (px < minX - pad) return false;
      const maxX = ax > bx ? (ax > cx ? ax : cx) : (bx > cx ? bx : cx);
      if (px > maxX + pad) return false;
      const minY = ay < by ? (ay < cy ? ay : cy) : (by < cy ? by : cy);
      if (py < minY - pad) return false;
      const maxY = ay > by ? (ay > cy ? ay : cy) : (by > cy ? by : cy);
      if (py > maxY + pad) return false;

      const c1 = (bx - ax) * (py - ay) - (by - ay) * (px - ax);
      if (c1 < -1e-7) return false;
      const c2 = (cx - bx) * (py - by) - (cy - by) * (px - bx);
      if (c2 < -1e-7) return false;
      const c3 = (ax - cx) * (py - cy) - (ay - cy) * (px - cx);
      return c3 >= -1e-7;
    }

    function triangulatePolygon2D(ptsCCW) {
      const n = ptsCCW.length;
      if (n < 3) return [];
      if (n === 3) return [[0, 1, 2]];
      const idx = new Array(n);
      for (let i = 0; i < n; i += 1) idx[i] = i;
      const tris = [];
      let guard = n * n * 3 + 16;
      const pad = 1e-4;
      while (idx.length > 3 && guard > 0) {
        guard -= 1;
        let earFound = false;
        const m = idx.length;
        for (let i = 0; i < m; i += 1) {
          const iPrev = idx[(i + m - 1) % m];
          const iCurr = idx[i];
          const iNext = idx[(i + 1) % m];
          const a = ptsCCW[iPrev];
          const b = ptsCCW[iCurr];
          const c = ptsCCW[iNext];
          const ax = a[0];
          const ay = a[1];
          const bx = b[0];
          const by = b[1];
          const cx = c[0];
          const cy = c[1];
          const cross = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
          if (cross <= 1e-7) continue;

          const triMinX = (ax < bx ? (ax < cx ? ax : cx) : (bx < cx ? bx : cx)) - pad;
          const triMaxX = (ax > bx ? (ax > cx ? ax : cx) : (bx > cx ? bx : cx)) + pad;
          const triMinY = (ay < by ? (ay < cy ? ay : cy) : (by < cy ? by : cy)) - pad;
          const triMaxY = (ay > by ? (ay > cy ? ay : cy) : (by > cy ? by : cy)) + pad;

          let hasInside = false;
          for (let j = 0; j < m; j += 1) {
            const ij = idx[j];
            if (ij === iPrev || ij === iCurr || ij === iNext) continue;
            const p = ptsCCW[ij];
            const px = p[0];
            const py = p[1];
            if (px < triMinX || px > triMaxX || py < triMinY || py > triMaxY) continue;
            const c1 = (bx - ax) * (py - ay) - (by - ay) * (px - ax);
            if (c1 < -1e-7) continue;
            const c2 = (cx - bx) * (py - by) - (cy - by) * (px - bx);
            if (c2 < -1e-7) continue;
            const c3 = (ax - cx) * (py - cy) - (ay - cy) * (px - cx);
            if (c3 >= -1e-7) {
              hasInside = true;
              break;
            }
          }
          if (!hasInside) {
            tris.push([iPrev, iCurr, iNext]);
            idx.splice(i, 1);
            earFound = true;
            break;
          }
        }
        if (!earFound) {
          for (let k = 1; k < idx.length - 1; k += 1) {
            tris.push([idx[0], idx[k], idx[k + 1]]);
          }
          return tris;
        }
      }
      if (idx.length === 3) {
        tris.push([idx[0], idx[1], idx[2]]);
      }
      return tris;
    }

    function mergeHolesIntoPolygon2D(outerCCW, rawHoles) {
      if (!Array.isArray(rawHoles) || rawHoles.length === 0) {
        return { mergedRing: outerCCW, validHolesCW: [] };
      }
      const holeItems = [];
      for (let i = 0; i < rawHoles.length; i += 1) {
        const cleaned = cleanPolygon2D(rawHoles[i]);
        if (cleaned.length < 3) continue;
        const holeCW = cleaned.slice().reverse();
        let rightIdx = 0;
        for (let k = 1; k < holeCW.length; k += 1) {
          if (holeCW[k][0] > holeCW[rightIdx][0]) rightIdx = k;
        }
        holeItems.push({ ring: holeCW, rightIdx: rightIdx, maxX: holeCW[rightIdx][0] });
      }
      holeItems.sort(function (a, b) { return b.maxX - a.maxX; });

      let poly = outerCCW.slice();
      const acceptedHoles = [];

      for (let h = 0; h < holeItems.length; h += 1) {
        const item = holeItems[h];
        const hole = item.ring;
        const mPt = hole[item.rightIdx];
        const mx = mPt[0];
        const my = mPt[1];

        let bestDist = Infinity;
        let bridgeIdx = -1;
        for (let i = 0; i < poly.length; i += 1) {
          const a = poly[i];
          const b = poly[(i + 1) % poly.length];
          if ((a[1] > my) === (b[1] > my)) continue;
          const t = (my - a[1]) / (b[1] - a[1]);
          const ix = a[0] + t * (b[0] - a[0]);
          if (ix >= mx - 1e-6 && ix - mx < bestDist) {
            bestDist = ix - mx;
            bridgeIdx = a[0] >= b[0] ? i : ((i + 1) % poly.length);
          }
        }
        if (bridgeIdx < 0) continue;

        const bridgeOuter = poly[bridgeIdx];
        const spliced = [];
        for (let i = 0; i <= bridgeIdx; i += 1) spliced.push(poly[i]);
        for (let k = 0; k < hole.length; k += 1) {
          spliced.push(hole[(item.rightIdx + k) % hole.length]);
        }
        spliced.push([mPt[0], mPt[1] - 1e-4]);
        spliced.push([bridgeOuter[0], bridgeOuter[1] - 1e-4]);
        for (let i = bridgeIdx + 1; i < poly.length; i += 1) spliced.push(poly[i]);
        poly = spliced;
        acceptedHoles.push(hole);
      }

      return { mergedRing: poly, validHolesCW: acceptedHoles };
    }

    function crc32Bytes(u8, previous = 0) {
      if (!CRC32_TABLE) {
        CRC32_TABLE = new Uint32Array(256);
        for (let i = 0; i < 256; i += 1) {
          let c = i;
          for (let k = 0; k < 8; k += 1) {
            c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
          }
          CRC32_TABLE[i] = c >>> 0;
        }
      }
      let crc = previous ^ 0xffffffff;
      for (let i = 0; i < u8.length; i += 1) {
        crc = CRC32_TABLE[(crc ^ u8[i]) & 0xff] ^ (crc >>> 8);
      }
      return (crc ^ 0xffffffff) >>> 0;
    }

    function encodeUtf8(str) {
      if (typeof TextEncoder !== 'undefined') {
        if (!UTF8_ENCODER) UTF8_ENCODER = new TextEncoder();
        return UTF8_ENCODER.encode(str);
      }
      const s = unescape(encodeURIComponent(str));
      const arr = new Uint8Array(s.length);
      for (let i = 0; i < s.length; i += 1) arr[i] = s.charCodeAt(i);
      return arr;
    }

    // Plain entries are stored. A streamed entry supplies its original CRC and
    // size and the chunks to copy directly into the final ZIP allocation.
    function buildZip(entries) {
      const localChunks = [];
      const centralChunks = [];
      let localOffset = 0;

      for (let i = 0; i < entries.length; i += 1) {
        const nameBytes = encodeUtf8(entries[i].name);
        const { data, packed } = entries[i];
        const chunks = packed?.chunks || [data instanceof Uint8Array ? data : encodeUtf8(data)];
        const method = packed?.method || 0;
        const crc = packed ? packed.crc : crc32Bytes(chunks[0]);
        const size = packed ? packed.size : chunks[0].length;
        let storedSize = 0;
        for (const chunk of chunks) storedSize += chunk.length;

        const lh = new ArrayBuffer(30 + nameBytes.length);
        const lhv = new DataView(lh);
        const lhb = new Uint8Array(lh);
        lhv.setUint32(0, 0x04034b50, true);
        lhv.setUint16(4, 20, true);
        lhv.setUint16(6, 0x0800, true);
        lhv.setUint16(8, method, true);
        lhv.setUint16(10, 0, true);
        lhv.setUint16(12, 0x5999, true);
        lhv.setUint32(14, crc, true);
        lhv.setUint32(18, storedSize, true);
        lhv.setUint32(22, size, true);
        lhv.setUint16(26, nameBytes.length, true);
        lhv.setUint16(28, 0, true);
        lhb.set(nameBytes, 30);

        localChunks.push(lhb);
        for (const chunk of chunks) localChunks.push(chunk);

        const ch = new ArrayBuffer(46 + nameBytes.length);
        const chv = new DataView(ch);
        const chb = new Uint8Array(ch);
        chv.setUint32(0, 0x02014b50, true);
        chv.setUint16(4, 20, true);
        chv.setUint16(6, 20, true);
        chv.setUint16(8, 0x0800, true);
        chv.setUint16(10, method, true);
        chv.setUint16(12, 0, true);
        chv.setUint16(14, 0x5999, true);
        chv.setUint32(16, crc, true);
        chv.setUint32(20, storedSize, true);
        chv.setUint32(24, size, true);
        chv.setUint16(28, nameBytes.length, true);
        chv.setUint16(30, 0, true);
        chv.setUint16(32, 0, true);
        chv.setUint16(34, 0, true);
        chv.setUint16(36, 0, true);
        chv.setUint32(38, 0, true);
        chv.setUint32(42, localOffset, true);
        chb.set(nameBytes, 46);
        centralChunks.push(chb);

        localOffset += lhb.length + storedSize;
      }

      let centralSize = 0;
      for (let i = 0; i < centralChunks.length; i += 1) {
        centralSize += centralChunks[i].length;
      }

      const eocd = new ArrayBuffer(22);
      const ev = new DataView(eocd);
      ev.setUint32(0, 0x06054b50, true);
      ev.setUint16(4, 0, true);
      ev.setUint16(6, 0, true);
      ev.setUint16(8, entries.length, true);
      ev.setUint16(10, entries.length, true);
      ev.setUint32(12, centralSize, true);
      ev.setUint32(16, localOffset, true);
      ev.setUint16(20, 0, true);

      const out = new Uint8Array(localOffset + centralSize + 22);
      let pos = 0;
      for (let i = 0; i < localChunks.length; i += 1) {
        out.set(localChunks[i], pos);
        pos += localChunks[i].length;
      }
      for (let i = 0; i < centralChunks.length; i += 1) {
        out.set(centralChunks[i], pos);
        pos += centralChunks[i].length;
      }
      out.set(new Uint8Array(eocd), pos);
      return out;
    }

    function triggerBrowserDownload(filenameOrPkg, payload, mimeType) {
      if (typeof document === 'undefined' || typeof Blob === 'undefined') return false;
      let filename = filenameOrPkg;
      let data = payload;
      let mime = mimeType;
      if (filenameOrPkg && typeof filenameOrPkg === 'object' && !(filenameOrPkg instanceof Uint8Array)) {
        filename = filenameOrPkg.filename;
        data = filenameOrPkg.content !== undefined ? filenameOrPkg.content : filenameOrPkg.data;
        mime = filenameOrPkg.mime || filenameOrPkg.mimeType;
      }
      if (!filename || data == null) return false;
      try {
        const blob = new Blob([data], { type: mime || 'application/octet-stream' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(function () {
          URL.revokeObjectURL(url);
        }, 1200);
        return true;
      } catch (_e) {
        return false;
      }
    }

    return {
      clampNum: clampNum,
      roundN: roundN,
      sanitizeAsciiText: sanitizeAsciiText,
      sanitizeFileStem: sanitizeFileStem,
      escapeHtmlText: escapeHtmlText,
      escHtml: escHtml,
      escXml: escXml,
      polygonSignedArea: polygonSignedArea,
      dedupePolygon: dedupePolygon,
      ensureCCW: ensureCCW,
      cleanPolygon2D: cleanPolygon2D,
      pointInTriangle2D: pointInTriangle2D,
      triangulatePolygon2D: triangulatePolygon2D,
      mergeHolesIntoPolygon2D: mergeHolesIntoPolygon2D,
      crc32Bytes: crc32Bytes,
      encodeUtf8: encodeUtf8,
      buildZip: buildZip,
      buildStoreZip: buildZip,
      triggerBrowserDownload: triggerBrowserDownload,
    };
  }
  const AboutGeometryUtils = createAboutGeometryUtils();
