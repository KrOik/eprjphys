var edaEsbuildExportName = (() => {
  'use strict';

  function createBridgeProtocol() {
    const PANEL_PRESENCE_TOPIC = 'eprjphys.panel.presence';
    const BRIDGE_TOKEN_TOPIC = 'eprjphys.bridge.token';
    const BRIDGE_TOKEN_HEADER = 'X-EprjPhys-Bridge-Token';
    const LEASE_PREFIX = 'lease:';
    const LEGACY_ONLINE_CLIENT_ID = '__legacy_panel__';
    const LEASE_PROTOCOL_VERSION = 1;
    // Exceeds busy solver poll intervals (5.5 s) and background timer clamping
    // while allowing crash recovery if an unclosed iframe disappears.
    const LEASE_ACTIVE_TTL_MS = 45000;
    // Pinned lease while executing mirror/restore/equalize/orchestrate commands,
    // renewed periodically until the foreground command finishes.
    const LEASE_BUSY_TTL_MS = 120000;
    const LEASE_RENEW_INTERVAL_MS = 10000;
    const LEASE_TRANSIENT_GRACE_MS = 15000;
    const LEASE_OPEN_GRACE_MS = 15000;

    const LARGE_CANONICAL_LIMIT_BYTES = 2 * 1024 * 1024;
    const BASE64_CHUNK_BYTES = 12288;
    const EXPORT_EXT_RE = /\.(?:epro2|epcb2|epru|eprj3|kicad_pcb|kicad_pro|kicad_sch|xml|cvg|tgz|tar\.gz|zip)$/i;
    const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:49620';
    const OFFICIAL_RELEASE_KEY_ID = '0de81f3d7120800d';
    const LOOPBACK_ORIGIN_RE = /^http:\/\/(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?\/?$/i;
    const DRC_COUNT_KEYS = ['totalCount', 'errorCount', 'count', 'total'];

    const VOLATILE_EPCB_RECORDS = new Set([
      'HEAD', 'CANVAS', 'PREFERENCE', 'VIEWPORT', 'GRID', 'SNAPSHOT', 'THUMBNAIL', 'HISTORY', 'UNDO', 'REDO',
    ]);
    const VOLATILE_EPCB_KEYS = new Set([
      'updateTime', 'update_time', 'lastModified', 'timestamp', 'editorVersion', 'c_para',
    ]);
    const VOLATILE_NATIVE_TYPES = new Set([
      'CANVAS', 'VIEWPORT', 'ACTIVE_LAYER', 'THUMBNAIL', 'HISTORY', 'UNDO', 'REDO',
    ]);
    const VOLATILE_HEADER_KEYS = [
      'updateTime', 'update_time', 'lastModified', 'timestamp', 'editorVersion',
    ];

    function packJsonEnvelope(key, payload, statusOnly = false) {
      const serialized = JSON.stringify(payload);
      if (statusOnly) {
        const wrapped = {};
        wrapped[key] = serialized;
        return wrapped;
      }
      const out =
        payload && typeof payload === 'object' && !Array.isArray(payload)
          ? Object.assign({}, payload)
          : { value: payload };
      out[key] = serialized;
      return out;
    }

    /**
     * @param {any} raw
     * @param {...string} keys
     */
    function unpackJsonEnvelope(raw, ...keys) {
      if (!raw || typeof raw !== 'object') {
        return raw;
      }
      for (let i = 0; i < keys.length; i += 1) {
        const key = keys[i];
        if (Object.prototype.hasOwnProperty.call(raw, key) && typeof raw[key] === 'string') {
          try {
            return JSON.parse(raw[key]);
          } catch (_err) {
            const err = new Error('BRIDGE_RESPONSE_ENVELOPE_INVALID');
            Object.assign(err, { code: 'BRIDGE_RESPONSE_ENVELOPE_INVALID' });
            throw err;
          }
        }
      }
      return raw;
    }

    function sanitizeExportBaseName(rawName, fallback = 'eprjphys_current') {
      const cleaned = String(rawName || '')
        .replace(EXPORT_EXT_RE, '')
        .replace(/[\\/:*?"<>|]/g, '_')
        .trim();
      return cleaned || fallback;
    }

    function arrayBufferToBase64(buffer) {
      const bytes = ArrayBuffer.isView(buffer)
        ? new Uint8Array(buffer.buffer, buffer.byteOffset, buffer.byteLength)
        : new Uint8Array(buffer);
      // Multiple of 3 keeps base64 padding confined to the final chunk while
      // staying well under JS apply() argument limits and avoiding O(N^2) concat.
      const parts = [];
      for (let i = 0; i < bytes.length; i += BASE64_CHUNK_BYTES) {
        const slice = bytes.subarray(i, Math.min(i + BASE64_CHUNK_BYTES, bytes.length));
        parts.push(btoa(String.fromCharCode.apply(null, slice)));
      }
      return parts.join('');
    }

    // The editor and its iframe have different ArrayBuffer constructors.
    // Use the native byteLength getter to check the internal slot across realms.
    async function exportedFileBytes(file) {
      const raw = typeof file?.arrayBuffer === 'function' ? await file.arrayBuffer() : file;
      if (ArrayBuffer.isView(raw)) return new Uint8Array(raw.buffer, raw.byteOffset, raw.byteLength);
      if (typeof raw === 'string') return new TextEncoder().encode(raw);
      try {
        const length = Object.getOwnPropertyDescriptor(ArrayBuffer.prototype, 'byteLength').get.call(raw);
        return new Uint8Array(raw, 0, length);
      } catch (_) {
        throw new Error('不支持的工程文件格式，请重新导出 .epro2 或 .epcb2 文件。');
      }
    }

    async function encodeBoard(file) {
      return arrayBufferToBase64(await exportedFileBytes(file));
    }

    // Compare a ZIP's sorted member names, CRCs and sizes locally. Timestamps,
    // order, compression and THUMBNAIL/ previews can change between exports of an
    // identical PCB. The engine still owns the authoritative board token.
    function zipMemberIndex(bytes) {
      if (bytes.length < 22 || bytes[0] !== 80 || bytes[1] !== 75) return null;
      const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.length);
      const u32 = (at) => view.getUint32(at, true);
      const u16 = (at) => view.getUint16(at, true);
      let end = bytes.length - 22;
      const min = Math.max(0, end - 65535);
      while (end >= min && (u32(end) !== 0x06054b50 || end + 22 + u16(end + 20) !== bytes.length)) --end;
      if (end < min) return null;
      const count = u16(end + 10);
      const cdSize = u32(end + 12);
      const cdStart = u32(end + 16);
      let at = cdStart;
      if (count === 65535 || cdStart + cdSize > end) return null;
      const entries = [];
      const metadataFallback = [];
      const dec = typeof TextDecoder !== 'undefined' ? new TextDecoder('utf-8') : null;
      for (let i = 0; i < count; ++i) {
        if (at + 46 > cdStart + cdSize || u32(at) !== 0x02014b50) return null;
        const stop = at + 46 + u16(at + 28);
        if (stop > cdStart + cdSize || u32(at + 24) === 0xffffffff) return null;
        if (bytes[stop - 1] !== 47) {
          const nameBytes = bytes.subarray(at + 46, stop);
          const nameStr = dec ? dec.decode(nameBytes) : String.fromCharCode.apply(null, nameBytes);
          const normName = nameStr.replace(/\\/g, '/').replace(/^\/+/, '').toLowerCase();
          if (!normName.startsWith('thumbnail/')) {
            const item = [Array.from(nameBytes).join('.'), u32(at + 16), u32(at + 24)];
            if (normName === 'project.json' || normName.endsWith('/project.json')) {
              metadataFallback.push(item);
            } else {
              entries.push(item);
            }
          }
        }
        at = stop + u16(at + 30) + u16(at + 32);
      }
      if (at !== cdStart + cdSize) return null;
      const indexed = entries.length > 0 ? entries : metadataFallback;
      indexed.sort((a, b) => (a[0] < b[0] ? -1 : (a[0] > b[0] ? 1 : 0)));
      return new TextEncoder().encode(JSON.stringify(indexed));
    }

    async function canvasSignature(file) {
      const bytes = await exportedFileBytes(file);
      if (!bytes?.length) throw new Error('未读取到当前 PCB 内容。');
      const data = zipMemberIndex(bytes) || bytes;
      if (typeof crypto !== 'undefined' && crypto?.subtle) {
        const digest = await crypto.subtle.digest('SHA-256', data);
        return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
      }
      let hash = 2166136261;
      for (let i = 0; i < data.length; ++i) hash = Math.imul(hash ^ data[i], 16777619);
      return data.length + '-' + (hash >>> 0);
    }

    function canonicalJsonValue(val, native = false) {
      if (val === null || typeof val !== 'object') return JSON.stringify(val);
      if (Array.isArray(val)) return '[' + val.map((item) => canonicalJsonValue(item, native)).join(',') + ']';
      const keys = Object.keys(val).filter((k) => native || !VOLATILE_EPCB_KEYS.has(k)).sort();
      return '{' + keys.map((k) => JSON.stringify(k) + ':' + canonicalJsonValue(val[k], native)).join(',') + '}';
    }

    function fillCoordinate(val) {
      return Array.isArray(val)
        ? val.map(fillCoordinate)
        : (typeof val === 'number' ? Number(val.toFixed(6)) : val);
    }

    function sanitizeNativeRecordPair(kind, header, payload) {
      delete header.ticket;
      delete header.firstTicket;
      const fills = kind === 'POURED'
        ? payload?.pourFill
        : (kind === 'LAYER_FILL' ? payload?.fill : null);
      if (Array.isArray(fills)) {
        for (const fill of fills) {
          if (!Array.isArray(fill?.path)) continue;
          if (/^[0-9a-f]{16}$/i.test(fill.id)) delete fill.id;
          fill.path = fillCoordinate(fill.path);
        }
      }
      // getDocumentSource() can issue a new client ID and version on every read.
      // Only DOCHEAD owns these session fields. Keep uuid, docType and PCB data.
      if (kind === 'DOCHEAD' && payload && typeof payload === 'object') {
        delete payload.client;
        delete payload.version;
        delete payload.editVersion;
      }
      for (const key of VOLATILE_HEADER_KEYS) {
        delete header[key];
        if ((kind === 'DOCHEAD' || kind === 'META' || kind === 'HEAD') && payload && typeof payload === 'object') {
          delete payload[key];
        }
      }
    }

    function canonicalizeEditorJsonl(text, records = false) {
      const lines = text.split('\n').map((l) => l.trim()).filter(Boolean);
      if (lines.length === 0) return null;
      const out = [];
      let native = false;
      let keyed = true;
      const ids = new Set();
      for (let i = 0; i < lines.length; i += 1) {
        const line = lines[i];
        if (line[0] !== '[' && line[0] !== '{') return null;
        // getDocumentSource() may omit the final record's trailing pipe.
        if (line[0] === '{' && line.includes('||') && (line.endsWith('|') || i === lines.length - 1)) {
          const sep = line.indexOf('||');
          if (sep < 1) return null;
          try {
            const header = JSON.parse(line.slice(0, sep));
            if (typeof header?.type !== 'string') return null;
            native = true;
            const kind = header.type.toUpperCase();
            if (VOLATILE_NATIVE_TYPES.has(kind)) continue;
            const raw = line.slice(sep + 2).trim().replace(/\|$/, '');
            const payload = raw ? JSON.parse(raw) : null;
            const key = JSON.stringify([kind, header.id]);
            if (out.length === 0) {
              keyed = kind === 'DOCHEAD' && payload?.docType === 'PCB' && Boolean(payload.uuid);
            } else if (kind === 'DOCHEAD' || typeof header.id !== 'string' || ids.has(key)) {
              keyed = false;
            }
            ids.add(key);
            sanitizeNativeRecordPair(kind, header, payload);
            out.push(canonicalJsonValue([header, payload], true));
            continue;
          } catch (_) {
            return null;
          }
        }
        keyed = false;
        let parsed;
        try {
          parsed = JSON.parse(line);
        } catch (_) {
          return null;
        }
        if (Array.isArray(parsed) && typeof parsed[0] === 'string' && VOLATILE_EPCB_RECORDS.has(parsed[0].toUpperCase())) {
          continue;
        }
        out.push(canonicalJsonValue(parsed));
      }
      if (!out.length) return null;
      if (records) return { lines: out, unordered: !native || keyed };
      if (!native || keyed) out.sort();
      return out.join('\n');
    }

    function canonicalizeSingleLine(line, isLastLine) {
      if (!line || (line[0] !== '[' && line[0] !== '{')) return null;
      if (line[0] === '{' && line.includes('||') && (line.endsWith('|') || isLastLine)) {
        const sep = line.indexOf('||');
        if (sep < 1) return null;
        try {
          const header = JSON.parse(line.slice(0, sep));
          if (typeof header?.type !== 'string') return null;
          const kind = header.type.toUpperCase();
          if (VOLATILE_NATIVE_TYPES.has(kind)) return '';
          const raw = line.slice(sep + 2).trim().replace(/\|$/, '');
          const payload = raw ? JSON.parse(raw) : null;
          sanitizeNativeRecordPair(kind, header, payload);
          return canonicalJsonValue([header, payload], true);
        } catch (_) {
          return null;
        }
      }
      try {
        const parsed = JSON.parse(line);
        if (Array.isArray(parsed) && typeof parsed[0] === 'string' && VOLATILE_EPCB_RECORDS.has(parsed[0].toUpperCase())) {
          return '';
        }
        return canonicalJsonValue(parsed);
      } catch (_) {
        return null;
      }
    }

    function nextNonVolatileLine(text, cursor) {
      const len = text.length;
      while (cursor < len) {
        let nl = text.indexOf('\n', cursor);
        const isLast = nl < 0;
        if (nl < 0) nl = len;
        let start = cursor;
        let end = nl;
        if (end > start && text.charCodeAt(end - 1) === 13) end -= 1;
        while (start < end && (text.charCodeAt(start) === 32 || text.charCodeAt(start) === 9)) start += 1;
        while (end > start && (text.charCodeAt(end - 1) === 32 || text.charCodeAt(end - 1) === 9)) end -= 1;
        cursor = isLast ? len : nl + 1;
        if (start >= end) continue;
        const line = text.slice(start, end);
        if (line[0] === '{' && line.indexOf('||') > 0) {
          const m = /^\{\s*"type"\s*:\s*"([A-Za-z_]+)"/.exec(line);
          if (m && VOLATILE_NATIVE_TYPES.has(m[1].toUpperCase())) continue;
        } else if (line[0] === '[') {
          const m = /^\[\s*"([A-Za-z_]+)"/.exec(line);
          if (m && VOLATILE_EPCB_RECORDS.has(m[1].toUpperCase())) continue;
        }
        return { line, next: cursor, isLast };
      }
      return null;
    }

    function sameEditorSourceStreamingStep(a, b, cursorState, maxChars) {
      let ca = cursorState.ca;
      let cb = cursorState.cb;
      let compared = cursorState.compared;
      const startCa = ca;
      const startCb = cb;
      while (true) {
        const ra = nextNonVolatileLine(a, ca);
        const rb = nextNonVolatileLine(b, cb);
        if (!ra && !rb) {
          cursorState.ca = ca;
          cursorState.cb = cb;
          cursorState.compared = compared;
          return { done: true, result: compared > 0 };
        }
        if (!ra || !rb) {
          cursorState.ca = ca;
          cursorState.cb = cb;
          cursorState.compared = compared;
          return { done: true, result: false };
        }
        ca = ra.next;
        cb = rb.next;
        compared += 1;
        if (ra.line !== rb.line) {
          const la = ra.line.endsWith('|') ? ra.line.slice(0, -1) : ra.line;
          const lb = rb.line.endsWith('|') ? rb.line.slice(0, -1) : rb.line;
          if (!(la === lb && ra.line[0] === '{' && ra.line.includes('||'))) {
            const fa = canonicalizeSingleLine(ra.line, ra.isLast);
            if (fa === null) return { done: true, result: false };
            const fb = canonicalizeSingleLine(rb.line, rb.isLast);
            if (fb === null) return { done: true, result: false };
            if (fa !== fb) return { done: true, result: null };
          }
        }
        if (maxChars > 0 && ((ca - startCa) >= maxChars || (cb - startCb) >= maxChars)) {
          cursorState.ca = ca;
          cursorState.cb = cb;
          cursorState.compared = compared;
          return { done: false, result: null };
        }
      }
    }

    function sameEditorSourceStreaming(a, b) {
      return sameEditorSourceStreamingStep(a, b, { ca: 0, cb: 0, compared: 0 }, 0).result;
    }

    function sameEditorSource(a, b, opts) {
      if (a === b) return true;
      if (typeof a !== 'string' || typeof b !== 'string') return false;
      const aHasCr = a.indexOf('\r') >= 0;
      const bHasCr = b.indexOf('\r') >= 0;
      const na = aHasCr ? a.replace(/\r\n/g, '\n').trimEnd() : a.trimEnd();
      const nb = bHasCr ? b.replace(/\r\n/g, '\n').trimEnd() : b.trimEnd();
      if (na === nb) return true;
      // Fast O(N) streaming check avoids JSON.parse on identical geometry lines
      // and never allocates or sorts multi-MB arrays when lines match in order.
      const streamMatch = sameEditorSourceStreaming(na, nb);
      if (streamMatch === true) return true;
      if (streamMatch === false) return false;
      // Avoid synchronous multi-MB JSON.parse + full sort on the shared EasyEDA main thread.
      const limit = (opts && typeof opts.largeCanonicalLimitBytes === 'number')
        ? opts.largeCanonicalLimitBytes
        : LARGE_CANONICAL_LIMIT_BYTES;
      if (Math.max(na.length, nb.length) > limit) {
        return false;
      }
      const ca = canonicalizeEditorJsonl(na, true);
      const cb = canonicalizeEditorJsonl(nb, true);
      if (!ca || !cb || typeof ca === 'string' || typeof cb === 'string' || ca.lines.length !== cb.lines.length) return false;
      if (!ca.unordered || !cb.unordered) {
        return ca.lines.every((line, i) => line === cb.lines[i]);
      }
      // Hash by the complete canonical line. Map resolves collisions by exact
      // equality and counts duplicate records, including repeated geometry.
      const counts = new Map();
      for (const line of ca.lines) counts.set(line, (counts.get(line) || 0) + 1);
      for (const line of cb.lines) {
        const n = counts.get(line);
        if (!n) return false;
        if (n === 1) counts.delete(line);
        else counts.set(line, n - 1);
      }
      return counts.size === 0;
    }

    const VALID_LEASE_MODES = new Set([
      'online', 'busy', 'local', 'remote', 'offline', 'closed',
    ]);

    function encodePanelLease(frame) {
      const clientId = String(frame?.clientId || '').trim();
      const mode = String(frame?.mode || '').trim();
      if (!clientId || !VALID_LEASE_MODES.has(mode)) {
        throw new Error('INVALID_PANEL_LEASE_FRAME');
      }
      const leaseMs = Number.isFinite(frame?.leaseMs) && frame.leaseMs > 0
        ? Math.round(frame.leaseMs)
        : (mode === 'busy' ? LEASE_BUSY_TTL_MS : (mode === 'online' ? LEASE_ACTIVE_TTL_MS : 0));
      const seq = Number.isInteger(frame?.seq) && frame.seq > 0 ? frame.seq : 0;
      const payload = {
        v: LEASE_PROTOCOL_VERSION,
        clientId,
        mode,
        leaseMs,
        seq,
      };
      if (typeof frame?.documentUuid === 'string' && frame.documentUuid) {
        payload.documentUuid = frame.documentUuid;
      }
      if (typeof frame?.projectUuid === 'string' && frame.projectUuid) {
        payload.projectUuid = frame.projectUuid;
      }
      return LEASE_PREFIX + JSON.stringify(payload);
    }

    function decodePanelLease(raw) {
      if (typeof raw !== 'string' || !raw) return null;
      if (raw.startsWith(LEASE_PREFIX)) {
        try {
          const parsed = JSON.parse(raw.slice(LEASE_PREFIX.length));
          if (!parsed || typeof parsed !== 'object' || parsed.v !== LEASE_PROTOCOL_VERSION) return null;
          const clientId = typeof parsed.clientId === 'string' ? parsed.clientId.trim() : '';
          const mode = typeof parsed.mode === 'string' ? parsed.mode.trim() : '';
          if (!clientId || !VALID_LEASE_MODES.has(mode)) return null;
          const leaseMs = Number.isFinite(parsed.leaseMs) && parsed.leaseMs > 0
            ? Math.round(parsed.leaseMs)
            : (mode === 'busy' ? LEASE_BUSY_TTL_MS : (mode === 'online' ? LEASE_ACTIVE_TTL_MS : 0));
          const seq = Number.isInteger(parsed.seq) && parsed.seq > 0 ? parsed.seq : 0;
          return {
            v: LEASE_PROTOCOL_VERSION,
            clientId,
            mode,
            leaseMs,
            seq,
            documentUuid: typeof parsed.documentUuid === 'string' ? parsed.documentUuid : '',
            projectUuid: typeof parsed.projectUuid === 'string' ? parsed.projectUuid : '',
          };
        } catch (_) {
          return null;
        }
      }
      if (raw.startsWith('remote:')) {
        const clientId = raw.slice(7).trim();
        return clientId ? { v: LEASE_PROTOCOL_VERSION, clientId, mode: 'remote', leaseMs: 0, seq: 0, documentUuid: '', projectUuid: '' } : null;
      }
      if (raw.startsWith('local:')) {
        const clientId = raw.slice(6).trim();
        return clientId ? { v: LEASE_PROTOCOL_VERSION, clientId, mode: 'local', leaseMs: 0, seq: 0, documentUuid: '', projectUuid: '' } : null;
      }
      if (raw === 'online') {
        return {
          v: LEASE_PROTOCOL_VERSION,
          clientId: LEGACY_ONLINE_CLIENT_ID,
          mode: 'online',
          leaseMs: LEASE_ACTIVE_TTL_MS,
          seq: 0,
          documentUuid: '',
          projectUuid: '',
        };
      }
      if (raw === 'offline') {
        return {
          v: LEASE_PROTOCOL_VERSION,
          clientId: LEGACY_ONLINE_CLIENT_ID,
          mode: 'offline',
          leaseMs: 0,
          seq: 0,
          documentUuid: '',
          projectUuid: '',
        };
      }
      return null;
    }

    function createHostLeaseCoordinator(options = {}) {
      const clock = typeof options.clock === 'function' ? options.clock : () => Date.now();
      const remotePanels = new Set();
      const localLeases = new Map();
      const lastSeqByClient = new Map();
      let busSeen = false;
      let panelOpened = false;
      let openGraceUntil = 0;

      function pruneExpired(now) {
        for (const [cid, entry] of localLeases) {
          if (entry.expiresAt <= now) {
            localLeases.delete(cid);
          }
        }
      }

      function receive(rawMessage) {
        const frame = decodePanelLease(rawMessage);
        if (!frame) return false;
        busSeen = true;
        const prevSeq = lastSeqByClient.get(frame.clientId) || 0;
        if (frame.seq > 0) {
          if (frame.seq <= prevSeq) return false;
          lastSeqByClient.set(frame.clientId, frame.seq);
        }
        const now = clock();
        if (frame.mode === 'remote') {
          remotePanels.add(frame.clientId);
          localLeases.delete(frame.clientId);
          return true;
        }
        if (frame.mode === 'local') {
          remotePanels.delete(frame.clientId);
          localLeases.delete(frame.clientId);
          return true;
        }
        if (frame.mode === 'online' || frame.mode === 'busy') {
          remotePanels.delete(frame.clientId);
          const ttl = frame.leaseMs > 0
            ? frame.leaseMs
            : (frame.mode === 'busy' ? LEASE_BUSY_TTL_MS : LEASE_ACTIVE_TTL_MS);
          localLeases.set(frame.clientId, {
            mode: frame.mode,
            expiresAt: now + ttl,
            documentUuid: frame.documentUuid,
            projectUuid: frame.projectUuid,
          });
          return true;
        }
        if (frame.mode === 'offline') {
          localLeases.delete(frame.clientId);
          return true;
        }
        if (frame.mode === 'closed') {
          localLeases.delete(frame.clientId);
          remotePanels.delete(frame.clientId);
          lastSeqByClient.delete(frame.clientId);
          return true;
        }
        return false;
      }

      function notePanelOpened() {
        panelOpened = true;
        openGraceUntil = clock() + LEASE_OPEN_GRACE_MS;
      }

      function notePanelClosed() {
        panelOpened = false;
        openGraceUntil = 0;
        localLeases.clear();
      }

      function hasRemotePanel() {
        return remotePanels.size > 0;
      }

      function hasActiveLocalLease(now = clock()) {
        pruneExpired(now);
        return localLeases.size > 0;
      }

      function shouldSuspendHost(now = clock()) {
        if (remotePanels.size > 0) return true;
        if (hasActiveLocalLease(now)) return true;
        // Without the message bus we cannot distinguish a session-only remote
        // connection from a suspended local panel. Wait for the panel to close.
        if (panelOpened && (!busSeen || now < openGraceUntil)) return true;
        return false;
      }

      function reset() {
        remotePanels.clear();
        localLeases.clear();
        lastSeqByClient.clear();
        busSeen = false;
        panelOpened = false;
        openGraceUntil = 0;
      }

      function snapshot(now = clock()) {
        pruneExpired(now);
        return {
          busSeen,
          panelOpened,
          openGraceUntil,
          remoteClients: Array.from(remotePanels),
          activeLocalClients: Array.from(localLeases.keys()),
        };
      }

      return {
        receive,
        notePanelOpened,
        notePanelClosed,
        hasRemotePanel,
        hasActiveLocalLease,
        shouldSuspendHost,
        reset,
        snapshot,
      };
    }

    function createPanelLeasePublisher(options = {}) {
      const clientId = String(options.clientId || '').trim() || 'eprjphys-ui';
      const publishFn = typeof options.publish === 'function' ? options.publish : () => {};
      const renewMs = Number.isFinite(options.renewIntervalMs) && options.renewIntervalMs > 0
        ? Math.round(options.renewIntervalMs)
        : LEASE_RENEW_INTERVAL_MS;
      let seq = 0;
      const renewals = new Set();
      function stopRenewals() { for (const stop of renewals) stop(); }

      function emit(mode, leaseMs, ctx) {
        seq += 1;
        const msg = encodePanelLease({
          clientId,
          mode,
          leaseMs,
          seq,
          documentUuid: ctx?.documentUuid || ctx?.document_uuid || '',
          projectUuid: ctx?.projectUuid || ctx?.project_uuid || '',
        });
        try {
          publishFn(msg);
        } catch (_) {
          // Host message bus is optional in standalone browser previews.
        }
        return msg;
      }

      function claimOnline(ctx, customLeaseMs) {
        return emit('online', customLeaseMs || LEASE_ACTIVE_TTL_MS, ctx);
      }

      function claimTransientGrace(ctx) {
        return emit('online', LEASE_TRANSIENT_GRACE_MS, ctx);
      }

      function beginBusyCommand(ctx) {
        let timer = null;
        const stop = () => {
          renewals.delete(stop);
          if (timer !== null) { clearInterval(timer); timer = null; }
        };
        renewals.add(stop);
        emit('busy', LEASE_BUSY_TTL_MS, ctx);
        if (renewals.has(stop) && typeof setInterval === 'function') {
          timer = setInterval(() => {
            if (renewals.has(stop)) emit('busy', LEASE_BUSY_TTL_MS, ctx);
          }, renewMs);
          if (timer && typeof timer === 'object' && 'unref' in timer && typeof timer.unref === 'function') {
            timer.unref();
          }
        }
        return stop;
      }

      function notifyEndpointMode(isLoopback) {
        if (!isLoopback) stopRenewals();
        return emit(isLoopback ? 'local' : 'remote', 0, null);
      }

      function releaseOffline() {
        stopRenewals();
        return emit('offline', 0, null);
      }

      function releaseClosed() {
        stopRenewals();
        return emit('closed', 0, null);
      }

      return {
        claimOnline,
        claimTransientGrace,
        beginBusyCommand,
        notifyEndpointMode,
        releaseOffline,
        releaseClosed,
      };
    }

    function isLoopbackHostname(hostname) {
      const host = String(hostname || '').toLowerCase();
      return host === '127.0.0.1' || host === 'localhost' || host === '[::1]' || host === '::1';
    }

    function parseRawEndpointCandidate(rawUrl) {
      const trimmed = String(rawUrl || '').trim().replace(/\/+$/, '');
      if (!trimmed) return { empty: true, parsed: null };
      if (/\s/.test(trimmed)) return { empty: false, parsed: null };
      let candidate = trimmed;
      if (/^:?\d{1,5}$/.test(trimmed)) {
        const portNum = Number(trimmed.replace(/^:/, ''));
        if (!Number.isInteger(portNum) || portNum < 1 || portNum > 65535) return { empty: false, parsed: null };
        candidate = 'http://' + '127.0.0.1:' + portNum;
      } else if (!/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(trimmed)) {
        if (trimmed.includes('://')) return { empty: false, parsed: null };
        if (
          /^\[[^\]]+\](?::\d{1,5})?$/.test(trimmed) ||
          /^[a-zA-Z0-9.-]+:\d{1,5}$/.test(trimmed) ||
          /^(?:localhost|127\.0\.0\.1|0\.0\.0\.0)$/i.test(trimmed) ||
          /^[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+$/.test(trimmed)
        ) {
          candidate = 'http://' + trimmed;
        } else {
          return { empty: false, parsed: null };
        }
      }
      let parsed;
      try {
        parsed = new URL(candidate);
      } catch (_e) {
        return { empty: false, parsed: null };
      }
      if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return { empty: false, parsed: null };
      if (parsed.username || parsed.password) return { empty: false, parsed: null };
      if (!parsed.hostname) return { empty: false, parsed: null };
      if (parsed.pathname && parsed.pathname !== '/') return { empty: false, parsed: null };
      if (parsed.search || parsed.hash) return { empty: false, parsed: null };
      if (parsed.port) {
        const portNum = Number(parsed.port);
        if (!Number.isInteger(portNum) || portNum < 1 || portNum > 65535) return { empty: false, parsed: null };
      }
      if (parsed.hostname === '0.0.0.0') {
        parsed.hostname = '127.0.0.1';
      }
      return { empty: false, parsed };
    }

    function isBlockedPlainHttpRemoteUrl(rawUrl) {
      const res = parseRawEndpointCandidate(rawUrl);
      if (!res.parsed) return false;
      return res.parsed.protocol === 'http:' && !isLoopbackHostname(res.parsed.hostname);
    }

    function parseEngineEndpointUrl(rawUrl, defaultUrl = DEFAULT_BRIDGE_URL) {
      const res = parseRawEndpointCandidate(rawUrl);
      if (res.empty) return defaultUrl;
      if (!res.parsed) return null;
      if (res.parsed.protocol === 'http:' && !isLoopbackHostname(res.parsed.hostname)) {
        return null;
      }
      return res.parsed.origin;
    }

    function isLoopbackEndpointUrl(rawUrl, defaultUrl = DEFAULT_BRIDGE_URL) {
      const origin = parseEngineEndpointUrl(rawUrl, defaultUrl);
      if (!origin) return false;
      try {
        const parsed = new URL(origin);
        return isLoopbackHostname(parsed.hostname);
      } catch (_e) {
        return false;
      }
    }

    function resolveBuildChannel(channelToken, attestationFp, officialReleaseKeyId, baseVersion) {
      const rawChannel = typeof channelToken === 'string' ? channelToken : '';
      const rawFp = typeof attestationFp === 'string' ? attestationFp : '';
      const fp = rawFp.indexOf('__EPRJPHYS_') === 0 ? '' : rawFp;
      const keyId = typeof officialReleaseKeyId === 'string' && officialReleaseKeyId
        ? officialReleaseKeyId
        : OFFICIAL_RELEASE_KEY_ID;
      const isVerifiedRelease =
        rawChannel === 'release' &&
        fp.indexOf(keyId + ':') === 0;
      const isStoreBuild = isVerifiedRelease || rawChannel === 'store';
      const buildChannel = isVerifiedRelease
        ? 'release'
        : (rawChannel === 'store' ? 'store' : 'dev');
      const isDevBuild = !isVerifiedRelease;
      const versionStr = typeof baseVersion === 'string' ? baseVersion : '';
      const effectiveVersion = isDevBuild
        ? (versionStr.indexOf('-dev') >= 0 ? versionStr : versionStr + '-dev')
        : versionStr;
      return {
        attestationFp: fp,
        isVerifiedRelease,
        isStoreBuild,
        buildChannel,
        isDevBuild,
        effectiveVersion,
      };
    }

    function validateLoopbackOtaOrigin(rawUrl) {
      const makeErr = (message) => Object.assign(new Error(message), { code: 'OTA_ORIGIN_NOT_LOOPBACK' });
      if (typeof rawUrl !== 'string') {
        throw makeErr(
          'OTA origin must be a loopback HTTP URL (http://127.0.0.1 or http://localhost or http://[::1] with an optional port).',
        );
      }
      const trimmed = rawUrl.trim();
      const match = LOOPBACK_ORIGIN_RE.exec(trimmed);
      if (!match) {
        throw makeErr('Rejected non-loopback or malformed OTA origin: ' + trimmed);
      }
      if (match[1] !== undefined) {
        const port = Number(match[1]);
        if (!Number.isInteger(port) || port < 1 || port > 65535) {
          throw makeErr('OTA origin port must be within 1..65535: ' + match[1]);
        }
      }
      return trimmed.replace(/\/+$/, '');
    }

    function generateClientId(prefix = 'eprjphys-') {
      const safePrefix = typeof prefix === 'string' && prefix ? prefix : 'eprjphys-';
      let randHex = '';
      try {
        if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
          const arr = new Uint8Array(6);
          crypto.getRandomValues(arr);
          for (let i = 0; i < arr.length; i += 1) {
            randHex += arr[i].toString(16).padStart(2, '0');
          }
        }
      } catch (_e) {
        randHex = '';
      }
      if (!randHex) {
        randHex = Math.floor(Math.random() * 0xffffffffffff)
          .toString(16)
          .padStart(12, '0');
      }
      return safePrefix + randHex;
    }

    function normalizeDrcViolationItem(item) {
      if (!item || typeof item !== 'object') {
        return {
          rule: '',
          net: '',
          layer: '',
          message: String(item == null ? '' : item).slice(0, 500),
          x: undefined,
          y: undefined,
        };
      }
      const pos = item.position && typeof item.position === 'object' ? item.position : item;
      const rawX = pos ? pos.x : undefined;
      const rawY = pos ? pos.y : undefined;
      const x =
        rawX !== undefined && rawX !== null && rawX !== '' && typeof rawX !== 'boolean' && Number.isFinite(Number(rawX))
          ? Number(rawX)
          : undefined;
      const y =
        rawY !== undefined && rawY !== null && rawY !== '' && typeof rawY !== 'boolean' && Number.isFinite(Number(rawY))
          ? Number(rawY)
          : undefined;
      return {
        rule: String(item.rule || item.ruleName || item.type || item.category || item.errorType || item.name || ''),
        net: String(item.net || item.netName || ''),
        layer: String(item.layer || item.layerName || item.layerId || ''),
        message: String(item.message || item.description || item.title || '').slice(0, 500),
        x,
        y,
      };
    }

    function extractHostDrcSummary(raw) {
      if (raw === null || raw === undefined) {
        return { count: 0, incomplete: true, hasCount: false, items: null };
      }
      if (typeof raw === 'number') {
        if (!Number.isSafeInteger(raw) || raw < 0) {
          return { count: 0, incomplete: true, hasCount: false, items: null };
        }
        return { count: raw, incomplete: false, hasCount: true, items: null };
      }
      if (Array.isArray(raw)) {
        return { count: raw.length, incomplete: false, hasCount: true, items: raw };
      }
      if (typeof raw === 'object') {
        let incomplete = Boolean(
          raw.ok === false ||
          raw.complete === false ||
          raw.drcComplete === false ||
          raw.incomplete ||
          raw.drcIncomplete ||
          raw.cancelled ||
          raw.error ||
          raw.truncated ||
          raw.hasMore ||
          Number(raw.failedItems || 0) > 0 ||
          (raw.state != null && !['passed', 'failed'].includes(raw.state)),
        );
        const list = Array.isArray(raw.violations)
          ? raw.violations
          : Array.isArray(raw.errors)
            ? raw.errors
            : Array.isArray(raw.items)
              ? raw.items
              : Array.isArray(raw.list)
                ? raw.list
                : null;
        let explicitCount = null;
        for (let i = 0; i < DRC_COUNT_KEYS.length; i += 1) {
          const rawVal = raw[DRC_COUNT_KEYS[i]];
          if (rawVal !== undefined && rawVal !== null) {
            if (typeof rawVal !== 'number' || !Number.isSafeInteger(rawVal) || rawVal < 0) {
              incomplete = true;
            } else if (explicitCount === null) {
              explicitCount = rawVal;
            } else if (rawVal !== explicitCount) {
              incomplete = true;
              if (rawVal > explicitCount) explicitCount = rawVal;
            }
          }
        }
        if (list) {
          if (
            (raw.state === 'failed' && list.length === 0) ||
            (explicitCount !== null && explicitCount !== list.length)
          ) {
            incomplete = true;
          }
          return { count: list.length, incomplete, hasCount: true, items: list };
        }
        if (raw.result !== undefined) {
          const inner = extractHostDrcSummary(raw.result);
          return {
            count: inner.count,
            incomplete: Boolean(
              incomplete ||
              inner.incomplete ||
              (raw.state === 'failed' && inner.count === 0) ||
              (explicitCount !== null && explicitCount !== inner.count),
            ),
            hasCount: inner.hasCount,
            items: inner.items,
          };
        }
        if (explicitCount !== null) {
          if (raw.state === 'failed' && explicitCount === 0) {
            incomplete = true;
          }
          return { count: explicitCount, incomplete, hasCount: true, items: null };
        }
      }
      return { count: 0, incomplete: true, hasCount: false, items: null };
    }

    function normalizeHostDrcResult(raw) {
      const summary = extractHostDrcSummary(raw);
      const rawList = Array.isArray(summary.items) ? summary.items : [];
      const violations = rawList.slice(0, 50).map(normalizeDrcViolationItem);
      const count = Number.isSafeInteger(summary.count) && summary.count >= 0 ? summary.count : 0;
      const incomplete = Boolean(summary.incomplete);
      return {
        ok: !incomplete,
        count,
        incomplete,
        violations,
        source: 'eda_host_drc',
      };
    }

    async function probeActiveBoardContext(edaApi, options = {}) {
      const strict = Boolean(options && options.strict);
      if (strict) {
        if (!edaApi) return null;
        let doc;
        try { doc = await edaApi.dmt_SelectControl?.getCurrentDocumentInfo?.(); } catch (_) {}
        if (doc && !['3', 'pcb'].includes(String(doc.documentType).toLowerCase())) return null;
        let pcb;
        let project;
        try { pcb = await edaApi.dmt_Pcb?.getCurrentPcbInfo?.(); } catch (_) {}
        if (doc?.uuid && pcb?.uuid && doc.uuid !== pcb.uuid) return null;
        const document_uuid = doc?.uuid || pcb?.uuid;
        if (!document_uuid) return null;
        try { project = await edaApi.dmt_Project?.getCurrentProjectInfo?.(); } catch (_) {}
        const project_uuid = doc?.parentProjectUuid || pcb?.parentProjectUuid || project?.uuid;
        if (!project_uuid || [pcb?.parentProjectUuid, project?.uuid].some((id) => id && id !== project_uuid)) {
          return null;
        }
        return {
          document_uuid,
          project_uuid,
          board_name: pcb?.name || doc?.name || '',
          project_name: project?.friendlyName || project?.name || '',
        };
      }

      const ctx = {
        hasEda: Boolean(edaApi),
        projectUuid: null,
        projectName: '',
        documentUuid: null,
        boardName: '',
        hasOpenProject: false,
        hasOpenPcb: false,
        probedProject: false,
        probedPcb: false,
        activeDoc: null,
      };
      if (!ctx.hasEda) return ctx;
      const hasProjectApi = Boolean(edaApi.dmt_Project && typeof edaApi.dmt_Project.getCurrentProjectInfo === 'function');
      const hasPcbApi = Boolean(edaApi.dmt_Pcb && typeof edaApi.dmt_Pcb.getCurrentPcbInfo === 'function');
      if (hasProjectApi) ctx.probedProject = true;
      if (hasPcbApi) ctx.probedPcb = true;
      const [projRes, pcbRes] = await Promise.allSettled([
        hasProjectApi ? Promise.resolve().then(() => edaApi.dmt_Project.getCurrentProjectInfo()) : Promise.resolve(null),
        hasPcbApi ? Promise.resolve().then(() => edaApi.dmt_Pcb.getCurrentPcbInfo()) : Promise.resolve(null),
      ]);
      if (projRes.status === 'fulfilled') {
        const proj = projRes.value;
        if (proj && typeof proj === 'object') {
          if (typeof proj.uuid === 'string' && proj.uuid.trim()) {
            ctx.projectUuid = proj.uuid.trim();
            ctx.hasOpenProject = true;
          }
          const pName = proj.friendlyName || proj.name || proj.title || '';
          if (typeof pName === 'string' && pName.trim()) {
            ctx.projectName = pName.trim();
            ctx.hasOpenProject = true;
          }
        }
      }
      if (pcbRes.status === 'fulfilled') {
        const pcb = pcbRes.value;
        if (pcb && typeof pcb === 'object') {
          if (typeof pcb.uuid === 'string' && pcb.uuid.trim()) {
            ctx.documentUuid = pcb.uuid.trim();
            if (pcb.parentProjectUuid) ctx.projectUuid = String(pcb.parentProjectUuid).trim();
            ctx.hasOpenPcb = true;
            ctx.hasOpenProject = true;
          }
          const bName = pcb.name || pcb.title || pcb.friendlyName || '';
          if (typeof bName === 'string' && bName.trim()) {
            ctx.boardName = bName.trim();
            ctx.hasOpenPcb = true;
            ctx.hasOpenProject = true;
          }
        }
      }
      if (!ctx.documentUuid || !ctx.projectUuid) {
        try {
          if (edaApi.dmt_SelectControl && typeof edaApi.dmt_SelectControl.getCurrentDocumentInfo === 'function') {
            ctx.probedPcb = true;
            const doc = await edaApi.dmt_SelectControl.getCurrentDocumentInfo();
            if (doc && typeof doc === 'object' && (!ctx.documentUuid || ctx.documentUuid === doc.uuid)) {
              ctx.activeDoc = doc;
              if (typeof doc.parentProjectUuid === 'string' && doc.parentProjectUuid) {
                ctx.projectUuid = doc.parentProjectUuid;
                ctx.hasOpenProject = true;
              }
              if (typeof doc.uuid === 'string' && doc.uuid.trim()) {
                ctx.documentUuid = doc.uuid.trim();
              }
              const dName = doc.name || doc.title || '';
              if (!ctx.boardName && typeof dName === 'string' && dName.trim()) {
                ctx.boardName = dName.trim();
              }
              if (doc.documentType === 3 || String(doc.documentType || '').toLowerCase().includes('pcb')) {
                ctx.hasOpenPcb = true;
                ctx.hasOpenProject = true;
              } else if (
                doc.documentType === 1 ||
                doc.documentType === 2 ||
                String(doc.documentType || '').toLowerCase().includes('sch')
              ) {
                ctx.hasOpenProject = true;
              }
            }
          }
        } catch (_eDoc) {
          // Host API optional
        }
      }
      return ctx;
    }

    return {
      PANEL_PRESENCE_TOPIC,
      BRIDGE_TOKEN_TOPIC,
      BRIDGE_TOKEN_HEADER,
      LEASE_PREFIX,
      LEASE_PROTOCOL_VERSION,
      LEASE_ACTIVE_TTL_MS,
      LEASE_BUSY_TTL_MS,
      LEASE_RENEW_INTERVAL_MS,
      LEASE_TRANSIENT_GRACE_MS,
      LEASE_OPEN_GRACE_MS,
      LARGE_CANONICAL_LIMIT_BYTES,
      DEFAULT_BRIDGE_URL,
      OFFICIAL_RELEASE_KEY_ID,
      EXPORT_EXT_RE,
      packJsonEnvelope,
      unpackJsonEnvelope,
      sanitizeExportBaseName,
      arrayBufferToBase64,
      exportedFileBytes,
      encodeBoard,
      zipMemberIndex,
      canvasSignature,
      canonicalizeEditorJsonl,
      sameEditorSourceStreamingStep,
      sameEditorSource,
      encodePanelLease,
      decodePanelLease,
      createHostLeaseCoordinator,
      createPanelLeasePublisher,
      isLoopbackHostname,
      parseRawEndpointCandidate,
      isBlockedPlainHttpRemoteUrl,
      parseEngineEndpointUrl,
      isLoopbackEndpointUrl,
      resolveBuildChannel,
      validateLoopbackOtaOrigin,
      generateClientId,
      normalizeHostDrcResult,
      probeActiveBoardContext,
      createBridgeProtocol,
    };
  }
  const BridgeProtocol = createBridgeProtocol();
  const BoardLoadWorker = (() => {
    const BASE64_WORKER_THRESHOLD_BYTES = 64 * 1024;
    const SOURCE_WORKER_THRESHOLD_CHARS = 64 * 1024;
    // Multiple of 12288 (and therefore 3) so intermediate base64 chunks never emit '=' padding.
    const FALLBACK_BASE64_SLICE_BYTES = 12288 * 128;
    const FALLBACK_SOURCE_CHUNK_CHARS = 1024 * 1024;
    const WORKER_STARTUP_TIMEOUT_MS = 5000;

    function getProtocol() {
      if (typeof BridgeProtocol !== 'undefined' && BridgeProtocol) return BridgeProtocol;
      if (typeof globalThis !== 'undefined' && /** @type {any} */ (globalThis).BridgeProtocol) {
        return /** @type {any} */ (globalThis).BridgeProtocol;
      }
      return null;
    }

    function boot(port, createProtocol) {
      const protocol = createProtocol();
      port.onmessage = ({ data }) => {
        try {
          if (data && data.op === 'base64') {
            const result = protocol.arrayBufferToBase64(data.bytes);
            port.postMessage({ ok: true, result });
          } else if (data && data.op === 'sameEditorSource') {
            const result = protocol.sameEditorSource(data.a, data.b, { largeCanonicalLimitBytes: Infinity });
            port.postMessage({ ok: true, result });
          } else {
            port.postMessage({ ok: false, error: 'Unsupported worker operation' });
          }
        } catch (err) {
          port.postMessage({ ok: false, error: err?.message || String(err) });
        }
      };
      port.postMessage({ ready: true });
    }

    async function runInWorker(job) {
      const protocol = getProtocol();
      if (!protocol || typeof protocol.createBridgeProtocol !== 'function') return null;
      if (typeof Worker !== 'function' || typeof Blob !== 'function' ||
          typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
        return null;
      }
      let worker;
      let url;
      let startup;
      try {
        try {
          const source = '(' + boot + ')(self,' + protocol.createBridgeProtocol + ');';
          url = URL.createObjectURL(new Blob([source], { type: 'text/javascript' }));
          worker = new Worker(url);
        } catch (_unavailable) {
          return null;
        }
        return await new Promise((resolve) => {
          let settled = false;
          const finish = (value) => {
            if (settled) return;
            settled = true;
            resolve(value);
          };
          startup = setTimeout(() => finish(null), WORKER_STARTUP_TIMEOUT_MS);
          worker.onerror = (event) => {
            if (event && typeof event.preventDefault === 'function') event.preventDefault();
            finish(null);
          };
          worker.onmessageerror = () => finish(null);
          worker.onmessage = ({ data }) => {
            if (data && data.ready) {
              clearTimeout(startup);
              try {
                worker.postMessage(job);
              } catch (_notCloneable) {
                finish(null);
              }
            } else if (data && data.ok === true) {
              finish({ ok: true, result: data.result });
            } else {
              finish(null);
            }
          };
        });
      } finally {
        clearTimeout(startup);
        worker?.terminate();
        if (url) {
          try { URL.revokeObjectURL(url); } catch (_) {}
        }
      }
    }

    function toUint8Array(buffer) {
      if (ArrayBuffer.isView(buffer)) {
        return new Uint8Array(buffer.buffer, buffer.byteOffset, buffer.byteLength);
      }
      return new Uint8Array(buffer);
    }

    async function encodeBase64ChunkedFallback(bytes, protocol) {
      if (bytes.length <= FALLBACK_BASE64_SLICE_BYTES) {
        return protocol.arrayBufferToBase64(bytes);
      }
      const parts = [];
      for (let i = 0; i < bytes.length; i += FALLBACK_BASE64_SLICE_BYTES) {
        if (i > 0) await new Promise((resolve) => setTimeout(resolve, 0));
        const slice = bytes.subarray(i, Math.min(i + FALLBACK_BASE64_SLICE_BYTES, bytes.length));
        parts.push(protocol.arrayBufferToBase64(slice));
      }
      return parts.join('');
    }

    async function encodeBase64(buffer, opts) {
      const protocol = getProtocol();
      if (!protocol) throw new Error('BridgeProtocol is unavailable');
      const bytes = toUint8Array(buffer);
      const threshold = opts && typeof opts.thresholdBytes === 'number'
        ? opts.thresholdBytes
        : BASE64_WORKER_THRESHOLD_BYTES;
      if (bytes.length < threshold) {
        return protocol.arrayBufferToBase64(bytes);
      }
      const workerRes = await runInWorker({ op: 'base64', bytes });
      if (workerRes && workerRes.ok) {
        return workerRes.result;
      }
      return encodeBase64ChunkedFallback(bytes, protocol);
    }

    async function sameEditorSourceChunkedFallback(a, b, protocol, opts) {
      await new Promise((resolve) => setTimeout(resolve, 0));
      if (typeof protocol.sameEditorSourceStreamingStep !== 'function') {
        return protocol.sameEditorSource(a, b);
      }
      const na = a.trimEnd();
      const nb = b.trimEnd();
      if (na === nb) return true;
      const chunkChars = opts && typeof opts.chunkChars === 'number' && opts.chunkChars > 0
        ? opts.chunkChars
        : FALLBACK_SOURCE_CHUNK_CHARS;
      const state = { ca: 0, cb: 0, compared: 0 };
      let step = protocol.sameEditorSourceStreamingStep(na, nb, state, chunkChars);
      while (!step.done) {
        await new Promise((resolve) => setTimeout(resolve, 0));
        step = protocol.sameEditorSourceStreamingStep(na, nb, state, chunkChars);
      }
      if (step.result === true) return true;
      if (step.result === false) return false;
      const limit = typeof protocol.LARGE_CANONICAL_LIMIT_BYTES === 'number'
        ? protocol.LARGE_CANONICAL_LIMIT_BYTES
        : 2 * 1024 * 1024;
      if (Math.max(na.length, nb.length) > limit) {
        return false;
      }
      await new Promise((resolve) => setTimeout(resolve, 0));
      return protocol.sameEditorSource(a, b);
    }

    async function sameEditorSource(a, b, opts) {
      const protocol = getProtocol();
      if (!protocol) return a === b;
      if (a === b) return true;
      if (typeof a !== 'string' || typeof b !== 'string') return false;
      const threshold = opts && typeof opts.thresholdChars === 'number'
        ? opts.thresholdChars
        : SOURCE_WORKER_THRESHOLD_CHARS;
      if (Math.max(a.length, b.length) < threshold) {
        return protocol.sameEditorSource(a, b);
      }
      const workerRes = await runInWorker({ op: 'sameEditorSource', a, b });
      if (workerRes && workerRes.ok) {
        return Boolean(workerRes.result);
      }
      return sameEditorSourceChunkedFallback(a, b, protocol, opts);
    }

    return {
      BASE64_WORKER_THRESHOLD_BYTES,
      SOURCE_WORKER_THRESHOLD_CHARS,
      FALLBACK_SOURCE_CHUNK_CHARS,
      encodeBase64,
      sameEditorSource,
    };
  })();

  const EXTENSION_VERSION = '__EPRJPHYS_VERSION__';
  const OFFICIAL_RELEASE_KEY_ID = BridgeProtocol.OFFICIAL_RELEASE_KEY_ID;
  const DEFAULT_BRIDGE_URL = BridgeProtocol.DEFAULT_BRIDGE_URL;
  const BRIDGE_URL_STORAGE_KEY = 'eprjphys_bridge_url';
  const BRIDGE_URL_REMEMBER_REMOTE_KEY = 'eprjphys_bridge_url_remember_remote';
  const BUILD_STAMP_TOKEN = '__EPRJPHYS_BUILD_STAMP__';
  const BUILD_STAMP =
    BUILD_STAMP_TOKEN.indexOf('__EPRJPHYS_') === 0 ? 'source' : BUILD_STAMP_TOKEN;
  const DIST_SEAL_TOKEN = '__EPRJPHYS_DIST_SEAL__';
  const DIST_SEAL =
    DIST_SEAL_TOKEN.indexOf('__EPRJPHYS_') === 0 ? '' : DIST_SEAL_TOKEN;
  /** @type {string} */
  const BUILD_CHANNEL_TOKEN = '__EPRJPHYS_BUILD_CHANNEL__';
  const ATTESTATION_FP_TOKEN = '__EPRJPHYS_ATTESTATION_FP__';
  const BUILD_META = BridgeProtocol.resolveBuildChannel(
    BUILD_CHANNEL_TOKEN,
    ATTESTATION_FP_TOKEN,
    OFFICIAL_RELEASE_KEY_ID,
    EXTENSION_VERSION,
  );
  const ATTESTATION_FP = BUILD_META.attestationFp;
  const IS_VERIFIED_RELEASE = BUILD_META.isVerifiedRelease;
  const IS_STORE_BUILD = BUILD_META.isStoreBuild;
  const BUILD_CHANNEL = BUILD_META.buildChannel;
  const IS_DEV_BUILD = BUILD_META.isDevBuild;
  const EFFECTIVE_VERSION = BUILD_META.effectiveVersion;

  function validateEngineEndpointUrl(rawUrl) {
    if (typeof rawUrl !== 'string') return null;
    return BridgeProtocol.parseEngineEndpointUrl(rawUrl, DEFAULT_BRIDGE_URL);
  }

  function isLoopbackEndpointUrl(rawUrl) {
    if (typeof rawUrl !== 'string') return false;
    return BridgeProtocol.isLoopbackEndpointUrl(rawUrl, DEFAULT_BRIDGE_URL);
  }

  function getSavedBridgeUrl() {
    try {
      if (typeof window !== 'undefined' && window.localStorage) {
        const saved = String(window.localStorage.getItem(BRIDGE_URL_STORAGE_KEY) || '')
          .trim()
          .replace(/\/+$/, '');
        const valid = saved ? validateEngineEndpointUrl(saved) : null;
        if (valid && isLoopbackEndpointUrl(valid)) {
          return valid;
        }
        if (saved) {
          const remembered = String(
            window.localStorage.getItem(BRIDGE_URL_REMEMBER_REMOTE_KEY) || '',
          )
            .trim()
            .replace(/\/+$/, '');
          const validRemembered = remembered ? validateEngineEndpointUrl(remembered) : null;
          if (valid && validRemembered && valid === validRemembered) {
            // The host cannot serve a remote workbench. Never substitute a local daemon.
            return null;
          }
          // Never silently restore non-loopback endpoints from previous sessions.
          window.localStorage.removeItem(BRIDGE_URL_STORAGE_KEY);
          window.localStorage.removeItem(BRIDGE_URL_REMEMBER_REMOTE_KEY);
        }
      }
    } catch (err) {
      recordHostDiagnostic('storage', 'getSavedBridgeUrl', err);
    }
    return DEFAULT_BRIDGE_URL;
  }

  function generateClientId() {
    return BridgeProtocol.generateClientId('eprjphys-ext-');
  }

  const CLIENT_ID = generateClientId();

  function validateLoopbackOtaOrigin(rawUrl) {
    return BridgeProtocol.validateLoopbackOtaOrigin(rawUrl);
  }

  function packJsonEnvelope(key, payload, statusOnly) {
    return BridgeProtocol.packJsonEnvelope(key, payload, statusOnly);
  }

  /**
   * @param {any} raw
   * @param {...string} keys
   */
  function unpackJsonEnvelope(raw, ...keys) {
    return BridgeProtocol.unpackJsonEnvelope(raw, ...keys);
  }

  async function readDocumentUuid() {
    if (typeof eda === 'undefined' || !eda) {
      return null;
    }
    try {
      if (eda.dmt_Pcb && typeof eda.dmt_Pcb.getCurrentPcbInfo === 'function') {
        const info = await eda.dmt_Pcb.getCurrentPcbInfo();
        if (info && typeof info.uuid === 'string' && info.uuid) {
          return info.uuid;
        }
      }
    } catch (_e) {
      // Ignore host API unavailability.
    }
    try {
      if (
        eda.dmt_SelectControl &&
        typeof eda.dmt_SelectControl.getCurrentDocumentInfo === 'function'
      ) {
        const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
        if (doc && typeof doc.uuid === 'string' && doc.uuid) {
          return doc.uuid;
        }
      }
    } catch (_e2) {
      // Ignore host API unavailability.
    }
    return null;
  }

  async function getClientIdentity() {
    const documentUuid = await readDocumentUuid();
    return {
      clientId: CLIENT_ID,
      version: EFFECTIVE_VERSION,
      baseVersion: EXTENSION_VERSION,
      buildStamp: BUILD_STAMP,
      buildChannel: BUILD_CHANNEL,
      isDev: IS_DEV_BUILD,
      attestationFp: ATTESTATION_FP,
      keyId: OFFICIAL_RELEASE_KEY_ID,
      distSeal: DIST_SEAL,
      documentUuid,
    };
  }

  function getBuildInfo() {
    return {
      version: EFFECTIVE_VERSION,
      baseVersion: EXTENSION_VERSION,
      buildStamp: BUILD_STAMP,
      buildChannel: BUILD_CHANNEL,
      isDev: IS_DEV_BUILD,
      attestationFp: ATTESTATION_FP,
      keyId: OFFICIAL_RELEASE_KEY_ID,
      distSeal: DIST_SEAL,
      clientId: CLIENT_ID,
    };
  }

  async function buildIdentityHeaders() {
    const ident = await getClientIdentity();
    const headers = {
      'X-EprjPhys-Client-Id': ident.clientId,
      'X-EprjPhys-Build-Stamp': ident.buildStamp,
    };
    if (ident.documentUuid) {
      headers['X-EprjPhys-Document-Uuid'] = ident.documentUuid;
    }
    return { ident, headers };
  }

  async function parseResponseJson(resp) {
    if (!resp) {
      throw new Error('求解器引擎返回空响应（请启动求解器引擎或检查求解器引擎端口）');
    }
    if (typeof resp === 'string') {
      try {
        return JSON.parse(resp);
      } catch (_e) {
        throw new Error('求解器引擎返回非 JSON 内容: ' + resp.slice(0, 140));
      }
    }
    if (typeof resp.text === 'function') {
      const txt = await resp.text();
      if (!txt || !txt.trim()) {
        return null;
      }
      try {
        return JSON.parse(txt);
      } catch (_e) {
        throw new Error('求解器引擎返回非 JSON 内容 (HTTP ' + (resp.status || 'ERR') + '): ' + txt.slice(0, 140));
      }
    }
    if (typeof resp.json === 'function') {
      return await resp.json();
    }
    if (typeof resp.data === 'string') {
      try {
        return JSON.parse(resp.data);
      } catch (_e) {
        throw new Error('求解器引擎返回非 JSON 内容: ' + resp.data.slice(0, 140));
      }
    }
    if (resp.data && typeof resp.data === 'object') {
      return resp.data;
    }
    if (typeof resp === 'object') {
      return resp;
    }
    throw new Error('无法解析求解器引擎返回内容');
  }

  function showInfo(content, title) {
    try {
      const host = typeof eda !== 'undefined' && eda;
      const box = host?.sys_MessageBox?.showInformationMessage ? host.sys_MessageBox : host?.sys_Dialog;
      if (typeof box?.showInformationMessage === 'function') {
        const message = box.showInformationMessage(content, title || 'EprjPhys');
        message?.catch?.(() => console.warn('[EprjPhys]', content));
        return;
      }
    } catch (_) { /* The SDK can be unavailable during startup. */ }
    console.warn('[EprjPhys]', content);
  }

  function showToast(message, type) {
    if (
      typeof eda !== 'undefined' &&
      eda.sys_Message &&
      typeof eda.sys_Message.showToastMessage === 'function'
    ) {
      eda.sys_Message.showToastMessage(message, type || 'info', 4);
      return true;
    }
    return false;
  }

  async function sendBridgeHeartbeat(baseUrl) {
    const saved = getSavedBridgeUrl();
    if (!saved || hostLease.hasRemotePanel()) return null;
    const origin = validateLoopbackOtaOrigin(baseUrl || saved);
    const { ident, headers } = await buildIdentityHeaders();
    const payload = packJsonEnvelope('eprjphysHelloJson', {
      clientId: ident.clientId,
      buildStamp: ident.buildStamp,
      documentUuid: ident.documentUuid,
      bridgeVersion: EXTENSION_VERSION,
    }, false);

    if (typeof eda !== 'undefined' && eda.sys_ClientUrl && typeof eda.sys_ClientUrl.request === 'function') {
      const resp = await eda.sys_ClientUrl.request(origin + '/health', 'GET', undefined, {
        headers,
      });
      const parsed = unpackJsonEnvelope(
        await parseResponseJson(resp),
        'eprjphysHealthJson',
        'eprjphysResultJson',
      );
      return { ok: Boolean(parsed && parsed.ok), health: parsed, identity: ident, envelope: payload };
    }
    throw new Error('缺少 eda.sys_ClientUrl.request API');
  }
  const HOST_DIAGNOSTIC_MAX_ENTRIES = 64;
  /** @type {Array<{ ts: number, category: string, context: string, message: string }>} */
  const hostDiagnosticRing = [];

  /**
   * Record a non-fatal host/panel runtime error in a bounded in-memory ring buffer
   * and emit a dev-only debug log without breaking store-mode DOM isolation.
   *
   * @param {string} category
   * @param {string} context
   * @param {unknown} err
   */
  function recordHostDiagnostic(category, context, err) {
    let message = '';
    try {
      if (err && typeof err === 'object' && 'message' in err && typeof err.message === 'string') {
        message = err.message;
      } else if (err !== undefined && err !== null) {
        message = String(err);
      }
    } catch (_fmtErr) {
      message = 'unformattable-error';
    }
    const entry = {
      ts: Date.now(),
      category: String(category || 'host'),
      context: String(context || 'unknown'),
      message,
    };
    if (hostDiagnosticRing.length >= HOST_DIAGNOSTIC_MAX_ENTRIES) {
      hostDiagnosticRing.shift();
    }
    hostDiagnosticRing.push(entry);

    if (!IS_STORE_BUILD && typeof console !== 'undefined' && console && typeof console.debug === 'function') {
      try {
        console.debug('[EprjPhys:' + entry.category + ']', entry.context, entry.message);
      } catch (_logErr) {
        // Console logging is best-effort and must never throw back into host callers.
      }
    }
  }

  function getHostDiagnostics() {
    return hostDiagnosticRing.slice();
  }

  function clearHostDiagnostics() {
    hostDiagnosticRing.length = 0;
  }
  // The host stays alive without an iframe. Only expose read-only review commands
  // on the local endpoint; the visible workbench owns interactive transactions.
  const HOST_CLEANUP_KEY = '__eprjphysHostCleanup';
  const HOST_SWITCH_LOCK_KEY = 'eprjphys_engine_switch_lock';
  const HOST_POLL_IDLE_MS = 4500;
  const HOST_POLL_SWITCHING_MS = 1200;
  const HOST_POLL_SUSPENDED_MS = 5000;
  const HOST_POLL_ERROR_BASE_MS = 2000;
  const HOST_POLL_ERROR_MAX_MS = 6000;
  const hostLease = BridgeProtocol.createHostLeaseCoordinator();
  let active = false;
  let timer;
  let pollGen = 0;
  let consecutiveErrors = 0;
  let registered = '';
  let registeredInstanceId = '';
  let token = null;
  let binding = '';
  let subscription;
  let bridgeTokenSubscription;
  // In-memory per-origin daemon session tokens; never persisted or logged.
  const bridgeSessionTokens = new Map();
  const bridgeTokenFetches = new Map();

  function publishBridgeSessionToken(origin, sessionToken, instanceId) {
    const validOrigin = validateEngineEndpointUrl(origin);
    const cleaned = typeof sessionToken === 'string' ? sessionToken.trim() : '';
    if (!validOrigin || !isLoopbackEndpointUrl(validOrigin) || !cleaned) return;
    const inst = typeof instanceId === 'string' ? instanceId.trim() : '';
    bridgeSessionTokens.set(validOrigin, { token: cleaned, instanceId: inst });
    try {
      eda.sys_MessageBus?.publish(
        BridgeProtocol.BRIDGE_TOKEN_TOPIC,
        JSON.stringify({
          type: 'bridge_token',
          origin: validOrigin,
          token: cleaned,
          instanceId: inst,
        }),
      );
    } catch (_) {
      // Message bus is optional in standalone test environments.
    }
  }

  async function fetchBridgeSessionToken(origin) {
    const validOrigin = validateEngineEndpointUrl(origin || getSavedBridgeUrl() || DEFAULT_BRIDGE_URL);
    if (!validOrigin || !isLoopbackEndpointUrl(validOrigin)) return null;
    if (typeof eda === 'undefined' || !eda.sys_ClientUrl || typeof eda.sys_ClientUrl.request !== 'function') {
      return null;
    }
    const existing = bridgeTokenFetches.get(validOrigin);
    if (existing) return existing;
    const task = (async () => {
      try {
        const status = await localRequest(validOrigin, '/status');
        const sessionToken = typeof status?.bridge_session_token === 'string'
          ? status.bridge_session_token.trim()
          : '';
        return sessionToken || null;
      } catch (_) {
        return null;
      } finally {
        bridgeTokenFetches.delete(validOrigin);
      }
    })();
    bridgeTokenFetches.set(validOrigin, task);
    return task;
  }

  function isSwitchLockActiveForOrigin(origin) {
    try {
      if (typeof window === 'undefined' || !window.localStorage) return false;
      const raw = window.localStorage.getItem(HOST_SWITCH_LOCK_KEY);
      if (!raw) return false;
      const parsed = JSON.parse(raw);
      return Boolean(parsed && parsed.origin === origin && Number(parsed.expiresAt) > Date.now());
    } catch (_) {
      return false;
    }
  }

  function runPriorHostCleanup() {
    try {
      if (typeof globalThis !== 'undefined' && typeof globalThis[HOST_CLEANUP_KEY] === 'function') {
        const prior = globalThis[HOST_CLEANUP_KEY];
        globalThis[HOST_CLEANUP_KEY] = null;
        prior();
      }
    } catch (err) {
      recordHostDiagnostic('lifecycle', 'runPriorHostCleanup', err);
    }
  }

  function hostEndpoint() {
    if (!active || hostLease.shouldSuspendHost()) {
      return null;
    }
    return getSavedBridgeUrl();
  }

  async function activeBoard() {
    return BridgeProtocol.probeActiveBoardContext(typeof eda !== 'undefined' ? eda : null, { strict: true });
  }

  async function localRequest(origin, path, data) {
    const headers = { 'X-EprjPhys-Client-Id': CLIENT_ID, 'X-EprjPhys-Build-Stamp': BUILD_STAMP };
    if (data) headers['Content-Type'] = 'application/json';
    if (data?.document_uuid) headers['X-EprjPhys-Document-Uuid'] = data.document_uuid;
    let timeout;
    try {
      const request = async () => {
        const resp = await eda.sys_ClientUrl.request(origin + path, data ? 'POST' : 'GET',
          data ? JSON.stringify(data) : undefined, { headers });
        const body = unpackJsonEnvelope(await parseResponseJson(resp),
          'eprjphysResultJson', 'eprjphysInspectJson', 'eprjphysHealthJson');
        if (!body || body.ok === false || resp.status >= 400) throw new Error('Local engine unavailable');
        if (typeof body.bridge_session_token === 'string' && body.bridge_session_token.trim()) {
          publishBridgeSessionToken(
            origin,
            body.bridge_session_token,
            typeof body.instance_id === 'string' ? body.instance_id : '',
          );
        }
        return body;
      };
      return await Promise.race([
        request(),
        new Promise((_, reject) => {
          timeout = setTimeout(() => reject(new Error('Local engine timeout')),
            path.endsWith('/inspect') ? 70000 : 6000);
        }),
      ]);
    } finally { clearTimeout(timeout); }
  }

  async function disconnectHost() {
    const origin = registered;
    registered = '';
    registeredInstanceId = '';
    binding = '';
    token = null;
    if (origin) {
      try { await localRequest(origin, '/api/v1/sessions/disconnect', { client_id: CLIENT_ID }); }
      catch (_) { /* The previous engine may already be gone. */ }
    }
  }

  async function checkTarget(command, generation) {
    const board = await activeBoard();
    if (!active || generation !== pollGen || !board || command.document_uuid !== board.document_uuid ||
        command.project_uuid !== board.project_uuid || !registered || registered !== hostEndpoint()) {
      throw new Error('PCB 已切换，请重新查询工作区。');
    }
    return board;
  }

  function sanitizeHostExportBaseName(rawName) {
    return BridgeProtocol.sanitizeExportBaseName(rawName, 'eprjphys_current');
  }

  function encodeBoard(file) {
    return BridgeProtocol.encodeBoard(file);
  }

  function sameEditorSource(a, b) {
    return BridgeProtocol.sameEditorSource(a, b);
  }

  async function review(command, generation = pollGen) {
    const result = { id: command.id, ok: false };
    try {
      const board = await checkTarget(command, generation);
      Object.assign(result, board);
      if (command.action === 'mirror') {
        token = null;
        const exportBase = sanitizeHostExportBaseName(board.board_name || board.project_name);
        let editor_source;
        try {
          if (typeof eda.sys_FileManager?.getDocumentSource === 'function') {
            const rawSrc = await eda.sys_FileManager.getDocumentSource();
            if (typeof rawSrc === 'string' && rawSrc && rawSrc.length <= 32 * 1024 * 1024) {
              editor_source = rawSrc;
            }
          }
        } catch (err) {
          recordHostDiagnostic('eda', 'review.getDocumentSource', err);
        }
        const file = await eda.sys_FileManager.getDocumentFile(exportBase, undefined, 'epro2');
        const rawName = (file && file.name && file.name !== 'eprjphys_current.epro2')
          ? String(file.name).trim()
          : '';
        const filename = rawName
          ? (/\.(?:epro2|epcb2|epru|eprj3|kicad_pcb)$/i.test(rawName) ? rawName : rawName + '.epro2')
          : (exportBase + '.epro2');
        const bytes = await BridgeProtocol.exportedFileBytes(file);
        const encodePromise = (typeof BoardLoadWorker !== 'undefined' && BoardLoadWorker &&
          typeof BoardLoadWorker.encodeBase64 === 'function')
          ? BoardLoadWorker.encodeBase64(bytes)
          : Promise.resolve(BridgeProtocol.arrayBufferToBase64(bytes));
        const afterSourcePromise = editor_source
          ? (() => {
            try {
              return Promise.resolve(eda.sys_FileManager.getDocumentSource()).catch(() => undefined);
            } catch (_) {
              return Promise.resolve(undefined);
            }
          })()
          : Promise.resolve(undefined);
        const [content_base64, afterSource] = await Promise.all([encodePromise, afterSourcePromise]);
        if (editor_source) {
          // No stable native source on this host export. Preserve the archive
          // and let the engine recover the selected PCB section from it.
          try {
            const matched = typeof afterSource === 'string' && afterSource
              ? (typeof BoardLoadWorker !== 'undefined' && BoardLoadWorker &&
                typeof BoardLoadWorker.sameEditorSource === 'function'
                ? await BoardLoadWorker.sameEditorSource(editor_source, afterSource)
                : sameEditorSource(editor_source, afterSource))
              : false;
            if (!matched) editor_source = undefined;
          } catch (_) { editor_source = undefined; }
        }
        if (editor_source && (content_base64.length + editor_source.length) > 80 * 1024 * 1024) {
          editor_source = undefined;
        }
        await checkTarget(command, generation);
        const data = await localRequest(registered, '/api/v1/inspect', {
          ...board, client_id: CLIENT_ID, build_stamp: BUILD_STAMP,
          filename, content_base64, editor_source, defer_baseline: true,
        });
        if (!data.board_token || data.workspace_error) throw new Error('PCB 同步失败。');
        await checkTarget(command, generation);
        token = data.board_token;
      } else if (command.action === 'native') {
        const drc = eda.pcb_Drc;
        const raw = drc.checkDetailed ? await drc.checkDetailed(true, true) : await drc.check();
        result.host_drc = BridgeProtocol.normalizeHostDrcResult(raw);
      } else if (command.action !== 'current') {
        throw new Error('该交互操作需要可见工作台。后台连接仅执行只读复核。');
      }
      await checkTarget(command, generation);
      result.board_token = token;
      result.ok = true;
    } catch (err) { result.error = String(err.message || err).slice(0, 300); }
    return result;
  }

  async function pollHost() {
    if (!active) return;
    const myGen = pollGen;
    const current = () => active && myGen === pollGen;
    let delay = HOST_POLL_IDLE_MS;
    try {
      const endpoint = hostEndpoint();
      if (!endpoint) {
        delay = HOST_POLL_SUSPENDED_MS;
        await disconnectHost();
        return;
      }
      const board = await activeBoard();
      if (!current()) return;
      if (!board || endpoint !== hostEndpoint()) {
        delay = HOST_POLL_SUSPENDED_MS;
        await disconnectHost();
        return;
      }
      const origin = validateLoopbackOtaOrigin(endpoint);
      if (isSwitchLockActiveForOrigin(origin)) {
        delay = HOST_POLL_SWITCHING_MS;
        await disconnectHost();
        return;
      }
      const key = JSON.stringify([origin, board.project_uuid, board.document_uuid]);
      if (binding !== key) await disconnectHost();
      if (!current()) return;
      if (origin !== hostEndpoint()) {
        delay = HOST_POLL_SUSPENDED_MS;
        return;
      }
      const identity = { document_uuid: board.document_uuid, project_uuid: board.project_uuid,
        client_id: CLIENT_ID, document_type: 'pcb',
        is_ready: true, build_stamp: BUILD_STAMP };
      if (!registered) {
        const status = await localRequest(origin, '/status');
        if (!current()) return;
        const isSwitching = status.pending_update?.state === 'SWITCHING' || status.update_state === 'SWITCHING';
        if (origin !== hostEndpoint() || status.service !== 'eprjphys-daemon' || status.draining || isSwitching) {
          if (status.draining || isSwitching) delay = HOST_POLL_SWITCHING_MS;
          return;
        }
        await localRequest(origin, '/api/v1/sessions/register', {
          ...identity, metadata: { background: true, actions: ['current', 'mirror', 'native'] },
        });
        if (!current()) return;
        registered = origin;
        registeredInstanceId = typeof status.instance_id === 'string' ? status.instance_id : '';
        binding = key;
      }
      if (origin !== hostEndpoint()) {
        delay = HOST_POLL_SUSPENDED_MS;
        return await disconnectHost();
      }
      const beat = reply => localRequest(origin, '/api/v1/sessions/heartbeat', {
        ...identity, board_token: token, workbench_protocol: 1, workbench_result: reply,
      });
      const response = await beat(null);
      if (!current()) return;
      consecutiveErrors = 0;
      if (
        response.draining ||
        response.lifecycle_state === 'DRAINING' ||
        (typeof response.instance_id === 'string' && response.instance_id &&
          registeredInstanceId && response.instance_id !== registeredInstanceId)
      ) {
        delay = HOST_POLL_SWITCHING_MS;
        await disconnectHost();
        return;
      }
      if (!registeredInstanceId && typeof response.instance_id === 'string' && response.instance_id) {
        registeredInstanceId = response.instance_id;
      }
      if (response.workbench_command && origin === hostEndpoint()) {
        const reply = await review(response.workbench_command, myGen);
        if (current() && registered === origin && origin === hostEndpoint()) await beat(reply);
      }
    } catch (_) {
      if (!current()) return;
      await disconnectHost();
      if (!current()) return;
      consecutiveErrors += 1;
      delay = Math.min(HOST_POLL_ERROR_MAX_MS, HOST_POLL_ERROR_BASE_MS * consecutiveErrors);
    } finally {
      if (active && myGen === pollGen) timer = setTimeout(pollHost, delay);
      else if (myGen === pollGen) await disconnectHost();
    }
  }

  function stopLocalHost() {
    active = false;
    pollGen += 1;
    if (timer !== undefined && typeof clearTimeout === 'function') {
      clearTimeout(timer);
    }
    timer = undefined;
    onWindowButton('close');
    try { subscription?.unsubscribe?.(); } catch (err) { recordHostDiagnostic('lifecycle', 'stopLocalHost.unsubscribe', err); }
    try { /** @type {any} */ (subscription)?.cancel?.(); } catch (err) { recordHostDiagnostic('lifecycle', 'stopLocalHost.cancel', err); }
    subscription = undefined;
    try { bridgeTokenSubscription?.unsubscribe?.(); } catch (err) { recordHostDiagnostic('lifecycle', 'stopLocalHost.tokenUnsubscribe', err); }
    try { /** @type {any} */ (bridgeTokenSubscription)?.cancel?.(); } catch (err) { recordHostDiagnostic('lifecycle', 'stopLocalHost.tokenCancel', err); }
    bridgeTokenSubscription = undefined;
    bridgeSessionTokens.clear();
    bridgeTokenFetches.clear();
    hostLease.reset();
    try {
      if (typeof globalThis !== 'undefined' && globalThis[HOST_CLEANUP_KEY] === hostCleanup) {
        globalThis[HOST_CLEANUP_KEY] = null;
      }
    } catch (err) {
      recordHostDiagnostic('lifecycle', 'stopLocalHost.clearCleanupSlot', err);
    }
  }

  function hostCleanup() {
    stopLocalHost();
    try {
      const pending = disconnectHost();
      if (pending && typeof pending.catch === 'function') pending.catch((err) => { recordHostDiagnostic('lifecycle', 'hostCleanup.disconnect', err); });
    } catch (err) {
      recordHostDiagnostic('lifecycle', 'hostCleanup.disconnectSync', err);
    }
  }

  function activate() {
    if (active || typeof eda === 'undefined') return;
    runPriorHostCleanup();
    active = true;
    pollGen += 1;
    consecutiveErrors = 0;
    hostLease.reset();
    if (panelOpenedOnce) hostLease.notePanelOpened();
    try {
      if (typeof globalThis !== 'undefined') globalThis[HOST_CLEANUP_KEY] = hostCleanup;
    } catch (err) {
      recordHostDiagnostic('lifecycle', 'activate.registerCleanup', err);
    }
    try {
      subscription = eda.sys_MessageBus?.subscribe(BridgeProtocol.PANEL_PRESENCE_TOPIC, state => {
        hostLease.receive(state);
      });
    } catch (err) {
      recordHostDiagnostic('lifecycle', 'activate.subscribePresence', err);
    }
    try {
      bridgeTokenSubscription = eda.sys_MessageBus?.subscribe(BridgeProtocol.BRIDGE_TOKEN_TOPIC, raw => {
        let msg = null;
        if (typeof raw === 'string') {
          try { msg = JSON.parse(raw); } catch (_) { return; }
        } else if (raw && typeof raw === 'object') {
          msg = raw;
        }
        if (!msg || typeof msg !== 'object' || msg.type !== 'bridge_token_request') return;
        const reqOrigin = validateEngineEndpointUrl(msg.origin || getSavedBridgeUrl() || DEFAULT_BRIDGE_URL);
        if (!reqOrigin || !isLoopbackEndpointUrl(reqOrigin)) return;
        const cached = !msg.forceRefresh ? bridgeSessionTokens.get(reqOrigin) : null;
        if (cached && cached.token) {
          publishBridgeSessionToken(reqOrigin, cached.token, cached.instanceId);
          return;
        }
        fetchBridgeSessionToken(reqOrigin).catch((err) => { recordHostDiagnostic('bridge', 'activate.fetchSessionToken', err); });
      });
    } catch (err) {
      recordHostDiagnostic('lifecycle', 'activate.subscribeTokenRequest', err);
    }
    timer = setTimeout(pollHost, 0);
  }

  function deactivate() {
    stopLocalHost();
    return disconnectHost();
  }

  // Stop any stale host polling loop left over from hot-upgrade/re-import.
  runPriorHostCleanup();

  const layoutFrame = null;
  // Older DOM hosts can expose the same-origin workbench directly. SDK-only
  // and origin-isolated hosts never need access to another document.
  function isStoreHostDomDisabled() {
    return typeof IS_STORE_BUILD !== 'undefined' && Boolean(IS_STORE_BUILD);
  }
  /** @type {HTMLIFrameElement | null} */
  let ownedPanelFrame = null;
  function localPanelFrame() {
    if (isStoreHostDomDisabled()) return null;
    let found = null;
    /* @@BEGIN_DEV_HOST_DOM */
    try {
      if (typeof document !== 'undefined') {
        const { parent: host } = window;
        if (host && host !== window) {
          if (ownedPanelFrame && ownedPanelFrame.isConnected !== false &&
              (!ownedPanelFrame.contentWindow || ownedPanelFrame.contentWindow === window)) {
            found = ownedPanelFrame;
          } else {
            const doc = host.document;
            if (doc.querySelectorAll?.('canvas').length ||
                doc.querySelector?.('iframe[data-eprjphys-panel-id="eprjphys_main_panel"]')) {
              const active = /** @type {HTMLIFrameElement | null} */ (doc.activeElement);
              ownedPanelFrame = active?.tagName === 'IFRAME' && (!active.contentWindow || active.contentWindow === window)
                ? active
                : Array.from(doc.querySelectorAll('iframe')).find(frame => frame.contentWindow === window) || null;
              found = ownedPanelFrame;
            }
          }
        }
      }
    } catch (_) { found = null; }
    /* @@END_DEV_HOST_DOM */
    return found;
  }

  const PANEL_COLLAPSE_MIN_PX = 80;

  function isElementVisuallyCollapsed(hostWin, frame) {
    if (!frame) return false;
    // A wrapper can legitimately have zero size (e.g. display:contents).
    // The iframe's own box already accounts for display:none ancestors.
    const rect = frame.getBoundingClientRect?.();
    if (rect && (rect.width < PANEL_COLLAPSE_MIN_PX || rect.height < PANEL_COLLAPSE_MIN_PX)) return true;
    const style = hostWin?.getComputedStyle?.(frame);
    return style?.display === 'none' || style?.visibility === 'hidden' || style?.opacity === '0';
  }

  // Used both by the SDK callback and the iframe when the entry runs in a worker.
  function findHostCanvasFocusTarget(hostDoc, excludeRoot) {
    let best = null;
    let bestArea = 0;
    const win = hostDoc.defaultView;
    for (const canvas of hostDoc.querySelectorAll?.('canvas') || []) {
      if (excludeRoot?.contains?.(canvas) || canvas.closest?.('[inert], [aria-hidden="true"]')) continue;
      const r = canvas.getBoundingClientRect();
      if (r.width < 120 || r.height < 120) continue;
      const style = win?.getComputedStyle(canvas);
      if (style && (style.visibility !== 'visible' || style.display === 'none' || style.opacity === '0')) continue;
      if (canvas.checkVisibility && !canvas.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) continue;
      const area = win
        ? Math.max(0, Math.min(r.right, win.innerWidth) - Math.max(0, r.left)) *
          Math.max(0, Math.min(r.bottom, win.innerHeight) - Math.max(0, r.top))
        : r.width * r.height;
      if (area > bestArea) {
        best = canvas;
        bestArea = area;
      }
    }
    if (!best || best.hasAttribute?.('tabindex') || best.tabIndex >= 0) return best;
    const parent = best.closest?.('[tabindex]');
    return parent && parent !== hostDoc.body && parent !== hostDoc.documentElement &&
      !parent.contains?.(excludeRoot) ? parent : best;
  }

  function focusPanelCanvas(target) {
    if (!target?.focus) return;
    if (isStoreHostDomDisabled()) return;
    /* @@BEGIN_DEV_HOST_DOM */
    // Bare canvases ignore focus(). Keep them out of the tab order and undo
    // the temporary attribute on blur unless the host took ownership of it.
    if (target.tagName === 'CANVAS' && target.tabIndex < 0 && !target.hasAttribute('tabindex')) {
      const cleanup = () => {
        target.removeEventListener('blur', cleanup);
        if (target.getAttribute('tabindex') === '-1') target.removeAttribute('tabindex');
      };
      target.setAttribute('tabindex', '-1');
      target.addEventListener('blur', cleanup);
      try { target.focus({ preventScroll: true }); }
      finally { if (target.ownerDocument.activeElement !== target) cleanup(); }
    } else {
      target.focus({ preventScroll: true });
    }
    /* @@END_DEV_HOST_DOM */
  }

  function dispatchEscapeToHostCanvas(hostWin, hostDoc, targetEl) {
    if (isStoreHostDomDisabled()) return false;
    let dispatched = false;
    /* @@BEGIN_DEV_HOST_DOM */
    const dispatchTarget = targetEl || (hostDoc && (hostDoc.activeElement || hostDoc.body)) || hostWin;
    if (dispatchTarget && typeof dispatchTarget.dispatchEvent === 'function') {
      const KeyEvt = (hostWin && hostWin.KeyboardEvent) || (typeof KeyboardEvent !== 'undefined' ? KeyboardEvent : null);
      if (KeyEvt) {
        const init = {
          key: 'Escape',
          code: 'Escape',
          keyCode: 27,
          which: 27,
          bubbles: true,
          cancelable: true,
          composed: true,
        };
        // The physical keyup will land on the newly focused canvas.
        const synthetic = new KeyEvt('keydown', init);
        try { synthetic.__eprjphysForwarded = true; } catch (err) { recordHostDiagnostic('focus', 'dispatchEscape.tagSynthetic', err); }
        try {
          Object.defineProperty(synthetic, 'keyCode', { value: 27 });
          Object.defineProperty(synthetic, 'which', { value: 27 });
        } catch (err) {
          recordHostDiagnostic('focus', 'dispatchEscape.defineKeyCode', err);
        }
        dispatchTarget.dispatchEvent(synthetic);
        dispatched = true;
      }
    }
    /* @@END_DEV_HOST_DOM */
    return dispatched;
  }

  function returnPanelFocus(hostWin, frame, root, localDoc, forwardEscape) {
    if (isStoreHostDomDisabled()) {
      try {
        localDoc?.activeElement?.blur?.();
      } catch (err) {
        recordHostDiagnostic('focus', 'returnPanelFocus.blurLocal', err);
      }
      return false;
    }
    let returned = false;
    /* @@BEGIN_DEV_HOST_DOM */
    const doc = hostWin?.document;
    if (doc && !doc.hidden && doc.hasFocus?.() !== false) {
      if (root === doc.body || root === doc.documentElement) root = null;
      const hostIsEditing = () => {
        const active = doc.activeElement;
        return active && active !== doc.body && active !== doc.documentElement &&
          active !== frame && active !== root && !root?.contains?.(active);
      };
      if (!hostIsEditing()) {
        try {
          const inner = localDoc ? window : frame?.contentWindow;
          (localDoc || inner?.document)?.activeElement?.blur?.();
          inner?.blur?.();
        } catch (_) { /* isolated or detached iframe */ }
        // Blur handlers can open a host editor synchronously.
        if (!hostIsEditing()) {
          const active = doc.activeElement;
          if (active && active !== doc.body && active !== doc.documentElement) active.blur?.();
          if (!hostIsEditing()) {
            let target = null;
            try {
              target = findHostCanvasFocusTarget(doc, root);
              focusPanelCanvas(target);
            } catch (_) { /* The board may have been removed during close. */ }
            if (doc.activeElement === target || !hostIsEditing()) {
              try { hostWin.focus?.(); } catch (err) { recordHostDiagnostic('focus', 'returnPanelFocus.focusHostWin', err); }
              forwardEscape?.(hostWin, doc, target);
              returned = true;
            }
          }
        }
      }
    }
    /* @@END_DEV_HOST_DOM */
    return returned;
  }
  const PANEL_STATE = Object.freeze({
    CLOSED: 'CLOSED',
    EXPANDED: 'EXPANDED',
    COLLAPSING: 'COLLAPSING',
    COLLAPSED: 'COLLAPSED',
    DRAGGING_COLLAPSED: 'DRAGGING_COLLAPSED',
    EXPANDING: 'EXPANDING',
    HIDDEN_FOLDED: 'HIDDEN_FOLDED',
  });
  const PANEL_CONTROLLER_SLOT = '__EPRJPHYS_PANEL_CONTROLLER__';
  const PANEL_FOLDED_STORAGE_KEY = 'eprjphys_panel_folded';
  const PANEL_GEOMETRY_STORAGE_KEY = 'eprjphys_panel_geometry';
  const EXPANDED_MIN_WIDTH = 320;
  const EXPANDED_MIN_HEIGHT = 240;
  const EXPANDED_DEFAULT_WIDTH = 1080;
  const EXPANDED_DEFAULT_HEIGHT = 720;
  const EXPANDING_SETTLE_MS = 450;
  const COLLAPSED_BAR_MIN_WIDTH = 144;
  const COLLAPSED_BAR_MAX_WIDTH = 256;
  const COLLAPSED_BAR_DEFAULT_WIDTH = 160;
  const COLLAPSED_BAR_DEFAULT_HEIGHT = 36;
  const COLLAPSED_BAR_VIEWPORT_MARGIN = 8;
  const COLLAPSED_HEADER_GAP_PX = 6;
  const COLLAPSED_HEADER_PAD_X_PX = 14;
  const COLLAPSED_TITLE_SAFETY_PX = 4;
  let COLLAPSED_STYLE_ID = '';
  /* @@BEGIN_DEV_HOST_DOM */
  COLLAPSED_STYLE_ID = 'eprjphys-collapsed-panel-style';
  /* @@END_DEV_HOST_DOM */
  const DIALOG_CONTAINER_SELECTOR =
    '[role="dialog"], .dialog, .modal, .window, .iframe-window, .eda-dialog, .el-dialog, .ant-modal, [class*="dialog"], [class*="modal"], [class*="window"]';
  const HEADER_SELECTOR =
    '[class*="header"], [class*="titlebar"], [class*="title-bar"], [class*="title_bar"], .dialog-header, .window-header, .modal-header, header';
  const DIALOG_STYLE_PROPS = [
    ['width', 'width'],
    ['min-width', 'minWidth'],
    ['max-width', 'maxWidth'],
    ['left', 'left'],
    ['top', 'top'],
    ['right', 'right'],
    ['bottom', 'bottom'],
    ['margin', 'margin'],
    ['margin-left', 'marginLeft'],
    ['margin-top', 'marginTop'],
    ['transform', 'transform'],
  ];
  // EDA 4.1 considers every visible flex modal a keyboard dialog, including
  // folded extensions. Its PCB frame checks this independently of DOM focus.
  const EDA_PANEL_ROOT = '#eprjphys_main_panel[data-render="react"]:not([mask="true"])';
  let COLLAPSED_BAR_CSS = '';
  /* @@BEGIN_DEV_HOST_DOM */
  COLLAPSED_BAR_CSS = [
    // Keep the native title bar mounted but out of the dialog key path.
    // Never override SDK hideIFrame. Unfold removes the rule automatically.
    EDA_PANEL_ROOT + ':not([hidden]):not([style*="display: none"]):not([style*="display:none"])' +
      ':has(#eprjphys_main_panel_dialog_box[data-eprjphys-collapsed="1"]) {',
    '  display: grid !important;',
    '  pointer-events: none !important;',
    '}',
    // Prevent drag-selection/Ctrl+A highlight on tracked host headers (expanded & collapsed)
    // without blocking editable controls inside a custom header.
    '[data-eprjphys-tracking="1"],',
    '[data-eprjphys-tracking="1"] *:not(input):not(textarea):not([contenteditable="true"]) {',
    '  user-select: none !important;',
    '  -webkit-user-select: none !important;',
    '}',
    // Before the first native drag EDA can center the box in normal flow.
    // Give only the folded bar its own viewport origin, before reading offsetParent.
    '[data-eprjphys-collapsed="1"][data-eprjphys-floating="1"] {',
    '  position: fixed !important;',
    '}',
    '[data-eprjphys-collapsed="1"] {',
    '  translate: none !important;',
    '  transition: none !important;',
    '  box-sizing: border-box !important;',
    '  width: var(--eprjphys-collapsed-w, 160px) !important;',
    '  min-width: 0 !important;',
    '  max-width: var(--eprjphys-collapsed-w, 160px) !important;',
    '  pointer-events: none !important;',
    '  box-shadow: none !important;',
    '  filter: none !important;',
    // This box can be a zero-height positioning anchor. Never clip the
    // overhanging header to it. Remove shadows at their source instead.
    '  overflow: visible !important;',
    '}',
    '[data-eprjphys-collapsed="1"]::before,',
    '[data-eprjphys-collapsed="1"]::after,',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-frame="1"]::before,',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-frame="1"]::after {',
    '  box-shadow: none !important;',
    '  filter: none !important;',
    '  pointer-events: none !important;',
    '}',
    // EDA can insert a separate shadow container between box and dialog.
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-frame="1"] {',
    // A separately centered inner dialog must follow the outer drag target.
    '  position: relative !important;',
    '  inset: auto !important;',
    '  transform: none !important;',
    '  translate: none !important;',
    '  margin: 0 !important;',
    '  width: 100% !important;',
    '  max-width: 100% !important;',
    '  min-width: 0 !important;',
    '  box-sizing: border-box !important;',
    '  box-shadow: none !important;',
    '  filter: none !important;',
    '  padding-inline: 0 !important;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-header="1"] {',
    '  pointer-events: auto !important;',
    '  cursor: move;',
    '  touch-action: none !important;',
    '  user-select: none !important;',
    '  -webkit-user-select: none !important;',
    '  display: flex !important;',
    '  flex-wrap: nowrap !important;',
    '  align-items: center !important;',
    '  justify-content: space-between !important;',
    '  width: 100% !important;',
    '  max-width: 100% !important;',
    '  gap: 2px !important;',
    '  padding-left: 8px !important;',
    '  padding-right: 6px !important;',
    '  box-sizing: border-box !important;',
    '  min-width: 0 !important;',
    '  overflow: hidden !important;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-header="1"] * {',
    '  user-select: none !important;',
    '  -webkit-user-select: none !important;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-title="1"] {',
    '  position: static !important;',
    '  inset: auto !important;',
    '  flex: 0 1 auto !important;',
    '  text-align: left !important;',
    '  order: -1 !important;',
    '  width: auto !important;',
    '  min-width: 0 !important;',
    '  margin: 0 auto 0 0 !important;',
    '  padding: 0 4px 0 0 !important;',
    '  overflow: hidden !important;',
    '  max-width: none !important;',
    '  white-space: nowrap !important;',
    '  transform: none !important;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-controls="1"] {',
    '  position: static !important;',
    '  inset: auto !important;',
    '  flex: 0 0 auto !important;',
    '  display: inline-flex !important;',
    '  width: auto !important;',
    '  max-width: none !important;',
    '  overflow: visible !important;',
    '  min-width: 0 !important;',
    '  align-items: center !important;',
    '  gap: 2px !important;',
    '  margin: 0 !important;',
    '  padding: 0 !important;',
    '  transform: none !important;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-btn="1"] {',
    '  position: static !important;',
    '  inset: auto !important;',
    '  flex: 0 0 auto !important;',
    '  margin: 0 !important;',
    '  transform: none !important;',
    '}',
    // Preserve the host nodes, handlers and icons. Reserve three real hit
    // targets even when the native constricted style hides the last one.
    '[data-eprjphys-collapsed="1"] [data-eprjphys-native-dialog="1"] [data-eprjphys-collapse-btn="1"] {',
    '  position: relative !important;',
    '  display: inline-flex !important;',
    '  align-items: center !important;',
    '  justify-content: center !important;',
    '  box-sizing: border-box !important;',
    '  flex: 0 0 32px !important;',
    '  width: 32px !important;',
    '  min-width: 0 !important;',
    '  max-width: none !important;',
    '  min-height: 24px !important;',
    '  padding: 0 !important;',
    '  visibility: visible !important;',
    '  opacity: 1 !important;',
    '  pointer-events: auto !important;',
    '  cursor: pointer;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-hidden="1"] {',
    '  display: none !important;',
    '}',
  ].join('\n');
  /* @@END_DEV_HOST_DOM */

  const panelCollapseState = {
    state: /** @type {typeof PANEL_STATE[keyof typeof PANEL_STATE]} */ (PANEL_STATE.CLOSED),
    transitionSeq: 0,
    expandingUntil: 0,
    active: false,
    reapplying: false,
    hostWin: null,
    hostDoc: null,
    dialog: null,
    iframe: null,
    header: null,
    titleEl: null,
    controlsEl: null,
    directBtns: [],
    frameEls: [],
    hiddenEls: [],
    savedDialogStyles: null,
    beforeFold: null,
    expandedAnchor: null,
    foldRequest: null,
    activeGesture: null,
    nativeDialog: null,
    targetRect: null,
    anchor: null,
    stopDrag: null,
    lastButtonRect: null,
    lastButtonTime: 0,
    pointerTarget: null,
    trackedDialog: null,
    registeredCtrl: null,
    detachTracker: null,
    attachTimer: null,
    resizeHandler: null,
    expandedResizeHandler: null,
    mutationObserver: null,
    syncTimers: [],
    settleTimers: [],
    suppressClickTimer: null,
  };

  function setPanelFsmState(nextState) {
    panelCollapseState.state = nextState;
    panelCollapseState.transitionSeq += 1;
    panelCollapseState.active =
      nextState === PANEL_STATE.COLLAPSED || nextState === PANEL_STATE.DRAGGING_COLLAPSED;
    return panelCollapseState.transitionSeq;
  }

  function isValidRect(rect, minW, minH) {
    const mw = Number.isFinite(minW) ? minW : 1;
    const mh = Number.isFinite(minH) ? minH : 1;
    return Boolean(
      rect &&
      Number.isFinite(rect.left) &&
      Number.isFinite(rect.top) &&
      Number.isFinite(rect.width) &&
      Number.isFinite(rect.height) &&
      rect.width >= mw &&
      rect.height >= mh
    );
  }

  function isUsablePointRect(rect, liveBtnRect) {
    if (!rect || !Number.isFinite(rect.left) || !Number.isFinite(rect.top)) return false;
    if (isValidRect(rect, 1, 1)) return true;
    if (rect.width !== 0 || rect.height !== 0) return false;
    if (rect.left < 0 || rect.top < 0) return false;
    if (rect.left === 0 && rect.top === 0) {
      return Boolean(isValidRect(liveBtnRect, 1, 1) && liveBtnRect.left <= 4 && liveBtnRect.top <= 4);
    }
    return true;
  }

  function parsePositivePx(raw) {
    if (typeof raw !== 'string') return NaN;
    const trimmed = raw.trim();
    if (!trimmed || trimmed.endsWith('%')) return NaN;
    const n = parseFloat(trimmed);
    return Number.isFinite(n) && n > 0 ? n : NaN;
  }

  function clampRectToViewport(rect, viewport, margin) {
    const m = Number.isFinite(margin) && margin >= 0 ? margin : COLLAPSED_BAR_VIEWPORT_MARGIN;
    const vw = Number.isFinite(viewport?.viewportWidth) && viewport.viewportWidth > 0 ? viewport.viewportWidth : 1280;
    const vh = Number.isFinite(viewport?.viewportHeight) && viewport.viewportHeight > 0 ? viewport.viewportHeight : 800;
    const rawW = Number.isFinite(rect?.width) && rect.width > 0 ? rect.width : Math.min(EXPANDED_DEFAULT_WIDTH, Math.max(1, vw - m * 2));
    const rawH = Number.isFinite(rect?.height) && rect.height > 0 ? rect.height : Math.min(EXPANDED_DEFAULT_HEIGHT, Math.max(1, vh - m * 2));
    const width = Math.round(rawW);
    const height = Math.round(rawH);
    let left = Number.isFinite(rect?.left) ? rect.left : Math.round((vw - width) / 2);
    let top = Number.isFinite(rect?.top) ? rect.top : Math.round((vh - height) / 2);
    if (width <= vw - m * 2) {
      left = Math.min(Math.max(left, m), vw - width - m);
    } else {
      left = Math.min(Math.max(left, 0), Math.max(0, vw - 180));
    }
    if (height <= vh - m * 2) {
      top = Math.min(Math.max(top, m), vh - height - m);
    } else {
      top = Math.min(Math.max(top, 0), Math.max(0, vh - 80));
    }
    return { left: Math.round(left), top: Math.round(top), width, height };
  }

  function sanitizePanelStorage(win) {
    try {
      const storage = win && win.localStorage;
      if (!storage || typeof storage.getItem !== 'function') return;
      const folded = storage.getItem(PANEL_FOLDED_STORAGE_KEY);
      if (folded !== null && folded !== '1') {
        storage.removeItem(PANEL_FOLDED_STORAGE_KEY);
      }
      const rawGeom = storage.getItem(PANEL_GEOMETRY_STORAGE_KEY);
      if (rawGeom !== null) {
        let valid = false;
        try {
          const g = JSON.parse(rawGeom);
          valid = Boolean(
            g &&
            typeof g === 'object' &&
            Number.isFinite(g.left) &&
            Number.isFinite(g.top) &&
            Number.isFinite(g.width) &&
            Number.isFinite(g.height) &&
            g.width >= EXPANDED_MIN_WIDTH &&
            g.height >= EXPANDED_MIN_HEIGHT &&
            g.left >= -40 &&
            g.top >= -40
          );
        } catch (_eParse) {
          valid = false;
        }
        if (!valid) storage.removeItem(PANEL_GEOMETRY_STORAGE_KEY);
      }
    } catch (_eStore) {
      // Ignore storage access errors in sandboxed hosts
    }
  }

  function isNodeContentEditable(node) {
    const el = normalizeEventElement(node);
    return Boolean(el && (el.isContentEditable || el.closest?.('[contenteditable="true"]')));
  }

  function clearNonEditableSelection(win, forceClear) {
    if (!win || typeof win.getSelection !== 'function') return;
    try {
      const sel = win.getSelection();
      if (!sel || (sel.rangeCount === 0 && !String(sel.toString?.() || '').length)) return;
      // window.getSelection().removeAllRanges() does NOT affect <input>/<textarea>
      // internal selection; only preserve active [contenteditable="true"] selections.
      if (!forceClear && (isNodeContentEditable(sel.anchorNode) || isNodeContentEditable(sel.focusNode))) {
        return;
      }
      if (typeof sel.removeAllRanges === 'function') sel.removeAllRanges();
      else if (typeof sel.empty === 'function') sel.empty();
    } catch (_eSel) {
      // Ignore cross-origin / detached frame selection errors
    }
  }

  function clearPanelSelections(hostWin, iframe) {
    clearNonEditableSelection(hostWin, false);
    try {
      const innerWin = iframe?.contentWindow;
      if (innerWin && innerWin !== hostWin) {
        clearNonEditableSelection(innerWin, true);
      }
    } catch (_eInnerSel) {
      // Ignore cross-origin iframe
    }
  }

  function normalizeEventElement(target) {
    if (!target) return null;
    if (target.nodeType === 1) return target;
    return target.parentElement || target.parentNode || null;
  }

  function getSharedControllerMap(hostWin, createIfMissing) {
    if (!hostWin) return null;
    try {
      if (!hostWin[PANEL_CONTROLLER_SLOT] && createIfMissing) {
        hostWin[PANEL_CONTROLLER_SLOT] = Object.create(null);
      }
      return hostWin[PANEL_CONTROLLER_SLOT] || null;
    } catch (_eSlot) {
      return null;
    }
  }

  function getSharedController(hostWin, panelId) {
    const map = getSharedControllerMap(hostWin, false);
    return map && panelId ? map[panelId] || null : null;
  }

  function computeCollapsedBarWidth(metrics) {
    const m = metrics || {};
    const titleW = Number.isFinite(m.titleWidth) && m.titleWidth > 0 ? Math.ceil(m.titleWidth) : 0;
    const controlsW = Number.isFinite(m.controlsWidth) && m.controlsWidth > 0 ? Math.ceil(m.controlsWidth) : 0;
    if (titleW > 0 && controlsW > 0) {
      const needed =
        titleW +
        COLLAPSED_TITLE_SAFETY_PX +
        COLLAPSED_HEADER_GAP_PX +
        controlsW +
        COLLAPSED_HEADER_PAD_X_PX;
      return Math.max(COLLAPSED_BAR_MIN_WIDTH, Math.min(COLLAPSED_BAR_MAX_WIDTH, needed));
    }
    return COLLAPSED_BAR_DEFAULT_WIDTH;
  }

  function computeCollapsedBarRect(opts) {
    const o = opts || {};
    const viewportW = Number.isFinite(o.viewportWidth) && o.viewportWidth > 0 ? o.viewportWidth : 1280;
    const viewportH = Number.isFinite(o.viewportHeight) && o.viewportHeight > 0 ? o.viewportHeight : 800;
    const margin = Number.isFinite(o.margin) && o.margin >= 0 ? o.margin : COLLAPSED_BAR_VIEWPORT_MARGIN;
    const maxAvailW = Math.max(1, viewportW - margin * 2);
    const width = Math.min(
      Number.isFinite(o.width) && o.width > 0 ? o.width : COLLAPSED_BAR_DEFAULT_WIDTH,
      maxAvailW,
    );
    const height = Number.isFinite(o.height) && o.height > 0 ? o.height : COLLAPSED_BAR_DEFAULT_HEIGHT;

    let anchorX;
    let anchorY;
    const btn = o.buttonRect;
    const validBtnRect = isValidRect(btn, 1, 1);
    const validBtnPoint = Boolean(
      btn &&
      !validBtnRect &&
      btn.width === 0 &&
      btn.height === 0 &&
      Number.isFinite(btn.left) &&
      Number.isFinite(btn.top) &&
      btn.left >= 0 &&
      btn.top >= 0 &&
      (btn.left > 0 || btn.top > 0)
    );
    const validDialogRect = isValidRect(o.dialogRect, 1, 1);
    if (validBtnRect) {
      anchorX = btn.left + btn.width / 2;
      anchorY = btn.top + btn.height / 2;
    } else if (validBtnPoint) {
      anchorX = btn.left;
      anchorY = btn.top;
    } else if (validDialogRect && Number.isFinite(o.dialogRect.right)) {
      anchorX = o.dialogRect.right - Math.min(64, Math.max(24, o.dialogRect.width * 0.1));
      anchorY = o.dialogRect.top + height / 2;
    } else {
      anchorX = viewportW - margin - width / 2;
      anchorY = margin + height / 2;
    }

    const idealLeft = anchorX - width / 2;
    const idealTop = anchorY - height / 2;
    const maxLeft = Math.max(margin, viewportW - width - margin);
    const maxTop = Math.max(margin, viewportH - height - margin);
    const left = Math.round(Math.min(Math.max(idealLeft, margin), maxLeft));
    const top = Math.round(Math.min(Math.max(idealTop, margin), maxTop));

    return {
      left,
      top,
      width: Math.round(width),
      height: Math.round(height),
      anchorX,
      anchorY,
    };
  }

  function safeContains(parent, child) {
    if (!parent || !child) return false;
    if (parent === child) return true;
    try {
      return typeof parent.contains === 'function' && Boolean(parent.contains(child));
    } catch (_e) {
      return false;
    }
  }

  function safeRect(el) {
    if (!el || typeof el.getBoundingClientRect !== 'function') return null;
    try {
      const r = el.getBoundingClientRect();
      if (!r || !Number.isFinite(r.width) || !Number.isFinite(r.height)) return null;
      const left = Number.isFinite(r.left) ? r.left : 0;
      const top = Number.isFinite(r.top) ? r.top : 0;
      const right = Number.isFinite(r.right) ? r.right : left + r.width;
      const bottom = Number.isFinite(r.bottom) ? r.bottom : top + r.height;
      return { left, top, right, bottom, width: r.width, height: r.height };
    } catch (_e) {
      return null;
    }
  }

  function isOurPanelIframe(f, panelId) {
    if (!f) return false;
    try {
      const fid = String(f.id || '');
      if (panelId && fid === panelId) return true;
      if (typeof f.getAttribute === 'function') {
        const tagged = String(f.getAttribute('data-eprjphys-panel-id') || '');
        if (panelId && tagged === panelId) return true;
        const dataId = String(f.getAttribute('data-id') || f.getAttribute('name') || '');
        if (panelId && dataId === panelId) return true;
      }
      const src = String(((typeof f.getAttribute === 'function' && f.getAttribute('src')) || f.src) || '');
      // Many unrelated extensions also use /iframe/index.html.
      if (panelId && src.indexOf(panelId) >= 0) {
        return true;
      }
      const cw = f.contentWindow;
      if (cw) {
        if (cw.EprjPhysShell) return true;
        const cdoc = cw.document;
        if (cdoc) {
          if (typeof cdoc.getElementById === 'function' && cdoc.getElementById('edsApp')) return true;
          if (typeof cdoc.title === 'string' && cdoc.title.indexOf('EprjPhys') >= 0) return true;
        }
      }
    } catch (_eCheck) {
      // Cross-origin iframe
    }
    return false;
  }

  function findDialogByTitleText(hostDoc) {
    if (!hostDoc || typeof hostDoc.querySelectorAll !== 'function') return { iframe: null, container: null };
    try {
      const candidates = hostDoc.querySelectorAll(
        HEADER_SELECTOR + ', [class*="title"], span, div, h1, h2, h3, h4',
      );
      for (let i = 0; i < candidates.length; i += 1) {
        const el = candidates[i];
        if (!el) continue;
        const txt = String(el.textContent || '').trim();
        if (txt !== 'EprjPhys') continue;
        // A menu entry can also say EprjPhys. Never take over an unrelated
        // frame just because it shares a workspace ancestor with that entry.
        const header = el.closest?.(HEADER_SELECTOR);
        if (!header) continue;
        let cur = el.parentElement;
        for (let depth = 0; cur && depth < 8; depth += 1) {
          if (cur.tagName === 'BODY' || cur.tagName === 'HTML') break;
          const frames = cur.querySelectorAll?.('iframe');
          if (frames?.length) {
            if (frames.length === 1 && safeContains(cur, header) && cur.matches?.(DIALOG_CONTAINER_SELECTOR)) {
              return { iframe: frames[0], container: cur };
            }
            break;
          }
          cur = cur.parentElement;
        }
      }
    } catch (_eTitle) {
      // Ignore selector/DOM lookup errors
    }
    return { iframe: null, container: null };
  }

  function findHostPanelIframe(hostDoc, panelId) {
    if (layoutFrame) return { iframe: layoutFrame, container: layoutFrame.parentElement };
    if (!hostDoc) return { iframe: null, container: null };
    let iframe = null;
    let container = null;
    try {
      if (panelId && typeof hostDoc.querySelector === 'function') {
        try {
          iframe = hostDoc.querySelector('iframe[data-eprjphys-panel-id="' + panelId + '"]');
        } catch (err) {
          recordHostDiagnostic('dom', 'findHostPanelIframe.tagSelector', err);
        }
      }
      if (!iframe && panelId && typeof hostDoc.getElementById === 'function') {
        const byId = hostDoc.getElementById(panelId) || hostDoc.getElementById(panelId + '_dialog_box');
        if (byId) {
          if (byId.tagName === 'IFRAME') {
            iframe = byId;
          } else {
            container = byId;
            iframe = typeof byId.querySelector === 'function' ? byId.querySelector('iframe') : null;
          }
        }
      }
      if (!iframe && typeof hostDoc.querySelectorAll === 'function') {
        const iframes = hostDoc.querySelectorAll('iframe');
        for (let i = 0; i < iframes.length; i += 1) {
          if (isOurPanelIframe(iframes[i], panelId)) {
            iframe = iframes[i];
            break;
          }
        }
      }
      if (!iframe && !container) {
        const byTitle = findDialogByTitleText(hostDoc);
        iframe = byTitle.iframe;
        container = byTitle.container;
      }
      if (iframe && !container && typeof iframe.closest === 'function') {
        container = iframe.closest(DIALOG_CONTAINER_SELECTOR) || iframe.parentElement;
      }
      if (iframe && !container && iframe.parentElement) {
        container = iframe.parentElement;
      }
    } catch (_eFind) {
      // Ignore host DOM lookup errors
    }
    return { iframe, container };
  }

  function getHostWindowAndDoc(panelId) {
    if (layoutFrame) return { hostWin: layoutFrame.ownerDocument.defaultView, hostDoc: layoutFrame.ownerDocument };
    if (typeof window !== 'undefined' && window.document) {
      return { hostWin: window, hostDoc: window.document };
    }
    return { hostWin: null, hostDoc: null };
  }

  function collectHeaderButtons(header) {
    if (!header || typeof header.querySelectorAll !== 'function') return [];
    let raw;
    try {
      raw = header.querySelectorAll(
        'button, [role="button"], [class*="btn"], [class*="min"], [class*="max"], [class*="close"]',
      );
    } catch (_e) {
      return [];
    }
    const list = [];
    for (let i = 0; i < raw.length; i += 1) {
      const el = raw[i];
      if (!el || el === header) continue;
      list.push(el);
    }
    // Keep outer clickable control elements, excluding nested icons/spans inside a button.
    const controls = list.filter((el) => {
      // Skip wrappers such as btn-group containing multiple independent controls.
      const children = list.filter((child) => child !== el && safeContains(el, child));
      return children.every((child) => safeContains(children[0], child));
    });
    return controls.filter((el) => !controls.some((other) => other !== el && safeContains(other, el)));
  }

  function getButtonSignature(btn) {
    if (!btn) return '';
    return [
      typeof btn.className === 'string' ? btn.className : '',
      (typeof btn.getAttribute === 'function' &&
        (btn.getAttribute('title') ||
          btn.getAttribute('aria-label') ||
          btn.getAttribute('data-action') ||
          btn.getAttribute('data-type') ||
          btn.getAttribute('data-test'))) ||
        '',
      btn.title || '',
      String(btn.textContent || '').trim(),
    ].join(' ');
  }

  function findHeaderInsideDialog(dialog, iframe) {
    if (!dialog) return null;
    if (typeof dialog.querySelectorAll === 'function') {
      try {
        const candidates = dialog.querySelectorAll(HEADER_SELECTOR);
        for (let i = 0; i < candidates.length; i += 1) {
          const c = candidates[i];
          if (c && c !== dialog && c !== iframe && !safeContains(c, iframe)) {
            return c;
          }
        }
      } catch (_eHdr) {
        // Ignore
      }
    }
    if (dialog.children) {
      const kids = Array.from(dialog.children);
      for (let i = 0; i < kids.length; i += 1) {
        const k = kids[i];
        if (!k || k === iframe || safeContains(k, iframe)) continue;
        const txt = String(k.textContent || '').trim();
        if (txt.indexOf('EprjPhys') >= 0 || collectHeaderButtons(k).length > 0) {
          return k;
        }
      }
      for (let i = 0; i < kids.length; i += 1) {
        const k = kids[i];
        if (!k || k === iframe || safeContains(k, iframe)) continue;
        return k;
      }
    }
    return null;
  }

  function isFullViewportBackdrop(el, viewportWidth, viewportHeight) {
    const r = safeRect(el);
    if (!r) return false;
    return r.width >= viewportWidth - 2 && r.height >= viewportHeight - 2;
  }

  function resolveHostDialogParts(hostWin, hostDoc, panelId) {
    const { iframe, container } = findHostPanelIframe(hostDoc, panelId);
    const { viewportWidth, viewportHeight } = getViewportSize(hostWin, hostDoc);
    // EDA 4.1.126: the SDK's id identifies the host, not the iframe. The fold
    // handler hides the body, then changes inner width and outer left synchronously.
    const box = hostDoc.getElementById?.(panelId + '_dialog_box') ||
      iframe?.closest?.('[id$="' + panelId + '_dialog_box"]');
    if (box && box.querySelector && safeContains(box, iframe)) {
      const body = iframe?.parentElement;
      const header = body?.previousElementSibling || body?.parentElement?.children?.[0];
      const collapseBtn = header && header.querySelector('[data-test="fold-up"], [data-test="fold-down"]');
      if (body && collapseBtn && safeContains(body, iframe)) {
        const controlsEl = collapseBtn.parentElement === header ? null : collapseBtn.parentElement;
        const titleEl = Array.from(header.children).find(child => child.matches('.dialog-title') || child.querySelector('.dialog-title'));
        const buttons = Array.from((controlsEl || header).children).filter(child => child !== titleEl);
        const closeBtn = header.querySelector('[data-test="close"], [data-test="close-dialog"], [aria-label="关闭"], [aria-label="Close"], [title="关闭"], [title="Close"]') ||
          buttons.find((b) => /close|关闭/i.test(getButtonSignature(b))) || null;
        if (closeBtn && !buttons.some(button => safeContains(button, closeBtn))) {
          buttons.push(closeBtn);
        }
        const maxBtn = header.querySelector('[data-test="maximize"], [aria-label="最大化"], [aria-label="Maximize"], [title="最大化"], [title="Maximize"]') ||
          buttons.find((b) => b !== collapseBtn && b !== closeBtn && /max|最大化/i.test(getButtonSignature(b))) || null;
        return {
          iframe, dialog: box, nativeDialog: body.parentElement, body, header, controlsEl, collapseBtn,
          maxBtn, closeBtn, titleEl, buttons,
          extraElements: [],
        };
      }
    }
    let dialog = container;
    if (dialog && dialog.tagName === 'IFRAME') {
      dialog =
        (typeof dialog.closest === 'function' && dialog.closest(DIALOG_CONTAINER_SELECTOR)) ||
        dialog.parentElement ||
        null;
    }

    // Walk ancestors of iframe/container to find the real floating dialog root that
    // contains the header/titlebar AND owns the dialog width/position (not an inner body
    // wrapper and not a full-viewport modal backdrop).
    const startNode = (iframe && iframe.parentElement) || dialog;
    if (startNode && startNode.tagName !== 'BODY' && startNode.tagName !== 'HTML') {
      let bestWithHeader = null;
      let bestPositioned = null;
      let cur = startNode;
      for (let depth = 0; cur && depth < 10; depth += 1) {
        if (cur.tagName === 'BODY' || cur.tagName === 'HTML') break;
        const hdr = findHeaderInsideDialog(cur, iframe);
        if (hdr) {
          const isBackdrop =
            bestWithHeader !== null && isFullViewportBackdrop(cur, viewportWidth, viewportHeight);
          if (isBackdrop) break;
          if (!bestWithHeader) bestWithHeader = cur;
          let isPositioned = false;
          try {
            const cs =
              hostWin && typeof hostWin.getComputedStyle === 'function'
                ? hostWin.getComputedStyle(cur)
                : null;
            if (cs && (cs.position === 'fixed' || cs.position === 'absolute')) {
              isPositioned = true;
            }
          } catch (err) {
            recordHostDiagnostic('dom', 'resolveHostDialogParts.computedStyle', err);
          }
          const hasExplicitWidth = Boolean(cur.style && cur.style.width);
          if (isPositioned || hasExplicitWidth) {
            bestPositioned = cur;
            // Once we hit a fixed/absolute container with the header, stop walking up.
            if (isPositioned) break;
          }
        }
        cur = cur.parentElement;
      }
      if (bestPositioned) {
        dialog = bestPositioned;
      } else if (bestWithHeader) {
        dialog = bestWithHeader;
      }
    }

    const header = findHeaderInsideDialog(dialog, iframe);
    let allButtons = collectHeaderButtons(header);
    // Some hosts render anonymous icon divs with no role or button class.
    if (header && header.children && allButtons.length < 3) {
      const siblings = Array.from(header.children).filter((el) => !/EprjPhys/.test(el.textContent));
      const items = siblings.length === 1 ? Array.from(siblings[0].children || []) : siblings;
      if (items.length === 3) allButtons = items;
    }

    // Keep only minimize/collapse, maximize, and close buttons visible in collapsed bar.
    let allowedButtons = allButtons;
    const extraElements = [];
    if (allButtons.length > 3) {
      const kept = [];
      for (let i = 0; i < allButtons.length; i += 1) {
        const b = allButtons[i];
        const sig = getButtonSignature(b);
        if (/min|collapse|fold|restore|expand|max|close|收起|展开|最小化|最大化|关闭/i.test(sig)) {
          kept.push(b);
        }
      }
      allowedButtons = kept.length === 3 ? kept : allButtons.slice(-3);
      for (let i = 0; i < allButtons.length; i += 1) {
        if (allowedButtons.indexOf(allButtons[i]) < 0) {
          extraElements.push(allButtons[i]);
        }
      }
    }

    let controlsEl = null;
    let titleEl = null;
    if (header && header.children) {
      const hKids = Array.from(header.children);
      for (let i = 0; i < hKids.length; i += 1) {
        const k = hKids[i];
        if (!k) continue;
        const containsButtons = allowedButtons.filter((b) => safeContains(k, b));
        if (
          !controlsEl &&
          containsButtons.length >= 1 &&
          !(containsButtons.length === 1 && containsButtons[0] === k)
        ) {
          const txt = String(k.textContent || '').trim();
          if (txt.indexOf('EprjPhys') < 0) {
            controlsEl = k;
            continue;
          }
        }
      }
      for (let i = 0; i < hKids.length; i += 1) {
        const k = hKids[i];
        if (!k || k === controlsEl || allowedButtons.indexOf(k) >= 0) continue;
        const txt = String(k.textContent || '').trim();
        if (txt) {
          titleEl = k;
          if (txt.indexOf('EprjPhys') >= 0) break;
        }
      }
      // Hide any extra header children (e.g., logos, status badges, subtitles, extra toolbars)
      // so the collapsed bar displays ONLY the name + minimize/maximize/close.
      for (let i = 0; i < hKids.length; i += 1) {
        const k = hKids[i];
        if (!k || k === titleEl || k === controlsEl || allowedButtons.indexOf(k) >= 0) continue;
        if (extraElements.indexOf(k) < 0) {
          extraElements.push(k);
        }
      }
    }

    let collapseBtn = null;
    let maxBtn = null;
    let closeBtn = null;
    if (allowedButtons.length > 0) {
      for (let i = 0; i < allowedButtons.length; i += 1) {
        const b = allowedButtons[i];
        const sig = getButtonSignature(b);
        if (!collapseBtn && /min|collapse|fold|restore|expand|收起|展开|最小化/i.test(sig)) {
          collapseBtn = b;
        } else if (!closeBtn && /close|关闭|×|✕/i.test(sig)) {
          closeBtn = b;
        } else if (!maxBtn && /max|最大化/i.test(sig)) {
          maxBtn = b;
        }
      }
      if (!collapseBtn) {
        collapseBtn = allowedButtons[0];
      }
    }

    return {
      iframe,
      dialog,
      body: iframe ? iframe.parentElement : null,
      header,
      titleEl,
      controlsEl,
      buttons: allowedButtons,
      extraElements,
      collapseBtn,
      maxBtn,
      closeBtn,
    };
  }

  function measureTitleIntrinsicWidth(hostDoc, titleEl) {
    if (!titleEl) return 0;
    try {
      if (hostDoc && typeof hostDoc.createRange === 'function' && titleEl.firstChild) {
        const range = hostDoc.createRange();
        range.selectNodeContents(titleEl);
        const rr = safeRect(range);
        if (rr && rr.width > 0) return rr.width;
      }
    } catch (_eRange) {
      // Fall back to element rect below
    }
    const r = safeRect(titleEl);
    if (r && r.width > 0 && r.width < 260) return r.width;
    return 0;
  }

  function measureControlsWidth(controlsEl, buttons) {
    const group = safeRect(controlsEl);
    const measured = group && group.width > 0 && group.width < 240 ? group.width : 0;
    if (Array.isArray(buttons) && buttons.length > 0) {
      let sum = 0;
      let count = 0;
      for (let i = 0; i < buttons.length; i += 1) {
        const r = safeRect(buttons[i]);
        if (r && r.width > 0) {
          sum += r.width;
          count += 1;
        }
      }
      if (count > 0) {
        // EDA can pack icons flush. The compact header adds a 2px flex gap.
        return Math.max(measured, sum + Math.max(0, count - 1) * (controlsEl ? 2 : 4));
      }
    }
    return measured;
  }

  function ensureCollapsedStylesheet(hostDoc) {
    if (isStoreHostDomDisabled()) return;
    /* @@BEGIN_DEV_HOST_DOM */
    if (!hostDoc || typeof hostDoc.createElement !== 'function') return;
    try {
      const existing = hostDoc.getElementById?.(COLLAPSED_STYLE_ID);
      if (existing) {
        if (existing.textContent !== COLLAPSED_BAR_CSS) existing.textContent = COLLAPSED_BAR_CSS;
        return;
      }
      const parent = hostDoc.head || hostDoc.documentElement || hostDoc.body;
      if (!parent || typeof parent.appendChild !== 'function') return;
      const styleEl = hostDoc.createElement('style');
      styleEl.id = COLLAPSED_STYLE_ID;
      styleEl.textContent = COLLAPSED_BAR_CSS;
      parent.appendChild(styleEl);
    } catch (_eCss) {
      // Ignore style injection errors in restricted mock DOMs
    }
    /* @@END_DEV_HOST_DOM */
  }

  function setAttrSafe(el, name, val) {
    if (isStoreHostDomDisabled()) return;
    if (!el || typeof el.setAttribute !== 'function') return;
    try {
      el.setAttribute(name, val);
    } catch (err) {
      recordHostDiagnostic('dom', 'setAttrSafe:' + name, err);
    }
  }

  function removeAttrSafe(el, name) {
    if (isStoreHostDomDisabled()) return;
    if (!el || typeof el.removeAttribute !== 'function') return;
    try {
      el.removeAttribute(name);
    } catch (err) {
      recordHostDiagnostic('dom', 'removeAttrSafe:' + name, err);
    }
  }

  function setStyleImportant(el, cssProp, jsProp, val) {
    if (isStoreHostDomDisabled()) return;
    /* @@BEGIN_DEV_HOST_DOM */
    if (!el || !el.style) return;
    try {
      if (typeof el.style.setProperty === 'function') {
        el.style.setProperty(cssProp, val, 'important');
        return;
      }
    } catch (err) {
      recordHostDiagnostic('dom', 'setStyleImportant.setProperty:' + cssProp, err);
    }
    try {
      el.style[jsProp] = val;
    } catch (err) {
      recordHostDiagnostic('dom', 'setStyleImportant.assign:' + jsProp, err);
    }
    /* @@END_DEV_HOST_DOM */
  }

  function setStyleNormal(el, cssProp, jsProp, val) {
    if (isStoreHostDomDisabled()) return;
    /* @@BEGIN_DEV_HOST_DOM */
    if (!el || !el.style) return;
    try {
      if (typeof el.style.setProperty === 'function' && typeof el.style.removeProperty === 'function') {
        if (val) el.style.setProperty(cssProp, val, '');
        else el.style.removeProperty(cssProp);
        return;
      }
    } catch (err) {
      recordHostDiagnostic('dom', 'setStyleNormal.setProperty:' + cssProp, err);
    }
    try {
      el.style[jsProp] = val || '';
    } catch (err) {
      recordHostDiagnostic('dom', 'setStyleNormal.assign:' + jsProp, err);
    }
    /* @@END_DEV_HOST_DOM */
  }

  function snapshotElementStyles(el) {
    const snap = {};
    if (!el || !el.style) return snap;
    for (let i = 0; i < DIALOG_STYLE_PROPS.length; i += 1) {
      const [cssProp, jsProp] = DIALOG_STYLE_PROPS[i];
      const priority =
        typeof el.style.getPropertyPriority === 'function'
          ? el.style.getPropertyPriority(cssProp)
          : '';
      snap[jsProp] = {
        value: el.style[jsProp] || '',
        priority: priority || '',
      };
    }
    return snap;
  }

  function restoreElementStyles(el, snap, maximized) {
    if (isStoreHostDomDisabled()) return;
    if (!el || !el.style) return;
    try {
      if (typeof el.style.removeProperty === 'function') {
        el.style.removeProperty('--eprjphys-collapsed-w');
      }
    } catch (err) {
      recordHostDiagnostic('dom', 'restoreElementStyles.removeCollapsedVar', err);
    }
    for (let i = 0; i < DIALOG_STYLE_PROPS.length; i += 1) {
      const [cssProp, jsProp] = DIALOG_STYLE_PROPS[i];
      const curPrio = typeof el.style.getPropertyPriority === 'function'
        ? el.style.getPropertyPriority(cssProp)
        : '';
      // Maximizing may already have replaced left/top. Preserve host changes
      // while removing any !important overrides still left by the compact bar.
      if (maximized && curPrio !== 'important') continue;
      if (!snap) {
        if (curPrio === 'important') {
          setStyleNormal(el, cssProp, jsProp, '');
        }
        continue;
      }
      const entry = snap[jsProp];
      const val = entry && typeof entry === 'object' ? entry.value : (entry != null ? entry : '');
      const prio = entry && typeof entry === 'object' ? entry.priority : '';
      try {
        if (typeof el.style.setProperty === 'function' && typeof el.style.removeProperty === 'function') {
          if (val) {
            el.style.setProperty(cssProp, val, prio || '');
          } else {
            el.style.removeProperty(cssProp);
          }
        } else {
          el.style[jsProp] = val;
        }
      } catch (err) {
        recordHostDiagnostic('dom', 'restoreElementStyles:' + cssProp, err);
      }
    }
  }

  function viewportToDialogCssCoords(hostWin, hostDoc, dialog, rect) {
    let cssLeft = rect.left;
    let cssTop = rect.top;
    let cssWidth = rect.width;
    try {
      const parent = dialog.offsetParent;
      const offset = safeRect(parent);
      if (offset && parent !== hostDoc.body && parent !== hostDoc.documentElement) {
        // Pointer positions are viewport pixels. CSS left/top are relative to
        // the scrolled padding edge, possibly inside a scaled host container.
        const sx = (parent.offsetWidth && offset.width / parent.offsetWidth) || 1;
        const sy = (parent.offsetHeight && offset.height / parent.offsetHeight) || 1;
        cssLeft = (rect.left - offset.left) / sx + (parent.scrollLeft || 0) - (parent.clientLeft || 0);
        cssTop = (rect.top - offset.top) / sy + (parent.scrollTop || 0) - (parent.clientTop || 0);
        cssWidth = rect.width / sx;
      } else if (hostWin.getComputedStyle?.(dialog)?.position === 'absolute') {
        cssLeft += hostWin.scrollX || 0;
        cssTop += hostWin.scrollY || 0;
      }
    } catch (_ePos) {
      // Fall back to direct viewport coords
    }
    return { cssLeft, cssTop, cssWidth };
  }

  function applyDialogPosition(hostWin, hostDoc, dialog, rect) {
    if (isStoreHostDomDisabled()) return;
    if (!dialog || !dialog.style || !rect) return;
    const { cssLeft, cssTop, cssWidth } = viewportToDialogCssCoords(hostWin, hostDoc, dialog, rect);
    panelCollapseState.reapplying = true;
    try {
      try {
        if (typeof dialog.style.setProperty === 'function') {
          dialog.style.setProperty('--eprjphys-collapsed-w', cssWidth + 'px');
        }
      } catch (err) {
        recordHostDiagnostic('dom', 'applyDialogPosition.setCollapsedVar', err);
      }
      // Native EDA persists inline dimensions across window lifetimes. Its
      // compact width comes solely from the scoped stylesheet and variable.
      if (!panelCollapseState.nativeDialog) {
        setStyleImportant(dialog, 'width', 'width', cssWidth + 'px');
        setStyleImportant(dialog, 'min-width', 'minWidth', '0px');
        setStyleImportant(dialog, 'max-width', 'maxWidth', cssWidth + 'px');
      }
      setStyleImportant(dialog, 'left', 'left', Math.round(cssLeft) + 'px');
      setStyleImportant(dialog, 'top', 'top', Math.round(cssTop) + 'px');
      setStyleImportant(dialog, 'right', 'right', 'auto');
      setStyleImportant(dialog, 'bottom', 'bottom', 'auto');
      setStyleImportant(dialog, 'margin', 'margin', '0px');
      setStyleImportant(dialog, 'transform', 'transform', 'none');
    } finally {
      panelCollapseState.reapplying = false;
    }
  }

  function getViewportSize(hostWin, hostDoc) {
    const vw =
      (hostWin && Number.isFinite(hostWin.innerWidth) && hostWin.innerWidth > 0 ? hostWin.innerWidth : 0) ||
      (hostDoc && hostDoc.documentElement && Number.isFinite(hostDoc.documentElement.clientWidth)
        ? hostDoc.documentElement.clientWidth
        : 0) ||
      1280;
    const vh =
      (hostWin && Number.isFinite(hostWin.innerHeight) && hostWin.innerHeight > 0 ? hostWin.innerHeight : 0) ||
      (hostDoc && hostDoc.documentElement && Number.isFinite(hostDoc.documentElement.clientHeight)
        ? hostDoc.documentElement.clientHeight
        : 0) ||
      800;
    return { viewportWidth: vw, viewportHeight: vh };
  }

  function clearTimerList(list) {
    if (!Array.isArray(list)) return [];
    for (let i = 0; i < list.length; i += 1) {
      try {
        if (typeof clearTimeout === 'function') {
          clearTimeout(list[i]);
        }
      } catch (err) {
        recordHostDiagnostic('timer', 'clearTimerList', err);
      }
    }
    return [];
  }

  function clearScheduledCollapsedSyncTimers() {
    panelCollapseState.syncTimers = clearTimerList(panelCollapseState.syncTimers);
  }

  function clearScheduledSettleTimers() {
    panelCollapseState.settleTimers = clearTimerList(panelCollapseState.settleTimers);
  }

  function resolveVisibleExpandedRect(dialog, nativeDialog) {
    const dlgRect = safeRect(dialog);
    const innerRect = nativeDialog ? safeRect(nativeDialog) : null;
    return (
      (isValidRect(dlgRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT) ? dlgRect : null) ||
      (isValidRect(innerRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT) ? innerRect : null) ||
      innerRect ||
      dlgRect
    );
  }

  function captureExpandedAnchor(hostWin, hostDoc, parts) {
    if (!parts || !parts.dialog) return null;
    const { dialog, iframe, header, collapseBtn, nativeDialog } = parts;
    if (dialog.getAttribute?.('data-eprjphys-collapsed') === '1') return panelCollapseState.expandedAnchor;
    if (nativeDialog?.dataset?.maximized === 'true') return panelCollapseState.expandedAnchor;
    if (isDialogCollapsed(hostWin, dialog, iframe)) return panelCollapseState.expandedAnchor;

    const visRect = resolveVisibleExpandedRect(dialog, nativeDialog);
    const dlgRect = safeRect(dialog);
    const hdrRect = safeRect(header);
    const btnRect = safeRect(collapseBtn);
    if (!isValidRect(visRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT)) {
      return panelCollapseState.expandedAnchor;
    }

    const viewport = getViewportSize(hostWin, hostDoc);
    const onScreen =
      visRect.left >= -2 &&
      visRect.top >= -2 &&
      visRect.right <= viewport.viewportWidth + 2 &&
      visRect.bottom <= viewport.viewportHeight + 2;
    const nativeWNum = parsePositivePx(nativeDialog?.style?.width);
    const nativeHNum = parsePositivePx(nativeDialog?.style?.height);
    const existing = panelCollapseState.expandedAnchor;
    // Never overwrite a valid on-screen anchor with an offscreen rect.
    if (!onScreen && existing && existing.dialog === dialog && existing.onScreen) {
      return existing;
    }

    const styles = snapshotElementStyles(dialog);
    const resolvedNativeWidth =
      nativeWNum >= EXPANDED_MIN_WIDTH
        ? nativeDialog.style.width
        : (nativeDialog && visRect.width >= EXPANDED_MIN_WIDTH
            ? Math.round(visRect.width) + 'px'
            : (existing?.dialog === dialog ? existing.nativeWidth : ''));
    const resolvedNativeHeight =
      nativeHNum >= EXPANDED_MIN_HEIGHT
        ? nativeDialog.style.height
        : (nativeDialog && visRect.height >= EXPANDED_MIN_HEIGHT
            ? Math.round(visRect.height) + 'px'
            : (existing?.dialog === dialog ? existing.nativeHeight : ''));
    const anchor = {
      dialog,
      styles,
      nativeWidth: resolvedNativeWidth,
      nativeHeight: resolvedNativeHeight,
      dialogRect: isValidRect(dlgRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT) ? dlgRect : visRect,
      visibleRect: visRect,
      headerRect: isValidRect(hdrRect, 80, 16) ? hdrRect : null,
      collapseBtnRect: isValidRect(btnRect, 1, 1) ? btnRect : null,
      viewportWidth: viewport.viewportWidth,
      viewportHeight: viewport.viewportHeight,
      onScreen,
    };
    panelCollapseState.expandedAnchor = anchor;
    return anchor;
  }

  function healExpandedDialog(panelId) {
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    if (!hostWin || !hostDoc) return false;
    if (
      panelCollapseState.state === PANEL_STATE.COLLAPSED ||
      panelCollapseState.state === PANEL_STATE.DRAGGING_COLLAPSED ||
      panelCollapseState.state === PANEL_STATE.COLLAPSING
    ) {
      return false;
    }
    const parts = resolveHostDialogParts(hostWin, hostDoc, panelId);
    const { dialog, iframe, header, nativeDialog, body } = parts;
    if (!dialog || dialog.isConnected === false) return false;

    const csDlg = hostWin.getComputedStyle?.(dialog);
    if (csDlg && csDlg.display === 'none') return false;
    if (isDialogCollapsed(hostWin, dialog, iframe)) return false;

    // Strip any stray collapsed attrs or !important overrides left behind on an expanded dialog.
    // Legacy hosts may use a generic box ID. The iframe body still belongs
    // to the native window, whose maximize geometry must survive late timers.
    const isMax = (nativeDialog || iframe?.parentElement?.parentElement)?.dataset?.maximized === 'true';
    if (dialog.getAttribute?.('data-eprjphys-collapsed') === '1') {
      removeAttrSafe(dialog, 'data-eprjphys-collapsed');
      removeAttrSafe(dialog, 'data-eprjphys-floating');
      if (nativeDialog) removeAttrSafe(nativeDialog, 'data-eprjphys-native-dialog');
      tagCollapsedHeader(null);
      restoreElementStyles(dialog, null, isMax);
    } else if (dialog.style) {
      for (let i = 0; i < DIALOG_STYLE_PROPS.length; i += 1) {
        const [cssProp, jsProp] = DIALOG_STYLE_PROPS[i];
        if (dialog.style.getPropertyPriority?.(cssProp) === 'important') {
          setStyleNormal(dialog, cssProp, jsProp, '');
        }
      }
      try { dialog.style.removeProperty?.('--eprjphys-collapsed-w'); } catch (err) { recordHostDiagnostic('dom', 'healExpandedDialog.removeCollapsedVar', err); }
    }

    if (isMax) {
      if (panelCollapseState.state === PANEL_STATE.EXPANDING) {
        panelCollapseState.expandingUntil = 0;
        setPanelFsmState(PANEL_STATE.EXPANDED);
      }
      return true;
    }

    const viewport = getViewportSize(hostWin, hostDoc);
    const { viewportWidth: vw, viewportHeight: vh } = viewport;
    const margin = COLLAPSED_BAR_VIEWPORT_MARGIN;
    const sizeTarget = nativeDialog || dialog;
    const bodyVisible = Boolean(
      (!body || (!body.hidden && hostWin.getComputedStyle?.(body)?.display !== 'none')) &&
      (!iframe || hostWin.getComputedStyle?.(iframe)?.display !== 'none')
    );

    // Heal collapsed/degenerate expanded size on both native and non-native dialogs when body is visible.
    let visRect = resolveVisibleExpandedRect(dialog, nativeDialog);
    if (bodyVisible && !isValidRect(visRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT)) {
      const anchor = panelCollapseState.expandedAnchor;
      const healW = Math.min(
        parsePositivePx(anchor?.nativeWidth) || anchor?.visibleRect?.width || EXPANDED_DEFAULT_WIDTH,
        Math.max(EXPANDED_MIN_WIDTH, vw - margin * 2),
      );
      const healH = Math.min(
        parsePositivePx(anchor?.nativeHeight) || anchor?.visibleRect?.height || EXPANDED_DEFAULT_HEIGHT,
        Math.max(EXPANDED_MIN_HEIGHT, vh - margin * 2),
      );
      setStyleNormal(sizeTarget, 'width', 'width', Math.round(healW) + 'px');
      setStyleNormal(sizeTarget, 'height', 'height', Math.round(healH) + 'px');
      visRect = resolveVisibleExpandedRect(dialog, nativeDialog);
    }

    const hdrRect = safeRect(header);
    const ctrlRect = safeRect(parts.controlsEl) || safeRect(parts.closeBtn) || safeRect(parts.collapseBtn);
    const fitsW = isValidRect(visRect, 1, 1) && visRect.width <= vw - margin * 2;
    const fitsH = isValidRect(visRect, 1, 1) && visRect.height <= vh - margin * 2;
    const controlsOffscreen = Boolean(
      isValidRect(ctrlRect, 1, 1) &&
      (ctrlRect.left < -1 || ctrlRect.top < -1 || ctrlRect.right > vw + 1 || ctrlRect.bottom > vh + 1)
    );
    const boxOffscreen =
      !isValidRect(visRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT) ||
      (fitsW ? (visRect.left < -1 || visRect.right > vw + 1) : (visRect.left < -1 || visRect.left > margin + 2)) ||
      (fitsH ? (visRect.top < -1 || visRect.bottom > vh + 1) : (visRect.top < -1 || visRect.top > margin + 2));
    const hdrOffscreen = Boolean(
      isValidRect(hdrRect, 1, 1) &&
      (hdrRect.left < -1 || hdrRect.top < -1 || hdrRect.right > vw + 1 || hdrRect.bottom > vh + 1)
    );

    if (boxOffscreen || hdrOffscreen || controlsOffscreen) {
      const anchor = panelCollapseState.expandedAnchor;
      const maxAvailW = Math.max(EXPANDED_MIN_WIDTH, vw - margin * 2);
      const maxAvailH = Math.max(EXPANDED_MIN_HEIGHT, vh - margin * 2);
      let w = isValidRect(visRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT)
        ? visRect.width
        : (anchor?.visibleRect?.width || Math.min(EXPANDED_DEFAULT_WIDTH, maxAvailW));
      let h = isValidRect(visRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT)
        ? visRect.height
        : (anchor?.visibleRect?.height || Math.min(EXPANDED_DEFAULT_HEIGHT, maxAvailH));

      // On narrow / DPI-scaled viewports, clamp oversized dialog dimensions so right-edge controls stay reachable.
      if (w > maxAvailW) {
        w = maxAvailW;
        setStyleNormal(sizeTarget, 'width', 'width', Math.round(w) + 'px');
      }
      if (h > maxAvailH) {
        h = maxAvailH;
        setStyleNormal(sizeTarget, 'height', 'height', Math.round(h) + 'px');
      }

      const seedRect = anchor && anchor.dialog === dialog && anchor.onScreen && isValidRect(anchor.visibleRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT)
        ? { left: anchor.visibleRect.left, top: anchor.visibleRect.top, width: w, height: h }
        : (isValidRect(visRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT) && visRect.left > -w && visRect.top > -h
            ? { left: visRect.left, top: visRect.top, width: w, height: h }
            : { left: Math.round((vw - w) / 2), top: Math.round((vh - h) / 2), width: w, height: h });
      const clamped = clampRectToViewport(seedRect, viewport, margin);

      // Ensure dialog has a positioned origin and clean transform before applying healed coords.
      const pos = hostWin.getComputedStyle?.(dialog)?.position;
      if (pos && pos !== 'fixed' && pos !== 'absolute') {
        setStyleNormal(dialog, 'position', 'position', 'fixed');
      }
      setStyleNormal(dialog, 'transform', 'transform', 'none');
      setStyleNormal(dialog, 'right', 'right', 'auto');
      setStyleNormal(dialog, 'bottom', 'bottom', 'auto');
      setStyleNormal(dialog, 'margin', 'margin', '0px');
      const { cssLeft, cssTop } = viewportToDialogCssCoords(hostWin, hostDoc, dialog, clamped);
      setStyleNormal(dialog, 'left', 'left', Math.round(cssLeft) + 'px');
      setStyleNormal(dialog, 'top', 'top', Math.round(cssTop) + 'px');
    }

    // Ensure dialog, inner nativeDialog, and header are not stuck invisible or non-interactive.
    for (const el of [dialog, nativeDialog, header]) {
      if (!el || !el.style) continue;
      if (el.style.pointerEvents === 'none') setStyleNormal(el, 'pointer-events', 'pointerEvents', '');
      if (el.style.visibility === 'hidden') setStyleNormal(el, 'visibility', 'visibility', '');
      if (el.style.opacity === '0') setStyleNormal(el, 'opacity', 'opacity', '');
    }

    if (panelCollapseState.state === PANEL_STATE.EXPANDING || panelCollapseState.state === PANEL_STATE.CLOSED || panelCollapseState.state === PANEL_STATE.HIDDEN_FOLDED) {
      panelCollapseState.expandingUntil = 0;
      setPanelFsmState(PANEL_STATE.EXPANDED);
    }
    captureExpandedAnchor(hostWin, hostDoc, parts);
    return true;
  }

  function scheduleExpandedSelfHeal(panelId) {
    clearScheduledSettleTimers();
    const seq = panelCollapseState.transitionSeq;
    const runHeal = () => {
      if (panelCollapseState.transitionSeq !== seq && panelCollapseState.state !== PANEL_STATE.EXPANDING && panelCollapseState.state !== PANEL_STATE.EXPANDED) {
        return;
      }
      healExpandedDialog(panelId);
    };
    if (typeof Promise === 'function') {
      Promise.resolve().then(runHeal);
    }
    if (typeof setTimeout === 'function') {
      const delays = [0, 40, 120, 260];
      for (let i = 0; i < delays.length; i += 1) {
        const tid = setTimeout(runHeal, delays[i]);
        panelCollapseState.settleTimers.push(tid);
      }
    }
  }

  function detachCollapsedWatchers() {
    clearScheduledCollapsedSyncTimers();
    panelCollapseState.stopDrag?.();
    const win = panelCollapseState.hostWin || (typeof window !== 'undefined' ? window : null);
    const dlg = panelCollapseState.dialog;
    if (panelCollapseState.resizeHandler && win && typeof win.removeEventListener === 'function') {
      try {
        win.removeEventListener('resize', panelCollapseState.resizeHandler);
      } catch (err) {
        recordHostDiagnostic('dom', 'detachCollapsedWatchers.resize', err);
      }
    }
    panelCollapseState.resizeHandler = null;
    if (panelCollapseState.collapsedFocusHandler && dlg && typeof dlg.removeEventListener === 'function') {
      try {
        dlg.removeEventListener('focusin', panelCollapseState.collapsedFocusHandler, true);
      } catch (err) {
        recordHostDiagnostic('dom', 'detachCollapsedWatchers.focusin', err);
      }
    }
    panelCollapseState.collapsedFocusHandler = null;
    if (panelCollapseState.collapsedKeyHandler) {
      try {
        panelCollapseState.collapsedKeyTarget?.removeEventListener('keydown', panelCollapseState.collapsedKeyHandler, true);
      } catch (err) {
        recordHostDiagnostic('dom', 'detachCollapsedWatchers.keydown', err);
      }
    }
    panelCollapseState.collapsedKeyTarget = null;
    panelCollapseState.collapsedKeyHandler = null;
    if (panelCollapseState.mutationObserver) {
      try {
        if (typeof panelCollapseState.mutationObserver.disconnect === 'function') {
          panelCollapseState.mutationObserver.disconnect();
        }
      } catch (err) {
        recordHostDiagnostic('dom', 'detachCollapsedWatchers.mutationObserver', err);
      }
    }
    panelCollapseState.mutationObserver = null;
  }

  function detachHeaderPointerTracker() {
    panelCollapseState.foldRequest = null;
    panelCollapseState.activeGesture = null;
    if (panelCollapseState.attachTimer != null) clearTimeout(panelCollapseState.attachTimer);
    panelCollapseState.attachTimer = null;
    if (panelCollapseState.suppressClickTimer != null) clearTimeout(panelCollapseState.suppressClickTimer);
    panelCollapseState.suppressClickTimer = null;
    panelCollapseState.stopDrag?.();
    panelCollapseState.detachTracker?.();
    panelCollapseState.detachTracker = null;
    if (panelCollapseState.expandedResizeHandler && panelCollapseState.hostWin?.removeEventListener) {
      try {
        panelCollapseState.hostWin.removeEventListener('resize', panelCollapseState.expandedResizeHandler);
      } catch (err) {
        recordHostDiagnostic('dom', 'detachHeaderPointerTracker.expandedResize', err);
      }
    }
    panelCollapseState.expandedResizeHandler = null;
    panelCollapseState.pointerTarget = null;
    panelCollapseState.trackedDialog = null;
    panelCollapseState.lastButtonRect = null;
    panelCollapseState.lastButtonTime = 0;
    if (!panelCollapseState.active) panelCollapseState.beforeFold = null;
  }

  function startCollapsedDrag(panelId, target, down, onDragged) {
    const { hostWin, hostDoc, dialog, anchor, iframe } = panelCollapseState;
    const dlgRect = safeRect(dialog);
    const hdrRect = safeRect(panelCollapseState.header);
    const start =
      (isValidRect(dlgRect, 40, 16) ? dlgRect : null) ||
      (isValidRect(hdrRect, 40, 16) ? hdrRect : null) ||
      panelCollapseState.targetRect;
    if (!start || panelCollapseState.stopDrag || !anchor) return;
    clearPanelSelections(hostWin, iframe);
    const id = down.pointerId;
    let moved = false;
    let frame = null;
    let stopped = false;
    setPanelFsmState(PANEL_STATE.DRAGGING_COLLAPSED);

    const paint = () => {
      frame = null;
      reclampCollapsedPanel();
      panelCollapseState.mutationObserver?.takeRecords();
    };
    const update = (event) => {
      const dx = event.clientX - down.clientX;
      const dy = event.clientY - down.clientY;
      if (!Number.isFinite(dx) || !Number.isFinite(dy)) return;
      if (!moved && Math.hypot(dx, dy) < 4) return;
      if (!moved) {
        moved = true;
        clearPanelSelections(hostWin, iframe);
      }
      const { viewportWidth: vw, viewportHeight: vh } = getViewportSize(hostWin, hostDoc);
      const margin = COLLAPSED_BAR_VIEWPORT_MARGIN;
      const barW = Math.min(anchor.preferredWidth || start.width, Math.max(1, vw - margin * 2));
      const barH = (panelCollapseState.targetRect && panelCollapseState.targetRect.height) || start.height || COLLAPSED_BAR_DEFAULT_HEIGHT;
      const rawCenterX = start.left + start.width / 2 + dx;
      const rawCenterY = start.top + barH / 2 + dy;
      const minCx = margin + barW / 2;
      const maxCx = Math.max(minCx, vw - margin - barW / 2);
      const minCy = margin + barH / 2;
      const maxCy = Math.max(minCy, vh - margin - barH / 2);
      anchor.left = Math.min(Math.max(rawCenterX, minCx), maxCx);
      anchor.top = Math.min(Math.max(rawCenterY, minCy), maxCy);
      if (frame === null) {
        if (typeof hostWin.requestAnimationFrame === 'function') {
          frame = hostWin.requestAnimationFrame(paint);
        } else {
          paint();
        }
      }
    };
    const move = (event) => {
      if (event.pointerId !== id) return;
      if (!(event.buttons & 1)) return stop(event);
      update(event);
    };
    const onKeyDown = (event) => {
      if (event && event.key === 'Escape') stop(event);
    };
    const onVisChange = () => {
      if (hostDoc.hidden) stop({ type: 'visibilitychange' });
    };
    const stop = (event) => {
      if (stopped) return;
      if (event?.pointerId != null && event.pointerId !== id) return;
      stopped = true;
      // The last movement may be coalesced into pointerup. Cancellation events
      // have unreliable coordinates (often 0,0), so keep the last good sample.
      if (event?.type === 'pointerup') update(event);
      panelCollapseState.stopDrag = null;
      hostDoc.removeEventListener('pointermove', move, true);
      hostDoc.removeEventListener('pointerup', stop, true);
      hostDoc.removeEventListener('pointercancel', stop, true);
      hostDoc.removeEventListener('keydown', onKeyDown, true);
      hostDoc.removeEventListener('visibilitychange', onVisChange);
      target.removeEventListener('lostpointercapture', stop, true);
      hostWin.removeEventListener('blur', stop);
      try {
        if (target.hasPointerCapture?.(id)) target.releasePointerCapture(id);
      } catch (err) {
        recordHostDiagnostic('dom', 'startCollapsedDrag.releasePointerCapture', err);
      }
      if (frame !== null) {
        try { hostWin.cancelAnimationFrame?.(frame); } catch (err) { recordHostDiagnostic('dom', 'startCollapsedDrag.cancelAnimationFrame', err); }
        frame = null;
        if (event) paint();
      }
      if (panelCollapseState.state === PANEL_STATE.DRAGGING_COLLAPSED) {
        setPanelFsmState(PANEL_STATE.COLLAPSED);
      }
      if (panelCollapseState.active) {
        returnPanelFocus(hostWin, iframe, dialog);
      }
      if (moved) onDragged(event?.type || '');
      if (event && event.type !== 'blur' && event.type !== 'visibilitychange') {
        releaseHostFocusToCanvas(panelId, true);
      }
    };
    panelCollapseState.stopDrag = stop;
    hostDoc.addEventListener('pointermove', move, true);
    hostDoc.addEventListener('pointerup', stop, true);
    hostDoc.addEventListener('pointercancel', stop, true);
    hostDoc.addEventListener('keydown', onKeyDown, true);
    hostDoc.addEventListener('visibilitychange', onVisChange);
    target.addEventListener('lostpointercapture', stop, true);
    hostWin.addEventListener('blur', stop);
    try { target.setPointerCapture?.(id); } catch (err) { recordHostDiagnostic('dom', 'startCollapsedDrag.setPointerCapture', err); }
  }

  function registerSharedController(hostWin, panelId) {
    const map = getSharedControllerMap(hostWin, true);
    if (!map) return null;
    const ctrl = {
      panelId,
      getState: () => panelCollapseState.state,
      isAlive: () => Boolean(
        panelCollapseState.pointerTarget &&
        panelCollapseState.pointerTarget.isConnected !== false &&
        panelCollapseState.trackedDialog &&
        panelCollapseState.trackedDialog.isConnected !== false
      ),
      getDialog: () => panelCollapseState.trackedDialog || panelCollapseState.dialog,
      getHeader: () => panelCollapseState.pointerTarget,
      onButtonCallback: (button) => handleHostButtonCallback(panelId, button),
      revealHeal: () => {
        sanitizePanelStorage(hostWin);
        scheduleExpandedSelfHeal(panelId);
      },
      detachOnly: () => {
        detachCollapsedWatchers();
        clearScheduledSettleTimers();
        detachHeaderPointerTracker();
        if (map[panelId] === ctrl) delete map[panelId];
        if (panelCollapseState.registeredCtrl === ctrl) panelCollapseState.registeredCtrl = null;
      },
      destroy: (opts) => handlePanelCloseCleanup(panelId, opts),
    };
    map[panelId] = ctrl;
    panelCollapseState.registeredCtrl = ctrl;
    return ctrl;
  }

  function handlePanelCloseCleanup(panelId, opts) {
    const o = opts || {};
    const hostWin = panelCollapseState.hostWin || getHostWindowAndDoc(panelId).hostWin;
    const hostDoc = panelCollapseState.hostDoc || hostWin?.document || null;
    const liveParts = hostWin && hostDoc ? resolveHostDialogParts(hostWin, hostDoc, panelId) : null;
    const myDialog = panelCollapseState.trackedDialog || panelCollapseState.dialog;
    const myCtrl = panelCollapseState.registeredCtrl;
    const shared = getSharedController(hostWin, panelId);

    // A delayed pagehide from a replaced iframe must never tear down a newer live controller.
    if (o.fromPagehide && shared && shared !== myCtrl && shared.isAlive()) {
      const sharedDlg = shared.getDialog();
      if (sharedDlg && sharedDlg !== myDialog) {
        detachCollapsedWatchers();
        clearScheduledSettleTimers();
        detachHeaderPointerTracker();
        panelCollapseState.registeredCtrl = null;
        return true;
      }
    }

    clearPanelSelections(hostWin, liveParts?.iframe || panelCollapseState.iframe);

    if (shared && shared !== myCtrl) {
      const sharedDlg = shared.getDialog();
      if (!myDialog || sharedDlg === myDialog || !shared.isAlive()) {
        try { shared.destroy({ ...o, fromPagehide: false }); } catch (err) { recordHostDiagnostic('lifecycle', 'handlePanelCloseCleanup.destroyShared', err); }
      }
    }

    const dlg = panelCollapseState.dialog || panelCollapseState.trackedDialog || liveParts?.dialog || null;
    const frm = panelCollapseState.iframe || liveParts?.iframe || null;
    const keepTrackerForHiddenReuse = Boolean(
      o.keepTracker ||
      (
        !o.forceDetach &&
        !o.fromPagehide &&
        dlg &&
        dlg.isConnected !== false &&
        frm &&
        frm.isConnected !== false &&
        hostWin?.getComputedStyle?.(dlg)?.display === 'none'
      )
    );

    restoreExpandedPanelLayout(panelId, { forClose: true });
    panelCollapseState.expandedAnchor = null;
    panelCollapseState.beforeFold = null;
    panelCollapseState.expandingUntil = 0;
    try {
      const storage = (hostWin || (typeof window !== 'undefined' ? window : null))?.localStorage;
      storage?.removeItem?.(PANEL_FOLDED_STORAGE_KEY);
    } catch (err) {
      recordHostDiagnostic('storage', 'handlePanelCloseCleanup.removeFoldedKey', err);
    }

    if (!keepTrackerForHiddenReuse) {
      detachHeaderPointerTracker();
      const map = getSharedControllerMap(hostWin, false);
      if (map && map[panelId] && (map[panelId] === myCtrl || !map[panelId].isAlive())) {
        delete map[panelId];
      }
      panelCollapseState.registeredCtrl = null;
    }

    if (o.releaseFocus) {
      releaseHostFocusToCanvas(panelId, false);
    }
    return true;
  }

  function handleHostButtonCallback(panelId, button) {
    const btnName = String(button || '').toLowerCase();
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    const liveParts = hostWin && hostDoc ? resolveHostDialogParts(hostWin, hostDoc, panelId) : null;
    clearPanelSelections(hostWin || panelCollapseState.hostWin, liveParts?.iframe || panelCollapseState.iframe);

    if (btnName.includes('restore')) {
      restoreExpandedPanelLayout(panelId, { enterExpanding: true });
      scheduleExpandedSelfHeal(panelId);
      return;
    }
    if (/min|collaps|fold/.test(btnName)) {
      const collapsedNow = Boolean(liveParts?.dialog && isDialogCollapsed(hostWin, liveParts.dialog, liveParts.iframe));
      // An asynchronous unfold may report minimize before the body is visible.
      if (panelCollapseState.state === PANEL_STATE.EXPANDING) {
        if (!collapsedNow) {
          panelCollapseState.expandingUntil = 0;
          healExpandedDialog(panelId);
        } else if (Date.now() < panelCollapseState.expandingUntil) {
          return;
        } else {
          setPanelFsmState(PANEL_STATE.EXPANDED);
        }
      }
      const gesture = panelCollapseState.activeGesture;
      if ((panelCollapseState.active || gesture?.initialState === PANEL_STATE.COLLAPSED) && !collapsedNow) {
        if (gesture) gesture.resolved = true;
        restoreExpandedPanelLayout(panelId, { enterExpanding: true });
        healExpandedDialog(panelId);
        scheduleExpandedSelfHeal(panelId);
        return;
      }
      if (gesture?.initialState === PANEL_STATE.EXPANDED && collapsedNow) gesture.resolved = true;
      scheduleCollapsedPanelSync(panelId, { buttonRect: captureCollapseButtonRect(panelId) });
      return;
    }
    if (btnName.indexOf('max') >= 0) {
      if (panelCollapseState.active || panelCollapseState.state === PANEL_STATE.COLLAPSING) {
        restoreExpandedPanelLayout(panelId, { enterExpanding: true });
      }
      scheduleExpandedSelfHeal(panelId);
      return;
    }
    if (btnName.indexOf('close') >= 0) {
      handlePanelCloseCleanup(panelId, { releaseFocus: true });
    }
  }

  function attachHeaderPointerTracker(panelId) {
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    if (!hostWin || !hostDoc) return false;
    sanitizePanelStorage(hostWin);
    const parts = resolveHostDialogParts(hostWin, hostDoc, panelId);
    const { header: target, dialog, iframe } = parts;
    if (!iframe || !target?.addEventListener) return false;

    // Single-controller contract: if another realm (host vs iframe) already holds a
    // live controller for the SAME dialog & header, reuse it; if stale/different, detach it first.
    const existingShared = getSharedController(hostWin, panelId);
    if (existingShared && existingShared !== panelCollapseState.registeredCtrl) {
      if (
        existingShared.isAlive() &&
        existingShared.getDialog() === dialog &&
        existingShared.getHeader?.() === target &&
        target.getAttribute?.('data-eprjphys-tracking') === '1'
      ) {
        existingShared.revealHeal?.();
        return true;
      }
      try { existingShared.detachOnly?.(); } catch (err) { recordHostDiagnostic('lifecycle', 'attachHeaderPointerTracker.detachExisting', err); }
    }
    if (panelCollapseState.pointerTarget === target && panelCollapseState.trackedDialog === dialog) {
      if (panelCollapseState.state === PANEL_STATE.CLOSED && hostWin.getComputedStyle?.(dialog)?.display !== 'none') {
        setPanelFsmState(PANEL_STATE.EXPANDED);
        healExpandedDialog(panelId);
      }
      return true;
    }
    if (panelCollapseState.active && panelCollapseState.dialog !== dialog) {
      restoreExpandedPanelLayout(panelId);
    }
    detachHeaderPointerTracker();

    ensureCollapsedStylesheet(hostDoc);
    panelCollapseState.hostWin = hostWin;
    panelCollapseState.hostDoc = hostDoc;
    panelCollapseState.trackedDialog = dialog;
    panelCollapseState.iframe = iframe;
    if (!panelCollapseState.active) {
      setPanelFsmState(PANEL_STATE.EXPANDED);
      captureExpandedAnchor(hostWin, hostDoc, parts);
    }

    let suppressClick = false;
    const scheduleClearSuppressClick = () => {
      if (panelCollapseState.suppressClickTimer != null) clearTimeout(panelCollapseState.suppressClickTimer);
      if (typeof setTimeout === 'function') {
        panelCollapseState.suppressClickTimer = setTimeout(() => {
          panelCollapseState.suppressClickTimer = null;
          suppressClick = false;
        }, 0);
      } else {
        suppressClick = false;
      }
    };

    const rememberFold = (ev, current) => {
      const liveBtnRect = safeRect(current.collapseBtn);
      const point = { left: ev.clientX, top: ev.clientY, width: 0, height: 0 };
      const hasRealPoint = (ev.type !== 'click' || ev.detail !== 0) && isUsablePointRect(point, liveBtnRect);
      const validRect = hasRealPoint ? point :
        (isValidRect(liveBtnRect, 1, 1) ? liveBtnRect : panelCollapseState.expandedAnchor?.collapseBtnRect);
      if (validRect) {
        panelCollapseState.lastButtonRect = validRect;
        panelCollapseState.lastButtonTime = Date.now();
      }
      // Capture expanded geometry before native fold mutates the box.
      const anchor = captureExpandedAnchor(hostWin, hostDoc, current);
      if (anchor) {
        panelCollapseState.beforeFold = {
          dialog: current.dialog,
          styles: anchor.styles,
          width: anchor.nativeWidth,
        };
      }
    };

    const onDragStart = (ev) => {
      const el = normalizeEventElement(ev.target);
      if (el?.closest?.('input, textarea, [contenteditable="true"]')) return;
      ev.preventDefault();
    };

    const onSelectStart = (ev) => {
      const el = normalizeEventElement(ev.target);
      if (el?.closest?.('input, textarea, [contenteditable="true"]')) return;
      ev.preventDefault();
    };

    const onPointerDown = (ev) => {
      if (ev.button > 0 || ev.isPrimary === false) return;
      const targetEl = normalizeEventElement(ev.target);
      if (ev.type !== 'mousedown') {
        suppressClick = false;
        if (panelCollapseState.suppressClickTimer != null) {
          clearTimeout(panelCollapseState.suppressClickTimer);
          panelCollapseState.suppressClickTimer = null;
        }
      }
      // EDA may replace the controls on each fold, retaining the same header.
      const current = resolveHostDialogParts(hostWin, hostDoc, panelId);
      const onCollapseBtn = safeContains(current.collapseBtn, targetEl);
      const onCloseBtn = safeContains(current.closeBtn, targetEl);
      const onMaxBtn = safeContains(current.maxBtn, targetEl);
      const onEditable = Boolean(targetEl?.closest?.('input, textarea, [contenteditable="true"]'));

      if (onCollapseBtn || onCloseBtn || onMaxBtn || !onEditable) {
        clearPanelSelections(hostWin, current.iframe);
      }

      if (onCollapseBtn) {
        if (!panelCollapseState.activeGesture || ev.type === 'pointerdown') {
          panelCollapseState.activeGesture = {
            kind: panelCollapseState.active ? 'expand-button' : 'collapse-button',
            initialState: panelCollapseState.active ? PANEL_STATE.COLLAPSED : PANEL_STATE.EXPANDED,
            resolved: false,
            startedAt: Date.now(),
          };
        }
        if (!panelCollapseState.active && (ev.type !== 'mousedown' || !panelCollapseState.beforeFold)) {
          rememberFold(ev, current);
        }
        return;
      }
      if (!panelCollapseState.active) {
        if (ev.type === 'pointerdown') panelCollapseState.activeGesture = null;
        return;
      }

      if (current.buttons.some(b => safeContains(b, targetEl)) ||
          safeContains(current.controlsEl, targetEl) ||
          targetEl?.closest?.('button, [role="button"], a, input, select, textarea, [contenteditable="true"]')) return;

      // EDA also starts a document-wide drag on mousedown. Only one owner
      // may move the compact bar. Leave the native window buttons untouched.
      clearPanelSelections(hostWin, current.iframe);
      ev.preventDefault();
      ev.stopImmediatePropagation();
      if (ev.type === 'pointerdown') {
        startCollapsedDrag(panelId, target, ev, (stopType) => {
          // Only suppress the synthetic click fired on pointerup (and always clear on next tick).
          if (stopType === 'pointerup' || stopType === 'lostpointercapture') {
            suppressClick = true;
            scheduleClearSuppressClick();
          } else {
            suppressClick = false;
          }
        });
      }
    };

    const onHeaderClick = (ev) => {
      const targetEl = normalizeEventElement(ev.target);
      const current = resolveHostDialogParts(hostWin, hostDoc, panelId);
      const onCollapseBtn = safeContains(current.collapseBtn, targetEl);
      const onCloseBtn = safeContains(current.closeBtn, targetEl);
      const onMaxBtn = safeContains(current.maxBtn, targetEl);
      const onAnyControlBtn = onCollapseBtn || onCloseBtn || onMaxBtn || current.buttons.some(b => safeContains(b, targetEl));

      // Pointer capture still generates a click (and possibly a dblclick) on the dragged title.
      // Never swallow an independent button click on collapse/max/close.
      if (suppressClick && ev.detail !== 0 && !onAnyControlBtn) {
        ev.preventDefault();
        ev.stopImmediatePropagation();
        return;
      }
      if (ev.type === 'dblclick') return;

      if (onCloseBtn) {
        clearPanelSelections(hostWin, current.iframe);
        // Strip collapsed attrs/!important styles synchronously BEFORE native close can persist geometry.
        // If the close handler was a no-op/cancelled (dialog remains visible & collapsed), restore compact bar on microtask.
        const wasCollapsed = panelCollapseState.active && panelCollapseState.dialog === current.dialog;
        const savedBeforeClose = wasCollapsed ? {
          beforeFold: panelCollapseState.beforeFold,
          anchor: panelCollapseState.anchor ? { ...panelCollapseState.anchor } : null,
        } : null;
        if (wasCollapsed) {
          restoreExpandedPanelLayout(panelId);
        }
        const checkClosed = () => {
          const dlg = current.dialog;
          const hiddenOrGone =
            !dlg ||
            dlg.isConnected === false ||
            hostWin.getComputedStyle?.(dlg)?.display === 'none' ||
            dlg.hidden === true ||
            (current.iframe && current.iframe.isConnected === false);
          if (hiddenOrGone) {
            handlePanelCloseCleanup(panelId, { releaseFocus: false });
          } else if (wasCollapsed && isDialogCollapsed(hostWin, dlg, current.iframe)) {
            if (savedBeforeClose?.beforeFold) {
              panelCollapseState.beforeFold = savedBeforeClose.beforeFold;
            }
            const restoreAnchor = savedBeforeClose?.anchor
              ? { left: savedBeforeClose.anchor.left, top: savedBeforeClose.anchor.top, width: 0, height: 0 }
              : null;
            syncCollapsedPanelLayout(panelId, { requestFold: true, buttonRect: restoreAnchor });
          }
        };
        if (typeof setTimeout === 'function') setTimeout(checkClosed, 0);
        return;
      }

      if (onMaxBtn) {
        clearPanelSelections(hostWin, current.iframe);
        if (panelCollapseState.active || panelCollapseState.state === PANEL_STATE.COLLAPSING) {
          restoreExpandedPanelLayout(panelId, { enterExpanding: true });
        }
        scheduleExpandedSelfHeal(panelId);
        return;
      }

      if (!onCollapseBtn) return;
      clearPanelSelections(hostWin, current.iframe);
      const gesture = panelCollapseState.activeGesture;
      panelCollapseState.activeGesture = null;
      // Some hosts already toggle on mousedown.
      if (gesture?.resolved && Date.now() - gesture.startedAt < 1000) return;
      if (panelCollapseState.state === PANEL_STATE.EXPANDING && !isDialogCollapsed(hostWin, current.dialog, current.iframe)) {
        panelCollapseState.expandingUntil = 0;
        setPanelFsmState(PANEL_STATE.EXPANDED);
      }
      if (panelCollapseState.active || (panelCollapseState.state === PANEL_STATE.COLLAPSING && isDialogCollapsed(hostWin, current.dialog, current.iframe))) {
        // Release compact constraints before EDA measures the expanded dialog.
        restoreExpandedPanelLayout(panelId, { enterExpanding: true });
        scheduleExpandedSelfHeal(panelId);
        return;
      }
      rememberFold(ev, current);
      scheduleCollapsedPanelSync(panelId, { buttonRect: panelCollapseState.lastButtonRect });
    };

    const onHostPointerUp = () => {
      if (panelCollapseState.state === PANEL_STATE.EXPANDED && panelCollapseState.trackedDialog === dialog) {
        const current = resolveHostDialogParts(hostWin, hostDoc, panelId);
        captureExpandedAnchor(hostWin, hostDoc, current);
      }
    };

    target.addEventListener('pointerdown', onPointerDown, true);
    target.addEventListener('mousedown', onPointerDown, true);
    target.addEventListener('click', onHeaderClick, true);
    target.addEventListener('dblclick', onHeaderClick, true);
    target.addEventListener('dragstart', onDragStart, true);
    target.addEventListener('selectstart', onSelectStart, true);
    hostDoc.addEventListener?.('mouseup', onHostPointerUp, true);
    setAttrSafe(target, 'data-eprjphys-tracking', '1');
    panelCollapseState.pointerTarget = target;
    registerSharedController(hostWin, panelId);

    if (typeof hostWin.addEventListener === 'function') {
      panelCollapseState.expandedResizeHandler = () => {
        if (panelCollapseState.state === PANEL_STATE.EXPANDED || panelCollapseState.state === PANEL_STATE.EXPANDING) {
          healExpandedDialog(panelId);
        }
      };
      try {
        hostWin.addEventListener('resize', panelCollapseState.expandedResizeHandler);
      } catch (err) {
        recordHostDiagnostic('dom', 'attachHeaderPointerTracker.expandedResize', err);
      }
    }

    const sync = () => {
      if (panelCollapseState.reapplying) return;
      if (panelCollapseState.pointerTarget !== target) return;
      if (target.isConnected === false && !attachHeaderPointerTracker(panelId)) return;
      if (panelCollapseState.state === PANEL_STATE.CLOSED) {
        const dlgCs = hostWin.getComputedStyle?.(dialog);
        if (dialog.isConnected !== false && dlgCs?.display !== 'none' && dialog.hidden !== true && !isDialogCollapsed(hostWin, dialog, iframe)) {
          setPanelFsmState(PANEL_STATE.EXPANDED);
          healExpandedDialog(panelId);
        }
        return;
      }
      if (panelCollapseState.state === PANEL_STATE.EXPANDING) {
        if (!isDialogCollapsed(hostWin, dialog, iframe)) {
          healExpandedDialog(panelId);
        }
        return;
      }
      if (panelCollapseState.state === PANEL_STATE.EXPANDED && !panelCollapseState.foldRequest) {
        const current = resolveHostDialogParts(hostWin, hostDoc, panelId);
        captureExpandedAnchor(hostWin, hostDoc, current);
        return;
      }
      syncCollapsedPanelLayout(panelId);
    };
    const resize = hostWin.ResizeObserver && new hostWin.ResizeObserver(sync);
    resize?.observe(iframe);
    resize?.observe(dialog);
    // A hidden iframe can have suspended timers and never receive a resize.
    // Observe its host body directly so folding works even without SDK callbacks.
    const changes = hostWin.MutationObserver && new hostWin.MutationObserver(sync);
    changes?.observe(dialog, { childList: true, subtree: true, attributes: true, attributeFilter: ['style', 'class', 'hidden'] });
    const body = iframe.parentElement;
    if (body && body !== dialog) {
      changes?.observe(body, { childList: true, subtree: true, attributes: true, attributeFilter: ['style', 'class', 'hidden'] });
    }
    panelCollapseState.detachTracker = () => {
      resize?.disconnect();
      changes?.disconnect();
      target.removeEventListener('pointerdown', onPointerDown, true);
      target.removeEventListener('mousedown', onPointerDown, true);
      target.removeEventListener('click', onHeaderClick, true);
      target.removeEventListener('dblclick', onHeaderClick, true);
      target.removeEventListener('dragstart', onDragStart, true);
      target.removeEventListener('selectstart', onSelectStart, true);
      hostDoc.removeEventListener?.('mouseup', onHostPointerUp, true);
      removeAttrSafe(target, 'data-eprjphys-tracking');
    };
    // Self-heal immediately if the newly attached expanded window started offscreen.
    if (!panelCollapseState.active) {
      healExpandedDialog(panelId);
    }
    return true;
  }

  function scheduleAttachHeaderPointerTracker(panelId) {
    if (isStoreHostDomDisabled() || typeof window === 'undefined') return;
    let attempts = 0;
    const tryAttach = () => {
      panelCollapseState.attachTimer = null;
      if (attachHeaderPointerTracker(panelId) || ++attempts >= 8 || typeof setTimeout !== 'function') return;
      panelCollapseState.attachTimer = setTimeout(tryAttach, attempts === 1 ? 50 : 200);
    };
    if (panelCollapseState.attachTimer != null) clearTimeout(panelCollapseState.attachTimer);
    tryAttach();
  }

  function captureCollapseButtonRect(panelId) {
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    const parts = hostWin && hostDoc ? resolveHostDialogParts(hostWin, hostDoc, panelId) : null;
    const liveBtnRect = parts ? safeRect(parts.collapseBtn) : null;
    if (
      panelCollapseState.lastButtonRect &&
      Date.now() - panelCollapseState.lastButtonTime < 1500 &&
      isUsablePointRect(panelCollapseState.lastButtonRect, liveBtnRect)
    ) {
      return panelCollapseState.lastButtonRect;
    }
    if (isValidRect(liveBtnRect, 1, 1)) {
      return liveBtnRect;
    }
    if (isValidRect(panelCollapseState.expandedAnchor?.collapseBtnRect, 1, 1)) {
      return panelCollapseState.expandedAnchor.collapseBtnRect;
    }
    return null;
  }

  function restoreExpandedPanelLayout(_panelId, opts) {
    const o = opts || {};
    detachCollapsedWatchers();
    clearScheduledSettleTimers();
    panelCollapseState.foldRequest = null;
    const dlg = panelCollapseState.dialog;
    if (dlg) {
      const inner = panelCollapseState.nativeDialog;
      const isMax = inner?.dataset?.maximized === 'true';
      if (inner) {
        removeAttrSafe(inner, 'data-eprjphys-native-dialog');
        const restoreW =
          (panelCollapseState.beforeFold?.dialog === dlg && parsePositivePx(panelCollapseState.beforeFold.width) >= EXPANDED_MIN_WIDTH
            ? panelCollapseState.beforeFold.width
            : '') ||
          (panelCollapseState.expandedAnchor?.dialog === dlg && parsePositivePx(panelCollapseState.expandedAnchor.nativeWidth) >= EXPANDED_MIN_WIDTH
            ? panelCollapseState.expandedAnchor.nativeWidth
            : '');
        if (!isMax && restoreW) {
          inner.style.width = restoreW;
        }
      }
      const snapToRestore =
        panelCollapseState.savedDialogStyles ||
        (panelCollapseState.expandedAnchor?.dialog === dlg ? panelCollapseState.expandedAnchor.styles : null);
      restoreElementStyles(dlg, snapToRestore, isMax);
      panelCollapseState.beforeFold = null;
      panelCollapseState.nativeDialog = null;
      removeAttrSafe(dlg, 'data-eprjphys-collapsed');
      removeAttrSafe(dlg, 'data-eprjphys-floating');
    }
    const frm = panelCollapseState.iframe;
    if (frm && panelCollapseState.savedIframeInert !== undefined) {
      try { frm.inert = Boolean(panelCollapseState.savedIframeInert); } catch (err) { recordHostDiagnostic('dom', 'restoreExpandedPanelLayout.restoreInert', err); }
      panelCollapseState.savedIframeInert = undefined;
    }
    tagCollapsedHeader(null);
    panelCollapseState.lastButtonRect = null;
    panelCollapseState.lastButtonTime = 0;
    panelCollapseState.dialog = null;
    panelCollapseState.savedDialogStyles = null;
    panelCollapseState.targetRect = null;
    panelCollapseState.anchor = null;
    if (o.forClose) {
      panelCollapseState.expandingUntil = 0;
      setPanelFsmState(PANEL_STATE.CLOSED);
    } else if (o.enterExpanding) {
      panelCollapseState.expandingUntil = Date.now() + EXPANDING_SETTLE_MS;
      setPanelFsmState(PANEL_STATE.EXPANDING);
    } else {
      panelCollapseState.expandingUntil = 0;
      setPanelFsmState(PANEL_STATE.EXPANDED);
    }
    return true;
  }

  function reclampCollapsedPanel() {
    if (!panelCollapseState.active || !panelCollapseState.dialog) return;
    const hostWin = panelCollapseState.hostWin || (typeof window !== 'undefined' ? window : null);
    if (!hostWin || !hostWin.document) return;
    const hostDoc = hostWin.document;
    const dlgRect = safeRect(panelCollapseState.dialog);
    const curRect =
      (isValidRect(dlgRect, 40, 16) ? dlgRect : null) ||
      safeRect(panelCollapseState.header) ||
      dlgRect;
    if (!curRect) return;
    const anchor = panelCollapseState.anchor;
    if (!anchor) return;
    const clamped = computeCollapsedBarRect({
      width: anchor.preferredWidth,
      height: panelCollapseState.targetRect.height,
      buttonRect: anchor,
      ...getViewportSize(hostWin, hostDoc),
    });
    panelCollapseState.targetRect = clamped;
    if (Math.abs(clamped.left - curRect.left) > 1 || Math.abs(clamped.top - curRect.top) > 1 ||
        Math.abs(curRect.width - clamped.width) > 2) {
      applyDialogPosition(hostWin, hostDoc, panelCollapseState.dialog, clamped);
    }
  }

  function tagCollapsedHeader(parts) {
    const state = panelCollapseState;
    const directBtns = parts && (parts.nativeDialog || !parts.controlsEl) ? parts.buttons : [];
    const frameEls = [];
    if (parts?.header && safeContains(parts.dialog, parts.header)) {
      for (let el = parts.header.parentElement; el && el !== parts.dialog; el = el.parentElement) {
        frameEls.push(el);
      }
    }
    const hiddenEls = parts?.extraElements || [];
    for (const [key, attr] of [['header', 'header'], ['titleEl', 'title'], ['controlsEl', 'controls']]) {
      const node = parts?.[key] || null;
      if (state[key] === node) continue;
      removeAttrSafe(state[key], 'data-eprjphys-collapse-' + attr);
      setAttrSafe(node, 'data-eprjphys-collapse-' + attr, '1');
      state[key] = node;
    }
    for (const [key, nodes, attr] of [['frameEls', frameEls, 'frame'], ['directBtns', directBtns, 'btn'], ['hiddenEls', hiddenEls, 'hidden']]) {
      for (const old of state[key]) {
        if (!nodes.includes(old)) removeAttrSafe(old, 'data-eprjphys-collapse-' + attr);
      }
      for (const node of nodes) {
        if (!state[key].includes(node)) setAttrSafe(node, 'data-eprjphys-collapse-' + attr, '1');
      }
      state[key] = nodes;
    }
  }

  function isDialogCollapsed(hostWin, dialog, iframe) {
    // A short positioning wrapper alone says nothing about the visible panel.
    const content = safeRect(iframe);
    if (content && content.width > 0 && content.height >= PANEL_COLLAPSE_MIN_PX) return false;
    const bounds = safeRect(dialog);
    const style = hostWin.getComputedStyle?.(dialog);
    if (style?.visibility === 'hidden' || style?.display === 'none' || style?.opacity === '0') return false;
    const body = dialog.id?.endsWith('_dialog_box') && iframe?.parentElement;
    // A hidden window has no visible header either. A native positioning
    // anchor can have no box while its absolutely positioned header is live.
    if (bounds && (!bounds.width || !bounds.height)) {
      const header = body && safeRect(body.previousElementSibling);
      if (!header?.width || !header.height) return false;
    }
    if (body && safeContains(body, iframe)) return body.hidden || hostWin.getComputedStyle(body).display === 'none';
    return Boolean(
      content && content.height < PANEL_COLLAPSE_MIN_PX &&
      bounds && bounds.height > 0 && bounds.height < PANEL_COLLAPSE_MIN_PX
    );
  }

  function resolveValidCollapseAnchor(hostDoc, parts, providedBtnRect, dialogRect, headerRect) {
    const liveBtnRect = safeRect(parts.collapseBtn);
    if (isUsablePointRect(providedBtnRect, liveBtnRect)) return providedBtnRect;
    if (
      panelCollapseState.lastButtonRect &&
      Date.now() - panelCollapseState.lastButtonTime < 1500 &&
      isUsablePointRect(panelCollapseState.lastButtonRect, liveBtnRect)
    ) {
      return panelCollapseState.lastButtonRect;
    }
    if (isValidRect(liveBtnRect, 1, 1)) return liveBtnRect;
    const cachedBtn = panelCollapseState.expandedAnchor?.collapseBtnRect;
    if (isValidRect(cachedBtn, 1, 1)) return cachedBtn;
    if (isValidRect(headerRect, 80, 16)) {
      return {
        left: headerRect.right - Math.min(64, Math.max(24, headerRect.width * 0.1)),
        top: headerRect.top,
        width: 28,
        height: headerRect.height,
      };
    }
    const cachedDlg = panelCollapseState.expandedAnchor?.dialogRect;
    if (isValidRect(cachedDlg, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT)) {
      return {
        left: cachedDlg.right - 64,
        top: cachedDlg.top,
        width: 28,
        height: COLLAPSED_BAR_DEFAULT_HEIGHT,
      };
    }
    if (isValidRect(dialogRect, 80, 16)) {
      return {
        left: dialogRect.right - Math.min(64, Math.max(24, dialogRect.width * 0.1)),
        top: dialogRect.top,
        width: 28,
        height: Math.min(dialogRect.height, COLLAPSED_BAR_DEFAULT_HEIGHT),
      };
    }
    return null;
  }

  function syncCollapsedPanelLayout(panelId, opts) {
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    if (!hostWin || !hostDoc) return null;
    const parts = resolveHostDialogParts(hostWin, hostDoc, panelId);
    const { iframe, dialog, header, controlsEl, buttons } = parts;
    if (!dialog) return null;
    // Only the tracker that captured the pointer owns this dialog's layout.
    const tracker = header || dialog;
    if (tracker.getAttribute?.('data-eprjphys-tracking') === '1' &&
        tracker !== panelCollapseState.pointerTarget) return null;

    // HARD GUARD: EXPANDING -> COLLAPSING is forbidden while settling an unfold!
    if (panelCollapseState.state === PANEL_STATE.EXPANDING) {
      if (!isDialogCollapsed(hostWin, dialog, iframe)) {
        panelCollapseState.expandingUntil = 0;
        healExpandedDialog(panelId);
        return { collapsed: false };
      }
      if (Date.now() < panelCollapseState.expandingUntil) {
        return { collapsed: false };
      }
    }

    // A hidden iframe is normal during startup, remounts and host tab changes.
    // Observers can confirm a requested fold but must never initiate one.
    if (opts?.requestFold && !panelCollapseState.active) {
      setPanelFsmState(PANEL_STATE.COLLAPSING);
      panelCollapseState.foldRequest = { dialog, iframe, until: Date.now() + 1200 };
    }
    const request = panelCollapseState.foldRequest;
    if (!panelCollapseState.active && (!request || request.dialog !== dialog ||
        request.iframe !== iframe || Date.now() > request.until)) {
      if (panelCollapseState.state === PANEL_STATE.COLLAPSING && (!request || Date.now() > request.until)) {
        panelCollapseState.foldRequest = null;
        setPanelFsmState(PANEL_STATE.EXPANDED);
      }
      return { collapsed: false };
    }
    const collapsed = isDialogCollapsed(hostWin, dialog, iframe);
    if (!collapsed) {
      if (panelCollapseState.active) {
        restoreExpandedPanelLayout(panelId, { enterExpanding: true });
        healExpandedDialog(panelId);
      }
      return { collapsed: false };
    }

    clearPanelSelections(hostWin, iframe);

    if (!header) {
      if (iframe) returnPanelFocus(hostWin, iframe, dialog);
      return { collapsed: true };
    }
    if (panelCollapseState.active && panelCollapseState.dialog === dialog) {
      const controlsChanged = parts.nativeDialog && (panelCollapseState.controlsEl !== controlsEl ||
        panelCollapseState.directBtns.length !== buttons.length ||
        buttons.some((btn, index) => btn !== panelCollapseState.directBtns[index]));
      tagCollapsedHeader(parts);
      if (controlsChanged) {
        // A late-mounted close button needs room without resetting the drag anchor.
        panelCollapseState.anchor.preferredWidth = measureCompactWidth(hostDoc, parts);
      }
      if (dialog.getAttribute?.('data-eprjphys-collapsed') !== '1') {
        setAttrSafe(dialog, 'data-eprjphys-collapsed', '1');
      }
      if (!panelCollapseState.stopDrag) reclampCollapsedPanel();
      const activeEl = hostDoc.activeElement;
      if (activeEl && (activeEl === iframe || activeEl === dialog || safeContains(dialog, activeEl))) {
        returnPanelFocus(hostWin, iframe, dialog);
      }
      return { collapsed: true, rect: panelCollapseState.targetRect };
    }
    if (typeof dialog.getAttribute === 'function' && dialog.getAttribute('data-eprjphys-collapsed') === '1') {
      return { collapsed: true, rect: safeRect(dialog) };
    }

    ensureCollapsedStylesheet(hostDoc);
    const dialogRect = safeRect(dialog);
    const headerRect = safeRect(header);
    const providedBtnRect = opts && opts.buttonRect ? opts.buttonRect : null;
    const buttonRect = resolveValidCollapseAnchor(hostDoc, parts, providedBtnRect, dialogRect, headerRect);

    // Prefer verified pre-fold EXPANDED styles; never snapshot corrupted collapsed coordinates if valid anchor exists.
    const savedStyles =
      (panelCollapseState.beforeFold?.dialog === dialog && panelCollapseState.beforeFold.styles) ||
      (panelCollapseState.expandedAnchor?.dialog === dialog && panelCollapseState.expandedAnchor.styles) ||
      snapshotElementStyles(dialog);

    if (parts.nativeDialog) {
      panelCollapseState.nativeDialog = parts.nativeDialog;
      setAttrSafe(parts.nativeDialog, 'data-eprjphys-native-dialog', '1');
    }
    const position = hostWin.getComputedStyle?.(dialog)?.position;
    if (position && position !== 'absolute' && position !== 'fixed') {
      setAttrSafe(dialog, 'data-eprjphys-floating', '1');
    }
    // Measure after switching to the compact styles. Otherwise a hidden close
    // control contributes zero width, and the native maximum clips its icon.
    setAttrSafe(dialog, 'data-eprjphys-collapsed', '1');
    tagCollapsedHeader(parts);
    const targetWidth = measureCompactWidth(hostDoc, parts);
    const targetHeight =
      (headerRect && headerRect.height > 0 && headerRect.height < PANEL_COLLAPSE_MIN_PX
        ? headerRect.height
        : 0) ||
      (dialogRect && dialogRect.height > 0 && dialogRect.height < PANEL_COLLAPSE_MIN_PX
        ? dialogRect.height
        : COLLAPSED_BAR_DEFAULT_HEIGHT);

    const { viewportWidth, viewportHeight } = getViewportSize(hostWin, hostDoc);
    const rect = computeCollapsedBarRect({
      width: targetWidth,
      height: targetHeight,
      buttonRect,
      dialogRect: isValidRect(dialogRect, 80, 16) ? dialogRect : panelCollapseState.expandedAnchor?.dialogRect,
      viewportWidth,
      viewportHeight,
    });

    applyDialogPosition(hostWin, hostDoc, dialog, rect);

    setPanelFsmState(PANEL_STATE.COLLAPSED);
    panelCollapseState.foldRequest = null;
    panelCollapseState.hostWin = hostWin;
    panelCollapseState.hostDoc = hostDoc;
    panelCollapseState.dialog = dialog;
    panelCollapseState.iframe = iframe;
    panelCollapseState.savedDialogStyles = savedStyles;
    panelCollapseState.targetRect = rect;
    panelCollapseState.anchor = {
      left: rect.anchorX, top: rect.anchorY, width: 0, height: 0, preferredWidth: targetWidth,
    };
    if (iframe) {
      try {
        if (panelCollapseState.savedIframeInert === undefined) {
          panelCollapseState.savedIframeInert = Boolean(iframe.inert);
        }
        iframe.inert = true;
      } catch (err) {
        recordHostDiagnostic('dom', 'syncCollapsedPanelLayout.setInert', err);
      }
    }

    detachCollapsedWatchers();
    if (typeof hostWin.addEventListener === 'function') {
      panelCollapseState.resizeHandler = () => reclampCollapsedPanel();
      try {
        hostWin.addEventListener('resize', panelCollapseState.resizeHandler);
      } catch (err) {
        recordHostDiagnostic('dom', 'syncCollapsedPanelLayout.addResize', err);
      }
    }
    if (typeof dialog.addEventListener === 'function') {
      panelCollapseState.collapsedFocusHandler = () => {
        if (!panelCollapseState.active) return;
        const release = () => {
          if (!panelCollapseState.active) return;
          const activeEl = hostDoc.activeElement;
          if (activeEl && (activeEl === iframe || activeEl === dialog || safeContains(dialog, activeEl))) {
            returnPanelFocus(hostWin, iframe, dialog);
          }
        };
        if (typeof setTimeout === 'function') setTimeout(release, 0);
        else release();
      };
      try {
        dialog.addEventListener('focusin', panelCollapseState.collapsedFocusHandler, true);
      } catch (err) {
        recordHostDiagnostic('dom', 'syncCollapsedPanelLayout.addFocusin', err);
      }
    }
    /* @@BEGIN_DEV_HOST_DOM */
    const keyTarget = typeof hostWin.addEventListener === 'function' ? hostWin : hostDoc;
    if (typeof keyTarget.addEventListener === 'function') {
      panelCollapseState.collapsedKeyHandler = (ev) => {
        if (!panelCollapseState.active || ev?.key !== 'Escape' || ev.__eprjphysForwarded ||
            ev.defaultPrevented || ev.isComposing || ev.repeat) return;
        // Let native canvas and editor events through. Only reroute keys lost
        // to the folded panel or to the unfocused host document/window.
        const target = ev.target;
        const unowned = target === hostWin || target === hostDoc ||
          target === hostDoc.body || target === hostDoc.documentElement;
        if (!unowned && target !== iframe && target !== dialog && !safeContains(dialog, target)) return;
        // Keep the original, trusted key event for EDA's native PCB dispatcher.
        // Only older hosts without the native modal wrapper need a canvas relay.
        const root = dialog.closest?.(EDA_PANEL_ROOT);
        if (root && hostWin.getComputedStyle?.(root)?.display === 'grid') {
          returnPanelFocus(hostWin, iframe, dialog);
          return;
        }
        returnPanelFocus(hostWin, iframe, dialog, null, (win, doc, canvas) => {
          if (!canvas) return;
          ev.preventDefault?.();
          ev.stopImmediatePropagation?.();
          dispatchEscapeToHostCanvas(win, doc, canvas);
        });
      };
      try {
        keyTarget.addEventListener('keydown', panelCollapseState.collapsedKeyHandler, true);
        panelCollapseState.collapsedKeyTarget = keyTarget;
      } catch (err) {
        recordHostDiagnostic('dom', 'syncCollapsedPanelLayout.addKeydown', err);
      }
    }
    /* @@END_DEV_HOST_DOM */
    if (typeof hostWin.MutationObserver === 'function') {
      try {
        const mo = new hostWin.MutationObserver(() => {
          if (!panelCollapseState.active || panelCollapseState.reapplying || !panelCollapseState.dialog) return;
          const curStyle = hostWin.getComputedStyle?.(dialog);
          if (curStyle?.display === 'none' || dialog.hidden === true || dialog.isConnected === false) {
            restoreExpandedPanelLayout(panelId, { forClose: true });
            return;
          }
          if (iframe && !isDialogCollapsed(hostWin, dialog, iframe)) {
            restoreExpandedPanelLayout(panelId, { enterExpanding: true });
            healExpandedDialog(panelId);
            return;
          }
          if (!panelCollapseState.stopDrag) reclampCollapsedPanel();
          // Discard our own style mutations, including fractional host rounding.
          mo.takeRecords();
        });
        mo.observe(dialog, { attributes: true, attributeFilter: ['style', 'class', 'hidden'] });
        panelCollapseState.mutationObserver = mo;
      } catch (err) {
        recordHostDiagnostic('dom', 'syncCollapsedPanelLayout.mutationObserver', err);
      }
    }
    // Including iframe-only operation: a display:none child may never receive
    // its own resize event or a button callback from the extension worker.
    returnPanelFocus(hostWin, iframe, dialog);
    return { collapsed: true, rect };
  }

  function measureCompactWidth(hostDoc, parts) {
    return computeCollapsedBarWidth({
      titleWidth: measureTitleIntrinsicWidth(hostDoc, parts.titleEl) || 68,
      controlsWidth: measureControlsWidth(parts.controlsEl, parts.buttons) || 96,
    });
  }

  function scheduleCollapsedPanelSync(panelId, opts) {
    if (typeof window === 'undefined') return;
    clearScheduledCollapsedSyncTimers();
    syncCollapsedPanelLayout(panelId, { ...opts, requestFold: true });
    if (typeof setTimeout === 'function') {
      const delays = [0, 32, 100, 250];
      for (let i = 0; i < delays.length; i += 1) {
        const tid = setTimeout(() => {
          syncCollapsedPanelLayout(panelId, opts);
        }, delays[i]);
        panelCollapseState.syncTimers.push(tid);
      }
    }
  }

  function releaseHostFocusToCanvas(panelId, requireCollapsed) {
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    if (!hostDoc) return false;
    const { iframe, dialog } = resolveHostDialogParts(hostWin, hostDoc, panelId);
    const root = panelCollapseState.dialog || dialog;
    if (requireCollapsed && (!iframe || !isElementVisuallyCollapsed(hostWin, iframe))) return false;
    return returnPanelFocus(hostWin, iframe, root);
  }

  const PANEL_ID = 'eprjphys_main_panel';
  let panelOpenedOnce = false;
  let revealInFlight = null;

  function onWindowButton(button) {
    if (typeof window !== 'undefined') {
      const shared = getSharedController(window, PANEL_ID);
      if (shared?.isAlive()) shared.onButtonCallback(button);
      else handleHostButtonCallback(PANEL_ID, button);
    }
    if (button !== 'close') return;
    panelOpenedOnce = false;
    hostLease.notePanelClosed();
  }

  function eprjphysWorkbenchReveal() {
    if (!revealInFlight) {
      revealInFlight = revealWorkbench().finally(() => { revealInFlight = null; });
    }
    return revealInFlight;
  }

  async function revealWorkbench() {
    let frames;
    try { frames = typeof eda !== 'undefined' && eda?.sys_IFrame; } catch (err) { recordHostDiagnostic('eda', 'revealWorkbench.sys_IFrame', err); }
    if (!frames) {
      showInfo('当前环境不支持工作台窗口，请在 EDA 专业版 4.1+ 中运行。', 'EprjPhys');
      return false;
    }

    // Only an in-process PCB canvas can accept focus and a forwarded Escape.
    // SDK workers and isolated PCB frames use the hide/show command exclusively.
    const directCanvas = typeof window !== 'undefined' && !!window.document &&
      Boolean(findHostCanvasFocusTarget(window.document, null));
    if (directCanvas && panelOpenedOnce && panelCollapseState.active) {
      const parts = resolveHostDialogParts(window, window.document, PANEL_ID);
      if (parts.collapseBtn?.click && isDialogCollapsed(window, parts.dialog, parts.iframe)) {
        parts.collapseBtn.click();
        scheduleExpandedSelfHeal(PANEL_ID);
        return true;
      }
    }
    // Reuse the live iframe. A worker restart can leave a window behind, and
    // EDA may have closed a known window without delivering its close callback.
    const show = () => frames.showIFrame?.(PANEL_ID);
    const open = () => frames.openIFrame?.('/iframe/index.html', 1080, 720, PANEL_ID, {
      title: 'EprjPhys',
      grayscaleMask: false,
      maximizeButton: true,
      resizable: true,
      minimizeButton: directCanvas,
      minimizeStyle: 'constricted',
      buttonCallbackFn: onWindowButton,
      onBeforeCloseCallFn: () => {
        onWindowButton('close');
        return true;
      },
    });
    for (const act of panelOpenedOnce ? [show, open] : [open, show]) {
      let timeout;
      try {
        // Subscribe directly to the SDK's promise, which may live in a
        // different realm. Give its settled callbacks priority over timeout.
        const ok = await new Promise((resolve, reject) => {
          const request = act();
          if (!request?.then) return resolve(request);
          request.then(resolve, reject);
          timeout = setTimeout(() => Promise.resolve().then(() => resolve(null)), 5000);
        });
        if (ok === null) break; // Unknown result. Do not issue a competing request.
        if (ok !== true) continue;
        if (typeof window !== 'undefined' && window.document) {
          const { iframe } = findHostPanelIframe(window.document, PANEL_ID);
          if (iframe) {
            if (act === show) {
              try { iframe.contentWindow?.EprjPhysShell?.markPanelExpanded?.(); } catch (err) { recordHostDiagnostic('dom', 'revealWorkbench.markPanelExpanded', err); }
              getSharedController(window, PANEL_ID)?.onButtonCallback('restore');
            }
            scheduleAttachHeaderPointerTracker(PANEL_ID);
          }
        }
        panelOpenedOnce = true;
        hostLease.notePanelOpened();
        const panelBridgeOrigin = getSavedBridgeUrl();
        if (panelBridgeOrigin && isLoopbackEndpointUrl(panelBridgeOrigin)) {
          const cachedTok = bridgeSessionTokens.get(panelBridgeOrigin);
          if (cachedTok && cachedTok.token) {
            publishBridgeSessionToken(panelBridgeOrigin, cachedTok.token, cachedTok.instanceId);
          } else {
            fetchBridgeSessionToken(panelBridgeOrigin).catch(() => {});
          }
        }
        return true;
      } catch (_) {
        // A duplicate open may reject instead of returning false.
      } finally {
        clearTimeout(timeout);
      }
    }
    if (directCanvas) {
      const { iframe, dialog } = resolveHostDialogParts(window, window.document, PANEL_ID);
      if (iframe && dialog && dialog.isConnected && !isDialogCollapsed(window, dialog, iframe)) {
        scheduleAttachHeaderPointerTracker(PANEL_ID);
        getSharedController(window, PANEL_ID)?.revealHeal?.();
        healExpandedDialog(PANEL_ID);
        scheduleExpandedSelfHeal(PANEL_ID);
        panelOpenedOnce = true;
        hostLease.notePanelOpened();
        return true;
      }
    }
    showInfo('EDA 未能显示 EprjPhys 工作台，请从顶栏菜单重试。', 'EprjPhys');
    return false;
  }

  return {
    activate,
    deactivate,
    eprjphysWorkbenchReveal,
    getBuildInfo,
    getClientIdentity,
    sendBridgeHeartbeat,
    packJsonEnvelope,
    unpackJsonEnvelope,
    validateLoopbackOtaOrigin,
    validateEngineEndpointUrl,
    encodeBoard,
    sameEditorSource,
    BridgeProtocol,
    BoardLoadWorker,
    computeCollapsedBarWidth,
    computeCollapsedBarRect,
    clampRectToViewport,
    syncCollapsedPanelLayout,
    restoreExpandedPanelLayout,
    COLLAPSED_BAR_CSS,
    PANEL_STATE,
    getHostDiagnostics,
    clearHostDiagnostics,
  };
})();
