  const ABI_VERSION = 1;
  const ZOOM_HALF_MIL = 120;

  let activeTasks = 0;
  let ownershipGuard = null;
  let executionGuard = null;
  let writing = false;
  let externalExecutionDeadline = null;
  const activeScopedDeadlines = new Set();

  function makeCodedError(code, message) {
    return Object.assign(new Error(message || code), { code });
  }

  function isGuardFailureError(err) {
    return Boolean(
      err &&
        (err.code === 'BRIDGE_OWNERSHIP_LOST' ||
          err.code === 'EXECUTION_DEADLINE_EXCEEDED' ||
          err.message === 'BRIDGE_OWNERSHIP_LOST' ||
          err.message === 'EXECUTION_DEADLINE_EXCEEDED'),
    );
  }

  function isIdle() {
    return activeTasks === 0 && !writing;
  }

  function setOwnershipGuard(fn) {
    if (fn !== null && fn !== undefined && typeof fn !== 'function') {
      throw new TypeError('ownershipGuard must be a function or null');
    }
    ownershipGuard = typeof fn === 'function' ? fn : null;
  }

  // The host's active document can change at every await, including during DRC.
  function setExecutionGuard(fn) {
    if (fn != null && typeof fn !== 'function') {
      throw new TypeError('executionGuard must be a function or null');
    }
    if (writing) throw makeCodedError('TASK_MODULE_BUSY', 'TASK_MODULE_BUSY');
    executionGuard = fn || null;
  }

  function getEffectiveExecutionDeadline() {
    let minDeadline = externalExecutionDeadline;
    if (activeScopedDeadlines.size > 0) {
      for (const entry of activeScopedDeadlines) {
        if (minDeadline === null || entry.deadline < minDeadline) {
          minDeadline = entry.deadline;
        }
      }
    }
    return minDeadline;
  }

  function checkOwnershipGuardSync() {
    if (!ownershipGuard) return true;
    try {
      return Boolean(ownershipGuard());
    } catch (guardErr) {
      if (isGuardFailureError(guardErr)) throw guardErr;
      throw makeCodedError('BRIDGE_OWNERSHIP_LOST', 'BRIDGE_OWNERSHIP_LOST');
    }
  }

  async function assertWriteAllowed() {
    assertCanExecute();
    if (executionGuard) {
      let allowed = false;
      try {
        allowed = (await executionGuard()) === true;
      } catch (guardErr) {
        if (isGuardFailureError(guardErr)) throw guardErr;
        throw makeCodedError('BRIDGE_OWNERSHIP_LOST', 'BRIDGE_OWNERSHIP_LOST');
      }
      if (!allowed) {
        throw makeCodedError('BRIDGE_OWNERSHIP_LOST', 'BRIDGE_OWNERSHIP_LOST');
      }
    }
    assertCanExecute();
  }

  function normalizeOptionalDeadline(deadlineOpt) {
    if (deadlineOpt === null || deadlineOpt === undefined) return null;
    if (typeof deadlineOpt === 'number' && Number.isFinite(deadlineOpt)) return deadlineOpt;
    return null;
  }

  async function runGuarded(taskFn, deadlineOpt) {
    const reqDeadline = normalizeOptionalDeadline(deadlineOpt);
    assertCanExecute();
    if (reqDeadline !== null && Date.now() > reqDeadline) {
      throw makeCodedError('EXECUTION_DEADLINE_EXCEEDED', 'EXECUTION_DEADLINE_EXCEEDED');
    }
    const deadlineToken = reqDeadline !== null ? { deadline: reqDeadline } : null;
    activeTasks += 1;
    if (deadlineToken) activeScopedDeadlines.add(deadlineToken);
    let finished = false;
    try {
      return await taskFn();
    } finally {
      if (!finished) {
        finished = true;
        activeTasks = Math.max(0, activeTasks - 1);
        if (deadlineToken) activeScopedDeadlines.delete(deadlineToken);
        if (activeTasks === 0) activeScopedDeadlines.clear();
      }
    }
  }

  async function runWrite(taskFn, deadlineOpt) {
    if (writing) throw makeCodedError('TASK_MODULE_BUSY', 'TASK_MODULE_BUSY');
    assertCanExecute();
    writing = true;
    try {
      return await runGuarded(taskFn, deadlineOpt);
    } finally {
      writing = false;
    }
  }

  function setExecutionDeadline(ts) {
    if (ts === null || ts === undefined) {
      externalExecutionDeadline = null;
      return;
    }
    if (typeof ts !== 'number' || !Number.isFinite(ts)) {
      throw new TypeError('executionDeadline must be a finite timestamp or null');
    }
    externalExecutionDeadline = ts;
  }

  function assertCanExecute() {
    if (!checkOwnershipGuardSync()) {
      throw makeCodedError('BRIDGE_OWNERSHIP_LOST', 'BRIDGE_OWNERSHIP_LOST');
    }
    const effectiveDeadline = getEffectiveExecutionDeadline();
    if (effectiveDeadline !== null && Date.now() > effectiveDeadline) {
      throw makeCodedError('EXECUTION_DEADLINE_EXCEEDED', 'EXECUTION_DEADLINE_EXCEEDED');
    }
  }

  async function rollbackPrimitives(undoLog, canContinueFn) {
    const report = {
      ok: true,
      attempted: 0,
      succeeded: 0,
      failed: 0,
      errors: [],
    };
    if (!Array.isArray(undoLog) || undoLog.length === 0) return report;
    for (let i = undoLog.length - 1; i >= 0; i -= 1) {
      const entry = undoLog[i];
      if (!entry || typeof entry !== 'object') continue;
      if (typeof canContinueFn === 'function') {
        let allowed = false;
        try {
          allowed = Boolean(await canContinueFn());
        } catch (_guardErr) {
          allowed = false;
        }
        if (!allowed) {
          report.failed += 1;
          report.errors.push(
            entry.op + ':' + String(entry.id != null ? entry.id : i) + ':BRIDGE_OWNERSHIP_LOST',
          );
          break;
        }
      }
      report.attempted += 1;
      try {
        let stepOk = false;
        if (entry.op === 'delete_via') {
          if (eda && eda.pcb_PrimitiveVia && typeof eda.pcb_PrimitiveVia.delete === 'function') {
            stepOk = (await eda.pcb_PrimitiveVia.delete(entry.id)) !== false;
          }
        } else if (entry.op === 'delete_line') {
          if (eda && eda.pcb_PrimitiveLine && typeof eda.pcb_PrimitiveLine.delete === 'function') {
            stepOk = (await eda.pcb_PrimitiveLine.delete(entry.id)) !== false;
          }
        } else if (entry.op === 'delete_arc') {
          if (eda && eda.pcb_PrimitiveArc && typeof eda.pcb_PrimitiveArc.delete === 'function') {
            stepOk = (await eda.pcb_PrimitiveArc.delete(entry.id)) !== false;
          }
        } else if (entry.op === 'delete_fill') {
          if (eda && eda.pcb_PrimitiveFill && typeof eda.pcb_PrimitiveFill.delete === 'function') {
            stepOk = (await eda.pcb_PrimitiveFill.delete(entry.id)) !== false;
          }
        } else if (entry.op === 'delete_region') {
          const api =
            entry.backend === 'pcb_PrimitiveRegion'
              ? eda && eda.pcb_PrimitiveRegion
              : entry.backend === 'pcb_PrimitivePour'
                ? eda && eda.pcb_PrimitivePour
                : entry.backend === 'pcb_PrimitivePolyline'
                  ? eda && eda.pcb_PrimitivePolyline
                  : null;
          if (api && typeof api.delete === 'function') {
            stepOk = (await api.delete(entry.id)) !== false;
          }
        } else if (entry.op === 'restore_line') {
          if (eda && eda.pcb_PrimitiveLine && typeof eda.pcb_PrimitiveLine.modify === 'function') {
            stepOk = (await eda.pcb_PrimitiveLine.modify(entry.id, entry.prev)) !== false;
          }
        } else if (entry.op === 'restore_via') {
          if (eda && eda.pcb_PrimitiveVia && typeof eda.pcb_PrimitiveVia.modify === 'function') {
            stepOk = (await eda.pcb_PrimitiveVia.modify(entry.id, entry.prev)) !== false;
          }
        } else if (entry.op === 'recreate_line') {
          if (eda && eda.pcb_PrimitiveLine && typeof eda.pcb_PrimitiveLine.create === 'function') {
            const created = await eda.pcb_PrimitiveLine.create(
              entry.net,
              entry.layerId,
              entry.sx,
              entry.sy,
              entry.ex,
              entry.ey,
              entry.width,
              Boolean(entry.lock),
            );
            stepOk = created !== false && created !== null;
          }
        } else if (entry.op === 'recreate_via') {
          if (eda && eda.pcb_PrimitiveVia && typeof eda.pcb_PrimitiveVia.create === 'function') {
            const created = await eda.pcb_PrimitiveVia.create(
              entry.net,
              entry.x,
              entry.y,
              entry.hole,
              entry.diameter,
              entry.viaType,
              null,
              null,
              false,
            );
            stepOk = created !== false && created !== null;
          }
        }
        if (stepOk) {
          report.succeeded += 1;
        } else {
          report.failed += 1;
          report.errors.push(entry.op + ':' + String(entry.id != null ? entry.id : i) + ':FAILED');
        }
      } catch (stepErr) {
        report.failed += 1;
        report.errors.push(
          entry.op +
            ':' +
            String(entry.id != null ? entry.id : i) +
            ':' +
            (stepErr && stepErr.message ? stepErr.message : String(stepErr)),
        );
      }
    }
    report.ok = report.failed === 0;
    return report;
  }

