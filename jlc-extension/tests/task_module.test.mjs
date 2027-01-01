// @vitest-environment node
import assert from 'node:assert/strict';
import { test, vi } from 'vitest';

// Each EDA fixture gets its own module instance and transaction state.
async function loadModule(eda, enabled = true) {
  vi.resetModules();
  vi.stubGlobal('eda', eda);
  const module = enabled ? await import('panel:task-enabled') : await import('panel:task');
  return module.eprjphysTaskModule;
}

async function apply(mod, patches) {
  const res = await mod.handlers['/bridge/eprjphys/apply-patches']({ patches });
  return JSON.parse(res.eprjphysPatchJson);
}

const VIA = {
  kind: 'add_current_via', net: 'VCC_3V3', x_mil: 700, y_mil: 400, hole_mil: 12, diameter_mil: 24,
};

function makeLine(id, net, layer, sx, sy, ex, ey, w) {
  return {
    getState_PrimitiveId: () => id,
    getState_Net: () => net,
    getState_Layer: () => layer,
    getState_StartX: () => sx,
    getState_StartY: () => sy,
    getState_EndX: () => ex,
    getState_EndY: () => ey,
    getState_LineWidth: () => w,
  };
}

function makeEda(opts) {
  const log = [];
  const drcSeq = opts.drcSeq.slice();
  const eda = {
    pcb_Drc: { checkDetailed: async () => { log.push('drc'); return drcSeq.shift(); } },
    pcb_Document: {
      beginCommandGroup: async () => { log.push('begin'); return { groupId: 'g1' }; },
      commitCommandGroup: async (g) => { log.push('commit:' + g); },
      rollbackCommandGroup: async (g) => { log.push('rollback:' + g); },
    },
    pcb_PrimitiveVia: {
      create: async (...args) => { log.push('via:' + JSON.stringify(args)); },
    },
    pcb_PrimitivePour: { rebuildAllCopperRegions: async () => { log.push('pour'); } },
  };
  if (opts.lineApi !== false) {
    eda.pcb_PrimitiveLine = {
      getAll: async (net, layer) => {
        log.push('getAll:' + net + ':' + layer);
        return opts.lines || [];
      },
      modify: async (id, props) => { log.push('modify:' + id + ':' + props.lineWidth); },
    };
  }
  return { eda, log };
}

test('release blocks widening before native transaction', async () => {
  const { eda, log } = makeEda({ drcSeq: [] });
  const mod = await loadModule(eda, false);
  for (const kind of ['widen_trace', 'shove_trace']) {
    const result = await apply(mod, [VIA, { kind }]);
    assert.equal(result.committed, false);
    assert.equal(result.error, 'UNSUPPORTED_PATCH_KIND');
    assert.deepEqual(log, []);
  }
});

