  // Endpoint state: loopback URLs persist in localStorage; remote third-party endpoints require
  // explicit secondary confirmation and remain session-only unless the user checks "保存并记住".
  // OTA updates remain strictly loopback-only via validateLoopbackOtaOrigin().
  let activeBridgeOrigin = DEFAULT_BRIDGE_URL;
  const confirmedRemoteOrigins = new Set();
  const warnedRemoteAutoUploadOrigins = new Set();

  function getRememberedRemoteOrigin() {
    try {
      const saved = String(window.localStorage.getItem(BRIDGE_URL_STORAGE_KEY) || '').trim().replace(/\/+$/, '');
      const remembered = String(window.localStorage.getItem(BRIDGE_URL_REMEMBER_REMOTE_KEY) || '').trim().replace(/\/+$/, '');
      const validSaved = saved ? parseEngineEndpointUrl(saved) : null;
      const validRemembered = remembered ? parseEngineEndpointUrl(remembered) : null;
      if (validSaved && validRemembered && validSaved === validRemembered && !isLoopbackEndpointUrl(validSaved)) {
        return validSaved;
      }
    } catch (_e) {
      // Ignore storage access errors
    }
    return null;
  }

  function isRememberedRemoteOrigin(origin) {
    if (!origin || isLoopbackEndpointUrl(origin)) return false;
    return getRememberedRemoteOrigin() === origin;
  }

  function syncBridgeUrlInputDisplay() {
    if ($('bridgeUrl')) $('bridgeUrl').value = activeBridgeOrigin;
    if ($('cfgTechSummary')) {
      const info = classifyEngineEndpoint(activeBridgeOrigin);
      const remembered = info && !info.isLoopback && isRememberedRemoteOrigin(activeBridgeOrigin);
      const scopeLabel = remembered ? '已记住' : '仅本次会话';
      const tag = info && !info.isLoopback
        ? (info.isRemotePlainHttp ? '（远程 · 明文 HTTP · ' + scopeLabel + '）' : '（远程 HTTPS · ' + scopeLabel + '）')
        : '（本机回环）';
      $('cfgTechSummary').textContent = '求解器引擎端口：' + activeBridgeOrigin + ' ' + tag;
    }
  }

  function makeInvalidBridgeUrlError(raw) {
    const err = new Error('求解器引擎端口格式无效，请使用 http:// 或 https:// 的主机与端口地址');
    err.user_title = '求解器引擎端口格式错误';
    err.user_message = '请输入合法的求解器引擎地址与端口（如 ' + DEFAULT_BRIDGE_URL + ' 或 http(s)://host:port），不支持非 HTTP(S) 协议或内嵌账号密码。';
    err.hints = ['请在「连接工程与求解器引擎」设置中检查求解器引擎端口后重试。'];
    err.technical_detail = 'Invalid solver engine URL: ' + raw;
    return err;
  }

  function initBridgeUrl() {
    activeBridgeOrigin = DEFAULT_BRIDGE_URL;
    try {
      const saved = String(window.localStorage.getItem(BRIDGE_URL_STORAGE_KEY) || '').trim().replace(/\/+$/, '');
      const valid = saved ? parseEngineEndpointUrl(saved) : null;
      if (valid && isLoopbackEndpointUrl(valid)) {
        activeBridgeOrigin = valid;
      } else {
        const remembered = getRememberedRemoteOrigin();
        if (valid && remembered && valid === remembered) {
          activeBridgeOrigin = valid;
          confirmedRemoteOrigins.add(valid);
        } else if (saved) {
          // Never silently restore non-loopback endpoints without explicit opt-in.
          window.localStorage.removeItem(BRIDGE_URL_STORAGE_KEY);
          window.localStorage.removeItem(BRIDGE_URL_REMEMBER_REMOTE_KEY);
        }
      }
    } catch (_e) {
      // Ignore storage access errors
    }
    syncBridgeUrlInputDisplay();
  }

  function getValidatedBridgeBase() {
    const valid = parseEngineEndpointUrl(activeBridgeOrigin);
    if (!valid) {
      activeBridgeOrigin = DEFAULT_BRIDGE_URL;
      return DEFAULT_BRIDGE_URL;
    }
    return valid;
  }

  function buildRemoteEndpointConfirmMessage(info) {
    const lines = [
      '您即将连接非本机回环的外部求解器引擎：',
      info.origin,
      '',
      '风险提示：',
      '1. 连接后，您的完整 PCB 工程文件（.epro2 / .epcb2）、网表、工程标识与供电意图将被发送至该外部服务器处理。',
      '2. 开发者不对第三方或用户自建远程服务器的安全性、隐私保护与数据留存作任何担保。',
      '3. 默认仅在本次面板会话中生效（不持久化），且已暂停自动静默上传，并为您派生独立隔离的会话密钥；若勾选下方「保存并记住」，退出或切换工程后将自动沿用该地址。',
    ];
    if (info.isRemotePlainHttp) {
      lines.push(
        '',
        '【高风险：明文 HTTP 传输】当前地址未使用 HTTPS 加密，PCB 工程数据在网络传输过程中可能被窃听或篡改。强烈建议改用 HTTPS 或切回本机回环地址（' + DEFAULT_BRIDGE_URL + '）。'
      );
    }
    return lines.join('\n');
  }

  async function confirmAndApplyBridgeUrl(rawInput) {
    const raw = (rawInput !== undefined
      ? String(rawInput || '')
      : ($('bridgeUrl') ? $('bridgeUrl').value : activeBridgeOrigin)
    ).trim().replace(/\/+$/, '') || DEFAULT_BRIDGE_URL;
    const info = classifyEngineEndpoint(raw);
    if (!info) {
      throw makeInvalidBridgeUrlError(raw);
    }
    const prev = activeBridgeOrigin;
    if (info.isLoopback) {
      activeBridgeOrigin = info.origin;
      try {
        window.localStorage.setItem(BRIDGE_URL_STORAGE_KEY, info.origin);
        window.localStorage.removeItem(BRIDGE_URL_REMEMBER_REMOTE_KEY);
      } catch (_e) {
        // Ignore storage errors
      }
      syncBridgeUrlInputDisplay();
      return { accepted: true, changed: prev !== info.origin, persisted: true, origin: info.origin, info };
    }
    let rememberRemote = isRememberedRemoteOrigin(info.origin);
    if (!confirmedRemoteOrigins.has(info.origin)) {
      const title = info.isRemotePlainHttp
        ? '高风险确认：连接未加密的远程求解器 (HTTP)'
        : '安全确认：连接外部 / 第三方求解器引擎';
      const confirmLabel = info.isRemotePlainHttp ? '知悉明文风险并连接' : '确认风险并连接';
      const modalRes = typeof openSettingsConfirmModal === 'function'
        ? await openSettingsConfirmModal({
            title,
            message: buildRemoteEndpointConfirmMessage(info),
            confirmLabel,
            cancelLabel: '取消并保持原地址',
            checkboxLabel: '保存并记住此外部地址',
            checkboxChecked: false,
          })
        : { accepted: Boolean(window.confirm(buildRemoteEndpointConfirmMessage(info))), checked: false };
      const ok = Boolean(modalRes && typeof modalRes === 'object' ? modalRes.accepted : modalRes);
      if (!ok) {
        syncBridgeUrlInputDisplay();
        return { accepted: false, changed: false, persisted: false, origin: prev, info: classifyEngineEndpoint(prev) };
      }
      rememberRemote = Boolean(modalRes && typeof modalRes === 'object' && modalRes.checked);
      confirmedRemoteOrigins.add(info.origin);
    }
    activeBridgeOrigin = info.origin;
    if (rememberRemote) {
      try {
        window.localStorage.setItem(BRIDGE_URL_STORAGE_KEY, info.origin);
        window.localStorage.setItem(BRIDGE_URL_REMEMBER_REMOTE_KEY, info.origin);
      } catch (_e) {
        // Ignore storage errors
      }
    }
    syncBridgeUrlInputDisplay();
    return { accepted: true, changed: prev !== info.origin, persisted: rememberRemote, origin: info.origin, info };
  }

  function isSingleLineFilesystemPath(str) {
    if (!str || /[\r\n]/.test(str)) return false;
    const t = str.trim();
    return /^(?:[A-Za-z]:[\\/]|\\\\|\/[^\s]+)/.test(t);
  }

  function weaveYamlCommentWatermark(yamlStr) {
    if (typeof EpWatermark === 'undefined' || !EpWatermark || typeof EpWatermark.weaveText !== 'function') {
      return yamlStr;
    }
    const anchor = '# EprjPhys';
    const woven = EpWatermark.weaveText(anchor, { maxAnchors: 1 });
    if (!woven || woven === anchor) return yamlStr;
    const suffix = woven.slice(anchor.length);
    const lines = String(yamlStr || '').split('\n');
    const idx = lines.findIndex((l) => /^\s*#/.test(l));
    if (idx >= 0) {
      lines[idx] = lines[idx] + suffix;
      return lines.join('\n');
    }
    return woven + '\n' + yamlStr;
  }

  async function copyTextToClipboard(text, opts) {
    const rawStr = String(text == null ? '' : text);
    const o = opts || {};
    let outStr = rawStr;
    if (!o.skipWatermark && !isSingleLineFilesystemPath(rawStr) &&
        typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.weaveText === 'function') {
      try {
        outStr = o.format === 'yaml'
          ? weaveYamlCommentWatermark(rawStr)
          : EpWatermark.weaveText(rawStr, { maxAnchors: 4 });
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

  const MAX_ERROR_SCAN_CHARS = 4096;
  const MAX_ERROR_TITLE_CHARS = 80;
  const MAX_ERROR_MESSAGE_CHARS = 240;
  const MAX_ERROR_HINT_CHARS = 200;
  const MAX_ERROR_DETAIL_CHARS = 800;

  const TECH_ERROR_NAME_RE = /^(?:Type|Reference|Syntax|Range|URI|Eval|Internal|Aggregate|Attribute|Key|Value|Runtime|Index|Assertion|ZeroDivision|Memory|Overflow|Recursion|OS|Import|ModuleNotFound|NotImplemented|InvalidState|InvalidArgument|NotSupported|Security|Network|Abort|DataClone|QuotaExceeded|HierarchyRequest)Error$|^DOMException$|^EnvelopeError$|^SolverWorkerError$|^CoordinatorError$|^LeaseRoutingError$/i;
  const TECH_ERROR_TEXT_RE = /\b(?:Type|Reference|Syntax|Range|URI|Eval|Internal|Aggregate|Attribute|Key|Value|Runtime|Index|Assertion|ZeroDivision|Memory|Overflow|Recursion|OS|Import|ModuleNotFound|InvalidState|InvalidArgument|NotSupported)Error\b|\bDOMException\b|cannot read propert|cannot set propert|undefined is not|null is not|is not a function|is not defined|is not iterable|is not a constructor|unexpected token|unexpected end of|maximum call stack|out of memory|traceback \(most recent call last\)|^\s*at\s+[A-Za-z0-9_$.<>]+\s*\(/im;
  const LONG_CLASS_CHAIN_RE = /[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*){4,}/;
  const LONG_IDENT_TOKEN_RE = /[A-Za-z0-9_$]{64,}/;

  function truncateErrorText(raw, maxLen) {
    const limit = Number.isFinite(Number(maxLen)) && Number(maxLen) > 0 ? Math.floor(Number(maxLen)) : MAX_ERROR_DETAIL_CHARS;
    let str = '';
    try {
      if (raw == null) str = '';
      else if (typeof raw === 'string') str = raw;
      else if (typeof raw === 'object') {
        if (typeof raw.message === 'string' && raw.message) str = raw.message;
        else {
          const s = String(raw);
          str = s === '[object Object]' ? safeJsonSnippet(raw, limit) : s;
        }
      } else {
        str = String(raw);
      }
    } catch (_e) {
      str = '未知异常对象';
    }
    const origLen = str.length;
    // Slice before any regex so gigantic class-name dumps or parser explosions never stall the UI.
    const head = origLen > MAX_ERROR_SCAN_CHARS ? str.slice(0, MAX_ERROR_SCAN_CHARS) : str;
    const cleaned = head
      .replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g, '')
      .replace(/[ \t]{4,}/g, '  ')
      .replace(/\n{4,}/g, '\n\n')
      .trim();
    if (cleaned.length > limit || origLen > MAX_ERROR_SCAN_CHARS) {
      return cleaned.slice(0, limit).trimEnd() + '…（已截断，原长 ' + origLen + ' 字符）';
    }
    return cleaned;
  }

  function safeJsonSnippet(value, maxLen) {
    const limit = Number.isFinite(Number(maxLen)) && Number(maxLen) > 0 ? Math.floor(Number(maxLen)) : MAX_ERROR_DETAIL_CHARS;
    try {
      const s = JSON.stringify(value);
      return truncateErrorText(s || '', limit);
    } catch (_e) {
      return '[无法序列化的对象]';
    }
  }

  function extractRawErrorInfo(err) {
    let name = '';
    let errType = '';
    let rawMsg = '';
    try {
      if (err && typeof err === 'object') {
        if (typeof err.name === 'string' && err.name && err.name !== 'Error') name = err.name.slice(0, 80);
        if (typeof err.error_type === 'string' && err.error_type) errType = err.error_type.slice(0, 80);
        if (typeof err.message === 'string' && err.message) rawMsg = err.message;
        else rawMsg = err.user_message || err.error_code || '';
        rawMsg = String(rawMsg);
      } else if (err != null) {
        rawMsg = String(err);
      }
    } catch (_e) {
      rawMsg = '未知错误';
    }
    const missingMessage = !rawMsg;
    if (missingMessage) rawMsg = '未知错误';
    const origLen = rawMsg.length;
    const scanText = origLen > MAX_ERROR_SCAN_CHARS ? rawMsg.slice(0, MAX_ERROR_SCAN_CHARS) : rawMsg;
    const prefix = name && scanText.indexOf(name) !== 0 ? (name + ': ') : '';
    const fullDetail = truncateErrorText(prefix + rawMsg, MAX_ERROR_DETAIL_CHARS);
    return {
      name,
      errType,
      missingMessage,
      raw: rawMsg,
      origLen,
      scanText,
      fullDetail,
    };
  }

  function isTechnicalClassError(scanText, errName, errType, origLen) {
    if (errName && TECH_ERROR_NAME_RE.test(errName)) return true;
    if (errType && TECH_ERROR_NAME_RE.test(errType)) return true;
    if (!scanText) return false;
    if (TECH_ERROR_TEXT_RE.test(scanText)) return true;
    if (LONG_CLASS_CHAIN_RE.test(scanText)) return true;
    if (LONG_IDENT_TOKEN_RE.test(scanText)) return true;
    const hasChinese = /[\u4e00-\u9fff]/.test(scanText);
    if (!hasChinese && scanText.trim().length > 0) return true;
    if (origLen && origLen > 320 && !hasChinese) return true;
    return false;
  }

  function showBanner(msg, level, opts) {
    const el = $('banner');
    const body = $('bannerBody');
    const actions = $('bannerActions');
    const o = opts || {};
    el.className = 'banner show ' + (level || 'info');

    const safeTitle = o.title ? truncateErrorText(o.title, MAX_ERROR_TITLE_CHARS) : '';
    const safeMsg = truncateErrorText(msg || '', MAX_ERROR_MESSAGE_CHARS);
    const safeHints = Array.isArray(o.hints)
      ? o.hints.slice(0, 6).map((h) => truncateErrorText(h, MAX_ERROR_HINT_CHARS)).filter(Boolean)
      : [];
    const safeDetail = o.detail ? truncateErrorText(o.detail, MAX_ERROR_DETAIL_CHARS) : '';

    let html = '<div class="banner-line">';
    if (safeTitle) {
      html += '<span class="banner-title">' + escapeHtml(safeTitle) + '：</span>';
    }
    html += '<span id="bannerText">' + escapeHtml(safeMsg) + '</span></div>';

    if (safeHints.length > 0) {
      html += '<ul class="banner-hints">' + safeHints.map((h) => '<li>' + escapeHtml(h) + '</li>').join('') + '</ul>';
    }
    if (safeDetail) {
      html += '<details class="banner-tech banner-details"><summary>查看技术详情</summary><pre>' + escapeHtml(safeDetail) + '</pre></details>';
    }
    const fill = (bodyEl, actionsEl, withIds) => {
      bodyEl.innerHTML = withIds ? html : html.replace(' id="bannerText"', '');
      actionsEl.innerHTML = '';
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
        actionsEl.appendChild(btnCopy);
      }
      if (o.actionLabel && typeof o.onAction === 'function') {
        const btnAct = document.createElement('button');
        btnAct.type = 'button';
        btnAct.className = 'btn btn-xs btn-primary';
        btnAct.textContent = o.actionLabel;
        btnAct.addEventListener('click', o.onAction);
        actionsEl.appendChild(btnAct);
      }
      const btnClose = document.createElement('button');
      btnClose.type = 'button';
      if (withIds) btnClose.id = 'btnCloseBanner';
      btnClose.className = 'btn btn-xs btn-ghost';
      btnClose.textContent = '关闭';
      btnClose.addEventListener('click', hideBanner);
      actionsEl.appendChild(btnClose);
    };
    fill(body, actions, true);

    // A showModal() dialog sits in the top layer above #banner; mirror the message inside it.
    // Skip #engineDrawer (side drawer with its own status section) to avoid duplicate banners.
    const modal = openModalDialog();
    if (modal && modal.id !== 'engineDrawer') {
      const mirror = ensureDialogBanner(modal);
      mirror.className = 'banner eds-dialog-banner show ' + (level || 'info');
      fill(mirror.querySelector('.banner-body'), mirror.querySelector('.banner-actions'), false);
    }

    scheduleHeatmapRender();
  }

  function openModalDialog() {
    const list = document.querySelectorAll('dialog[open]');
    for (let i = list.length - 1; i >= 0; i -= 1) {
      try { if (list[i].matches(':modal')) return list[i]; } catch (_) { return null; }
    }
    return null;
  }

  function ensureDialogBanner(dlg) {
    let el = dlg.querySelector(':scope > .eds-dialog-banner');
    if (!el) {
      el = document.createElement('div');
      el.setAttribute('role', 'status');
      el.innerHTML = '<div class="banner-body"></div><div class="banner-actions"></div>';
      dlg.insertBefore(el, dlg.firstChild);
    }
    return el;
  }

  // The native close event can arrive a frame later, even after a reopen.
  // Remove the mirror as the dialog closes, with a fallback for older hosts.
  function clearDialogBanner(ev) {
    const dlg = ev.target;
    if (dlg?.tagName !== 'DIALOG') return;
    if (ev.type === 'beforetoggle' ? ev.newState !== 'closed' : dlg.open) return;
    dlg.querySelectorAll(':scope > .eds-dialog-banner').forEach((el) => el.remove());
  }
  document.addEventListener('beforetoggle', clearDialogBanner, true);
  document.addEventListener('close', clearDialogBanner, true);

  function hideBanner() {
    $('banner').className = 'banner';
    document.querySelectorAll('.eds-dialog-banner').forEach((el) => el.remove());
    scheduleHeatmapRender();
  }

  function normalizeError(err, context) {
    const rawInfo = extractRawErrorInfo(err);
    if (rawInfo.missingMessage && !err?.name && !err?.code && !err?.user_title && !err?.hints) {
      return {
        title: truncateErrorText(context || '操作未能完成', MAX_ERROR_TITLE_CHARS),
        message: '未收到有效的错误信息，请重试。',
        hints: [], detail: '', code: 'UNKNOWN_ERROR', level: 'warn',
      };
    }
    const low = rawInfo.scanText.toLowerCase();

    if (err && err.error_code === 'ORIGIN_FORBIDDEN') {
      return {
        title: '当前页面未获引擎连接权限',
        message: '请从嘉立创 EDA 的扩展菜单打开 EprjPhys 面板。',
        hints: [],
        detail: truncateErrorText(err.technical_detail || rawInfo.fullDetail, MAX_ERROR_DETAIL_CHARS),
        code: err.error_code,
        level: 'warn',
      };
    }
    if (err && (err.error_code === 'NO_OPEN_PROJECT' || err.code === 'NO_OPEN_PROJECT')) {
      return {
        title: err.user_title || '尚未打开工程',
        message: err.user_message || '请先在嘉立创 EDA 中打开一个工程及 PCB 页面，然后再点击「同步并检查」。',
        hints: Array.isArray(err.hints) && err.hints.length > 0 ? err.hints : [
          '在嘉立创 EDA 中打开目标工程并切换到 PCB 页面后，切回本面板会自动同步。',
          '也可点击「打开文件…」直接导入本地 .epro2 / .epcb2 工程文件。',
        ],
        detail: err.technical_detail ? truncateErrorText(err.technical_detail, MAX_ERROR_DETAIL_CHARS) : '',
        code: 'NO_OPEN_PROJECT',
        level: err.level || 'warn',
      };
    }
    if (err && err.httpStatus === 409) {
      const msg409 = (err.user_message && String(err.user_message).trim()) ||
        (err.technical_detail && String(err.technical_detail).trim()) ||
        (err.message && String(err.message).trim()) ||
        '操作因签核校验、保护标签或版本冲突被拦截 (HTTP 409)。';
      return {
        title: truncateErrorText(err.user_title || context || '操作已被签核校验拦截', MAX_ERROR_TITLE_CHARS),
        message: truncateErrorText(msg409, MAX_ERROR_MESSAGE_CHARS),
        hints: Array.isArray(err.hints) ? err.hints.slice(0, 6).map((h) => truncateErrorText(h, MAX_ERROR_HINT_CHARS)) : [],
        detail: err.technical_detail ? truncateErrorText(err.technical_detail, MAX_ERROR_DETAIL_CHARS) : '',
        code: err.error_code || err.code || 'CONFLICT_409',
        level: err.level || 'warn',
      };
    }
    if (err && (err.user_title || err.user_message || Array.isArray(err.hints))) {
      const candidateMsg = err.user_message || err.message || '请稍后重试。';
      const candidateScan = String(candidateMsg).slice(0, MAX_ERROR_SCAN_CHARS);
      const isHttp4xx = typeof err.httpStatus === 'number' && err.httpStatus >= 400 && err.httpStatus < 500;
      const isTechMsg = !isHttp4xx && isTechnicalClassError(candidateScan, rawInfo.name, rawInfo.errType, String(candidateMsg).length);
      const detailTxt = err.technical_detail ? String(err.technical_detail).trim() : '';
      let finalMsg = isTechMsg
        ? '当前操作未能完成，请确认已在嘉立创 EDA 中打开工程与 PCB 页面后重试。'
        : truncateErrorText(candidateMsg, MAX_ERROR_MESSAGE_CHARS);
      if (err.httpStatus === 400 && detailTxt && !finalMsg.includes(detailTxt)) {
        finalMsg = truncateErrorText(finalMsg + '（' + detailTxt + '）', MAX_ERROR_MESSAGE_CHARS);
      }
      const rawDet = detailTxt || (isTechMsg ? rawInfo.fullDetail : (err.message && err.message !== err.user_message ? err.message : ''));
      return {
        title: truncateErrorText(err.user_title || context || '操作未能完成', MAX_ERROR_TITLE_CHARS),
        message: finalMsg,
        hints: Array.isArray(err.hints) ? err.hints.slice(0, 6).map((h) => truncateErrorText(h, MAX_ERROR_HINT_CHARS)) : [],
        detail: rawDet ? truncateErrorText(rawDet, MAX_ERROR_DETAIL_CHARS) : '',
        code: err.error_code || err.code || '',
        level: err.level || 'err',
        copyCommand: err.copyCommand || null,
      };
    }
    if (
      low.includes('no active project') ||
      low.includes('no open project') ||
      low.includes('no active pcb') ||
      low.includes('no open pcb') ||
      low.includes('no active document') ||
      low.includes('未打开工程') ||
      low.includes('未打开 pcb') ||
      low.includes('未打开pcb')
    ) {
      return {
        title: '请先打开工程与 PCB',
        message: '当前尚未检测到已打开的嘉立创 EDA 工程或 PCB 页面，请先打开工程后再试。',
        hints: [
          '在嘉立创 EDA 中打开目标工程并切换到 PCB 编辑页面后，切回本面板即可自动同步。',
          '也可点击「打开文件…」直接导入本地 .epro2 / .epcb2 工程文件。',
        ],
        detail: rawInfo.fullDetail,
        code: 'NO_OPEN_PROJECT',
        level: 'warn',
      };
    }
    if (err && err.name === 'AbortError' || low.includes('timeout') || low.includes('超时')) {
      return {
        title: '求解器引擎响应超时',
        message: '计算耗时超出预期，已自动取消本次等待。',
        hints: [
          '可在「高级选项」中将检查精度切换为「标准 (0.5 mm)」或「快速 (1.0 mm)」，或先取消「同时评估温升」。',
          '确认求解器引擎仍在运行且网络连通。',
        ],
        detail: rawInfo.fullDetail,
        code: 'TIMEOUT',
        level: 'warn',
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
            '步骤 2：若服务已启动或配置了远程求解器引擎端口仍无法连接，请在 EDA「设置 → 扩展管理器 → EprjPhys」中开启「外部交互权限」。',
          ]
        : [
            SERVE_START_CMD,
            '等待面板自动连接，或在设置中检查求解器引擎端口。',
          ];
      return {
        title: '求解器引擎未连接',
        message: hasEda()
          ? '需启动求解器引擎（或在设置中配置远程端口），并确认 EDA 已授予插件「外部交互权限」。'
          : '需启动求解器引擎或在设置中配置正确的求解器引擎端口。',
        hints,
        detail: rawInfo.fullDetail,
        code: 'CONNECTION_FAILED',
        copyCommand: SERVE_START_CMD,
        level: 'warn',
      };
    }
    if (low.includes('permission') || low.includes('权限')) {
      return {
        title: '缺少 EDA 外部交互权限',
        message: '插件需要外部交互权限才能读取当前 PCB 并连接求解器引擎。',
        hints: [
          '请在 EDA「设置 → 扩展管理器 → EprjPhys」中开启「外部交互权限」。',
          '也可点击「打开本地文件...」手动选择导出的 .epro2/.epcb2 文件。',
        ],
        detail: rawInfo.fullDetail,
        code: 'PERMISSION_DENIED',
        level: 'warn',
      };
    }
    if (
      low.includes('缺少 eda.') ||
      low.includes('getdocumentfile') ||
      low.includes('getcurrentpcbinfo') ||
      low.includes('getcurrentprojectinfo') ||
      low.includes('pcb_drc') ||
      low.includes('dmt_editorcontrol') ||
      low.includes('pcb_selectcontrol')
    ) {
      return {
        title: '当前页面暂不支持此操作',
        message: '未检测到对应的嘉立创 EDA 文档接口，请先在嘉立创 EDA 中打开一个工程及 PCB 页面后再试。',
        hints: [
          '确认当前已在嘉立创 EDA 专业版中打开工程并切换到 PCB 编辑页面。',
          '也可点击「打开文件…」直接导入本地 .epro2 / .epcb2 工程文件。',
        ],
        detail: rawInfo.fullDetail,
        code: 'EDA_API_UNAVAILABLE',
        level: 'warn',
      };
    }
    if (
      rawInfo.name === 'SyntaxError' ||
      (err && err.code === 'BRIDGE_RESPONSE_ENVELOPE_INVALID') ||
      low.includes('bridge_response_envelope_invalid') ||
      low.includes('unexpected token') ||
      low.includes('非 json 内容') ||
      low.includes('json')
    ) {
      return {
        title: '数据解析异常',
        message: '求解器引擎或宿主返回的数据格式异常，暂时无法解析。',
        hints: [
          '请重试当前操作，或点击底部引擎状态检查求解器引擎服务是否正常。',
          '若持续出现，可展开下方「查看技术详情」协助排查。',
        ],
        detail: rawInfo.fullDetail,
        code: 'INVALID_RESPONSE_FORMAT',
        level: 'warn',
      };
    }
    if (isTechnicalClassError(rawInfo.scanText, rawInfo.name, rawInfo.errType, rawInfo.origLen)) {
      const isHttp4xx = err && typeof err.httpStatus === 'number' && err.httpStatus >= 400 && err.httpStatus < 500;
      if (isHttp4xx) {
        const realMsg = (err.technical_detail && String(err.technical_detail).trim()) || rawInfo.raw || ('请求被拒绝 (HTTP ' + err.httpStatus + ')');
        return {
          title: truncateErrorText(context || '请求未能完成', MAX_ERROR_TITLE_CHARS),
          message: truncateErrorText(realMsg, MAX_ERROR_MESSAGE_CHARS),
          hints: [],
          detail: rawInfo.fullDetail,
          code: err.error_code || ('HTTP_' + err.httpStatus),
          level: err.httpStatus === 409 ? 'warn' : 'err',
        };
      }
      return {
        title: truncateErrorText(context || '操作未能完成', MAX_ERROR_TITLE_CHARS),
        message: '当前操作遇到未预期的内部异常，请确认已在嘉立创 EDA 中打开工程与 PCB 页面后重试。',
        hints: [
          '若尚未打开工程，请先在嘉立创 EDA 中打开目标工程并切换到 PCB 页面。',
          '如问题持续出现，可展开下方「查看技术详情」复制简要信息以便排查。',
        ],
        detail: rawInfo.fullDetail,
        code: 'INTERNAL_CLIENT_ERROR',
        level: 'err',
      };
    }
    const shortMsg = truncateErrorText(rawInfo.raw, MAX_ERROR_MESSAGE_CHARS);
    return {
      title: truncateErrorText(context || '操作失败', MAX_ERROR_TITLE_CHARS),
      message: shortMsg,
      hints: [],
      detail: rawInfo.origLen > MAX_ERROR_MESSAGE_CHARS ? rawInfo.fullDetail : '',
      code: '',
      level: (err && err.level) || 'err',
    };
  }

  function showErrorBanner(err, context, extraOpts) {
    const info = normalizeError(err, context);
    if (info.code === 'CONNECTION_FAILED') setConnStatus(false, '求解器引擎未连接');
    const eo = extraOpts || {};
    const level = eo.level || info.level || 'err';
    const baseOpts = {
      title: info.title,
      hints: info.hints,
      detail: info.detail,
      copyCommand: info.copyCommand,
    };
    if (
      info.code === 'CONNECTION_FAILED' &&
      !eo.actionLabel &&
      typeof EngineController !== 'undefined' &&
      EngineController &&
      typeof EngineController.open === 'function'
    ) {
      baseOpts.actionLabel = '引擎管理';
      baseOpts.onAction = () => EngineController.open();
    }
    showBanner(info.message, level, Object.assign(baseOpts, eo));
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
      projectUuid: null,
      projectName: '',
      documentUuid: null,
      boardName: '',
      hasOpenProject: false,
      hasOpenPcb: false,
      probedProject: false,
      probedPcb: false,
    };
    if (!ctx.hasEda) return ctx;
    try {
      if (eda.dmt_Project && typeof eda.dmt_Project.getCurrentProjectInfo === 'function') {
        ctx.probedProject = true;
        const proj = await eda.dmt_Project.getCurrentProjectInfo();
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
    } catch (_eProj) {
      // Host API optional or throws when no project is open
    }
    try {
      if (eda.dmt_Pcb && typeof eda.dmt_Pcb.getCurrentPcbInfo === 'function') {
        ctx.probedPcb = true;
        const pcb = await eda.dmt_Pcb.getCurrentPcbInfo();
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
    } catch (_ePcb) {
      // Host API optional or throws when no PCB is open
    }
    if (!ctx.documentUuid || !ctx.projectUuid) {
      try {
        if (eda.dmt_SelectControl && typeof eda.dmt_SelectControl.getCurrentDocumentInfo === 'function') {
          ctx.probedPcb = true;
          const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
          if (doc && typeof doc === 'object' && (!ctx.documentUuid || ctx.documentUuid === doc.uuid)) {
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
      throw new Error('求解器引擎返回空响应');
    }
    if (typeof resp === 'string') {
      try {
        return JSON.parse(resp);
      } catch (_e) {
        throw new Error('求解器引擎返回非 JSON 内容: ' + resp.slice(0, 140));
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
        throw new Error('求解器引擎返回非 JSON 内容 (HTTP ' + (resp.status || 'ERR') + '): ' + text.slice(0, 140));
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
    throw new Error('无法解析求解器引擎响应');
  }

  // All workspace reads and solves use the same feedback and timeout policy.
  // Control traffic (polls, cancellation, health) keeps its short deadlines.
  const workspaceTasks = {
    inspect: '解析 PCB', 'board/scene': '读取 PCB 图层', 'session/restore': '恢复工程',
    'pinout/extract': '读取引脚表', 'topology/extract': '解析拓扑',
    analyze: '物理分析', 'scan-rails': '扫描全板电源', impedance: '扫描阻抗',
    'return-violations': '读取跨分割问题', 'gnd-return/identify': '识别地回流端口',
    'gnd-return/scan': '扫描地回流', 'study/return/preview': '地回流试算',
    'study/dc-via/preview': '过孔试算', 'what-if': '改板试算', recheck: '复检',
    'stitch/coverage': '检查缝合覆盖', 'stitch/plan': '规划缝合孔',
    'stitch/evaluate': '评估缝合方案', 'stitch/map': '读取覆盖图',
    'board/readiness': '检查准备度', 'signal/channel': 'TDR 与统计眼图',
    'signal/waveform': 'TDR 与统计眼图',
    'signal/fabband': '公差带与截面场', 'signal/xtalk': '邻线串扰',
    'signal/netlist': '提取信道网表', 'power/pdntarget': '去耦与目标阻抗',
    integrity: '完整性分析', 'ci/run': '签核', 'gate/collision': '碰撞检查',
    'gate/padcheck': '焊盘检查', 'gate/dfm': '可制造性检查',
    'gate/assertions': '断言检查', 'gate/electrical': '电气检查',
    'report/comparison': '生成对比报告',
    'vcs/status': '读取工程状态', 'vcs/log': '读取版本记录', 'vcs/ledger': '读取实验记录',
    'vcs/diff': '比较工程版本', 'vcs/visual-diff': '生成可视化对比',
    'vcs/branches': '工程分支', 'vcs/tags': '版本标签', 'vcs/locks': '工程锁',
    'ci/manifest/read': '读取签核配置',
  };
  async function bridgeRequest(path, method, bodyObj, options) {
    const task = workspaceTasks[path.split('?')[0].slice('/api/v1/'.length)];
    if (!task) return sendBridgeRequest(path, method, bodyObj, options);
    const guard = typeof PerformanceGuard !== 'undefined' ? PerformanceGuard : null;
    const performanceMode = bodyObj?.performance_mode ?? (state.perfModeEnabled ||
      (guard?.prefersPerformance && guard.prefersPerformance(guard.assessLargeProject())));
    const end = typeof EngineController !== 'undefined' && EngineController.trackRequest?.(task, performanceMode);
    try {
      if (performanceMode && guard) {
        if (bodyObj && method === 'POST') bodyObj = guard.applyPayload({ ...bodyObj }, {
          performanceMode, budgetRatio: bodyObj.resource_budget_ratio,
        });
        if (options && !('headers' in options || 'timeoutMs' in options || 'signal' in options)) {
          options = { headers: options };
        }
        options = guard.mergeRequestOptions(options, { performanceMode });
      }
      return await sendBridgeRequest(path, method, bodyObj, options);
    } finally {
      if (end) end();
    }
  }

  async function sendBridgeRequest(path, method, bodyObj, options) {
    const opts = options || {};
    const baseUrl = getValidatedBridgeBase();
    const url = baseUrl + path;
    const control = /^\/(health|status|api\/v1\/(jobs|lifecycle)\/)/.test(path);
    if (!control && !state.connected && /^\/api\/v1\/(vcs|ci|patch|analyze|inspect|what-if)/.test(path)) {
      const err = new Error('求解器引擎未连接，请先启动服务或检查求解器引擎端口。');
      err.code = 'CONNECTION_FAILED';
      err.user_title = '求解器引擎未连接';
      err.user_message = '求解器引擎未连接，请先启动服务或在设置中检查求解器引擎端口。';
      err.level = 'warn';
      if (typeof SERVE_START_CMD === 'string' && SERVE_START_CMD) {
        err.copyCommand = SERVE_START_CMD;
      }
      throw err;
    }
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
    // This header belongs to the transport, including legacy options passed as a header map.
    // Loopback uses the engine's OS-user vault; remote engines get only their own derived key.
    for (const name of Object.keys(headers)) {
      if (name.toLowerCase() === 'x-eprjphys-vault-key') delete headers[name];
    }
    if (!isLoopbackEndpointUrl(baseUrl)) {
      headers["X-EprjPhys-Vault-Key"] = await VaultSecurity.getVaultKeyForOrigin(baseUrl);
    }
    if (docUuid) {
      headers['X-EprjPhys-Document-Uuid'] = docUuid;
    }
    const defaultTimeoutMs = Math.max(
      15000,
      Math.min(600000, (Number(state && state.bridgeTimeoutSec) || 120) * 1000)
    );
    const timeoutMs = opts.timeoutMs || (path === '/health' ? 10000 : defaultTimeoutMs);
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
        resp = await window.fetch(url, { method, headers, cache: 'no-store', redirect: 'error', body: payload, signal: controller.signal });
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
        err.technical_detail = data.technical_detail
          ? truncateErrorText(data.technical_detail, MAX_ERROR_DETAIL_CHARS)
          : (errObj && errObj.details ? safeJsonSnippet(errObj.details, MAX_ERROR_DETAIL_CHARS) : '');
        err.error_details = (errObj && errObj.details) || data.details || null;
        err.recoverable = Boolean(data.recoverable);
      }
      err.httpStatus = resp && resp.status;
      throw err;
    }
    return data;
  }

  function updateServerCacheInfo(data) {
    const infoEl = $('serverCacheInfo');
    if (!infoEl || !data || typeof data !== 'object') return;
    if (data.cached_boards == null && data.cached_analyses == null) return;
    const b = data.cached_boards != null ? data.cached_boards : 0;
    const a = data.cached_analyses != null ? data.cached_analyses : 0;
    infoEl.textContent = '缓存: ' + b + ' 工程 / ' + a + ' 结果';
  }

  function setConnStatus(ok, text, healthData, latencyMs) {
    const wasConnected = Boolean(state.connected);
    state.connected = Boolean(ok);
    const pill = $('connPill');
    pill.className = 'pill ' + (ok ? 'ok' : 'err');
    pill.textContent = text;
    const infoEl = $('serverCacheInfo');
    if (infoEl) {
      if (ok && healthData) {
        updateServerCacheInfo(healthData);
      } else if (!ok) {
        infoEl.textContent = '';
      }
    }
    if (state.connected && (!wasConnected || (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.hasSpec === 'function' && !EpWatermark.hasSpec()))) {
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.syncWithBridge === 'function') {
        EpTelemetry.syncWithBridge();
      }
    }
    if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
      if (state.connected && !wasConnected) {
        const props = { has_eda: typeof hasEda === 'function' ? Boolean(hasEda()) : false };
        if (healthData && typeof healthData.version === 'string') props.engine_version = healthData.version.slice(0, 32);
        if (healthData && typeof healthData.build_channel === 'string') props.build_channel = healthData.build_channel.slice(0, 24);
        if (typeof EpTelemetry.detectHostEdaVersion === 'function') {
          const hostVer = EpTelemetry.detectHostEdaVersion();
          if (hostVer) props.host_eda_version = hostVer;
        }
        if (Number.isFinite(Number(latencyMs)) && Number(latencyMs) >= 0 && typeof EpTelemetry.bucketLatencyMs === 'function') {
          props.handshake_latency_bucket = EpTelemetry.bucketLatencyMs(Number(latencyMs));
        }
        EpTelemetry.track('bridge.connected', props, { status: 'ok', duration_ms: Number.isFinite(Number(latencyMs)) ? Number(latencyMs) : undefined });
      } else if (!state.connected && wasConnected) {
        EpTelemetry.track('bridge.disconnected', {}, { status: 'error' });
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
    btn.textContent = '高级' + suffix;
    btn.setAttribute('aria-expanded', String(state.advOpen));
  }

  function updateIntentToggleLabel() {
    const btn = $('btnIntentToggle');
    if (btn) {
      const dirtyMark = state.intentDirty ? '*' : '';
      btn.textContent = '供电与负载' + dirtyMark;
      btn.setAttribute('aria-expanded', String(state.intentOpen));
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
      el.title = '复用求解器引擎' + srcLabel + '缓存结果' + ageStr + '。点击「强制重算」可重新计算。';
      return;
    }
    const ms = meta && Number.isFinite(Number(meta.elapsed_ms)) ? Math.round(Number(meta.elapsed_ms)) + ' ms' : '';
    el.className = 'cache-pill show fresh';
    el.textContent = ms ? '新计算 ' + ms : '新计算';
    el.title = '本次为实时重新计算的结果（已自动写入缓存）。';
  }

  function updateDirtyUi() {
    if (state.boardDirty && !state.txRunning && typeof invalidateStitchPreview === 'function') {
      invalidateStitchPreview('PCB 已变化，请同步后重新规划。');
    }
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

