import { beforeEach, describe, expect, test, vi } from 'vitest';
import {
  getPcbCanvasEngine,
  createThermalCanvas,
  createThermalViewer3D,
} from 'panel:thermal-canvas';
import panelHtml from '../iframe/src/html/physics_thermal.html?raw';

function makeBoardWithCutoutScene() {
  return {
    bbox: [0, 0, 40, 30],
    layers: [
      { name: 'TopLayer', layer_id: 1 },
      { name: 'BottomLayer', layer_id: 2 },
    ],
    outline: {
      exterior: [[0, 0], [40, 0], [40, 30], [0, 30]],
      cutouts: [
        [[15, 10], [25, 10], [25, 20], [15, 20]],
      ],
    },
    vias: [],
    pads: [],
    traces: [],
    pours: [],
    components: [],
  };
}

function make2LayerWithSolidResult(tempOffset = 0) {
  const nx = 40;
  const ny = 30;
  const dx = 1.0;
  const origin = [0, 0];
  const layerNames = ['TopLayer', 'BottomLayer'];
  const layerZ = [0.0, 1.6];
  const fields = layerNames.map((name, li) => {
    const z = layerZ[li];
    const arr = new Array(nx * ny);
    for (let iy = 0; iy < ny; iy += 1) {
      for (let ix = 0; ix < nx; ix += 1) {
        arr[iy * nx + ix] = Number((40 + 0.5 * ix - 5 * z + tempOffset).toFixed(3));
      }
    }
    return { layer: name, z_mm: z, temp_c: arr };
  });
  return {
    nx,
    ny,
    dx_mm: dx,
    origin_mm: origin,
    layer_names: layerNames,
    layer_z_mm: layerZ,
    fields,
    volume_key: 'vk-test-3d',
    solid_voxels: [
      {
        solid_id: 'HS1',
        name: 'Heatsink_U1',
        refdes: 'U1',
        centers_mm: [10, 15, 3.0, 10, 15, 5.0],
        cell_sizes_mm: [6, 6, 2, 6, 6, 2],
        temperatures_c: [72.5 + tempOffset, 61.0 + tempOffset],
      },
    ],
    devices: [],
    min_temp_c: 30 + tempOffset,
    peak_temp_c: 80 + tempOffset,
    solved_ambient_c: 25,
  };
}

function makeMock2dContext() {
  const noop = () => {};
  return {
    save: noop,
    restore: noop,
    scale: noop,
    beginPath: noop,
    closePath: noop,
    moveTo: noop,
    lineTo: noop,
    arc: noop,
    rect: noop,
    fill: noop,
    clip: noop,
    stroke: noop,
    fillRect: noop,
    strokeRect: noop,
    clearRect: noop,
    translate: noop,
    rotate: noop,
    setTransform: noop,
    setLineDash: noop,
    drawImage: noop,
    createImageData: (w, h) => ({ width: w, height: h, data: new Uint8ClampedArray(w * h * 4) }),
    putImageData: noop,
    getImageData: (x, y, w, h) => ({ width: w, height: h, data: new Uint8ClampedArray(w * h * 4) }),
    createLinearGradient: () => ({ addColorStop: noop }),
    measureText: (t) => ({ width: String(t).length * 6.5 }),
    fillText: noop,
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    lineCap: 'butt',
    lineJoin: 'miter',
    globalAlpha: 1,
    font: '',
    textAlign: 'left',
    textBaseline: 'alphabetic',
  };
}