test('widen trace and DRC multiset rollback', async () => {
  const BASE_ERR = [
    { rule: 'Clearance', message: 'Track to Pad', layer: 1, x: 100.2, y: 200.4, primitiveId: 'a' },
    { rule: 'Clearance', message: 'Track to Pad', layer: 1, x: 100.2, y: 200.4, primitiveId: 'b' },
    { rule: 'Width', message: 'Track too narrow', layer: 1, x: 10, y: 10 },
  ];

  const out = {};

  // 1) widen_trace success + legacy via patch -> committed.
  {
    const lines = [
      makeLine('L_other', 'VCC_3V3', 1, 0, 0, 50, 0, 10),
      makeLine('L_target', 'VCC_3V3', 1, 600, 400, 200, 400, 20),
    ];
    const { eda, log } = makeEda({ lines, drcSeq: [{ errors: BASE_ERR }, { errors: BASE_ERR }] });
    const mod = await loadModule(eda);
    const r = await apply(mod, [
      { patch_id: 'p_widen_01', kind: 'widen_trace', net: 'VCC_3V3', layer: 'TopLayer',
        start_mil: [200, 400], end_mil: [600, 400], target_width_mil: 30 },
      { patch_id: 'legacy', net: 'VCC_3V3', x_mil: 700, y_mil: 400, hole_mil: 12,
        diameter_mil: 24 },
    ]);
    assert.equal(r.ok, true, JSON.stringify(r));
    assert.equal(r.committed, true);
    assert.equal(r.appliedCount, 2);
    assert.equal(r.results[0].status, 'applied');
    assert.equal(r.results[0].primitiveId, 'L_target');
    assert.ok(log.includes('modify:L_target:30'));
    assert.ok(log.includes('commit:g1'));
    out.widenCommitted = true;
  }

  // 2) DRC multiset: fix one error while introducing a different one -> rollback.
  {
    const after = [
      BASE_ERR[0],
      BASE_ERR[2],
      { rule: 'Clearance', message: 'Via to Track', layer: 1, x: 701, y: 400 },
    ];
    const { eda, log } = makeEda({ drcSeq: [{ errors: BASE_ERR }, { errors: after }] });
    const mod = await loadModule(eda);
    const r = await apply(mod, [VIA]);
    assert.equal(r.beforeErrors, 3);
    assert.equal(r.afterErrors, 3);
    assert.equal(r.ok, false, JSON.stringify(r));
    assert.equal(r.rolledBack, true);
    assert.equal(r.newErrors, 1);
    assert.equal(r.drcDiffMode, 'fingerprint');
    assert.ok(log.includes('rollback:g1'));
    out.multisetRollback = true;
  }

  // 3) Volatile primitive ids & sub-mil jitter do not trigger false rollback.
  {
    const jitter = BASE_ERR.map(
      (e, i) => Object.assign({}, e, { primitiveId: 'new' + i, x: e.x + 0.1 }),
    );
    const drcSeq = [{ errors: BASE_ERR }, { result: { errors: jitter } }];
    const { eda, log } = makeEda({ drcSeq });
    const mod = await loadModule(eda);
    const r = await apply(mod, [VIA]);
    assert.equal(r.ok, true, JSON.stringify(r));
    assert.equal(r.newErrors, 0);
    assert.ok(log.includes('commit:g1'));
    out.stableFingerprint = true;
  }

  // 4) Count-only reports may diagnose increases but cannot prove existing errors unchanged.
  {
    const { eda } = makeEda({ drcSeq: [{ errorCount: 0 }, { errorCount: 3 }] });
    const mod = await loadModule(eda);
    const r = await apply(mod, [VIA]);
    assert.equal(r.ok, false);
    assert.equal(r.rolledBack, true);
    assert.equal(r.drcDiffMode, 'count');
    assert.equal(r.drcIncomplete, true);
    const baseline = makeEda({ drcSeq: [{ errorCount: 2 }, { errorCount: 3 }] });
    const denied = await apply(await loadModule(baseline.eda), [VIA]);
    assert.equal(denied.error, 'BASELINE_DRC_INCOMPLETE');
    assert.deepEqual(baseline.log, ['drc']);
    out.countFallback = true;
  }

  // 5) Unrecognized DRC schema fields never collapse to empty key -> rollback on swap.
  {
    const beforeCustom = [{ customTag: 'ERR_A', region: 'left', primitiveId: 'p1' }];
    const afterCustom = [{ customTag: 'ERR_B', region: 'right', primitiveId: 'p2' }];
    const { eda, log } = makeEda({
      drcSeq: [{ errors: beforeCustom }, { errors: afterCustom }],
    });
    const mod = await loadModule(eda);
    const r = await apply(mod, [VIA]);
    assert.equal(r.ok, false, JSON.stringify(r));
    assert.equal(r.rolledBack, true);
    assert.equal(r.newErrors, 1);
    assert.ok(log.includes('rollback:g1'));
    out.unknownSchemaRollback = true;
  }

  // The same count cannot hide a new short, even under a nested result.
  for (const after of [
    { errorCount: 1 },
    { totalCount: 1, result: { violations: [{ rule: 'short', net: 'b' }] } },
  ]) {
    const before = { totalCount: 1, result: { violations: [{ rule: 'width', net: 'a' }] } };
    const { eda, log } = makeEda({ drcSeq: [before, after] });
    const mod = await loadModule(eda);
    const r = await apply(mod, [VIA]);
    assert.equal(r.committed, false);
    assert.equal(r.rolledBack, true);
    if (after.result) {
      assert.equal(r.newErrors, 1);
      assert.equal(r.drcDiffMode, 'fingerprint');
    } else {
      assert.equal(r.drcIncomplete, true);
    }
    assert.equal(log.includes('commit:g1'), false);
    assert.equal(mod.extractDrcInfo({ totalCount: 1, result: { errors: [] } }).incomplete, true);
  }

  // Simulate an edit before dispatch, a tab change during baseline/final DRC,
  // and one between two primitive writes. The second PCB must never be edited.
  for (const when of ['dirty', 'baseline', 'primitive', 'final']) {
    const { eda, log } = makeEda({ drcSeq: [] });
    const mod = await loadModule(eda);
    let current = 'A', checks = 0, writes = 0;
    mod.setExecutionGuard(async () => current === 'A' && when !== 'dirty');
    eda.pcb_Drc.checkDetailed = async () => {
      if (when === (++checks === 1 ? 'baseline' : 'final')) current = 'B';
      return [];
    };
    eda.pcb_PrimitiveVia.create = async () => {
      assert.equal(current, 'A');
      ++writes;
      if (when === 'primitive') current = 'B';
      return { primitiveId: 'via' };
    };
    const r = await apply(mod, [VIA, VIA]);
    assert.equal(r.error, 'BRIDGE_OWNERSHIP_LOST');
    assert.equal(r.committed, false);
    assert.equal(writes, {dirty:0, baseline:0, primitive:1, final:2}[when]);
    assert.equal(log.includes('commit:g1'), false);
    assert.equal(log.includes('rollback:g1'), writes > 0);
    assert.equal(mod.isIdle(), true);
    mod.setExecutionGuard(null);
  }

  {
    const { eda } = makeEda({ drcSeq: [] });
    const mod = await loadModule(eda);
    let current = 'A', created = 0;
    mod.setExecutionGuard(async () => current === 'A');
    eda.pcb_Drc.getAllDifferentialPairs = async () => { current = 'B'; return []; };
    eda.pcb_Drc.createDifferentialPair = async () => { ++created; };
    await assert.rejects(mod.syncDiffRules([{p: 'D+', n: 'D-'}], []), /BRIDGE_OWNERSHIP_LOST/);
    assert.equal(created, 0);
    assert.equal(mod.isIdle(), true);
    mod.setExecutionGuard(null);
  }

  {
    const { eda } = makeEda({ drcSeq: [[], BASE_ERR] });
    let attempts = 0;
    eda.pcb_Document.rollbackCommandGroup = async () => ++attempts > 1;
    const mod = await loadModule(eda);
    const r = await apply(mod, [VIA]);
    assert.equal(attempts, 1);
    assert.equal(r.error, 'ROLLBACK_FAILED');
    assert.equal(r.rolledBack, false);
    assert.equal(r.committed, false);
    eda.pcb_Drc.createDifferentialPair = async () => false;
    const rules = await mod.syncDiffRules([{p: 'D+', n: 'D-'}], []);
    assert.equal(rules.ok, false);
    assert.equal(rules.diffPairsCreated.length, 0);
  }

  assert.deepEqual(out, {
    widenCommitted: true,
    multisetRollback: true,
    stableFingerprint: true,
    countFallback: true,
    unknownSchemaRollback: true,
  });
}, 60000);

