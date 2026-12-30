import { readFileSync } from 'node:fs';
import { expect, test } from 'vitest';

const source = (name) => readFileSync(new URL('../iframe/src/js/' + name + '.js', import.meta.url), 'utf8');
const { AboutPanelDrawingCutouts, AboutPanelDrawingExport, AboutScalePreviewScene } = new Function(
  [
    source('core_utils'),
    source('about_geometry_utils'),
    source('about_panel_drawing_cutouts'),
    source('about_panel_drawing_export'),
    'const AboutPanelDrawing = AboutPanelDrawingCutouts;',
    source('about_scale_preview_scene'),
    'return { AboutPanelDrawingCutouts, AboutPanelDrawingExport, AboutScalePreviewScene };',
  ].join('\n')
)();

function drill(cx, cy, length, width, angleDeg) {
  const angle = angleDeg * Math.PI / 180;
  const radius = width / 2;
  const offset = (length - width) / 2;
  const points = [];
  for (const side of [1, -1]) {
    for (let i = 0; i <= 16; i += 1) {
      const turn = -Math.PI / 2 + Math.PI * i / 16;
      const u = side * (offset + radius * Math.cos(turn));
      const v = side * radius * Math.sin(turn);
      points.push([
        Number((cx + u * Math.cos(angle) - v * Math.sin(angle)).toFixed(3)),
        Number((cy + u * Math.sin(angle) + v * Math.cos(angle)).toFixed(3)),
      ]);
    }
  }
  return {
    ref: 'PAD',
    x: cx,
    y: cy,
    drill: width,
    drill_outline: [...points, points[0]],
  };
}

function sceneWithSlots() {
  return {
    board_name: 'mechanical drilling',
    bbox_mm: [-10, 4, 30, 29],
    pads: [
      drill(-2, 11, 6.35, 2.54, 0),
      drill(8.415, 19.748, 4.572, 3.048, 25),
      drill(19, 20, 2.54, 2.54, 39),
      drill(25, 11, 1.5, 1.4, 90),
    ],
  };
}

function sortedPoints(points) {
  return points.map((p) => p.map((v) => v.toFixed(3)).join(',')).sort();
}

test('uses native drill contours, local dimensions and mirrored axes for standalone slots', () => {
  const scene = sceneWithSlots();
  const model = AboutPanelDrawingCutouts.recognizeCutouts(scene);
  const first = AboutPanelDrawingExport.computePanelGeometry(model, { toleranceMm: 0.5 });
  const back = AboutPanelDrawingExport.computePanelGeometry(model, { side: 'bottom', origin: 'center' });
  const [horizontal, diagonal, circular, short] = first.interiorCutouts;
  expect(horizontal).toMatchObject({ shape: 'slot', effW: 6.35, effH: 2.54, slotAngleDeg: 0 });
  expect(diagonal).toMatchObject({ shape: 'slot', effW: 4.572, effH: 3.048, slotAngleDeg: 25, panelX: 18.415, panelY: 15.748 });
  expect(circular).toMatchObject({ shape: 'circle', effD: 2.54 });
  expect(short).toMatchObject({ shape: 'slot', effW: 1.5, effH: 1.4 });
  expect(Math.abs(short.slotAngleDeg)).toBe(90);
  expect(back.interiorCutouts[1]).toMatchObject({ shape: 'slot', slotAngleDeg: -25, coordX: 1.585, coordY: 3.248 });
  expect(sortedPoints(diagonal.slotOutline)).toEqual(
    sortedPoints(scene.pads[1].drill_outline.slice(0, -1).map(([x, y]) => [x + 10, y - 4]))
  );
  expect(sortedPoints(back.interiorCutouts[1].slotOutline)).toEqual(sortedPoints(diagonal.slotOutline.map(([x, y]) => [40 - x, y])));
  const rows = AboutPanelDrawingExport.generateCSV(back).trim().split('\r\n').slice(1).map((row) => row.split(','));
  expect(rows.map((row) => [row[1], row[2], row[5], row[7]])).toEqual([
    ['MH1', '腰圆槽', '6.35x2.54', '0.0'],
    ['MH2', '腰圆槽', '4.57x3.05', '-25.0'],
    ['MH3', '圆孔', 'D2.54', ''],
    ['MH4', '腰圆槽', '1.50x1.40', '90.0'],
  ]);
});

test('manual shape and inclusion changes use the selected geometry and allow restoring the native contour', () => {
  const model = AboutPanelDrawingCutouts.recognizeCutouts(sceneWithSlots());
  const id = model.cutouts[1].id;
  const withShape = (shape, enabled = true) => AboutPanelDrawingExport.computePanelGeometry(model, {
    rowOverrides: { [id]: { shape, enabled } },
  });
  const round = withShape('circle');
  const restored = withShape('slot');
  expect(round.interiorCutouts[1]).toMatchObject({ shape: 'circle', effD: 3.048, slotOutline: null });
  expect(restored.interiorCutouts[1]).toMatchObject({ shape: 'slot', sizeCsv: '4.57x3.05', slotAngleDeg: 25 });
  expect(withShape('slot', false).interiorCutouts.map((row) => row.ref)).toEqual(['MH1', 'MH3', 'MH4']);

  const svg = new DOMParser().parseFromString(AboutPanelDrawingExport.generateSVG(restored), 'image/svg+xml');
  const wireframe = new DOMParser().parseFromString(AboutPanelDrawingExport.buildModalWireframeSvg(restored), 'image/svg+xml');
  expect(svg.querySelectorAll('#CUTOUTS path')).toHaveLength(3);
  expect(svg.querySelectorAll('#CUTOUTS circle')).toHaveLength(1);
  expect(wireframe.querySelectorAll('path.ep-wf-cutout')).toHaveLength(3);
  expect(wireframe.querySelectorAll('circle.ep-wf-cutout')).toHaveLength(1);
});

test('physical scale preview carries the contour through X mirroring and screen rotation', () => {
  const scene = sceneWithSlots();
  const cutouts = AboutScalePreviewScene.extractPanelCutoutsFromScene(scene);
  const oriented = AboutScalePreviewScene.transformCutoutsForOrientation(cutouts, scene.bbox_mm, 90, 'bottom');
  const diagonal = oriented.find((cutout) => cutout.label === 'MH2');
  expect(diagonal.shape).toBe('slot');
  expect(sortedPoints(diagonal.slotOutline)).toEqual(
    sortedPoints(scene.pads[1].drill_outline.slice(0, -1).map(([x, y]) => [y - 4, x + 10]))
  );
});
