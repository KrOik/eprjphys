  // ===== Shared Host & Iframe Bridge Protocol (Single Source of Truth) =====
  // Canonical JSON envelope codec, cross-realm board byte & ZIP signature helpers,
  // EasyEDA Pro volatile-tolerant editor-source fingerprinting, and single-owner
  // host/panel lease coordination shared identically by dist/index.js and iframe.

  // BEGIN shared bridge protocol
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
    const EXPORT_EXT_RE = /\.(?:epro2|epcb2|epru|eprj3|kicad_pcb)$/i;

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

    function sameEditorSourceStreaming(a, b) {
      let ca = 0;
      let cb = 0;
      let compared = 0;
      while (true) {
        const ra = nextNonVolatileLine(a, ca);
        const rb = nextNonVolatileLine(b, cb);
        if (!ra && !rb) return compared > 0;
        if (!ra || !rb) return false;
        ca = ra.next;
        cb = rb.next;
        compared += 1;
        if (ra.line === rb.line) continue;
        const la = ra.line.endsWith('|') ? ra.line.slice(0, -1) : ra.line;
        const lb = rb.line.endsWith('|') ? rb.line.slice(0, -1) : rb.line;
        if (la === lb && ra.line[0] === '{' && ra.line.includes('||')) continue;
        const fa = canonicalizeSingleLine(ra.line, ra.isLast);
        if (fa === null) return false;
        const fb = canonicalizeSingleLine(rb.line, rb.isLast);
        if (fb === null) return false;
        if (fa !== fb) return null;
      }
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
      sameEditorSource,
      encodePanelLease,
      decodePanelLease,
      createHostLeaseCoordinator,
      createPanelLeasePublisher,
      createBridgeProtocol,
    };
  }
  const BridgeProtocol = createBridgeProtocol();
  // END shared bridge protocol

  if (typeof module !== 'undefined' && module && module.exports) {
    module.exports = BridgeProtocol;
  } else if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
    globalThis.BridgeProtocol = BridgeProtocol;
  }
