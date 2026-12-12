  function isSingleLineFilesystemPath(str) {
    if (!str || /[\r\n]/.test(str)) return false;
    const t = str.trim();
    return /^(?:[A-Za-z]:[\\/]|\\\\|\/[^\s]+)/.test(t);
  }

  async function copyTextToClipboard(text, opts) {
    const rawStr = String(text == null ? '' : text);
    const o = opts || {};
    let outStr = rawStr;
    if (!o.skipWatermark && !isSingleLineFilesystemPath(rawStr) &&
        typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.weaveText === 'function') {
      try {
        outStr = EpWatermark.weaveText(rawStr, { maxAnchors: 4 });
      } catch (_eWm) {
        outStr = rawStr;
      }
    }
    let copied = false;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(outStr);
        copied = true;
      }
    } catch (_e) {
      // Fallback below
    }
    if (!copied) {
      try {
        const ta = document.createElement('textarea');
        ta.value = outStr;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        if (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.setInternalCopyGuard === 'function') {
          EpWatermark.setInternalCopyGuard(true);
        }
        try {
          copied = document.execCommand('copy');
        } finally {
          if (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.setInternalCopyGuard === 'function') {
            EpWatermark.setInternalCopyGuard(false);
          }
          document.body.removeChild(ta);
        }
      } catch (_e2) {
        copied = false;
      }
    }
    if (copied && typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
      const ws = (typeof Router !== 'undefined' && Router && typeof Router.current === 'function')
        ? Router.current()
        : 'unknown';
      EpTelemetry.track('artifact.copied', {
        ws,
        source: String(o.source || 'clipboard_helper').slice(0, 32),
        chars_bucket: typeof EpTelemetry.bucketChars === 'function' ? EpTelemetry.bucketChars(rawStr.length) : 'unknown',
      });
    }
    return copied;
  }

  function prepareWatermarkedDownload(content, filename, mimeType) {
    const raw = String(content == null ? '' : content);
    const fname = String(filename || '').toLowerCase();
    const mime = String(mimeType || '').toLowerCase();
    const dotIdx = fname.lastIndexOf('.');
    const ext = dotIdx >= 0 ? fname.slice(dotIdx + 1) : '';
    let format = ext || 'txt';
    let out = raw;
    if (typeof EpWatermark !== 'undefined' && EpWatermark) {
      if (mime.indexOf('csv') >= 0 || ext === 'csv') {
        format = 'csv';
        if (typeof EpWatermark.weaveCsv === 'function') out = EpWatermark.weaveCsv(raw);
      } else if (mime.indexOf('markdown') >= 0 || ext === 'md' || mime.indexOf('text/plain') >= 0 || ext === 'txt') {
        format = (ext === 'md' || mime.indexOf('markdown') >= 0) ? 'md' : 'txt';
        if (typeof EpWatermark.weaveText === 'function') out = EpWatermark.weaveText(raw);
      } else if (mime.indexOf('json') >= 0 || ext === 'json') {
        format = fname.indexOf('sarif') >= 0 ? 'sarif' : 'json';
        if (typeof EpWatermark.weaveStructuredJson === 'function') out = EpWatermark.weaveStructuredJson(raw);
      } else if (mime.indexOf('html') >= 0 || ext === 'html' || ext === 'htm') {
        format = 'html';
      } else if (mime.indexOf('xml') >= 0 || ext === 'xml') {
        format = 'xml';
      } else if (mime.indexOf('yaml') >= 0 || ext === 'yaml' || ext === 'yml') {
        format = 'yaml';
      }
    }
    if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
      const ws = (typeof Router !== 'undefined' && Router && typeof Router.current === 'function')
        ? Router.current()
        : 'unknown';
      EpTelemetry.track('artifact.export', {
        ws,
        format,
        chars_bucket: typeof EpTelemetry.bucketChars === 'function' ? EpTelemetry.bucketChars(raw.length) : 'unknown',
      });
    }
    return out;
  }

  if (typeof downloadTextBlob === 'function' && !downloadTextBlob.__epWatermarkWrapped) {
    const _rawDownloadTextBlob = downloadTextBlob;
    downloadTextBlob = function downloadTextBlobWatermarked(content, filename, mimeType) {
      const finalContent = prepareWatermarkedDownload(content, filename, mimeType);
      return _rawDownloadTextBlob(finalContent, filename, mimeType);
    };
    downloadTextBlob.__epWatermarkWrapped = true;
  }

  function showBanner(msg, level, opts) {
    const el = $('banner');
    const body = $('bannerBody');
    const actions = $('bannerActions');
    const o = opts || {};
    el.className = 'banner show ' + (level || 'info');

    let html = '<div class="banner-line">';
    if (o.title) {
      html += '<span class="banner-title">' + escapeHtml(o.title) + '：</span>';
    }
    html += '<span id="bannerText">' + escapeHtml(msg || '') + '</span></div>';

    if (Array.isArray(o.hints) && o.hints.length > 0) {
      html += '<ul class="banner-hints">' + o.hints.map((h) => '<li>' + escapeHtml(h) + '</li>').join('') + '</ul>';
    }
    if (o.detail) {
      html += '<details class="banner-tech"><summary>查看技术详情</summary><pre>' + escapeHtml(o.detail) + '</pre></details>';
    }
    body.innerHTML = html;

    actions.innerHTML = '';
    if (o.copyCommand) {
      const btnCopy = document.createElement('button');
      btnCopy.type = 'button';
      btnCopy.className = 'btn btn-xs';
      btnCopy.textContent = '复制启动命令';
      btnCopy.addEventListener('click', async () => {
        const ok = await copyTextToClipboard(o.copyCommand);
        btnCopy.textContent = ok ? '已复制' : '请手动复制';
        setTimeout(() => { btnCopy.textContent = '复制启动命令'; }, 1800);
      });
      actions.appendChild(btnCopy);
    }
    if (o.actionLabel && typeof o.onAction === 'function') {
      const btnAct = document.createElement('button');
      btnAct.type = 'button';
      btnAct.className = 'btn btn-xs btn-primary';
      btnAct.textContent = o.actionLabel;
      btnAct.addEventListener('click', o.onAction);
      actions.appendChild(btnAct);
    }
    const btnClose = document.createElement('button');
    btnClose.type = 'button';
    btnClose.id = 'btnCloseBanner';
    btnClose.className = 'btn btn-xs btn-ghost';
    btnClose.textContent = '关闭';
    btnClose.addEventListener('click', hideBanner);
    actions.appendChild(btnClose);

    scheduleHeatmapRender();
  }

  function hideBanner() {
    $('banner').className = 'banner';
    scheduleHeatmapRender();
  }

  function normalizeError(err, context) {
    if (err && err.error_code === 'ORIGIN_FORBIDDEN') {
      return {
        title: '当前页面未获引擎连接权限',
        message: '请从嘉立创 EDA 的扩展菜单打开 EprjPhys 面板。',
        detail: err.technical_detail || err.message,
        code: err.error_code,
      };
    }
    if (err && (err.user_title || err.user_message || Array.isArray(err.hints))) {
      return {
        title: err.user_title || context || '操作未能完成',
        message: err.user_message || err.message || '请稍后重试。',
        hints: Array.isArray(err.hints) ? err.hints : [],
        detail: err.technical_detail || (err.message && err.message !== err.user_message ? err.message : ''),
        code: err.error_code || err.code || '',
        copyCommand: err.copyCommand || null,
      };
    }
    const raw = String((err && err.message) || err || '未知错误');
    const low = raw.toLowerCase();
    if (err && err.name === 'AbortError' || low.includes('timeout') || low.includes('超时')) {
      return {
        title: '本地引擎响应超时',
        message: '计算耗时超出预期，已自动取消本次等待。',
        hints: [
          '可在「高级选项」中将检查精度切换为「标准 (0.5 mm)」或「快速 (1.0 mm)」，或先取消「同时评估温升」。',
          '确认本地引擎仍在运行。',
        ],
        detail: raw,
        code: 'TIMEOUT',
      };
    }
    if (
      low.includes('failed to fetch') ||
      low.includes('load failed') ||
      low.includes('networkerror') ||
      low.includes('econnrefused') ||
      low.includes('err_connection') ||
      low.includes('空响应')
    ) {
      const hints = hasEda()
        ? [
            SERVE_START_CMD,
            '步骤 2：若服务已启动仍无法连接，请在嘉立创 EDA「设置 → 扩展管理器 → EprjPhys」中开启「外部交互权限」。',
          ]
        : [
            SERVE_START_CMD,
            '等待面板自动连接。',
          ];
      return {
        title: '未能连接本地求解引擎',
        message: hasEda()
          ? '本机求解服务尚未启动，或嘉立创 EDA 尚未授予插件「外部交互权限」。'
          : '未检测到运行中的本地求解服务。',
        hints,
        detail: raw,
        code: 'CONNECTION_FAILED',

      };
    }
    if (low.includes('permission') || low.includes('权限')) {
      return {
        title: '缺少嘉立创 EDA 外部交互权限',
        message: '插件需要外部交互权限才能读取当前 PCB 并连接本机求解引擎。',
        hints: [
          '请在嘉立创 EDA「设置 → 扩展管理器 → EprjPhys」中开启「外部交互权限」。',
          '也可点击「打开本地文件...」手动选择导出的 .epro2/.epcb2 文件。',
        ],
        detail: raw,
        code: 'PERMISSION_DENIED',
      };
    }
    return {
      title: context || '操作失败',
      message: raw,
      hints: [],
      detail: '',
      code: '',
    };
  }

  function showErrorBanner(err, context, extraOpts) {
    const info = normalizeError(err, context);
    if (info.code === 'CONNECTION_FAILED') setConnStatus(false, '未连接');
    showBanner(info.message, 'err', Object.assign({
      title: info.title,
      hints: info.hints,
      detail: info.detail,
      copyCommand: info.copyCommand,
    }, extraOpts || {}));
  }

  function validateLoopbackOtaOrigin(rawUrl) {
    const trimmed = String(rawUrl || '').trim();
    const m = OTA_LOOPBACK_RE.exec(trimmed);
    if (!m) {
      const err = new Error('OTA 仅允许本地回环源 (http://127.0.0.1:49620 或 http://localhost:49620)');
      err.code = 'OTA_ORIGIN_NOT_LOOPBACK';
      throw err;
    }
    if (m[1] !== undefined) {
      const port = Number(m[1]);
      if (!Number.isInteger(port) || port < 1 || port > 65535) {
        const err = new Error('OTA 端口无效: ' + m[1]);
        err.code = 'OTA_ORIGIN_NOT_LOOPBACK';
        throw err;
      }
    }
    return trimmed.replace(/\/+$/, '');
  }

  function packJsonEnvelope(key, payload) {
    const serialized = JSON.stringify(payload);
    const out = payload && typeof payload === 'object' ? Object.assign({}, payload) : { value: payload };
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
        } catch (_e) {
          const err = new Error('BRIDGE_RESPONSE_ENVELOPE_INVALID');
          err.code = 'BRIDGE_RESPONSE_ENVELOPE_INVALID';
          throw err;
        }
      }
    }
    return raw;
  }

  async function readEdaProjectContext() {
    const ctx = {
      hasEda: hasEda(),
      projectUuid: state.projectUuid || null,
      projectName: state.projectName || '',
      documentUuid: null,
      boardName: '',
      hasOpenPcb: false,
    };
    if (!ctx.hasEda) return ctx;
    try {
      if (eda.dmt_Project && typeof eda.dmt_Project.getCurrentProjectInfo === 'function') {
        const proj = await eda.dmt_Project.getCurrentProjectInfo();
        if (proj && typeof proj === 'object') {
          if (typeof proj.uuid === 'string' && proj.uuid.trim()) {
            ctx.projectUuid = proj.uuid.trim();
          }
          const pName = proj.friendlyName || proj.name || proj.title || '';
          if (typeof pName === 'string' && pName.trim()) {
            ctx.projectName = pName.trim();
          }
        }
      }
    } catch (_eProj) {
      // Host API optional
    }
    try {
      if (eda.dmt_Pcb && typeof eda.dmt_Pcb.getCurrentPcbInfo === 'function') {
        const pcb = await eda.dmt_Pcb.getCurrentPcbInfo();
        if (pcb && typeof pcb === 'object') {
          if (typeof pcb.uuid === 'string' && pcb.uuid.trim()) {
            ctx.documentUuid = pcb.uuid.trim();
            ctx.hasOpenPcb = true;
          }
          const bName = pcb.name || pcb.title || pcb.friendlyName || '';
          if (typeof bName === 'string' && bName.trim()) {
            ctx.boardName = bName.trim();
            ctx.hasOpenPcb = true;
          }
        }
      }
    } catch (_ePcb) {
      // Host API optional
    }
    if (!ctx.documentUuid) {
      try {
        if (eda.dmt_SelectControl && typeof eda.dmt_SelectControl.getCurrentDocumentInfo === 'function') {
          const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
          if (doc && typeof doc === 'object') {
            if (typeof doc.parentProjectUuid === 'string' && doc.parentProjectUuid) {
              ctx.projectUuid = doc.parentProjectUuid;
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
            }
          }
        }
      } catch (_eDoc) {
        // Host API optional
      }
    }
    if (ctx.projectUuid) state.projectUuid = ctx.projectUuid;
    if (ctx.projectName) state.projectName = ctx.projectName;
    if (ctx.documentUuid) state.documentUuid = ctx.documentUuid;
    return ctx;
  }

  async function refreshDocumentUuid() {
    if (!hasEda()) return state.documentUuid;
    try {
      if (eda.dmt_Pcb && typeof eda.dmt_Pcb.getCurrentPcbInfo === 'function') {
        const info = await eda.dmt_Pcb.getCurrentPcbInfo();
        if (info && typeof info.uuid === 'string' && info.uuid) {
          state.documentUuid = info.uuid;
          return state.documentUuid;
        }
      }
    } catch (_e) {
      // ignore
    }
    try {
      if (eda.dmt_SelectControl && typeof eda.dmt_SelectControl.getCurrentDocumentInfo === 'function') {
        const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
        if (doc && typeof doc.uuid === 'string' && doc.uuid) {
          state.documentUuid = doc.uuid;
          return state.documentUuid;
        }
      }
    } catch (_e2) {
      // ignore
    }
    return state.documentUuid;
  }

  function createBundledTaskModule() {
    return {
      abi: 1,
      isIdle: () => state.activeBusyTasks === 0,
      setOwnershipGuard: () => {},
      setExecutionDeadline: () => {},
      handlers: {
        '/bridge/eprjphys/ping': async () => ({ ok: true, abi: 1, buildStamp: BUILD_STAMP }),
      },
    };
  }

  function createInlineOtaController() {
    const hasFunction = typeof Function === 'function';
    const hasSubtle = Boolean(
      typeof crypto !== 'undefined' &&
      crypto &&
      crypto.subtle &&
      typeof crypto.subtle.digest === 'function'
    );
    const supported = hasFunction && hasSubtle;

    let current = createBundledTaskModule();
    let previous = null;
    let otaState = supported ? 'bundled' : 'unsupported';
    let stableState = otaState;
    let revision = null;
    let checking = false;
    let lastError = supported ? null : 'EDA 4.x 受限沙箱未提供 Function 或 crypto.subtle.digest，已降级为内置模式';
    const rejected = new Set();

    function getStatus() {
      return {
        state: otaState,
        supported,
        revision,
        canRollback: Boolean(previous),
        checking,
        lastError,
        rejectedCount: rejected.size,
      };
    }

    function confirmTask() {
      if (otaState === 'probation') {
        otaState = 'confirmed';
        stableState = 'confirmed';
      }
    }

    async function fetchTextBudget(url, deadlineMs) {
      const remaining = deadlineMs - Date.now();
      if (remaining <= 0) {
        const e = new Error('OTA_TIMEOUT');
        e.code = 'OTA_TIMEOUT';
        throw e;
      }
      const reqPromise = (async () => {
        if (hasEda() && eda.sys_ClientUrl && typeof eda.sys_ClientUrl.request === 'function') {
          const resp = await eda.sys_ClientUrl.request(url, 'GET', undefined, {
            headers: { 'Cache-Control': 'no-store' },
          });
          if (resp && typeof resp.ok === 'boolean' && !resp.ok) {
            throw new Error('HTTP ' + (resp.status || 'ERR'));
          }
          if (typeof resp === 'string') return resp;
          if (resp && typeof resp.text === 'function') return await resp.text();
          if (resp && typeof resp.data === 'string') return resp.data;
          if (resp && typeof resp === 'object') return JSON.stringify(resp);
          throw new Error('OTA_INVALID_RESPONSE');
        }
        const resp = await window.fetch(url, { method: 'GET', cache: 'no-store' });
        if (!resp.ok) {
          throw new Error('HTTP ' + resp.status);
        }
        return await resp.text();
      })();
      return await new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          const e = new Error('OTA_TIMEOUT');
          e.code = 'OTA_TIMEOUT';
          reject(e);
        }, Math.max(1, remaining));
        reqPromise.then(
          (val) => { clearTimeout(timer); resolve(val); },
          (err) => { clearTimeout(timer); reject(err); }
        );
      });
    }

    async function check() {
      if (!supported) {
        return { ok: false, state: 'unsupported', error: lastError };
      }
      if (checking) {
        return { ok: false, state: otaState, error: 'OTA_CHECK_IN_PROGRESS' };
      }
      checking = true;
      const deadlineMs = Date.now() + OTA_BUDGET_MS;
      try {
        const origin = validateLoopbackOtaOrigin(getValidatedBridgeBase());
        const manifestText = await fetchTextBudget(origin + '/ota/manifest', deadlineMs);
        const manifest = JSON.parse(manifestText);
        if (
          !manifest ||
          manifest.abi !== 1 ||
          typeof manifest.sha256 !== 'string' ||
          !OTA_SHA256_RE.test(manifest.sha256) ||
          !Number.isInteger(manifest.bytes) ||
          manifest.bytes < 1 ||
          manifest.bytes > OTA_MAX_BYTES
        ) {
          throw new Error('OTA_MANIFEST_INVALID');
        }
        if (rejected.has(manifest.sha256)) {
          return { ok: true, skipped: true, reason: 'REVISION_REJECTED' };
        }
        if (revision === manifest.sha256) {
          if (otaState === 'failed') {
            otaState = stableState;
            lastError = null;
          }
          return { ok: true, unchanged: true };
        }
        const code = await fetchTextBudget(origin + '/ota/bundles/' + manifest.sha256 + '.js', deadlineMs);
        const rawBytes = new TextEncoder().encode(code);
        if (rawBytes.byteLength !== manifest.bytes) {
          throw new Error('OTA_SIZE_MISMATCH');
        }
        const digestBuf = await crypto.subtle.digest('SHA-256', rawBytes);
        const digestArr = new Uint8Array(digestBuf);
        let hex = '';
        for (let i = 0; i < digestArr.length; i += 1) {
          hex += digestArr[i].toString(16).padStart(2, '0');
        }
        if (hex !== manifest.sha256) {
          throw new Error('OTA_HASH_MISMATCH');
        }
        if (state.activeBusyTasks > 0 || !current.isIdle()) {
          return { ok: false, deferred: true, error: 'TASK_MODULE_BUSY' };
        }
        const factory = new Function(
          'eda',
          code + '\nreturn typeof eprjphysTaskModule !== "undefined" ? eprjphysTaskModule : null;'
        );
        const candidate = factory(hasEda() ? eda : undefined);
        if (
          !candidate ||
          candidate.abi !== 1 ||
          typeof candidate.isIdle !== 'function' ||
          typeof candidate.setOwnershipGuard !== 'function' ||
          typeof candidate.setExecutionDeadline !== 'function' ||
          !candidate.handlers ||
          candidate.isIdle() !== true
        ) {
          throw new Error('TASK_MODULE_ABI_MISMATCH');
        }
        for (const reqKey of Object.keys(current.handlers || {})) {
          if (typeof candidate.handlers[reqKey] !== 'function') {
            throw new Error('TASK_MODULE_HANDLER_SUPERSET_VIOLATION');
          }
        }
        previous = { module: current, revision };
        current = candidate;
        revision = manifest.sha256;
        otaState = 'probation';
        stableState = 'probation';
        lastError = null;
        return { ok: true, swapped: true, revision };
      } catch (err) {
        otaState = 'failed';
        lastError = err && err.message ? err.message : String(err);
        return { ok: false, error: lastError };
      } finally {
        checking = false;
      }
    }

    function rollback() {
      if (checking) throw new Error('OTA_CHECK_IN_PROGRESS');
      if (state.activeBusyTasks > 0 || !current.isIdle()) throw new Error('TASK_MODULE_BUSY');
      if (!previous) throw new Error('NO_PREVIOUS_MODULE');
      if (revision) rejected.add(revision);
      current = previous.module;
      revision = previous.revision;
      previous = null;
      otaState = 'rolled-back';
      stableState = 'rolled-back';
      lastError = null;
      return getStatus();
    }

    return { getStatus, check, confirmTask, rollback };
  }

  const otaController = createInlineOtaController();

  function arrayBufferToBase64(buffer) {
    const bytes = new Uint8Array(buffer);
    const chunkSize = 0x8000;
    const parts = [];
    for (let i = 0; i < bytes.length; i += chunkSize) {
      const slice = bytes.subarray(i, Math.min(i + chunkSize, bytes.length));
      let s = '';
      for (let j = 0; j < slice.length; j++) {
        s += String.fromCharCode(slice[j]);
      }
      parts.push(s);
    }
    return btoa(parts.join(''));
  }

  async function fileOrBlobToBase64(fileLike) {
    if (fileLike instanceof ArrayBuffer) {
      return arrayBufferToBase64(fileLike);
    }
    if (ArrayBuffer.isView(fileLike)) {
      return arrayBufferToBase64(fileLike.buffer.slice(fileLike.byteOffset, fileLike.byteOffset + fileLike.byteLength));
    }
    if (fileLike && typeof fileLike.arrayBuffer === 'function') {
      const ab = await fileLike.arrayBuffer();
      return arrayBufferToBase64(ab);
    }
    if (typeof fileLike === 'string') {
      const enc = new TextEncoder();
      return arrayBufferToBase64(enc.encode(fileLike).buffer);
    }
    throw new Error('不支持的工程文件格式，请重新导出 .epro2 或 .epcb2 文件。');
  }

  async function parseHttpResponse(resp) {
    if (!resp) {
      throw new Error('本地引擎返回空响应');
    }
    if (typeof resp === 'string') {
      try {
        return JSON.parse(resp);
      } catch (_e) {
        throw new Error('本地引擎返回非 JSON 内容: ' + resp.slice(0, 140));
      }
    }
    if (typeof resp.text === 'function') {
      const text = await resp.text();
      if (!text || !text.trim()) {
        return null;
      }
      try {
        return JSON.parse(text);
      } catch (_e) {
        throw new Error('本地引擎返回非 JSON 内容 (HTTP ' + (resp.status || 'ERR') + '): ' + text.slice(0, 140));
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
    throw new Error('无法解析本地引擎响应');
  }

  async function bridgeRequest(path, method, bodyObj, options) {
    const opts = options || {};
    const baseUrl = getValidatedBridgeBase();
    const url = baseUrl + path;
    const control = /^\/(health|status|api\/v1\/(jobs|lifecycle)\/)/.test(path);
    if (!control && !state.connected && /^\/api\/v1\/(vcs|ci|patch|analyze|inspect|what-if)/.test(path)) {
      EngineController.open();
      throw Error('请先连接本地引擎。');
    }
    if (!control && method === 'POST' && state.connected &&
        /analyze|impedance|what-if|study|gnd-return|ci\/run/.test(path)) EngineController.observeTask();
    const docUuid = control ? null : await refreshDocumentUuid();
    const signal = opts.signal;
    if (signal && signal.aborted) throw new DOMException('已取消', 'AbortError');
    const extraHeaders = opts.headers || (!('timeoutMs' in opts) && !('headers' in opts) && !('signal' in opts) ? opts : {});
    const headers = Object.assign(
      {
        'X-EprjPhys-Client-Id': CLIENT_ID,
        'X-EprjPhys-Build-Stamp': BUILD_STAMP,
      },
      extraHeaders || {}
    );
    if (docUuid) {
      headers['X-EprjPhys-Document-Uuid'] = docUuid;
    }
    const timeoutMs = opts.timeoutMs || (path === '/health' ? 10000 : 120000);
    let payload;
    if (bodyObj !== undefined && bodyObj !== null) {
      headers['Content-Type'] = 'application/json';
      payload = JSON.stringify(bodyObj);
    }

    let resp;
    const controller = new AbortController();
    const onCancel = () => controller.abort();
    if (signal) signal.addEventListener('abort', onCancel, { once: true });
    const timerId = setTimeout(() => controller.abort(), timeoutMs);
    try {
      if (hasEda() && eda.sys_ClientUrl && typeof eda.sys_ClientUrl.request === 'function') {
        const aborted = new Promise((_resolve, reject) => {
          controller.signal.addEventListener('abort', () => {
            reject(new DOMException('请求超时或已取消', 'AbortError'));
          }, { once: true });
        });
        resp = await Promise.race([
          eda.sys_ClientUrl.request(url, method, payload, { headers }),
          aborted,
        ]);
      } else {
        resp = await window.fetch(url, { method, headers, body: payload, signal: controller.signal });
      }
    } finally {
      clearTimeout(timerId);
      if (signal) signal.removeEventListener('abort', onCancel);
    }
    const rawData = await parseHttpResponse(resp);
    const data = unpackJsonEnvelope(
      rawData,
      'eprjphysResultJson',
      'eprjphysAnalyzeJson',
      'eprjphysInspectJson',
      'eprjphysHealthJson',
      'eprjphysWhatIfJson',
      'eprjphysRecheckJson',
      'eprjphysScanRailsJson',
      'eprjphysIntentJson',
      'eprjphysReportJson'
    );
    const httpBad = resp && ((typeof resp.ok === 'boolean' && !resp.ok) || (typeof resp.status === 'number' && resp.status >= 400));
    if (httpBad || !data || data.ok === false) {
      const errObj = data && data.error && typeof data.error === 'object' ? data.error : null;
      const errStr = data && typeof data.error === 'string' ? data.error : '';
      const errMsg =
        (data && data.user_message) ||
        (errObj && errObj.message) ||
        errStr ||
        ('请求失败 (HTTP ' + ((resp && resp.status) || 'ERR') + ')');
      const err = new Error(errMsg);
      if (data && typeof data === 'object') {
        err.error_code = data.error_code || (errObj && errObj.code) || '';
        err.error_type = data.error_type || '';
        err.user_title = data.user_title || '';
        err.user_message = data.user_message || (errObj && errObj.message) || errStr || errMsg;
        err.hints = Array.isArray(data.hints) ? data.hints : [];
        err.technical_detail = data.technical_detail || (errObj && errObj.details ? JSON.stringify(errObj.details) : '');
        err.error_details = (errObj && errObj.details) || data.details || null;
        err.recoverable = Boolean(data.recoverable);
      }
      err.httpStatus = resp && resp.status;
      throw err;
    }
    return data;
  }

  function setConnStatus(ok, text, healthData) {
    const wasConnected = Boolean(state.connected);
    state.connected = Boolean(ok);
    const pill = $('connPill');
    pill.className = 'pill ' + (ok ? 'ok' : 'err');
    pill.textContent = text;
    const infoEl = $('serverCacheInfo');
    if (infoEl) {
      if (ok && healthData) {
        const b = healthData.cached_boards != null ? healthData.cached_boards : 0;
        const a = healthData.cached_analyses != null ? healthData.cached_analyses : 0;
        infoEl.textContent = '缓存: ' + b + ' 工程 / ' + a + ' 结果';
      } else if (!ok) {
        infoEl.textContent = '';
      }
    }
    if (state.connected && (!wasConnected || (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.hasSpec === 'function' && !EpWatermark.hasSpec()))) {
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.syncWithBridge === 'function') {
        EpTelemetry.syncWithBridge();
      }
    }
    if (!state.analysis) {
      renderRightPane();
    }
    AppStore.refresh();
  }

  function updateAdvButtonLabel() {
    const btn = $('btnAdvToggle');
    if (!btn) return;
    const dx = $('dxSelect').value;
    const coupled = $('chkCoupled').checked;
    const loopGnd = Boolean($('chkLoopGnd') && $('chkLoopGnd').checked);
    const roiZoom = Boolean($('chkRoiZoom') && $('chkRoiZoom').checked);
    const tags = [];
    if (dx === '1.0') tags.push('快速');
    else if (dx === '0.25') tags.push('精细');
    if (coupled) tags.push('含温升');
    if (loopGnd) tags.push('回路');
    if (roiZoom) tags.push('热点精算');
    const suffix = tags.length > 0 ? '(' + tags.join('·') + ')' : '';
    btn.textContent = '高级' + suffix + (state.advOpen ? ' ▴' : ' ▾');
  }

  function updateIntentToggleLabel() {
    const btn = $('btnIntentToggle');
    if (btn) {
      const dirtyMark = state.intentDirty ? '*' : '';
      btn.textContent = '供电与负载' + dirtyMark + (state.intentOpen ? ' ▴' : ' ▾');
    }
    const dirtyTag = $('intentDirtyTag');
    if (dirtyTag) {
      dirtyTag.style.display = state.intentDirty ? 'inline-block' : 'none';
    }
    const srcPill = $('intentSourcePill');
    if (srcPill) {
      const label = state.intentSource === 'file'
        ? '已加载 YAML'
        : state.intentSource === 'memory'
          ? '已应用自定义'
          : '自动识别';
      srcPill.textContent = label;
      srcPill.className = 'badge ' + (state.intentSource === 'file' ? 'ok' : 'info');
    }
  }

  function updateCachePill(origin, meta) {
    const el = $('cachePill');
    if (!el) return;
    if (!origin) {
      el.className = 'cache-pill';
      el.textContent = '';
      el.title = '';
      return;
    }
    if (origin === 'client') {
      el.className = 'cache-pill show hit';
      el.textContent = '本地缓存命中';
      el.title = '参数与板卡未变化，直接复用面板本地缓存（0 ms）。点击「强制重算」可重新计算。';
      return;
    }
    if (origin === 'server_memory' || origin === 'server_disk') {
      const srcLabel = origin === 'server_disk' ? '磁盘' : '内存';
      const ageStr = meta && Number.isFinite(Number(meta.age_s)) ? '，' + Math.round(Number(meta.age_s)) + ' 秒前计算' : '';
      el.className = 'cache-pill show hit';
      el.textContent = '服务缓存命中 (' + srcLabel + ')';
      el.title = '复用本地引擎' + srcLabel + '缓存结果' + ageStr + '。点击「强制重算」可重新计算。';
      return;
    }
    const ms = meta && Number.isFinite(Number(meta.elapsed_ms)) ? Math.round(Number(meta.elapsed_ms)) + ' ms' : '';
    el.className = 'cache-pill show fresh';
    el.textContent = ms ? '新计算 ' + ms : '新计算';
    el.title = '本次为实时重新计算的结果（已自动写入缓存）。';
  }

  function updateDirtyUi() {
    const tag = $('dirtyTag');
    if (tag) {
      tag.classList.toggle('show', Boolean(state.boardDirty));
    }
    renderKpis();
    AppStore.refresh();
  }

  function setControlsLocked(locked) {
    const ids = [
      'btnLocalFile', 'btnAnalyze', 'btnScanRails',
      'railSelect', 'inputVoltage', 'inputCurrent', 'dxSelect', 'chkCoupled',
      'chkLoopGnd', 'chkRoiZoom', 'btnLoadIntent', 'btnSaveIntent', 'btnResetIntent',
    ];
    for (const id of ids) {
      const el = $(id);
      if (!el) continue;
      if (locked) {
        el.disabled = true;
      } else {
        if (id === 'btnAnalyze' || id === 'btnScanRails') {
          el.disabled = !state.boardToken || state.rails.length === 0;
        } else if (id === 'btnLoadIntent' || id === 'btnSaveIntent' || id === 'btnResetIntent') {
          el.disabled = !state.boardToken;
        } else if (id === 'railSelect') {
          el.disabled = state.rails.length === 0;
        } else {
          el.disabled = false;
        }
      }
    }
  }

