  // The iframe embeds the same manager and complete task ABI as the extension.
  const bundledTaskModule = eprjphysTaskModule;
  const bundledResolveLayerId = bundledTaskModule.resolveLayerId;
  const validateLoopbackOtaOrigin = eprjphysHotUpdate.validateLoopbackOtaOrigin;
  const isConfirmedPatchResult = eprjphysHotUpdate.isConfirmedPatchResult;
  const rejectedTaskRevisions = new Map();
  let otaController = null;

  function resolveLayerId(p) {
    if (typeof eprjphysTaskModule?.resolveLayerId === 'function') {
      try {
        return eprjphysTaskModule.resolveLayerId(p);
      } catch (_e) {
        // Older OTA task modules may omit resolveLayerId even though the wrapper exists.
      }
    }
    return bundledResolveLayerId(p);
  }

  function isStoreDistributionBuild() {
    if (typeof EXT_IS_STORE_BUILD !== 'undefined' && EXT_IS_STORE_BUILD) return true;
    if (typeof EXT_IS_VERIFIED_RELEASE !== 'undefined' && EXT_IS_VERIFIED_RELEASE) return true;
    return false;
  }

  /* @@BEGIN_DEV_JS_OTA_SYNC */
  async function fetchTaskBundle(url, options) {
    if (hasEda() && typeof eda.sys_ClientUrl?.request === 'function') {
      return eda.sys_ClientUrl.request(url, 'GET', undefined, {
        headers: { 'Cache-Control': 'no-store' }, redirect: 'error',
      });
    }
    const fetchOpts = options ? Object.assign({}, options) : {};
    if (typeof getBridgeSessionToken === 'function') {
      const bridgeToken = getBridgeSessionToken(getValidatedBridgeBase());
      if (bridgeToken) {
        fetchOpts.headers = Object.assign({}, fetchOpts.headers || {}, {
          'X-EprjPhys-Bridge-Token': bridgeToken,
        });
      }
    }
    return window.fetch(url, fetchOpts);
  }
  /* @@END_DEV_JS_OTA_SYNC */

  function resetTaskOta() {
    if (otaController?.isPinned() || state.txRunning) return false;
    otaController = null;
    eprjphysTaskModule = bundledTaskModule;
    return true;
  }

  async function syncTaskOta(health) {
    if (isStoreDistributionBuild()) {
      if (otaController && resetTaskOta()) renderBuildTrustUi();
      return;
    }
    /* @@BEGIN_DEV_JS_OTA_SYNC_BODY */
    const origin = getValidatedBridgeBase();
    if (otaController && otaController.getOrigin() !== origin && !resetTaskOta()) return;
    const otaRev = health && (health.ota_revision ?? health.ota_catalog_revision);
    if (!health || health.ota_enabled === false || !(health.ota_enabled || otaRev)) {
      if (otaController && resetTaskOta()) renderBuildTrustUi();
      return;
    }
    try {
      validateLoopbackOtaOrigin(origin);
    } catch (_) {
      // A remote solver never supplies executable updates.
      return;
    }
    if (!otaController) {
      if (state.txRunning || !bundledTaskModule.isIdle()) return;
      if (!rejectedTaskRevisions.has(origin)) rejectedTaskRevisions.set(origin, new Set());
      const manager = eprjphysHotUpdate.createOtaManager({
        rejectedRevisions: rejectedTaskRevisions.get(origin),
        origin, bundledModule: bundledTaskModule, bundledVersion: EXT_EFFECTIVE_VERSION,
        busy: () => manager !== otaController || !state.connected ||
          origin !== getValidatedBridgeBase() || state.activeBusyTasks > 0 || state.txRunning,
        fetch: fetchTaskBundle,
        onConfirmed: renderBuildTrustUi,
      });
      otaController = manager;
      // createOtaManager forwards the remaining bundled methods dynamically.
      eprjphysTaskModule = /** @type {typeof bundledTaskModule} */ (manager.taskModule);
    }
    const manager = otaController;
    const status = manager.getStatus();
    if (!status.supported || status.checking ||
        (status.lastCheckedAt && Date.now() - status.lastCheckedAt < eprjphysHotUpdate.DEFAULT_POLL_INTERVAL_MS &&
         (!otaRev || otaRev === status.revision))) return;
    await manager.check();
    if (manager === otaController) renderBuildTrustUi();
    /* @@END_DEV_JS_OTA_SYNC_BODY */
  }

  function rollbackTaskOta() {
    if (!otaController) return;
    try {
      otaController.rollback();
      renderBuildTrustUi();
    } catch (error) {
      showErrorBanner(error, '任务模块未能回退');
    }
  }
