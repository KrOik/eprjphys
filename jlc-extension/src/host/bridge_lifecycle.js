  // The host stays alive without an iframe. Only expose read-only review commands
  // on the local endpoint; the visible workbench owns interactive transactions.
  const HOST_CLEANUP_KEY = '__eprjphysHostCleanup';
  const HOST_SWITCH_LOCK_KEY = 'eprjphys_engine_switch_lock';
  const HOST_POLL_IDLE_MS = 4500;
  const HOST_POLL_SWITCHING_MS = 1200;
  const HOST_POLL_SUSPENDED_MS = 5000;
  const HOST_POLL_ERROR_BASE_MS = 2000;
  const HOST_POLL_ERROR_MAX_MS = 6000;
  const hostLease = BridgeProtocol.createHostLeaseCoordinator();
  let active = false;
  let timer;
  let pollGen = 0;
  let consecutiveErrors = 0;
  let registered = '';
  let registeredInstanceId = '';
  let token = null;
  let binding = '';
  let subscription;
  let bridgeTokenSubscription;
  // In-memory per-origin daemon session tokens; never persisted or logged.
  const bridgeSessionTokens = new Map();
  const bridgeTokenFetches = new Map();

  function publishBridgeSessionToken(origin, sessionToken, instanceId) {
    const validOrigin = validateEngineEndpointUrl(origin);
    const cleaned = typeof sessionToken === 'string' ? sessionToken.trim() : '';
    if (!validOrigin || !isLoopbackEndpointUrl(validOrigin) || !cleaned) return;
    const inst = typeof instanceId === 'string' ? instanceId.trim() : '';
    bridgeSessionTokens.set(validOrigin, { token: cleaned, instanceId: inst });
    try {
      eda.sys_MessageBus?.publish(
        BridgeProtocol.BRIDGE_TOKEN_TOPIC,
        JSON.stringify({
          type: 'bridge_token',
          origin: validOrigin,
          token: cleaned,
          instanceId: inst,
        }),
      );
    } catch (_) {
      // Message bus is optional in standalone test environments.
    }
  }

  async function fetchBridgeSessionToken(origin) {
    const validOrigin = validateEngineEndpointUrl(origin || getSavedBridgeUrl() || DEFAULT_BRIDGE_URL);
    if (!validOrigin || !isLoopbackEndpointUrl(validOrigin)) return null;
    if (typeof eda === 'undefined' || !eda.sys_ClientUrl || typeof eda.sys_ClientUrl.request !== 'function') {
      return null;
    }
    const existing = bridgeTokenFetches.get(validOrigin);
    if (existing) return existing;
    const task = (async () => {
      try {
        const status = await localRequest(validOrigin, '/status');
        const sessionToken = typeof status?.bridge_session_token === 'string'
          ? status.bridge_session_token.trim()
          : '';
        return sessionToken || null;
      } catch (_) {
        return null;
      } finally {
        bridgeTokenFetches.delete(validOrigin);
      }
    })();
    bridgeTokenFetches.set(validOrigin, task);
    return task;
  }

  function isSwitchLockActiveForOrigin(origin) {
    try {
      if (typeof window === 'undefined' || !window.localStorage) return false;
      const raw = window.localStorage.getItem(HOST_SWITCH_LOCK_KEY);
      if (!raw) return false;
      const parsed = JSON.parse(raw);
      return Boolean(parsed && parsed.origin === origin && Number(parsed.expiresAt) > Date.now());
    } catch (_) {
      return false;
    }
  }

  function runPriorHostCleanup() {
    try {
      if (typeof globalThis !== 'undefined' && typeof globalThis[HOST_CLEANUP_KEY] === 'function') {
        const prior = globalThis[HOST_CLEANUP_KEY];
        globalThis[HOST_CLEANUP_KEY] = null;
        prior();
      }
    } catch (err) {
      recordHostDiagnostic('lifecycle', 'runPriorHostCleanup', err);
    }
  }

  function hostEndpoint() {
    if (!active || hostLease.shouldSuspendHost()) {
      return null;
    }
    return getSavedBridgeUrl();
  }

  async function activeBoard() {
    return BridgeProtocol.probeActiveBoardContext(typeof eda !== 'undefined' ? eda : null, { strict: true });
  }

  async function localRequest(origin, path, data) {
    const headers = { 'X-EprjPhys-Client-Id': CLIENT_ID, 'X-EprjPhys-Build-Stamp': BUILD_STAMP };
    if (data) headers['Content-Type'] = 'application/json';
    if (data?.document_uuid) headers['X-EprjPhys-Document-Uuid'] = data.document_uuid;
    let timeout;
    try {
      const request = async () => {
        const resp = await eda.sys_ClientUrl.request(origin + path, data ? 'POST' : 'GET',
          data ? JSON.stringify(data) : undefined, { headers });
        const body = unpackJsonEnvelope(await parseResponseJson(resp),
          'eprjphysResultJson', 'eprjphysInspectJson', 'eprjphysHealthJson');
        if (!body || body.ok === false || resp.status >= 400) throw new Error('Local engine unavailable');
        if (typeof body.bridge_session_token === 'string' && body.bridge_session_token.trim()) {
          publishBridgeSessionToken(
            origin,
            body.bridge_session_token,
            typeof body.instance_id === 'string' ? body.instance_id : '',
          );
        }
        return body;
      };
      return await Promise.race([
        request(),
        new Promise((_, reject) => {
          timeout = setTimeout(() => reject(new Error('Local engine timeout')),
            path.endsWith('/inspect') ? 70000 : 6000);
        }),
      ]);
    } finally { clearTimeout(timeout); }
  }

  async function disconnectHost() {
    const origin = registered;
    registered = '';
    registeredInstanceId = '';
    binding = '';
    token = null;
    if (origin) {
      try { await localRequest(origin, '/api/v1/sessions/disconnect', { client_id: CLIENT_ID }); }
      catch (_) { /* The previous engine may already be gone. */ }
    }
  }

  async function checkTarget(command, generation) {
    const board = await activeBoard();
    if (!active || generation !== pollGen || !board || command.document_uuid !== board.document_uuid ||
        command.project_uuid !== board.project_uuid || !registered || registered !== hostEndpoint()) {
      throw new Error('PCB 已切换，请重新查询工作区。');
    }
    return board;
  }

  function sanitizeHostExportBaseName(rawName) {
    return BridgeProtocol.sanitizeExportBaseName(rawName, 'eprjphys_current');
  }

  function encodeBoard(file) {
    return BridgeProtocol.encodeBoard(file);
  }

  function sameEditorSource(a, b) {
    return BridgeProtocol.sameEditorSource(a, b);
  }

  async function review(command, generation = pollGen) {
    const result = { id: command.id, ok: false };
    try {
      const board = await checkTarget(command, generation);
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
        } catch (err) {
          recordHostDiagnostic('eda', 'review.getDocumentSource', err);
        }
        const file = await eda.sys_FileManager.getDocumentFile(exportBase, undefined, 'epro2');
        const rawName = (file && file.name && file.name !== 'eprjphys_current.epro2')
          ? String(file.name).trim()
          : '';
        const filename = rawName
          ? (/\.(?:epro2|epcb2|epru|eprj3|kicad_pcb)$/i.test(rawName) ? rawName : rawName + '.epro2')
          : (exportBase + '.epro2');
        const bytes = await BridgeProtocol.exportedFileBytes(file);
        const encodePromise = (typeof BoardLoadWorker !== 'undefined' && BoardLoadWorker &&
          typeof BoardLoadWorker.encodeBase64 === 'function')
          ? BoardLoadWorker.encodeBase64(bytes)
          : Promise.resolve(BridgeProtocol.arrayBufferToBase64(bytes));
        const afterSourcePromise = editor_source
          ? (() => {
            try {
              return Promise.resolve(eda.sys_FileManager.getDocumentSource()).catch(() => undefined);
            } catch (_) {
              return Promise.resolve(undefined);
            }
          })()
          : Promise.resolve(undefined);
        const [content_base64, afterSource] = await Promise.all([encodePromise, afterSourcePromise]);
        if (editor_source) {
          // No stable native source on this host export. Preserve the archive
          // and let the engine recover the selected PCB section from it.
          try {
            const matched = typeof afterSource === 'string' && afterSource
              ? (typeof BoardLoadWorker !== 'undefined' && BoardLoadWorker &&
                typeof BoardLoadWorker.sameEditorSource === 'function'
                ? await BoardLoadWorker.sameEditorSource(editor_source, afterSource)
                : sameEditorSource(editor_source, afterSource))
              : false;
            if (!matched) editor_source = undefined;
          } catch (_) { editor_source = undefined; }
        }
        if (editor_source && (content_base64.length + editor_source.length) > 80 * 1024 * 1024) {
          editor_source = undefined;
        }
        await checkTarget(command, generation);
        const data = await localRequest(registered, '/api/v1/inspect', {
          ...board, client_id: CLIENT_ID, build_stamp: BUILD_STAMP,
          filename, content_base64, editor_source, defer_baseline: true,
        });
        if (!data.board_token || data.workspace_error) throw new Error('PCB 同步失败。');
        await checkTarget(command, generation);
        token = data.board_token;
      } else if (command.action === 'native') {
        const drc = eda.pcb_Drc;
        const raw = drc.checkDetailed ? await drc.checkDetailed(true, true) : await drc.check();
        result.host_drc = BridgeProtocol.normalizeHostDrcResult(raw);
      } else if (command.action !== 'current') {
        throw new Error('该交互操作需要可见工作台。后台连接仅执行只读复核。');
      }
      await checkTarget(command, generation);
      result.board_token = token;
      result.ok = true;
    } catch (err) { result.error = String(err.message || err).slice(0, 300); }
    return result;
  }

  async function pollHost() {
    if (!active) return;
    const myGen = pollGen;
    const current = () => active && myGen === pollGen;
    let delay = HOST_POLL_IDLE_MS;
    try {
      const endpoint = hostEndpoint();
      if (!endpoint) {
        delay = HOST_POLL_SUSPENDED_MS;
        await disconnectHost();
        return;
      }
      const board = await activeBoard();
      if (!current()) return;
      if (!board || endpoint !== hostEndpoint()) {
        delay = HOST_POLL_SUSPENDED_MS;
        await disconnectHost();
        return;
      }
      const origin = validateLoopbackOtaOrigin(endpoint);
      if (isSwitchLockActiveForOrigin(origin)) {
        delay = HOST_POLL_SWITCHING_MS;
        await disconnectHost();
        return;
      }
      const key = JSON.stringify([origin, board.project_uuid, board.document_uuid]);
      if (binding !== key) await disconnectHost();
      if (!current()) return;
      if (origin !== hostEndpoint()) {
        delay = HOST_POLL_SUSPENDED_MS;
        return;
      }
      const identity = { document_uuid: board.document_uuid, project_uuid: board.project_uuid,
        client_id: CLIENT_ID, document_type: 'pcb',
        is_ready: true, build_stamp: BUILD_STAMP };
      if (!registered) {
        const status = await localRequest(origin, '/status');
        if (!current()) return;
        const isSwitching = status.pending_update?.state === 'SWITCHING' || status.update_state === 'SWITCHING';
        if (origin !== hostEndpoint() || status.service !== 'eprjphys-daemon' || status.draining || isSwitching) {
          if (status.draining || isSwitching) delay = HOST_POLL_SWITCHING_MS;
          return;
        }
        await localRequest(origin, '/api/v1/sessions/register', {
          ...identity, metadata: { background: true, actions: ['current', 'mirror', 'native'] },
        });
        if (!current()) return;
        registered = origin;
        registeredInstanceId = typeof status.instance_id === 'string' ? status.instance_id : '';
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
      if (!current()) return;
      consecutiveErrors = 0;
      if (
        response.draining ||
        response.lifecycle_state === 'DRAINING' ||
        (typeof response.instance_id === 'string' && response.instance_id &&
          registeredInstanceId && response.instance_id !== registeredInstanceId)
      ) {
        delay = HOST_POLL_SWITCHING_MS;
        await disconnectHost();
        return;
      }
      if (!registeredInstanceId && typeof response.instance_id === 'string' && response.instance_id) {
        registeredInstanceId = response.instance_id;
      }
      if (response.workbench_command && origin === hostEndpoint()) {
        const reply = await review(response.workbench_command, myGen);
        if (current() && registered === origin && origin === hostEndpoint()) await beat(reply);
      }
    } catch (_) {
      if (!current()) return;
      await disconnectHost();
      if (!current()) return;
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
    try { subscription?.unsubscribe?.(); } catch (err) { recordHostDiagnostic('lifecycle', 'stopLocalHost.unsubscribe', err); }
    try { /** @type {any} */ (subscription)?.cancel?.(); } catch (err) { recordHostDiagnostic('lifecycle', 'stopLocalHost.cancel', err); }
    subscription = undefined;
    try { bridgeTokenSubscription?.unsubscribe?.(); } catch (err) { recordHostDiagnostic('lifecycle', 'stopLocalHost.tokenUnsubscribe', err); }
    try { /** @type {any} */ (bridgeTokenSubscription)?.cancel?.(); } catch (err) { recordHostDiagnostic('lifecycle', 'stopLocalHost.tokenCancel', err); }
    bridgeTokenSubscription = undefined;
    bridgeSessionTokens.clear();
    bridgeTokenFetches.clear();
    hostLease.reset();
    try {
      if (typeof globalThis !== 'undefined' && globalThis[HOST_CLEANUP_KEY] === hostCleanup) {
        globalThis[HOST_CLEANUP_KEY] = null;
      }
    } catch (err) {
      recordHostDiagnostic('lifecycle', 'stopLocalHost.clearCleanupSlot', err);
    }
  }

  function hostCleanup() {
    stopLocalHost();
    try {
      const pending = disconnectHost();
      if (pending && typeof pending.catch === 'function') pending.catch((err) => { recordHostDiagnostic('lifecycle', 'hostCleanup.disconnect', err); });
    } catch (err) {
      recordHostDiagnostic('lifecycle', 'hostCleanup.disconnectSync', err);
    }
  }

  function activate() {
    if (active || typeof eda === 'undefined') return;
    runPriorHostCleanup();
    active = true;
    pollGen += 1;
    consecutiveErrors = 0;
    hostLease.reset();
    if (panelOpenedOnce) hostLease.notePanelOpened();
    try {
      if (typeof globalThis !== 'undefined') globalThis[HOST_CLEANUP_KEY] = hostCleanup;
    } catch (err) {
      recordHostDiagnostic('lifecycle', 'activate.registerCleanup', err);
    }
    try {
      subscription = eda.sys_MessageBus?.subscribe(BridgeProtocol.PANEL_PRESENCE_TOPIC, state => {
        hostLease.receive(state);
      });
    } catch (err) {
      recordHostDiagnostic('lifecycle', 'activate.subscribePresence', err);
    }
    try {
      bridgeTokenSubscription = eda.sys_MessageBus?.subscribe(BridgeProtocol.BRIDGE_TOKEN_TOPIC, raw => {
        let msg = null;
        if (typeof raw === 'string') {
          try { msg = JSON.parse(raw); } catch (_) { return; }
        } else if (raw && typeof raw === 'object') {
          msg = raw;
        }
        if (!msg || typeof msg !== 'object' || msg.type !== 'bridge_token_request') return;
        const reqOrigin = validateEngineEndpointUrl(msg.origin || getSavedBridgeUrl() || DEFAULT_BRIDGE_URL);
        if (!reqOrigin || !isLoopbackEndpointUrl(reqOrigin)) return;
        const cached = !msg.forceRefresh ? bridgeSessionTokens.get(reqOrigin) : null;
        if (cached && cached.token) {
          publishBridgeSessionToken(reqOrigin, cached.token, cached.instanceId);
          return;
        }
        fetchBridgeSessionToken(reqOrigin).catch((err) => { recordHostDiagnostic('bridge', 'activate.fetchSessionToken', err); });
      });
    } catch (err) {
      recordHostDiagnostic('lifecycle', 'activate.subscribeTokenRequest', err);
    }
    timer = setTimeout(pollHost, 0);
  }

  function deactivate() {
    stopLocalHost();
    return disconnectHost();
  }

  // Stop any stale host polling loop left over from hot-upgrade/re-import.
  runPriorHostCleanup();
