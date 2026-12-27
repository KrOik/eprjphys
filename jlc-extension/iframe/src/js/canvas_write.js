  // One transaction owns both guards until the handler has settled. Own writes
  // may emit primitive events, so after preflight check identity, not file bytes.
  async function beginCanvasWrite(ownsPlan = () => true) {
    const task = eprjphysTaskModule;
    const identity = state.loadedBoardIdentity;
    const token = state.boardToken;
    const read = state.boardReadVersion;
    const owns = () => state.txRunning && !state.boardDirty && token && state.boardToken === token &&
      state.loadedBoardIdentity === identity && state.boardReadVersion === read && ownsPlan();
    async function live() {
      return Boolean(owns() && sameCanvas(identity, await readEdaProjectContext()) && owns());
    }
    async function assertCurrent() {
      if (!await live()) throw new Error('PCB 已切换或重新同步，已中止写入。');
    }
    function readResult(raw, patches = undefined) {
      const result = task.unpackEnvelope ? task.unpackEnvelope(raw, 'eprjphysPatchJson') : raw;
      if (raw !== result && raw?.ok !== undefined &&
          (isConfirmedPatchResult(raw, patches) !== isConfirmedPatchResult(result, patches) ||
           raw.committed !== result?.committed || raw.rolledBack !== result?.rolledBack ||
           raw.appliedCount !== result?.appliedCount)) {
        throw new Error('宿主返回的改板状态不一致，请重新同步 PCB。');
      }
      return result;
    }
    if (!owns() || !identity?.documentUuid || typeof task?.setExecutionGuard !== 'function' ||
        typeof task.setOwnershipGuard !== 'function') throw new Error('无法确认写入目标，请重新同步 PCB 并检查扩展版本。');
    await verifyCanvasBeforeWrite();
    await assertCurrent();
    let released = false;
    const release = () => {
      if (released) return;
      released = true;
      try { task.setExecutionGuard(null); } finally { task.setOwnershipGuard(null); }
    };
    task.setExecutionGuard(live);
    try {
      task.setOwnershipGuard(owns);
      return { task, assertCurrent, readResult, release };
    } catch (err) {
      release();
      throw err;
    }
  }