test('shove trace and copper strap apply and rollback', async () => {
  const MM_TO_MIL = 1 / 0.0254;

  function makeEda(opts) {
    const log = [];
    const drcSeq = opts.drcSeq.slice();
    let createSeq = 0;
    const eda = {
      pcb_Drc: { checkDetailed: async () => { log.push('drc'); return drcSeq.shift(); } },
      pcb_Document: {
        beginCommandGroup: async () => { log.push('begin'); return { groupId: 'g_t8' }; },
        commitCommandGroup: async (g) => { log.push('commit:' + g); },
        rollbackCommandGroup: async (g) => { log.push('rollback:' + g); },
      },
      pcb_PrimitiveVia: {
        create: async (...args) => { log.push('via:' + JSON.stringify(args)); },
      },
      pcb_PrimitivePour: { rebuildAllCopperRegions: async () => { log.push('pour'); } },
    };
    if (opts.lineApi !== false) {
      eda.pcb_PrimitiveLine = {
        getAll: async (net, layer) => {
          log.push('getAll:' + net + ':' + layer);
          return opts.lines || [];
        },
        modify: async (id, props) => {
          log.push('modify:' + id + ':' + Math.round(props.lineWidth));
          return true;
        },
      };
      if (opts.createApi !== false) {
        eda.pcb_PrimitiveLine.create = async (net, layer, sx, sy, ex, ey, w) => {
          createSeq += 1;
          const cid = 'L_new_' + createSeq;
          log.push('create:' + cid + ':' + net + ':' + layer + ':' + Math.round(w));
          return { getState_PrimitiveId: () => cid };
        };
      }
    }
    return { eda, log };
  }

  const SHOVE_PATCH = {
    patch_id: 'p_shove_01',
    kind: 'shove_trace',
    net: 'VCC_3V3',
    layer: 'TopLayer',
    target_width_mm: 0.6,
    routes_mm: [
      {
        original: [0, 0, 10, 0, 0.25],
        points: [[0, 0], [0.15, 0.15], [9.85, 0.15], [10, 0]],
        widths: [0.6, 0.6, 0.6],
      },
    ],
  };

  const STRAP_PATCH = {
    patch_id: 'p_strap_01',
    kind: 'add_copper_strap',
    net: 'VCC_3V3',
    layer: 'TopLayer',
    target_width_mm: 0.8,
    routes_mm: [
      {
        points: [[2, 5], [6, 5]],
        widths: [0.8],
        support: [[2, 5], [6, 5]],
      },
    ],
  };

  const BASE_ERR = [
    { rule: 'Clearance', message: 'Preexisting', layer: 1, x: 50, y: 50, primitiveId: 'e1' },
  ];

  const out = {};

  // 1) shove_trace apply + commit (2 shoulders created, main span modified).
  {
    const lines = [
      makeLine('L_shove', 'VCC_3V3', 1, 0, 0, 10 * MM_TO_MIL, 0, 0.25 * MM_TO_MIL),
    ];
    const { eda, log } = makeEda({ lines, drcSeq: [{ errors: BASE_ERR }, { errors: BASE_ERR }] });
    const mod = await loadModule(eda);
    const r = await apply(mod, [SHOVE_PATCH]);
    assert.equal(r.ok, true, JSON.stringify(r));
    assert.equal(r.committed, true);
    assert.equal(r.appliedCount, 1);
    assert.equal(r.results[0].status, 'applied');
    assert.equal(r.results[0].kind, 'shove_trace');
    assert.equal(r.results[0].primitiveId, 'L_shove');
    assert.equal(r.results[0].createdIds.length, 2);
    assert.ok(log.includes('commit:g_t8'));
    out.shoveCommitted = true;
  }

  // The pad-side chamfer shares the line transaction and never edits a PAD.
  for (const rollback of [false,true]) {
    const lines = [makeLine('line', 'VCC_3V3', 1, 0, 0, 10*MM_TO_MIL, 0, 0.25*MM_TO_MIL)];
    const {eda,log}=makeEda({lines,drcSeq:[{errors:[]},{errors:rollback ? BASE_ERR : []}]});
    const patch=JSON.parse(JSON.stringify(SHOVE_PATCH));
    patch.routes_mm[0].chamfers=[[[1,-0.125],[2,-0.3],[2,0.3],[1,0.125]]];
    let writes=0;
    eda.pcb_MathPolygon={createPolygon:tokens=>({tokens})};
    eda.pcb_PrimitiveFill={create:async(layer,shape,net,mode)=>{
      assert.equal(mode,0);
      assert.equal(shape.tokens[0],MM_TO_MIL);
      writes++;
      return {primitiveId:'fill1',net,layer};
    }};
    const result=await apply(await loadModule(eda),[patch]);
    assert.equal(writes,1,JSON.stringify(result));
    assert.equal(result.committed,!rollback);
    assert.ok(log.includes((rollback?'rollback':'commit')+':g_t8'));
  }

  // Mode A pure-fill bridge (including drifted host line within 2 mil tol):
  // verifies original LINE exists, creates FILL only, skips LINE.modify.
  for (const driftMil of [0, 0.5]) {
    const lines = [
      makeLine(
        'L_bridge', 'VCC_3V3', 1, driftMil, 0, 2 * MM_TO_MIL + driftMil, 0, 0.25 * MM_TO_MIL,
      ),
    ];
    const {eda, log} = makeEda({lines, drcSeq:[{errors:[]}, {errors:[]}]});
    const bridgePatch = {
      patch_id: 'p_bridge_01',
      kind: 'shove_trace',
      net: 'VCC_3V3',
      layer: 'TopLayer',
      target_width_mm: 0.65,
      routes_mm: [{
        original: [0, 0, 2, 0, 0.25],
        points: [[0, 0], [2, 0]],
        widths: [0.25],
        chamfers: [[[0.5, -0.35], [1.5, -0.16], [1.5, 0.16], [0.5, 0.35]]],
      }],
    };
    let fillWrites = 0;
    eda.pcb_MathPolygon = { createPolygon: tokens => ({ tokens }) };
    eda.pcb_PrimitiveFill = {
      create: async (layer, shape, net, mode) => {
        assert.equal(mode, 0);
        fillWrites++;
        return { primitiveId: 'fill_bridge_1', net, layer };
      },
      get: async id => (
        id === 'fill_bridge_1' ? { primitiveId: id, net: 'VCC_3V3', layer: 1 } : null
      ),
    };
    const r = await apply(await loadModule(eda), [bridgePatch]);
    assert.equal(r.ok, true, JSON.stringify(r));
    assert.equal(r.committed, true);
    assert.equal(fillWrites, 1);
    assert.equal(r.results[0].primitiveId, 'fill_bridge_1');
    assert.deepEqual(r.results[0].modifiedIds, []);
    assert.deepEqual(r.results[0].createdFillIds, ['fill_bridge_1']);
    assert.ok(!log.some(e => e.startsWith('modify:') || e.startsWith('create:')));
  }

  // add_teardrop_pour uses static pcb_PrimitiveFill(mode=0) with readback, no fan LINEs.
  {
    const tdPatch = {
      patch_id: 'p_td_01',
      kind: 'add_teardrop_pour',
      net: 'VCC_3V3',
      layer: 'TopLayer',
      polygon_mm: [[0, -0.3], [1, -0.15], [1, 0.15], [0, 0.3]],
      lines_mm: [[0, 0, 1, 0, 0.25]],
    };
    const m1 = makeEda({lines: [], drcSeq:[{errors:[]}]});
    const skipped = await apply(await loadModule(m1.eda), [tdPatch]);
    assert.equal(skipped.committed, false);
    assert.equal(skipped.results[0].reason, 'TEARDROP_POUR_API_UNAVAILABLE');
    assert.ok(!m1.log.some(e => e.startsWith('create:')));

    const m2 = makeEda({lines: [], drcSeq:[{errors:[]}, {errors:[]}]});
    m2.eda.pcb_MathPolygon = { createPolygon: tokens => ({ tokens }) };
    m2.eda.pcb_PrimitiveFill = {
      create: async (layer, shape, net, mode) => {
        assert.equal(mode, 0);
        return { primitiveId: 'fill_td_1', net, layer };
      },
      get: async id => ({ primitiveId: id, net: 'VCC_3V3', layer: 1 }),
    };
    const applied = await apply(await loadModule(m2.eda), [tdPatch]);
    assert.equal(applied.committed, true, JSON.stringify(applied));
    assert.equal(applied.results[0].primitiveId, 'fill_td_1');
    assert.deepEqual(applied.results[0].createdLineIds, []);
  }

  // 2) shove_trace rollback on new DRC error.
  {
    const lines = [
      makeLine('L_shove', 'VCC_3V3', 1, 0, 0, 10 * MM_TO_MIL, 0, 0.25 * MM_TO_MIL),
    ];
    const after = BASE_ERR.concat([
      { rule: 'Clearance', message: 'Shove Track to Pad', layer: 1, x: 120, y: 6 },
    ]);
    const { eda, log } = makeEda({ lines, drcSeq: [{ errors: BASE_ERR }, { errors: after }] });
    const mod = await loadModule(eda);
    const r = await apply(mod, [SHOVE_PATCH]);
    assert.equal(r.ok, false, JSON.stringify(r));
    assert.equal(r.committed, false);
    assert.equal(r.rolledBack, true);
    assert.equal(r.newErrors, 1);
    assert.ok(log.includes('rollback:g_t8'));
    out.shoveRollback = true;
  }

  // 3) add_copper_strap apply + commit.
  {
    const { eda, log } = makeEda({
      lines: [], drcSeq: [{ errors: BASE_ERR }, { errors: BASE_ERR }],
    });
    const mod = await loadModule(eda);
    const r = await apply(mod, [STRAP_PATCH]);
    assert.equal(r.ok, true, JSON.stringify(r));
    assert.equal(r.committed, true);
    assert.equal(r.appliedCount, 1);
    assert.equal(r.results[0].status, 'applied');
    assert.equal(r.results[0].kind, 'add_copper_strap');
    assert.equal(r.results[0].createdIds.length, 1);
    assert.ok(log.some((e) => e.startsWith('create:L_new_1:VCC_3V3:1:')));
    assert.ok(log.includes('commit:g_t8'));
    out.strapCommitted = true;
  }

  // 4) add_copper_strap rollback on new DRC error.
  {
    const after = BASE_ERR.concat([
      { rule: 'Clearance', message: 'Strap to Track', layer: 1, x: 160, y: 197 },
    ]);
    const { eda, log } = makeEda({ lines: [], drcSeq: [{ errors: BASE_ERR }, { errors: after }] });
    const mod = await loadModule(eda);
    const r = await apply(mod, [STRAP_PATCH]);
    assert.equal(r.ok, false, JSON.stringify(r));
    assert.equal(r.committed, false);
    assert.equal(r.rolledBack, true);
    assert.equal(r.newErrors, 1);
    assert.ok(log.includes('rollback:g_t8'));
    out.strapRollback = true;
  }

  // 5) Graceful skip when pcb_PrimitiveLine.create is unavailable.
  {
    const { eda } = makeEda({
      createApi: false,
      lines: [],
      drcSeq: [{ errors: BASE_ERR }],
    });
    const mod = await loadModule(eda);
    const r = await apply(mod, [SHOVE_PATCH, STRAP_PATCH]);
    assert.equal(r.ok, false);
    assert.equal(r.error, 'NO_PATCHES_APPLIED');
    assert.equal(r.results[0].status, 'skipped');
    assert.equal(r.results[0].reason, 'PRIMITIVE_LINE_API_UNAVAILABLE');
    assert.equal(r.results[1].status, 'skipped');
    assert.equal(r.results[1].reason, 'PRIMITIVE_LINE_API_UNAVAILABLE');
    out.gracefulSkip = true;
  }

  assert.deepEqual(out, {
    shoveCommitted: true,
    shoveRollback: true,
    strapCommitted: true,
    strapRollback: true,
    gracefulSkip: true,
  });
}, 60000);

