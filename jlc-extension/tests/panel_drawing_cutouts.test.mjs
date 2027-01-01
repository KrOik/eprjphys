// @vitest-environment node
import { readFileSync } from 'node:fs';
import { describe, expect, test } from 'vitest';

const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8');

function loadCutoutModules() {
  const utilsSrc = read('../iframe/src/js/core_utils.js');
  const geomSrc = read('../iframe/src/js/about_geometry_utils.js');
  const libSrc = read('../iframe/src/js/about_panel_drawing_library.js');
  const cutoutsSrc = read('../iframe/src/js/about_panel_drawing_cutouts.js');
  const exportSrc = read('../iframe/src/js/about_panel_drawing_export.js');
  const factory = new Function(
    utilsSrc +
      '\n' +
      geomSrc +
      '\n' +
      libSrc +
      '\n' +
      cutoutsSrc +
      '\n' +
      exportSrc +
      '\nreturn { AboutPanelDrawingLibrary, AboutPanelDrawingCutouts, AboutPanelDrawingExport };'
  );
  return factory();
}

function loadCutoutStandalone() {
  const utilsSrc = read('../iframe/src/js/core_utils.js');
  const geomSrc = read('../iframe/src/js/about_geometry_utils.js');
  const cutoutsSrc = read('../iframe/src/js/about_panel_drawing_cutouts.js');
  const factory = new Function(
    utilsSrc + '\n' + geomSrc + '\n' + cutoutsSrc + '\nreturn { AboutPanelDrawingCutouts };'
  );
  return factory();
}

function makePads(ref, xs, ys, w, h, drill = 0, layer = 'Top Layer') {
  const out = [];
  let pin = 1;
  for (const x of xs) {
    for (const y of ys) {
      out.push({ ref, pin: String(pin++), x, y, w, h, drill, layer });
    }
  }
  return out;
}

