  // Read the host's exact payload. Never unpack archive paths on disk.
  function createAboutExport3DIO(AboutGeometryUtils) {
    const LIMIT = 512 * 1024 * 1024;
    const tooLarge = '文件超出面板的 512 MiB 读取上限，请使用机械 CAD 独立检查。';
    const invalidZip = '原生压缩包的目录、文件长度或校验值异常，请重新导出。';

    async function asBlob(raw, check) {
      if (raw == null) throw new Error('嘉立创未返回 3D 文件。请查看导出提示并检查模型是否加载完成。');
      if (typeof raw.slice === 'function' && typeof raw.arrayBuffer === 'function' && typeof raw.size === 'number') {
        return raw;
      }
      if (typeof raw.arrayBuffer === 'function') raw = await raw.arrayBuffer();
      if (ArrayBuffer.isView(raw)) return new Blob([new Uint8Array(raw.buffer, raw.byteOffset, raw.byteLength).slice()]);
      if (raw instanceof ArrayBuffer) return new Blob([raw]);
      if (typeof raw === 'object') raw = raw.objText || raw.text || raw.obj_zip_base64 || raw.fileBase64 || raw.base64;
      if (typeof raw !== 'string' || !raw.trim()) throw new Error('未读取到有效的 3D 文件内容。');
      if (/^\s*ISO-10303-21\s*;/i.test(raw) || /(?:^|\n)\s*v\s+[-+.\d]/.test(raw)) return new Blob([raw]);
      // Some host bridges serialize files as base64. Avoid a full-size binary
      // string and a transient array of JS numbers on the panel thread.
      const encoded = raw.replace(/^data:[^,]*;base64,/, '').replace(/[ \t\n\f\r]/g, '');
      if (encoded.length > 4 * Math.ceil(LIMIT / 3)) throw new Error(tooLarge);
      const parts = [], size = 256 * 1024;
      let last = Date.now();
      for (let start = 0; start < encoded.length; start += size) {
        check();
        const part = encoded.slice(start, start + size);
        let bin;
        try {
          if (start + size < encoded.length && part.includes('=')) throw new Error('padding');
          bin = atob(part);
        } catch (_e) {
          throw new Error('无法读取原生模型。请在嘉立创中重新导出 STEP 或 OBJ。');
        }
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        parts.push(new Blob([bytes]));
        if (Date.now() - last >= 12) {
          await new Promise(resolve => setTimeout(resolve, 0));
          last = Date.now();
        }
      }
      return new Blob(parts);
    }

    async function read(blob, start, len) {
      if (start < 0 || len < 0 || start + len > blob.size) throw new Error(invalidZip);
      return new DataView(await blob.slice(start, start + len).arrayBuffer());
    }

    async function zipEntries(blob, check) {
      const n = Math.min(blob.size, 65557);
      const tail = await read(blob, blob.size - n, n);
      let end = n - 22;
      while (end >= 0 && (tail.getUint32(end, true) !== 0x06054b50 ||
        end + 22 + tail.getUint16(end + 20, true) !== n)) end--;
      if (end < 0 || tail.getUint32(end + 4, true) !== 0) throw new Error(invalidZip);
      const count = tail.getUint16(end + 10, true);
      const cdSize = tail.getUint32(end + 12, true);
      const cdStart = tail.getUint32(end + 16, true);
      if (!count || count > 8192 || count !== tail.getUint16(end + 8, true) ||
        cdSize > 8 * 1024 * 1024 || cdStart + cdSize !== blob.size - n + end) throw new Error(invalidZip);
      const cd = await read(blob, cdStart, cdSize);
      const decoder = new TextDecoder();
      const entries = [];
      const names = new Set();
      let position = 0, total = 0;
      for (let j = 0; j < count; j++) {
        check();
        if (position + 46 > cdSize || cd.getUint32(position, true) !== 0x02014b50) throw new Error(invalidZip);
        const u16 = i => cd.getUint16(position + i, true);
        const u32 = i => cd.getUint32(position + i, true);
        const nameLen = u16(28), next = position + 46 + nameLen + u16(30) + u16(32);
        if (next > cdSize || !nameLen || u16(34) || (u16(8) & 1)) throw new Error(invalidZip);
        const name = decoder.decode(new Uint8Array(cd.buffer, position + 46, nameLen)).replace(/\\/g, '/');
        if (/^\/|:|\x00|(?:^|\/)\.\.(?:\/|$)/.test(name) || names.has(name.toLowerCase())) {
          throw new Error('压缩包包含重复名称或不安全的路径。');
        }
        names.add(name.toLowerCase());
        const method = u16(10), crc = u32(16), size = u32(24), packed = u32(20), local = u32(42);
        position = next;
        total += size;
        if (total > LIMIT) throw new Error(tooLarge);
        if (method !== 0 && method !== 8) throw new Error('仅支持未压缩或 Deflate 压缩的原生 ZIP。');
        if (name.endsWith('/') && !size && !packed) continue;
        const header = await read(blob, local, 30 + nameLen);
        const start = local + 30 + nameLen + header.getUint16(28, true);
        if (header.getUint32(0, true) !== 0x04034b50 || header.getUint16(26, true) !== nameLen ||
          header.getUint16(8, true) !== method || (header.getUint16(6, true) & 1) ||
          decoder.decode(new Uint8Array(header.buffer, 30, nameLen)).replace(/\\/g, '/') !== name ||
          start + packed > cdStart || (!method && size !== packed)) throw new Error(invalidZip);
        entries.push({ name, size, method, crc, data: blob.slice(start, start + packed) });
      }
      if (position !== cdSize) throw new Error(invalidZip);
      return entries;
    }

    // Process bounded chunks, checking uncompressed sizes and CRC even for material files.
    async function consume(entry, onText, check) {
      const decoder = new TextDecoder();
      let used = 0, crc = 0, lastTick = Date.now();
      async function chunk(bytes) {
        check();
        used += bytes.length;
        if (used > entry.size) throw new Error(invalidZip);
        if (entry.crc != null) crc = AboutGeometryUtils.crc32Bytes(bytes, crc);
        if (onText) onText(decoder.decode(bytes, { stream: true }));
        if (Date.now() - lastTick >= 12) {
          await new Promise(resolve => setTimeout(resolve, 0));
          lastTick = Date.now();
        }
      }
      if (entry.method === 8) {
        if (typeof globalThis.DecompressionStream !== 'function' || typeof entry.data.stream !== 'function') {
          throw new Error('当前环境无法解压原生 ZIP，请先解压并选择其中的 OBJ 文件。');
        }
        const reader = entry.data.stream().pipeThrough(new globalThis.DecompressionStream('deflate-raw')).getReader();
        try {
          for (;;) {
            const r = await reader.read();
            if (r.done) break;
            await chunk(r.value);
          }
        } finally {
          await reader.cancel().catch(() => {});
        }
      } else {
        for (let start = 0; start < entry.size; start += 128 * 1024) {
          await chunk(new Uint8Array(await entry.data.slice(start, start + 128 * 1024).arrayBuffer()));
        }
      }
      if (onText) onText(decoder.decode());
      if (used !== entry.size || (entry.crc != null && crc !== entry.crc)) throw new Error(invalidZip);
    }

    async function identify(raw, expected, check = () => {}) {
      check();
      const blob = await asBlob(raw, check);
      check();
      if (!blob.size) throw new Error('返回的 3D 文件为空，已停止导出。');
      if (!Number.isSafeInteger(blob.size) || blob.size > LIMIT) throw new Error(tooLarge);
      const prefix = new Uint8Array(await blob.slice(0, 2048).arrayBuffer());
      const zip = prefix[0] === 80 && prefix[1] === 75;
      let entries, source;
      if (zip) {
        entries = await zipEntries(blob, check);
        const step = entries.filter(e => /\.st(?:e)?p$/i.test(e.name));
        const obj = entries.filter(e => /\.obj$/i.test(e.name));
        if (step.length > 1 || (step.length && obj.length)) {
          throw new Error('压缩包内含多个装配文件，请解压后选择单个模型。');
        }
        if (!step.length && !obj.length) throw new Error('ZIP 内没有 STEP 或 OBJ 几何文件。');
        source = step.length ? 'step' : 'obj';
      } else {
        source = /^\s*ISO-10303-21\s*;/i.test(new TextDecoder().decode(prefix)) ? 'step' : 'obj';
        entries = [{ name: 'model.' + source, size: blob.size, method: 0, crc: null, data: blob }];
      }
      if (expected && expected !== source) throw new Error('实际返回的模型与所选 3D 格式不符，已停止导出。');
      return { source, blob, zip, entries };
    }

    return { identify, consume };
  }
  const AboutExport3DIO = createAboutExport3DIO(AboutGeometryUtils);