test('physics comparison uses ext for chamfer pours', async () => {
  vi.stubGlobal('escapeHtml', String);
  vi.stubGlobal('fmtNum', String);
  const { PhysicsComparison } = await import('panel:comparison');
  const ring = [[0.5, -0.35], [1.5, -0.16], [1.5, 0.16], [0.5, 0.35]];
  const patch = {
    patch_id: 'p1', kind: 'shove_trace', net: 'VCC_3V3', layer: 'TopLayer',
    x_mm: 1, y_mm: 0, current_width_mm: 0.25, target_width_mm: 0.65,
    routes_mm: [{ original: [0, 0, 2, 0, 0.25], points: [[0, 0], [2, 0]],
                  widths: [0.25], chamfers: [ring] }],
  };
  const scene = {
    traces: [{ net: 'VCC_3V3', layer: 'TopLayer', x1: 0, y1: 0, x2: 2, y2: 0, w: 0.25 }],
    pours: [],
  };
  const pair = PhysicsComparison.geometry(
    { before: {}, after: {}, applied_patch_ids: ['p1'], skipped_patches: [] },
    [patch], scene,
  );
  assert.ok(Array.isArray(pair) && pair.length === 2);
  assert.equal(pair[1].scene.pours.length, 1);
  assert.deepEqual(pair[1].scene.pours[0].ext, ring);
  assert.equal('exterior' in pair[1].scene.pours[0], false);
});

