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
  let active = false;
  let timer;
  let registered = '';
  let token = null;
  let binding = '';
  let panelSeen = 0;
  let presenceAvailable = false;
  const remotePanels = new Set();
  let subscription;

  function hostEndpoint() {
    // Without the message bus we cannot distinguish a session-only remote
    // connection from a suspended local panel. Wait for the panel to close.
    if (!active || remotePanels.size ||
        (panelOpenedOnce && (!presenceAvailable || Date.now() - panelSeen < 8000))) {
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
      const endpoint = hostEndpoint();
      const board = endpoint && await activeBoard();
      if (!board || endpoint !== hostEndpoint()) {
        await disconnectHost();
        return;
      }
      const origin = validateLoopbackOtaOrigin(endpoint);
      const key = JSON.stringify([origin, board.project_uuid, board.document_uuid]);
      if (binding !== key) await disconnectHost();
      if (origin !== hostEndpoint()) return;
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
      if (origin !== hostEndpoint()) return await disconnectHost();
      const beat = reply => localRequest(origin, '/api/v1/sessions/heartbeat', {
        ...identity, board_token: token, workbench_protocol: 1, workbench_result: reply,
      });
      const response = await beat(null);
      if (response.workbench_command && origin === hostEndpoint()) {
        const reply = await review(response.workbench_command);
        if (registered === origin && origin === hostEndpoint()) await beat(reply);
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
    presenceAvailable = false;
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
    active = false;
    clearTimeout(timer);
    try { subscription?.cancel?.(); } catch (_) {}
    return disconnectHost();
  }

  const PANEL_FOLDED_STORAGE_KEY = 'eprjphys_panel_folded';
  const PANEL_COLLAPSE_MIN_PX = 80;
  const COLLAPSED_BAR_MIN_WIDTH = 144;
  const COLLAPSED_BAR_MAX_WIDTH = 184;
  const COLLAPSED_BAR_DEFAULT_WIDTH = 160;
  const COLLAPSED_BAR_DEFAULT_HEIGHT = 36;
  const COLLAPSED_BAR_VIEWPORT_MARGIN = 8;
  const COLLAPSED_HEADER_GAP_PX = 6;
  const COLLAPSED_HEADER_PAD_X_PX = 14;
  const COLLAPSED_TITLE_SAFETY_PX = 4;
  const COLLAPSED_STYLE_ID = 'eprjphys-collapsed-panel-style';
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
  const COLLAPSED_BAR_CSS = [
    '[data-eprjphys-collapsed="1"] {',
    '  box-sizing: border-box !important;',
    '  width: var(--eprjphys-collapsed-w, 160px) !important;',
    '  min-width: 0 !important;',
    '  max-width: var(--eprjphys-collapsed-w, 160px) !important;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-header="1"] {',
    '  display: flex !important;',
    '  flex-wrap: nowrap !important;',
    '  align-items: center !important;',
    '  justify-content: space-between !important;',
    '  width: 100% !important;',
    '  max-width: 100% !important;',
    '  gap: 4px !important;',
    '  padding-left: 8px !important;',
    '  padding-right: 6px !important;',
    '  box-sizing: border-box !important;',
    '  min-width: 0 !important;',
    '  overflow: hidden !important;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-title="1"] {',
    '  position: static !important;',
    '  inset: auto !important;',
    '  flex: 0 1 auto !important;',
    '  width: auto !important;',
    '  min-width: 0 !important;',
    '  margin: 0 auto 0 0 !important;',
    '  padding: 0 6px 0 0 !important;',
    '  overflow: hidden !important;',
    '  text-overflow: ellipsis !important;',
    '  white-space: nowrap !important;',
    '  transform: none !important;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-controls="1"] {',
    '  position: static !important;',
    '  inset: auto !important;',
    '  flex: 0 0 auto !important;',
    '  display: inline-flex !important;',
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
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-hidden="1"] {',
    '  display: none !important;',
    '}',
  ].join('\n');

  let panelOpenedOnce = false;
  const panelCollapseState = {
    active: false,
    reapplying: false,
    hostWin: null,
    hostDoc: null,
    dialog: null,
    header: null,
    titleEl: null,
    controlsEl: null,
    directBtns: [],
    hiddenEls: [],
    savedDialogStyles: null,
    targetRect: null,
    lastButtonRect: null,
    lastButtonTime: 0,
    pointerTarget: null,
    pointerHandler: null,
    clickHandler: null,
    panelResizeObserver: null,
    resizeHandler: null,
    observer: null,
    mutationObserver: null,
    syncTimers: [],
  };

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
    const maxAvailW = Math.max(120, viewportW - margin * 2);
    const width = Math.min(
      Number.isFinite(o.width) && o.width > 0 ? o.width : COLLAPSED_BAR_DEFAULT_WIDTH,
      maxAvailW,
    );
    const height = Number.isFinite(o.height) && o.height > 0 ? o.height : COLLAPSED_BAR_DEFAULT_HEIGHT;

    let anchorX;
    let anchorY;
    if (o.buttonRect && Number.isFinite(o.buttonRect.left) && Number.isFinite(o.buttonRect.width)) {
      anchorX = o.buttonRect.left + o.buttonRect.width / 2;
      anchorY = Number.isFinite(o.buttonRect.top) && Number.isFinite(o.buttonRect.height)
        ? o.buttonRect.top + o.buttonRect.height / 2
        : (o.dialogRect && Number.isFinite(o.dialogRect.top) ? o.dialogRect.top + height / 2 : margin + height / 2);
    } else if (o.dialogRect && Number.isFinite(o.dialogRect.right) && Number.isFinite(o.dialogRect.top)) {
      anchorX = o.dialogRect.right - Math.min(64, Math.max(24, (o.dialogRect.width || width) * 0.1));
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

  function getCandidateHostWindows() {
    const wins = [];
    if (typeof window === 'undefined') return wins;
    const raw = [window];
    try {
      if (window.parent && window.parent !== window) raw.push(window.parent);
    } catch (_eP) {}
    try {
      if (window.top && window.top !== window && window.top !== window.parent) raw.push(window.top);
    } catch (_eT) {}
    for (let i = 0; i < raw.length; i += 1) {
      const w = raw[i];
      try {
        if (w && w.document && wins.indexOf(w) < 0) {
          wins.push(w);
        }
      } catch (_eDoc) {
        // Cross-origin frame
      }
    }
    return wins;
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
      if (src.indexOf('/iframe/index.html') >= 0 || (panelId && src.indexOf(panelId) >= 0)) {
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
        // Walk up to find the dialog wrapper containing an iframe or matching dialog selector.
        let cur = el.parentElement;
        for (let depth = 0; cur && depth < 8; depth += 1) {
          if (cur.tagName === 'BODY' || cur.tagName === 'HTML') break;
          const innerIframe =
            typeof cur.querySelector === 'function' ? cur.querySelector('iframe') : null;
          if (innerIframe) {
            return { iframe: innerIframe, container: cur };
          }
          if (typeof cur.matches === 'function' && cur.matches(DIALOG_CONTAINER_SELECTOR)) {
            return { iframe: null, container: cur };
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
    if (!hostDoc) return { iframe: null, container: null };
    let iframe = null;
    let container = null;
    try {
      if (panelId && typeof hostDoc.querySelector === 'function') {
        try {
          iframe = hostDoc.querySelector('iframe[data-eprjphys-panel-id="' + panelId + '"]');
        } catch (_eTagSel) {}
      }
      if (!iframe && panelId && typeof hostDoc.getElementById === 'function') {
        const byId = hostDoc.getElementById(panelId);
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
    const wins = getCandidateHostWindows();
    for (let i = 0; i < wins.length; i += 1) {
      const w = wins[i];
      const found = findHostPanelIframe(w.document, panelId);
      if (found.iframe || found.container) {
        return { hostWin: w, hostDoc: w.document };
      }
    }
    if (wins.length > 0) {
      return { hostWin: wins[0], hostDoc: wins[0].document };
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
    return list.filter((el) => !list.some((other) => other !== el && safeContains(other, el)));
  }

  function getButtonSignature(btn) {
    if (!btn) return '';
    return [
      typeof btn.className === 'string' ? btn.className : '',
      (typeof btn.getAttribute === 'function' &&
        (btn.getAttribute('title') ||
          btn.getAttribute('aria-label') ||
          btn.getAttribute('data-action') ||
          btn.getAttribute('data-type'))) ||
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
          } catch (_eCs) {}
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
    const allButtons = collectHeaderButtons(header);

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
      allowedButtons = kept.length >= 1 && kept.length <= 3 ? kept : allButtons.slice(-3);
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
    const activeEl = hostDoc ? hostDoc.activeElement : null;
    if (activeEl && header && safeContains(header, activeEl) && activeEl !== header) {
      collapseBtn = activeEl;
    }
    if (!collapseBtn && allowedButtons.length > 0) {
      for (let i = 0; i < allowedButtons.length; i += 1) {
        const b = allowedButtons[i];
        if (/min|collapse|fold|收起|最小化/i.test(getButtonSignature(b))) {
          collapseBtn = b;
          break;
        }
      }
      if (!collapseBtn) {
        collapseBtn = allowedButtons[0];
      }
    }

    return {
      iframe,
      dialog,
      header,
      titleEl,
      controlsEl,
      buttons: allowedButtons,
      extraElements,
      collapseBtn,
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
    if (controlsEl) {
      const r = safeRect(controlsEl);
      if (r && r.width > 0 && r.width < 240) return r.width;
    }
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
        return sum + Math.max(0, count - 1) * 4;
      }
    }
    return 0;
  }

  function ensureCollapsedStylesheet(hostDoc) {
    if (!hostDoc || typeof hostDoc.createElement !== 'function') return;
    try {
      if (typeof hostDoc.getElementById === 'function' && hostDoc.getElementById(COLLAPSED_STYLE_ID)) {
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
  }

  function setAttrSafe(el, name, val) {
    if (!el || typeof el.setAttribute !== 'function') return;
    try {
      el.setAttribute(name, val);
    } catch (_e) {}
  }

  function removeAttrSafe(el, name) {
    if (!el || typeof el.removeAttribute !== 'function') return;
    try {
      el.removeAttribute(name);
    } catch (_e) {}
  }

  function setStyleImportant(el, cssProp, jsProp, val) {
    if (!el || !el.style) return;
    try {
      if (typeof el.style.setProperty === 'function') {
        el.style.setProperty(cssProp, val, 'important');
        return;
      }
    } catch (_eProp) {}
    try {
      el.style[jsProp] = val;
    } catch (_eAssign) {}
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

  function restoreElementStyles(el, snap) {
    if (!el || !el.style || !snap) return;
    try {
      if (typeof el.style.removeProperty === 'function') {
        el.style.removeProperty('--eprjphys-collapsed-w');
      }
    } catch (_eVar) {}
    for (let i = 0; i < DIALOG_STYLE_PROPS.length; i += 1) {
      const [cssProp, jsProp] = DIALOG_STYLE_PROPS[i];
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
      } catch (_e) {}
    }
  }

  function applyDialogPosition(hostWin, hostDoc, dialog, rect) {
    if (!dialog || !dialog.style || !rect) return;
    let cssLeft = rect.left;
    let cssTop = rect.top;
    try {
      const cs = hostWin && typeof hostWin.getComputedStyle === 'function'
        ? hostWin.getComputedStyle(dialog)
        : null;
      if (
        cs &&
        cs.position !== 'fixed' &&
        dialog.offsetParent &&
        dialog.offsetParent !== hostDoc.body &&
        dialog.offsetParent !== hostDoc.documentElement
      ) {
        const opRect = safeRect(dialog.offsetParent);
        if (opRect) {
          cssLeft = rect.left - opRect.left;
          cssTop = rect.top - opRect.top;
        }
      }
    } catch (_ePos) {
      // Fall back to direct viewport coords
    }
    panelCollapseState.reapplying = true;
    try {
      try {
        if (typeof dialog.style.setProperty === 'function') {
          dialog.style.setProperty('--eprjphys-collapsed-w', rect.width + 'px');
        }
      } catch (_eVar) {}
      setStyleImportant(dialog, 'width', 'width', rect.width + 'px');
      setStyleImportant(dialog, 'min-width', 'minWidth', '0px');
      setStyleImportant(dialog, 'max-width', 'maxWidth', rect.width + 'px');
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

  function clearScheduledCollapsedSyncTimers() {
    if (Array.isArray(panelCollapseState.syncTimers)) {
      for (let i = 0; i < panelCollapseState.syncTimers.length; i += 1) {
        try {
          if (typeof clearTimeout === 'function') {
            clearTimeout(panelCollapseState.syncTimers[i]);
          }
        } catch (_eClr) {}
      }
      panelCollapseState.syncTimers = [];
    }
  }

  function detachCollapsedWatchers() {
    clearScheduledCollapsedSyncTimers();
    const win = panelCollapseState.hostWin || (typeof window !== 'undefined' ? window : null);
    if (panelCollapseState.resizeHandler && win && typeof win.removeEventListener === 'function') {
      try {
        win.removeEventListener('resize', panelCollapseState.resizeHandler);
      } catch (_e) {}
    }
    panelCollapseState.resizeHandler = null;
    if (panelCollapseState.observer) {
      try {
        if (typeof panelCollapseState.observer.disconnect === 'function') {
          panelCollapseState.observer.disconnect();
        }
      } catch (_e) {}
    }
    panelCollapseState.observer = null;
    if (panelCollapseState.mutationObserver) {
      try {
        if (typeof panelCollapseState.mutationObserver.disconnect === 'function') {
          panelCollapseState.mutationObserver.disconnect();
        }
      } catch (_e) {}
    }
    panelCollapseState.mutationObserver = null;
  }

  function detachHeaderPointerTracker() {
    if (
      panelCollapseState.pointerTarget &&
      typeof panelCollapseState.pointerTarget.removeEventListener === 'function'
    ) {
      try {
        if (panelCollapseState.pointerHandler) {
          panelCollapseState.pointerTarget.removeEventListener('pointerdown', panelCollapseState.pointerHandler, true);
          panelCollapseState.pointerTarget.removeEventListener('mousedown', panelCollapseState.pointerHandler, true);
        }
        if (panelCollapseState.clickHandler) {
          panelCollapseState.pointerTarget.removeEventListener('click', panelCollapseState.clickHandler, true);
        }
      } catch (_e) {}
    }
    if (panelCollapseState.panelResizeObserver) {
      try {
        if (typeof panelCollapseState.panelResizeObserver.disconnect === 'function') {
          panelCollapseState.panelResizeObserver.disconnect();
        }
      } catch (_e) {}
    }
    panelCollapseState.pointerTarget = null;
    panelCollapseState.pointerHandler = null;
    panelCollapseState.clickHandler = null;
    panelCollapseState.panelResizeObserver = null;
  }

  function attachHeaderPointerTracker(panelId) {
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    if (!hostWin || !hostDoc) return false;
    const parts = resolveHostDialogParts(hostWin, hostDoc, panelId);
    const target = parts.header || parts.dialog;
    if (!target || typeof target.addEventListener !== 'function') return false;
    if (panelCollapseState.pointerTarget === target) return true;
    detachHeaderPointerTracker();
    const onPointerDown = (ev) => {
      const el = ev && ev.target ? ev.target : null;
      if (!el) return;
      const btn =
        (typeof el.closest === 'function' &&
          el.closest('button, [role="button"], [class*="btn"], [class*="min"], [class*="max"], [class*="close"]')) ||
        el;
      const r = safeRect(btn);
      if (r && r.width > 0 && r.height > 0 && r.width <= 120) {
        panelCollapseState.lastButtonRect = r;
        panelCollapseState.lastButtonTime = Date.now();
      }
    };
    const onHeaderClick = (ev) => {
      const el = ev && ev.target ? ev.target : null;
      if (!el) return;
      const btn =
        (typeof el.closest === 'function' &&
          el.closest('button, [role="button"], [class*="btn"], [class*="min"], [class*="max"], [class*="close"]')) ||
        null;
      if (!btn) return;
      const r = safeRect(btn);
      if (r && r.width > 0 && r.height > 0 && r.width <= 120) {
        panelCollapseState.lastButtonRect = r;
        panelCollapseState.lastButtonTime = Date.now();
      }
      scheduleCollapsedPanelSync(panelId, {
        buttonRect: panelCollapseState.lastButtonRect,
      });
    };
    try {
      target.addEventListener('pointerdown', onPointerDown, true);
      target.addEventListener('mousedown', onPointerDown, true);
      target.addEventListener('click', onHeaderClick, true);
      panelCollapseState.pointerTarget = target;
      panelCollapseState.pointerHandler = onPointerDown;
      panelCollapseState.clickHandler = onHeaderClick;
    } catch (_e) {}
    if (parts.iframe && typeof hostWin.ResizeObserver === 'function') {
      try {
        const ro = new hostWin.ResizeObserver(() => {
          syncCollapsedPanelLayout(panelId);
        });
        ro.observe(parts.iframe);
        panelCollapseState.panelResizeObserver = ro;
      } catch (_eRo) {}
    }
    return true;
  }

  function scheduleAttachHeaderPointerTracker(panelId) {
    if (attachHeaderPointerTracker(panelId)) return;
    if (typeof setTimeout === 'function') {
      setTimeout(() => {
        if (!attachHeaderPointerTracker(panelId)) {
          setTimeout(() => {
            attachHeaderPointerTracker(panelId);
          }, 200);
        }
      }, 50);
    }
  }

  function captureCollapseButtonRect(panelId) {
    if (panelCollapseState.lastButtonRect && Date.now() - panelCollapseState.lastButtonTime < 1500) {
      return panelCollapseState.lastButtonRect;
    }
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    if (!hostWin || !hostDoc) return null;
    const parts = resolveHostDialogParts(hostWin, hostDoc, panelId);
    const r = safeRect(parts.collapseBtn);
    if (r && r.width > 0 && r.height > 0) {
      return r;
    }
    return null;
  }

  function restoreExpandedPanelLayout(_panelId) {
    detachCollapsedWatchers();
    const dlg = panelCollapseState.dialog;
    if (dlg) {
      restoreElementStyles(dlg, panelCollapseState.savedDialogStyles);
      removeAttrSafe(dlg, 'data-eprjphys-collapsed');
    }
    if (panelCollapseState.header) {
      removeAttrSafe(panelCollapseState.header, 'data-eprjphys-collapse-header');
    }
    if (panelCollapseState.titleEl) {
      removeAttrSafe(panelCollapseState.titleEl, 'data-eprjphys-collapse-title');
    }
    if (panelCollapseState.controlsEl) {
      removeAttrSafe(panelCollapseState.controlsEl, 'data-eprjphys-collapse-controls');
    }
    if (Array.isArray(panelCollapseState.directBtns)) {
      for (let i = 0; i < panelCollapseState.directBtns.length; i += 1) {
        removeAttrSafe(panelCollapseState.directBtns[i], 'data-eprjphys-collapse-btn');
      }
    }
    if (Array.isArray(panelCollapseState.hiddenEls)) {
      for (let i = 0; i < panelCollapseState.hiddenEls.length; i += 1) {
        removeAttrSafe(panelCollapseState.hiddenEls[i], 'data-eprjphys-collapse-hidden');
      }
    }
    panelCollapseState.active = false;
    panelCollapseState.hostWin = null;
    panelCollapseState.hostDoc = null;
    panelCollapseState.dialog = null;
    panelCollapseState.header = null;
    panelCollapseState.titleEl = null;
    panelCollapseState.controlsEl = null;
    panelCollapseState.directBtns = [];
    panelCollapseState.hiddenEls = [];
    panelCollapseState.savedDialogStyles = null;
    panelCollapseState.targetRect = null;
    return true;
  }

  function reclampCollapsedPanel() {
    if (!panelCollapseState.active || !panelCollapseState.dialog) return;
    const hostWin = panelCollapseState.hostWin || (typeof window !== 'undefined' ? window : null);
    if (!hostWin || !hostWin.document) return;
    const hostDoc = hostWin.document;
    const curRect = safeRect(panelCollapseState.dialog);
    if (!curRect) return;
    const width =
      (panelCollapseState.targetRect && panelCollapseState.targetRect.width) || curRect.width;
    const { viewportWidth, viewportHeight } = getViewportSize(hostWin, hostDoc);
    const clamped = computeCollapsedBarRect({
      width,
      height: curRect.height,
      buttonRect: {
        left: curRect.left + width / 2,
        top: curRect.top + curRect.height / 2,
        width: 0,
        height: 0,
      },
      viewportWidth,
      viewportHeight,
    });
    if (
      clamped.left !== Math.round(curRect.left) ||
      clamped.top !== Math.round(curRect.top) ||
      Math.abs(curRect.width - width) > 2
    ) {
      panelCollapseState.targetRect = clamped;
      applyDialogPosition(hostWin, hostDoc, panelCollapseState.dialog, clamped);
    }
  }

  function syncCollapsedPanelLayout(panelId, opts) {
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    if (!hostWin || !hostDoc) return null;
    const parts = resolveHostDialogParts(hostWin, hostDoc, panelId);
    const { iframe, dialog, header, titleEl, controlsEl, buttons, extraElements, collapseBtn } = parts;
    if (!dialog) return null;

    const collapsed = iframe
      ? isElementVisuallyCollapsed(hostWin, iframe)
      : (() => {
          const dr = safeRect(dialog);
          return Boolean(dr && dr.height > 0 && dr.height < PANEL_COLLAPSE_MIN_PX);
        })();
    if (!collapsed) {
      if (panelCollapseState.active) {
        restoreExpandedPanelLayout(panelId);
      }
      return { collapsed: false };
    }

    if (panelCollapseState.active && panelCollapseState.dialog === dialog) {
      // Re-enforce collapsed width/position if host overwrote inline styles asynchronously.
      if (panelCollapseState.targetRect) {
        const curRect = safeRect(dialog);
        if (
          !curRect ||
          curRect.width > panelCollapseState.targetRect.width + 4 ||
          dialog.getAttribute?.('data-eprjphys-collapsed') !== '1'
        ) {
          setAttrSafe(dialog, 'data-eprjphys-collapsed', '1');
          applyDialogPosition(hostWin, hostDoc, dialog, panelCollapseState.targetRect);
        }
      }
      return { collapsed: true, rect: panelCollapseState.targetRect || safeRect(dialog) };
    }
    if (typeof dialog.getAttribute === 'function' && dialog.getAttribute('data-eprjphys-collapsed') === '1') {
      return { collapsed: true, rect: safeRect(dialog) };
    }

    ensureCollapsedStylesheet(hostDoc);
    const dialogRect = safeRect(dialog);
    const headerRect = safeRect(header);
    const providedBtnRect = opts && opts.buttonRect ? opts.buttonRect : null;
    const buttonRect =
      providedBtnRect ||
      (panelCollapseState.lastButtonRect && Date.now() - panelCollapseState.lastButtonTime < 1500
        ? panelCollapseState.lastButtonRect
        : null) ||
      safeRect(collapseBtn);

    const savedStyles = snapshotElementStyles(dialog);
    const titleWidth = measureTitleIntrinsicWidth(hostDoc, titleEl);
    const controlsWidth = measureControlsWidth(controlsEl, buttons);
    const targetWidth = computeCollapsedBarWidth({ titleWidth, controlsWidth });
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
      dialogRect,
      viewportWidth,
      viewportHeight,
    });

    setAttrSafe(dialog, 'data-eprjphys-collapsed', '1');
    if (header) setAttrSafe(header, 'data-eprjphys-collapse-header', '1');
    if (titleEl) setAttrSafe(titleEl, 'data-eprjphys-collapse-title', '1');
    const directBtns = [];
    if (controlsEl) {
      setAttrSafe(controlsEl, 'data-eprjphys-collapse-controls', '1');
    } else if (buttons.length > 0) {
      for (let i = 0; i < buttons.length; i += 1) {
        setAttrSafe(buttons[i], 'data-eprjphys-collapse-btn', '1');
        directBtns.push(buttons[i]);
      }
    }
    const hiddenEls = [];
    if (Array.isArray(extraElements)) {
      for (let i = 0; i < extraElements.length; i += 1) {
        setAttrSafe(extraElements[i], 'data-eprjphys-collapse-hidden', '1');
        hiddenEls.push(extraElements[i]);
      }
    }

    applyDialogPosition(hostWin, hostDoc, dialog, rect);

    panelCollapseState.active = true;
    panelCollapseState.hostWin = hostWin;
    panelCollapseState.hostDoc = hostDoc;
    panelCollapseState.dialog = dialog;
    panelCollapseState.header = header;
    panelCollapseState.titleEl = titleEl;
    panelCollapseState.controlsEl = controlsEl;
    panelCollapseState.directBtns = directBtns;
    panelCollapseState.hiddenEls = hiddenEls;
    panelCollapseState.savedDialogStyles = savedStyles;
    panelCollapseState.targetRect = rect;

    detachCollapsedWatchers();
    if (typeof hostWin.addEventListener === 'function') {
      panelCollapseState.resizeHandler = () => reclampCollapsedPanel();
      try {
        hostWin.addEventListener('resize', panelCollapseState.resizeHandler);
      } catch (_eResize) {}
    }
    if (iframe && typeof hostWin.ResizeObserver === 'function') {
      try {
        const ro = new hostWin.ResizeObserver(() => {
          if (panelCollapseState.active && !isElementVisuallyCollapsed(hostWin, iframe)) {
            restoreExpandedPanelLayout(panelId);
          }
        });
        ro.observe(iframe);
        panelCollapseState.observer = ro;
      } catch (_eRo) {}
    }
    if (typeof hostWin.MutationObserver === 'function') {
      try {
        const mo = new hostWin.MutationObserver(() => {
          if (!panelCollapseState.active || panelCollapseState.reapplying || !panelCollapseState.dialog) return;
          if (iframe && !isElementVisuallyCollapsed(hostWin, iframe)) {
            restoreExpandedPanelLayout(panelId);
            return;
          }
          const curRect = safeRect(panelCollapseState.dialog);
          if (
            panelCollapseState.targetRect &&
            curRect &&
            curRect.width > panelCollapseState.targetRect.width + 4
          ) {
            applyDialogPosition(hostWin, hostDoc, panelCollapseState.dialog, panelCollapseState.targetRect);
          }
        });
        mo.observe(dialog, { attributes: true, attributeFilter: ['style', 'class'] });
        panelCollapseState.mutationObserver = mo;
      } catch (_eMo) {}
    }
    return { collapsed: true, rect };
  }

  function scheduleCollapsedPanelSync(panelId, opts) {
    clearScheduledCollapsedSyncTimers();
    syncCollapsedPanelLayout(panelId, opts);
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
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    if (!hostWin) return false;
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
    if (panelCollapseState.active) {
      restoreExpandedPanelLayout(PANEL_ID);
    }
    // Only attempt state-preserving showIFrame when this session explicitly folded an already-open panel.
    if (wasFolded && typeof eda.sys_IFrame.showIFrame === 'function') {
      try {
        const shown = await Promise.race([
          Promise.resolve(eda.sys_IFrame.showIFrame(PANEL_ID)),
          new Promise((resolve) => setTimeout(() => resolve(false), 350)),
        ]);
        if (shown === true) {
          scheduleAttachHeaderPointerTracker(PANEL_ID);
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
        const btnName = String(button || '').toLowerCase();
        if (/min|collaps|fold|restore/.test(btnName)) {
          const buttonRect = captureCollapseButtonRect(PANEL_ID);
          scheduleCollapsedPanelSync(PANEL_ID, { buttonRect });
          scheduleHostFocusRelease(PANEL_ID, true);
        } else if (btnName.indexOf('max') >= 0) {
          if (panelCollapseState.active) {
            restoreExpandedPanelLayout(PANEL_ID);
          }
        } else if (btnName.indexOf('close') >= 0) {
          panelOpenedOnce = false;
          restoreExpandedPanelLayout(PANEL_ID);
          detachHeaderPointerTracker();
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
    scheduleAttachHeaderPointerTracker(PANEL_ID);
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
    computeCollapsedBarWidth,
    computeCollapsedBarRect,
    syncCollapsedPanelLayout,
    restoreExpandedPanelLayout,
    COLLAPSED_BAR_CSS,
  };
})();
