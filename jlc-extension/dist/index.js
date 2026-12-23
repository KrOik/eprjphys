var edaEsbuildExportName = (() => {
  'use strict';

  const EXTENSION_VERSION = '__EPRJPHYS_VERSION__';
  const OFFICIAL_RELEASE_KEY_ID = '0de81f3d7120800d';
  const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:49620';
  const BRIDGE_URL_STORAGE_KEY = 'eprjphys_bridge_url';
  const BRIDGE_URL_REMEMBER_REMOTE_KEY = 'eprjphys_bridge_url_remember_remote';
  const LOCALHOST_URL_RE = /^https?:\/\/(?:127\.0\.0\.1|localhost)(?::\d{1,5})?$/i;
  const BUILD_STAMP_TOKEN = '__EPRJPHYS_BUILD_STAMP__';
  const BUILD_STAMP =
    BUILD_STAMP_TOKEN.indexOf('__EPRJPHYS_') === 0 ? 'source' : BUILD_STAMP_TOKEN;
  const DIST_SEAL_TOKEN = '__EPRJPHYS_DIST_SEAL__';
  const DIST_SEAL =
    DIST_SEAL_TOKEN.indexOf('__EPRJPHYS_') === 0 ? '' : DIST_SEAL_TOKEN;
  const BUILD_CHANNEL_TOKEN = '__EPRJPHYS_BUILD_CHANNEL__';
  const ATTESTATION_FP_TOKEN = '__EPRJPHYS_ATTESTATION_FP__';
  const ATTESTATION_FP =
    ATTESTATION_FP_TOKEN.indexOf('__EPRJPHYS_') === 0 ? '' : ATTESTATION_FP_TOKEN;
  const IS_VERIFIED_RELEASE =
    BUILD_CHANNEL_TOKEN === 'release' &&
    ATTESTATION_FP.indexOf(OFFICIAL_RELEASE_KEY_ID + ':') === 0;
  const BUILD_CHANNEL = IS_VERIFIED_RELEASE ? 'release' : 'dev';
  const IS_DEV_BUILD = !IS_VERIFIED_RELEASE;
  const EFFECTIVE_VERSION = IS_DEV_BUILD
    ? EXTENSION_VERSION.indexOf('-dev') >= 0
      ? EXTENSION_VERSION
      : EXTENSION_VERSION + '-dev'
    : EXTENSION_VERSION;
  const LOOPBACK_ORIGIN_RE = /^http:\/\/(?:127\.0\.0\.1|localhost)(?::([0-9]{1,5}))?\/?$/i;

  function validateEngineEndpointUrl(rawUrl) {
    if (typeof rawUrl !== 'string') return null;
    const trimmed = rawUrl.trim().replace(/\/+$/, '');
    if (!trimmed) return DEFAULT_BRIDGE_URL;
    let parsed;
    try {
      parsed = new URL(trimmed);
    } catch (_e) {
      return null;
    }
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
    if (parsed.username || parsed.password) return null;
    if (!parsed.hostname) return null;
    if (parsed.pathname && parsed.pathname !== '/') return null;
    if (parsed.search || parsed.hash) return null;
    if (parsed.port) {
      const portNum = Number(parsed.port);
      if (!Number.isInteger(portNum) || portNum < 1 || portNum > 65535) return null;
    }
    return parsed.origin;
  }

  function isLoopbackEndpointUrl(rawUrl) {
    const valid = validateEngineEndpointUrl(rawUrl);
    if (!valid) return false;
    try {
      const parsed = new URL(valid);
      const host = String(parsed.hostname || '').toLowerCase();
      return host === '127.0.0.1' || host === 'localhost' || host === '[::1]' || host === '::1';
    } catch (_e) {
      return false;
    }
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
    } catch (_e) {
      // Ignore storage access errors in sandboxed host environments
    }
    return DEFAULT_BRIDGE_URL;
  }

  function generateClientId() {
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
    return 'eprjphys-ext-' + randHex;
  }

  const CLIENT_ID = generateClientId();

  function validateLoopbackOtaOrigin(rawUrl) {
    if (typeof rawUrl !== 'string') {
      throw new Error('OTA_ORIGIN_NOT_LOOPBACK');
    }
    const trimmed = rawUrl.trim();
    const match = LOOPBACK_ORIGIN_RE.exec(trimmed);
    if (!match) {
      throw new Error('OTA_ORIGIN_NOT_LOOPBACK');
    }
    if (match[1] !== undefined) {
      const port = Number(match[1]);
      if (!Number.isInteger(port) || port < 1 || port > 65535) {
        throw new Error('OTA_ORIGIN_NOT_LOOPBACK');
      }
    }
    return trimmed.replace(/\/+$/, '');
  }

  function packJsonEnvelope(key, payload, statusOnly) {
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

  function unpackJsonEnvelope(raw) {
    if (!raw || typeof raw !== 'object') {
      return raw;
    }
    for (let i = 1; i < arguments.length; i += 1) {
      const key = arguments[i];
      if (Object.prototype.hasOwnProperty.call(raw, key) && typeof raw[key] === 'string') {
        try {
          return JSON.parse(raw[key]);
        } catch (_err) {
          const e = new Error('BRIDGE_RESPONSE_ENVELOPE_INVALID');
          e.code = 'BRIDGE_RESPONSE_ENVELOPE_INVALID';
          throw e;
        }
      }
    }
    return raw;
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
    if (
      typeof eda !== 'undefined' &&
      eda.sys_MessageBox &&
      typeof eda.sys_MessageBox.showInformationMessage === 'function'
    ) {
      eda.sys_MessageBox.showInformationMessage(content, title || 'EprjPhys');
    } else if (
      typeof eda !== 'undefined' &&
      eda.sys_Dialog &&
      typeof eda.sys_Dialog.showInformationMessage === 'function'
    ) {
      eda.sys_Dialog.showInformationMessage(content, title || 'EprjPhys');
    } else {
      console.log('[EprjPhys]', title || '', content);
    }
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
    if (!saved || remotePanels.size) return null;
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

  // The host stays alive without an iframe. Only expose read-only review commands
  // on the local endpoint; the visible workbench owns interactive transactions.
  const HOST_CLEANUP_KEY = '__eprjphysHostCleanup';
  const HOST_POLL_IDLE_MS = 4500;
  const HOST_POLL_SUSPENDED_MS = 5000;
  const HOST_POLL_ERROR_BASE_MS = 2000;
  const HOST_POLL_ERROR_MAX_MS = 6000;
  const PANEL_PRESENCE_TTL_MS = 14000;
  const LARGE_EDITOR_SOURCE_BYTES = 2 * 1024 * 1024;
  let active = false;
  let timer;
  let pollGen = 0;
  let consecutiveErrors = 0;
  let registered = '';
  let token = null;
  let binding = '';
  let panelSeen = 0;
  let presenceAvailable = false;
  const remotePanels = new Set();
  let subscription;

  function runPriorHostCleanup() {
    try {
      if (typeof globalThis !== 'undefined' && typeof globalThis[HOST_CLEANUP_KEY] === 'function') {
        const prior = globalThis[HOST_CLEANUP_KEY];
        globalThis[HOST_CLEANUP_KEY] = null;
        prior();
      }
    } catch (_) {}
  }

  function hostEndpoint() {
    // Without the message bus we cannot distinguish a session-only remote
    // connection from a suspended local panel. Wait for the panel to close.
    if (!active || remotePanels.size ||
        (panelOpenedOnce && (!presenceAvailable || Date.now() - panelSeen < PANEL_PRESENCE_TTL_MS))) {
      return null;
    }
    return getSavedBridgeUrl();
  }

  async function activeBoard() {
    let doc;
    try { doc = await eda.dmt_SelectControl?.getCurrentDocumentInfo?.(); } catch (_) {}
    if (doc && !['3', 'pcb'].includes(String(doc.documentType).toLowerCase())) return null;
    let pcb, project;
    try { pcb = await eda.dmt_Pcb?.getCurrentPcbInfo?.(); } catch (_) {}
    if (doc?.uuid && pcb?.uuid && doc.uuid !== pcb.uuid) return null;
    const document_uuid = doc?.uuid || pcb?.uuid;
    if (!document_uuid) return null;
    try { project = await eda.dmt_Project?.getCurrentProjectInfo?.(); } catch (_) {}
    const project_uuid = doc?.parentProjectUuid || pcb?.parentProjectUuid || project?.uuid;
    if (!project_uuid || [pcb?.parentProjectUuid, project?.uuid].some(id => id && id !== project_uuid)) return null;
    return { document_uuid, project_uuid, board_name: pcb?.name || doc?.name || '',
      project_name: project?.friendlyName || project?.name || '' };
  }

  async function localRequest(origin, path, data) {
    const headers = { 'X-EprjPhys-Client-Id': CLIENT_ID, 'X-EprjPhys-Build-Stamp': BUILD_STAMP };
    if (data) headers['Content-Type'] = 'application/json';
    if (data?.document_uuid) headers['X-EprjPhys-Document-Uuid'] = data.document_uuid;
    let timeout;
    try {
      const resp = await Promise.race([
        eda.sys_ClientUrl.request(origin + path, data ? 'POST' : 'GET',
          data ? JSON.stringify(data) : undefined, { headers }),
        new Promise((_, reject) => {
          timeout = setTimeout(() => reject(new Error('Local engine timeout')),
            path.endsWith('/inspect') ? 70000 : 6000);
        }),
      ]);
      const body = unpackJsonEnvelope(await parseResponseJson(resp),
        'eprjphysResultJson', 'eprjphysInspectJson', 'eprjphysHealthJson');
      if (!body || body.ok === false || resp.status >= 400) throw new Error('Local engine unavailable');
      return body;
    } finally { clearTimeout(timeout); }
  }

  async function disconnectHost() {
    const origin = registered;
    registered = '';
    binding = '';
    token = null;
    if (origin) {
      try { await localRequest(origin, '/api/v1/sessions/disconnect', { client_id: CLIENT_ID }); }
      catch (_) { /* The previous engine may already be gone. */ }
    }
  }

  async function checkTarget(command) {
    const board = await activeBoard();
    if (!active || !board || command.document_uuid !== board.document_uuid ||
        command.project_uuid !== board.project_uuid || !registered || registered !== hostEndpoint()) {
      throw new Error('PCB 已切换，请重新查询工作区。');
    }
    return board;
  }

  function sanitizeHostExportBaseName(rawName) {
    const cleaned = String(rawName || '')
      .replace(/\.(?:epro2|epcb2|epru|eprj3|kicad_pcb)$/i, '')
      .replace(/[\\/:*?"<>|]/g, '_')
      .trim();
    return cleaned || 'eprjphys_current';
  }

  async function encodeBoard(file) {
    const raw = typeof file?.arrayBuffer === 'function' ? await file.arrayBuffer() : file;
    let bytes;
    if (ArrayBuffer.isView(raw)) {
      bytes = new Uint8Array(raw.buffer, raw.byteOffset, raw.byteLength);
    } else if (typeof raw === 'string') {
      bytes = new TextEncoder().encode(raw);
    } else {
      const length = Object.getOwnPropertyDescriptor(ArrayBuffer.prototype, 'byteLength').get.call(raw);
      bytes = new Uint8Array(raw, 0, length);
    }
    const parts = [];
    // Multiple of 3 keeps base64 padding confined to the final chunk while
    // staying well under JS apply() argument limits for fast native conversion.
    const CHUNK = 12288;
    for (let i = 0; i < bytes.length; i += CHUNK) {
      const slice = bytes.subarray(i, Math.min(i + CHUNK, bytes.length));
      parts.push(btoa(String.fromCharCode.apply(null, slice)));
    }
    return parts.join('');
  }

  function fnv1aSliceHash(str, start, len) {
    let h = 0x811c9dc5;
    const end = Math.min(str.length, start + len);
    for (let i = start; i < end; i += 1) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 0x01000193);
    }
    return h >>> 0;
  }

  function fastEditorFingerprint(str, len) {
    const n = len == null ? str.length : Math.min(str.length, len);
    const sample = 4096;
    const head = fnv1aSliceHash(str, 0, Math.min(n, sample));
    const midStart = n > sample ? Math.floor((n - sample) / 2) : 0;
    const mid = fnv1aSliceHash(str, midStart, Math.min(n - midStart, sample));
    const tailStart = n > sample ? n - sample : 0;
    const tail = fnv1aSliceHash(str, tailStart, Math.min(n - tailStart, sample));
    return n + ':' + head + ':' + mid + ':' + tail;
  }

  function trimTrailingWhitespaceEnd(str) {
    let end = str.length;
    while (end > 0) {
      const c = str.charCodeAt(end - 1);
      if (c === 32 || c === 9 || c === 10 || c === 13) end -= 1;
      else break;
    }
    return end;
  }

  function sameEditorSource(a, b) {
    if (a === b) return true;
    if (typeof a !== 'string' || typeof b !== 'string') return false;
    const aHasCr = a.indexOf('\r') >= 0;
    const bHasCr = b.indexOf('\r') >= 0;
    if (!aHasCr && !bHasCr) {
      const ea = trimTrailingWhitespaceEnd(a);
      const eb = trimTrailingWhitespaceEnd(b);
      if (ea !== eb) return false;
      if (ea === a.length && eb === b.length) return false;
      if (ea > LARGE_EDITOR_SOURCE_BYTES && fastEditorFingerprint(a, ea) !== fastEditorFingerprint(b, eb)) {
        return false;
      }
      return a.slice(0, ea) === b.slice(0, eb);
    }
    const na = aHasCr ? a.replace(/\r\n/g, '\n').trimEnd() : a.trimEnd();
    const nb = bHasCr ? b.replace(/\r\n/g, '\n').trimEnd() : b.trimEnd();
    if (na.length !== nb.length) return false;
    if (na.length > LARGE_EDITOR_SOURCE_BYTES && fastEditorFingerprint(na, na.length) !== fastEditorFingerprint(nb, nb.length)) {
      return false;
    }
    return na === nb;
  }

  async function review(command) {
    const result = { id: command.id, ok: false };
    try {
      const board = await checkTarget(command);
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
        } catch (_) {}
        const file = await eda.sys_FileManager.getDocumentFile(exportBase, undefined, 'epro2');
        const rawName = (file && file.name && file.name !== 'eprjphys_current.epro2')
          ? String(file.name).trim()
          : '';
        const filename = rawName
          ? (/\.(?:epro2|epcb2|epru|eprj3|kicad_pcb)$/i.test(rawName) ? rawName : rawName + '.epro2')
          : (exportBase + '.epro2');
        const content_base64 = await encodeBoard(file);
        if (editor_source) {
          // No stable native source on this host export. Preserve the archive
          // and let the engine recover the selected PCB section from it.
          try {
            if (!sameEditorSource(editor_source, await eda.sys_FileManager.getDocumentSource())) editor_source = undefined;
          } catch (_) { editor_source = undefined; }
        }
        if (editor_source && (content_base64.length + editor_source.length) > 80 * 1024 * 1024) {
          editor_source = undefined;
        }
        await checkTarget(command);
        const data = await localRequest(registered, '/api/v1/inspect', {
          ...board, client_id: CLIENT_ID, build_stamp: BUILD_STAMP,
          filename, content_base64, editor_source, defer_baseline: true,
        });
        if (!data.board_token || data.workspace_error) throw new Error('PCB 同步失败。');
        await checkTarget(command);
        token = data.board_token;
      } else if (command.action === 'native') {
        const drc = eda.pcb_Drc;
        const raw = drc.checkDetailed ? await drc.checkDetailed(true, true) : await drc.check();
        const rows = Array.isArray(raw) ? raw : raw?.violations || raw?.errors || raw?.items || raw?.list;
        const count = typeof raw === 'number' ? raw : rows?.length ?? raw?.totalCount;
        const incomplete = !Number.isFinite(count) || raw?.state === 'incomplete' || raw?.failedItems > 0;
        result.host_drc = { ok: !incomplete, count: count ?? 0, incomplete, source: 'eda_host_drc',
          violations: Array.isArray(rows) ? rows.slice(0, 50).map(item => ({
            rule: String(item?.rule || item?.ruleName || item?.type || ''),
            net: String(item?.net || item?.netName || ''), layer: String(item?.layer || ''),
            message: String(item?.message || item?.description || item || '').slice(0, 500),
          })) : [] };
      } else if (command.action !== 'current') {
        throw new Error('该交互操作需要可见工作台。后台连接仅执行只读复核。');
      }
      await checkTarget(command);
      result.board_token = token;
      result.ok = true;
    } catch (err) { result.error = String(err.message || err).slice(0, 300); }
    return result;
  }

  async function pollHost() {
    if (!active) return;
    const myGen = pollGen;
    let delay = HOST_POLL_IDLE_MS;
    try {
      const endpoint = hostEndpoint();
      if (!endpoint) {
        delay = HOST_POLL_SUSPENDED_MS;
        await disconnectHost();
        return;
      }
      const board = await activeBoard();
      if (!board || endpoint !== hostEndpoint()) {
        delay = HOST_POLL_SUSPENDED_MS;
        await disconnectHost();
        return;
      }
      const origin = validateLoopbackOtaOrigin(endpoint);
      const key = JSON.stringify([origin, board.project_uuid, board.document_uuid]);
      if (binding !== key) await disconnectHost();
      if (origin !== hostEndpoint()) {
        delay = HOST_POLL_SUSPENDED_MS;
        return;
      }
      const identity = { document_uuid: board.document_uuid, project_uuid: board.project_uuid,
        client_id: CLIENT_ID, document_type: 'pcb',
        is_ready: true, build_stamp: BUILD_STAMP };
      if (!registered) {
        const status = await localRequest(origin, '/status');
        if (origin !== hostEndpoint() || status.service !== 'eprjphys-daemon' || status.draining) return;
        await localRequest(origin, '/api/v1/sessions/register', {
          ...identity, metadata: { background: true, actions: ['current', 'mirror', 'native'] },
        });
        registered = origin;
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
      consecutiveErrors = 0;
      if (response.workbench_command && origin === hostEndpoint()) {
        const reply = await review(response.workbench_command);
        if (registered === origin && origin === hostEndpoint()) await beat(reply);
      }
    } catch (_) {
      await disconnectHost();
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
    try { subscription?.cancel?.(); } catch (_) {}
    subscription = undefined;
    try {
      if (typeof globalThis !== 'undefined' && globalThis[HOST_CLEANUP_KEY] === hostCleanup) {
        globalThis[HOST_CLEANUP_KEY] = null;
      }
    } catch (_) {}
  }

  function hostCleanup() {
    stopLocalHost();
    try {
      const pending = disconnectHost();
      if (pending && typeof pending.catch === 'function') pending.catch(() => {});
    } catch (_) {}
  }

  function activate() {
    if (active || typeof eda === 'undefined') return;
    runPriorHostCleanup();
    active = true;
    pollGen += 1;
    consecutiveErrors = 0;
    presenceAvailable = false;
    try {
      if (typeof globalThis !== 'undefined') globalThis[HOST_CLEANUP_KEY] = hostCleanup;
    } catch (_) {}
    try {
      subscription = eda.sys_MessageBus?.subscribe('eprjphys.panel.presence', state => {
        presenceAvailable = true;
        // Session-only remote choices are deliberately absent from localStorage.
        // Keep them separate per iframe, including while its timers are throttled.
        if (typeof state === 'string' && state.startsWith('remote:')) {
          remotePanels.add(state.slice(7));
          return;
        }
        if (typeof state === 'string' && state.startsWith('local:')) {
          remotePanels.delete(state.slice(6));
          return;
        }
        if (panelOpenedOnce) panelSeen = state === 'online' ? Date.now() : 0;
      });
    } catch (_) {}
    timer = setTimeout(pollHost, 0);
  }

  function deactivate() {
    stopLocalHost();
    return disconnectHost();
  }

  // Stop any stale host polling loop left over from hot-upgrade/re-import.
  runPriorHostCleanup();

  let panelOpenedOnce = false;

  // Match EasyEDA Run API Gateway 2.0.2 (065ed76, src/index.ts).
  // Only track presence here. EDA owns folding, dragging, focus and shortcuts.
  function onWindowButton(button) {
    if (button !== 'close') return;
    panelOpenedOnce = false;
    panelSeen = 0;
  }

  async function eprjphysWorkbenchReveal() {
    if (
      typeof eda === 'undefined' ||
      !eda.sys_IFrame ||
      typeof eda.sys_IFrame.openIFrame !== 'function'
    ) {
      showInfo(
        '当前环境不支持 eda.sys_IFrame.openIFrame，请在 EDA 专业版 4.1+ 中运行。',
        'EprjPhys',
      );
      return;
    }
    const PANEL_ID = 'eprjphys_main_panel';
    let opened = await eda.sys_IFrame.openIFrame('/iframe/index.html', 1080, 720, PANEL_ID, {
      title: 'EprjPhys',
      maximizeButton: true,
      minimizeButton: true,
      minimizeStyle: 'constricted',
      resizable: true,
      buttonCallbackFn: onWindowButton,
      onBeforeCloseCallFn: () => {
        onWindowButton('close');
        return true;
      },
    });
    // An existing ID can be hidden or covered by another EDA window.
    if (!opened && typeof eda.sys_IFrame.showIFrame === 'function') {
      try { opened = await eda.sys_IFrame.showIFrame(PANEL_ID); } catch (_) { return false; }
    }
    if (opened) {
      panelOpenedOnce = true;
      panelSeen = Date.now();
      // Showing an existing window does not undo native title-bar folding.
      try { eda.sys_MessageBus?.publish('eprjphys.panel.reveal', PANEL_ID); } catch (_) {}
    }
    return Boolean(opened);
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
  };
})();
