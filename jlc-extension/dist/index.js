var edaEsbuildExportName = (() => {
  'use strict';

  const EXTENSION_VERSION = '0.1.0';
  const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:49620';

  async function parseResponseJson(resp) {
    if (!resp) {
      throw new Error('空响应（请检查本地 eprjphys serve 是否运行）');
    }
    if (typeof resp === 'string') {
      return JSON.parse(resp);
    }
    if (typeof resp.json === 'function') {
      return await resp.json();
    }
    if (typeof resp.text === 'function') {
      const txt = await resp.text();
      return JSON.parse(txt);
    }
    if (typeof resp.data === 'string') {
      return JSON.parse(resp.data);
    }
    if (resp.data && typeof resp.data === 'object') {
      return resp.data;
    }
    if (typeof resp === 'object') {
      return resp;
    }
    throw new Error('无法解析本地服务返回内容');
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
    const url = DEFAULT_BRIDGE_URL + '/health';
    try {
      if (typeof eda === 'undefined' || !eda.sys_ClientUrl || typeof eda.sys_ClientUrl.request !== 'function') {
        throw new Error('缺少 eda.sys_ClientUrl.request API');
      }
      const resp = await eda.sys_ClientUrl.request(url, 'GET');
      if (resp && typeof resp.ok === 'boolean' && !resp.ok) {
        throw new Error('HTTP ' + (resp.status || 'Error'));
      }
      const data = await parseResponseJson(resp);
      if (!data || data.ok !== true) {
        throw new Error((data && data.error) || '服务健康检查返回异常');
      }
      const stack = Array.isArray(data.solver_stack)
        ? data.solver_stack.join(', ')
        : data.solver_stack && typeof data.solver_stack === 'object'
          ? Object.entries(data.solver_stack).map(([k, v]) => k + ':' + v).join(', ')
          : String(data.solver_stack || 'ready');
      const msg =
        '已连接 EprjPhys 本地求解服务 (' + url + ')\n' +
        '版本: ' + (data.version || EXTENSION_VERSION) + '\n' +
        '求解栈: ' + stack + '\n' +
        '已缓存板卡数: ' + (data.cached_boards != null ? data.cached_boards : 0);
      showToast('EprjPhys 本地服务连接成功 (v' + (data.version || EXTENSION_VERSION) + ')', 'success');
      showInfo(msg, 'EprjPhys 本地求解服务状态');
    } catch (err) {
      const detail = err && err.message ? err.message : String(err);
      const hint =
        '未能连接 EprjPhys 本地求解服务 (' + url + ')。\n\n' +
        '错误信息: ' + detail + '\n\n' +
        '排查步骤:\n' +
        '1. 请先在本机终端启动桥接服务：\n' +
        '   eprjphys serve --host 127.0.0.1 --port 49620\n' +
        '2. 在嘉立创 EDA 专业版「扩展管理器」中，为 EprjPhys 开启「外部交互权限」（允许访问本地回环地址与导出当前工程文件）。';
      showToast('未能连接 EprjPhys 本地服务，请启动 eprjphys serve', 'error');
      showInfo(hint, 'EprjPhys 本地求解服务未连接');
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
