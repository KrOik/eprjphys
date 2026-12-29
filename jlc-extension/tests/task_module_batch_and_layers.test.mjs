// @vitest-environment node
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const EXT_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const TASK_MODULE_JS = path.join(EXT_DIR, 'task_module.js');

function readTaskModule() {
  return readFileSync(TASK_MODULE_JS, 'utf8');
}

describe('task_module.js native patch batching, retry, and JLC spaced layer parsing', () => {
  it('prunes conflicting via patches, rolls back on incomplete DRC or failed create, and reports stub readback', async () => {
    const source = readTaskModule();
    const calls = [];
    const old = { ruleName: 'old', position: { x: 0, y: 0 } };
    let reports = [
      { violations: [old] },
      { violations: [old, { ruleName: 'clearance', position: { x: 400, y: 400 } }] },
      { violations: [old] },
    ];
    const primitive = () => ({ getState_PrimitiveId: () => String(calls.length) });
    const eda = {
      pcb_Document: {
        beginCommandGroup: async () => ({ groupId: 'group' }),
        commitCommandGroup: async () => calls.push('commit'),
        rollbackCommandGroup: async () => calls.push('rollback'),
      },
      pcb_Drc: { checkDetailed: async () => reports.shift() },
      pcb_PrimitiveLine: { create: async (...a) => { calls.push(['line', ...a]); return primitive(); } },
      pcb_PrimitiveVia: { create: async (...a) => { calls.push(['via', ...a]); return primitive(); } },
      pcb_PrimitivePour: { rebuildAllCopperRegions: async () => calls.push('pour') },
    };

    const ctx = vm.createContext({ eda });
    const mod = vm.runInContext(`${source};eprjphysTaskModule`, ctx);
    const pad = {
      kind: 'add_pad_via',
      net: 'GND',
      patch_id: 'p',
      x_mil: 80,
      y_mil: 80,
      hole_mil: 12,
      diameter_mil: 24,
      layer_id: 1,
      stub_width_mil: 10,
      stub_points_mil: [[60, 70], [70, 80], [80, 80]],
    };
    const stitch = {
      ...pad,
      kind: 'add_stitching_via',
      patch_id: 's',
      x_mil: 400,
      y_mil: 400,
      stub_points_mil: undefined,
    };
    const run = () => mod.handlers['/bridge/eprjphys/apply-patches']({ patches: [pad, stitch] });

    const result = await run();
    expect(result.committed).toBe(true);
    expect(result.appliedCount).toBe(1);
    expect(result.prunedCount).toBe(1);
    expect(result.results[0].primitiveIds).toHaveLength(3);
    expect(calls.filter((c) => c === 'rollback')).toHaveLength(1);
    expect(calls.filter((c) => c === 'commit')).toHaveLength(1);
    expect(calls.filter((c) => c[0] === 'via').map((c) => c[6])).toEqual([0, 2, 0]);
    expect(calls.filter((c) => c[0] === 'line')).toHaveLength(4);

    reports = [{ violations: [] }, { state: 'incomplete', violations: [] }];
    expect((await run()).committed).toBe(false);

    reports = [{ violations: [] }, { violations: [{ ruleName: 'connectivity' }] }];
    expect((await run()).committed).toBe(false);

    reports = [{ violations: [] }, { violations: [] }];
    eda.pcb_PrimitiveLine.get = async () => undefined;
    const partial = await run();
    expect(partial.committed).toBe(true);
    expect(partial.appliedCount).toBe(1);
    expect(partial.results[0].reason).toBe('STUB_READBACK_FAILED');
    expect(partial.results[1].status).toBe('applied');
    delete eda.pcb_PrimitiveLine.get;

    reports = [{ violations: [] }];
    eda.pcb_PrimitiveVia.create = async () => undefined;
    expect((await run()).committed).toBe(false);
    expect(calls.at(-1)).toBe('rollback');

    reports = [{ violations: [] }];
    eda.pcb_PrimitiveLine.create = async () => undefined;
    expect((await run()).committed).toBe(false);
    expect(calls.at(-1)).toBe('rollback');

    reports = [{ violations: [] }];
    eda.pcb_Document.beginCommandGroup = async () => ({});
    expect((await run()).committed).toBe(false);
    expect(calls.filter((c) => c === 'commit')).toHaveLength(2);
  });

  it('parses JLC spaced layer names from mm and native mil anchor span patches', () => {
    const code = readTaskModule().replace(
      /syncDiffRules,\s*handlers,\s*};\s*}\)\(\);/,
      'syncDiffRules, parseAnchorSpanTracksMil, handlers, };})();',
    );
    const mod = vm.runInNewContext(`${code};eprjphysTaskModule`);

    const mmPatch = {
      kind: 'route_anchor_span',
      params: {
        tracks_mm: ['Top Layer', 'Bottom Layer', 'Inner Layer 1'].map((layer) => ({
          net: 'USB_P',
          layer,
          width_mm: 0.2,
          lines_mm: [[0, 0, 1, 0]],
        })),
      },
    };
    const nativePatch = {
      kind: 'route_anchor_span',
      tracks_mil: [1, 2, 15].map((layer_id) => ({
        net: 'USB_P',
        layer_id,
        width_mil: 7.874,
        lines_mil: [[0, 0, 39.37, 0]],
      })),
    };

    for (const patch of [mmPatch, nativePatch]) {
      const parsed = mod.parseAnchorSpanTracksMil(patch, patch.params || {});
      expect(parsed.map((t) => t.layerId)).toEqual([1, 2, 15]);
    }
  });
});