function makeMockWebGL2Context() {
  const calls = [];
  const noop = () => {};
  return {
    calls,
    VERTEX_SHADER: 0x8B31,
    FRAGMENT_SHADER: 0x8B30,
    COMPILE_STATUS: 0x8B81,
    LINK_STATUS: 0x8B82,
    ARRAY_BUFFER: 0x8892,
    ELEMENT_ARRAY_BUFFER: 0x8893,
    STATIC_DRAW: 0x88E4,
    DYNAMIC_DRAW: 0x88E8,
    FLOAT: 0x1406,
    UNSIGNED_SHORT: 0x1403,
    TRIANGLES: 0x0004,
    TEXTURE_2D: 0x0DE1,
    TEXTURE0: 0x84C0,
    RGBA: 0x1908,
    UNSIGNED_BYTE: 0x1401,
    TEXTURE_MIN_FILTER: 0x2801,
    TEXTURE_MAG_FILTER: 0x2800,
    TEXTURE_WRAP_S: 0x2802,
    TEXTURE_WRAP_T: 0x2803,
    LINEAR: 0x2601,
    CLAMP_TO_EDGE: 0x812F,
    UNPACK_ALIGNMENT: 0x0CF5,
    DEPTH_TEST: 0x0B71,
    BLEND: 0x0BE2,
    SRC_ALPHA: 0x0302,
    ONE_MINUS_SRC_ALPHA: 0x0303,
    COLOR_BUFFER_BIT: 0x4000,
    DEPTH_BUFFER_BIT: 0x0100,
    createShader: () => ({}),
    shaderSource: noop,
    compileShader: noop,
    getShaderParameter: () => true,
    getShaderInfoLog: () => '',
    deleteShader: noop,
    createProgram: () => ({}),
    attachShader: noop,
    linkProgram: noop,
    getProgramParameter: () => true,
    getProgramInfoLog: () => '',
    deleteProgram: noop,
    createVertexArray: () => ({}),
    bindVertexArray: noop,
    deleteVertexArray: noop,
    createBuffer: () => ({}),
    bindBuffer: noop,
    bufferData: noop,
    deleteBuffer: noop,
    enableVertexAttribArray: noop,
    vertexAttribPointer: noop,
    vertexAttribDivisor: noop,
    createTexture: () => ({}),
    bindTexture: noop,
    texParameteri: noop,
    pixelStorei: noop,
    texImage2D: (...args) => { calls.push(['texImage2D', args.length]); },
    deleteTexture: noop,
    activeTexture: noop,
    useProgram: noop,
    getAttribLocation: () => 0,
    getUniformLocation: (_, name) => ({ name }),
    uniformMatrix4fv: noop,
    uniform3fv: noop,
    uniform3f: noop,
    uniform2f: noop,
    uniform1f: noop,
    uniform1i: noop,
    viewport: noop,
    enable: noop,
    disable: noop,
    depthMask: noop,
    blendFunc: noop,
    clearColor: noop,
    clear: noop,
    drawElements: (mode, count) => { calls.push(['drawElements', count]); },
    drawElementsInstanced: (mode, count, type, offset, primcount) => {
      calls.push(['drawElementsInstanced', primcount]);
    },
  };
}

