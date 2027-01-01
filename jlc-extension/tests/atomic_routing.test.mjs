// @vitest-environment node
import assert from 'node:assert/strict';
import { test, vi } from 'vitest';
import { eprjphysHotUpdate } from 'panel:sync';
import { eprjphysTaskModule } from 'panel:task';

const route = { kind: 'route_anchor_span', patch_id: 'route', net: 'P', layer_id: 1,
  tracks_mil: [{ lines: [[0, 0, 100, 0, 6]] }] };
const tune = { kind: 'meander_trace', patch_id: 'tune', net: 'N', layer_id: 1,
  original_mil: [0, 10, 100, 10, 6], lines_mil: [[0, 10, 50, 20, 6], [50, 20, 100, 10, 6]] };
const original = { id: 'old', net: 'N', layer: 1, startX: 0, startY: 10, endX: 100, endY: 10, width: 6 };
const confirm = eprjphysHotUpdate.isConfirmedPatchResult;

function host(reports = [[], []]) {
  const board = new Map([['old', original]]);
  let saved, seq = 0;
  const log = [];
  const eda = {
    pcb_Document: {
      beginCommandGroup: async () => { log.push('begin'); saved = new Map(board); return 'g'; },
      commitCommandGroup: async id => { log.push('commit:' + id); return true; },
      rollbackCommandGroup: async id => {
        log.push('rollback:' + id);
        board.clear();
        saved.forEach((line, key) => board.set(key, line));
        return true;
      },
    },
    pcb_PrimitiveLine: {
      getAll: async net => [...board.values()].filter(line => line.net === net),
      delete: async id => board.delete(id),
      create: async (net, layer, startX, startY, endX, endY, width) => {
        const id = 'L' + ++seq;
        board.set(id, { id, net, layer, startX, startY, endX, endY, width });
        return seq === 1 ? id : { primitiveId: id };
      },
    },
    pcb_PrimitivePour: { rebuildAllCopperRegions: async () => true },
    pcb_Drc: { checkDetailed: async () => reports.shift() },
  };
  async function apply(patches = [route, tune]) {
    vi.stubGlobal('eda', eda);
    try {
      const raw = await eprjphysTaskModule.handlers['/bridge/eprjphys/apply-patches']({
        patches, pruneOnDrcError: true,
      });
      return JSON.parse(raw.eprjphysPatchJson);
    } finally {
      vi.unstubAllGlobals();
    }
  }
  return { eda, log, board, apply };
}

test('route and tuning commit together and receipts must cover the exact request', async () => {
  const { apply, board, log } = host();
  const r = await apply();
  assert.deepEqual(log, ['begin', 'commit:g']);
  assert.deepEqual([...board.keys()], ['L1', 'L2', 'L3']);
  assert.deepEqual(r.results[0].primitiveIds, ['L1']);
  assert.equal(confirm(r, [route, tune]), true);
  for (const change of [{ skippedCount: 1 }, { uncertain: true }, { drcComplete: false },
    { results: r.results.slice().reverse() }, { results: undefined }, { prunedCount: 1 },
    { appliedCount: 1, results: r.results.slice(0, 1) }]) {
    assert.equal(confirm({ ...r, ...change }, [route, tune]), false);
  }
  assert.equal(confirm({ ...r, skippedCount: 1 }), false);
});

test('missing targets, unsupported arcs, lookup failures and partial native writes restore the board', async () => {
  for (const [reason, patch, setup] of [
    ['TRACE_SEGMENT_NOT_FOUND', { ...tune, net: 'absent' }],
    ['TRACE_SEGMENT_NOT_FOUND', { ...route, replace_existing_span: true, old_segments_mil: [[1, 50, 60, 50]] }],
    ['PRIMITIVE_ARC_API_UNAVAILABLE', { ...tune, arcs_mil: [[0, 10, 100, 10, 90, 6]] }],
    ['TRACE_LOOKUP_FAILED', tune, api => { api.getAll = async () => { throw Error('lookup'); }; }],
    ['MEANDER_LINE_CREATE_FAILED', tune, api => {
      const create = api.create;
      api.create = async (...args) => args[0] === 'P' ? create(...args) : undefined;
    }],
    ['native failure', tune, api => { api.delete = async () => { throw Error('native failure'); }; }],
  ]) {
    const { eda, apply, board, log } = host();
    setup?.(eda.pcb_PrimitiveLine);
    const r = await apply([route, patch, route]);
    assert.equal(r.error, reason);
    assert.equal(r.ok, false);
    assert.equal(r.committed, false);
    assert.equal(r.rolledBack, true);
    assert.equal(r.appliedCount, 0);
    assert.deepEqual([...board.values()], [original]);
    assert.deepEqual(log, ['begin', 'rollback:g']);
  }
});

test('incomplete baseline prevents writing, post-check failure never retries a subset', async () => {
  for (const invalid of [0, { errors: [], complete: false }, { errors: [], state: 'pending' },
    { result: { errors: [], drcIncomplete: true } }, { errors: [], totalCount: 1 }]) {
    const before = host([invalid]);
    assert.equal((await before.apply()).error, 'BASELINE_DRC_INCOMPLETE');
    assert.deepEqual(before.log, []);
    const after = host([[], invalid]);
    assert.equal((await after.apply()).drcIncomplete, true);
    assert.deepEqual(after.log, ['begin', 'rollback:g']);
    assert.deepEqual([...after.board.values()], [original]);
  }
  const tx = host([[], [{ rule: 'clearance', primitiveId: 'L1' }]]);
  assert.equal((await tx.apply()).rolledBack, true);
  assert.deepEqual(tx.log, ['begin', 'rollback:g']);
});

test('ambiguous transaction acknowledgements cannot confirm a write or a rollback', async () => {
  const { eda, apply, board } = host();
  eda.pcb_Document.commitCommandGroup = async () => undefined;
  const undo = eda.pcb_Document.rollbackCommandGroup;
  eda.pcb_Document.rollbackCommandGroup = async id => { await undo(id); };
  const r = await apply();
  assert.equal(r.ok, false);
  assert.equal(r.rolledBack, false);
  assert.equal(r.uncertain, true);
  assert.deepEqual([...board.values()], [original]);
});

test('ordinary via batches retain partial acceptance', async () => {
  const { eda, apply } = host();
  eda.pcb_PrimitiveVia = { create: async () => ({ id: 'V' }) };
  const patches = [{ kind: 'add_current_via', net: 'GND', x_mil: 20, y_mil: 30, hole_mil: 12, diameter_mil: 24 },
    { kind: 'unsupported' }];
  const r = await apply(patches);
  assert.equal(r.skippedCount, 1);
  assert.equal(confirm(r, patches), true);
});
