// @vitest-environment node
import { beforeEach, expect, test, vi } from 'vitest';

const board = { projectUuid: 'p1', documentUuid: 'board-1' };
let api, task, readEdaProjectContext, verifyCanvasBeforeWrite;
beforeEach(async () => {
  vi.resetModules();
  api = await import('panel:write');
  Object.assign(api.state, { txRunning: true, boardDirty: false, boardToken: 'token', loadedBoardIdentity: board });
  task = {
    setExecutionGuard: vi.fn(), setOwnershipGuard: vi.fn(),
    unpackEnvelope: raw => raw.inner ?? raw,
  };
  readEdaProjectContext = vi.fn().mockResolvedValue(board);
  verifyCanvasBeforeWrite = vi.fn();
  vi.stubGlobal('eprjphysTaskModule', task);
  vi.stubGlobal('readEdaProjectContext', readEdaProjectContext);
  vi.stubGlobal('sameCanvas', (a, b) => a.projectUuid === b.projectUuid && a.documentUuid === b.documentUuid);
  vi.stubGlobal('verifyCanvasBeforeWrite', verifyCanvasBeforeWrite);
  vi.stubGlobal('isConfirmedPatchResult', result => result.committed === true && result.ok === true);
});

test.each(['boardDirty', 'boardReadVersion', 'boardToken', 'loadedBoardIdentity'])(
  'a change to %s during preflight cancels the transaction before guards are installed',
  async field => {
    const wait = Promise.withResolvers();
    verifyCanvasBeforeWrite.mockReturnValue(wait.promise);
    const operation = api.beginCanvasWrite();
    api.state[field] = field === 'loadedBoardIdentity' ? { ...board } : 1;
    wait.resolve();
    await expect(operation).rejects.toThrow('已中止写入');
    expect(task.setExecutionGuard).not.toHaveBeenCalled();
    expect(task.setOwnershipGuard).not.toHaveBeenCalled();
  },
);

test('an active transaction checks live identity and releases both guards', async () => {
  let selected = true;
  const tx = await api.beginCanvasWrite(() => selected);
  const live = task.setExecutionGuard.mock.calls[0][0];
  const owns = task.setOwnershipGuard.mock.calls[0][0];
  expect(await live()).toBe(true);
  readEdaProjectContext.mockResolvedValue({ ...board, documentUuid: 'another' });
  expect(await live()).toBe(false);
  await expect(tx.assertCurrent()).rejects.toThrow('已中止写入');
  selected = false;
  expect(owns()).toBe(false);
  tx.release();
  expect(task.setExecutionGuard).toHaveBeenLastCalledWith(null);
  expect(task.setOwnershipGuard).toHaveBeenLastCalledWith(null);
});

test('the first guard is removed if installing the second one throws', async () => {
  task.setOwnershipGuard.mockImplementationOnce(() => { throw Error('host unavailable'); });
  await expect(api.beginCanvasWrite()).rejects.toThrow('host unavailable');
  expect(task.setExecutionGuard).toHaveBeenLastCalledWith(null);
  expect(task.setOwnershipGuard).toHaveBeenLastCalledWith(null);
});

test('mismatched host acknowledgements never confirm board changes', async () => {
  const tx = await api.beginCanvasWrite();
  const inner = { ok: true, committed: true, appliedCount: 1 };
  expect(tx.readResult({ ...inner, inner })).toBe(inner);
  for (const conflicting of [{ committed: false }, { rolledBack: true }, { appliedCount: 2 }]) {
    expect(() => tx.readResult({ ...inner, inner, ...conflicting })).toThrow('状态不一致');
  }
  tx.release();
});