test('widen trace supports inner layers, millimeter inputs, and multi-segment undoLog rollback', async () => {
  const MM_TO_MIL = 1 / 0.0254;
  const lines = [
    makeLine('L_in1_a', 'VCC_3V3', 15, 0, 0, 2 * MM_TO_MIL, 0, 8),
    makeLine('L_in1_b', 'VCC_3V3', 15, 2 * MM_TO_MIL, 0, 5 * MM_TO_MIL, 0, 10),
    makeLine('L_in2', 'VCC_3V3', 16, 0, 100, 200, 100, 12),
  ];

  // 1) Multi-segment mm widening on InnerLayer1 + single-segment on InnerLayer2.
  {
    const { eda, log } = makeEda({ lines, drcSeq: [{ errors: [] }, { errors: [] }] });
    const mod = await loadModule(eda);
    assert.equal(mod.resolveLayerId({ layer: 'InnerLayer1' }), 15);
    assert.equal(mod.resolveLayerId({ layer: 'InnerLayer2' }), 16);
    const r = await apply(mod, [
      {
        patch_id: 'p_in1',
        kind: 'widen_trace',
        net: 'VCC_3V3',
        layer: 'InnerLayer1',
        segments_mm: [[[0, 0], [2, 0]], [[2, 0], [5, 0]]],
        target_width_mm: 0.5,
      },
      {
        patch_id: 'p_in2',
        kind: 'widen_trace',
        net: 'VCC_3V3',
        layer: 'InnerLayer2',
        start_mil: [0, 100],
        end_mil: [200, 100],
        target_width_mil: 24,
      },
    ]);
    assert.equal(r.ok, true, JSON.stringify(r));
    assert.equal(r.committed, true);
    assert.deepEqual(r.results[0].primitiveIds, ['L_in1_a', 'L_in1_b']);
    assert.equal(r.results[0].segmentCount, 2);
    assert.equal(r.results[1].primitiveId, 'L_in2');
    assert.ok(log.includes('getAll:VCC_3V3:15'));
    assert.ok(log.includes('getAll:VCC_3V3:16'));
  }

  // 2) Multi-segment rollback replays restore_line for every modified segment when group rollback fails.
  {
    const newErr = [{ rule: 'Clearance', message: 'Track to Pad', layer: 15, x: 50, y: 0 }];
    const { eda, log } = makeEda({ lines, drcSeq: [{ errors: [] }, { errors: newErr }] });
    eda.pcb_Document.rollbackCommandGroup = async () => false;
    const mod = await loadModule(eda);
    const r = await apply(mod, [
      {
        patch_id: 'p_rb',
        kind: 'widen_trace',
        net: 'VCC_3V3',
        layer: 'InnerLayer1',
        segments_mil: [[[0, 0], [2 * MM_TO_MIL, 0]], [[2 * MM_TO_MIL, 0], [5 * MM_TO_MIL, 0]]],
        target_width_mil: 20,
      },
    ]);
    assert.equal(r.committed, false);
    assert.equal(r.error, 'ROLLBACK_FAILED');
    assert.deepEqual(
      log.filter((entry) => entry.startsWith('modify:')),
      ['modify:L_in1_a:20', 'modify:L_in1_b:20', 'modify:L_in1_b:10', 'modify:L_in1_a:8'],
    );
  }
});

