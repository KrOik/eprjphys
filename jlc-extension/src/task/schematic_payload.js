  const BASE64_CHUNK_BYTES = 12288;

  function uint8ToBase64Safe(bytes) {
    const u8 = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
    if (typeof Buffer !== 'undefined' && Buffer && typeof Buffer.from === 'function') {
      return Buffer.from(u8.buffer, u8.byteOffset, u8.byteLength).toString('base64');
    }
    if (typeof btoa === 'function') {
      if (u8.length === 0) return '';
      const parts = [];
      for (let i = 0; i < u8.length; i += BASE64_CHUNK_BYTES) {
        const slice = u8.subarray(i, Math.min(i + BASE64_CHUNK_BYTES, u8.length));
        parts.push(btoa(String.fromCharCode.apply(null, slice)));
      }
      return parts.join('');
    }
    throw new Error('BASE64_ENCODER_UNAVAILABLE');
  }

  async function readExportedBytesSafe(fileLike) {
    if (!fileLike) return null;
    const raw = typeof fileLike.arrayBuffer === 'function' ? await fileLike.arrayBuffer() : fileLike;
    if (raw instanceof Uint8Array) return raw;
    if (ArrayBuffer.isView(raw)) return new Uint8Array(raw.buffer, raw.byteOffset, raw.byteLength);
    if (typeof raw === 'string') {
      if (typeof TextEncoder === 'function') return new TextEncoder().encode(raw);
      const arr = new Uint8Array(raw.length);
      for (let i = 0; i < raw.length; i += 1) arr[i] = raw.charCodeAt(i) & 0xff;
      return arr;
    }
    try {
      const desc = Object.getOwnPropertyDescriptor(ArrayBuffer.prototype, 'byteLength');
      if (desc && typeof desc.get === 'function') {
        const length = desc.get.call(raw);
        return new Uint8Array(raw, 0, length);
      }
    } catch (_e) {
      // Fall through
    }
    if (typeof fileLike.text === 'function') {
      const txt = await fileLike.text();
      if (typeof txt === 'string') {
        return typeof TextEncoder === 'function' ? new TextEncoder().encode(txt) : null;
      }
    }
    return null;
  }

  function asciiToBytes(str) {
    const out = new Uint8Array(str.length);
    for (let i = 0; i < str.length; i += 1) {
      out[i] = str.charCodeAt(i) & 0xff;
    }
    return out;
  }

  const SCHEMATIC_PAYLOAD_MARKERS = [
    '.esch2',
    '.esch',
    'SHEET/',
    'SCH_PAGE',
    '"docType":"SCHEMATIC"',
    '"SCHEMATIC"',
  ].map(asciiToBytes);

  function buildSkipTable(needle) {
    const table = new Uint8Array(256);
    const len = needle.length;
    table.fill(len);
    for (let i = 0; i < len - 1; i += 1) {
      table[needle[i]] = len - 1 - i;
    }
    return table;
  }

  const SCHEMATIC_MARKER_SKIP_TABLES = SCHEMATIC_PAYLOAD_MARKERS.map(buildSkipTable);

  function bytesContainSequence(haystack, maxScan, needle, skipTable) {
    const nLen = needle.length;
    if (nLen === 0) return true;
    if (nLen > maxScan) return false;
    const last = nLen - 1;
    const lastByte = needle[last];
    const limit = maxScan - nLen;
    let i = 0;
    while (i <= limit) {
      const c = haystack[i + last];
      if (c === lastByte) {
        let j = last - 1;
        while (j >= 0 && haystack[i + j] === needle[j]) j -= 1;
        if (j < 0) return true;
      }
      i += skipTable[c];
    }
    return false;
  }

  function bytesContainSchematicPayload(bytes) {
    if (!bytes || !(bytes.length > 0)) return false;
    // ZIP local/central directory headers in .epro2 keep entry filenames (.esch2, .esch, SHEET/)
    // in uncompressed ASCII, while raw JSON/NDJSON exports contain SCH_PAGE / "SCHEMATIC".
    const u8 = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
    const maxScan = Math.min(u8.length, 4 * 1024 * 1024);
    if (typeof Buffer !== 'undefined' && Buffer && typeof Buffer.from === 'function') {
      const buf = Buffer.from(u8.buffer, u8.byteOffset, maxScan);
      for (let m = 0; m < SCHEMATIC_PAYLOAD_MARKERS.length; m += 1) {
        if (buf.indexOf(SCHEMATIC_PAYLOAD_MARKERS[m]) !== -1) return true;
      }
      return false;
    }
    for (let m = 0; m < SCHEMATIC_PAYLOAD_MARKERS.length; m += 1) {
      if (bytesContainSequence(u8, maxScan, SCHEMATIC_PAYLOAD_MARKERS[m], SCHEMATIC_MARKER_SKIP_TABLES[m])) {
        return true;
      }
    }
    return false;
  }

  function isMeaningfulNetlistPayload(parsed) {
    if (!parsed) return false;
    if (typeof parsed === 'string') {
      const trimmed = parsed.trim();
      if (!trimmed) return false;
      if (/^PROTEL\s+NETLIST\s+2\.0\s*$/i.test(trimmed)) return false;
      return trimmed.indexOf('(') >= 0 || trimmed.indexOf('[') >= 0 || trimmed.indexOf('{') >= 0;
    }
    if (typeof parsed !== 'object') return false;
    if (Array.isArray(parsed)) return parsed.length > 0;

    if (typeof parsed.archive_base64 === 'string' && parsed.archive_base64.trim()) return true;
    if (Array.isArray(parsed.sheets_source) && parsed.sheets_source.length > 0) return true;
    if (typeof parsed.netlist_text === 'string') {
      return isMeaningfulNetlistPayload(parsed.netlist_text);
    }

    const keys = Object.keys(parsed);
    if (keys.length === 0) return false;

    const hasPrimPins = Object.prototype.hasOwnProperty.call(parsed, 'primitive_pins');
    const hasComponents = Object.prototype.hasOwnProperty.call(parsed, 'components');
    const hasNets = Object.prototype.hasOwnProperty.call(parsed, 'nets');

    if (hasPrimPins || hasComponents || hasNets) {
      if (Array.isArray(parsed.primitive_pins) && parsed.primitive_pins.length > 0) return true;
      if (Array.isArray(parsed.components) && parsed.components.length > 0) return true;
      if (parsed.components && typeof parsed.components === 'object' && !Array.isArray(parsed.components)) {
        if (Object.keys(parsed.components).length > 0) return true;
      }
      if (Array.isArray(parsed.nets) && parsed.nets.length > 0) return true;
      if (parsed.nets && typeof parsed.nets === 'object' && !Array.isArray(parsed.nets)) {
        if (Object.keys(parsed.nets).length > 0) return true;
      }
      const knownEmptyKeys = {
        primitive_pins: true,
        components: true,
        nets: true,
        version: true,
        format: true,
        meta: true,
        sheet_names: true,
      };
      const extraNonEmpty = keys.some((k) => !knownEmptyKeys[k] && parsed[k] != null && parsed[k] !== '');
      return extraNonEmpty;
    }

    return true;
  }

  async function parseNetlistCandidate(raw, sheetNames) {
    if (!raw) return null;
    let text = null;
    if (typeof raw === 'string') {
      text = raw;
    } else if (typeof raw.text === 'function') {
      text = await raw.text();
    } else if (typeof raw.arrayBuffer === 'function' || raw instanceof Uint8Array || ArrayBuffer.isView(raw)) {
      const bytes = await readExportedBytesSafe(raw);
      if (bytes && bytes.length > 0 && typeof TextDecoder === 'function') {
        text = new TextDecoder('utf-8').decode(bytes);
      }
    } else if (typeof raw === 'object') {
      return isMeaningfulNetlistPayload(raw) ? raw : null;
    }

    if (typeof text !== 'string') return null;
    const trimmed = text.replace(/^\uFEFF/, '').trim();
    if (!trimmed) return null;
    if (trimmed[0] === '{' || trimmed[0] === '[') {
      try {
        const obj = JSON.parse(trimmed);
        return isMeaningfulNetlistPayload(obj) ? obj : null;
      } catch (_eJson) {
        // Might be Protel2 netlist starting with `[` component block!
      }
    }
    if (isMeaningfulNetlistPayload(trimmed)) {
      return {
        netlist_text: trimmed,
        format: 'Protel2',
        sheet_names: Array.isArray(sheetNames) ? sheetNames : [],
      };
    }
    return null;
  }

  function raceWithTimeout(promise, timeoutMs) {
    const inner = Promise.resolve(promise);
    if (typeof setTimeout !== 'function') return inner;
    const ms = toFiniteNum(timeoutMs);
    if (!isFiniteNum(ms) || ms <= 0) {
      inner.catch(() => {});
      return Promise.resolve({ __timedOut: true });
    }
    return new Promise((resolve, reject) => {
      let settled = false;
      let timer = null;
      function clearTimerSafe() {
        if (timer !== null) {
          const handle = timer;
          timer = null;
          if (typeof clearTimeout === 'function') {
            try {
              clearTimeout(handle);
            } catch (_eClear) {
              // Ignore host clearTimeout errors
            }
          }
        }
      }
      function finishResolve(val) {
        if (settled) return;
        settled = true;
        clearTimerSafe();
        resolve(val);
      }
      function finishReject(err) {
        if (settled) return;
        settled = true;
        clearTimerSafe();
        reject(err);
      }
      try {
        timer = setTimeout(() => {
          finishResolve({ __timedOut: true });
        }, ms);
        if (timer && typeof timer.unref === 'function') {
          timer.unref();
        }
      } catch (_eTimer) {
        clearTimerSafe();
      }
      inner.then(finishResolve, finishReject);
    });
  }

