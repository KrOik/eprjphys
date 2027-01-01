// @vitest-environment node
import assert from 'node:assert/strict';
import ts from 'typescript';
import wideningSource from '../iframe/src/js/physics_widen.js?raw';
import { expect, test, vi } from 'vitest';

const MIL_PER_MM = 1 / 0.0254;

async function loadTaskModule(eda) {
  vi.resetModules();
  vi.stubGlobal('eda', eda);
  const mod = await import('panel:task-enabled');
  return mod.eprjphysTaskModule;
}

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

function makeHostEda(lines, calls, opts = {}) {
  const eda = {
    pcb_Drc: { checkDetailed: async () => [] },
    pcb_Document: {
      beginCommandGroup: async () => ({ groupId: 'g1' }),
      commitCommandGroup: async () => true,
      rollbackCommandGroup: async () => true,
    },
    pcb_PrimitivePour: { rebuildAllCopperRegions: async () => true },
  };
  if (opts.lineApi !== false) {
    eda.pcb_PrimitiveLine = {
      getAll: async (net, layer) => {
        calls.push(['getAll', net, layer]);
        return lines;
      },
      modify: async (id, props) => {
        calls.push(['modify', id, props.lineWidth]);
        return true;
      },
    };
  }
  return eda;
}

async function applyPatch(mod, patch) {
  const env = await mod.handlers['/bridge/eprjphys/apply-patches']({ patches: [patch] });
  return JSON.parse(env.eprjphysPatchJson);
}

test('task module widening handles single-segment, multi-segment, mm, and inner layers', async () => {
  const calls = [];
  const lines = [
    makeLine('L1', 'VCC', 1, 0, 0, 100, 0, 8),
    { primitiveId: 'L2', startX: 0, startY: 50, endX: 100, endY: 50, lineWidth: 8,
      layer: 1, net: 'VCC' },
    makeLine('L_in1_a', 'VCC', 15, 0, 0, 50, 0, 6),
    makeLine('L_in1_b', 'VCC', 15, 50, 0, 120, 0, 8),
    makeLine('L_in2', 'VCC', 16, 10 * MIL_PER_MM, 2 * MIL_PER_MM, 20 * MIL_PER_MM, 2 * MIL_PER_MM, 10),
  ];

  const mod = await loadTaskModule(makeHostEda(lines, calls));
  assert.equal(mod.resolveLayerId({ layer: 'InnerLayer1' }), 15);
  assert.equal(mod.resolveLayerId({ layer: 'InnerLayer2' }), 16);

  // Single-segment reversed endpoint order
  const revRes = await applyPatch(mod, {
    kind: 'widen_trace', net: 'VCC', layer: 'TopLayer',
    start_mil: [100, 50], end_mil: [0, 50], target_width_mil: 20,
  });
  assert.equal(revRes.committed, true);
  assert.equal(revRes.results[0].status, 'applied');
  assert.equal(revRes.results[0].primitiveId, 'L2');
  assert.equal(revRes.results[0].fromWidthMil, 8);
  assert.equal(revRes.results[0].toWidthMil, 20);

  // Millimeter endpoints and target_width_mm
  const mmRes = await applyPatch(mod, {
    kind: 'widen_trace', net: 'VCC', layer: 'TopLayer',
    start_mm: [0, 0], end_mm: [100 / MIL_PER_MM, 0], target_width_mm: 0.5,
  });
  assert.equal(mmRes.committed, true);
  assert.equal(mmRes.results[0].status, 'applied');
  assert.equal(mmRes.results[0].primitiveId, 'L1');
  assert.ok(Math.abs(mmRes.results[0].toWidthMil - 0.5 * MIL_PER_MM) < 1e-6);

  // Multi-segment on InnerLayer1 with duplicate segment entry deduplicated
  const multiMilRes = await applyPatch(mod, {
    kind: 'widen_trace', net: 'VCC', layer: 'InnerLayer1',
    segments_mil: [[[0, 0], [50, 0]], [[50, 0], [0, 0]], [[50, 0], [120, 0]]],
    target_width_mil: 18,
  });
  assert.equal(multiMilRes.committed, true);
  assert.equal(multiMilRes.results[0].status, 'applied');
  assert.deepEqual(multiMilRes.results[0].primitiveIds, ['L_in1_a', 'L_in1_b']);
  assert.equal(multiMilRes.results[0].segmentCount, 2);

  // Millimeter midpoint + params.target_width_mm on InnerLayer2
  const inner2Res = await applyPatch(mod, {
    kind: 'widen_trace', net: 'VCC', layer: 'InnerLayer2',
    x_mm: 15, y_mm: 2, params: { target_width_mm: 0.6 },
  });
  assert.equal(inner2Res.committed, true);
  assert.equal(inner2Res.results[0].status, 'applied');
  assert.equal(inner2Res.results[0].primitiveId, 'L_in2');
  assert.ok(Math.abs(inner2Res.results[0].toWidthMil - 0.6 * MIL_PER_MM) < 1e-6);

  // Skip/error reason codes preserved
  const notFound = await applyPatch(mod, {
    kind: 'widen_trace', net: 'VCC', layer: 'TopLayer',
    start_mil: [500, 500], end_mil: [600, 500], target_width_mil: 20,
  });
  assert.equal(notFound.committed, false);
  assert.equal(notFound.results[0].reason, 'TRACE_SEGMENT_NOT_FOUND');

  const notWider = await applyPatch(mod, {
    kind: 'widen_trace', net: 'VCC', x_mil: 50, y_mil: 0, target_width_mil: 6,
  });
  assert.equal(notWider.results[0].reason, 'NOT_A_WIDENING');

  const noWidth = await applyPatch(mod, {
    kind: 'widen_trace', net: 'VCC', x_mil: 50, y_mil: 0,
  });
  assert.equal(noWidth.results[0].reason, 'INVALID_TARGET_WIDTH');

  const noApiMod = await loadTaskModule(makeHostEda([], [], { lineApi: false }));
  const noApi = await applyPatch(noApiMod, {
    kind: 'widen_trace', net: 'VCC', x_mil: 50, y_mil: 0, target_width_mil: 20,
  });
  assert.equal(noApi.results[0].reason, 'PRIMITIVE_LINE_API_UNAVAILABLE');

  expect(calls).toContainEqual(['getAll', 'VCC', 1]);
  expect(calls).toContainEqual(['getAll', 'VCC', 15]);
  expect(calls).toContainEqual(['getAll', 'VCC', 16]);
  assert.deepEqual(calls.filter((c) => c[0] === 'modify'), [
    ['modify', 'L2', 20],
    ['modify', 'L1', 0.5 * MIL_PER_MM],
    ['modify', 'L_in1_a', 18],
    ['modify', 'L_in1_b', 18],
    ['modify', 'L_in2', 0.6 * MIL_PER_MM],
  ]);
});

