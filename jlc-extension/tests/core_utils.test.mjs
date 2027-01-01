import { describe, expect, test, vi } from 'vitest';
import {
  LayerUtils,
  UnitUtils,
  EscapeUtils,
  downloadBlob,
  deepClone,
  getStateSafe,
  closestControl,
  loadSibling,
  MIL_PER_MM,
  escapeHtml,
  formatLayerDisplay,
  PcbCanvasPalette,
  PhysicsHeatmapOverlays,
  AboutGeometryUtils,
  AboutPanelDrawingCutouts,
  AboutScalePreviewScene,
  SilkscreenCatalog,
  helpers as coreUtilsHelpers,
} from 'panel:core-utils';
import { helpers as reviewHelpers } from 'panel:review-layer-color';

const { resolveLayerId } = coreUtilsHelpers;

describe('LayerUtils and resolveLayerId parity', () => {
  test('parseInnerLayerIndex and formatLayerDisplay match task_module resolveLayerId for InnerLayer1-4 and variants', () => {
    const cases = [
      ['InnerLayer1', 1],
      ['InnerLayer2', 2],
      ['InnerLayer3', 3],
      ['InnerLayer4', 4],
      ['inner_layer_1', 1],
      ['inner_layer_2', 2],
      ['inner_layer_3', 3],
      ['inner_layer_4', 4],
      ['Inner Layer 2', 2],
      ['inner-layer-3', 3],
      ['inner1', 1],
      ['inner4', 4],
    ];
    for (const [name, expectedIdx] of cases) {
      expect(LayerUtils.parseInnerLayerIndex(name)).toBe(expectedIdx);
      expect(LayerUtils.classifyLayerKind(name)).toBe('inner');
      expect(LayerUtils.formatLayerDisplay(name)).toBe(`内层 ${expectedIdx} (${name})`);
      expect(formatLayerDisplay(name)).toBe(`内层 ${expectedIdx} (${name})`);
      if (!name.includes('-')) {
        // task_module resolveLayerId strips spaces and matches /inner(?:_?layer)?_?(\d+)/
        expect(resolveLayerId({ layer: name })).toBe(14 + expectedIdx);
      }
    }
  });

  test('top and bottom canonical names match resolveLayerId, classifyLayerKind, and formatLayerDisplay', () => {
    for (const name of ['TopLayer', 'top', 'top_layer', 'F.Cu']) {
      expect(resolveLayerId({ layer: name })).toBe(1);
      expect(LayerUtils.classifyLayerKind(name)).toBe('top');
      expect(LayerUtils.formatLayerDisplay(name)).toBe(`顶层 (${name})`);
    }
    for (const name of ['BottomLayer', 'bottom', 'bottom_layer', 'B.Cu']) {
      expect(resolveLayerId({ layer: name })).toBe(2);
      expect(LayerUtils.classifyLayerKind(name)).toBe('bottom');
      expect(LayerUtils.formatLayerDisplay(name)).toBe(`底层 (${name})`);
    }
    expect(LayerUtils.classifyLayerKind('L1')).toBe('top');
    expect(LayerUtils.formatLayerDisplay('L1')).toBe('顶层 (L1)');
    expect(LayerUtils.classifyLayerKind('顶层')).toBe('top');
    expect(LayerUtils.formatLayerDisplay('顶层')).toBe('顶层');
    expect(LayerUtils.classifyLayerKind('底层')).toBe('bottom');
    expect(LayerUtils.formatLayerDisplay('底层')).toBe('底层');
    expect(LayerUtils.formatLayerDisplay('InnerLayer1', '自定义内层')).toBe('自定义内层');
    expect(LayerUtils.formatLayerDisplay('')).toBe('-');
  });

  test('layerMatches resolves aliases consistently across LayerUtils, PcbCanvasPalette, PhysicsHeatmapOverlays, and AboutScalePreviewScene', () => {
    const pairs = [
      ['TopLayer', 'F.Cu', true],
      ['top', 'L1', true],
      ['顶层', 'TopLayer', true],
      ['BottomLayer', 'B.Cu', true],
      ['底层', 'bottom', true],
      ['multi', 'InnerLayer2', true],
      ['Multi-Layer', 'TopLayer', true],
      ['all', 'BottomLayer', true],
      ['through', 'InnerLayer3', true],
      ['InnerLayer1', 'inner_layer_1', true],
      ['InnerLayer2', 'Inner2', true],
      ['InnerLayer1', 'InnerLayer2', false],
      ['TopLayer', 'BottomLayer', false],
      ['InnerLayer1', 'TopLayer', false],
    ];
    for (const [a, b, expected] of pairs) {
      expect(LayerUtils.layerMatches(a, b)).toBe(expected);
      expect(PcbCanvasPalette.layerMatches(a, b)).toBe(expected);
      expect(PhysicsHeatmapOverlays.layerNamesMatch(a, b)).toBe(expected);
    }

    for (const name of ['TopLayer', 'L1', '顶层', 'BottomLayer', '底层', 'InnerLayer1', 'InnerLayer4']) {
      expect(PcbCanvasPalette.classifyLayerKind(name)).toBe(LayerUtils.classifyLayerKind(name));
      expect(AboutScalePreviewScene.classifyLayerRole(name)).toBe(LayerUtils.classifyLayerKind(name));
    }
  });

  test('ws_review layerColor assigns distinct colors to InnerLayer1 through InnerLayer4', () => {
    const c1 = reviewHelpers.layerColor('InnerLayer1');
    const c2 = reviewHelpers.layerColor('InnerLayer2');
    const c3 = reviewHelpers.layerColor('InnerLayer3');
    const c4 = reviewHelpers.layerColor('InnerLayer4');
    expect(c2).toBe('rgb(192, 132, 252)');
    expect(c3).toBe('rgb(56, 189, 248)');
    expect(c4).toBe('rgb(251, 146, 60)');
    expect(new Set([c1, c2, c3, c4]).size).toBe(4);
    expect(reviewHelpers.layerColor('inner_layer_2')).toBe(c2);
    expect(reviewHelpers.layerColor('inner_layer_3')).toBe(c3);
    expect(reviewHelpers.layerColor('inner_layer_4')).toBe(c4);
    expect(reviewHelpers.layerColor('顶层')).toBe(reviewHelpers.layerColor('TopLayer'));
    expect(reviewHelpers.layerColor('底层')).toBe(reviewHelpers.layerColor('BottomLayer'));
  });

  test('classifySideFromLayer preserves exterior cutout mapping and documents inner-layer fallback to top', () => {
    for (const topName of ['', 'top', 'TopLayer', 'F.Cu', 'L1', '顶层']) {
      expect(LayerUtils.classifySideFromLayer(topName)).toBe('top');
      expect(AboutPanelDrawingCutouts.classifySideFromLayer(topName)).toBe('top');
    }
    for (const bottomName of ['bottom', 'BottomLayer', 'B.Cu', '底层', 'back', '2']) {
      expect(LayerUtils.classifySideFromLayer(bottomName)).toBe('bottom');
      expect(AboutPanelDrawingCutouts.classifySideFromLayer(bottomName)).toBe('bottom');
    }
    for (const bothName of ['multi', 'Multi-Layer', 'both', 'all', 'through']) {
      expect(LayerUtils.classifySideFromLayer(bothName)).toBe('both');
      expect(AboutPanelDrawingCutouts.classifySideFromLayer(bothName)).toBe('both');
    }
    // Inner layers intentionally fall back to 'top' for exterior cutout rendering.
    for (const innerName of ['InnerLayer1', 'InnerLayer2', 'InnerLayer3', 'InnerLayer4', 'inner_layer_2']) {
      expect(LayerUtils.classifySideFromLayer(innerName)).toBe('top');
      expect(AboutPanelDrawingCutouts.classifySideFromLayer(innerName)).toBe('top');
    }
  });
});

