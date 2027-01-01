  const HOST_DIAGNOSTIC_MAX_ENTRIES = 64;
  /** @type {Array<{ ts: number, category: string, context: string, message: string }>} */
  const hostDiagnosticRing = [];

  /**
   * Record a non-fatal host/panel runtime error in a bounded in-memory ring buffer
   * and emit a dev-only debug log without breaking store-mode DOM isolation.
   *
   * @param {string} category
   * @param {string} context
   * @param {unknown} err
   */
  function recordHostDiagnostic(category, context, err) {
    let message = '';
    try {
      if (err && typeof err === 'object' && 'message' in err && typeof err.message === 'string') {
        message = err.message;
      } else if (err !== undefined && err !== null) {
        message = String(err);
      }
    } catch (_fmtErr) {
      message = 'unformattable-error';
    }
    const entry = {
      ts: Date.now(),
      category: String(category || 'host'),
      context: String(context || 'unknown'),
      message,
    };
    if (hostDiagnosticRing.length >= HOST_DIAGNOSTIC_MAX_ENTRIES) {
      hostDiagnosticRing.shift();
    }
    hostDiagnosticRing.push(entry);

    if (!IS_STORE_BUILD && typeof console !== 'undefined' && console && typeof console.debug === 'function') {
      try {
        console.debug('[EprjPhys:' + entry.category + ']', entry.context, entry.message);
      } catch (_logErr) {
        // Console logging is best-effort and must never throw back into host callers.
      }
    }
  }

  function getHostDiagnostics() {
    return hostDiagnosticRing.slice();
  }

  function clearHostDiagnostics() {
    hostDiagnosticRing.length = 0;
  }