test('isPatchSelectable reflects trace API availability and feature flag', async () => {
  vi.resetModules();
  vi.stubGlobal('MIL_PER_MM', MIL_PER_MM);
  vi.stubGlobal('hasEda', () => typeof globalThis.eda !== 'undefined' && globalThis.eda !== null);
  vi.stubGlobal('canLocateBoardInEda', () => true);
  vi.stubGlobal('eda', {
    pcb_PrimitiveLine: { getAll: async () => [], modify: async () => true },
  });
  const api = await import('panel:widen');
  api.mocks.traceWideningEnabled = () => true;
  assert.equal(api.isPatchSelectable({ kind: 'widen_trace' }), true);
  assert.equal(api.isPatchSelectable({ kind: 'add_current_via', native_supported: true }), true);
  vi.stubGlobal('eda', {});
  vi.stubGlobal('canLocateBoardInEda', () => false);
  assert.equal(api.isPatchSelectable({ kind: 'widen_trace' }), false);
});

test('physics_widen delegates to apply-patches handler and omits duplicate widening engine', () => {
  const source = ts.createSourceFile('physics_widen.js', wideningSource, ts.ScriptTarget.Latest,
    true, ts.ScriptKind.JS);
  const fnNames = source.statements
    .filter(ts.isFunctionDeclaration)
    .map((node) => node.name?.text);
  for (const removed of [
    'wtLayerId', 'wtState', 'wtLineGeometry', 'wtPointSegDist',
    'findMatchingTraceLine', 'applyWidenTracePatchNative',
  ]) {
    expect(fnNames).not.toContain(removed);
  }

  const handler = source.statements.find((node) => ts.isFunctionDeclaration(node)
    && node.name?.text === 'handleApplySelectedPatches');
  const apply = source.statements.find((node) => ts.isFunctionDeclaration(node)
    && node.name?.text === 'applyPhysicalPatches');
  const entry = handler.body.statements[0];
  expect(ts.isReturnStatement(entry) && ts.isCallExpression(entry.expression)).toBe(true);
  expect(entry.expression.expression.getText(source)).toBe(apply.name.text);
  expect(entry.expression.arguments[0].kind).toBe(ts.SyntaxKind.NullKeyword);

  const calls = [];
  const forbidden = new Set([
    'eda.pcb_Document.beginCommandGroup',
    'eda.pcb_Document.commitCommandGroup',
    'eda.pcb_Document.rollbackCommandGroup',
    'eda.pcb_PrimitiveVia.create',
    'eda.pcb_PrimitivePour.rebuildAllCopperRegions',
    'applyWidenTracePatchNative',
  ]);
  function visit(node) {
    if (ts.isCallExpression(node)) {
      const name = node.expression.getText(source);
      calls.push(name);
      expect(forbidden.has(name)).toBe(false);
    }
    ts.forEachChild(node, visit);
  }
  visit(apply.body);
  expect(calls).toContain('beginCanvasWrite');
  expect(calls).toContain('handler');
  expect(wideningSource).toContain("'/bridge/eprjphys/apply-patches'");
});
