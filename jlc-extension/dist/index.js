var edaEsbuildExportName = (() => {
  'use strict';

  const EXTENSION_VERSION = '0.1.0';
  const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:49620';
  const BRIDGE_URL_STORAGE_KEY = 'eprjphys_bridge_url';
  const LOCALHOST_URL_RE = /^https?:\/\/(?:127\.0\.0\.1|localhost)(?::\d{1,5})?$/i;
  const BUILD_STAMP_TOKEN = '__EPRJPHYS_BUILD_STAMP__';
  const BUILD_STAMP =
    BUILD_STAMP_TOKEN.indexOf('__EPRJPHYS_') === 0 ? 'source' : BUILD_STAMP_TOKEN;
  const DIST_SEAL_TOKEN = '__EPRJPHYS_DIST_SEAL__';
  const DIST_SEAL =
    DIST_SEAL_TOKEN.indexOf('__EPRJPHYS_') === 0 ? '' : DIST_SEAL_TOKEN;
  const LOOPBACK_ORIGIN_RE = /^http:\/\/(?:127\.0\.0\.1|localhost)(?::([0-9]{1,5}))?\/?$/i;

  function getSavedBridgeUrl() {
    try {
      if (typeof window !== 'undefined' && window.localStorage) {
        const saved = String(window.localStorage.getItem(BRIDGE_URL_STORAGE_KEY) || '')
          .trim()
          .replace(/\/+$/, '');
        if (saved && LOCALHOST_URL_RE.test(saved)) {
          return saved;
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
      version: EXTENSION_VERSION,
      buildStamp: BUILD_STAMP,
      distSeal: DIST_SEAL,
      documentUuid,
    };
  }

  function getBuildInfo() {
    return {
      version: EXTENSION_VERSION,
      buildStamp: BUILD_STAMP,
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
      throw new Error('本地引擎返回空响应（请双击发布包中的「启动 EprjPhys 引擎」）');
    }
    if (typeof resp === 'string') {
      try {
        return JSON.parse(resp);
      } catch (_e) {
        throw new Error('本地引擎返回非 JSON 内容: ' + resp.slice(0, 140));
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
        throw new Error('本地引擎返回非 JSON 内容 (HTTP ' + (resp.status || 'ERR') + '): ' + txt.slice(0, 140));
      }
    }
    if (typeof resp.json === 'function') {
      return await resp.json();
    }
    if (typeof resp.data === 'string') {
      try {
        return JSON.parse(resp.data);
      } catch (_e) {
        throw new Error('本地引擎返回非 JSON 内容: ' + resp.data.slice(0, 140));
      }
    }
    if (resp.data && typeof resp.data === 'object') {
      return resp.data;
    }
    if (typeof resp === 'object') {
      return resp;
    }
    throw new Error('无法解析本地引擎返回内容');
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

  async function eprjphysWorkbenchReveal() {
    if (
      typeof eda === 'undefined' ||
      !eda.sys_IFrame ||
      typeof eda.sys_IFrame.openIFrame !== 'function'
    ) {
      showInfo(
        '当前环境不支持 eda.sys_IFrame.openIFrame，请在嘉立创 EDA 专业版 4.1+ 中运行。',
        'EprjPhys',
      );
      return;
    }
    await eda.sys_IFrame.openIFrame('/iframe/index.html', 1080, 720, 'eprjphys_main_panel', {
      title: 'EprjPhys 板级电热与回流预检',
      minimizeButton: true,
      maximizeButton: true,
      grayscaleMask: false,
    });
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
      const cachedBoards = data.cached_boards != null ? data.cached_boards : 0;
      const cachedAnalyses = data.cached_analyses != null ? data.cached_analyses : 0;
      const msg =
        '已连接 EprjPhys 本地引擎 (' + baseUrl + ')\n' +
        '版本: ' + (data.version || EXTENSION_VERSION) + ' (build: ' + serverStamp + ')\n' +
        '扩展构建: ' + ident.buildStamp + ' | clientId: ' + ident.clientId + '\n' +
        '当前文档 UUID: ' + (ident.documentUuid || '未打开 PCB') + '\n' +
        '计算组件: ' + stack + '\n' +
        '已缓存工程: ' + cachedBoards + ' 个 | 已缓存结果: ' + cachedAnalyses + ' 条';
      showToast(
        'EprjPhys 本地引擎连接成功 (v' + (data.version || EXTENSION_VERSION) + ')',
        'success',
      );
      showInfo(msg, 'EprjPhys 本地引擎状态');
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
        ? '本地引擎服务尚未启动，或尚未开启「外部交互权限」。'
        : truncatedDetail;
      const hint =
        '未能连接 EprjPhys 本地引擎 (' + baseUrl + ')。\n\n' +
        '原因: ' + summaryReason + '\n\n' +
        '排查步骤:\n' +
        '1. 打开插件面板，点击底部引擎状态进行配置或启动。\n' +
        '2. 在嘉立创 EDA 专业版「设置 → 扩展管理器」中，为 EprjPhys 开启「外部交互权限」（用于访问本机端口与读取当前 PCB）。' +
        (isTech ? '\n\n技术摘要: ' + truncatedDetail : '');
      showToast('未能连接 EprjPhys 本地引擎，请在插件面板中配置或启动引擎', 'error');
      showInfo(hint, 'EprjPhys 本地引擎未连接');
    }
  }

  function eprjphysKitAbout() {
    const content =
      'EprjPhys 电热与回流预检扩展 v' + EXTENSION_VERSION + ' (build: ' + BUILD_STAMP + ')\n' +
      '协议: MIT License (本地运行，零云端上传)\n\n' +
      '核心能力:\n' +
      '• 2.5D 多层电源铜皮直流压降 (DC IR-Drop)、Power+GND 回路压降与热点 ROI 局部加密\n' +
      '• 过孔载流评估、全板多电源轨一键体检与 Top-N 过载过孔排序\n' +
      '• 2.5D 各向异性电-热固定点耦合 (ρ(T) 温漂与器件发热功耗)\n' +
      '• 高速信号参考平面跨分割与反焊盘空洞几何预检\n' +
      '• 虚拟试算 (What-If) → 原生 DRC 门控补孔 → 自动复检对比 → 离线 HTML 报告闭环\n' +
      '• 可视化源/负载角色编辑器与 power-intent.yaml 读写管理\n' +
      '• 仅限回环地址的 OTA 任务模块热更新与回滚机制\n\n' +
      '建模边界声明:\n' +
      '本工具为确定性板级预检/筛查引擎（稳态直流 + 准静态回流几何 + 2.5D 自然对流/线性辐射热模型），' +
      '不包含交流趋肤效应、全波三维电磁场或三维流体 CFD，不替代商业签核仿真。';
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
  };
})();
