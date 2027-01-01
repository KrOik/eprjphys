  // Endpoint state: loopback URLs persist in localStorage; remote third-party endpoints require
  // explicit secondary confirmation and remain session-only unless the user checks "保存并记住".
  // OTA updates remain strictly loopback-only via validateLoopbackOtaOrigin().
  const BridgeClient = (() => {
    let activeDeps = null;

    function createFallbackStore(st) {
      const target = st && typeof st === 'object' ? st : {};
      const applyRoot = (patch) => {
        if (patch && typeof patch === 'object') Object.assign(target, patch);
        return target;
      };
      const applyVcs = (patch) => {
        if (patch && typeof patch === 'object') {
          if (!target.vcs || typeof target.vcs !== 'object') target.vcs = {};
          Object.assign(target.vcs, patch);
        }
        return target.vcs;
      };
      return {
        patchBoard: applyRoot,
        patchAnalysis: applyRoot,
        patchCanvas: applyRoot,
        patchEngine: applyRoot,
        patchVcs: applyVcs,
        patchSignoff: applyVcs,
        refresh() {},
      };
    }

    function buildDefaultDeps(overrides) {
      const o = overrides && typeof overrides === 'object' ? overrides : null;
      const st = o && o.state !== undefined ? o.state : (typeof state !== 'undefined' ? state : { vcs: {} });
      const store = (o && o.AppStore)
        || (typeof AppStore !== 'undefined' && AppStore && typeof AppStore.patchEngine === 'function' && (!o || o.state === undefined)
          ? AppStore
          : createFallbackStore(st));
      const base = {
        state: st,
        AppStore: store,
        Bus: typeof Bus !== 'undefined' ? Bus : null,
        EpTelemetry: typeof EpTelemetry !== 'undefined' ? EpTelemetry : null,
        EpWatermark: typeof EpWatermark !== 'undefined' ? EpWatermark : null,
        VaultSecurity: typeof VaultSecurity !== 'undefined' ? VaultSecurity : null,
        WorkbenchBridge: typeof WorkbenchBridge !== 'undefined' ? WorkbenchBridge : null,
        $: typeof $ === 'function' ? $ : (id) => (typeof document !== 'undefined' ? document.getElementById(id) : null),
        hasEda: typeof hasEda === 'function' ? hasEda : () => false,
        emptyEngineSession: typeof emptyEngineSession === 'function' ? emptyEngineSession : () => ({}),
        resetTaskOta: typeof resetTaskOta === 'function' ? resetTaskOta : null,
        resetBoardAnalysisState: typeof resetBoardAnalysisState === 'function' ? resetBoardAnalysisState : null,
        invalidateSignoff: typeof invalidateSignoff === 'function' ? invalidateSignoff : null,
        clearAutoWorkspaceBinding: typeof clearAutoWorkspaceBinding === 'function' ? clearAutoWorkspaceBinding : null,
        formatRunningEngineVersion: typeof formatRunningEngineVersion === 'function' ? formatRunningEngineVersion : null,
        renderBuildTrustUi: typeof renderBuildTrustUi === 'function' ? renderBuildTrustUi : null,
        engineVersionMismatch: typeof engineVersionMismatch === 'function' ? engineVersionMismatch : null,
        renderRightPane: typeof renderRightPane === 'function' ? renderRightPane : null,
        refreshPhysicsCanvasGuide: typeof refreshPhysicsCanvasGuide === 'function' ? refreshPhysicsCanvasGuide : null,
      };
      return o ? Object.assign(base, o) : base;
    }

    function resolveDeps(deps) {
      if (deps && typeof deps === 'object') {
        activeDeps = buildDefaultDeps(deps);
        return activeDeps;
      }
      if (activeDeps) return activeDeps;
      return buildDefaultDeps();
    }

    function resetDeps() {
      activeDeps = null;
    }

  let activeBridgeOrigin = DEFAULT_BRIDGE_URL;
  const confirmedRemoteOrigins = new Set();
  const warnedRemoteAutoUploadOrigins = new Set();

  const pendingBridgeCancels = new Set();
  const pendingBridgeWork = new Set();
  let boardReplayInFlight = null;
  const LOOPBACK_FETCH_FALLBACK_TTL_MS = 60000;
  const loopbackFetchFallbackUntil = new Map();
  const BRIDGE_TOKEN_HEADER_NAME =
    (typeof BridgeProtocol !== 'undefined' && BridgeProtocol?.BRIDGE_TOKEN_HEADER) ||
    'X-EprjPhys-Bridge-Token';
  const BRIDGE_TOKEN_BUS_TOPIC =
    (typeof BridgeProtocol !== 'undefined' && BridgeProtocol?.BRIDGE_TOKEN_TOPIC) ||
    'eprjphys.bridge.token';
  // Per-daemon bridge session tokens are strictly in-memory (never persisted to storage).
  const bridgeSessionTokens = new Map();
  const bridgeTokenRequests = new Map();
  const bridgeTokenWaiters = new Map();
  let bridgeTokenBusBound = false;

  function isNullBrowserOrigin() {
    if (typeof window === 'undefined' || !window.location) return false;
    const rawOrigin = window.location.origin;
    return !rawOrigin || rawOrigin === 'null';
  }

  function setBridgeSessionToken(origin, sessionToken) {
    const valid = parseEngineEndpointUrl(origin);
    if (!valid || !isLoopbackEndpointUrl(valid)) return;
    const cleaned = typeof sessionToken === 'string' ? sessionToken.trim() : '';
    if (!cleaned) {
      bridgeSessionTokens.delete(valid);
      return;
    }
    bridgeSessionTokens.set(valid, cleaned);
    const waiters = bridgeTokenWaiters.get(valid);
    if (waiters && waiters.size > 0) {
      bridgeTokenWaiters.delete(valid);
      for (const resolve of waiters) {
        try { resolve(cleaned); } catch (_) {}
      }
    }
  }

  function getBridgeSessionToken(origin) {
    const valid = parseEngineEndpointUrl(origin || activeBridgeOrigin);
    if (!valid || !isLoopbackEndpointUrl(valid)) return null;
    return bridgeSessionTokens.get(valid) || null;
  }

  function clearBridgeSessionToken(origin) {
    const valid = parseEngineEndpointUrl(origin || activeBridgeOrigin);
    if (!valid) return;
    bridgeSessionTokens.delete(valid);
  }

  function ensureBridgeTokenBusSubscription() {
    if (bridgeTokenBusBound) return;
    if (!hasEda() || !eda.sys_MessageBus || typeof eda.sys_MessageBus.subscribe !== 'function') return;
    bridgeTokenBusBound = true;
    try {
      eda.sys_MessageBus.subscribe(BRIDGE_TOKEN_BUS_TOPIC, (raw) => {
        let msg = null;
        if (typeof raw === 'string') {
          try { msg = JSON.parse(raw); } catch (_) { return; }
        } else if (raw && typeof raw === 'object') {
          msg = raw;
        }
        if (!msg || typeof msg !== 'object' || msg.type !== 'bridge_token') return;
        if (typeof msg.origin === 'string' && typeof msg.token === 'string') {
          setBridgeSessionToken(msg.origin, msg.token);
        }
      });
    } catch (_) {
      bridgeTokenBusBound = false;
    }
  }

  async function ensureLoopbackBridgeSessionToken(baseUrl, options = {}) {
    const valid = parseEngineEndpointUrl(baseUrl);
    if (!valid || !isLoopbackEndpointUrl(valid)) return null;
    ensureBridgeTokenBusSubscription();
    const forceRefresh = Boolean(options && options.forceRefresh);
    if (!forceRefresh) {
      const existing = bridgeSessionTokens.get(valid);
      if (existing) return existing;
    } else {
      bridgeSessionTokens.delete(valid);
    }
    const pending = bridgeTokenRequests.get(valid);
    if (pending) return pending;

    const promise = (async () => {
      const hasBus = Boolean(
        hasEda() && eda.sys_MessageBus && typeof eda.sys_MessageBus.publish === 'function'
      );
      if (hasBus) {
        try {
          eda.sys_MessageBus.publish(
            BRIDGE_TOKEN_BUS_TOPIC,
            JSON.stringify({
              type: 'bridge_token_request',
              origin: valid,
              forceRefresh,
            }),
          );
        } catch (_) {}
        const syncHit = bridgeSessionTokens.get(valid);
        if (syncHit) return syncHit;
      }
      const hasClientUrl = Boolean(
        hasEda() && eda.sys_ClientUrl && typeof eda.sys_ClientUrl.request === 'function'
      );
      if (hasClientUrl) {
        try {
          const resp = await eda.sys_ClientUrl.request(valid + '/status', 'GET', undefined, {
            headers: {
              'X-EprjPhys-Client-Id': CLIENT_ID,
              'X-EprjPhys-Build-Stamp': BUILD_STAMP,
            },
          });
          const raw = await parseHttpResponse(resp);
          const unpacked = unpackJsonEnvelope(raw, 'eprjphysResultJson', 'eprjphysHealthJson');
          if (unpacked && typeof unpacked.bridge_session_token === 'string' && unpacked.bridge_session_token.trim()) {
            setBridgeSessionToken(valid, unpacked.bridge_session_token);
            return bridgeSessionTokens.get(valid) || null;
          }
        } catch (_) {
          // Fall through to bus waiter if host answers asynchronously.
        }
      }
      if (hasBus && !bridgeSessionTokens.get(valid)) {
        return await new Promise((resolve) => {
          let waiters = bridgeTokenWaiters.get(valid);
          if (!waiters) {
            waiters = new Set();
            bridgeTokenWaiters.set(valid, waiters);
          }
          const done = (tok) => {
            clearTimeout(timer);
            waiters.delete(done);
            resolve(tok || null);
          };
          const timer = setTimeout(() => done(bridgeSessionTokens.get(valid) || null), 350);
          waiters.add(done);
        });
      }
      return bridgeSessionTokens.get(valid) || null;
    })();

    bridgeTokenRequests.set(valid, promise);
    try {
      return await promise;
    } finally {
      bridgeTokenRequests.delete(valid);
    }
  }

  function hasPendingBridgeWork() {
    return pendingBridgeWork.size > 0;
  }

  function switchBridgeOrigin(origin, deps) {
    const d = resolveDeps(deps);
    if (origin === activeBridgeOrigin) return;
    if (d.state.txRunning || (d.resetTaskOta && !d.resetTaskOta())) {
      throw new Error('正在执行画布任务，请等待任务完成再切换引擎。');
    }
    const prevOrigin = activeBridgeOrigin;
    d.WorkbenchBridge?.beforeSwitch?.(origin);
    loopbackFetchFallbackUntil.delete(prevOrigin);
    loopbackFetchFallbackUntil.delete(origin);
    activeBridgeOrigin = origin;
    d.AppStore.patchEngine(Object.assign({}, d.emptyEngineSession(), {
      bridgeGeneration: (d.state.bridgeGeneration || 0) + 1,
      requireManualBoardRead: true,
    }));
    _clearQueuedForcedSchematicHarvest();
    const cancels = Array.from(pendingBridgeCancels);
    pendingBridgeCancels.clear();
    pendingBridgeWork.clear();
    for (let i = 0; i < cancels.length; i += 1) {
      try {
        cancels[i]();
      } catch (_eCancel) {
        // Ensure all remaining in-flight requests are still cancelled
      }
    }
    clearEngineBoardState(d);
    if (d.resetBoardAnalysisState) {
      setConnStatus(false, '正在切换引擎', undefined, undefined, undefined, d);
      showBanner('引擎地址已切换，请重新读取 PCB。', 'info');
    }
  }

  function clearEngineBoardState(deps) {
    const d = resolveDeps(deps);
    d.VaultSecurity?.clearUpload?.();
    d.state.analysisCache?.clear?.();
    d.AppStore.patchBoard({
      boardReadVersion: (d.state.boardReadVersion || 0) + 1,
      requestGen: (d.state.requestGen || 0) + 1,
      canvasRevision: (d.state.canvasRevision || 0) + 1,
      boardToken: null, loadedBoardIdentity: null, loadedDocumentUuid: null,
      lastUpload: null, canvasSignature: null, geometryHash: null,
      filename: '', sample: null, boardSummary: null, rails: [], analysis: null, dcBaseline: null,
      pcbScene: null, pcbSceneToken: null, inspectParseWarnings: [],
      intentData: null, intentPath: '', intentSource: 'draft', intentDirty: false,
      railRolesByNet: {}, devicePowers: [], gitRevision: null,
      workspaceError: '', workspaceErrorDetail: '',
    });
    const intentPath = d.$('intentPathInput');
    if (intentPath) intentPath.value = '';
    d.state.highlightedNets?.clear?.();
    d.AppStore.patchVcs({
      branch: null, boardStatus: null, editorPending: false, editorPendingCommitId: '', revisionBusy: false, locks: [], branches: [], tags: [],
      activeLockToken: '', diffBaseRef: 'HEAD', diffHeadRef: '__WORKDIR__', gitRevision: null,
      diffData: null, reviewData: null, reviewBusy: false, reviewPairKey: null,
      ciReport: null, ciProgress: null, ciJobId: null, ciLastJobId: null, ciEmitters: null,
      workspaceManaged: false, conflictAlert: null,
    });
    _clearQueuedForcedSchematicHarvest();
    d.invalidateSignoff?.();
    d.clearAutoWorkspaceBinding?.();
    if (typeof SESSION_POINTER_KEY !== 'undefined') {
      try { window.sessionStorage.removeItem(SESSION_POINTER_KEY); } catch (_) {}
    }
    if (typeof resetBoardAnalysisState === 'function') {
      resetBoardAnalysisState();
      if (typeof invalidateStitchPreview === 'function') invalidateStitchPreview('请重新同步 PCB。');
      if ($('railSelect')) $('railSelect').replaceChildren();
      if ($('railHint')) $('railHint').textContent = '';
      if ($('boardInfo')) {
        $('boardInfo').textContent = '请重新读取 PCB';
        $('boardInfo').title = '';
      }
      for (const id of /** @type {const} */ (['railSelect', 'btnAnalyze', 'btnScanRails', 'btnApplyTransaction'])) {
        const control = $(id);
        if (control) control.disabled = true;
      }
      if (typeof syncDcBaselineButton === 'function') syncDcBaselineButton();
      AppStore.clearSelection('physics');
      TopologyWorkbench.invalidate();
      AppStore.refresh();
    }
  }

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

  function formatBridgeEndpointSummary(origin) {
    const info = classifyEngineEndpoint(origin);
    const remembered = info && !info.isLoopback && isRememberedRemoteOrigin(origin);
    const scopeLabel = remembered ? '已记住' : '仅本次会话';
    const tag = info && !info.isLoopback
      ? ('（远程 HTTPS · ' + scopeLabel + '）')
      : '（本机回环）';
    return '引擎地址：' + origin + ' ' + tag;
  }

  function syncDaemonLogHint(url) {
    const targetUrl = url !== undefined
      ? url
      : ($('engineDrawer')?.open && $('engineBridgeUrl') ? $('engineBridgeUrl').value : activeBridgeOrigin);
    if ($('cfgDaemonLog')) $('cfgDaemonLog').textContent = daemonLogHint(targetUrl);
    if ($('cfgLauncherLog')) $('cfgLauncherLog').hidden = !isLoopbackEndpointUrl(targetUrl);
  }

  function syncBridgeUrlInputDisplay(preserveDraft = false) {
    const engineInput = $('engineBridgeUrl');
    const preserveEngineDraft = preserveDraft || (
      Boolean($('engineDrawer')?.open) &&
      Boolean(engineInput) &&
      document.activeElement === engineInput
    );
    if (engineInput && !preserveEngineDraft && engineInput.value !== activeBridgeOrigin) {
      engineInput.value = activeBridgeOrigin;
      if (typeof resetBridgeEndpointCheck === 'function') resetBridgeEndpointCheck('engine');
    }
    syncDaemonLogHint(preserveEngineDraft && engineInput ? engineInput.value : activeBridgeOrigin);
    const summaryText = formatBridgeEndpointSummary(activeBridgeOrigin);
    if ($('cfgTechSummary')) $('cfgTechSummary').textContent = summaryText;
    if ($('cfgConnectEndpointSummary')) $('cfgConnectEndpointSummary').textContent = summaryText;
  }

  /**
   * @typedef {Error & {
   *   code?: string, user_title?: string, user_message?: string,
   *   hints?: string[], technical_detail?: string, raw_technical_detail?: string,
   *   level?: string, copyCommand?: string, error_code?: string, error_type?: string,
   *   error_details?: unknown, recoverable?: boolean, httpStatus?: number
   * }} BridgeRequestError
   */
  function makeInvalidBridgeUrlError(raw) {
    const blockedPlainHttp =
      typeof isBlockedPlainHttpRemoteUrl === 'function' && isBlockedPlainHttpRemoteUrl(raw);
    if (blockedPlainHttp) {
      /** @type {BridgeRequestError} */
      const err = new Error(
        '已阻止明文 HTTP 远程求解器地址：远程服务器必须使用 HTTPS 协议，或改用本机回环地址（' +
          DEFAULT_BRIDGE_URL + '、http://localhost 或 http://[::1] ）。'
      );
      err.code = 'REMOTE_PLAIN_HTTP_FORBIDDEN';
      err.user_title = '不支持明文 HTTP 远程引擎';
      err.user_message =
        '为保护 PCB 工程文件传输安全，非本机回环的远程求解器必须使用 HTTPS 地址。';
      err.hints = [
        '远程团队服务器请改用 HTTPS 加密地址。',
        '本机运行请使用 ' + DEFAULT_BRIDGE_URL + '、http://localhost 或 http://[::1] 。',
      ];
      err.technical_detail = 'Blocked plaintext HTTP remote solver engine URL: ' + raw;
      return err;
    }
    /** @type {BridgeRequestError} */
    const err = new Error('引擎地址格式无效，请填写如 ' + DEFAULT_BRIDGE_URL + '、127.0.0.1:49620、端口号或 HTTPS 远程地址');
    err.user_title = '引擎地址格式错误';
    err.user_message = '请在设置中填写本机回环地址（如 ' + DEFAULT_BRIDGE_URL + '）或 HTTPS 远程地址。地址中不能包含账号或密码。';
    err.hints = ['本机地址可省略协议前缀或只填端口号；远程服务器请使用 HTTPS。'];
    err.technical_detail = 'Invalid solver engine URL: ' + raw;
    return err;
  }

  function adoptLoopbackOrigin(origin) {
    const valid = parseEngineEndpointUrl(origin);
    if (!valid || !isLoopbackEndpointUrl(valid)) return null;
    const preserveDraft = Boolean(
      $('engineDrawer')?.open && $('engineBridgeUrl')?.value !== activeBridgeOrigin
    );
    activeBridgeOrigin = valid;
    try {
      window.localStorage.setItem(BRIDGE_URL_STORAGE_KEY, valid);
      window.localStorage.removeItem(BRIDGE_URL_REMEMBER_REMOTE_KEY);
    } catch (_e) {
      // Ignore storage access errors
    }
    syncBridgeUrlInputDisplay(preserveDraft);
    return valid;
  }

  function initBridgeUrl() {
    activeBridgeOrigin = DEFAULT_BRIDGE_URL;
    let rejectedPlainHttpSaved = '';
    try {
      const saved = String(window.localStorage.getItem(BRIDGE_URL_STORAGE_KEY) || '').trim().replace(/\/+$/, '');
      const rawRemembered = String(window.localStorage.getItem(BRIDGE_URL_REMEMBER_REMOTE_KEY) || '').trim().replace(/\/+$/, '');
      const savedBlockedPlainHttp = Boolean(
        saved && typeof isBlockedPlainHttpRemoteUrl === 'function' && isBlockedPlainHttpRemoteUrl(saved)
      );
      const rememberedBlockedPlainHttp = Boolean(
        rawRemembered && typeof isBlockedPlainHttpRemoteUrl === 'function' && isBlockedPlainHttpRemoteUrl(rawRemembered)
      );
      if (savedBlockedPlainHttp || rememberedBlockedPlainHttp) {
        rejectedPlainHttpSaved = savedBlockedPlainHttp ? saved : rawRemembered;
        window.localStorage.removeItem(BRIDGE_URL_STORAGE_KEY);
        window.localStorage.removeItem(BRIDGE_URL_REMEMBER_REMOTE_KEY);
      } else {
        const valid = saved ? parseEngineEndpointUrl(saved) : null;
        if (valid && isLoopbackEndpointUrl(valid)) {
          activeBridgeOrigin = valid;
        } else {
          const remembered = getRememberedRemoteOrigin();
          if (valid && remembered && valid === remembered) {
            activeBridgeOrigin = valid;
            confirmedRemoteOrigins.add(valid);
            if (typeof WorkbenchBridge !== 'undefined') WorkbenchBridge.beforeSwitch?.(valid);
          } else if (saved) {
            // Never silently restore non-loopback endpoints without explicit opt-in.
            window.localStorage.removeItem(BRIDGE_URL_STORAGE_KEY);
            window.localStorage.removeItem(BRIDGE_URL_REMEMBER_REMOTE_KEY);
          }
        }
      }
    } catch (_e) {
      // Ignore storage access errors
    }
    syncBridgeUrlInputDisplay();
    if (rejectedPlainHttpSaved && typeof showBanner === 'function') {
      showBanner(
        '已重置上次保存的明文 HTTP 远程地址（' + rejectedPlainHttpSaved +
          '）为本机回环地址（' + DEFAULT_BRIDGE_URL + '）。远程求解器请改用 https:// 地址。',
        'warn',
        { title: '已阻止不安全的远程 HTTP 地址' }
      );
    }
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
      '3. 默认仅在本次面板会话中生效（不持久化），且已暂停自动静默上传；若勾选下方「保存并记住」，退出或切换工程后将自动沿用该地址。',
    ];
    return lines.join('\n');
  }

  function needsRemoteBridgeConfirmation(info) {
    return !info.isLoopback && !confirmedRemoteOrigins.has(info.origin);
  }

  async function confirmAndApplyBridgeUrl(rawInput) {
    const raw = (rawInput !== undefined
      ? String(rawInput || '')
      : ($('engineBridgeUrl') ? $('engineBridgeUrl').value : activeBridgeOrigin)
    ).trim().replace(/\/+$/, '') || DEFAULT_BRIDGE_URL;
    const info = classifyEngineEndpoint(raw);
    if (!info) {
      throw makeInvalidBridgeUrlError(raw);
    }
    const prev = activeBridgeOrigin;
    if (info.isLoopback) {
      switchBridgeOrigin(info.origin);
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
    const startGen = state.bridgeGeneration;
    if (needsRemoteBridgeConfirmation(info)) {
      const modalRes = typeof openSettingsConfirmModal === 'function'
        ? await openSettingsConfirmModal({
            title: '安全确认：连接外部 / 第三方求解器引擎',
            message: buildRemoteEndpointConfirmMessage(info),
            confirmLabel: '确认风险并连接',
            cancelLabel: '取消并保持原地址',
            checkboxLabel: '保存并记住此外部地址',
            checkboxChecked: false,
          })
        : { accepted: false, checked: false };
      if (state.bridgeGeneration !== startGen) {
        syncBridgeUrlInputDisplay();
        return {
          accepted: false,
          stale: true,
          changed: false,
          persisted: false,
          origin: activeBridgeOrigin,
          info: classifyEngineEndpoint(activeBridgeOrigin),
        };
      }
      const ok = Boolean(modalRes && typeof modalRes === 'object' ? modalRes.accepted : modalRes);
      if (!ok) {
        syncBridgeUrlInputDisplay();
        return { accepted: false, changed: false, persisted: false, origin: prev, info: classifyEngineEndpoint(prev) };
      }
      rememberRemote = Boolean(modalRes && typeof modalRes === 'object' && modalRes.checked);
      confirmedRemoteOrigins.add(info.origin);
    }
    const prevBeforeSwitch = activeBridgeOrigin;
    switchBridgeOrigin(info.origin);
    if (rememberRemote) {
      try {
        window.localStorage.setItem(BRIDGE_URL_STORAGE_KEY, info.origin);
        window.localStorage.setItem(BRIDGE_URL_REMEMBER_REMOTE_KEY, info.origin);
      } catch (_e) {
        // Ignore storage errors
      }
    }
    syncBridgeUrlInputDisplay();
    return { accepted: true, changed: prevBeforeSwitch !== info.origin, persisted: rememberRemote, origin: info.origin, info };
  }

  async function probeBridgeHealth(origin, signal) {
    const options = { baseUrl: origin, timeoutMs: 5000, signal, healthProbe: true };
    let health = await bridgeRequest('/health', 'GET', null, options);
    // Older engines identify the daemon via /status.
    if (health?.ok === true && health.service === 'eprjphys' && health.instance_id) {
      const status = await bridgeRequest('/status', 'GET', null, options);
      if (status?.instance_id !== health.instance_id) {
        throw new Error('检测期间引擎已切换，请重新检测。');
      }
      health = status;
    }
    if (health?.ok !== true || health.service !== 'eprjphys-daemon') {
      throw new Error('该地址未返回 EprjPhys 求解器服务。');
    }
    return health;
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
    const clipboardWatermarkActive =
      typeof EpWatermark !== 'undefined' &&
      EpWatermark &&
      typeof EpWatermark.isClipboardWatermarkEnabled === 'function' &&
      EpWatermark.isClipboardWatermarkEnabled();
    if (!o.skipWatermark && clipboardWatermarkActive && !isSingleLineFilesystemPath(rawStr) &&
        typeof EpWatermark.weaveText === 'function') {
      try {
        outStr = o.format === 'yaml'
          ? weaveYamlCommentWatermark(rawStr)
          : EpWatermark.weaveText(rawStr, { maxAnchors: 4, clipboard: true });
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
        // Content behind a modal dialog is inert in Chromium, including hidden
        // textareas used when a WebView denies navigator.clipboard access.
        const container = document.activeElement?.closest?.('dialog[open]') || document.body;
        container.appendChild(ta);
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
          container.removeChild(ta);
        }
      } catch (_e2) {
        copied = false;
      }
    }
    if (copied && clipboardWatermarkActive && typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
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

  const MAX_ERROR_SCAN_CHARS = 4096;
  const MAX_ERROR_TITLE_CHARS = 80;
  const MAX_ERROR_MESSAGE_CHARS = 240;
  const MAX_ERROR_HINT_CHARS = 200;
  const MAX_ERROR_DETAIL_CHARS = 800;
  const MAX_DIAGNOSTIC_DETAIL_CHARS = 4096;

  const DIAGNOSTIC_ISSUE_URL = 'https://github.com/KrOik/eprjphys/issues/new';
  const MAX_ISSUE_URL_CHARS = 1800;

  const TRANSIENT_RETRY_ERROR_CODES = new Set([
    'TIMEOUT',
    'ENGINE_BUSY',
    'SERVER_ERROR',
    'TRANSPORT_ERROR',
  ]);
  const ENGINE_DRAWER_SHORTCUT_CODES = new Set([
    'TIMEOUT',
    'ENGINE_BUSY',
    'CONNECTION_FAILED',
    'SERVER_ERROR',
    'DAEMON_ABI_MISMATCH',
  ]);
  const ERROR_TROUBLESHOOTING_GUIDANCE = {
    TIMEOUT: '可点击「重试」或打开「引擎管理」查看计算任务队列与引擎状态。',
    ENGINE_BUSY: '当前引擎正忙，可打开「引擎管理」查看运行中的任务，或稍后点击「重试」。',
    CONNECTION_FAILED: '可打开「引擎管理」检查本机守护进程状态、端口配置或复制启动命令。',
    SERVER_ERROR: '可点击「复制诊断」反馈排查信息，或打开「引擎管理」检查连接排查与最近任务。',
    DAEMON_ABI_MISMATCH: '可点击「导出诊断包」或「提交反馈」附带脱敏环境信息，或打开「引擎管理」查看连接排查。',
  };

  const DIAG_SECRET_HEADER_RE = /\b(?:x-eprjphys-vault-key|x-eprjphys-session-id|x-eprjphys-control|authorization)\s*[:=]\s*(?:bearer\s+)?[^\s,;'"}\]]+/gi;
  const DIAG_BEARER_RE = /\bbearer\s+[A-Za-z0-9._~+/=-]{8,}/gi;
  const DIAG_SECRET_KV_RE = /(["']?\b(?:vault_key|session_id|session_token|access_token|refresh_token|api_key|auth_token|token|password|secret)\b["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;'"}\]]+)/gi;
  const DIAG_HEX_KEY_RE = /\b[a-f0-9]{64}\b/gi;
  const DIAG_PCB_PAYLOAD_KV_RE = /(["']?\b(?:eda_netlist|board_base64|board_token|netlist|pcb_json|pcb_data|geometry|tracks|pads|polygons|copper_zones)\b["']?\s*[:=]\s*)(?:\{[^}\n]{0,2048}\}|\[[^\]\n]{0,2048}\]|"[^"]*"|'[^']*'|[^\s,;}\]]+)/gi;
  const DIAG_PCB_FILE_RE = /[^\s'"`<>|]+\.(?:epro2|epcb2|eprj3)\b/gi;
  const DIAG_WIN_PATH_RE = /[A-Za-z]:\\[^\s'"`<>|]+/g;
  const DIAG_UNC_PATH_RE = /\\\\[^\s'"`<>|]+/g;
  const DIAG_UNIX_PATH_RE = /(?:^|[\s(['"=:])(\/(?:Users|home|root|tmp|var|etc|opt|mnt|Volumes)\/[^\s'"`<>|)\]]+)/g;

  function sanitizeDiagnosticText(raw, maxLen) {
    const limit = Number.isFinite(Number(maxLen)) && Number(maxLen) > 0
      ? Math.floor(Number(maxLen))
      : MAX_DIAGNOSTIC_DETAIL_CHARS;
    let str = '';
    try {
      if (raw == null) str = '';
      else if (typeof raw === 'string') str = raw;
      else if (typeof raw === 'object') {
        if (typeof raw.message === 'string' && raw.message) str = raw.message;
        else str = safeJsonSnippet(raw, limit);
      } else {
        str = String(raw);
      }
    } catch (_e) {
      str = '未知异常对象';
    }
    const scanLimit = Math.max(limit * 2, MAX_DIAGNOSTIC_DETAIL_CHARS);
    const origLen = str.length;
    let cleaned = (origLen > scanLimit ? str.slice(0, scanLimit) : str)
      .replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g, '')
      .replace(DIAG_BEARER_RE, 'Bearer [REDACTED]')
      .replace(DIAG_SECRET_HEADER_RE, '[REDACTED]')
      .replace(DIAG_SECRET_KV_RE, '$1[REDACTED]')
      .replace(DIAG_PCB_PAYLOAD_KV_RE, '$1[REDACTED_PCB_DATA]')
      .replace(DIAG_HEX_KEY_RE, '[REDACTED]')
      .replace(DIAG_PCB_FILE_RE, '<board-file>')
      .replace(DIAG_WIN_PATH_RE, '<path>')
      .replace(DIAG_UNC_PATH_RE, '<path>')
      .replace(DIAG_UNIX_PATH_RE, (match, p1) => match.slice(0, match.length - p1.length) + '<path>')
      .replace(/[ \t]{4,}/g, '  ')
      .replace(/\n{4,}/g, '\n\n')
      .trim();
    if (cleaned.length > limit || origLen > scanLimit) {
      cleaned = cleaned.slice(0, limit).trimEnd() + '…（已截断，原长 ' + origLen + ' 字符）';
    }
    return cleaned;
  }

  function resolveDiagnosticHostClass() {
    try {
      const base = typeof getValidatedBridgeBase === 'function' ? getValidatedBridgeBase() : DEFAULT_BRIDGE_URL;
      const ep = typeof classifyEngineEndpoint === 'function' ? classifyEngineEndpoint(base) : null;
      if (ep) {
        if (ep.isLoopback) return ep.port ? ('loopback:' + ep.port) : 'loopback';
        if (ep.isRemotePlainHttp) return 'remote-http';
        if (ep.isHttps) return 'remote-https';
      }
      if (typeof isLoopbackEndpointUrl === 'function' && isLoopbackEndpointUrl(base)) {
        return 'loopback';
      }
    } catch (_e) {
      // Fallback to unknown host class
    }
    return 'unknown';
  }

  function buildSanitizedDiagnosticReport(meta) {
    const m = meta && typeof meta === 'object' ? meta : {};
    const timestamp = typeof m.timestamp === 'string' && m.timestamp.trim()
      ? m.timestamp.trim()
      : new Date().toISOString();
    const errorCode = sanitizeDiagnosticText(m.errorCode || m.code || 'UNKNOWN', 64) || 'UNKNOWN';
    const httpStatus = (m.httpStatus != null && m.httpStatus !== '')
      ? String(m.httpStatus).replace(/[^\dA-Za-z_-]/g, '').slice(0, 16)
      : 'none';
    const engineVersion = sanitizeDiagnosticText(
      m.engineVersion ||
      (typeof state !== 'undefined' && state && (state.engineDisplayVersion || state.engineVersion)) ||
      'unknown',
      64
    ) || 'unknown';
    const workspace = sanitizeDiagnosticText(
      m.workspace ||
      (typeof Router !== 'undefined' && Router && typeof Router.current === 'function' ? Router.current() : '') ||
      'unknown',
      64
    ) || 'unknown';
    const hostClass = sanitizeDiagnosticText(m.hostClass || resolveDiagnosticHostClass(), 32) || 'unknown';
    const detail = sanitizeDiagnosticText(m.detail || m.diagnosticDetail || '', MAX_DIAGNOSTIC_DETAIL_CHARS);
    const lines = [
      'EprjPhys Diagnostics',
      'timestamp: ' + timestamp,
      'error_code: ' + errorCode,
      'http_status: ' + httpStatus,
      'engine_version: ' + engineVersion,
      'workspace: ' + workspace,
      'host_class: ' + hostClass,
    ];
    if (m.title) {
      const cleanTitle = sanitizeDiagnosticText(m.title, MAX_ERROR_TITLE_CHARS);
      if (cleanTitle) lines.push('title: ' + cleanTitle);
    }
    if (m.message) {
      const cleanMessage = sanitizeDiagnosticText(m.message, MAX_ERROR_MESSAGE_CHARS);
      if (cleanMessage) lines.push('message: ' + cleanMessage);
    }
    if (detail) {
      lines.push('detail:', detail);
    }
    return lines.join('\n');
  }

  function buildSanitizedDiagnosticBundle(meta) {
    const m = meta && typeof meta === 'object' ? meta : {};
    const timestamp = typeof m.timestamp === 'string' && m.timestamp.trim()
      ? m.timestamp.trim()
      : new Date().toISOString();
    const errorCode = sanitizeDiagnosticText(m.errorCode || m.code || 'DIAGNOSTICS', 64) || 'DIAGNOSTICS';
    const httpStatus = (m.httpStatus != null && m.httpStatus !== '')
      ? String(m.httpStatus).replace(/[^\dA-Za-z_-]/g, '').slice(0, 16)
      : 'none';
    const extensionVersion = sanitizeDiagnosticText(
      m.extensionVersion ||
      (typeof EXT_EFFECTIVE_VERSION !== 'undefined' && EXT_EFFECTIVE_VERSION) ||
      (typeof EXTENSION_BASE_VERSION !== 'undefined' && EXTENSION_BASE_VERSION) ||
      'unknown',
      64
    ) || 'unknown';
    const engineVersion = sanitizeDiagnosticText(
      m.engineVersion ||
      (typeof state !== 'undefined' && state && (state.engineDisplayVersion || state.engineVersion)) ||
      'unknown',
      64
    ) || 'unknown';
    const workspace = sanitizeDiagnosticText(
      m.workspace ||
      (typeof Router !== 'undefined' && Router && typeof Router.current === 'function' ? Router.current() : '') ||
      'unknown',
      64
    ) || 'unknown';
    const hostClass = sanitizeDiagnosticText(m.hostClass || resolveDiagnosticHostClass(), 32) || 'unknown';
    const cleanTitle = m.title ? sanitizeDiagnosticText(m.title, MAX_ERROR_TITLE_CHARS) : '';
    const cleanMessage = m.message ? sanitizeDiagnosticText(m.message, MAX_ERROR_MESSAGE_CHARS) : '';
    const report = typeof m.reportText === 'string' && m.reportText.trim()
      ? sanitizeDiagnosticText(m.reportText, MAX_DIAGNOSTIC_DETAIL_CHARS + 1024)
      : buildSanitizedDiagnosticReport(Object.assign({}, m, {
          timestamp,
          errorCode,
          httpStatus,
          engineVersion,
          workspace,
          hostClass,
          title: cleanTitle,
          message: cleanMessage,
        }));
    /** @type {Record<string, any>} */
    const payload = {
      schema: 'eprjphys.diagnostics.v1',
      timestamp,
      extension_version: extensionVersion,
      engine_version: engineVersion,
      error_code: errorCode,
      http_status: httpStatus,
      workspace,
      host_class: hostClass,
      title: cleanTitle || undefined,
      message: cleanMessage || undefined,
      report,
    };
    if (m.engine && typeof m.engine === 'object') {
      const eng = m.engine;
      /** @type {Record<string, any>} */
      const safeEng = {
        phase: sanitizeDiagnosticText(eng.phase || 'UNKNOWN', 32) || 'UNKNOWN',
        ownership: sanitizeDiagnosticText(eng.ownership || 'unknown', 32) || 'unknown',
      };
      if (eng.instance_id) safeEng.instance_id = sanitizeDiagnosticText(eng.instance_id, 64);
      if (eng.pid != null) safeEng.pid = Number.isFinite(Number(eng.pid)) ? Number(eng.pid) : null;
      if (eng.protocol_version != null) safeEng.protocol_version = Number(eng.protocol_version);
      if (eng.abi_fingerprint) safeEng.abi_fingerprint = sanitizeDiagnosticText(eng.abi_fingerprint, 64);
      if (eng.clients && typeof eng.clients === 'object') {
        safeEng.clients = {
          eda: Number(eng.clients.eda) || 0,
          mcp: Number(eng.clients.mcp) || 0,
          cli: Number(eng.clients.cli) || 0,
        };
      }
      if (Array.isArray(eng.recent_jobs) && eng.recent_jobs.length > 0) {
        safeEng.recent_jobs = eng.recent_jobs.slice(0, 10).map((job) => ({
          label: sanitizeDiagnosticText(job?.label || '', 64),
          state: sanitizeDiagnosticText(job?.state || '', 32),
          error_code: sanitizeDiagnosticText(job?.error_code || '', 64),
          error_summary: sanitizeDiagnosticText(job?.error_summary || '', 240),
        }));
      }
      if (eng.log_hints && typeof eng.log_hints === 'object') {
        safeEng.log_hints = {
          daemon: sanitizeDiagnosticText(eng.log_hints.daemon || '', 240),
          launcher: sanitizeDiagnosticText(eng.log_hints.launcher || '', 240),
        };
      }
      payload.engine = safeEng;
    }
    return JSON.stringify(payload, null, 2);
  }

  function buildDiagnosticIssueUrl(meta) {
    const m = meta && typeof meta === 'object' ? meta : {};
    const errorCode = sanitizeDiagnosticText(m.errorCode || m.code || 'DIAGNOSTICS', 48) || 'DIAGNOSTICS';
    const rawTitle = sanitizeDiagnosticText(m.title || m.message || '', 80);
    const issueTitle = rawTitle
      ? ('[Diagnostics] ' + errorCode + ': ' + rawTitle)
      : ('[Diagnostics] ' + errorCode);
    const fullReport = typeof m.reportText === 'string' && m.reportText.trim()
      ? sanitizeDiagnosticText(m.reportText, MAX_DIAGNOSTIC_DETAIL_CHARS + 1024)
      : buildSanitizedDiagnosticReport(m);
    const header = '### EprjPhys 诊断报告\n\n```text\n';
    const footer = '\n```\n';
    const truncateNote = '\n\n> 诊断详情较长，已截断。请点击「导出诊断包」并将导出的 JSON 文件粘贴或附在此 Issue 中。';
    const encodeUrl = (bodyText) =>
      DIAGNOSTIC_ISSUE_URL +
      '?title=' + encodeURIComponent(issueTitle) +
      '&body=' + encodeURIComponent(bodyText);

    const fullBody = header + fullReport + footer;
    const fullUrl = encodeUrl(fullBody);
    if (fullUrl.length <= MAX_ISSUE_URL_CHARS) return fullUrl;

    let lo = 0;
    let hi = fullReport.length;
    let bestUrl = encodeUrl(header + '…' + footer + truncateNote);
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      const snippet = fullReport.slice(0, mid).trimEnd() + '…';
      const candidate = encodeUrl(header + snippet + footer + truncateNote);
      if (candidate.length <= MAX_ISSUE_URL_CHARS) {
        bestUrl = candidate;
        lo = mid + 1;
      } else {
        hi = mid - 1;
      }
    }
    if (bestUrl.length > MAX_ISSUE_URL_CHARS) {
      const minimalBody = 'EprjPhys Diagnostics (' + errorCode + ') - 请附带导出的诊断包 JSON 文件。';
      return encodeUrl(minimalBody).slice(0, MAX_ISSUE_URL_CHARS);
    }
    return bestUrl;
  }

  function openExternalIssueUrl(url) {
    const href = String(url || '').trim();
    if (!href) return false;
    try {
      if (hasEda() && typeof eda !== 'undefined' && eda?.sys_Window && typeof eda.sys_Window.open === 'function') {
        eda.sys_Window.open(href, '_blank');
        return true;
      }
      if (typeof window !== 'undefined' && typeof window.open === 'function') {
        window.open(href, '_blank', 'noopener,noreferrer');
        return true;
      }
    } catch (_e) {
      return false;
    }
    return false;
  }

  function exportDiagnosticBundle(meta) {
    const m = meta && typeof meta === 'object' ? meta : {};
    const jsonText = buildSanitizedDiagnosticBundle(m);
    const safeCode = (sanitizeDiagnosticText(m.errorCode || m.code || 'report', 32) || 'report')
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, '-')
      .replace(/^-+|-+$/g, '') || 'report';
    const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
    const filename = 'eprjphys-diagnostics-' + safeCode + '-' + stamp + '.json';
    if (typeof downloadTextBlob === 'function') {
      downloadTextBlob(jsonText, filename, 'application/json;charset=utf-8');
    } else if (typeof Blob !== 'undefined' && typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function' && typeof document !== 'undefined') {
      const blob = new Blob([jsonText], { type: 'application/json;charset=utf-8' });
      const blobUrl = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = blobUrl;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(() => URL.revokeObjectURL(blobUrl), 2500);
    }
    return { filename, content: jsonText };
  }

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
        else rawMsg = err.user_message || err.technical_detail || err.error_code || err.code || '';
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
    const detail = err?.technical_detail;
    const rawDetail = err?.raw_technical_detail || detail;
    const combinedPreview = prefix + rawMsg + (detail && detail !== rawMsg ? ' · ' + detail : '');
    const combinedDiag = prefix + rawMsg + (rawDetail && rawDetail !== rawMsg ? ' · ' + rawDetail : '');
    const fullDetail = truncateErrorText(combinedPreview, MAX_ERROR_DETAIL_CHARS);
    const diagnosticDetail = truncateErrorText(combinedDiag, MAX_DIAGNOSTIC_DETAIL_CHARS);
    return {
      name,
      errType,
      missingMessage,
      raw: rawMsg,
      origLen,
      scanText,
      fullDetail,
      diagnosticDetail,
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
    if (origLen && origLen > 320 && !hasChinese) return true;
    return false;
  }

  function showBanner(msg, level, opts) {
    const el = $('banner');
    const body = $('bannerBody');
    const actions = $('bannerActions');
    if (!el || !body) return;
    const o = opts || {};
    el.className = 'banner show ' + (level || 'info');
    if (el.dataset) el.dataset.recovery = o.recovery || '';

    const safeTitle = o.title ? truncateErrorText(o.title, MAX_ERROR_TITLE_CHARS) : '';
    const safeMsg = truncateErrorText(msg || '', MAX_ERROR_MESSAGE_CHARS);
    const safeHints = Array.isArray(o.hints)
      ? o.hints.slice(0, 6).map((h) => truncateErrorText(h, MAX_ERROR_HINT_CHARS)).filter(Boolean)
      : [];
    const safeDetail = o.detail ? truncateErrorText(o.detail, MAX_ERROR_DETAIL_CHARS) : '';
    const diagMeta = {
      errorCode: o.errorCode || '',
      httpStatus: o.httpStatus,
      title: safeTitle,
      message: safeMsg,
      detail: o.diagnosticDetail || o.detail || safeDetail,
    };
    const diagText = typeof o.diagnosticText === 'string' && o.diagnosticText.trim()
      ? o.diagnosticText.trim()
      : (safeDetail || o.diagnosticDetail
          ? buildSanitizedDiagnosticReport(diagMeta)
          : '');
    if (diagText) diagMeta.reportText = diagText;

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
    let retryInFlight = false;
    /** @type {HTMLButtonElement[]} */
    const retryButtons = [];
    const retryLabel = typeof o.retryLabel === 'string' && o.retryLabel.trim() ? o.retryLabel.trim() : '重试';
    const fill = (bodyEl, actionsEl, withIds) => {
      bodyEl.innerHTML = withIds ? html : html.replace(' id="bannerText"', '');
      actionsEl.innerHTML = '';
      if (typeof o.onRetry === 'function') {
        const btnRetry = document.createElement('button');
        btnRetry.type = 'button';
        btnRetry.className = 'btn btn-xs btn-primary';
        if (btnRetry.dataset) btnRetry.dataset.bannerAction = 'retry';
        btnRetry.textContent = retryLabel;
        retryButtons.push(btnRetry);
        btnRetry.addEventListener('click', async () => {
          if (retryInFlight) return;
          retryInFlight = true;
          for (const btn of retryButtons) {
            btn.disabled = true;
            btn.textContent = '重试中…';
          }
          try {
            await Promise.resolve(o.onRetry());
          } finally {
            retryInFlight = false;
            for (const btn of retryButtons) {
              btn.disabled = false;
              btn.textContent = retryLabel;
            }
          }
        });
        actionsEl.appendChild(btnRetry);
      }
      if (o.copyCommand) {
        const btnCopy = document.createElement('button');
        btnCopy.type = 'button';
        btnCopy.className = 'btn btn-xs';
        btnCopy.textContent = '复制启动命令';
        btnCopy.addEventListener('click', async () => {
          const ok = await copyTextToClipboard(o.copyCommand, { skipWatermark: true, source: 'setup' });
          btnCopy.textContent = ok ? '已复制' : '请手动复制';
          setTimeout(() => { btnCopy.textContent = '复制启动命令'; }, 1800);
        });
        actionsEl.appendChild(btnCopy);
      }
      if (o.actionLabel && typeof o.onAction === 'function') {
        const btnAct = document.createElement('button');
        btnAct.type = 'button';
        btnAct.className = typeof o.onRetry === 'function' ? 'btn btn-xs' : 'btn btn-xs btn-primary';
        if (btnAct.dataset) btnAct.dataset.bannerAction = 'action';
        btnAct.textContent = o.actionLabel;
        btnAct.addEventListener('click', o.onAction);
        actionsEl.appendChild(btnAct);
      }
      if (diagText) {
        const btnDiag = document.createElement('button');
        btnDiag.type = 'button';
        btnDiag.className = 'btn btn-xs';
        if (btnDiag.dataset) btnDiag.dataset.bannerAction = 'copy-diagnostics';
        btnDiag.textContent = '复制诊断';
        btnDiag.addEventListener('click', async () => {
          const ok = await copyTextToClipboard(diagText, { skipWatermark: true, source: 'diagnostics' });
          btnDiag.textContent = ok ? '已复制' : '请手动复制';
          setTimeout(() => { btnDiag.textContent = '复制诊断'; }, 1800);
        });
        actionsEl.appendChild(btnDiag);

        const btnExport = document.createElement('button');
        btnExport.type = 'button';
        btnExport.className = 'btn btn-xs';
        if (btnExport.dataset) btnExport.dataset.bannerAction = 'export-diagnostics';
        btnExport.textContent = '导出诊断包';
        btnExport.addEventListener('click', () => {
          exportDiagnosticBundle(diagMeta);
          btnExport.textContent = '已导出';
          setTimeout(() => { btnExport.textContent = '导出诊断包'; }, 1800);
        });
        actionsEl.appendChild(btnExport);

        const btnIssue = document.createElement('button');
        btnIssue.type = 'button';
        btnIssue.className = 'btn btn-xs';
        if (btnIssue.dataset) btnIssue.dataset.bannerAction = 'report-issue';
        btnIssue.textContent = '提交反馈';
        btnIssue.addEventListener('click', () => {
          const issueUrl = buildDiagnosticIssueUrl(diagMeta);
          openExternalIssueUrl(issueUrl);
        });
        actionsEl.appendChild(btnIssue);
      }
      if (o.secondaryActionLabel && typeof o.onSecondaryAction === 'function') {
        const btnSec = document.createElement('button');
        btnSec.type = 'button';
        btnSec.className = 'btn btn-xs';
        if (btnSec.dataset) btnSec.dataset.bannerAction = 'secondary-action';
        btnSec.textContent = o.secondaryActionLabel;
        btnSec.addEventListener('click', o.onSecondaryAction);
        actionsEl.appendChild(btnSec);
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
      mirror.dataset.recovery = o.recovery || '';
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

  function clearRecoveredBanner(cause) {
    const el = $('banner');
    if (el?.dataset?.recovery === cause) {
      el.dataset.recovery = '';
      el.className = 'banner';
      scheduleHeatmapRender();
    }
    document.querySelectorAll('.eds-dialog-banner').forEach(mirror => {
      if (mirror.getAttribute('data-recovery') === cause) mirror.remove();
    });
  }

  function hideBanner() {
    $('banner').className = 'banner';
    document.querySelectorAll('.eds-dialog-banner').forEach((el) => el.remove());
    scheduleHeatmapRender();
  }

  function normalizeError(err, context) {
    const rawInfo = extractRawErrorInfo(err);
    const out = _normalizeErrorCore(err, context, rawInfo);
    out.httpStatus = err && err.httpStatus != null ? err.httpStatus : null;
    out.diagnosticDetail = out.detail
      ? (rawInfo.diagnosticDetail || out.detail)
      : (err?.raw_technical_detail || err?.technical_detail || '');
    return out;
  }

  function _normalizeErrorCore(err, context, rawInfo) {
    if (rawInfo.missingMessage && !err?.cancelled && !err?.canceled && !err?.timedOut && !err?.name && !err?.code && !err?.user_title && !err?.hints) {
      return {
        title: truncateErrorText(context || '操作未能完成', MAX_ERROR_TITLE_CHARS),
        message: '未收到有效的错误信息，请重试。',
        hints: [], detail: '', code: 'UNKNOWN_ERROR', level: 'warn',
      };
    }
    const low = rawInfo.scanText.toLowerCase();

    const code = err?.error_code || err?.code;
    const timeout = err?.name === 'TimeoutError' || err?.timedOut === true ||
      ['TIMEOUT', 'ETIMEDOUT', 'ERR_TIMED_OUT', 'SOLVER_TIMEOUT', 'WORKER_TIMEOUT'].includes(code) ||
      [408, 504].includes(err?.httpStatus) || code === 'SOLVER_WORKER_TIMEOUT' || code === 'TIMED_OUT';
    if (!timeout && (err?.cancelled || err?.canceled || err?.name === 'AbortError' ||
        ['ABORT_ERR', 'ERR_CANCELED', 'CANCELLED', 'CANCELED'].includes(code) ||
        /^(?:已取消|用户取消|用户已取消|操作已取消|已停止计算|(?:(?:user|operation|request) )?cancell?ed\b|(?:operation|request) was cancell?ed\b)/i.test(low))) {
      return {
        title: '操作已取消', message: '本次操作已停止等待。', hints: [],
        detail: rawInfo.fullDetail, code: 'CANCELLED', level: 'info',
      };
    }
    if (timeout || /(?:timeout|timed out|超时)/i.test(err?.message || '') ||
        (!err?.user_message && !err?.httpStatus && /\b(?:timeout|timed out)\b|超时/.test(low))) {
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
    if ([429, 503].includes(err?.httpStatus) || ['ENGINE_BUSY', 'SOLVER_BUSY', 'SERVER_BUSY'].includes(code)) {
      return {
        title: '求解器繁忙', message: err.user_message || '请等待当前计算完成后重试。',
        hints: [], detail: rawInfo.fullDetail, code: 'ENGINE_BUSY', level: 'warn',
      };
    }
    if (err?.httpStatus >= 500 && (!code || code === 'CONNECTION_FAILED')) {
      return {
        title: '后端计算异常', message: '引擎返回 HTTP ' + err.httpStatus + '，请查看技术详情。',
        hints: [], detail: rawInfo.fullDetail, code: 'SERVER_ERROR', level: 'err',
      };
    }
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
    const openProjectMessage = '在嘉立创 EDA 中打开工程的 PCB 页面，返回面板后会自动同步。若未同步，点击「同步并检查」。';
    const importFileHint = '也可点击「打开文件…」或拖放导入本地 .epro2 / .epcb2 / .epru / .eprj3 / .kicad_pcb 文件。';
    if (err && (err.error_code === 'NO_OPEN_PROJECT' || err.code === 'NO_OPEN_PROJECT')) {
      return {
        title: err.user_title || '尚未打开工程',
        message: err.user_message || openProjectMessage,
        hints: Array.isArray(err.hints) && err.hints.length > 0 ? err.hints : [importFileHint],
        detail: err.technical_detail ? truncateErrorText(err.technical_detail, MAX_ERROR_DETAIL_CHARS) : '',
        code: 'NO_OPEN_PROJECT',
        level: err.level || 'warn',
      };
    }
    if (code === 'DAEMON_DRAINING' || code === 'DAEMON_INSTANCE_CHANGED') {
      return {
        title: '引擎更新中',
        message: '请稍后重试。',
        hints: [],
        detail: '',
        code,
        level: 'info',
      };
    }
    if (code === 'DAEMON_ABI_MISMATCH' || low.includes('daemon_abi_mismatch')) {
      const abiParts = [];
      if (err?.expected_abi || err?.received_abi || err?.actual_abi) {
        abiParts.push(
          'Expected ABI: ' + (err.expected_abi || 'unknown') +
          ' | Received ABI: ' + (err.received_abi || err.actual_abi || 'unknown')
        );
      }
      const rawAbiDetail = err?.technical_detail || rawInfo.fullDetail || '';
      if (rawAbiDetail) abiParts.push(rawAbiDetail);
      const sanitizedAbiDetail = sanitizeDiagnosticText(abiParts.join('\n'), MAX_ERROR_DETAIL_CHARS);
      return {
        title: '引擎版本不兼容（ABI 不匹配）',
        message: '当前端口上运行的计算引擎与插件版本不一致，手动启动的旧版守护进程无法自动升级。',
        hints: [
          '请在终端停止旧版手动守护进程后重启，或使用空闲端口（--port）启动新版引擎。',
          '若为自动托管引擎，可打开「引擎管理」尝试重新连接或修复引擎。',
        ],
        detail: sanitizedAbiDetail,
        code: 'DAEMON_ABI_MISMATCH',
        level: 'warn',
      };
    }
    if (err && err.httpStatus === 409) {
      const msg409 = (err.user_message && String(err.user_message).trim()) ||
        (err.technical_detail && String(err.technical_detail).trim()) ||
        (err.message && String(err.message).trim()) ||
        '操作因签核校验、保护标签或版本冲突被拦截，请检查后重试。';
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
      const isTechMsg = !isHttp4xx && isTechnicalClassError(candidateScan,
        err.user_message ? '' : rawInfo.name, err.user_message ? '' : rawInfo.errType, String(candidateMsg).length);
      const detailTxt = err.technical_detail ? String(err.technical_detail).trim() : '';
      let finalMsg = isTechMsg
        ? '当前操作未能完成，请确认已在嘉立创 EDA 中打开工程与 PCB 页面后重试。'
        : truncateErrorText(candidateMsg, MAX_ERROR_MESSAGE_CHARS);
      if (err.httpStatus === 400 && detailTxt && !finalMsg.includes(detailTxt)) {
        finalMsg = truncateErrorText(finalMsg + '（' + detailTxt + '）', MAX_ERROR_MESSAGE_CHARS);
      }
      const rawDet = isTechMsg || detailTxt || (err.message && err.message !== err.user_message) ? rawInfo.fullDetail : '';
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
        title: '尚未打开工程或 PCB',
        message: openProjectMessage,
        hints: [importFileHint],
        detail: rawInfo.fullDetail,
        code: 'NO_OPEN_PROJECT',
        level: 'warn',
      };
    }
    if (!err?.httpStatus && /failed to fetch|load failed|networkerror|err_connection_reset|空响应/.test(low) &&
        !/econnrefused|err_connection_refused/.test(low)) {
      return {
        title: '请求未收到有效响应', message: '网络请求中断，请稍后重试。',
        hints: [], detail: rawInfo.fullDetail, code: 'TRANSPORT_ERROR', level: 'warn',
      };
    }
    if (!err?.httpStatus && (code === 'CONNECTION_FAILED' || code === 'ECONNREFUSED' ||
        /econnrefused|err_connection_refused|连接被拒绝/.test(low))) {
      const start = engineSetupCommands(getValidatedBridgeBase())?.start;
      const hints = [start, hasEda() ? EDA_PERMISSION_HINT : ''].filter(Boolean);
      return {
        title: '引擎未连接',
        message: start ? '请启动服务，或在设置中检查引擎地址。' : '请检查引擎地址、服务端或代理的网络连接。',
        hints,
        detail: rawInfo.fullDetail,
        code: 'CONNECTION_FAILED',
        copyCommand: start,
        level: 'warn',
      };
    }
    if (low.includes('permission') || low.includes('权限')) {
      return {
        title: '缺少 EDA 外部交互权限',
        message: '插件需要外部交互权限才能读取当前 PCB 并连接求解器引擎。',
        hints: [
          EDA_PERMISSION_HINT,
          importFileHint,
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
        message: '未检测到文档接口，请在嘉立创 EDA 专业版中打开工程的 PCB 页面后重试。',
        hints: [importFileHint],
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
      detail: rawInfo.origLen > MAX_ERROR_MESSAGE_CHARS || err?.technical_detail ? rawInfo.fullDetail : '',
      code: code || '',
      level: (err && err.level) || 'err',
    };
  }

  function showErrorBanner(err, context, extraOpts) {
    const info = normalizeError(err, context);
    if (info.code === 'CONNECTION_FAILED') setConnStatus(false, '引擎未连接');
    const eo = extraOpts || {};
    const level = eo.level || info.level || 'err';
    const mergedHints = Array.isArray(eo.hints)
      ? eo.hints.slice()
      : (Array.isArray(info.hints) ? info.hints.slice() : []);
    const guidance = ERROR_TROUBLESHOOTING_GUIDANCE[info.code];
    if (guidance && !mergedHints.includes(guidance)) {
      mergedHints.push(guidance);
    }
    const canRetry = TRANSIENT_RETRY_ERROR_CODES.has(info.code) && typeof eo.onRetry === 'function';
    const baseOpts = {
      recovery: info.code === 'CONNECTION_FAILED' ? 'engine' : '',
      title: info.title,
      hints: mergedHints,
      detail: info.detail,
      diagnosticDetail: info.diagnosticDetail,
      errorCode: info.code,
      httpStatus: info.httpStatus,
      copyCommand: info.copyCommand,
    };
    if (info.detail || info.diagnosticDetail || info.code) {
      baseOpts.diagnosticText = buildSanitizedDiagnosticReport({
        errorCode: info.code,
        httpStatus: info.httpStatus,
        title: info.title,
        message: info.message,
        detail: info.diagnosticDetail || info.detail,
      });
    }
    if (
      ENGINE_DRAWER_SHORTCUT_CODES.has(info.code) &&
      !eo.actionLabel &&
      typeof EngineController !== 'undefined' &&
      EngineController &&
      typeof EngineController.open === 'function'
    ) {
      baseOpts.actionLabel = '引擎管理';
      baseOpts.onAction = () => EngineController.open();
    }
    const mergedOpts = Object.assign(baseOpts, eo);
    mergedOpts.hints = mergedHints;
    mergedOpts.onRetry = canRetry ? eo.onRetry : undefined;
    showBanner(info.message, level, mergedOpts);
  }

  let _lazyClientBridgeProtocol = null;

  function _getClientBridgeProtocol() {
    if (typeof BridgeProtocol !== 'undefined' && BridgeProtocol) return BridgeProtocol;
    if (_lazyClientBridgeProtocol) return _lazyClientBridgeProtocol;
    if (typeof require === 'function') {
      try {
        const loadMod = require;
        const mod = loadMod('./bridge_protocol.js');
        if (mod && typeof mod.unpackJsonEnvelope === 'function') {
          _lazyClientBridgeProtocol = mod;
          return mod;
        }
      } catch (_eReq) { /* standalone VM without relative module loader */ }
    }
    if (typeof process !== 'undefined' && process && typeof process.getBuiltinModule === 'function') {
      try {
        const fsMod = /** @type {any} */ (process.getBuiltinModule('node:fs'));
        const pathMod = /** @type {any} */ (process.getBuiltinModule('node:path'));
        const vmMod = /** @type {any} */ (process.getBuiltinModule('node:vm'));
        for (const rel of [
          'iframe/src/js/bridge_protocol.js',
          'jlc-extension/iframe/src/js/bridge_protocol.js',
          'js/bridge_protocol.js',
        ]) {
          const candidate = pathMod.resolve(rel);
          if (fsMod.existsSync(candidate)) {
            const mod = vmMod.runInThisContext(
              fsMod.readFileSync(candidate, 'utf8') + '\n;BridgeProtocol;',
              { filename: candidate },
            );
            if (mod && typeof mod.unpackJsonEnvelope === 'function') {
              _lazyClientBridgeProtocol = mod;
              return mod;
            }
          }
        }
      } catch (_eVm) { /* isolated VM without builtin modules */ }
    }
    throw new Error('BridgeProtocol module is required');
  }

  function packJsonEnvelope(key, payload, statusOnly) {
    return _getClientBridgeProtocol().packJsonEnvelope(key, payload, statusOnly);
  }

  /**
   * @param {any} raw
   * @param {...string} keys
   */
  function unpackJsonEnvelope(raw, ...keys) {
    return _getClientBridgeProtocol().unpackJsonEnvelope(raw, ...keys);
  }

  async function readEdaProjectContext() {
    const probed = await _getClientBridgeProtocol().probeActiveBoardContext(hasEda() ? eda : null);
    const doc = probed.activeDoc;
    const ctx = {
      hasEda: probed.hasEda,
      projectUuid: probed.projectUuid,
      projectName: probed.projectName,
      documentUuid: probed.documentUuid,
      boardName: probed.boardName,
      hasOpenProject: probed.hasOpenProject,
      hasOpenPcb: probed.hasOpenPcb,
      probedProject: probed.probedProject,
      probedPcb: probed.probedPcb,
    };
    if (!ctx.hasEda) return ctx;
    if (
      doc &&
      !(doc.documentType === 3 || String(doc.documentType || '').toLowerCase().includes('pcb')) &&
      (
        doc.documentType === 1 ||
        doc.documentType === 2 ||
        String(doc.documentType || '').toLowerCase().includes('sch')
      )
    ) {
      captureActiveSchematicSheetPassive(
        ctx.projectUuid || state.projectUuid,
        ctx.projectName || state.projectName,
        doc
      );
    }
    const ctxPatch = {};
    if (ctx.projectUuid) ctxPatch.projectUuid = ctx.projectUuid;
    if (ctx.projectName) ctxPatch.projectName = ctx.projectName;
    if (ctx.documentUuid) ctxPatch.documentUuid = ctx.documentUuid;
    if (Object.keys(ctxPatch).length) resolveDeps().AppStore.patchBoard(ctxPatch);
    ensureSchematicTabObserver();
    return ctx;
  }

  async function refreshDocumentUuid(deps) {
    const d = resolveDeps(deps);
    if (!d.hasEda()) return d.state.documentUuid;
    try {
      if (eda.dmt_Pcb && typeof eda.dmt_Pcb.getCurrentPcbInfo === 'function') {
        const info = await eda.dmt_Pcb.getCurrentPcbInfo();
        if (info && typeof info.uuid === 'string' && info.uuid) {
          d.AppStore.patchBoard({ documentUuid: info.uuid });
          return d.state.documentUuid;
        }
      }
    } catch (_e) {
      // ignore
    }
    try {
      if (eda.dmt_SelectControl && typeof eda.dmt_SelectControl.getCurrentDocumentInfo === 'function') {
        const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
        if (doc && typeof doc.uuid === 'string' && doc.uuid) {
          d.AppStore.patchBoard({ documentUuid: doc.uuid });
          return d.state.documentUuid;
        }
      }
    } catch (_e2) {
      // ignore
    }
    return d.state.documentUuid;
  }

  async function invokeHostLocate(locatePayload) {
    if (
      typeof eprjphysTaskModule === 'undefined' ||
      !eprjphysTaskModule ||
      !eprjphysTaskModule.handlers ||
      typeof eprjphysTaskModule.handlers['/bridge/eprjphys/locate'] !== 'function'
    ) {
      return null;
    }
    const raw = await eprjphysTaskModule.handlers['/bridge/eprjphys/locate'](locatePayload || {});
    return unpackJsonEnvelope(raw, 'eprjphysLocateJson');
  }

  // Delegate schematic caching & host schematic harvesting to BridgeSchematicCache
  // (bridge_schematic_cache.js or CommonJS/Node require), with a compact fallback
  // for standalone VM harnesses that evaluate only bridge_client.js.
  const PROJECT_SCHEMATIC_CACHE_PREFIX = 'eprjphys.sch_cache.v1.';
  const MAX_LOCAL_SCH_CACHE_CHARS = 256 * 1024;
  const MAX_MEMORY_SCH_CACHE_ENTRIES = 8;
  const _fbSchCache = new Map();
  let _fbQueuedHarvest = null;
  let _lazySchCache = null;

  function _getBridgeSchematicCache() {
    if (typeof BridgeSchematicCache !== 'undefined' && BridgeSchematicCache) return BridgeSchematicCache;
    if (_lazySchCache) return _lazySchCache;
    if (typeof require === 'function') {
      try {
        // Keep this browser script global while supporting standalone Node harnesses.
        const loadCache = require;
        const mod = loadCache('./bridge_schematic_cache.js');
        const resolved = mod && typeof mod.saveProjectSchematicCache === 'function'
          ? mod
          : (typeof globalThis !== 'undefined' ? globalThis.BridgeSchematicCache : null);
        if (resolved && typeof resolved.saveProjectSchematicCache === 'function') {
          _lazySchCache = resolved;
          return resolved;
        }
      } catch (_eReq) { /* standalone VM without module loader */ }
    }
    return null;
  }

  function _schDeps() {
    return {
      state: typeof state !== 'undefined' ? state : null,
      hasEda: typeof hasEda === 'function' ? hasEda : () => false,
      getEda: () => (typeof eda !== 'undefined' ? eda : null),
      getTaskModule: () => (typeof eprjphysTaskModule !== 'undefined' ? eprjphysTaskModule : null),
      unpackJsonEnvelope,
      readEdaProjectContext,
      getWindow: () => (typeof window !== 'undefined' ? window : null),
    };
  }

  function _clearQueuedForcedSchematicHarvest() {
    _fbQueuedHarvest = null;
    _getBridgeSchematicCache()?.clearQueuedForcedSchematicHarvest?.();
  }

  function _consumeQueuedForcedSchematicHarvest(maxAgeMs) {
    const mod = _getBridgeSchematicCache();
    if (mod && typeof mod.consumeQueuedForcedSchematicHarvest === 'function') {
      return mod.consumeQueuedForcedSchematicHarvest(maxAgeMs, _schDeps());
    }
    const q = _fbQueuedHarvest;
    _fbQueuedHarvest = null;
    if (!q || Date.now() - q.ts >= (maxAgeMs || 8000)) return null;
    const curToken = (state && state.boardToken) || '';
    const curProj = String((state && state.projectUuid) || '');
    if (q.boardToken && curToken && q.boardToken !== curToken) return null;
    if (q.projectUuid && curProj && q.projectUuid !== curProj) return null;
    return q.result;
  }

  function _fbSchKey(projectUuid, projectName) {
    const raw = String(projectUuid || projectName || '').trim();
    return raw ? PROJECT_SCHEMATIC_CACHE_PREFIX + raw.replace(/[^A-Za-z0-9_.-]/g, '_').slice(0, 80) : '';
  }

  function _fbReadSch(key) {
    if (!key) return null;
    if (_fbSchCache.has(key)) return _fbSchCache.get(key);
    try {
      const raw = typeof window !== 'undefined' && window?.localStorage?.getItem(key);
      const parsed = raw ? JSON.parse(raw) : null;
      if (parsed && typeof parsed === 'object') {
        _fbSchCache.set(key, parsed);
        return parsed;
      }
    } catch (_e) { /* ignore */ }
    return null;
  }

  function saveProjectSchematicCache(projectUuid, projectName, record) {
    const mod = _getBridgeSchematicCache();
    if (mod) return mod.saveProjectSchematicCache(projectUuid, projectName, record, _schDeps());
    const key = _fbSchKey(projectUuid, projectName);
    if (!key || !record || typeof record !== 'object') return false;
    const prev = _fbReadSch(key) || { sheetsByUuid: {} };
    const next = {
      projectUuid: String(projectUuid || prev.projectUuid || ''),
      projectName: String(projectName || prev.projectName || ''),
      source: String(record.source || prev.source || 'local_storage_cache'),
      sheetNames: Array.isArray(record.sheetNames) && record.sheetNames.length ? record.sheetNames.slice() : (prev.sheetNames || []),
      eda_netlist: record.eda_netlist || prev.eda_netlist || null,
      sheetsByUuid: Object.assign({}, prev.sheetsByUuid || {}, record.sheetsByUuid || {}),
      updatedAtMs: Date.now(),
    };
    _fbSchCache.delete(key);
    _fbSchCache.set(key, next);
    while (_fbSchCache.size > MAX_MEMORY_SCH_CACHE_ENTRIES) _fbSchCache.delete(_fbSchCache.keys().next().value);
    try {
      const s = JSON.stringify(next);
      if (typeof window !== 'undefined' && window?.localStorage && s.length <= MAX_LOCAL_SCH_CACHE_CHARS) {
        window.localStorage.setItem(key, s);
        return true;
      }
    } catch (_e) { /* ignore */ }
    return false;
  }

  function loadProjectSchematicCache(projectUuid, projectName, expectedSheetNames) {
    const mod = _getBridgeSchematicCache();
    if (mod) return mod.loadProjectSchematicCache(projectUuid, projectName, expectedSheetNames, _schDeps());
    const keys = [_fbSchKey(projectUuid, projectName), projectUuid && projectName ? _fbSchKey('', projectName) : ''];
    for (const k of keys) {
      const rec = _fbReadSch(k);
      if (!rec) continue;
      if (rec.eda_netlist) {
        return {
          source: rec.source ? 'persistent_' + rec.source : 'persistent_schematic_cache',
          sheetNames: Array.isArray(rec.sheetNames) ? rec.sheetNames : [],
          eda_netlist: rec.eda_netlist,
        };
      }
    }
    return null;
  }

  function captureActiveSchematicSheetPassive(projectUuid, projectName, activeDocInfo) {
    _getBridgeSchematicCache()?.captureActiveSchematicSheetPassive?.(projectUuid, projectName, activeDocInfo, _schDeps());
  }

  function ensureSchematicTabObserver() {
    _getBridgeSchematicCache()?.ensureSchematicTabObserver?.(_schDeps());
  }

  async function harvestHostProjectSchematicForSignoff(opts) {
    const mod = _getBridgeSchematicCache();
    if (mod) return mod.harvestHostProjectSchematicForSignoff(opts, _schDeps());
    const o = opts && typeof opts === 'object' ? opts : {};
    const force = Boolean(o.force || o.forceRefresh);
    let pUuid = (state && state.projectUuid) || '';
    let pName = (state && state.projectName) || '';
    const finish = (payload, diag) => {
      const d = resolveDeps();
      if (d.state && typeof d.state === 'object') d.AppStore.patchEngine({ lastSchematicFetchDiag: diag || null });
      const out = { payload: payload || null, diag: diag || null };
      if (force) {
        _fbQueuedHarvest = {
          ts: Date.now(),
          boardToken: (state && state.boardToken) || '',
          projectUuid: String(pUuid || (state && state.projectUuid) || ''),
          result: out,
        };
      }
      return out;
    };
    const fallbackCache = (u, n, sheets, baseDiag) => {
      if (force && !o.allowCacheFallback) return null;
      const c = loadProjectSchematicCache(u, n, sheets);
      return c && c.eda_netlist ? finish(c.eda_netlist, Object.assign({}, baseDiag || {}, {
        source: c.source, reason_code: 'ok_from_persistent_cache', cache_fallback: true,
        sheet_names: c.sheetNames.length ? c.sheetNames : (sheets || []),
      })) : null;
    };
    if (typeof hasEda === 'function' && hasEda() && !pUuid && !pName) {
      try { const ctx = await readEdaProjectContext(); pUuid = ctx.projectUuid || pUuid; pName = ctx.projectName || pName; } catch (_e) {}
    }
    const readPinout = typeof hasEda === 'function' && hasEda() && typeof eprjphysTaskModule !== 'undefined'
      ? eprjphysTaskModule?.handlers?.['/bridge/eprjphys/read-project-pinout']
      : null;
    if (typeof readPinout === 'function') {
      try {
        const res = unpackJsonEnvelope(await readPinout({
          allowProjectExport: true, allowTabHarvest: true, forceRefresh: force, projectUuid: pUuid, projectName: pName,
        }), 'eprjphysPinoutJson');
        if (res && typeof res === 'object') {
          const rUuid = res.projectUuid || pUuid;
          const rName = res.projectName || pName;
          const sheets = (res.diag && Array.isArray(res.diag.sheet_names)) ? res.diag.sheet_names : (res.sheet_names || []);
          if (res.ok && res.eda_netlist) {
            saveProjectSchematicCache(rUuid, rName, { source: res.source || 'host_pinout', sheetNames: sheets, eda_netlist: res.eda_netlist });
            return finish(res.eda_netlist, res.diag || { source: res.source || 'host_pinout', reason_code: 'ok', sheet_names: sheets });
          }
          return fallbackCache(rUuid, rName, sheets, res.diag) || finish(null, res.diag || { reason_code: res.error || 'schematic_pinout_unavailable' });
        }
      } catch (err) {
        return fallbackCache(pUuid, pName) || finish(null, { reason_code: 'host_pinout_exception', detail: String(err?.message || err).slice(0, 200) });
      }
    }
    return fallbackCache(pUuid, pName) || finish(null, null);
  }

  function arrayBufferToBase64(buffer) {
    return _getClientBridgeProtocol().arrayBufferToBase64(buffer);
  }

  function exportedFileBytes(file) {
    return _getClientBridgeProtocol().exportedFileBytes(file);
  }

  async function fileOrBlobToBase64(fileLike) {
    const bytes = await exportedFileBytes(fileLike);
    if (typeof BoardLoadWorker !== 'undefined' && BoardLoadWorker && typeof BoardLoadWorker.encodeBase64 === 'function') {
      return BoardLoadWorker.encodeBase64(bytes);
    }
    return _getClientBridgeProtocol().arrayBufferToBase64(bytes);
  }

  async function parseHttpResponse(resp, opts) {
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
    const o = opts && typeof opts === 'object' ? opts : {};
    const signal = o.signal || null;
    const rawTimeout = Number(o.timeoutMs);
    const timeoutMs = Number.isFinite(rawTimeout) && rawTimeout > 0 ? rawTimeout : 0;

    function cancelResponseStreamSafe() {
      try {
        if (resp && resp.body && typeof resp.body.cancel === 'function') {
          Promise.resolve(resp.body.cancel()).catch(() => {});
        }
      } catch (_eCancel) {
        // Ignore stream cancellation errors
      }
    }

    function readBodyBounded(readFn) {
      if (signal && signal.aborted) {
        cancelResponseStreamSafe();
        const reason = signal.reason;
        if (reason instanceof Error) return Promise.reject(reason);
        return Promise.reject(Object.assign(new Error(typeof reason === 'string' && reason ? reason : '已取消'), {
          name: 'AbortError',
          cancelled: true,
        }));
      }
      if (!signal && !timeoutMs) {
        return Promise.resolve().then(readFn);
      }
      return new Promise((resolve, reject) => {
        let settled = false;
        let timer = null;
        const onAbort = () => {
          cancelResponseStreamSafe();
          const reason = signal ? signal.reason : null;
          const err = reason instanceof Error
            ? reason
            : Object.assign(new Error(typeof reason === 'string' && reason ? reason : '已取消'), {
                name: 'AbortError',
                cancelled: true,
              });
          finish(err);
        };
        function cleanup() {
          if (timer !== null) {
            clearTimeout(timer);
            timer = null;
          }
          if (signal && typeof signal.removeEventListener === 'function') {
            signal.removeEventListener('abort', onAbort);
          }
        }
        function finish(err, value) {
          if (settled) return;
          settled = true;
          cleanup();
          if (err) reject(err);
          else resolve(value);
        }
        if (signal && typeof signal.addEventListener === 'function') {
          signal.addEventListener('abort', onAbort, { once: true });
          if (signal.aborted) {
            onAbort();
            return;
          }
        }
        if (timeoutMs > 0) {
          timer = setTimeout(() => {
            cancelResponseStreamSafe();
            finish(Object.assign(new Error('读取响应体超时 (' + timeoutMs + ' ms)'), {
              name: 'TimeoutError',
              code: 'TIMEOUT',
              timedOut: true,
            }));
          }, timeoutMs);
        }
        let bodyPromise;
        try {
          bodyPromise = Promise.resolve(readFn());
        } catch (syncErr) {
          finish(syncErr);
          return;
        }
        bodyPromise.then(
          (val) => finish(null, val),
          (err) => finish(err),
        );
      });
    }

    if (typeof resp.text === 'function') {
      const text = await readBodyBounded(() => resp.text());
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
      return await readBodyBounded(() => resp.json());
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
    if (typeof resp.body === 'string') {
      if (!resp.body.trim()) {
        return null;
      }
      try {
        return JSON.parse(resp.body);
      } catch (_e) {
        throw new Error('求解器引擎返回非 JSON 内容: ' + resp.body.slice(0, 140));
      }
    }
    if (typeof resp === 'object') {
      return resp;
    }
    throw new Error('无法解析求解器引擎响应');
  }

  // All workspace reads and solves use the same feedback and timeout policy.
  // Control traffic (polls, cancellation, health) keeps its short deadlines.
  const workspaceTasks = {
    'board/thermal': '器件热分析',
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
    'report/physics': '生成物理分析报告',
    'vcs/status': '读取工程状态', 'vcs/log': '读取版本记录', 'vcs/ledger': '读取实验记录',
    'vcs/diff': '比较工程版本', 'vcs/visual-diff': '生成可视化对比',
    'vcs/branches': '工程分支', 'vcs/tags': '版本标签', 'vcs/locks': '工程锁',
    'ci/manifest/read': '读取签核配置',
  };
  function checkEngineAdmission(path) {
    if (state.thermalUnavailableReason && path.split('?')[0] === '/api/v1/board/thermal') {
      throw Object.assign(new Error(state.thermalUnavailableReason), {
        error_code: 'FEATURE_UNAVAILABLE', user_message: state.thermalUnavailableReason, level: 'warn',
      });
    }
    if (!state.engineBlockReason || path.startsWith('/api/v1/ci/progress?') ||
        /^\/(?:health|status|control\/(?:stop|drain|upgrade)|api\/v1\/(?:jobs\/(?:list|cancel|progress(?:\/cancel)?)|lifecycle\/(?:register|heartbeat|release)|sessions\/(?:disconnect|complete)))(?:$|[?])/.test(path)) return;
    throw Object.assign(new Error(state.engineBlockReason), {
      error_code: 'ENGINE_UNAVAILABLE', user_message: state.engineBlockReason, level: 'warn',
    });
  }

  function isBridgeRequestOptionsBag(opts) {
    return Boolean(
      opts &&
      typeof opts === 'object' &&
      ('headers' in opts ||
        'timeoutMs' in opts ||
        'signal' in opts ||
        'baseUrl' in opts ||
        'healthProbe' in opts ||
        'allowSoftErrorCodes' in opts ||
        '_retriedAfterEngineSwitch' in opts ||
        '_retriedBoardReplay' in opts ||
        '_fromWorkspaceTask' in opts)
    );
  }

  function normalizeBridgeOptions(options) {
    if (!options || typeof options !== 'object') return {};
    return isBridgeRequestOptionsBag(options) ? Object.assign({}, options) : { headers: options };
  }

  function isRecoverableEngineSwitchError(err, path, method) {
    if (!err || err.cancelled || err.canceled || err.name === 'AbortError' || err.name === 'TimeoutError') {
      return false;
    }
    const code = String(err.error_code || err.code || '');
    if (code === 'DAEMON_ABI_MISMATCH' || code === 'DAEMON_DRAINING' || code === 'DAEMON_INSTANCE_CHANGED') {
      return true;
    }
    const switching = typeof EngineController !== 'undefined' &&
      EngineController &&
      typeof EngineController.isSwitching === 'function' &&
      EngineController.isSwitching();
    if (!switching) return false;
    const isReadOrSolve = String(method || 'GET').toUpperCase() === 'GET' ||
      Boolean(workspaceTasks[path.split('?')[0].slice('/api/v1/'.length)]);
    return isReadOrSolve && (!err.httpStatus || code === 'CONNECTION_FAILED');
  }

  function extractRequestBoardToken(path, bodyObj) {
    if (bodyObj && typeof bodyObj === 'object' && typeof bodyObj.board_token === 'string' && bodyObj.board_token) {
      return bodyObj.board_token;
    }
    const qIdx = path.indexOf('?');
    if (qIdx >= 0) {
      try {
        const params = new URLSearchParams(path.slice(qIdx + 1));
        const qTok = params.get('board_token');
        if (qTok) return qTok;
      } catch (_) {}
    }
    return '';
  }

  function rewriteRequestBoardToken(path, bodyObj, nextToken) {
    let nextPath = path;
    let nextBody = bodyObj;
    if (bodyObj && typeof bodyObj === 'object' && typeof bodyObj.board_token === 'string' && bodyObj.board_token) {
      nextBody = Object.assign({}, bodyObj, { board_token: nextToken });
    }
    const qIdx = path.indexOf('?');
    if (qIdx >= 0) {
      try {
        const params = new URLSearchParams(path.slice(qIdx + 1));
        if (params.has('board_token')) {
          params.set('board_token', nextToken);
          nextPath = path.slice(0, qIdx) + '?' + params.toString();
        }
      } catch (_) {}
    }
    return { path: nextPath, bodyObj: nextBody };
  }

  async function replaySealedBoardUploadOnce(staleToken, signal) {
    if (
      !staleToken ||
      state.requireManualBoardRead ||
      state.boardDirty
    ) {
      return null;
    }
    if (state.boardToken && state.boardToken !== staleToken) {
      return state.boardToken;
    }
    if (boardReplayInFlight) {
      return boardReplayInFlight;
    }
    const origin = getValidatedBridgeBase();
    const canReplaySealed = Boolean(
      state.lastUpload?.sealed &&
      state.lastUpload.origin === origin &&
      typeof VaultSecurity !== 'undefined' &&
      typeof VaultSecurity.openUpload === 'function' &&
      typeof inspectBoardBase64 === 'function'
    );
    const canFallbackInspect = Boolean(
      typeof hasEda === 'function' &&
      hasEda() &&
      typeof handleReadCurrentPcb === 'function' &&
      !state.txRunning
    );
    if (!canReplaySealed && !canFallbackInspect) {
      return null;
    }
    const reqGen = state.bridgeGeneration;
    boardReplayInFlight = (async () => {
      if (canReplaySealed) {
        const recovered = await VaultSecurity.openUpload();
        if (recovered && recovered.origin === origin && reqGen === state.bridgeGeneration &&
            !state.requireManualBoardRead && !state.boardDirty) {
          try {
            const restored = await inspectBoardBase64(recovered.filename, recovered.base64, {
              silent: true,
              keepAnalysis: true,
              replayingUpload: true,
              origin,
              keepGen: true,
              sample: recovered.sample,
              identity: recovered.identity,
              signal,
            });
            if (restored?.board_token && restored.board_token === state.boardToken) {
              return restored.board_token;
            }
          } finally {
            recovered.base64 = null;
          }
        }
      }
      if (canFallbackInspect && reqGen === state.bridgeGeneration &&
          !state.requireManualBoardRead && !state.txRunning) {
        if (staleToken === state.boardToken && typeof markCanvasDirty === 'function') {
          markCanvasDirty();
        }
        const reuploaded = await handleReadCurrentPcb({
          auto: true,
          silent: true,
          forceRefresh: true,
          keepAnalysis: true,
          keepGen: true,
          autoAnalyze: false,
        });
        if (reuploaded?.board_token && reuploaded.board_token === state.boardToken) {
          return reuploaded.board_token;
        }
      }
      return null;
    })().finally(() => {
      boardReplayInFlight = null;
    });
    return boardReplayInFlight;
  }

  async function bridgeRequest(path, method, bodyObj, options) {
    checkEngineAdmission(path);
    const cleanPath = path.split('?')[0];
    const task = workspaceTasks[cleanPath.slice('/api/v1/'.length)];
    const normOpts = normalizeBridgeOptions(options);
    const usedToken = extractRequestBoardToken(path, bodyObj);
    if (!task) {
      try {
        return await sendBridgeRequest(path, method, bodyObj, normOpts);
      } catch (err) {
        if (
          cleanPath !== '/api/v1/inspect' &&
          usedToken &&
          usedToken === state.boardToken &&
          (err?.error_code === 'BOARD_TOKEN_NOT_FOUND' || err?.error_type === 'BoardTokenNotFoundError') &&
          typeof markCanvasDirty === 'function'
        ) {
          markCanvasDirty();
        }
        throw err;
      }
    }
    const guard = typeof PerformanceGuard !== 'undefined' ? PerformanceGuard : null;
    const performanceMode = bodyObj?.performance_mode ?? (state.perfModeEnabled ||
      (guard?.prefersPerformance && guard.prefersPerformance(guard.assessLargeProject())));
    let end = typeof EngineController !== 'undefined' && EngineController.trackRequest?.(task, performanceMode);
    let switchRecoveryErr = null;
    let boardReplayNeeded = false;
    try {
      if (performanceMode && guard) {
        if (bodyObj && method === 'POST') bodyObj = guard.applyPayload({ ...bodyObj }, {
          performanceMode, budgetRatio: bodyObj.resource_budget_ratio,
        });
        options = guard.mergeRequestOptions(normOpts, { performanceMode });
      } else {
        options = normOpts;
      }
      if (
        method === 'POST' &&
        cleanPath === '/api/v1/ci/run' &&
        bodyObj &&
        typeof bodyObj === 'object'
      ) {
        const existingOverrides =
          bodyObj.rule_overrides && typeof bodyObj.rule_overrides === 'object'
            ? bodyObj.rule_overrides
            : null;
        const alreadyInjected =
          existingOverrides &&
          ('_host_schematic' in existingOverrides || '_schematic_fetch_diag' in existingOverrides);
        if (!alreadyInjected) {
          const harvestGen = state.bridgeGeneration;
          const forceReq = Boolean(
            bodyObj.force_schematic_refresh ||
              (existingOverrides && existingOverrides._force_schematic_refresh),
          );
          let schHarvest = null;
          if (!forceReq) {
            schHarvest = _consumeQueuedForcedSchematicHarvest(8000);
          } else {
            _clearQueuedForcedSchematicHarvest();
          }
          if (!schHarvest) {
            schHarvest = await harvestHostProjectSchematicForSignoff({ force: forceReq });
          }
          if (harvestGen !== state.bridgeGeneration) {
            throw Object.assign(new Error('已取消'), { name: 'AbortError', cancelled: true });
          }
          const cleanedBody = Object.assign({}, bodyObj);
          delete cleanedBody.force_schematic_refresh;
          const nextOverrides = Object.assign({}, existingOverrides || {});
          delete nextOverrides._force_schematic_refresh;
          if (schHarvest && (schHarvest.payload || schHarvest.diag)) {
            if (schHarvest.payload) nextOverrides._host_schematic = schHarvest.payload;
            if (schHarvest.diag) nextOverrides._schematic_fetch_diag = schHarvest.diag;
            cleanedBody.rule_overrides = nextOverrides;
            bodyObj = cleanedBody;
          } else if (forceReq) {
            if (Object.keys(nextOverrides).length > 0) cleanedBody.rule_overrides = nextOverrides;
            else delete cleanedBody.rule_overrides;
            bodyObj = cleanedBody;
          }
        }
      }
      return await sendBridgeRequest(path, method, bodyObj, Object.assign({}, options, { _fromWorkspaceTask: true }));
    } catch (err) {
      if (
        !normOpts._retriedAfterEngineSwitch &&
        typeof EngineController !== 'undefined' &&
        typeof EngineController?.recoverAndWaitForReady === 'function' &&
        isRecoverableEngineSwitchError(err, path, method)
      ) {
        switchRecoveryErr = err;
      } else if (
        !normOpts._retriedBoardReplay &&
        cleanPath !== '/api/v1/inspect' &&
        usedToken &&
        (err?.error_code === 'BOARD_TOKEN_NOT_FOUND' || err?.error_type === 'BoardTokenNotFoundError')
      ) {
        boardReplayNeeded = true;
      } else {
        throw err;
      }
    } finally {
      if (end) {
        end();
        end = null;
      }
    }

    if (switchRecoveryErr) {
      await EngineController.recoverAndWaitForReady({
        errorCode: switchRecoveryErr.error_code || switchRecoveryErr.code || '',
        error: switchRecoveryErr,
        signal: normOpts.signal,
      });
      return bridgeRequest(path, method, bodyObj, Object.assign({}, normOpts, { _retriedAfterEngineSwitch: true }));
    }

    if (boardReplayNeeded) {
      const nextTok = await replaySealedBoardUploadOnce(usedToken, normOpts.signal);
      if (nextTok) {
        const rewritten = rewriteRequestBoardToken(path, bodyObj, nextTok);
        return bridgeRequest(
          rewritten.path,
          method,
          rewritten.bodyObj,
          Object.assign({}, normOpts, { _retriedBoardReplay: true }),
        );
      }
      if (usedToken && usedToken === state.boardToken && typeof markCanvasDirty === 'function') {
        markCanvasDirty();
      }
    }
    throw Object.assign(new Error('当前板卡缓存已失效，请重新读取 PCB。'), {
      error_code: 'BOARD_TOKEN_NOT_FOUND',
    });
  }

  let solveRequestSequence = 0;

  async function sendBridgeRequest(path, method, bodyObj, options) {
    checkEngineAdmission(path);
    const opts = normalizeBridgeOptions(options);
    const baseUrl = (opts.baseUrl && parseEngineEndpointUrl(opts.baseUrl)) || getValidatedBridgeBase();
    const requestGeneration = state.bridgeGeneration;
    const url = baseUrl + path;
    const controlPost = /^\/control\/(?:stop|drain|upgrade)(?:$|[?])/.test(path);
    const ciPoll = path.startsWith('/api/v1/ci/progress?');
    const control = controlPost || ciPoll || /^\/(health|status|api\/v1\/(jobs|lifecycle|sessions)\/|api\/v1\/gnd-return\/frame(?:$|[/?]))/.test(path);
    if (
      !control &&
      !state.connected &&
      baseUrl === getValidatedBridgeBase() &&
      typeof EngineController !== 'undefined' &&
      typeof EngineController?.isSwitching === 'function' &&
      EngineController.isSwitching() &&
      typeof EngineController.waitForReady === 'function'
    ) {
      await EngineController.waitForReady({ timeoutMs: 25000, signal: opts.signal });
    }
    if (!control && !state.connected && /^\/api\/v1\/(vcs|ci|patch|analyze|inspect|what-if)/.test(path)) {
      /** @type {BridgeRequestError} */
      const err = new Error('引擎未连接，请启动服务或检查引擎地址。');
      err.code = 'CONNECTION_FAILED';
      err.user_title = '引擎未连接';
      err.user_message = '请启动服务，或在设置中检查引擎地址。';
      err.level = 'warn';
      err.copyCommand = engineSetupCommands(baseUrl)?.start;
      throw err;
    }
    const docUuid = control
      ? (bodyObj && typeof bodyObj === 'object' && typeof bodyObj.document_uuid === 'string' && bodyObj.document_uuid
          ? bodyObj.document_uuid
          : null)
      : await refreshDocumentUuid();
    const signal = opts.signal;
    function cancellationError() {
      if (signal?.reason?.name === 'TimeoutError') return signal.reason;
      const reason = signal?.reason?.message || (typeof signal?.reason === 'string' ? signal.reason : '');
      return Object.assign(new Error(reason || '已取消'), { name: 'AbortError', cancelled: true });
    }
    if (signal?.aborted || requestGeneration !== state.bridgeGeneration) throw cancellationError();
    checkEngineAdmission(path);
    const extraHeaders = opts.headers || {};
    const headers = Object.assign(
      opts.healthProbe ? {} : {
        'X-EprjPhys-Client-Id': CLIENT_ID,
        'X-EprjPhys-Build-Stamp': BUILD_STAMP,
      },
      extraHeaders || {}
    );
    // This header belongs to the transport, including legacy options passed as a header map.
    // Loopback uses the engine's OS-user vault; remote engines get only their own derived key.
    for (const name of Object.keys(headers)) {
      const lowerName = name.toLowerCase();
      if (lowerName === 'x-eprjphys-vault-key' || lowerName === 'x-eprjphys-bridge-token') {
        delete headers[name];
      }
    }
    ensureBridgeTokenBusSubscription();
    if (isLoopbackEndpointUrl(baseUrl)) {
      let bridgeToken = getBridgeSessionToken(baseUrl);
      if (!bridgeToken && isNullBrowserOrigin()) {
        bridgeToken = await ensureLoopbackBridgeSessionToken(baseUrl);
        if (signal?.aborted || requestGeneration !== state.bridgeGeneration) throw cancellationError();
      }
      if (bridgeToken) {
        headers[BRIDGE_TOKEN_HEADER_NAME] = bridgeToken;
      }
    }
    if ((!control || ciPoll) && state.engineInstanceId && baseUrl === getValidatedBridgeBase()) {
      headers['X-EprjPhys-Instance-Id'] = state.engineInstanceId;
    }
    if (!opts.healthProbe && !isLoopbackEndpointUrl(baseUrl)) {
      headers["X-EprjPhys-Vault-Key"] = await VaultSecurity.getVaultKeyForOrigin(baseUrl);
      if (signal?.aborted || requestGeneration !== state.bridgeGeneration) throw cancellationError();
    }
    // The host URL transport has no AbortSignal. Closing a fetch connection
    // also leaves the server computing until its next cancellation check.
    const cancellableSolve = method === 'POST' && isLoopbackEndpointUrl(baseUrl) &&
      /^\/api\/v1\/(?:analyze|board\/thermal|integrity|gnd-return\/(?:scan|identify)|gate\/collision|vcs\/diff)(?:$|[?])/.test(path);
    const requestId = cancellableSolve
      ? 'solve-' + Date.now().toString(36) + '-' + (++solveRequestSequence).toString(36)
      : null;
    if (requestId) headers['X-Request-Id'] = requestId;
    const requestDoc = ciPoll ? state.loadedDocumentUuid : docUuid;
    if (requestDoc) {
      headers['X-EprjPhys-Document-Uuid'] = requestDoc;
    }
    const defaultTimeoutMs = Math.max(
      15000,
      Math.min(600000, (Number(state && state.bridgeTimeoutSec) || 120) * 1000)
    );
    const rawOptTimeout = Number(opts.timeoutMs);
    const timeoutMs = Number.isFinite(rawOptTimeout) && rawOptTimeout > 0
      ? rawOptTimeout
      : (path === '/health' ? 10000 : defaultTimeoutMs);
    let payload;
    if (bodyObj !== undefined && bodyObj !== null) {
      headers['Content-Type'] = 'application/json';
      payload = JSON.stringify(bodyObj);
    }

    if (signal?.aborted || requestGeneration !== state.bridgeGeneration) throw cancellationError();
    const controller = new AbortController();
    let timerId = null;
    let onCancel = null;
    let resp;
    let rawData;
    try {
      const interrupted = new Promise((_resolve, reject) => {
        let settled = false;
        function stop(timeout) {
          if (settled) return;
          settled = true;
          if (timerId !== null) {
            clearTimeout(timerId);
            timerId = null;
          }
          const error = timeout
            ? Object.assign(new Error('请求超时 (' + timeoutMs + ' ms)'), {
                name: 'TimeoutError',
                code: 'TIMEOUT',
                timedOut: true,
              })
            : cancellationError();
          try {
            controller.abort(error);
          } catch (_eAbort) {
            try { controller.abort(); } catch (_eAbort2) { /* ignore */ }
          }
          if (requestId) {
            // Independent signal and original endpoint, even during a reconnect.
            sendBridgeRequest('/api/v1/jobs/cancel', 'POST', { request_id: requestId },
              { baseUrl, timeoutMs: 3000 }).catch(() => {});
          }
          reject(error);
        }
        onCancel = () => stop(false);
        pendingBridgeCancels.add(onCancel);
        if (!control) pendingBridgeWork.add(onCancel);
        if (signal && typeof signal.addEventListener === 'function') {
          signal.addEventListener('abort', onCancel, { once: true });
          if (signal.aborted) {
            stop(false);
            return;
          }
        }
        timerId = setTimeout(() => stop(true), timeoutMs);
      });
      interrupted.catch(() => {});
      const hasEdaClientUrl = Boolean(
        hasEda() && eda.sys_ClientUrl && typeof eda.sys_ClientUrl.request === 'function'
      );
      const hasNativeFetch = typeof window !== 'undefined' && typeof window.fetch === 'function';
      const fallbackUntil = loopbackFetchFallbackUntil.get(baseUrl) || 0;
      const preferLoopbackFetch = Boolean(
        hasNativeFetch &&
        isLoopbackEndpointUrl(baseUrl) &&
        (!hasEdaClientUrl || fallbackUntil <= Date.now())
      );

      async function executeTransport() {
        // Browser POSTs carry Origin and are intentionally rejected by /control/*.
        if (controlPost && hasEdaClientUrl && isLoopbackEndpointUrl(baseUrl)) {
          return eda.sys_ClientUrl.request(url, method, payload, { headers });
        }
        /** @type {RequestInit} */
        const fetchOpts = {
          method,
          headers,
          cache: 'no-store',
          redirect: 'error',
          credentials: opts.healthProbe ? 'omit' : 'same-origin',
          body: payload,
          signal: controller.signal,
        };
        if (preferLoopbackFetch) {
          try {
            const fetchResp = await window.fetch(url, fetchOpts);
            if (!opts.healthProbe && fallbackUntil && requestGeneration === state.bridgeGeneration && baseUrl === activeBridgeOrigin) {
              loopbackFetchFallbackUntil.delete(baseUrl);
            }
            return fetchResp;
          } catch (fetchErr) {
            const isAbort = Boolean(
              controller.signal.aborted ||
              signal?.aborted ||
              requestGeneration !== state.bridgeGeneration ||
              (fetchErr && (fetchErr.name === 'AbortError' || fetchErr.name === 'TimeoutError'))
            );
            const isFetchTransportError = Boolean(
              fetchErr && (
                fetchErr.name === 'TypeError' ||
                fetchErr instanceof TypeError ||
                /failed to fetch|load failed|networkerror|cors|private network/i.test(String(fetchErr.message || fetchErr))
              )
            );
            if (!isAbort && hasEdaClientUrl && isFetchTransportError) {
              const edaResp = await eda.sys_ClientUrl.request(url, method, payload, { headers });
              if (!opts.healthProbe && requestGeneration === state.bridgeGeneration && baseUrl === activeBridgeOrigin) {
                loopbackFetchFallbackUntil.set(baseUrl, Date.now() + LOOPBACK_FETCH_FALLBACK_TTL_MS);
              }
              return edaResp;
            }
            throw fetchErr;
          }
        }
        if (hasEdaClientUrl) {
          return await eda.sys_ClientUrl.request(url, method, payload, { headers });
        }
        return await window.fetch(url, fetchOpts);
      }

      const transportPromise = executeTransport();
      transportPromise.catch(() => {});
      resp = await Promise.race([transportPromise, interrupted]);
      if (requestGeneration !== state.bridgeGeneration) throw cancellationError();
      const parsePromise = parseHttpResponse(resp, { signal: controller.signal });
      parsePromise.catch(() => {});
      rawData = await Promise.race([parsePromise, interrupted]);
    } catch (err) {
      if (controller.signal.aborted && controller.signal.reason?.name === 'TimeoutError') {
        throw controller.signal.reason;
      }
      if (resp?.status >= 400 && err && typeof err === 'object') {
        throw Object.assign(new Error(err.message), { httpStatus: resp.status, name: err.name });
      }
      throw err;
    } finally {
      if (timerId !== null) {
        clearTimeout(timerId);
        timerId = null;
      }
      if (typeof onCancel === 'function') {
        pendingBridgeCancels.delete(onCancel);
        pendingBridgeWork.delete(onCancel);
        if (signal && typeof signal.removeEventListener === 'function') {
          signal.removeEventListener('abort', onCancel);
        }
      }
    }
    if (requestGeneration !== state.bridgeGeneration) throw cancellationError();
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
    if (
      data &&
      typeof data === 'object' &&
      typeof data.bridge_session_token === 'string' &&
      data.bridge_session_token.trim() &&
      isLoopbackEndpointUrl(baseUrl)
    ) {
      setBridgeSessionToken(baseUrl, data.bridge_session_token);
    }
    const httpBad = resp && ((typeof resp.ok === 'boolean' && !resp.ok) || (typeof resp.status === 'number' && resp.status >= 400));
    if (
      httpBad &&
      resp?.status === 403 &&
      data &&
      typeof data === 'object' &&
      data.error_code === 'ORIGIN_FORBIDDEN' &&
      !opts._retriedBridgeToken &&
      isLoopbackEndpointUrl(baseUrl) &&
      requestGeneration === state.bridgeGeneration
    ) {
      const refreshedToken = await ensureLoopbackBridgeSessionToken(baseUrl, { forceRefresh: true });
      if (signal?.aborted || requestGeneration !== state.bridgeGeneration) throw cancellationError();
      if (refreshedToken) {
        return sendBridgeRequest(path, method, bodyObj, Object.assign({}, opts, { _retriedBridgeToken: true }));
      }
    }
    const softAllowed = !httpBad && data && typeof data === 'object' && data.ok === false &&
      Array.isArray(opts.allowSoftErrorCodes) && (
        (data.error_code && opts.allowSoftErrorCodes.includes(data.error_code)) ||
        (data.rebuild_required === true && opts.allowSoftErrorCodes.includes('REBUILD_REQUIRED'))
      );
    if (httpBad || !data || (data.ok === false && !softAllowed)) {
      const errObj = data && data.error && typeof data.error === 'object' ? data.error : null;
      const errStr = data && typeof data.error === 'string' ? data.error : '';
      const errMsg =
        (data && data.user_message) ||
        (errObj && errObj.message) ||
        errStr ||
        ('请求失败 (HTTP ' + ((resp && resp.status) || 'ERR') + ')');
      /** @type {BridgeRequestError} */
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
        err.raw_technical_detail = data.technical_detail
          ? truncateErrorText(data.technical_detail, MAX_DIAGNOSTIC_DETAIL_CHARS)
          : (errObj && errObj.details ? safeJsonSnippet(errObj.details, MAX_DIAGNOSTIC_DETAIL_CHARS) : '');
        err.error_details = (errObj && errObj.details) || data.details || null;
        err.recoverable = Boolean(data.recoverable);
      }
      err.httpStatus = resp && resp.status;
      if (
        !control &&
        !opts._fromWorkspaceTask &&
        !opts._retriedAfterEngineSwitch &&
        requestGeneration === state.bridgeGeneration &&
        baseUrl === getValidatedBridgeBase() &&
        typeof EngineController !== 'undefined' &&
        typeof EngineController?.recoverAndWaitForReady === 'function' &&
        isRecoverableEngineSwitchError(err, path, method)
      ) {
        await EngineController.recoverAndWaitForReady({
          errorCode: err.error_code || err.code || '',
          error: err,
          signal,
        });
        return sendBridgeRequest(path, method, bodyObj, Object.assign({}, opts, { _retriedAfterEngineSwitch: true }));
      }
      if (
        !opts.healthProbe &&
        (err.error_code === 'DAEMON_INSTANCE_CHANGED' || err.error_code === 'DAEMON_ABI_MISMATCH') &&
        requestGeneration === state.bridgeGeneration &&
        typeof EngineController !== 'undefined'
      ) {
        EngineController.retryNow();
      }
      throw err;
    }
    return data;
  }

  function updateServerCacheInfo(data, expectedGen) {
    if (expectedGen !== undefined && expectedGen !== state.bridgeGeneration) return;
    const infoEl = $('serverCacheInfo');
    if (!infoEl || !data || typeof data !== 'object') return;
    if (data.cached_boards == null && data.cached_analyses == null) return;
    const b = data.cached_boards != null ? data.cached_boards : 0;
    const a = data.cached_analyses != null ? data.cached_analyses : 0;
    infoEl.textContent = '缓存: ' + b + ' 工程 / ' + a + ' 结果';
  }

  function setConnStatus(ok, text, healthData, latencyMs, expectedGen, deps) {
    const d = resolveDeps(deps);
    if (expectedGen !== undefined && expectedGen !== d.state.bridgeGeneration) return;
    const wasConnected = Boolean(d.state.connected);
    const enginePatch = { connected: Boolean(ok) };
    if (ok) clearRecoveredBanner('engine');
    if (ok && healthData && typeof healthData === 'object') {
      if (typeof healthData.version === 'string' && healthData.version.trim()) {
        const trimmedVer = healthData.version.trim();
        enginePatch.engineVersion = trimmedVer;
        enginePatch.engineDisplayVersion = d.formatRunningEngineVersion
          ? (d.formatRunningEngineVersion(healthData) || trimmedVer)
          : trimmedVer;
      }
      if (typeof healthData.install_kind === 'string') {
        enginePatch.engineInstallKind = healthData.install_kind.trim();
      }
    }
    d.AppStore.patchEngine(enginePatch);
    d.renderBuildTrustUi?.();
    const pill = d.$('connPill');
    const mismatch = ok && d.engineVersionMismatch &&
      d.engineVersionMismatch(healthData?.version || d.state.engineVersion);
    if (pill) {
      const cleanVer = ok && (
        (d.formatRunningEngineVersion
          ? d.formatRunningEngineVersion(healthData || d.state.engineDisplayVersion || d.state.engineVersion)
          : '') || d.state.engineDisplayVersion
      );
      const displayLabel = mismatch
        ? '版本不匹配'
        : (ok && (!text || text === '就绪') && cleanVer ? ('引擎 v' + cleanVer) : text);
      pill.className = 'pill ' + (mismatch ? 'warn' : ok ? 'ok' : 'err');
      pill.textContent = displayLabel;
    }
    const infoEl = d.$('serverCacheInfo');
    if (infoEl) {
      if (ok && healthData) {
        updateServerCacheInfo(healthData, expectedGen);
      } else if (!ok) {
        infoEl.textContent = '';
      }
    }
    if (d.state.connected && (!wasConnected || (d.EpWatermark && typeof d.EpWatermark.hasSpec === 'function' && !d.EpWatermark.hasSpec()))) {
      d.EpTelemetry?.syncWithBridge?.();
    }
    if (d.EpTelemetry && typeof d.EpTelemetry.track === 'function') {
      if (d.state.connected && !wasConnected) {
        const props = { has_eda: Boolean(d.hasEda()) };
        if (healthData && typeof healthData.version === 'string') props.engine_version = healthData.version.slice(0, 32);
        if (healthData && typeof healthData.build_channel === 'string') props.build_channel = healthData.build_channel.slice(0, 24);
        if (typeof d.EpTelemetry.detectHostEdaVersion === 'function') {
          const hostVer = d.EpTelemetry.detectHostEdaVersion();
          if (hostVer) props.host_eda_version = hostVer;
        }
        if (Number.isFinite(Number(latencyMs)) && Number(latencyMs) >= 0 && typeof d.EpTelemetry.bucketLatencyMs === 'function') {
          props.handshake_latency_bucket = d.EpTelemetry.bucketLatencyMs(Number(latencyMs));
        }
        d.EpTelemetry.track('bridge.connected', props, { status: 'ok', duration_ms: Number.isFinite(Number(latencyMs)) ? Number(latencyMs) : undefined });
      } else if (!d.state.connected && wasConnected) {
        d.EpTelemetry.track('bridge.disconnected', {}, { status: 'error' });
      }
    }
    d.Bus?.emit?.('conn:status', { connected: d.state.connected, wasConnected });
    if (!d.state.analysis) {
      d.renderRightPane?.();
      d.refreshPhysicsCanvasGuide?.();
    }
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
          : (state.intentDirty ? '手动编辑' : '自动识别');
      srcPill.textContent = label;
      srcPill.className = 'badge ' + (state.intentSource === 'file' ? 'ok' : (state.intentDirty || state.intentSource === 'memory' ? 'warn' : 'info'));
    }
    if (typeof PhysicsReadiness !== 'undefined' && PhysicsReadiness && typeof PhysicsReadiness.updateToggleUi === 'function') {
      PhysicsReadiness.updateToggleUi();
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
    if (state.boardDirty && !state.txRunning && typeof markStitchStale === 'function') {
      markStitchStale();
    } else if (typeof syncStitchActions === 'function') {
      syncStitchActions();
    }
    const tag = $('dirtyTag');
    if (tag) {
      tag.classList.toggle('show', Boolean(state.boardDirty));
    }
    renderKpis();
    AppStore.refresh();
  }

  function setControlsLocked(locked) {
    const ids = /** @type {const} */ ([
      'btnLocalFile', 'btnAnalyze', 'btnScanRails',
      'railSelect', 'inputVoltage', 'inputCurrent', 'dxSelect', 'chkCoupled',
      'chkLoopGnd', 'chkRoiZoom', 'btnLoadIntent', 'btnSaveIntent', 'btnResetIntent',
    ]);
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

    return {
      resolveDeps, resetDeps,
      warnedRemoteAutoUploadOrigins, setBridgeSessionToken, getBridgeSessionToken, clearBridgeSessionToken,
      hasPendingBridgeWork, clearEngineBoardState, syncDaemonLogHint, syncBridgeUrlInputDisplay,
      makeInvalidBridgeUrlError, adoptLoopbackOrigin, initBridgeUrl, getValidatedBridgeBase,
      needsRemoteBridgeConfirmation, confirmAndApplyBridgeUrl, probeBridgeHealth, copyTextToClipboard,
      prepareWatermarkedDownload, MAX_ERROR_MESSAGE_CHARS, MAX_ERROR_DETAIL_CHARS, MAX_DIAGNOSTIC_DETAIL_CHARS,
      TRANSIENT_RETRY_ERROR_CODES, sanitizeDiagnosticText, buildSanitizedDiagnosticReport,
      DIAGNOSTIC_ISSUE_URL, MAX_ISSUE_URL_CHARS, buildSanitizedDiagnosticBundle,
      buildDiagnosticIssueUrl, openExternalIssueUrl, exportDiagnosticBundle, truncateErrorText,
      showBanner, clearRecoveredBanner, hideBanner, normalizeError, showErrorBanner,
      packJsonEnvelope, unpackJsonEnvelope, readEdaProjectContext, refreshDocumentUuid, invokeHostLocate,
      PROJECT_SCHEMATIC_CACHE_PREFIX, MAX_LOCAL_SCH_CACHE_CHARS, MAX_MEMORY_SCH_CACHE_ENTRIES,
      saveProjectSchematicCache, loadProjectSchematicCache, captureActiveSchematicSheetPassive,
      ensureSchematicTabObserver, harvestHostProjectSchematicForSignoff,
      arrayBufferToBase64, exportedFileBytes, fileOrBlobToBase64, parseHttpResponse, workspaceTasks,
      bridgeRequest, updateServerCacheInfo, setConnStatus, updateAdvButtonLabel,
      updateIntentToggleLabel, updateCachePill, updateDirtyUi, setControlsLocked,
    };
  })();

  var {
    warnedRemoteAutoUploadOrigins, setBridgeSessionToken, getBridgeSessionToken, clearBridgeSessionToken,
    hasPendingBridgeWork, clearEngineBoardState, syncDaemonLogHint, syncBridgeUrlInputDisplay,
    makeInvalidBridgeUrlError, adoptLoopbackOrigin, initBridgeUrl, getValidatedBridgeBase,
    needsRemoteBridgeConfirmation, confirmAndApplyBridgeUrl, probeBridgeHealth, copyTextToClipboard,
    prepareWatermarkedDownload, MAX_ERROR_MESSAGE_CHARS, MAX_ERROR_DETAIL_CHARS, MAX_DIAGNOSTIC_DETAIL_CHARS,
    TRANSIENT_RETRY_ERROR_CODES, sanitizeDiagnosticText, buildSanitizedDiagnosticReport,
    DIAGNOSTIC_ISSUE_URL, MAX_ISSUE_URL_CHARS, buildSanitizedDiagnosticBundle,
    buildDiagnosticIssueUrl, openExternalIssueUrl, exportDiagnosticBundle, truncateErrorText,
    showBanner, clearRecoveredBanner, hideBanner, normalizeError, showErrorBanner,
    packJsonEnvelope, unpackJsonEnvelope, readEdaProjectContext, refreshDocumentUuid, invokeHostLocate,
    PROJECT_SCHEMATIC_CACHE_PREFIX, MAX_LOCAL_SCH_CACHE_CHARS, MAX_MEMORY_SCH_CACHE_ENTRIES,
    saveProjectSchematicCache, loadProjectSchematicCache, captureActiveSchematicSheetPassive,
    ensureSchematicTabObserver, harvestHostProjectSchematicForSignoff,
    arrayBufferToBase64, exportedFileBytes, fileOrBlobToBase64, parseHttpResponse, workspaceTasks,
    bridgeRequest, updateServerCacheInfo, setConnStatus, updateAdvButtonLabel,
    updateIntentToggleLabel, updateCachePill, updateDirtyUi, setControlsLocked,
  } = BridgeClient;