test('uint8ToBase64Safe matches bit-for-bit across Buffer.from and chunked btoa paths', async () => {
  vi.resetModules();
  vi.stubGlobal('eda', {});
  const { helpers } = await import('panel:task');
  const { uint8ToBase64Safe } = helpers;

  function makePatternBytes(length) {
    const buf = new Uint8Array(length);
    for (let i = 0; i < length; i += 1) {
      buf[i] = (i * 131 + 17) & 0xff;
    }
    return buf;
  }

  const lengths = [0, 1, 2, 3, 12287, 12288, 12289, 15 * 1024 * 1024];
  const origBuffer = globalThis.Buffer;
  const origBtoa = globalThis.btoa;

  try {
    for (const len of lengths) {
      const input = makePatternBytes(len);
      const expected = origBuffer.from(input.buffer, input.byteOffset, input.byteLength).toString('base64');

      // 1) Native Buffer.from path
      globalThis.Buffer = origBuffer;
      const viaBuffer = uint8ToBase64Safe(input);
      assert.equal(viaBuffer, expected, `Buffer.from mismatch at length ${len}`);

      // 2) Chunked btoa path (when Buffer is absent)
      globalThis.Buffer = undefined;
      globalThis.btoa = origBtoa;
      const viaBtoa = uint8ToBase64Safe(input);
      assert.equal(viaBtoa, expected, `chunked btoa mismatch at length ${len}`);
    }

    // Subarray with non-zero byteOffset must encode only the view slice
    const parent = makePatternBytes(64);
    const view = parent.subarray(7, 41);
    const expectedView = origBuffer.from(view.buffer, view.byteOffset, view.byteLength).toString('base64');
    globalThis.Buffer = origBuffer;
    assert.equal(uint8ToBase64Safe(view), expectedView);
    globalThis.Buffer = undefined;
    assert.equal(uint8ToBase64Safe(view), expectedView);

    // Fallback error when neither Buffer.from nor btoa is available
    globalThis.Buffer = undefined;
    globalThis.btoa = undefined;
    assert.throws(() => uint8ToBase64Safe(new Uint8Array([1, 2, 3])), /BASE64_ENCODER_UNAVAILABLE/);
  } finally {
    globalThis.Buffer = origBuffer;
    globalThis.btoa = origBtoa;
  }
}, 60000);

