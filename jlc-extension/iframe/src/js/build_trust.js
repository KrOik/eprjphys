  function renderBuildTrustUi() {
    const extVerified = Boolean(EXT_IS_VERIFIED_RELEASE);
    const engTrust = state.engineBuildTrust && typeof state.engineBuildTrust === 'object'
      ? state.engineBuildTrust
      : null;
    const cleanEngineVer = typeof formatRunningEngineVersion === 'function'
      ? formatRunningEngineVersion(state.engineDisplayVersion || state.engineVersion)
      : String(state.engineDisplayVersion || state.engineVersion || '').trim();
    const cleanExtVer = (typeof formatRunningEngineVersion === 'function'
      ? formatRunningEngineVersion(EXT_EFFECTIVE_VERSION)
      : '') || EXT_EFFECTIVE_VERSION;
    const engConnected = Boolean(state.connected && cleanEngineVer);
    const engVerified = Boolean(
      engTrust && engTrust.verified === true && engTrust.is_dev === false
    );
    const verified = engConnected && extVerified && engVerified;
    const mismatch = engConnected && engineVersionMismatch(cleanEngineVer);
    const switching = Boolean(
      typeof EngineController !== 'undefined' &&
      EngineController &&
      typeof EngineController.isSwitching === 'function' &&
      EngineController.isSwitching()
    );
    const pendingUpdate = state.enginePendingUpdate && typeof state.enginePendingUpdate === 'object'
      ? state.enginePendingUpdate
      : null;
    const pendingTargetVer = pendingUpdate && pendingUpdate.targetVersion
      ? (typeof formatRunningEngineVersion === 'function'
          ? (formatRunningEngineVersion(pendingUpdate.targetVersion) || String(pendingUpdate.targetVersion))
          : String(pendingUpdate.targetVersion))
      : '';

    const statusPill = $('buildChannelPill');
    if (statusPill) {
      statusPill.style.display = 'none';
      statusPill.textContent = '';
    }
    const badge = $('cfgBuildChannelBadge');
    if (badge) {
      if (switching) {
        badge.className = 'pill ok';
        badge.textContent = '正在更新';
      } else if (engConnected && pendingUpdate && !mismatch) {
        badge.className = 'pill ok';
        badge.textContent = '待空闲更新';
      } else {
        badge.className = 'pill ' + (!engConnected || mismatch ? 'warn' : 'ok');
        badge.textContent = !state.connected ? '未连接' : !engConnected ? '版本未知' :
          mismatch ? '版本过旧' : verified ? '已验证' : '运行中';
      }
    }
    const verEl = $('cfgBuildVersionText');
    if (verEl) {
      const engineLabel = switching
        ? (cleanEngineVer ? 'v' + cleanEngineVer + ' → 更新中' : '正在更新')
        : (engConnected ? 'v' + cleanEngineVer : state.connected ? '版本未知' : '未连接');
      verEl.textContent = '当前引擎 ' + engineLabel + ' · 扩展 v' + cleanExtVer;
    }
    const detailEl = $('cfgBuildTrustDetail');
    if (detailEl) {
      detailEl.textContent = switching
        ? '正在后台自动切换至新版计算引擎，完成后将自动恢复连接。'
        : !state.connected
          ? '等待连接求解引擎。'
          : !engConnected
            ? '引擎未报告版本号。'
            : mismatch
              ? '当前引擎版本较低，需要 v' + MIN_ENGINE_VERSION + ' 或更高版本。'
              : pendingUpdate
                ? ('当前任务完成后，将自动更新至引擎' + (pendingTargetVer ? ' v' + pendingTargetVer : '') + '。')
                : verified
                  ? '当前引擎运行正常，官方发布签名已验证。'
                  : '当前引擎运行正常。';
      if (engConnected && !mismatch && !switching && state.thermalUnavailableReason) {
        detailEl.textContent += ' ' + state.thermalUnavailableReason;
      }
    }
    const ota = typeof otaController !== 'undefined' && otaController ? otaController.getStatus() : null;
    const otaEl = $('cfgTaskOtaStatus');
    if (otaEl) {
      const moduleLabel = ota?.revision ? '任务模块 ' + ota.revision.slice(0, 12) : '内置任务模块';
      const stage = { probation: '待业务验证', confirmed: '业务已验证', 'rolled-back': '已回退',
        unsupported: '当前环境不支持热更新' }[ota?.activeState];
      const errSnippet = ota?.lastError
        ? (typeof truncateErrorText === 'function'
            ? truncateErrorText(ota.lastError, typeof MAX_ERROR_MESSAGE_CHARS === 'number' ? MAX_ERROR_MESSAGE_CHARS : 180)
            : String(ota.lastError).slice(0, 180))
        : '';
      otaEl.textContent = moduleLabel + (stage ? ' · ' + stage : '') +
        (errSnippet ? ' · ' + errSnippet : '');
    }
    const rollback = $('cfgTaskRollback');
    if (rollback) {
      rollback.hidden = !ota?.canRollback;
      if (typeof rollbackTaskOta === 'function') rollback.onclick = rollbackTaskOta;
    }

    const stampEl = $('buildStampBadge');
    if (stampEl) {
      const displayStamp = EXT_IS_DEV_BUILD && BUILD_STAMP.indexOf('-dev') < 0
        ? BUILD_STAMP + '-dev'
        : BUILD_STAMP;
      stampEl.textContent = '[' + displayStamp + ']';
    }

    const attEl = $('buildAttestationBadge');
    if (attEl) {
      const parts = [];
      parts.push('ext:' + (EXT_ATTESTATION_FP || 'unverified'));
      if (engConnected) {
        const engFp = engTrust && engTrust.attestation_fingerprint
          ? String(engTrust.attestation_fingerprint)
          : 'unverified';
        parts.push('engine:' + engFp);
      }
      attEl.textContent = parts.join(' | ');
    }
  }
