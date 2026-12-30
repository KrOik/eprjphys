var eprjphysHotUpdate = (() => {
  'use strict';

  const EXPECTED_ABI = 1;
  const MAX_BUNDLE_BYTES = 8_000_000;
  const DEFAULT_BUDGET_MS = 10_000;
  const DEFAULT_POLL_INTERVAL_MS = 15_000;
  const DEFAULT_OTA_ORIGIN = 'http://127.0.0.1:49620';
  const HANDLER_PREFIX = '/bridge/eprjphys/';
  const SHA256_HEX_RE = /^[a-f0-9]{64}$/;
  const LOOPBACK_ORIGIN_RE = /^http:\/\/(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?\/?$/i;

  function createOtaError(code, message) {
    return Object.assign(new Error(message || code), { code });
  }

  function validateLoopbackOtaOrigin(rawUrl) {
    if (typeof rawUrl !== 'string') {
      throw createOtaError(
        'OTA_ORIGIN_NOT_LOOPBACK',
        'OTA origin must be a loopback HTTP URL (http://127.0.0.1 or http://localhost or http://[::1] with an optional port).',
      );
    }
    const trimmed = rawUrl.trim();
    const match = LOOPBACK_ORIGIN_RE.exec(trimmed);
    if (!match) {
      throw createOtaError(
        'OTA_ORIGIN_NOT_LOOPBACK',
        'Rejected non-loopback or malformed OTA origin: ' + trimmed,
      );
    }
    if (match[1] !== undefined) {
      const port = Number(match[1]);
      if (!Number.isInteger(port) || port < 1 || port > 65535) {
        throw createOtaError(
          'OTA_ORIGIN_NOT_LOOPBACK',
          'OTA origin port must be within 1..65535: ' + match[1],
        );
      }
    }
    return trimmed.replace(/\/+$/, '');
  }

  /* @@BEGIN_DEV_JS_OTA */
  function bytesToHex(buffer) {
    const bytes = new Uint8Array(buffer);
    let hex = '';
    for (let i = 0; i < bytes.length; i += 1) {
      hex += bytes[i].toString(16).padStart(2, '0');
    }
    return hex;
  }

  function utf8Bytes(text) {
    if (typeof TextEncoder === 'function') {
      return new TextEncoder().encode(text);
    }
    // Pure JS UTF-8 fallback when TextEncoder is unavailable.
    const utf8 = unescape(encodeURIComponent(text));
    const arr = new Uint8Array(utf8.length);
    for (let i = 0; i < utf8.length; i += 1) {
      arr[i] = utf8.charCodeAt(i);
    }
    return arr;
  }

  function checkRuntimeSupport(functionCtor, cryptoObj) {
    const hasFunction = typeof functionCtor === 'function';
    const hasSubtleDigest = Boolean(
      cryptoObj && cryptoObj.subtle && typeof cryptoObj.subtle.digest === 'function',
    );
    if (!hasFunction) {
      return {
        supported: false,
        reason: 'Function constructor unavailable in restricted EDA sandbox.',
      };
    }
    if (!hasSubtleDigest) {
      return {
        supported: false,
        reason: 'WebCrypto crypto.subtle.digest unavailable in current runtime.',
      };
    }
    return { supported: true, reason: null };
  }

  function raceWithDeadline(promise, deadlineMs, onTimeout) {
    const remaining = deadlineMs - Date.now();
    if (remaining <= 0) {
      if (typeof onTimeout === 'function') {
        onTimeout();
      }
      return Promise.reject(createOtaError('OTA_TIMEOUT', 'OTA update exceeded 10000ms budget.'));
    }
    return new Promise((resolve, reject) => {
      let done = false;
      const timer = setTimeout(() => {
        if (done) return;
        done = true;
        if (typeof onTimeout === 'function') {
          onTimeout();
        }
        reject(createOtaError('OTA_TIMEOUT', 'OTA update exceeded 10000ms budget.'));
      }, remaining);
      if (timer && typeof timer.unref === 'function') {
        timer.unref();
      }
      Promise.resolve(promise).then(
        (val) => {
          if (done) return;
          done = true;
          clearTimeout(timer);
          resolve(val);
        },
        (err) => {
          if (done) return;
          done = true;
          clearTimeout(timer);
          reject(err);
        },
      );
    });
  }

  function validateCandidateModule(candidate, currentModule) {
    if (!candidate || typeof candidate !== 'object') {
      throw createOtaError('TASK_MODULE_ABI_MISMATCH', 'Candidate did not return eprjphysTaskModule.');
    }
    if (candidate.abi !== EXPECTED_ABI) {
      throw createOtaError(
        'TASK_MODULE_ABI_MISMATCH',
        'Candidate ABI mismatch: expected ' + EXPECTED_ABI + ', got ' + String(candidate.abi),
      );
    }
    const requiredFns = ['isIdle', 'setOwnershipGuard', 'setExecutionDeadline',
      ...Object.keys(currentModule).filter((key) => typeof currentModule[key] === 'function')];
    for (let i = 0; i < requiredFns.length; i += 1) {
      if (typeof candidate[requiredFns[i]] !== 'function') {
        throw createOtaError(
          'TASK_MODULE_ABI_MISMATCH',
          'Candidate missing required method: ' + requiredFns[i],
        );
      }
    }
    if (!candidate.handlers || typeof candidate.handlers !== 'object' || Array.isArray(candidate.handlers)) {
      throw createOtaError('TASK_MODULE_HANDLER_INVALID', 'Candidate handlers must be an object.');
    }
    const candidateKeys = Object.keys(candidate.handlers);
    if (candidateKeys.length < 1 || candidateKeys.length > 256) {
      throw createOtaError(
        'TASK_MODULE_HANDLER_INVALID',
        'Candidate handler count out of bounds: ' + candidateKeys.length,
      );
    }
    for (let i = 0; i < candidateKeys.length; i += 1) {
      const k = candidateKeys[i];
      if (!k.startsWith(HANDLER_PREFIX) || typeof candidate.handlers[k] !== 'function') {
        throw createOtaError('TASK_MODULE_HANDLER_INVALID', 'Invalid candidate handler: ' + k);
      }
    }
    const currentHandlers = (currentModule && currentModule.handlers) || {};
    const existingKeys = Object.keys(currentHandlers);
    for (let i = 0; i < existingKeys.length; i += 1) {
      const reqKey = existingKeys[i];
      if (
        !Object.prototype.hasOwnProperty.call(candidate.handlers, reqKey) ||
        typeof candidate.handlers[reqKey] !== 'function'
      ) {
        throw createOtaError(
          'TASK_MODULE_HANDLER_SUPERSET_VIOLATION',
          'Candidate missing existing handler: ' + reqKey,
        );
      }
    }
    if (candidate.isIdle() !== true) {
      throw createOtaError(
        'TASK_MODULE_ABI_MISMATCH',
        'Candidate task module must report isIdle() === true immediately after load.',
      );
    }
  }

  function isConfirmedPatchResult(result, patches = undefined) {
    const kind = item => typeof item?.kind === 'string' ? item.kind.trim().toLowerCase() : '';
    const routed = item => ['route_anchor_span', 'meander_trace'].includes(kind(item));
    const items = result?.results;
    const managed = (Array.isArray(patches) && patches.some(routed)) ||
      (Array.isArray(items) && items.some(routed));
    if (managed) {
      if (result?.drcComplete !== true || result.skippedCount !== 0 || result.prunedCount ||
          result.errorCode || result.error_code || result.tx_error || result.rollbackCompensation ||
          !Array.isArray(items) || items.length !== result.appliedCount ||
          (Array.isArray(patches) && patches.length !== items.length)) return false;
      for (let i = 0; i < items.length; i++) {
        const item = items[i];
        const patch = patches?.[i];
        if (item?.status !== 'applied' || item.index !== i || item.error ||
            (patch && kind(item) !== (kind(patch) || 'add_current_via')) ||
            (patch?.patch_id && patch.patch_id !== item.patchId)) return false;
      }
    } else if (result?.skippedCount && !Array.isArray(patches) &&
        (!Array.isArray(items) || !items.every(item => kind(item)))) {
      // Legacy receipts without any patch identity cannot justify a partial write.
      return false;
    }
    return result?.ok === true && result.committed === true &&
      Number.isInteger(result.appliedCount) && result.appliedCount > 0 &&
      !result.rolledBack && !result.error && !result.cancelled && !result.uncertain &&
      !result.drcIncomplete && result.drcComplete !== false && result.newErrors === 0 &&
      (result.results === undefined || (Array.isArray(result.results) &&
        result.results.filter(item => item?.status === 'applied').length === result.appliedCount));
  }

  function createOtaManager(options) {
    const opts = options && typeof options === 'object' ? options : {};
    if (!opts.bundledModule || typeof opts.bundledModule !== 'object') {
      throw createOtaError('OTA_INVALID_CONFIG', 'bundledModule is required.');
    }

    const origin = validateLoopbackOtaOrigin(opts.origin || DEFAULT_OTA_ORIGIN);
    if (opts.storeBuild === true || opts.disableJsHotSwap === true) {
      const disabledReason = 'Executable JS hot-swapping is disabled in store builds.';
      const current = opts.bundledModule;
      const getStatus = () => ({
        state: 'disabled',
        activeState: 'bundled',
        supported: false,
        origin,
        revision: opts.bundledRevision || null,
        version: opts.bundledVersion || null,
        canRollback: false,
        checking: false,
        confirmedTasks: 0,
        rejectedCount: 0,
        rejected: [],
        lastError: disabledReason,
        lastCheckedAt: null,
      });
      return {
        getStatus,
        getModule: () => current,
        getHandlers: () => Object.assign({}, current.handlers),
        getOrigin: () => origin,
        isRejected: () => false,
        isPinned: () => !current.isIdle(),
        check: async () => ({
          ok: false,
          state: 'disabled',
          code: 'OTA_DISABLED_IN_STORE_BUILD',
          error: disabledReason,
          status: getStatus(),
        }),
        taskModule: current,
        rollback: () => {
          throw createOtaError('NO_PREVIOUS_MODULE', 'No previous task module available to rollback to.');
        },
        startPolling: () => false,
        stopPolling: () => {},
      };
    }
    const budgetMs =
      typeof opts.budgetMs === 'number' && Number.isFinite(opts.budgetMs) && opts.budgetMs > 0
        ? Math.min(DEFAULT_BUDGET_MS, Math.floor(opts.budgetMs))
        : DEFAULT_BUDGET_MS;
    const isBusyFn = typeof opts.busy === 'function' ? opts.busy : () => false;
    const edaRef = opts.eda !== undefined ? opts.eda : (typeof eda !== 'undefined' ? eda : undefined);
    const fetchImpl =
      opts.fetch !== undefined
        ? opts.fetch
        : typeof fetch === 'function'
          ? fetch.bind(globalThis)
          : null;
    const functionCtor =
      opts.FunctionCtor !== undefined
        ? opts.FunctionCtor
        : typeof Function === 'function'
          ? Function
          : null;
    const cryptoObj =
      opts.crypto !== undefined
        ? opts.crypto
        : typeof crypto !== 'undefined'
          ? crypto
          : null;

    const support = checkRuntimeSupport(functionCtor, cryptoObj);

    let current = opts.bundledModule;
    let previous = null;
    let state = support.supported ? 'bundled' : 'unsupported';
    let stableState = state;
    let revision = opts.bundledRevision || null;
    let version = opts.bundledVersion || null;
    let lastError = support.supported ? null : support.reason;
    let lastCheckedAt = null;
    let confirmedTasks = 0;
    let checking = false;
    let inFlight = 0;
    let ownershipGuard = null;
    let executionGuard = null;
    let executionDeadline = null;
    function isPinned() {
      return inFlight > 0 || ownershipGuard != null || executionGuard != null ||
        executionDeadline != null || !current.isIdle();
    }
    function busy() {
      return isPinned() || isBusyFn();
    }
    let generation = 0;
    let pollTimer = null;
    const rejected = opts.rejectedRevisions || new Set();

    function getStatus() {
      return {
        state,
        activeState: stableState,
        supported: support.supported,
        origin,
        revision,
        version,
        canRollback: Boolean(previous),
        checking,
        confirmedTasks,
        rejectedCount: rejected.size,
        rejected: Array.from(rejected),
        lastError,
        lastCheckedAt,
      };
    }

    function getModule() {
      return current;
    }

    function isRejected(sha256) {
      return rejected.has(sha256);
    }

    // Resolve the implementation at invocation and pin it through completion.
    // Do not replay a failed EDA write against a fallback module.
    async function dispatch(path, ...args) {
      const owner = current;
      inFlight += 1;
      try {
        const raw = await owner.handlers[path](...args);
        if (owner === current && (stableState === 'probation' || stableState === 'confirmed')) {
          const op = path.slice(HANDLER_PREFIX.length);
          const envelope = {
            'read-project-pinout': 'eprjphysPinoutJson',
            'apply-patches': 'eprjphysPatchJson',
            'silkscreen/place': 'eprjphysSilkscreenJson',
            'silkscreen/delete': 'eprjphysSilkscreenJson',
          }[op];
          const result = envelope && typeof owner.unpackEnvelope === 'function'
            ? owner.unpackEnvelope(raw, envelope) : raw;
          const success = result && result.ok === true && raw.ok !== false &&
            !result.rolledBack && !result.cancelled && !result.error &&
            (op !== 'apply-patches' || (isConfirmedPatchResult(result, args[0]?.patches) &&
              (raw.ok === undefined || (isConfirmedPatchResult(raw, args[0]?.patches) &&
                raw.appliedCount === result.appliedCount && raw.rolledBack === result.rolledBack)))) &&
            (op !== 'read-project-pinout' || Boolean(result.eda_netlist));
          if (success && !['ping', 'context', 'envelope/roundtrip'].includes(op)) {
            confirmedTasks += 1;
            stableState = 'confirmed';
            if (state === 'probation') state = 'confirmed';
            if (confirmedTasks === 1 && typeof opts.onConfirmed === 'function') {
              // UI errors must not turn a completed EDA write into a failed task.
              Promise.resolve().then(opts.onConfirmed);
            }
          }
        }
        return raw;
      } finally {
        inFlight -= 1;
      }
    }

    function getHandlers() {
      return Object.fromEntries(Object.keys(current.handlers).map((path) =>
        [path, (...args) => dispatch(path, ...args)]));
    }

    const taskModule = {
      get abi() { return current.abi; },
      get handlers() { return getHandlers(); },
      setOwnershipGuard(fn) {
        current.setOwnershipGuard(fn);
        ownershipGuard = fn;
      },
      setExecutionDeadline(ts) {
        current.setExecutionDeadline(ts);
        executionDeadline = ts;
      },
    };
    if (typeof current.setExecutionGuard === 'function') {
      taskModule.setExecutionGuard = (fn) => {
        current.setExecutionGuard(fn);
        executionGuard = fn;
      };
    }
    for (const key of Object.keys(current)) {
      if (typeof current[key] !== 'function' || key in taskModule) continue;
      taskModule[key] = (...args) => {
        const value = current[key](...args);
        if (!value || typeof value.then !== 'function') return value;
        inFlight += 1;
        return Promise.resolve(value).finally(() => { inFlight -= 1; });
      };
    }

    async function fetchTextWithBudget(url, deadlineMs) {
      if (typeof fetchImpl !== 'function') {
        throw createOtaError('OTA_FETCH_UNAVAILABLE', 'No fetch implementation available for OTA.');
      }
      const controller = typeof AbortController === 'function' ? new AbortController() : null;
      const reqOpts = {
        method: 'GET',
        cache: 'no-store',
        redirect: 'error',
        headers: { Accept: '*/*' },
      };
      if (controller) {
        reqOpts.signal = controller.signal;
      }
      const resp = await raceWithDeadline(fetchImpl(url, reqOpts), deadlineMs, () => {
        if (controller) {
          try {
            controller.abort();
          } catch (_e) {
            // ignore
          }
        }
      });
      if (!resp) {
        throw createOtaError('OTA_EMPTY_RESPONSE', 'Empty response from ' + url);
      }
      if (resp.redirected || (resp.url && resp.url !== url)) {
        throw createOtaError('OTA_REDIRECT', 'OTA redirect refused.');
      }
      if (resp.ok === false || resp.status >= 300) {
        throw createOtaError('OTA_HTTP_' + (resp.status || 'ERROR'), 'HTTP ' + (resp.status || 'ERR') + ' fetching ' + url);
      }
      if (typeof resp.text === 'function') {
        return await raceWithDeadline(resp.text(), deadlineMs);
      }
      if (typeof resp === 'string') {
        return resp;
      }
      if (typeof resp.data === 'string') {
        return resp.data;
      }
      if (resp.sha256 && resp.abi) return JSON.stringify(resp);
      if (resp.data && typeof resp.data === 'object') {
        return JSON.stringify(resp.data);
      }
      throw createOtaError('OTA_INVALID_RESPONSE', 'Unsupported response shape from ' + url);
    }

    async function stage(deadlineMs) {
      const manifestText = await fetchTextWithBudget(origin + '/ota/manifest', deadlineMs);
      let manifest;
      try {
        manifest = JSON.parse(manifestText);
      } catch (_e) {
        throw createOtaError('OTA_MANIFEST_INVALID', 'Manifest JSON could not be parsed.');
      }
      if (!manifest || typeof manifest !== 'object') {
        throw createOtaError('OTA_MANIFEST_INVALID', 'Manifest must be a JSON object.');
      }
      if (manifest.abi !== EXPECTED_ABI) {
        throw createOtaError(
          'OTA_ABI_MISMATCH',
          'Unsupported OTA ABI: ' + String(manifest.abi),
        );
      }
      if (typeof manifest.sha256 !== 'string' || !SHA256_HEX_RE.test(manifest.sha256)) {
        throw createOtaError('OTA_MANIFEST_INVALID', 'Manifest sha256 must be 64 lowercase hex chars.');
      }
      if (
        typeof manifest.bytes !== 'number' ||
        !Number.isInteger(manifest.bytes) ||
        manifest.bytes < 1 ||
        manifest.bytes > MAX_BUNDLE_BYTES
      ) {
        throw createOtaError('INVALID_TASK_MODULE_SIZE', 'Manifest bytes out of valid range.');
      }

      if (rejected.has(manifest.sha256)) {
        return { action: 'rejected', manifest };
      }

      if (revision !== null && manifest.sha256 === revision) {
        return { action: 'unchanged', manifest };
      }

      const bundleUrl = origin + '/ota/bundles/' + manifest.sha256 + '.js';
      const code = await fetchTextWithBudget(bundleUrl, deadlineMs);
      const rawBytes = utf8Bytes(code);
      if (rawBytes.byteLength !== manifest.bytes) {
        throw createOtaError(
          'OTA_SIZE_MISMATCH',
          'Downloaded bundle byte length ' + rawBytes.byteLength + ' !== manifest bytes ' + manifest.bytes,
        );
      }

      const digestBuf = await raceWithDeadline(
        cryptoObj.subtle.digest('SHA-256', rawBytes),
        deadlineMs,
      );
      const actualSha = bytesToHex(digestBuf);
      if (actualSha !== manifest.sha256) {
        throw createOtaError('OTA_HASH_MISMATCH', 'Bundle digest verification failed.');
      }

      return { action: 'swap', manifest, code };
    }

    async function check() {
      if (!support.supported) {
        lastCheckedAt = Date.now();
        return {
          ok: false,
          state: 'unsupported',
          code: 'OTA_RUNTIME_UNSUPPORTED',
          error: support.reason,
          status: getStatus(),
        };
      }
      if (checking) {
        return {
          ok: false,
          state,
          code: 'OTA_CHECK_IN_PROGRESS',
          error: 'An OTA check is already in progress.',
          status: getStatus(),
        };
      }

      checking = true;
      const startGeneration = generation;
      const deadlineMs = Date.now() + budgetMs;
      lastCheckedAt = Date.now();

      try {
        const staged = await stage(deadlineMs);

        if (staged.action === 'rejected') {
          return {
            ok: true,
            skipped: true,
            reason: 'REVISION_REJECTED',
            status: getStatus(),
          };
        }

        if (staged.action === 'unchanged') {
          if (state === 'failed') {
            state = stableState;
            lastError = null;
          }
          return {
            ok: true,
            unchanged: true,
            status: getStatus(),
          };
        }

        // Strict idle-only swap barrier immediately before evaluation.
        if (startGeneration !== generation || busy()) {
          return {
            ok: false,
            deferred: true,
            code: 'TASK_MODULE_BUSY',
            error: 'Task module is busy; deferring hot-swap until idle.',
            status: getStatus(),
          };
        }

        const evalFactory = new functionCtor(
          'eda',
          staged.code +
            '\nreturn typeof eprjphysTaskModule !== "undefined" ? eprjphysTaskModule : null;',
        );
        const candidate = evalFactory(edaRef);
        validateCandidateModule(candidate, current);

        if (stableState !== 'probation') previous = {
          module: current,
          revision,
          version,
        };
        current = candidate;
        revision = staged.manifest.sha256;
        version = staged.manifest.version || null;
        confirmedTasks = 0;
        state = 'probation';
        stableState = 'probation';
        lastError = null;
        generation += 1;

        return {
          ok: true,
          swapped: true,
          revision,
          version,
          status: getStatus(),
        };
      } catch (err) {
        const errCode = (err && err.code) || 'OTA_CHECK_FAILED';
        const errMsg = err && err.message ? err.message : String(err);
        state = 'failed';
        lastError = errCode + ': ' + errMsg;
        return {
          ok: false,
          code: errCode,
          error: errMsg,
          status: getStatus(),
        };
      } finally {
        checking = false;
      }
    }

    function rollback() {
      if (checking) {
        throw createOtaError('OTA_CHECK_IN_PROGRESS', 'Cannot rollback while OTA check is in progress.');
      }
      if (busy()) {
        throw createOtaError('TASK_MODULE_BUSY', 'Cannot rollback while task module is busy.');
      }
      if (!previous) {
        throw createOtaError('NO_PREVIOUS_MODULE', 'No previous task module available to rollback to.');
      }
      if (revision) {
        rejected.add(revision);
      }
      current = previous.module;
      revision = previous.revision;
      version = previous.version;
      previous = null;
      confirmedTasks = 0;
      state = 'rolled-back';
      stableState = 'rolled-back';
      lastError = null;
      generation += 1;
      return getStatus();
    }

    function startPolling(intervalMs) {
      if (!support.supported || pollTimer !== null) {
        return false;
      }
      const period =
        typeof intervalMs === 'number' && Number.isFinite(intervalMs) && intervalMs >= 1000
          ? intervalMs
          : DEFAULT_POLL_INTERVAL_MS;
      pollTimer = setInterval(() => {
        check().catch(() => {});
      }, period);
      if (pollTimer && typeof pollTimer.unref === 'function') {
        pollTimer.unref();
      }
      return true;
    }

    function stopPolling() {
      if (pollTimer !== null) {
        clearInterval(pollTimer);
        pollTimer = null;
      }
    }

    return {
      getStatus,
      getModule,
      getHandlers,
      getOrigin: () => origin,
      isRejected,
      isPinned,
      check,
      taskModule,
      rollback,
      startPolling,
      stopPolling,
    };
  }
  /* @@END_DEV_JS_OTA */

  return {
    EXPECTED_ABI,
    MAX_BUNDLE_BYTES,
    DEFAULT_BUDGET_MS,
    DEFAULT_POLL_INTERVAL_MS,
    DEFAULT_OTA_ORIGIN,
    validateLoopbackOtaOrigin,
    createOtaManager,
    isConfirmedPatchResult,
  };
})();

if (typeof globalThis !== 'undefined') {
  globalThis.eprjphysHotUpdate = eprjphysHotUpdate;
}
if (typeof module !== 'undefined' && module.exports) {
  module.exports = eprjphysHotUpdate;
}