describe('UnitUtils', () => {
  test('derives all unit constants from MM_PER_INCH = 25.4 and matches compatibility exports', () => {
    expect(UnitUtils.MM_PER_INCH).toBe(25.4);
    expect(UnitUtils.MM_PER_MIL).toBe(0.0254);
    expect(UnitUtils.MIL_PER_MM).toBe(1000 / 25.4);
    expect(UnitUtils.PT_PER_MM).toBe(72 / 25.4);
    expect(MIL_PER_MM).toBe(UnitUtils.MIL_PER_MM);
    expect(AboutScalePreviewScene.MM_PER_INCH).toBe(UnitUtils.MM_PER_INCH);
    expect(AboutScalePreviewScene.MM_PER_MIL).toBe(UnitUtils.MM_PER_MIL);
  });

  test('converts mm, mil, and DPI pixels accurately', () => {
    expect(UnitUtils.mmToMil(25.4)).toBeCloseTo(1000, 10);
    expect(UnitUtils.milToMm(1000)).toBeCloseTo(25.4, 10);
    expect(UnitUtils.milToMm(UnitUtils.mmToMil(12.345))).toBeCloseTo(12.345, 10);
    expect(UnitUtils.mmToPxAtDpi(25.4, 300)).toBeCloseTo(300, 10);
    expect(UnitUtils.mmToPxAtDpi(12.7, 600)).toBeCloseTo(300, 10);
  });
});