test('bytesContainSchematicPayload detects all markers across offsets and rejects PCB-only buffers', async () => {
  vi.resetModules();
  vi.stubGlobal('eda', {});
  const { helpers } = await import('panel:task');
  const { bytesContainSchematicPayload } = helpers;

  const encoder = new TextEncoder();
  const markers = ['.esch2', '.esch', 'SHEET/', 'SCH_PAGE', '"docType":"SCHEMATIC"', '"SCHEMATIC"'];
  const MAX_SCAN = 4 * 1024 * 1024;
  const CHUNK_BOUNDARY = 0x8000;
  const origBuffer = globalThis.Buffer;

  try {
    for (const useBuffer of [true, false]) {
      globalThis.Buffer = useBuffer ? origBuffer : undefined;
      const mode = useBuffer ? 'Buffer' : 'Uint8Array';

      assert.equal(bytesContainSchematicPayload(null), false, `${mode}: null`);
      assert.equal(bytesContainSchematicPayload(undefined), false, `${mode}: undefined`);
      assert.equal(bytesContainSchematicPayload(new Uint8Array(0)), false, `${mode}: empty`);

      // PCB-only 4 MiB buffer with no schematic markers
      const pcbOnly = new Uint8Array(MAX_SCAN);
      pcbOnly.fill(0x41); // 'A'
      pcbOnly.set(encoder.encode('PK\x03\x04PCB/board.epcb2'), 0);
      assert.equal(bytesContainSchematicPayload(pcbOnly), false, `${mode}: pcb-only`);

      for (const marker of markers) {
        const markerBytes = encoder.encode(marker);

        // 1) Offset 0
        const atStart = new Uint8Array(64);
        atStart.set(markerBytes, 0);
        assert.equal(bytesContainSchematicPayload(atStart), true, `${mode}: marker ${marker} at offset 0`);

        // 2) Spanning a 32 KiB (0x8000) chunk boundary
        const acrossChunk = new Uint8Array(CHUNK_BOUNDARY + 64);
        acrossChunk.fill(0x20);
        acrossChunk.set(markerBytes, CHUNK_BOUNDARY - Math.floor(markerBytes.length / 2));
        assert.equal(bytesContainSchematicPayload(acrossChunk), true, `${mode}: marker ${marker} across 32 KiB boundary`);

        // 3) Ending exactly at the 4 MiB scan bound
        const nearLimit = new Uint8Array(MAX_SCAN + 128);
        nearLimit.fill(0x20);
        nearLimit.set(markerBytes, MAX_SCAN - markerBytes.length);
        assert.equal(bytesContainSchematicPayload(nearLimit), true, `${mode}: marker ${marker} at 4 MiB bound`);

        // 4) Beyond the 4 MiB scan bound must not match
        const beyondLimit = new Uint8Array(MAX_SCAN + 128);
        beyondLimit.fill(0x20);
        beyondLimit.set(markerBytes, MAX_SCAN);
        assert.equal(bytesContainSchematicPayload(beyondLimit), false, `${mode}: marker ${marker} beyond 4 MiB bound`);
      }
    }
  } finally {
    globalThis.Buffer = origBuffer;
  }
});