describe('2D cross-section board cutout masking, sample count, and WebGL2 3D thermal viewer', () => {
  beforeEach(() => {
    document.body.innerHTML = panelHtml;
    const study = document.getElementById('thermalStudy');
    if (study) study.hidden = false;
    const canvas = document.getElementById('thCanvas');
    if (canvas) {
      Object.defineProperty(canvas, 'offsetParent', { value: document.body, configurable: true });
      Object.defineProperty(canvas, 'clientWidth', { value: 400, configurable: true });
      Object.defineProperty(canvas, 'clientHeight', { value: 300, configurable: true });
      const rect = {
        left: 0, top: 0, right: 400, bottom: 300, width: 400, height: 300, x: 0, y: 0, toJSON() {},
      };
      canvas.getBoundingClientRect = () => rect;
      if (canvas.parentElement) canvas.parentElement.getBoundingClientRect = () => rect;
    }
    const secCanvas = document.getElementById('thSectionCanvas');
    if (secCanvas) {
      Object.defineProperty(secCanvas, 'clientWidth', { value: 520, configurable: true });
      Object.defineProperty(secCanvas, 'clientHeight', { value: 148, configurable: true });
    }
    const glCanvas = document.getElementById('th3dCanvas');
    if (glCanvas) {
      Object.defineProperty(glCanvas, 'clientWidth', { value: 480, configurable: true });
      Object.defineProperty(glCanvas, 'clientHeight', { value: 320, configurable: true });
      glCanvas.getBoundingClientRect = () => ({
        left: 0, top: 0, right: 480, bottom: 320, width: 480, height: 320, x: 0, y: 0, toJSON() {},
      });
    }
    vi.stubGlobal('requestAnimationFrame', (fn) => { fn(0); return 1; });
    vi.stubGlobal('cancelAnimationFrame', () => {});
  });

  test('2D cross-section masks board cutouts to null and respects configurable sample count', () => {
    vi.spyOn(window.HTMLCanvasElement.prototype, 'getContext').mockImplementation((kind) => (
      kind === '2d' ? makeMock2dContext() : null
    ));

    const view = createThermalCanvas(() => {}, {});
    const scene = makeBoardWithCutoutScene();
    const res = make2LayerWithSolidResult(0);
    // Remove solid_voxels so this test exercises pure client-side masked sampling
    res.solid_voxels = [];
    view.update(scene, res, 0, [], null);

    const engine = getPcbCanvasEngine();
    // Line passes directly through cutout [15..25] x [10..20] at y=15
    engine.setProbePoint(5, 15, { layer: 'TopLayer', layerIndex: 0 });
    engine.setProbePoint(35, 15, { layer: 'TopLayer', layerIndex: 0 });
    view.update(scene, res, 0, [], null);

    // Change sample count selector to 32
    const sampleSelect = /** @type {HTMLSelectElement} */ (document.getElementById('thSectionSamples'));
    sampleSelect.value = '32';
    sampleSelect.dispatchEvent(new window.Event('change'));

    // Open drawer and inspect slice
    document.getElementById('thSectionToggle').click();
    const slice = view.sectionDrawer.getLastSlice();
    expect(slice).toBeTruthy();
    expect(slice.nSamples).toBe(32);
    // Endpoints at x=5 and x=35 are on-board -> finite temperature
    expect(slice.layers[0].tempC[0]).not.toBeNull();
    expect(slice.layers[0].tempC[31]).not.toBeNull();
    // Midpoint at x=20, y=15 is inside cutout -> null gap!
    expect(slice.layers[0].tempC[15]).toBeNull();
    expect(slice.layers[0].tempC[16]).toBeNull();
  });

  test('WebGL2 3D viewer renders PCB layers + instanced 3D solid voxels, clips, picks, and falls back on context loss', () => {
    const mockGl = makeMockWebGL2Context();
    const glCanvas = /** @type {HTMLCanvasElement} */ (document.getElementById('th3dCanvas'));
    glCanvas.getContext = vi.fn((kind) => (kind === 'webgl2' ? mockGl : null));

    const fallbackReasons = [];
    const viewer = createThermalViewer3D({
      canvas: glCanvas,
      onFallbackTo2D: (reason) => fallbackReasons.push(reason),
    });

    const res = make2LayerWithSolidResult(0);
    viewer.update({ result: res, scaleLow: 25, scaleHigh: 85, colorRamp: 'physics_heat' });
    expect(viewer.setActive(true)).toBe(true);
    expect(viewer.isSupported()).toBe(true);
    expect(viewer.getLayerCount()).toBe(2);
    expect(viewer.getVoxelCount()).toBe(2);

    // Verify both PCB layer textures + quad draws AND instanced 3D voxel draw occurred
    const texUploads = mockGl.calls.filter(c => c[0] === 'texImage2D');
    const quadDraws = mockGl.calls.filter(c => c[0] === 'drawElements');
    const instancedDraws = mockGl.calls.filter(c => c[0] === 'drawElementsInstanced');
    expect(texUploads.length).toBeGreaterThanOrEqual(2);
    expect(quadDraws.length).toBeGreaterThanOrEqual(2);
    expect(instancedDraws.some(c => c[1] === 2)).toBe(true);

    // Clipping slider updates clip state
    viewer.setClip('x', 0.5);
    viewer.setClip('y', 0.75);
    viewer.setClip('z', 0.8);
    expect(viewer.getClip()).toEqual({ x: 0.5, y: 0.75, z: 0.8 });

    // Transient snapshot update refreshes voxel temperatures without error
    const hotter = make2LayerWithSolidResult(20);
    viewer.update({ result: hotter, scaleLow: 25, scaleHigh: 105, colorRamp: 'physics_heat' });

    // Simulate WebGL context loss -> triggers automatic fallback to 2D
    glCanvas.dispatchEvent(new window.Event('webglcontextlost'));
    expect(fallbackReasons.length).toBeGreaterThan(0);
    expect(viewer.isActive()).toBe(false);

    viewer.dispose();
  });

  test('WebGL2 unavailable triggers graceful automatic fallback to 2D', () => {
    const glCanvas = /** @type {HTMLCanvasElement} */ (document.getElementById('th3dCanvas'));
    glCanvas.getContext = vi.fn(() => null);

    const fallbackReasons = [];
    const viewer = createThermalViewer3D({
      canvas: glCanvas,
      onFallbackTo2D: (reason) => fallbackReasons.push(reason),
    });

    const ok = viewer.setActive(true);
    expect(ok).toBe(false);
    expect(viewer.isSupported()).toBe(false);
    expect(fallbackReasons.length).toBeGreaterThan(0);
    viewer.dispose();
  });
});