describe('AboutPanelDrawingCutouts library & recognition', () => {
  test('exposes all 8 structured cutout libraries on both AboutPanelDrawingLibrary and AboutPanelDrawingCutouts, and supports standalone loading', () => {
    const { AboutPanelDrawingLibrary, AboutPanelDrawingCutouts } = loadCutoutModules();
    const libKeys = [
      ['LED_CUTOUT_LIBRARY', 10],
      ['CONNECTOR_CUTOUT_LIBRARY', 15],
      ['BUTTON_CUTOUT_LIBRARY', 8],
      ['SWITCH_CUTOUT_LIBRARY', 5],
      ['POT_ENCODER_LIBRARY', 6],
      ['DISPLAY_CUTOUT_LIBRARY', 10],
      ['ACOUSTIC_SENSOR_LIBRARY', 8],
      ['HOLE_CUTOUT_LIBRARY', 6],
    ];
    for (const [key, minLen] of libKeys) {
      expect(Array.isArray(AboutPanelDrawingLibrary[key])).toBe(true);
      expect(AboutPanelDrawingLibrary[key].length).toBeGreaterThanOrEqual(minLen);
      expect(AboutPanelDrawingCutouts[key]).toBe(AboutPanelDrawingLibrary[key]);
    }

    // Standalone loading without about_panel_drawing_library.js must never throw ReferenceError
    const { AboutPanelDrawingCutouts: standalone } = loadCutoutStandalone();
    const m = standalone.recognizeCutouts({
      board_name: 'standalone-smoke',
      bbox_mm: [0, 0, 40, 30],
      components: [
        { ref: 'SW1', footprint_name: 'SW-SMD_4P-L4.2-W3.2', value: '', layer: 'Top Layer', x: 15, y: 15, w: 6.1, h: 3.9 },
        { ref: 'LED1', footprint_name: 'LED0603-RD', value: 'PWR', layer: 'Top Layer', x: 25, y: 15, w: 3.2, h: 2.0 },
      ],
      pads: [],
    });
    expect(m.cutouts.length).toBe(2);
  });

  test('50.5x19.7 DAPLINK board: right-edge P1 IDC header & left-edge USB1 plug are classified and clipped cleanly inside board bounds', () => {
    const { AboutPanelDrawingCutouts, AboutPanelDrawingExport } = loadCutoutModules();
    const scene = {
      board_name: 'DAPLINK_50.5x19.7',
      bbox_mm: [0, 0, 50.5, 19.7],
      outline: {
        exterior: [
          [0, 0],
          [50.5, 0],
          [50.5, 19.7],
          [0, 19.7],
        ],
      },
      components: [
        {
          ref: 'USB1',
          footprint_name: 'USB-A-SMD_AM180',
          value: '',
          layer: 'Top Layer',
          x: -4.4,
          y: 9.85,
          w: 21.56,
          h: 14.16,
        },
        {
          ref: 'P1',
          footprint_name: 'IDC-TH_Z-231012810106',
          value: '',
          layer: 'Top Layer',
          x: 52.92,
          y: 9.85,
          w: 15.05,
          h: 21.25,
        },
        {
          ref: 'LED1',
          footprint_name: 'LED-SMD_4P-L2.0-W2.0-BR-1',
          value: 'RGB',
          layer: 'Top Layer',
          x: 20.0,
          y: 14.0,
          w: 3.62,
          h: 3.62,
        },
        {
          ref: 'LED2',
          footprint_name: 'LED0603-RD',
          value: 'PWR',
          layer: 'Top Layer',
          x: 24.0,
          y: 14.0,
          w: 3.53,
          h: 2.15,
        },
        {
          ref: 'LED3',
          footprint_name: 'LED_0805',
          value: 'TX',
          layer: 'Top Layer',
          x: 28.0,
          y: 14.0,
          w: 4.83,
          h: 2.66,
        },
        {
          ref: 'LED4',
          footprint_name: 'LED0402-RD_BLUE',
          value: 'RX',
          layer: 'Top Layer',
          x: 32.0,
          y: 14.0,
          w: 3.05,
          h: 1.65,
        },
      ],
      pads: [
        ...makePads('USB1', [1.5, 5.0], [4.0, 9.85, 15.7], 1.2, 1.8, 0, 'Top Layer'),
        ...makePads('P1', [46.68, 49.22], [4.77, 7.31, 9.85, 12.39, 14.93], 1.8, 1.8, 1.0, 'Multi-Layer'),
        ...makePads('LED1', [19.0, 21.0], [13.0, 15.0], 0.65, 0.65, 0, 'Top Layer'),
        ...makePads('LED2', [23.2, 24.8], [14.0], 0.8, 0.8, 0, 'Top Layer'),
        ...makePads('LED3', [26.8, 29.2], [14.0], 1.2, 1.2, 0, 'Top Layer'),
        ...makePads('LED4', [31.5, 32.5], [14.0], 0.5, 0.5, 0, 'Top Layer'),
      ],
    };

    const model = AboutPanelDrawingCutouts.recognizeCutouts(scene);
    expect(model).not.toBeNull();

    const byRef = Object.fromEntries(model.cutouts.map((c) => [c.ref, c]));

    // P1: right-angle IDC male box header, clipped cleanly inside 50.5x19.7 board while keeping overhangMm
    expect(byRef.P1.cat).toBe('connector');
    expect(byRef.P1.defaultShape).toBe('notch');
    expect(byRef.P1.overhangEdge).toBe('right');
    expect(byRef.P1.overhangMm).toBeGreaterThanOrEqual(9.9);
    expect(byRef.P1.desc).toContain('IDC 牛角座 (弯角公座)');
    expect(byRef.P1.desc).toContain('右边外伸');
    expect(byRef.P1.localX).toBeGreaterThan(45.0);
    expect(byRef.P1.localX).toBeLessThan(50.5);
    expect(byRef.P1.baseW).toBeLessThan(7.0);
    expect(byRef.P1.baseH).toBeLessThan(18.5);
    expect(byRef.P1.localY - byRef.P1.baseH * 0.5).toBeGreaterThanOrEqual(0.5);
    expect(byRef.P1.localY + byRef.P1.baseH * 0.5).toBeLessThanOrEqual(19.2);

    // USB1: USB-A male plug, clipped to in-board notch depth while reporting ~15.2 mm overhang
    expect(byRef.USB1.cat).toBe('connector');
    expect(byRef.USB1.defaultShape).toBe('notch');
    expect(byRef.USB1.overhangEdge).toBe('left');
    expect(byRef.USB1.overhangMm).toBeGreaterThan(15.0);
    expect(byRef.USB1.desc).toContain('USB-A 公头');
    expect(byRef.USB1.heightMm).toBe(4.5);
    expect(byRef.USB1.localX).toBeGreaterThan(0);
    expect(byRef.USB1.localX).toBeLessThan(10.0);
    expect(byRef.USB1.baseW).toBeLessThan(8.0);

    // LEDs: never misclassified as 1206 despite silkscreen-inflated comp.w >= 3.0
    expect(byRef.LED1.desc).toContain('RGB 指示灯 (2020)');
    expect(byRef.LED2.desc).toContain('状态指示灯 (0603)');
    expect(byRef.LED2.baseD).toBe(2.2);
    expect(byRef.LED3.desc).toContain('状态指示灯 (0805)');
    expect(byRef.LED3.baseD).toBe(2.4);
    expect(byRef.LED4.desc).toContain('状态指示灯 (0402)');
    expect(byRef.LED4.baseD).toBe(1.8);

    // Exported panel geometry & wireframe SVG keep notch ghost box sane
    const geom = AboutPanelDrawingExport.computePanelGeometry(model, { side: 'top', toleranceMm: 0.2 });
    const p1Row = geom.edgeNotches.find((n) => n.ref === 'P1');
    expect(p1Row).toBeDefined();
    expect(p1Row.effH).toBeLessThan(19.0);
    const svg = AboutPanelDrawingExport.buildModalWireframeSvg(geom);
    expect(svg).toContain('ep-wf-notch-ghost');
  });

  test('distinguishes male vs female headers/sockets and vertical vs right-angle orientation', () => {
    const { AboutPanelDrawingCutouts } = loadCutoutModules();
    const scene = {
      board_name: 'headers-test',
      bbox_mm: [0, 0, 80, 60],
      components: [
        { ref: 'H1', footprint_name: 'HDR-TH_3P-P2.54-V-M', value: '', layer: 'Top Layer', x: 15, y: 30, w: 3.3, h: 8.8 },
        { ref: 'H2', footprint_name: 'HDR-TH_3P-P2.54-V-F', value: '', layer: 'Top Layer', x: 25, y: 30, w: 3.3, h: 8.8 },
        { ref: 'H3', footprint_name: 'HDR-TH_4P-P2.54-H-M-W7.7-P', value: '', layer: 'Top Layer', x: 76, y: 30, w: 9.0, h: 9.7 },
        { ref: 'H4', footprint_name: 'HDR-TH_2P-P1.27-H-F-W7.0', value: '', layer: 'Top Layer', x: 4, y: 30, w: 8.0, h: 3.8 },
        { ref: 'P2', footprint_name: 'IDC-TH_14P-P2.54-V-R2-C7-S2.54', value: '', layer: 'Top Layer', x: 40, y: 30, w: 9.8, h: 26.7 },
        // Ref=OLED with a pin header footprint must NOT be misclassified as Display/LED
        { ref: 'OLED', footprint_name: 'HDR2.54-M-LI-7P', value: '', layer: 'Top Layer', x: 55, y: 30, w: 18.5, h: 3.2 },
        // Vertical header sitting 0.1 mm from board edge should stay interior rect, not edge notch
        { ref: 'H5', footprint_name: 'HDR-TH_4P-P2.54-V-M', value: '', layer: 'Top Layer', x: 40, y: 1.75, w: 11.3, h: 3.3 },
      ],
      pads: [
        ...makePads('H1', [15], [27.5, 30, 32.5], 1.7, 1.7, 1.0, 'Multi-Layer'),
        ...makePads('H2', [25], [27.5, 30, 32.5], 1.7, 1.7, 1.0, 'Multi-Layer'),
        ...makePads('H3', [73], [26.2, 28.7, 31.3, 33.8], 1.6, 1.6, 1.0, 'Multi-Layer'),
        ...makePads('H4', [7], [29.4, 30.6], 1.0, 1.0, 0.6, 'Multi-Layer'),
        ...makePads('P2', [38.7, 41.3], [22.4, 24.9, 27.5, 30, 32.5, 35.1, 37.6], 1.7, 1.7, 1.0, 'Multi-Layer'),
        ...makePads('OLED', [47.4, 49.9, 52.5, 55, 57.5, 60.1, 62.6], [30], 1.7, 1.7, 1.0, 'Multi-Layer'),
        ...makePads('H5', [36.2, 38.7, 41.3, 43.8], [1.75], 1.7, 1.7, 1.0, 'Multi-Layer'),
      ],
    };

    const model = AboutPanelDrawingCutouts.recognizeCutouts(scene);
    const byRef = Object.fromEntries(model.cutouts.map((c) => [c.ref, c]));

    expect(byRef.H1.desc).toBe('直插排针 (公座)');
    expect(byRef.H1.heightMm).toBe(8.5);
    expect(byRef.H2.desc).toBe('直插排母 (母座)');
    expect(byRef.H2.heightMm).toBe(8.5);
    expect(byRef.H3.desc).toContain('弯角排针 (公座)');
    expect(byRef.H3.defaultShape).toBe('notch');
    expect(byRef.H4.desc).toContain('弯角排母 (母座)');
    expect(byRef.H4.defaultShape).toBe('notch');
    expect(byRef.P2.desc).toBe('IDC 牛角座 (直插公座)');
    expect(byRef.OLED.cat).toBe('connector');
    expect(byRef.OLED.desc).toBe('直插排针 (公座)');
    expect(byRef.H5.defaultShape).toBe('rect');
  });

  test('accurately classifies real-world USB, wafers, FPC, terminal blocks, power, optical, RF, and excludes false positives', () => {
    const { AboutPanelDrawingCutouts } = loadCutoutModules();
    const scene = {
      board_name: 'corpus-coverage',
      bbox_mm: [0, 0, 120, 90],
      components: [
        { ref: 'USB1', footprint_name: 'USB-C_SMD-TYPE-C-31-M-12', value: '', layer: 'Top Layer', x: 4, y: 45, w: 8.8, h: 10.3 },
        { ref: 'USB2', footprint_name: 'USB-A-TH_USB-M-4-F', value: '', layer: 'Top Layer', x: 115, y: 45, w: 8.8, h: 14.4 },
        { ref: 'USB3', footprint_name: 'USB-B-TH_XUNPU_USB-306BWD-ARW', value: '', layer: 'Top Layer', x: 112, y: 20, w: 19.2, h: 15.9 },
        { ref: 'CN1', footprint_name: 'CONN-TH_B2B-PH-K-S', value: '', layer: 'Top Layer', x: 30, y: 30, w: 6.8, h: 5.3 },
        { ref: 'CN2', footprint_name: 'CONN-TH_3P-P2.54_2501S-3P', value: '', layer: 'Top Layer', x: 40, y: 30, w: 6.5, h: 10.8 },
        { ref: 'CN3', footprint_name: 'CONN-TH_2P-P2.50_HX25003-2A', value: '', layer: 'Top Layer', x: 50, y: 30, w: 6.9, h: 8.3 },
        { ref: 'CN4', footprint_name: 'CONN-SMD_2P-P1.25_X1251WRS-02HF-LPSW', value: '', layer: 'Top Layer', x: 60, y: 30, w: 6.3, h: 6.6 },
        { ref: 'FPC1', footprint_name: 'FPC-SMD_8P-P0.50_FPC-05F-8PH20', value: '', layer: 'Top Layer', x: 70, y: 30, w: 6.5, h: 9.4 },
        { ref: 'P2', footprint_name: 'CONN-TH_3P-P3.81_WJ15EDGRC-3.81-3P', value: '', layer: 'Top Layer', x: 30, y: 60, w: 9.9, h: 13.1 },
        { ref: 'U1', footprint_name: 'CONN-TH_XT60PW-M', value: '', layer: 'Top Layer', x: 50, y: 60, w: 18.9, h: 16.3 },
        { ref: 'U2', footprint_name: 'TH_2P-XT60PW-F', value: '', layer: 'Top Layer', x: 75, y: 60, w: 18.1, h: 16.2 },
        { ref: 'U3', footprint_name: 'CONN-TH_MR30PW-F', value: '', layer: 'Top Layer', x: 95, y: 60, w: 16.0, h: 16.0 },
        { ref: 'DC1', footprint_name: 'AUDIO-SMD_DC-02IB', value: '', layer: 'Top Layer', x: 30, y: 80, w: 14.9, h: 10.6 },
        { ref: 'U12', footprint_name: 'COMM-TH_PLT133-T10W', value: '', layer: 'Top Layer', x: 55, y: 80, w: 14.3, h: 10.5 },
        { ref: 'RF1', footprint_name: 'ANT-TH_KH-BNC50-3511', value: '', layer: 'Top Layer', x: 80, y: 80, w: 15.7, h: 36.4 },
        { ref: 'U19', footprint_name: 'CONN-SMD_RJ-064', value: '', layer: 'Top Layer', x: 105, y: 80, w: 18.4, h: 16.1 },
        { ref: 'U7', footprint_name: 'WS2812B_1515', value: '', layer: 'Top Layer', x: 20, y: 20, w: 2.7, h: 2.7 },
        { ref: 'LED5', footprint_name: 'LED-SMD_4P-L3.5-W2.8-BR-1', value: '', layer: 'Top Layer', x: 26, y: 20, w: 3.8, h: 5.0 },
        { ref: 'J1', footprint_name: 'HandSwitch', value: '', layer: 'Top Layer', x: 32, y: 20, w: 2.8, h: 5.3 },
        // False positives that MUST be excluded
        { ref: 'RJ1', footprint_name: 'SMD-48_L27.8-W12.3-P1.02-LS15.3-BL', value: '', layer: 'Top Layer', x: 60, y: 45, w: 28.6, h: 17.4 },
        { ref: 'J3', footprint_name: 'M2孔位', value: '', layer: 'Top Layer', x: 60, y: 45, w: 46.5, h: 56.5 },
      ],
      pads: [
        ...makePads('RJ1', [48, 52, 56, 60, 64, 68, 72], [38, 52], 0.6, 1.5, 0, 'Top Layer'),
        ...makePads('J3', [38, 46, 54, 62, 70, 78], [20, 30, 40, 50, 60, 70], 2.5, 2.5, 2.2, 'Multi-Layer'),
        ...makePads('U7', [19.4, 20.6], [19.4, 20.6], 0.5, 0.5, 0, 'Top Layer'),
        ...makePads('LED5', [24.8, 27.2], [18.5, 21.5], 0.8, 0.8, 0, 'Top Layer'),
        ...makePads('J1', [32], [18.5, 21.5], 1.2, 1.2, 0.8, 'Multi-Layer'),
      ],
    };

    const model = AboutPanelDrawingCutouts.recognizeCutouts(scene);
    const byRef = Object.fromEntries(model.cutouts.map((c) => [c.ref, c]));

    expect(byRef.USB1.desc).toContain('Type-C 母座');
    expect(byRef.USB2.desc).toContain('USB-A 母座');
    expect(byRef.USB3.desc).toContain('USB-B 母座');
    expect(byRef.CN1.desc).toBe('线对板插座 (直插)');
    expect(byRef.CN2.desc).toBe('线对板插座 (直插)');
    expect(byRef.CN3.desc).toBe('线对板插座 (直插)');
    expect(byRef.CN4.desc).toBe('线对板插座 (卧贴)');
    expect(byRef.FPC1.desc).toBe('FPC 排线座');
    expect(byRef.P2.desc).toBe('接线端子');
    expect(byRef.U1.desc).toBe('XT60 电源公座');
    expect(byRef.U2.desc).toBe('XT60 电源母座');
    expect(byRef.U3.desc).toBe('MR30 电源母座');
    expect(byRef.DC1.desc).toBe('DC 电源插座 (母座)');
    expect(byRef.U12.desc).toBe('光纤音频接口');
    expect(byRef.RF1.desc).toContain('BNC 射频接口');
    expect(byRef.U19.desc).toContain('RJ45 网络接口');
    expect(byRef.U7.cat).toBe('led');
    expect(byRef.U7.desc).toBe('多脚 RGB 指示灯 (1515/1615)');
    expect(byRef.U7.baseD).toBe(2.2);
    expect(byRef.LED5.desc).toBe('RGB 指示灯 (3528)');
    expect(byRef.J1.cat).toBe('switch');
    expect(byRef.RJ1).toBeUndefined();
    // Multi-hole M2孔位 mounting frame must never be misclassified as a giant connector; its 2.2mm drills become holes
    expect(model.cutouts.filter((c) => c.ref === 'J3' && c.cat === 'connector')).toHaveLength(0);
    expect(model.cutouts.some((c) => c.ref === 'J3' && c.cat === 'hole' && c.baseD === 2.2)).toBe(true);
  });

  test('BUTTON_CUTOUT_LIBRARY & SWITCH_CUTOUT_LIBRARY: tactile plunger bores, side-actuated buttons, square caps, slide/DIP/nav switches, and IC exclusions', () => {
    const { AboutPanelDrawingCutouts } = loadCutoutModules();
    const scene = {
      board_name: 'buttons-switches-100',
      bbox_mm: [0, 0, 140, 100],
      components: [
        // Micro SMD & THT tactile buttons -> exact plunger bore
        { ref: 'SW1', footprint_name: 'Key_SMD_3x4x2', value: '', layer: 'Top Layer', x: 15, y: 20, w: 3.81, h: 6.1 },
        { ref: 'SW2', footprint_name: 'SW-SMD_4P-L4.2-W3.2-P2.15-LS5.2', value: '', layer: 'Top Layer', x: 25, y: 20, w: 6.6, h: 3.95 },
        { ref: 'SW3', footprint_name: 'KEY-SMD_4P-L4.5-W4.5-P3.00-LS6.5-TL', value: '', layer: 'Top Layer', x: 35, y: 20, w: 8.1, h: 5.33 },
        { ref: 'SW4', footprint_name: 'SW-SMD_4P-L5.2-W5.2-P3.70-LS6.4', value: '', layer: 'Top Layer', x: 48, y: 20, w: 7.5, h: 5.85 },
        { ref: 'SW5', footprint_name: 'KEY-SMD_4P-L6.0-W6.0-P3.90-LS9.0', value: '', layer: 'Top Layer', x: 62, y: 20, w: 11.1, h: 6.75 },
        // Square 7x7 and 5.8x5.8 self-locking / cap buttons (5.8ZSPT near edge must stay rect, not notch)
        { ref: 'SW6', footprint_name: 'SW-TH_6P-L7.0-W7.0-P2.00', value: '', layer: 'Top Layer', x: 80, y: 20, w: 8.42, h: 8.42 },
        { ref: 'PON', footprint_name: 'SW-TH_5.8ZSPT', value: '', layer: 'Top Layer', x: 3.4, y: 20, w: 6.6, h: 6.6 },
        // Side-actuated buttons
        { ref: 'SW7', footprint_name: 'SW-SMD_TS24CA', value: '', layer: 'Top Layer', x: 2.0, y: 50, w: 4.93, h: 6.0 },
        { ref: 'SW8', footprint_name: 'SW-SMD_L4.7-W3.5-P3.35-EH', value: '', layer: 'Top Layer', x: 50, y: 1.5, w: 5.83, h: 4.68 },
        { ref: 'SW9', footprint_name: 'SW-TH_K2-1102BQ-G4CW-01', value: '', layer: 'Top Layer', x: 70, y: 2.0, w: 9.5, h: 10.79 },
        { ref: 'RESET1', footprint_name: 'key-smd_st-1133', value: '', layer: 'Top Layer', x: 90, y: 98.5, w: 5.5, h: 4.56 },
        // Side-entry slide switches & thumbwheel
        { ref: 'SW10', footprint_name: 'SW-TH_SHOU-HAN_SS12D10G4', value: '', layer: 'Top Layer', x: 136.5, y: 50, w: 7.46, h: 13.45 },
        { ref: 'SW11', footprint_name: 'SW-TH_SS12D06G5', value: '', layer: 'Top Layer', x: 100, y: 96.5, w: 13.33, h: 17.11 },
        { ref: 'SW12', footprint_name: 'SW-TH_SK12D07VG4', value: '', layer: 'Top Layer', x: 136.0, y: 70, w: 9.15, h: 10.2 },
        { ref: 'CH1', footprint_name: 'SW-SMD_3P-L9.1-W3.5-P2.50_BDKG-3P-H2MM', value: '', layer: 'Top Layer', x: 30, y: 98.2, w: 9.85, h: 8.85 },
        { ref: 'SW13', footprint_name: 'KEY-SMD_K1-1502SA-02', value: '', layer: 'Top Layer', x: 115, y: 98.0, w: 12.9, h: 12.86 },
        { ref: 'U23', footprint_name: 'SW-SMD_SIQ-02FVS3_1', value: '', layer: 'Top Layer', x: 4.5, y: 75, w: 16.28, h: 15.25 },
        // Top-actuated slide/toggle, 5-way nav, rocker, and DIP switches
        { ref: 'SW14', footprint_name: 'SW-TH_UK-G0701-WS-Y_1', value: '', layer: 'Top Layer', x: 30, y: 50, w: 7.58, h: 6.55 },
        { ref: 'SW15', footprint_name: 'sw-smd_skrhabe010', value: '', layer: 'Top Layer', x: 50, y: 50, w: 9.38, h: 9.38 },
        { ref: 'SW16', footprint_name: 'SW-TH_MR5-111-C5N-BB', value: '', layer: 'Top Layer', x: 70, y: 50, w: 15.87, h: 11.17 },
        { ref: 'SW17', footprint_name: 'SW-SMD_DSHP02TS-S', value: '', layer: 'Top Layer', x: 90, y: 50, w: 4.95, h: 9.72 },
        { ref: 'SW18', footprint_name: 'SW-TH_KH-BM2.54-4P', value: '', layer: 'Top Layer', x: 110, y: 50, w: 10.65, h: 12.47 },
        // False positives that MUST be excluded
        { ref: 'U2', footprint_name: 'DIP-8_L9.3-W6.4-P2.54-LS7.6-BL', value: 'LM358AN', layer: 'Top Layer', x: 40, y: 70, w: 10.58, h: 9.92 },
        { ref: 'SK1', footprint_name: 'DIP-40_L50.8-W17.8-P2.54-LS15.2-BL', value: 'AT89C51', layer: 'Top Layer', x: 75, y: 75, w: 51.95, h: 19.54 },
        { ref: 'KEY1', footprint_name: 'SOP-16_L10.0-W3.9-P1.27-LS6.0-BL', value: 'CH444G', layer: 'Top Layer', x: 110, y: 75, w: 7.99, h: 11.13 },
        { ref: 'SJ1', footprint_name: 'TOGO_MODE', value: '', layer: 'Top Layer', x: 20, y: 35, w: 1.5, h: 2.1 },
        { ref: 'U13', footprint_name: 'VQFN-100_L12.0-W12.0-P0.40-TL-EP8.0', value: 'USB7206C', layer: 'Top Layer', x: 55, y: 35, w: 13.6, h: 13.16 },
        { ref: 'U25', footprint_name: 'LQFN-56_L7.0-W7.0-P0.4-EP', value: '', layer: 'Top Layer', x: 75, y: 35, w: 8.2, h: 8.2 },
        { ref: 'U26', footprint_name: 'UFQFPN-48_L7.0-W7.0-P0.50-BL-EP', value: '', layer: 'Top Layer', x: 95, y: 35, w: 8.2, h: 8.2 },
      ],
      pads: [
        ...makePads('SW6', [78, 80, 82], [18, 22], 1.5, 1.5, 1.0, 'Multi-Layer'),
        ...makePads('PON', [1.4, 3.4, 5.4], [18, 22], 1.5, 1.5, 1.0, 'Multi-Layer'),
        ...makePads('SW17', [89, 91], [46, 54], 1.0, 1.5, 0, 'Top Layer'),
        ...makePads('SW18', [106, 108.5, 111, 113.5], [46, 54], 1.5, 1.5, 1.0, 'Multi-Layer'),
        ...makePads('U2', [36, 44], [66, 68.5, 71, 73.5], 1.6, 1.6, 1.0, 'Multi-Layer'),
      ],
    };

    const model = AboutPanelDrawingCutouts.recognizeCutouts(scene);
    const byRef = Object.fromEntries(model.cutouts.map((c) => [c.ref, c]));

    expect(byRef.SW1.cat).toBe('button');
    expect(byRef.SW1.defaultShape).toBe('circle');
    expect(byRef.SW1.baseD).toBe(2.0);
    expect(byRef.SW2.baseD).toBe(2.2);
    expect(byRef.SW3.baseD).toBe(2.8);
    expect(byRef.SW4.baseD).toBe(3.2);
    expect(byRef.SW5.baseD).toBe(3.6);
    expect(byRef.SW6.cat).toBe('button');
    expect(byRef.SW6.defaultShape).toBe('rect');
    expect(byRef.SW6.baseW).toBe(7.0);
    expect(byRef.SW6.baseH).toBe(7.0);
    expect(byRef.PON.cat).toBe('button');
    expect(byRef.PON.defaultShape).toBe('rect');
    expect(byRef.SW7.cat).toBe('button');
    expect(byRef.SW7.defaultShape).toBe('notch');
    expect(byRef.SW8.defaultShape).toBe('notch');
    expect(byRef.SW9.defaultShape).toBe('notch');
    expect(byRef.RESET1.defaultShape).toBe('notch');

    expect(byRef.SW10.cat).toBe('switch');
    expect(byRef.SW10.defaultShape).toBe('notch');
    expect(byRef.SW11.cat).toBe('switch');
    expect(byRef.SW11.defaultShape).toBe('notch');
    expect(byRef.SW12.cat).toBe('switch');
    expect(byRef.CH1.cat).toBe('switch');
    expect(byRef.CH1.defaultShape).toBe('notch');
    expect(byRef.SW13.cat).toBe('switch');
    expect(byRef.U23.cat).toBe('switch');
    expect(byRef.U23.desc).toContain('波轮');
    expect(byRef.SW14.defaultShape).toBe('slot');
    expect(byRef.SW15.defaultShape).toBe('rect');
    expect(byRef.SW15.baseW).toBe(7.6);
    expect(byRef.SW16.cat).toBe('switch');
    expect(byRef.SW16.defaultShape).toBe('rect');
    expect(byRef.SW17.desc).toContain('DIP');
    expect(byRef.SW18.cat).toBe('switch');
    expect(byRef.SW18.desc).toContain('DIP');

    expect(byRef.U2).toBeUndefined();
    expect(byRef.SK1).toBeUndefined();
    expect(byRef.KEY1).toBeUndefined();
    expect(byRef.SJ1).toBeUndefined();
    expect(byRef.U13).toBeUndefined();
    expect(byRef.U25).toBeUndefined();
    expect(byRef.U26).toBeUndefined();
  });

  test('POT_ENCODER_LIBRARY, DISPLAY_CUTOUT_LIBRARY, ACOUSTIC_SENSOR_LIBRARY, HOLE_CUTOUT_LIBRARY, RCA connectors & battery/relay exclusions', () => {
    const { AboutPanelDrawingCutouts } = loadCutoutModules();
    const scene = {
      board_name: 'remaining-libs-100',
      bbox_mm: [0, 0, 180, 120],
      components: [
        // Pots & Encoders
        { ref: 'EC1', footprint_name: 'SW-TH_EC11', value: '', layer: 'Top Layer', x: 20, y: 20, w: 12, h: 12.5 },
        { ref: 'EC2', footprint_name: 'SW-TH_EC11B1524XX', value: '', layer: 'Top Layer', x: 50, y: -3.4, w: 14, h: 27.88 },
        { ref: 'R10', footprint_name: 'RES-ADJ-TH_RK09K1130AJ3', value: '200kΩ', layer: 'Top Layer', x: 80, y: 20, w: 13.2, h: 14.04 },
        { ref: 'R7', footprint_name: 'RES-ADJ-TH_RK097111080J', value: '10kΩ', layer: 'Top Layer', x: 105, y: 2.0, w: 10.25, h: 22.01 },
        { ref: 'PR1', footprint_name: 'R_3296', value: '50kΩ', layer: 'Top Layer', x: 130, y: 20, w: 10.26, h: 5.7 },
        { ref: 'R9', footprint_name: 'RES-ADJ-TH_3296X', value: '100Ω', layer: 'Top Layer', x: 175, y: 20, w: 11.9, h: 5.58 },
        { ref: 'R27', footprint_name: 'RES-ADJ-SMD_3224W', value: '100kΩ', layer: 'Top Layer', x: 150, y: 20, w: 5.58, h: 5.0 },
        // Displays (Active Area + FPC-only orientation)
        { ref: 'OLED1', footprint_name: 'OLED-TH_L38.0-W12.0_HS91L02W2C01', value: '', layer: 'Top Layer', x: 20, y: 55, w: 12.75, h: 38.75 },
        { ref: 'U26', footprint_name: 'LCD-SMD_HS096T01H13', value: '', layer: 'Top Layer', x: 40, y: 55, w: 14.25, h: 28.75 },
        { ref: 'U23', footprint_name: 'LCD-TH_HS96S01A', value: '', layer: 'Top Layer', x: 65, y: 55, w: 19.88, h: 2.1 },
        { ref: 'U5', footprint_name: '0.96寸TFT-RB09603B03-V00', value: '', layer: 'Top Layer', x: 90, y: 55, w: 1.87, h: 8.22 },
        { ref: 'U3', footprint_name: 'SSD1306-1.3IN-30PIN', value: '', layer: 'Bottom Layer', x: 120, y: 55, w: 35.1, h: 23.6 },
        { ref: 'TFT1', footprint_name: '焊接式_TFT_1.14_135X240_13PIN', value: '', layer: 'Top Layer', x: 155, y: 55, w: 18.3, h: 31.7 },
        { ref: 'DIG', footprint_name: 'led-seg-th_fj2381ah_1', value: '', layer: 'Top Layer', x: 30, y: 95, w: 23.45, h: 10.77 },
        { ref: 'LEDSEG', footprint_name: 'LED-SEG-TH_12P-L30.0-W14.0-P2.54-S10.26-BL', value: '', layer: 'Top Layer', x: 65, y: 95, w: 30.76, h: 14.75 },
        // Acoustic & Sensors
        { ref: 'BZ1', footprint_name: 'buz-smd_l4.0-w4.0-p3.50-l', value: '4kHz', layer: 'Top Layer', x: 95, y: 95, w: 4.9, h: 4.65 },
        { ref: 'BZ2', footprint_name: 'BUZ-SMD_4P-L7.5-W7.5-P6.20-TL-1', value: '', layer: 'Top Layer', x: 110, y: 95, w: 9.1, h: 9.1 },
        { ref: 'BZ3', footprint_name: 'BUZ-TH_BD12.0-P7.60-D0.6-FD', value: '', layer: 'Top Layer', x: 125, y: 95, w: 12.73, h: 12.71 },
        { ref: 'MK1', footprint_name: 'MIC-SMD_L3.76-W2.95', value: '', layer: 'Top Layer', x: 140, y: 95, w: 4.2, h: 3.4 },
        { ref: 'TOF1', footprint_name: 'OPTO-SMD_12P_VL53L0CXV0DH-1', value: '', layer: 'Top Layer', x: 152, y: 95, w: 3.7, h: 5.21 },
        { ref: 'BMP1', footprint_name: 'SENSORM-SMD_BMP388', value: '', layer: 'Bottom Layer', x: 165, y: 95, w: 2.79, h: 2.79 },
        // Holes (including TP1=M2.5, TP2=M3_圆, K1=TH_BD4.0-D2.0, M1=M2铜柱, U25=SMTSO, real TP3=TestPoint)
        { ref: 'TP1', footprint_name: 'M2.5螺丝孔', value: '', layer: 'Top Layer', x: 5, y: 115, w: 5, h: 5 },
        { ref: 'TP2', footprint_name: 'M3_圆', value: '', layer: 'Top Layer', x: 15, y: 115, w: 6.8, h: 6.8 },
        { ref: 'TP3', footprint_name: 'Test-Point-0.5mm', value: 'GND', layer: 'Top Layer', x: 25, y: 115, w: 1.5, h: 1.5 },
        { ref: 'K1', footprint_name: 'TH_BD4.0-D2.0', value: '', layer: 'Bottom Layer', x: 35, y: 115, w: 4.6, h: 4.6 },
        { ref: 'M1', footprint_name: 'M2铜柱_ZML', value: 'M2铜柱', layer: 'Top Layer', x: 45, y: 115, w: 3.7, h: 4.77 },
        { ref: 'U25', footprint_name: 'SMD_SMTSO3060CTJ', value: '', layer: 'Bottom Layer', x: 55, y: 115, w: 7.79, h: 7.81 },
        // RCA/AV connector
        { ref: 'AV1', footprint_name: 'AV-8.4-5A', value: '', layer: 'Top Layer', x: 1.0, y: 80, w: 15.93, h: 12.25 },
        // Excluded batteries & relays
        { ref: 'BT1', footprint_name: 'BAT-TH_18650-C9900004923', value: '18650', layer: 'Top Layer', x: 100, y: 35, w: 21.6, h: 78.5 },
        { ref: 'BT2', footprint_name: 'BAT-SMD_CR1220-2ZX', value: 'CR1220', layer: 'Top Layer', x: 125, y: 35, w: 22.2, h: 15.17 },
        { ref: 'BT3', footprint_name: 'BAT-SMD_CR2032', value: 'CR2032', layer: 'Top Layer', x: 150, y: 35, w: 24.0, h: 20.0 },
        { ref: 'RELAY1', footprint_name: 'RELAY-SMD_HFD4-5-SR', value: 'HFD4', layer: 'Top Layer', x: 165, y: 75, w: 10.75, h: 8.94 },
      ],
      pads: [
        ...makePads('EC2', [44, 56], [6.5, 9.0], 1.5, 1.5, 2.0, 'Multi-Layer'),
        ...makePads('OLED1', [16, 18.54, 21.08, 23.62], [38], 1.5, 1.5, 1.0, 'Multi-Layer'),
        ...makePads('U26', [36, 38.5, 41.5, 44], [43], 0.5, 1.2, 0, 'Top Layer'),
        ...makePads('U23', [56, 62, 68, 74], [55], 1.5, 1.5, 1.0, 'Multi-Layer'),
        ...makePads('U5', [90], [51.5, 53.8, 56.2, 58.5], 0.8, 0.5, 0, 'Top Layer'),
        ...makePads('U3', [110, 116, 124, 130], [45], 0.5, 1.5, 0, 'Bottom Layer'),
        ...makePads('TFT1', [151, 153.5, 156.5, 159], [42], 0.5, 1.5, 0, 'Top Layer'),
        ...makePads('DIG', [22, 38], [91, 99], 1.5, 1.5, 1.0, 'Multi-Layer'),
        ...makePads('LEDSEG', [58, 72], [89, 101], 1.5, 1.5, 1.0, 'Multi-Layer'),
      ],
    };

    const model = AboutPanelDrawingCutouts.recognizeCutouts(scene);
    const byRef = Object.fromEntries(model.cutouts.map((c) => [c.ref, c]));

    expect(byRef.EC1.defaultShape).toBe('circle');
    expect(byRef.EC1.baseD).toBe(7.4);
    expect(byRef.EC2.defaultShape).toBe('notch');
    expect(byRef.EC2.baseH).toBeGreaterThan(10.0);
    expect(byRef.R10.defaultShape).toBe('circle');
    expect(byRef.R10.baseD).toBe(7.2);
    expect(byRef.R7.defaultShape).toBe('notch');
    expect(byRef.PR1.defaultShape).toBe('circle');
    expect(byRef.PR1.baseD).toBe(2.8);
    expect(byRef.R9.defaultShape).toBe('notch');
    expect(byRef.R27.baseD).toBe(2.5);

    expect(byRef.OLED1.baseW).toBe(7.5);
    expect(byRef.OLED1.baseH).toBe(22.4);
    expect(byRef.U26.baseW).toBe(10.9);
    expect(byRef.U26.baseH).toBe(21.7);
    expect(byRef.U23.baseW).toBe(21.7);
    expect(byRef.U23.baseH).toBe(10.9);
    expect(byRef.U5.baseW).toBe(10.9);
    expect(byRef.U5.baseH).toBe(21.7);
    expect(byRef.U3.baseW).toBe(29.4);
    expect(byRef.U3.baseH).toBe(14.7);
    expect(byRef.TFT1.baseW).toBe(14.9);
    expect(byRef.TFT1.baseH).toBe(24.9);
    expect(byRef.DIG.baseW).toBe(22.5);
    expect(byRef.DIG.baseH).toBe(10.0);
    expect(byRef.LEDSEG.baseW).toBe(30.0);
    expect(byRef.LEDSEG.baseH).toBe(14.0);

    expect(byRef.BZ1.baseD).toBe(2.0);
    expect(byRef.BZ2.baseD).toBe(3.2);
    expect(byRef.BZ3.baseD).toBe(4.5);
    expect(byRef.MK1.baseD).toBe(1.5);
    expect(byRef.TOF1.baseW).toBe(2.4);
    expect(byRef.TOF1.baseH).toBe(4.4);
    expect(byRef.BMP1.cat).toBe('hole');
    expect(byRef.BMP1.baseD).toBe(2.0);

    expect(byRef.TP1.baseD).toBe(2.7);
    expect(byRef.TP1.defaultChecked).toBe(true);
    expect(byRef.TP2.baseD).toBe(3.2);
    expect(byRef.TP3.baseD).toBe(1.5);
    expect(byRef.TP3.defaultChecked).toBe(false);
    expect(byRef.K1.cat).toBe('hole');
    expect(byRef.K1.baseD).toBe(2.2);
    expect(byRef.M1.baseD).toBe(2.2);
    expect(byRef.U25.baseD).toBe(3.2);

    expect(byRef.AV1.cat).toBe('connector');
    expect(byRef.AV1.desc).toContain('RCA/AV');

    expect(byRef.BT1).toBeUndefined();
    expect(byRef.BT2).toBeUndefined();
    expect(byRef.BT3).toBeUndefined();
    expect(byRef.RELAY1).toBeUndefined();
  });

  test('vertical USB-A receptacles (0°/90°/180°/270°) produce rotated rectangular openings instead of 14.4x14.4 squares', () => {
    const { AboutPanelDrawingCutouts } = loadCutoutModules();
    const scene = {
      board_name: 'Demo_1B_Circular',
      bbox_mm: [0, 0, 56, 56],
      components: [
        { ref: 'USB1', footprint_name: 'USB-A-TH_AF180', value: 'USB-A 立式母座', layer: 'Top Layer', x: 28, y: 14, w: 14.4, h: 14.4, rotation: 0, estimatedHeightMm: 13.7 },
        { ref: 'USB2', footprint_name: 'USB-A-TH_AF180', value: 'USB-A 立式母座', layer: 'Top Layer', x: 42, y: 28, w: 14.4, h: 14.4, rotation: 90, estimatedHeightMm: 13.7 },
        { ref: 'USB3', footprint_name: 'USB-A-TH_AF180', value: 'USB-A 立式母座', layer: 'Top Layer', x: 28, y: 42, w: 14.4, h: 14.4, rotation: 180, estimatedHeightMm: 13.7 },
        { ref: 'USB4', footprint_name: 'USB-A-TH_AF180', value: 'USB-A 立式母座', layer: 'Top Layer', x: 14, y: 28, w: 14.4, h: 14.4, rotation: 270, estimatedHeightMm: 13.7 },
      ],
      pads: [],
    };
    const model = AboutPanelDrawingCutouts.recognizeCutouts(scene);
    const byRef = Object.fromEntries(model.cutouts.map(c => [c.ref, c]));

    for (const ref of ['USB1', 'USB2', 'USB3', 'USB4']) {
      expect(byRef[ref]).toBeDefined();
      expect(byRef[ref].cat).toBe('connector');
      expect(byRef[ref].desc).toContain('USB-A 立式母座');
      expect(byRef[ref].heightMm).toBe(13.7);
      expect(byRef[ref].baseW).not.toBe(byRef[ref].baseH);
    }
    // 0° and 180°: long axis horizontal (14.4 x 6.6)
    expect(byRef.USB1.baseW).toBeCloseTo(14.4, 1);
    expect(byRef.USB1.baseH).toBeCloseTo(6.6, 1);
    expect(byRef.USB3.baseW).toBeCloseTo(14.4, 1);
    expect(byRef.USB3.baseH).toBeCloseTo(6.6, 1);
    // 90° and 270°: long axis vertical (6.6 x 14.4)
    expect(byRef.USB2.baseW).toBeCloseTo(6.6, 1);
    expect(byRef.USB2.baseH).toBeCloseTo(14.4, 1);
    expect(byRef.USB4.baseW).toBeCloseTo(6.6, 1);
    expect(byRef.USB4.baseH).toBeCloseTo(14.4, 1);
  });
});
