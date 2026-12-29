import assert from 'node:assert/strict';
import ts from 'typescript';
import wideningSource from '../iframe/src/js/physics_widen.js?raw';
import { expect, test, vi } from 'vitest';

test('native widening resolves layer and matches both endpoint orders', async () => {
  const calls = [];
  const lines = [
    { getState_PrimitiveId: () => 'L1', getState_StartX: () => 0, getState_StartY: () => 0,
      getState_EndX: () => 100, getState_EndY: () => 0, getState_LineWidth: () => 8,
      getState_Layer: () => 1, getState_Net: () => 'VCC' },
    { primitiveId: 'L2', startX: 0, startY: 50, endX: 100, endY: 50, lineWidth: 8,
      layer: 1, net: 'VCC' },
  ];
  vi.stubGlobal('eda', {
    pcb_PrimitiveLine: {
      getAll: async (net, layer) => { calls.push(['getAll', net, layer]); return lines; },
      modify: async (id, props) => { calls.push(['modify', id, props.lineWidth]); },
    },
  });
  const MIL_PER_MM = 39.37007874;
  const hasEda = () => typeof globalThis.eda !== 'undefined' && globalThis.eda !== null;
  vi.stubGlobal('MIL_PER_MM', MIL_PER_MM);
  vi.stubGlobal('hasEda', hasEda);
  vi.stubGlobal('canLocateBoardInEda', () => true);
  const api = await import('panel:widen');
  api.mocks.traceWideningEnabled = () => true;
  const out = {};
  out.applied = await api.applyWidenTracePatchNative({
    kind: 'widen_trace', net: 'VCC', layer: 'TopLayer',
    start_mil: [100, 50], end_mil: [0, 50], target_width_mil: 20 });
  out.mm = await api.applyWidenTracePatchNative({
    kind: 'widen_trace', net: 'VCC', layer: 'TopLayer',
    start_mm: [0, 0], end_mm: [100 / MIL_PER_MM, 0], target_width_mm: 0.5 });
  out.notFound = await api.applyWidenTracePatchNative({
    kind: 'widen_trace', net: 'VCC', layer: 'TopLayer',
    start_mil: [500, 500], end_mil: [600, 500], target_width_mil: 20 });
  out.notWider = await api.applyWidenTracePatchNative({
    kind: 'widen_trace', net: 'VCC', x_mil: 50, y_mil: 0, target_width_mil: 6 });
  out.noWidth = await api.applyWidenTracePatchNative({
    kind: 'widen_trace', net: 'VCC', x_mil: 50, y_mil: 0 });
  out.selectableWiden = api.isPatchSelectable({ kind: 'widen_trace' });
  out.selectableVia = api.isPatchSelectable({ kind: 'add_current_via', native_supported: true });
  vi.stubGlobal('eda', {});
  vi.stubGlobal('canLocateBoardInEda', () => false);
  out.noApi = await api.applyWidenTracePatchNative({
    kind: 'widen_trace', net: 'VCC', x_mil: 50, y_mil: 0, target_width_mil: 20 });
  out.noApiSelectable = api.isPatchSelectable({ kind: 'widen_trace' });
  assert.equal(out.applied.status, 'applied');
  assert.equal(out.applied.primitiveId, 'L2');
  assert.equal(out.applied.fromWidthMil, 8);
  assert.equal(out.applied.toWidthMil, 20);
  assert.equal(out.mm.status, 'applied');
  assert.equal(out.mm.primitiveId, 'L1');
  assert.ok(Math.abs(out.mm.toWidthMil - 0.5 * 39.37007874) < 1e-6);
  assert.deepEqual(out.notFound, {
    status: 'skipped', kind: 'widen_trace', reason: 'TRACE_SEGMENT_NOT_FOUND',
  });
  assert.equal(out.notWider.reason, 'NOT_A_WIDENING');
  assert.equal(out.noWidth.reason, 'INVALID_TARGET_WIDTH');
  assert.equal(out.noApi.reason, 'PRIMITIVE_LINE_API_UNAVAILABLE');
  assert.equal(out.selectableWiden, true);
  assert.equal(out.selectableVia, true);
  assert.equal(out.noApiSelectable, false);
  assert.deepEqual(calls.filter(c => c[0] === 'modify'),
    [['modify', 'L2', 20], ['modify', 'L1', 0.5 * 39.37007874]]);
  expect(calls).toContainEqual(['getAll', 'VCC', 1]);
});

test('the native command group rebuilds copper and repeats DRC after both edits', () => {
  const source = ts.createSourceFile('physics_widen.js', wideningSource, ts.ScriptTarget.Latest,
    true, ts.ScriptKind.JS);
  const handler = source.statements.find(node => ts.isFunctionDeclaration(node)
    && node.name?.text === 'handleApplySelectedPatches');
  const apply = source.statements.find(node => ts.isFunctionDeclaration(node)
    && node.name?.text === 'applyPhysicalPatches');
  const entry = handler.body.statements[0];
  expect(ts.isReturnStatement(entry) && ts.isCallExpression(entry.expression)).toBe(true);
  expect(entry.expression.expression.getText(source)).toBe(apply.name.text);
  expect(entry.expression.arguments[0].kind).toBe(ts.SyntaxKind.NullKeyword);
  const ordered = [
    'eda.pcb_Drc.checkDetailed', 'eda.pcb_Document.beginCommandGroup',
    'eda.pcb_PrimitiveVia.create', 'applyWidenTracePatchNative',
    'eda.pcb_PrimitivePour.rebuildAllCopperRegions', 'eda.pcb_Drc.checkDetailed',
  ];
  const calls = [];
  function visit(node) {
    if (ts.isCallExpression(node)) {
      const name = node.expression.getText(source);
      if (ordered.includes(name)) calls.push(name);
    }
    ts.forEachChild(node, visit);
  }
  visit(apply.body);
  expect(calls).toEqual(ordered);
});
