var edaEsbuildExportName = (() => {
  'use strict';

  const EXTENSION_VERSION = '0.4.0';
  const OFFICIAL_RELEASE_KEY_ID = '0de81f3d7120800d';
  const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:49620';
  const BRIDGE_URL_STORAGE_KEY = 'eprjphys_bridge_url';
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
          // Never silently restore non-loopback endpoints from previous sessions.
          window.localStorage.removeItem(BRIDGE_URL_STORAGE_KEY);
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
    const origin = validateLoopbackOtaOrigin(baseUrl || DEFAULT_BRIDGE_URL);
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

  function activate() {
    // No background polling on activation; user opens panel or runs checks on demand.
  }

  const PANEL_FOLDED_STORAGE_KEY = 'eprjphys_panel_folded';
  let panelOpenedOnce = false;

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
      minimizeStyle: 'constricted',
      maximizeButton: true,
      resizable: true,
      grayscaleMask: false,
    });
    panelOpenedOnce = true;
  }

  async function eprjphysEngineVitals() {
    const baseUrl = getSavedBridgeUrl();
    const url = baseUrl + '/health';
    try {
      if (
        typeof eda === 'undefined' ||
        !eda.sys_ClientUrl ||
        typeof eda.sys_ClientUrl.request !== 'function'
      ) {
        throw new Error('缺少 eda.sys_ClientUrl.request API');
      }
      const { ident, headers } = await buildIdentityHeaders();
      const resp = await eda.sys_ClientUrl.request(url, 'GET', undefined, { headers });
      const rawData = await parseResponseJson(resp);
      const data = unpackJsonEnvelope(rawData, 'eprjphysHealthJson', 'eprjphysResultJson');
      const httpBad =
        resp &&
        ((typeof resp.ok === 'boolean' && !resp.ok) ||
          (typeof resp.status === 'number' && resp.status >= 400));
      if (httpBad || !data || data.ok !== true) {
        const msg =
          (data && (data.user_message || data.error)) ||
          'HTTP ' + ((resp && resp.status) || 'Error');
        const hints =
          data && Array.isArray(data.hints) && data.hints.length > 0
            ? '\n\n建议操作:\n' + data.hints.map((h, i) => i + 1 + '. ' + h).join('\n')
            : '';
        throw new Error(msg + hints);
      }
      const stack = Array.isArray(data.solver_stack)
        ? data.solver_stack.join(', ')
        : data.solver_stack && typeof data.solver_stack === 'object'
          ? Object.entries(data.solver_stack)
              .map(([k, v]) => k + ':' + v)
              .join(', ')
          : String(data.solver_stack || 'ready');
      const serverStamp = data.build_stamp || 'unknown';
      const serverTrust = data.build_trust && typeof data.build_trust === 'object' ? data.build_trust : null;
      const serverVerified = Boolean(
        serverTrust && serverTrust.verified === true && serverTrust.is_dev === false && data.is_dev === false,
      );
      const serverVerRaw = data.version || EFFECTIVE_VERSION;
      const serverVer = serverVerified
        ? serverVerRaw
        : serverVerRaw.indexOf('-dev') >= 0
          ? serverVerRaw
          : serverVerRaw + '-dev';
      const serverTag = serverVerified ? '[官方签名]' : '[开发构建 -dev]';
      const extTag = IS_DEV_BUILD ? '[开发构建 -dev]' : '[官方签名]';
      const cachedBoards = data.cached_boards != null ? data.cached_boards : 0;
      const cachedAnalyses = data.cached_analyses != null ? data.cached_analyses : 0;
      const msg =
        '已连接 EprjPhys 求解器引擎 (' + baseUrl + ')\n' +
        '引擎版本: ' + serverVer + ' ' + serverTag + ' (build: ' + serverStamp + ')\n' +
        '扩展版本: ' + EFFECTIVE_VERSION + ' ' + extTag + ' (build: ' + ident.buildStamp + ' | clientId: ' + ident.clientId + ')\n' +
        '当前文档 UUID: ' + (ident.documentUuid || '未打开 PCB') + '\n' +
        '计算组件: ' + stack + '\n' +
        '已缓存工程: ' + cachedBoards + ' 个 | 已缓存结果: ' + cachedAnalyses + ' 条';
      showToast(
        'EprjPhys 求解器引擎连接成功 (v' + serverVer + ')',
        'success',
      );
      showInfo(msg, 'EprjPhys 求解器引擎状态');
    } catch (err) {
      const rawDetail = String((err && err.message) || err || '未知错误');
      const truncatedDetail =
        rawDetail.length > 220
          ? rawDetail.slice(0, 220).trimEnd() + '…（已截断，原长 ' + rawDetail.length + ' 字符）'
          : rawDetail;
      const isTech =
        /\b(?:Type|Reference|Syntax|Range|URI|Internal)Error\b|cannot read propert|is not a function|failed to fetch|econnrefused/i.test(
          rawDetail.slice(0, 512),
        ) || !/[\u4e00-\u9fff]/.test(rawDetail.slice(0, 512));
      const summaryReason = isTech
        ? '求解器引擎服务尚未启动、端口不可达，或尚未开启「外部交互权限」。'
        : truncatedDetail;
      const hint =
        '未能连接 EprjPhys 求解器引擎 (' + baseUrl + ')。\n\n' +
        '原因: ' + summaryReason + '\n\n' +
        '排查步骤:\n' +
        '1. 打开插件面板，在「设置 → 求解器引擎端口」中核对地址并启动服务。\n' +
        '2. 在 EDA 专业版「设置 → 扩展管理器」中，为 EprjPhys 开启「外部交互权限」（用于访问求解器引擎端口与读取当前 PCB）。' +
        (isTech ? '\n\n技术摘要: ' + truncatedDetail : '');
      showToast('未能连接 EprjPhys 求解器引擎，请在插件面板中检查求解器引擎端口', 'error');
      showInfo(hint, 'EprjPhys 求解器引擎未连接');
    }
  }

  function eprjphysKitAbout() {
    const buildTag = IS_DEV_BUILD
      ? '[开发构建 · 未通过发布签名校验]'
      : '[官方签名发布 · ' + ATTESTATION_FP + ']';
    const content =
      'EprjPhys v' + EFFECTIVE_VERSION + ' ' + buildTag + ' (build: ' + BUILD_STAMP + ')\n' +
      '协议: GNU AGPL-3.0-only (本地确定性求解，支持本机与远程求解器引擎)\n\n' +
      '核心能力:\n' +
      '• 2.5D 多层电源铜皮直流压降 (DC IR-Drop)、Power+GND 回路压降、安全载流包络与热点 ROI 局部加密\n' +
      '• 2.5D 各向异性电-热耦合 (ρ(T) 温漂、器件发热功耗与全板多电源轨一键体检)\n' +
      '• GND 地回流与噪声扫描、高速信号跨分割/阻抗/去耦 PDN 目标阻抗预检与增量试算\n' +
      '• 板级拓扑与器件识别（电源树 / 数据流 / 时钟视图）、布局隐患体检与联合补强修复\n' +
      '• 丝印标识与常用符号工作台、滤波计算与端口 ESD 防护设计工作台\n' +
      '• 虚拟试算 (What-If) → 原生 DRC 门控补孔/加宽 → 自动复检对比 → 离线 HTML 报告闭环\n' +
      '• 硬件快照版本管理、可视化 Diff、质量趋势追踪与 CI 签核门禁\n' +
      '• 仅限回环地址的 OTA 任务模块热更新与回滚机制\n\n' +
      '建模边界声明:\n' +
      '本工具为确定性板级预检/筛查引擎（稳态直流 + 准静态回流几何/二维截面场 + 2.5D 自然对流/线性辐射热模型），' +
      '不包含全波三维电磁场或三维流体 CFD，不替代商业签核仿真。';
    showInfo(content, '关于 EprjPhys');
  }

  return {
    activate,
    eprjphysWorkbenchReveal,
    eprjphysEngineVitals,
    eprjphysKitAbout,
    getBuildInfo,
    getClientIdentity,
    sendBridgeHeartbeat,
    packJsonEnvelope,
    unpackJsonEnvelope,
    validateLoopbackOtaOrigin,
    validateEngineEndpointUrl,
  };
})();
