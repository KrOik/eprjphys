var edaEsbuildExportName = (() => {
  'use strict';

  const EXTENSION_VERSION = '0.1.0';
  const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:49620';
  const BRIDGE_URL_STORAGE_KEY = 'eprjphys_bridge_url';
  const LOCALHOST_URL_RE = /^https?:\/\/(?:127\.0\.0\.1|localhost)(?::\d{1,5})?$/i;

  function getSavedBridgeUrl() {
    try {
      if (typeof window !== 'undefined' && window.localStorage) {
        const saved = String(window.localStorage.getItem(BRIDGE_URL_STORAGE_KEY) || '').trim().replace(/\/+$/, '');
        if (saved && LOCALHOST_URL_RE.test(saved)) {
          return saved;
        }
      }
    } catch (_e) {
      // Ignore storage access errors in sandboxed host environments
    }
    return DEFAULT_BRIDGE_URL;
  }

  async function parseResponseJson(resp) {
    if (!resp) {
      throw new Error('本地引擎返回空响应（请确认已启动 eprjphys serve）');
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
    if (typeof eda !== 'undefined' && eda.sys_MessageBox && typeof eda.sys_MessageBox.showInformationMessage === 'function') {
      eda.sys_MessageBox.showInformationMessage(content, title || 'EprjPhys');
    } else if (typeof eda !== 'undefined' && eda.sys_Dialog && typeof eda.sys_Dialog.showInformationMessage === 'function') {
      eda.sys_Dialog.showInformationMessage(content, title || 'EprjPhys');
    } else {
      console.log('[EprjPhys]', title || '', content);
    }
  }

  function showToast(message, type) {
    if (typeof eda !== 'undefined' && eda.sys_Message && typeof eda.sys_Message.showToastMessage === 'function') {
      eda.sys_Message.showToastMessage(message, type || 'info', 4);
      return true;
    }
    return false;
  }

  function activate() {
    // No background polling on activation; user opens panel or runs checks on demand.
  }

  async function openPanel() {
    if (typeof eda === 'undefined' || !eda.sys_IFrame || typeof eda.sys_IFrame.openIFrame !== 'function') {
      showInfo('当前环境不支持 eda.sys_IFrame.openIFrame，请在嘉立创 EDA 专业版 4.1+ 中运行。', 'EprjPhys');
      return;
    }
    await eda.sys_IFrame.openIFrame('/iframe/index.html', 980, 680, 'eprjphys_main_panel', {
      title: 'EprjPhys 板级电热与回流预检',
      minimizeButton: true,
      maximizeButton: true,
      grayscaleMask: false,
    });
  }

  async function checkBridge() {
    const baseUrl = getSavedBridgeUrl();
    const url = baseUrl + '/health';
    try {
      if (typeof eda === 'undefined' || !eda.sys_ClientUrl || typeof eda.sys_ClientUrl.request !== 'function') {
        throw new Error('缺少 eda.sys_ClientUrl.request API');
      }
      const resp = await eda.sys_ClientUrl.request(url, 'GET');
      const data = await parseResponseJson(resp);
      const httpBad = resp && ((typeof resp.ok === 'boolean' && !resp.ok) || (typeof resp.status === 'number' && resp.status >= 400));
      if (httpBad || !data || data.ok !== true) {
        const msg = (data && (data.user_message || data.error)) || ('HTTP ' + ((resp && resp.status) || 'Error'));
        const hints = data && Array.isArray(data.hints) && data.hints.length > 0
          ? '\n\n建议操作:\n' + data.hints.map((h, i) => (i + 1) + '. ' + h).join('\n')
          : '';
        throw new Error(msg + hints);
      }
      const stack = Array.isArray(data.solver_stack)
        ? data.solver_stack.join(', ')
        : data.solver_stack && typeof data.solver_stack === 'object'
          ? Object.entries(data.solver_stack).map(([k, v]) => k + ':' + v).join(', ')
          : String(data.solver_stack || 'ready');
      const cachedBoards = data.cached_boards != null ? data.cached_boards : 0;
      const cachedAnalyses = data.cached_analyses != null ? data.cached_analyses : 0;
      const msg =
        '已连接 EprjPhys 本地引擎 (' + baseUrl + ')\n' +
        '版本: ' + (data.version || EXTENSION_VERSION) + '\n' +
        '计算组件: ' + stack + '\n' +
        '已缓存工程: ' + cachedBoards + ' 个 | 已缓存结果: ' + cachedAnalyses + ' 条';
      showToast('EprjPhys 本地引擎连接成功 (v' + (data.version || EXTENSION_VERSION) + ')', 'success');
      showInfo(msg, 'EprjPhys 本地引擎状态');
    } catch (err) {
      const detail = err && err.message ? err.message : String(err);
      const hint =
        '未能连接 EprjPhys 本地引擎 (' + baseUrl + ')。\n\n' +
        '原因: ' + detail + '\n\n' +
        '排查步骤:\n' +
        '1. 在本机终端启动本地引擎：\n' +
        '   eprjphys serve --host 127.0.0.1 --port 49620\n' +
        '2. 在嘉立创 EDA 专业版「设置 → 扩展管理器」中，为 EprjPhys 开启「外部交互权限」（用于访问本机端口与读取当前 PCB）。';
      showToast('未能连接 EprjPhys 本地引擎，请先启动 eprjphys serve', 'error');
      showInfo(hint, 'EprjPhys 本地引擎未连接');
    }
  }

  function about() {
    const content =
      'EprjPhys 电热与回流预检扩展 v' + EXTENSION_VERSION + '\n' +
      '协议: MIT License (本地运行，零云端上传)\n\n' +
      '核心能力:\n' +
      '• 2.5D 多层电源铜皮直流压降 (DC IR-Drop) 与电流密度 |J|\n' +
      '• 过孔载流评估与 Top-N 过载过孔排序\n' +
      '• 2.5D 各向异性电-热固定点耦合 (ρ(T) 温漂)\n' +
      '• 高速信号参考平面跨分割与反焊盘空洞几何预检\n' +
      '• Shapely 自由空间加法补孔 + 原生命令组/重铺铜/DRC 事务回滚门控\n\n' +
      '建模边界声明:\n' +
      '本工具为确定性板级预检/筛查引擎（稳态直流 + 准静态回流几何 + 2.5D 自然对流/线性辐射热模型），' +
      '不包含交流趋肤效应、全波三维电磁场或三维流体 CFD，不替代商业签核仿真。';
    showInfo(content, '关于 EprjPhys');
  }

  return {
    activate,
    openPanel,
    checkBridge,
    about,
  };
})();
