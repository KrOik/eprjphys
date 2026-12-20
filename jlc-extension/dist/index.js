var edaEsbuildExportName = (() => {
  'use strict';

  const EXTENSION_VERSION = '0.4.0';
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
            // Preserve explicitly remembered remote panel endpoint while keeping host heartbeat loopback-only.
            return DEFAULT_BRIDGE_URL;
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
    const origin = validateLoopbackOtaOrigin(baseUrl || getSavedBridgeUrl());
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
  let active = false;
  let timer;
  let registered = '';
  let token = null;
  let binding = '';
  let panelSeen = 0;
  let subscription;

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
        command.project_uuid !== board.project_uuid || registered !== getSavedBridgeUrl()) {
      throw new Error('PCB 已切换，请重新查询工作区。');
    }
    return board;
  }

  async function encodeBoard(file) {
    const bytes = new Uint8Array(file instanceof ArrayBuffer ? file : await file.arrayBuffer());
    const parts = [];
    // A multiple of three keeps padding confined to the last chunk.
    for (let i = 0; i < bytes.length; i += 24576) {
      parts.push(btoa(String.fromCharCode(...bytes.subarray(i, i + 24576))));
    }
    return parts.join('');
  }

  async function review(command) {
    const result = { id: command.id, ok: false };
    try {
      const board = await checkTarget(command);
      Object.assign(result, board);
      if (command.action === 'mirror') {
        token = null;
        const file = await eda.sys_FileManager.getDocumentFile('eprjphys_current', undefined, 'epro2');
        const content_base64 = await encodeBoard(file);
        await checkTarget(command);
        const data = await localRequest(registered, '/api/v1/inspect', {
          ...board, client_id: CLIENT_ID, build_stamp: BUILD_STAMP,
          filename: 'eprjphys_current.epro2', content_base64, defer_baseline: true,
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
    let delay = 1500;
    try {
      const board = await activeBoard();
      if (!active || !board || (panelOpenedOnce && Date.now() - panelSeen < 8000)) {
        await disconnectHost();
        return;
      }
      const origin = validateLoopbackOtaOrigin(getSavedBridgeUrl());
      const key = JSON.stringify([origin, board.project_uuid, board.document_uuid]);
      if (binding !== key) await disconnectHost();
      const identity = { document_uuid: board.document_uuid, project_uuid: board.project_uuid,
        client_id: CLIENT_ID, document_type: 'pcb',
        is_ready: true, build_stamp: BUILD_STAMP };
      if (!registered) {
        const status = await localRequest(origin, '/status');
        if (!active || status.service !== 'eprjphys-daemon' || status.draining) return;
        await localRequest(origin, '/api/v1/sessions/register', {
          ...identity, metadata: { background: true, actions: ['current', 'mirror', 'native'] },
        });
        registered = origin;
        binding = key;
      }
      if (!active) return;
      const beat = reply => localRequest(origin, '/api/v1/sessions/heartbeat', {
        ...identity, board_token: token, workbench_protocol: 1, workbench_result: reply,
      });
      const response = await beat(null);
      if (response.workbench_command && active) {
        const reply = await review(response.workbench_command);
        if (registered === origin) await beat(reply);
      }
    } catch (_) {
      await disconnectHost();
      delay = 2000;
    } finally {
      if (active) timer = setTimeout(pollHost, delay);
      else await disconnectHost();
    }
  }

  function activate() {
    if (active || typeof eda === 'undefined') return;
    active = true;
    try {
      subscription = eda.sys_MessageBus?.subscribe('eprjphys.panel.presence', state => {
        if (panelOpenedOnce) panelSeen = state === 'online' ? Date.now() : 0;
      });
    } catch (_) {}
    timer = setTimeout(pollHost, 0);
  }

  function deactivate() {
    active = false;
    clearTimeout(timer);
    try { subscription?.cancel?.(); } catch (_) {}
    return disconnectHost();
  }

  const PANEL_FOLDED_STORAGE_KEY = 'eprjphys_panel_folded';
  const PANEL_COLLAPSE_MIN_PX = 80;
  let panelOpenedOnce = false;

  function findHostPanelIframe(hostDoc, panelId) {
    if (!hostDoc) return { iframe: null, container: null };
    let iframe = null;
    let container = null;
    try {
      if (panelId && typeof hostDoc.getElementById === 'function') {
        const byId = hostDoc.getElementById(panelId);
        if (byId) {
          container = byId;
          iframe = byId.tagName === 'IFRAME'
            ? byId
            : (typeof byId.querySelector === 'function' ? byId.querySelector('iframe') : null);
        }
      }
      if (!iframe && typeof hostDoc.querySelectorAll === 'function') {
        const iframes = hostDoc.querySelectorAll('iframe');
        for (let i = 0; i < iframes.length; i += 1) {
          const f = iframes[i];
          const fid = String((f && f.id) || '');
          const src = String((f && ((typeof f.getAttribute === 'function' && f.getAttribute('src')) || f.src)) || '');
          if (fid === panelId || src.indexOf('/iframe/index.html') >= 0) {
            iframe = f;
            break;
          }
        }
      }
      if (iframe && !container && typeof iframe.closest === 'function') {
        container =
          iframe.closest('[role="dialog"], .dialog, .modal, .window, .iframe-window, .eda-dialog') ||
          iframe.parentElement;
      }
    } catch (_eFind) {
      // Ignore host DOM lookup errors
    }
    return { iframe, container };
  }

  function isElementVisuallyCollapsed(hostWin, el) {
    if (!el) return true;
    let cur = el;
    for (let depth = 0; cur && depth < 5; depth += 1) {
      if (cur.tagName === 'BODY' || cur.tagName === 'HTML') break;
      try {
        if (hostWin && typeof hostWin.getComputedStyle === 'function') {
          const cs = hostWin.getComputedStyle(cur);
          if (cs && (cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0')) {
            return true;
          }
        }
        if (typeof cur.getBoundingClientRect === 'function') {
          const rect = cur.getBoundingClientRect();
          if (rect && (rect.width < PANEL_COLLAPSE_MIN_PX || rect.height < PANEL_COLLAPSE_MIN_PX)) {
            return true;
          }
        }
      } catch (_eStyle) {
        // Ignore style/rect errors
      }
      cur = cur.parentElement;
    }
    return false;
  }

  function findHostCanvasFocusTarget(hostDoc, excludeRoot) {
    if (!hostDoc || typeof hostDoc.querySelectorAll !== 'function') return null;
    let canvases;
    try {
      canvases = hostDoc.querySelectorAll('canvas');
    } catch (_e) {
      return null;
    }
    let bestCanvas = null;
    let bestArea = 0;
    for (let i = 0; i < canvases.length; i += 1) {
      const c = canvases[i];
      if (!c || (excludeRoot && typeof excludeRoot.contains === 'function' && excludeRoot.contains(c))) {
        continue;
      }
      let rect;
      try {
        rect = c.getBoundingClientRect();
      } catch (_eRect) {
        continue;
      }
      if (!rect || rect.width < 120 || rect.height < 120) continue;
      const area = rect.width * rect.height;
      if (area > bestArea) {
        bestArea = area;
        bestCanvas = c;
      }
    }
    if (!bestCanvas) return null;
    if (
      (typeof bestCanvas.hasAttribute === 'function' && bestCanvas.hasAttribute('tabindex')) ||
      bestCanvas.tabIndex >= 0
    ) {
      return bestCanvas;
    }
    if (typeof bestCanvas.closest === 'function') {
      const focusableAncestor = bestCanvas.closest('[tabindex]');
      if (
        focusableAncestor &&
        focusableAncestor !== hostDoc.body &&
        focusableAncestor !== hostDoc.documentElement &&
        (!excludeRoot || typeof excludeRoot.contains !== 'function' || !excludeRoot.contains(focusableAncestor))
      ) {
        return focusableAncestor;
      }
    }
    return bestCanvas;
  }

  function releaseHostFocusToCanvas(panelId, requireCollapsed) {
    if (typeof window === 'undefined') return false;
    const hostWin = window;
    const hostDoc = hostWin.document;
    const { iframe: panelIframe, container: excludeRoot } = findHostPanelIframe(hostDoc, panelId);
    if (requireCollapsed && panelIframe && !isElementVisuallyCollapsed(hostWin, panelIframe)) {
      return false;
    }
    try {
      if (panelIframe && panelIframe.contentWindow) {
        const innerDoc = panelIframe.contentWindow.document;
        if (innerDoc && innerDoc.activeElement && typeof innerDoc.activeElement.blur === 'function') {
          innerDoc.activeElement.blur();
        }
        if (typeof panelIframe.contentWindow.blur === 'function') {
          panelIframe.contentWindow.blur();
        }
      }
    } catch (_eInner) {
      // Ignore cross-origin or detached iframe errors
    }
    if (hostDoc) {
      try {
        const ae = hostDoc.activeElement;
        if (ae && ae !== hostDoc.body && ae !== hostDoc.documentElement && typeof ae.blur === 'function') {
          ae.blur();
        }
      } catch (_eBlur) {
        // Ignore
      }
      try {
        const target = findHostCanvasFocusTarget(hostDoc, excludeRoot);
        if (target && typeof target.focus === 'function') {
          target.focus({ preventScroll: true });
        }
      } catch (_eFocusTarget) {
        // Ignore
      }
    }
    try {
      if (typeof hostWin.focus === 'function') {
        hostWin.focus();
      }
    } catch (_eWinFocus) {
      // Ignore
    }
    return true;
  }

  function scheduleHostFocusRelease(panelId, requireCollapsed) {
    releaseHostFocusToCanvas(panelId, requireCollapsed);
    if (typeof setTimeout === 'function') {
      setTimeout(() => {
        releaseHostFocusToCanvas(panelId, requireCollapsed);
      }, 0);
      setTimeout(() => {
        releaseHostFocusToCanvas(panelId, true);
      }, 60);
    }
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
    let wasFolded = false;
    try {
      if (typeof window !== 'undefined' && window.localStorage) {
        wasFolded = panelOpenedOnce && window.localStorage.getItem(PANEL_FOLDED_STORAGE_KEY) === '1';
        window.localStorage.removeItem(PANEL_FOLDED_STORAGE_KEY);
      }
    } catch (_eStorage) {
      wasFolded = false;
    }
    // Only attempt state-preserving showIFrame when this session explicitly folded an already-open panel.
    if (wasFolded && typeof eda.sys_IFrame.showIFrame === 'function') {
      try {
        const shown = await Promise.race([
          Promise.resolve(eda.sys_IFrame.showIFrame(PANEL_ID)),
          new Promise((resolve) => setTimeout(() => resolve(false), 350)),
        ]);
        if (shown === true) {
          return;
        }
      } catch (_eShow) {
        // Fall through to openIFrame below
      }
    }
    await eda.sys_IFrame.openIFrame('/iframe/index.html', 1080, 720, PANEL_ID, {
      title: 'EprjPhys',
      minimizeButton: true,
      minimizeStyle: 'collapsed',
      maximizeButton: true,
      resizable: true,
      grayscaleMask: false,
      buttonCallbackFn: (button) => {
        if (button === 'minimize') {
          scheduleHostFocusRelease(PANEL_ID, true);
        } else if (button === 'close') {
          panelOpenedOnce = false;
          try {
            if (typeof window !== 'undefined' && window.localStorage) {
              window.localStorage.removeItem(PANEL_FOLDED_STORAGE_KEY);
            }
          } catch (_eClearFold) {
            // Ignore storage errors
          }
          scheduleHostFocusRelease(PANEL_ID, false);
        }
      },
    });
    panelOpenedOnce = true;
    panelSeen = Date.now();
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
  };
})();
