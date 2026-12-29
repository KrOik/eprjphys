import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const SRC_JS = resolve(dirname(fileURLToPath(import.meta.url)), '../iframe/src/js');

describe('InspectableItems geometry and attribute-class registry', () => {
  it('resolves routes_mm[].chamfers, envelope branches, hotspots, component centroids, and custom classes', () => {
    const sandbox = {
      console,
      MIL_PER_MM: 39.37007874,
      ZOOM_HALF_MIL: 120,
      canLocateBoardInEda: () => true,
      escapeHtml: s => String(s ?? ''),
      translatePatchKind: k => k,
      translateSplitKind: k => k,
      splitTargetId: s => String(s.id || 'sp_auto'),
      normalizeSeverity: l => String(l || 'warn'),
      state: {
        analysis: { summary: { net: '+3V3' } },
        pcbScene: { components: [{ ref: 'U5', x: 42.5, y: 18.25 }] },
      },
    };
    vm.createContext(sandbox);
    vm.runInContext(
      `${readFileSync(resolve(SRC_JS, 'inspectable_items.js'), 'utf8')}\n`
      + 'this.__exports = { InspectableItems, InspectableItem, InspectableController };',
      sandbox,
    );
    const { InspectableItems, InspectableItem } = sandbox.__exports;

    const teardropPatch = InspectableItems.from('patch', {
      patch_id: 'td_bridge_1',
      kind: 'shove_trace',
      net: '+3V3',
      layer: 'Top Layer',
      routes_mm: [{ chamfers: [[[10, 20], [14, 20], [13, 26], [11, 26]]] }],
    }, { index: 0 });
    expect(teardropPatch instanceof InspectableItem).toBe(true);
    expect(teardropPatch.id).toBe('patch_td_bridge_1');
    expect(teardropPatch.xMm).toBeCloseTo(12.0);
    expect(teardropPatch.yMm).toBeCloseTo(23.0);
    expect(teardropPatch.bboxMm).toEqual([10, 20, 14, 26]);
    expect(teardropPatch.canFocusInternal()).toBe(true);
    expect(teardropPatch.canLocateInEda()).toBe(true);

    const sceBranch = InspectableItems.from('envelope_branch', {
      ref: 'LED1',
      bottleneck: { layer: 'Top Layer→VCC', x_mm: 6.83, y_mm: 1.3 },
    }, { index: 0, net: '+3V3' });
    expect(sceBranch.layer).toBe('Top Layer->VCC');
    expect(sceBranch.selectInStore).toBe(false);
    expect(sceBranch.xMm).toBeCloseTo(6.83);
    expect(sceBranch.yMm).toBeCloseTo(1.3);

    const hotspot = InspectableItems.from('hotspot', {
      rank: 2,
      layer: 'BottomLayer',
      x_mil: 393.7007874,
      y_mil: 787.4015748,
    }, { index: 1 });
    expect(hotspot.id).toBe('hs_2_BottomLayer');
    expect(Math.round(hotspot.xMm)).toBe(10);
    expect(Math.round(hotspot.yMm)).toBe(20);

    const refOnly = InspectableItems.from('joint_step', {
      patch_id: 'mlcc_1',
      kind: 'fit_mlcc',
      params: { refdes: 'U5' },
    }, { index: 0, step: 1 });
    expect(refOnly.id).toBe('joint_mlcc_1');
    expect(refOnly.xMm).toBeCloseTo(42.5);
    expect(refOnly.yMm).toBeCloseTo(18.25);
    expect(refOnly.refdes).toBe('U5');

    InspectableItems.register('custom_thermal_zone', {
      kind: 'custom_thermal_zone',
      tab: 'hotspots',
      id: r => `ctz_${r.zone_id}`,
      label: r => `热区 ${r.zone_id}`,
      focusSpanMm: 10,
    });
    const custom = InspectableItems.from('custom_thermal_zone', {
      zone_id: 'Z9',
      net: 'VIN',
      layer: 'TopLayer',
      bbox_mm: [2, 4, 8, 12],
    });
    expect(custom.id).toBe('ctz_Z9');
    expect(custom.label).toBe('热区 Z9');
    expect(custom.xMm).toBeCloseTo(5.0);
    expect(custom.yMm).toBeCloseTo(8.0);
  });
});
