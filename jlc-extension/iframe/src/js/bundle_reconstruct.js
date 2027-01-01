  // Self-contained solid LZMA1 bundle unpacker & deterministic PEP 427 Wheel / ZIP reconstructor.
  // Restores standard .whl and skills-mcp.zip archives locally in memory with full SHA-256 and
  // Ed25519 release-attestation preservation.

  const BUNDLE_SOLID_FORMAT = 'eprjphys-solid-lzma1-v1';

  const ZIP_CRC32_TABLE = (() => {
    const table = new Uint32Array(256);
    for (let i = 0; i < 256; i += 1) {
      let c = i;
      for (let k = 0; k < 8; k += 1) {
        c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
      }
      table[i] = c >>> 0;
    }
    return table;
  })();

  /** @param {Uint8Array} bytes */
  function computeZipCrc32(bytes) {
    let crc = 0xffffffff;
    for (let i = 0; i < bytes.byteLength; i += 1) {
      crc = ZIP_CRC32_TABLE[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8);
    }
    return (crc ^ 0xffffffff) >>> 0;
  }

  /** @param {number[]} dt */
  function encodeDosDateTime(dt) {
    const yr = Math.max(1980, Number(dt?.[0]) || 2020);
    const mo = Math.min(12, Math.max(1, Number(dt?.[1]) || 2));
    const dy = Math.min(31, Math.max(1, Number(dt?.[2]) || 2));
    const hr = Math.min(23, Math.max(0, Number(dt?.[3]) || 0));
    const mn = Math.min(59, Math.max(0, Number(dt?.[4]) || 0));
    const sc = Math.min(59, Math.max(0, Number(dt?.[5]) || 0));
    return {
      dosDate: (((yr - 1980) << 9) | (mo << 5) | dy) & 0xffff,
      dosTime: ((hr << 11) | (mn << 5) | (sc >> 1)) & 0xffff,
    };
  }

  /** @param {Uint8Array} bytes */
  function bytesToStandardBase64(bytes) {
    let binary = '';
    const step = 0x8000;
    for (let i = 0; i < bytes.byteLength; i += step) {
      binary += String.fromCharCode(...bytes.subarray(i, i + step));
    }
    return btoa(binary);
  }

  /** @param {string} hex */
  function sha256HexToBase64UrlNoPad(hex) {
    const raw = new Uint8Array(32);
    for (let i = 0; i < 32; i += 1) {
      raw[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
    }
    return bytesToStandardBase64(raw).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  function makeBundleInvalidError(message) {
    return Object.assign(new Error(message), { code: 'UPGRADE_PACKAGE_INVALID' });
  }

  /**
   * Pure-JS LZMA1 (FORMAT_ALONE) range decoder.
   * @param {Uint8Array} src
   * @param {number} [knownOutSize]
   * @returns {Uint8Array}
   */
  function decodeLzmaAlone(src, knownOutSize = -1) {
    if (!(src instanceof Uint8Array) || src.byteLength < 18) {
      throw makeBundleInvalidError('内置固实压缩包不完整或已损坏。');
    }
    const prop = src[0];
    if (prop >= 225) {
      throw makeBundleInvalidError('内置固实压缩包头部参数无效。');
    }
    const lc = prop % 9;
    const rem = (prop / 9) | 0;
    const lp = rem % 5;
    const pb = (rem / 5) | 0;

    const dv = new DataView(src.buffer, src.byteOffset, src.byteLength);
    const dictSize = Math.max(4096, dv.getUint32(1, true));
    const loSize = dv.getUint32(5, true);
    const hiSize = dv.getUint32(9, true);
    let headerOutSize = -1;
    if (!(loSize === 0xffffffff && hiSize === 0xffffffff)) {
      headerOutSize = hiSize * 0x100000000 + loSize;
    }
    const targetSize = headerOutSize >= 0 ? headerOutSize : Number(knownOutSize);
    if (!Number.isSafeInteger(targetSize) || targetSize < 0 || targetSize > 256 * 1024 * 1024) {
      throw makeBundleInvalidError('内置固实压缩包解压大小超出安全边界。');
    }

    const out = new Uint8Array(targetSize);
    let outPos = 0;

    let range = 0xffffffff;
    let code = ((src[14] << 24) | (src[15] << 16) | (src[16] << 8) | src[17]) >>> 0;
    let inPos = 18;

    function initProbs(n) {
      const arr = new Uint16Array(n);
      arr.fill(1024);
      return arr;
    }

    const posStateMask = (1 << pb) - 1;
    const litPosMask = (1 << lp) - 1;
    const litProbs = initProbs(0x300 << (lc + lp));

    const isMatch = initProbs(12 << 4);
    const isRep = initProbs(12);
    const isRepG0 = initProbs(12);
    const isRepG1 = initProbs(12);
    const isRepG2 = initProbs(12);
    const isRep0Long = initProbs(12 << 4);

    const posSlotEncoder = initProbs(4 * 64);
    const posDecoders = initProbs(115);
    const posAlign = initProbs(16);

    function makeLenDecoder() {
      return {
        choice: initProbs(2),
        low: initProbs(16 << 3),
        mid: initProbs(16 << 3),
        high: initProbs(256),
      };
    }
    const lenDecoder = makeLenDecoder();
    const repLenDecoder = makeLenDecoder();

    function decodeBit(probs, idx) {
      if (range < 0x01000000) {
        range = (range << 8) >>> 0;
        code = (((code << 8) >>> 0) | (inPos < src.byteLength ? src[inPos++] : 0)) >>> 0;
      }
      const p = probs[idx];
      const bound = ((range >>> 11) * p) >>> 0;
      if (code < bound) {
        range = bound;
        probs[idx] = (p + ((2048 - p) >>> 5)) & 0xffff;
        return 0;
      }
      range = (range - bound) >>> 0;
      code = (code - bound) >>> 0;
      probs[idx] = (p - (p >>> 5)) & 0xffff;
      return 1;
    }

    function decodeTree(probs, baseOffset, numBits) {
      let m = 1;
      for (let i = 0; i < numBits; i += 1) {
        m = (m << 1) | decodeBit(probs, baseOffset + m);
      }
      return m - (1 << numBits);
    }

    function decodeReverseTree(probs, baseOffset, numBits) {
      let m = 1;
      let symbol = 0;
      for (let i = 0; i < numBits; i += 1) {
        const bit = decodeBit(probs, baseOffset + m);
        m = (m << 1) | bit;
        symbol |= bit << i;
      }
      return symbol;
    }

    function decodeDirectBits(numBits) {
      let res = 0;
      for (let i = numBits; i > 0; i -= 1) {
        if (range < 0x01000000) {
          range = (range << 8) >>> 0;
          code = (((code << 8) >>> 0) | (inPos < src.byteLength ? src[inPos++] : 0)) >>> 0;
        }
        range >>>= 1;
        if (code >= range) {
          code = (code - range) >>> 0;
          res = (res << 1) | 1;
        } else {
          res = res << 1;
        }
      }
      return res >>> 0;
    }

    function decodeLen(dec, posState) {
      if (decodeBit(dec.choice, 0) === 0) {
        return decodeTree(dec.low, posState << 3, 3);
      }
      if (decodeBit(dec.choice, 1) === 0) {
        return 8 + decodeTree(dec.mid, posState << 3, 3);
      }
      return 16 + decodeTree(dec.high, 0, 8);
    }

    let state = 0;
    let rep0 = 0;
    let rep1 = 0;
    let rep2 = 0;
    let rep3 = 0;

    while (outPos < targetSize) {
      const posState = outPos & posStateMask;
      if (decodeBit(isMatch, (state << 4) + posState) === 0) {
        const prevByte = outPos > 0 ? out[outPos - 1] : 0;
        const litState = ((outPos & litPosMask) << lc) + (prevByte >>> (8 - lc));
        const litBase = 0x300 * litState;
        let sym = 1;
        if (state >= 7) {
          let matchByte = outPos > rep0 ? out[outPos - rep0 - 1] : 0;
          do {
            const matchBit = (matchByte >>> 7) & 1;
            matchByte = (matchByte << 1) & 0xff;
            const bit = decodeBit(litProbs, litBase + ((1 + matchBit) << 8) + sym);
            sym = (sym << 1) | bit;
            if (matchBit !== bit) break;
          } while (sym < 0x100);
        }
        while (sym < 0x100) {
          sym = (sym << 1) | decodeBit(litProbs, litBase + sym);
        }
        out[outPos++] = sym & 0xff;
        state = state < 4 ? 0 : state < 10 ? state - 3 : state - 6;
      } else {
        let len;
        if (decodeBit(isRep, state) === 1) {
          if (decodeBit(isRepG0, state) === 0) {
            if (decodeBit(isRep0Long, (state << 4) + posState) === 0) {
              if (outPos === 0) throw makeBundleInvalidError('内置固实压缩包流状态损坏。');
              out[outPos] = out[outPos - rep0 - 1];
              outPos += 1;
              state = state < 7 ? 9 : 11;
              continue;
            }
          } else {
            let dist;
            if (decodeBit(isRepG1, state) === 0) {
              dist = rep1;
            } else {
              if (decodeBit(isRepG2, state) === 0) {
                dist = rep2;
              } else {
                dist = rep3;
                rep3 = rep2;
              }
              rep2 = rep1;
            }
            rep1 = rep0;
            rep0 = dist;
          }
          len = decodeLen(repLenDecoder, posState) + 2;
          state = state < 7 ? 8 : 11;
        } else {
          rep3 = rep2;
          rep2 = rep1;
          rep1 = rep0;
          len = decodeLen(lenDecoder, posState) + 2;
          state = state < 7 ? 7 : 10;

          const lenToPosState = len - 2 < 4 ? len - 2 : 3;
          const posSlot = decodeTree(posSlotEncoder, lenToPosState << 6, 6);
          if (posSlot >= 4) {
            const numDirectBits = (posSlot >>> 1) - 1;
            rep0 = (2 | (posSlot & 1)) << numDirectBits;
            if (posSlot < 14) {
              rep0 += decodeReverseTree(posDecoders, rep0 - posSlot, numDirectBits);
            } else {
              rep0 = (rep0 + (decodeDirectBits(numDirectBits - 4) << 4)) >>> 0;
              rep0 = (rep0 + decodeReverseTree(posAlign, 0, 4)) >>> 0;
            }
          } else {
            rep0 = posSlot;
          }
          if (rep0 === 0xffffffff) break;
        }
        if (rep0 >= outPos || rep0 >= dictSize) {
          throw makeBundleInvalidError('内置固实压缩包字典偏移越界。');
        }
        const end = Math.min(targetSize, outPos + len);
        let srcIdx = outPos - rep0 - 1;
        while (outPos < end) {
          out[outPos++] = out[srcIdx++];
        }
      }
    }

    if (outPos !== targetSize) {
      throw makeBundleInvalidError('内置固实压缩包解压长度校验未通过。');
    }
    return out;
  }

  /** @param {Uint8Array} rawBytes */
  async function deflateRawIfSupported(rawBytes) {
    if (typeof globalThis.CompressionStream !== 'function' || rawBytes.byteLength < 64) {
      return null;
    }
    try {
      const cs = new globalThis.CompressionStream('deflate-raw');
      const writer = cs.writable.getWriter();
      const reader = cs.readable.getReader();
      // Drive write and read concurrently so large chunks (>64 KiB) never hit stream backpressure deadlock.
      const writePromise = writer.write(rawBytes.slice()).then(() => writer.close());
      const parts = [];
      let total = 0;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        if (value && value.byteLength > 0) {
          parts.push(value);
          total += value.byteLength;
        }
      }
      await writePromise;
      if (total >= rawBytes.byteLength) return null;
      const out = new Uint8Array(total);
      let off = 0;
      for (let i = 0; i < parts.length; i += 1) {
        out.set(parts[i], off);
        off += parts[i].byteLength;
      }
      return out;
    } catch (_) {
      return null;
    }
  }

  /**
   * Assemble a standard PKZIP 2.0 archive from ordered entries.
   * @param {Array<{ name: string, dt: number[], ea: number, cs: number, raw: Uint8Array }>} entries
   * @param {boolean} preferDeflate
   */
  async function buildStandardZipArchive(entries, preferDeflate) {
    const enc = new TextEncoder();
    const localParts = [];
    const cdParts = [];
    let localOffset = 0;

    for (let i = 0; i < entries.length; i += 1) {
      const item = entries[i];
      const nameBytes = enc.encode(item.name);
      const crc = computeZipCrc32(item.raw);
      const deflated = preferDeflate ? await deflateRawIfSupported(item.raw) : null;
      const compData = deflated || item.raw;
      const method = deflated ? 8 : 0;
      const { dosDate, dosTime } = encodeDosDateTime(item.dt);

      const lfh = new Uint8Array(30 + nameBytes.byteLength);
      const lv = new DataView(lfh.buffer);
      lv.setUint32(0, 0x04034b50, true);
      lv.setUint16(4, 20, true);
      lv.setUint16(6, 0, true);
      lv.setUint16(8, method, true);
      lv.setUint16(10, dosTime, true);
      lv.setUint16(12, dosDate, true);
      lv.setUint32(14, crc, true);
      lv.setUint32(18, compData.byteLength, true);
      lv.setUint32(22, item.raw.byteLength, true);
      lv.setUint16(26, nameBytes.byteLength, true);
      lv.setUint16(28, 0, true);
      lfh.set(nameBytes, 30);

      const cdh = new Uint8Array(46 + nameBytes.byteLength);
      const cv = new DataView(cdh.buffer);
      cv.setUint32(0, 0x02014b50, true);
      cv.setUint16(4, ((Number(item.cs) & 0xff) << 8) | 20, true);
      cv.setUint16(6, 20, true);
      cv.setUint16(8, 0, true);
      cv.setUint16(10, method, true);
      cv.setUint16(12, dosTime, true);
      cv.setUint16(14, dosDate, true);
      cv.setUint32(16, crc, true);
      cv.setUint32(20, compData.byteLength, true);
      cv.setUint32(24, item.raw.byteLength, true);
      cv.setUint16(28, nameBytes.byteLength, true);
      cv.setUint16(30, 0, true);
      cv.setUint16(32, 0, true);
      cv.setUint16(34, 0, true);
      cv.setUint16(36, 0, true);
      cv.setUint32(38, (Number(item.ea) || 0) >>> 0, true);
      cv.setUint32(42, localOffset >>> 0, true);
      cdh.set(nameBytes, 46);

      localParts.push(lfh, compData);
      cdParts.push(cdh);
      localOffset += lfh.byteLength + compData.byteLength;
    }

    let cdSize = 0;
    for (let i = 0; i < cdParts.length; i += 1) cdSize += cdParts[i].byteLength;

    const eocd = new Uint8Array(22);
    const ev = new DataView(eocd.buffer);
    ev.setUint32(0, 0x06054b50, true);
    ev.setUint16(8, entries.length, true);
    ev.setUint16(10, entries.length, true);
    ev.setUint32(12, cdSize >>> 0, true);
    ev.setUint32(16, localOffset >>> 0, true);

    const out = new Uint8Array(localOffset + cdSize + 22);
    let pos = 0;
    for (let i = 0; i < localParts.length; i += 1) {
      out.set(localParts[i], pos);
      pos += localParts[i].byteLength;
    }
    for (let i = 0; i < cdParts.length; i += 1) {
      out.set(cdParts[i], pos);
      pos += cdParts[i].byteLength;
    }
    out.set(eocd, pos);
    return out;
  }

  let cachedUnpackedBundle = null;

  /**
   * Verify and unpack a solid LZMA1 bundle archive into indexed byte slices.
   * @param {ArrayBuffer | Uint8Array} packBuffer
   * @param {{
   *   format?: string,
   *   sha256: string,
   *   size_bytes: number,
   *   solid_sha256: string,
   *   solid_size_bytes: number,
   * }} solidMeta
   */
  async function unpackVerifiedSolidBundle(packBuffer, solidMeta) {
    if (
      !solidMeta ||
      solidMeta.format !== BUNDLE_SOLID_FORMAT ||
      typeof solidMeta.sha256 !== 'string' ||
      !/^[0-9a-f]{64}$/i.test(solidMeta.sha256) ||
      typeof solidMeta.solid_sha256 !== 'string' ||
      !/^[0-9a-f]{64}$/i.test(solidMeta.solid_sha256)
    ) {
      throw makeBundleInvalidError('内置固实包清单元数据无效。');
    }
    const packShaLower = solidMeta.sha256.toLowerCase();
    const packBytes = packBuffer instanceof Uint8Array ? packBuffer : new Uint8Array(packBuffer);
    const expectedPackSize = Number(solidMeta.size_bytes) || 0;
    if (expectedPackSize > 0 && packBytes.byteLength !== expectedPackSize) {
      throw makeBundleInvalidError('内置固实包大小与校验清单不一致，已中止操作。');
    }
    const actualPackSha = await computeSha256Hex(packBytes);
    if (actualPackSha !== packShaLower) {
      throw makeBundleInvalidError('内置固实包完整性校验失败，已中止操作。');
    }
    if (cachedUnpackedBundle && cachedUnpackedBundle.packSha256 === packShaLower) {
      return cachedUnpackedBundle;
    }

    const expectedSolidSize = Number(solidMeta.solid_size_bytes) || 0;
    const solidRaw = decodeLzmaAlone(packBytes, expectedSolidSize);
    if (expectedSolidSize > 0 && solidRaw.byteLength !== expectedSolidSize) {
      throw makeBundleInvalidError('内置固实包解压大小与清单不一致，已中止操作。');
    }
    const actualSolidSha = await computeSha256Hex(solidRaw);
    if (actualSolidSha !== solidMeta.solid_sha256.toLowerCase()) {
      throw makeBundleInvalidError('内置固实包解压内容校验失败，已中止操作。');
    }

    if (solidRaw.byteLength < 6) {
      throw makeBundleInvalidError('内置固实包内部结构损坏。');
    }
    const view = new DataView(solidRaw.buffer, solidRaw.byteOffset, solidRaw.byteLength);
    const hdrLen = view.getUint32(0, true);
    if (hdrLen < 2 || 4 + hdrLen > solidRaw.byteLength) {
      throw makeBundleInvalidError('内置固实包目录头越界。');
    }
    let header;
    try {
      header = JSON.parse(new TextDecoder().decode(solidRaw.subarray(4, 4 + hdrLen)));
    } catch (_) {
      throw makeBundleInvalidError('内置固实包目录头解析失败。');
    }
    if (!header || header.v !== 1 || !Array.isArray(header.chunk_lengths)) {
      throw makeBundleInvalidError('内置固实包目录版本不兼容。');
    }

    let cursor = 4 + hdrLen;
    const chunks = new Array(header.chunk_lengths.length);
    for (let i = 0; i < header.chunk_lengths.length; i += 1) {
      const len = Number(header.chunk_lengths[i]);
      if (!Number.isSafeInteger(len) || len < 0 || cursor + len > solidRaw.byteLength) {
        throw makeBundleInvalidError('内置固实包数据块偏移损坏。');
      }
      chunks[i] = solidRaw.subarray(cursor, cursor + len);
      cursor += len;
    }
    if (cursor !== solidRaw.byteLength) {
      throw makeBundleInvalidError('内置固实包存在未登记尾部字节。');
    }

    cachedUnpackedBundle = {
      packSha256: packShaLower,
      header,
      chunks,
    };
    return cachedUnpackedBundle;
  }

  /**
   * Reconstruct the standard PEP 427 Python Wheel (.whl) from a verified solid LZMA1 bundle.
   * @param {ArrayBuffer | Uint8Array} packBuffer
   * @param {Record<string, any>} solidMeta
   * @param {{ preferDeflate?: boolean }} [opts]
   */
  async function reconstructBundledWheelBytes(packBuffer, solidMeta, opts = {}) {
    const preferDeflate = opts.preferDeflate !== undefined ? Boolean(opts.preferDeflate) : true;
    const { header, chunks } = await unpackVerifiedSolidBundle(packBuffer, solidMeta);
    if (!Array.isArray(header.wheel_members) || header.wheel_members.length === 0) {
      throw makeBundleInvalidError('内置固实包未包含引擎 Wheel 组件。');
    }

    const enc = new TextEncoder();
    const baseEntries = header.wheel_members.map((row) => {
      const [name, chunkIdx, dt, ea, cs] = row;
      const raw = chunks[chunkIdx];
      if (!(raw instanceof Uint8Array)) {
        throw makeBundleInvalidError('内置引擎组件数据块缺失。');
      }
      return { name, dt, ea, cs, raw };
    });

    const synth = header.wheel_synth || null;
    const synthesizedInserts = [];

    if (synth && (synth.attestation || synth.record)) {
      const memberHexHashes = new Array(baseEntries.length);
      for (let i = 0; i < baseEntries.length; i += 1) {
        memberHexHashes[i] = await computeSha256Hex(baseEntries[i].raw);
      }

      let attBytes = null;
      let attHex = '';
      if (synth.attestation) {
        const ac = synth.attestation;
        const pairs = [];
        for (let i = 0; i < baseEntries.length; i += 1) {
          const name = baseEntries[i].name;
          if (
            name.startsWith('eprjphys/') &&
            !name.endsWith('/') &&
            !name.split('/').includes('__pycache__') &&
            !name.endsWith('.pyc') &&
            !name.endsWith('.pyo')
          ) {
            pairs.push([
              name.slice(9),
              { sha256: memberHexHashes[i], size_bytes: baseEntries[i].raw.byteLength },
            ]);
          }
        }
        pairs.sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
        const sortedArtifacts = {};
        for (let i = 0; i < pairs.length; i += 1) {
          sortedArtifacts[pairs[i][0]] = pairs[i][1];
        }
        const payloadObj = {
          algorithm: ac.algorithm,
          artifact_kind: ac.artifact_kind,
          artifacts: sortedArtifacts,
          build_stamp: ac.build_stamp,
          channel: ac.channel,
          key_id: ac.key_id,
          profile: ac.profile,
          schema_version: ac.schema_version,
          signed_at: ac.signed_at,
          version: ac.version,
        };
        const payloadBytes = enc.encode(JSON.stringify(payloadObj));
        const attDoc = {
          schema_version: ac.schema_version,
          algorithm: ac.algorithm,
          key_id: ac.key_id,
          payload_b64: bytesToStandardBase64(payloadBytes),
          signature_b64: ac.signature_b64,
        };
        attBytes = enc.encode(JSON.stringify(attDoc, null, 2) + '\n');
        attHex = await computeSha256Hex(attBytes);
        if (ac.expected_sha256 && attHex !== String(ac.expected_sha256).toLowerCase()) {
          throw makeBundleInvalidError('内置引擎签章还原校验失败，已中止操作。');
        }
        synthesizedInserts.push({
          insertIndex: Number(ac.insert_index),
          entry: {
            name: ac.name,
            dt: ac.zip_meta[0],
            ea: ac.zip_meta[1],
            cs: ac.zip_meta[2],
            raw: attBytes,
          },
        });
      }

      if (synth.record) {
        const rc = synth.record;
        const lines = [];
        for (let i = 0; i < baseEntries.length; i += 1) {
          lines.push(
            `${baseEntries[i].name},sha256=${sha256HexToBase64UrlNoPad(memberHexHashes[i])},${baseEntries[i].raw.byteLength}`
          );
        }
        if (attBytes && synth.attestation) {
          lines.push(
            `${synth.attestation.name},sha256=${sha256HexToBase64UrlNoPad(attHex)},${attBytes.byteLength}`
          );
        }
        lines.push(`${rc.name},,`);
        const recBytes = enc.encode(lines.join('\n') + '\n');
        const recHex = await computeSha256Hex(recBytes);
        if (rc.expected_sha256 && recHex !== String(rc.expected_sha256).toLowerCase()) {
          throw makeBundleInvalidError('内置引擎 RECORD 清单还原校验失败，已中止操作。');
        }
        synthesizedInserts.push({
          insertIndex: Number(rc.insert_index),
          entry: {
            name: rc.name,
            dt: rc.zip_meta[0],
            ea: rc.zip_meta[1],
            cs: rc.zip_meta[2],
            raw: recBytes,
          },
        });
      }
    }

    // Re-insert synthesized RECORD and release-attestation.json at their exact original archive positions
    const finalEntries = baseEntries.slice();
    synthesizedInserts.sort((a, b) => a.insertIndex - b.insertIndex);
    for (let i = 0; i < synthesizedInserts.length; i += 1) {
      const ins = synthesizedInserts[i];
      const pos = Math.min(finalEntries.length, Math.max(0, ins.insertIndex));
      finalEntries.splice(pos, 0, ins.entry);
    }

    const whlBytes = await buildStandardZipArchive(finalEntries, preferDeflate);
    if (!hasValidZipEnvelope(whlBytes)) {
      throw makeBundleInvalidError('还原后的引擎 Wheel 结构校验失败。');
    }
    const whlSha = await computeSha256Hex(whlBytes);
    if (!preferDeflate && solidMeta.stored_wheel_sha256) {
      if (whlSha !== String(solidMeta.stored_wheel_sha256).toLowerCase()) {
        throw makeBundleInvalidError('还原后的引擎 Wheel 哈希与预期不一致，已中止操作。');
      }
    }
    return {
      bytes: whlBytes,
      sha256: whlSha,
      sizeBytes: whlBytes.byteLength,
    };
  }

  /**
   * Reconstruct the Skills & MCP client configuration ZIP from a verified solid LZMA1 bundle.
   * @param {ArrayBuffer | Uint8Array} packBuffer
   * @param {Record<string, any>} solidMeta
   * @param {{ preferDeflate?: boolean }} [opts]
   */
  async function reconstructBundledSkillsZipBytes(packBuffer, solidMeta, opts = {}) {
    const preferDeflate = opts.preferDeflate !== undefined ? Boolean(opts.preferDeflate) : true;
    const { header, chunks } = await unpackVerifiedSolidBundle(packBuffer, solidMeta);
    if (!Array.isArray(header.skills_members) || header.skills_members.length === 0) {
      throw makeBundleInvalidError('内置固实包未包含 Skill 与 MCP 资源。');
    }
    const entries = header.skills_members.map((row) => {
      const [name, chunkIdx, dt, ea, cs] = row;
      const raw = chunks[chunkIdx];
      if (!(raw instanceof Uint8Array)) {
        throw makeBundleInvalidError('内置 Skill 资源数据块缺失。');
      }
      return { name, dt, ea, cs, raw };
    });
    const zipBytes = await buildStandardZipArchive(entries, preferDeflate);
    if (!hasValidZipEnvelope(zipBytes)) {
      throw makeBundleInvalidError('还原后的 Skill 压缩包结构校验失败。');
    }
    return {
      bytes: zipBytes,
      sha256: await computeSha256Hex(zipBytes),
      sizeBytes: zipBytes.byteLength,
    };
  }