test('read-project-pinout skips PCB-only archive candidate and encodes schematic archive identically', async () => {
  const encoder = new TextEncoder();
  const pcbBytes = new Uint8Array(1024);
  pcbBytes.set(encoder.encode('PK\x03\x04PCB/only_board.epcb2'), 0);

  const schBytes = new Uint8Array(25000);
  for (let i = 0; i < schBytes.length; i += 1) schBytes[i] = (i * 73 + 11) & 0xff;
  schBytes.set(encoder.encode('PK\x03\x04SHEET/main.esch2'), 12280);

  const eda = {
    sys_FileManager: {
      getSchematicFile: async () => ({ name: 'pcb_only.epro2', arrayBuffer: async () => pcbBytes.buffer }),
      getProjectFile: async () => ({ name: 'demo.epro2', arrayBuffer: async () => schBytes.buffer }),
    },
  };
  const mod = await loadModule(eda, false);
  const res = await mod.handlers['/bridge/eprjphys/read-project-pinout']({ projectName: 'demo' });
  const parsed = JSON.parse(res.eprjphysPinoutJson);

  assert.equal(parsed.ok, true);
  assert.equal(parsed.source, 'sys_project_archive');
  assert.equal(parsed.eda_netlist.archive_filename, 'demo.epro2');
  assert.equal(parsed.eda_netlist.archive_base64, Buffer.from(schBytes).toString('base64'));
  assert.ok(parsed.diag.attempts.some((a) => a.step === 'sys_FileManager.getSchematicFile' && a.status === 'pcb_only_no_schematic_entries'));
  assert.ok(parsed.diag.attempts.some((a) => a.step === 'sys_FileManager.getProjectFile' && a.status === 'ok'));
});

test('extractDrcInfo matches BridgeProtocol.normalizeHostDrcResult across incompleteness flags and envelopes', async () => {
  const { BridgeProtocol } = await import('panel:protocol');
  const mod = await loadModule({}, false);

  const payloads = [
    null,
    undefined,
    -1,
    0,
    3,
    [],
    [{ rule: 'Clearance', net: 'GND', layerName: 'TopLayer', title: 'Spacing', x: 1, y: 2 }],
    { ok: false, violations: [{ rule: 'R1' }] },
    { complete: false, violations: [] },
    { drcComplete: false, errors: [] },
    { incomplete: true, errors: [] },
    { drcIncomplete: true, errors: [] },
    { cancelled: true, items: [] },
    { error: 'DRC_FAILED', list: [] },
    { truncated: true, violations: [{ rule: 'R2' }] },
    { hasMore: true, violations: [{ rule: 'R3' }] },
    { failedItems: 2, violations: [] },
    { state: 'incomplete', violations: [] },
    { state: 'running', violations: [] },
    { state: 'failed', totalCount: 0 },
    { state: 'failed', violations: [] },
    { state: 'passed', violations: [] },
    { totalCount: 3, violations: [{ rule: 'R4' }] },
    { errorCount: 1, violations: [{ rule: 'R5' }, { rule: 'R6' }] },
    { errorCount: 2 },
    { count: 0 },
    { total: 4 },
    { totalCount: 1, result: { errors: [{ rule: 'R7', layerId: 1, position: { x: 10, y: 20 } }] } },
    { totalCount: 2, result: { errors: [{ rule: 'R8' }] } },
    { ok: false, result: { violations: [{ rule: 'R9' }] } },
    { result: { truncated: true, violations: [{ rule: 'R10' }] } },
  ];

  for (const raw of payloads) {
    const taskInfo = mod.extractDrcInfo(raw);
    const protoInfo = BridgeProtocol.normalizeHostDrcResult(raw);
    assert.equal(taskInfo.incomplete, protoInfo.incomplete, `incomplete mismatch for ${JSON.stringify(raw)}`);
    assert.equal(taskInfo.count, protoInfo.count, `count mismatch for ${JSON.stringify(raw)}`);
    assert.equal(protoInfo.ok, !protoInfo.incomplete, `ok/incomplete invariant for ${JSON.stringify(raw)}`);
  }
});