describe('EscapeUtils', () => {
  test('escapeHtml escapes all 5 HTML special characters consistently across callers', () => {
    const raw = `<a href="x" title='y'>a & b</a>`;
    const expected = '&lt;a href=&quot;x&quot; title=&#39;y&#39;&gt;a &amp; b&lt;/a&gt;';
    expect(EscapeUtils.escapeHtml(raw)).toBe(expected);
    expect(escapeHtml(raw)).toBe(expected);
    expect(AboutGeometryUtils.escapeHtmlText(raw)).toBe(expected);
    expect(AboutGeometryUtils.escHtml(raw)).toBe(expected);
    expect(EscapeUtils.escapeHtml(null)).toBe('');
    expect(EscapeUtils.escapeHtml(undefined)).toBe('');
  });

  test('escapeXml escapes all 5 XML special characters consistently across callers', () => {
    const raw = `<tag attr="a" single='b'>c & d</tag>`;
    const expected = '&lt;tag attr=&quot;a&quot; single=&apos;b&apos;&gt;c &amp; d&lt;/tag&gt;';
    expect(EscapeUtils.escapeXml(raw)).toBe(expected);
    expect(AboutGeometryUtils.escXml(raw)).toBe(expected);
    const plate = SilkscreenCatalog.getMarkById('board_info_plate');
    const svg = plate.renderSvg({
      model: `O'Reilly & <Co>`,
      rev: `"R" > 1`,
    });
    expect(svg).toContain('O&apos;Reilly &amp; &lt;Co&gt;');
    expect(svg).toContain('&quot;R&quot; &gt; 1');
  });

  test('escapeCsv quotes commas, quotes, LF, and bare CR / CRLF cells', () => {
    expect(EscapeUtils.escapeCsv('plain')).toBe('plain');
    expect(EscapeUtils.escapeCsv('a,b')).toBe('"a,b"');
    expect(EscapeUtils.escapeCsv('say "hi"')).toBe('"say ""hi"""');
    expect(EscapeUtils.escapeCsv('line1\nline2')).toBe('"line1\nline2"');
    expect(EscapeUtils.escapeCsv('line1\rline2')).toBe('"line1\rline2"');
    expect(EscapeUtils.escapeCsv('line1\r\nline2')).toBe('"line1\r\nline2"');
    expect(EscapeUtils.escapeCsv(null)).toBe('');
    expect(EscapeUtils.escapeCsv(undefined)).toBe('');

    const csv = reviewHelpers.buildEcnCsv({
      ecn_items: [{
        id: 'E1',
        severity: 'high',
        category: 'copper',
        refdes: 'U1',
        net: 'VCC',
        layer: 'InnerLayer1',
        title: `Line1\rLine2`,
        detail: `Quote "A", B`,
      }],
    });
    expect(csv).toContain('"Line1\rLine2"');
    expect(csv).toContain('"Quote ""A"", B"');
  });
});

describe('Shared core_utils helpers (downloadBlob, deepClone, getStateSafe, closestControl, loadSibling)', () => {
  test('downloadBlob triggers anchor click and always revokes the object URL', () => {
    vi.useFakeTimers();
    const origCreate = URL.createObjectURL;
    const origRevoke = URL.revokeObjectURL;
    const createSpy = vi.fn(() => 'blob:mock-url-123');
    const revokeSpy = vi.fn();
    URL.createObjectURL = createSpy;
    URL.revokeObjectURL = revokeSpy;
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    try {
      const blob = new Blob(['hello'], { type: 'text/plain' });
      const ok = downloadBlob(blob, 'sample.txt', { revokeDelayMs: 500 });
      expect(ok).toBe(true);
      expect(createSpy).toHaveBeenCalledWith(blob);
      expect(clickSpy).toHaveBeenCalledTimes(1);
      vi.advanceTimersByTime(500);
      expect(revokeSpy).toHaveBeenCalledWith('blob:mock-url-123');
    } finally {
      URL.createObjectURL = origCreate;
      URL.revokeObjectURL = origRevoke;
      clickSpy.mockRestore();
      vi.useRealTimers();
    }
  });

  test('deepClone clones plain objects and falls back gracefully on circular input', () => {
    const src = { a: 1, nested: { b: [2, 3] } };
    const cloned = deepClone(src);
    expect(cloned).toEqual(src);
    expect(cloned).not.toBe(src);
    expect(cloned.nested).not.toBe(src.nested);

    const circular = {};
    circular.self = circular;
    expect(deepClone(circular)).toBe(circular);
  });

  test('getStateSafe returns panel state and closestControl resolves ancestor button', () => {
    expect(getStateSafe()).toBeTruthy();
    const btn = document.createElement('button');
    btn.setAttribute('data-action', 'run');
    const span = document.createElement('span');
    btn.appendChild(span);
    document.body.appendChild(btn);
    try {
      const ev = new Event('click', { bubbles: true });
      Object.defineProperty(ev, 'target', { value: span });
      expect(closestControl(ev, '[data-action]')).toBe(btn);
      expect(closestControl(ev, '[data-missing]')).toBeNull();
    } finally {
      btn.remove();
    }
  });

  test('loadSibling returns globalThis binding when present', () => {
    const sentinel = { ok: true };
    globalThis.__TEST_SIBLING_SENTINEL__ = sentinel;
    try {
      expect(loadSibling('nonexistent.js', '__TEST_SIBLING_SENTINEL__')).toBe(sentinel);
    } finally {
      delete globalThis.__TEST_SIBLING_SENTINEL__;
    }
  });
});
