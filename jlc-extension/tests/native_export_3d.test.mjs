import { Blob, Buffer, File } from 'node:buffer';
import { readFileSync } from 'node:fs';
import { CompressionStream, DecompressionStream } from 'node:stream/web';
import { TextDecoder, TextEncoder } from 'node:util';
import { crc32, inflateRawSync } from 'node:zlib';
import { describe, expect, test, vi } from 'vitest';

const read = name => readFileSync(new URL('../iframe/src/' + name, import.meta.url), 'utf8');
const modules = [...read('index.tpl.html').matchAll(/^@@include js\/(about_(?:modal|geometry_utils|export_3d\w*)\.js)$/gm)]
  .map(m => read('js/' + m[1])).join('\n');
const init = new Function('window', 'document', 'eda', 'state', 'Blob', 'TextEncoder', 'TextDecoder',
  'DecompressionStream', 'readEdaProjectContext', 'hasEda', 'MIL_PER_MM', 'module', 'process',
  [read('js/core_utils.js'), modules, read('js/physics_eda.js'), read('js/ws_signoff_3d.js'),
    'return {api:AboutExport3D, catalog:AboutExport3DCatalog, zip:AboutGeometryUtils.buildStoreZip,',
    'collect:collectHost3DMeshForCollision, signoff:WsSignoff3d};'].join('\n'));

function tetra(offset = 0, start = 0) {
  const vertices = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]];
  return vertices.map(([x, y, z]) => 'v ' + [x + offset, y, z].join(' ') + '\n').join('') +
    [[1, 3, 2], [1, 2, 4], [2, 3, 4], [3, 1, 4]]
      .map(face => 'f ' + face.map(i => i + start).join(' ') + '\n').join('');
}

// Interleaved JLC-style OBJ with duplicated vertex slots across a material seam.
// Three faces share an edge, two use the same winding, and the last face has zero area.
function nativeMesh(zip) {
  const obj = [
    '# Designed by EasyEDA Pro', 'mtllib Main.mtl', 'usemtl mtl1',
    'v 0 0 0', 'v 1 0 0', 'v 0 1 0', 'vn 0 0 1', 'f 1//1 2//1 3//1',
    'usemtl mtl2', 'v 0 0 0', 'v 1 0 0', 'v 0 0 1', 'vn 0 -1 0', 'f 4//2 5//2 6//2',
    'v 0 -1 0', 'f 2//1 1//1 7//1', 'f 1//1 4//1 3//1',
  ].join('\r\n');
  return new File([zip([
    { name: 'Main.mtl', data: 'newmtl mtl1\nnewmtl mtl2\n' },
    { name: 'Main.obj', data: obj },
  ])], 'Main.zip');
}

// Decode with Node's zlib independently of the panel's ZIP implementation.
async function unpack3mf(file) {
  const bytes = Buffer.from(await file.arrayBuffer());
  const end = bytes.length - 22;
  expect(bytes.readUInt32LE(end)).toBe(0x06054b50);
  expect(bytes.readUInt16LE(end + 10)).toBe(3);
  let cd = bytes.readUInt32LE(end + 16);
  expect(cd + bytes.readUInt32LE(end + 12)).toBe(end);
  const files = new Map();
  while (cd < end) {
    expect(bytes.readUInt32LE(cd)).toBe(0x02014b50);
    const nameLen = bytes.readUInt16LE(cd + 28);
    const name = bytes.toString('utf8', cd + 46, cd + 46 + nameLen);
    const local = bytes.readUInt32LE(cd + 42);
    expect(bytes.readUInt32LE(local)).toBe(0x04034b50);
    expect(bytes.toString('utf8', local + 30, local + 30 + bytes.readUInt16LE(local + 26))).toBe(name);
    // Check method, timestamp, CRC, packed size and original size in both headers.
    expect(bytes.subarray(local + 8, local + 26)).toEqual(bytes.subarray(cd + 10, cd + 28));
    const method = bytes.readUInt16LE(cd + 10);
    expect([0, 8]).toContain(method);
    const pos = local + 30 + nameLen + bytes.readUInt16LE(local + 28);
    const packed = bytes.subarray(pos, pos + bytes.readUInt32LE(cd + 20));
    const data = method === 8 ? inflateRawSync(packed) : packed;
    expect(data.length).toBe(bytes.readUInt32LE(cd + 24));
    expect(crc32(data)).toBe(bytes.readUInt32LE(cd + 16));
    files.set(name, { method, text: data.toString('utf8') });
    cd += 46 + nameLen + bytes.readUInt16LE(cd + 30) + bytes.readUInt16LE(cd + 32);
  }
  expect(cd).toBe(end);
  expect(files.get('_rels/.rels').text).toContain('/3D/3dmodel.model');
  expect(files.get('[Content_Types].xml').text).toContain('3dmodel+xml');
  return files.get('3D/3dmodel.model');
}

function part(start) {
  const ids = a => a.map(i => '#' + (i + start)).join(',');
  const lines = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]].map(([x, y, z]) =>
    "CARTESIAN_POINT('',(" + [x + start, y, z] + '))');
  for (const points of [[1, 3, 2], [1, 2, 4], [2, 3, 4], [3, 1, 4]]) {
    lines.push("POLY_LOOP('',(" + ids(points) + '))');
    lines.push("FACE_OUTER_BOUND('',#" + (lines.length + start) + ',.T.)');
    lines.push("FACE('',(#" + (lines.length + start) + '))');
  }
  return lines.map((l, i) => '#' + (i + 1 + start) + '=' + l + ';').join('\n');
}

// Small structural STEP fixture, including repeated placements of one part.
const step = [
  'ISO-10303-21;', 'HEADER;', "FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));", 'ENDSEC;', 'DATA;',
  "/* ignored ; #102 */ #100=PRODUCT_DEFINITION('assy;#999','','','');",
  "#101=PRODUCT_DEFINITION('part','','','');", part(0),
  "#17=CLOSED_SHELL('',(#7,#10,#13,#16));", "#18=FACETED_BREP('a''b',#17);",
  "#19=PRODUCT_DEFINITION_SHAPE('','',#100);", "#20=PRODUCT_DEFINITION_SHAPE('','',#101);",
  "#21=SHAPE_REPRESENTATION('',(),#1);", "#22=FACETED_BREP_SHAPE_REPRESENTATION('',(#18),#1);",
  '#23=SHAPE_DEFINITION_REPRESENTATION(#19,#21);', '#24=SHAPE_DEFINITION_REPRESENTATION(#20,#22);',
  "#25=NEXT_ASSEMBLY_USAGE_OCCURRENCE('FPC1','','',#100,#101,$);",
  "#26=NEXT_ASSEMBLY_USAGE_OCCURRENCE('FPC2','','',#100,#101,$);", 'ENDSEC;', 'END-ISO-10303-21;',
].join('\n');

function workspace() {
  const doc = document.implementation.createHTMLDocument('3D');
  doc.body.innerHTML = '<button id="btnExport3d"></button><div id="aboutBindCountText"></div>';
  const write = vi.fn();
  const components = [
    { designator: 'FPC1', footprint: 'FPC-8', getState_Model3D: () => ({ uuid: 'real-fpc', name: 'FPC Horizontal' }) },
    { designator: 'FPC2', getState_Model3DUuid: () => 'legacy' },
    { designator: 'USB1', footprint: 'USB-C', getState_Model3D: () => ({ uuid: 'real-usb' }) },
    { designator: 'M1', getState_Model3D: () => ({ uuid: '' }), getState_OtherProperty: () => ({ '3D Model': 'stale' }) },
    { designator: 'M2', model3dUuid: 'jlc3d-old' },
  ].map(c => ({ ...c, setState_Model3DUuid: write, setState_OtherProperty: write, done: write }));
  const generate = vi.fn(async (_, type) => type === 'step' ? new File([step], 'test.step') : 'o FPC1\n' + tetra());
  const save = vi.fn();
  const eda = {
    pcb_ManufactureData: { get3DFile: generate },
    pcb_PrimitiveComponent: { getAll: vi.fn(async () => components), modify: write },
    sys_FileSystem: { saveFile: save },
  };
  const context = { hasOpenPcb: true, projectUuid: 'project', documentUuid: 'pcb', boardName: 'Main' };
  const state = { boardToken: 'board', loadedBoardIdentity: { ...context }, canvasRevision: 1,
    pcbScene: { pads: [{ x: 4, y: 5, drill: 3.2, ref: 'M1' }, { x: 4, y: 5, drill: 3.2, ref: 'M1' }] } };
  const loaded = init({}, doc, eda, state, Blob, TextEncoder, TextDecoder, DecompressionStream,
    async () => ({ ...context }), () => true, 1 / 0.0254, undefined, undefined);
  const id = name => doc.getElementById(name);
  return { ...loaded, state, generate, save, write, components, eda, context, id, doc };
}

function expectCompactReport(id) {
  expect(id('export3dQualityNotes')).toBeNull();
  if (['stl', '3mf'].includes(id('export3dFormatSelect').value)) {
    expect(id('export3dMeshMeta').hidden).toBe(true);
    expect(id('export3dMeshMeta').textContent).toBe('');
  }
  const text = id('export3dModal').textContent;
  expect(text).not.toMatch(/开放边|多重共边|边方向冲突|非流形顶点|非正体积壳|未核对安装孔/);
  expect(text).not.toMatch(/文件没有可对应的位号|未绑定或标识异常|直径 ≥ 2 mm 的钻孔|文件未核到 \d+ 个已登记位号/);
}

function expandInventory(id) {
  const inventory = id('export3dInventory');
  expect(inventory.tagName).toBe('DETAILS');
  expect(inventory.hidden).toBe(false);
  expect(inventory.open).toBe(false);
  expect(inventory.querySelector('summary').contains(id('export3dBoundBadge'))).toBe(true);
  const table = id('export3dTableBody');
  expect(table.rows).toHaveLength(0);
  inventory.open = true;
  inventory.dispatchEvent(new Event('toggle'));
  expect(table.rows).toHaveLength(5);
  return table;
}

describe('native board workflow', () => {
  test('keeps a native reference report compact with no borrowed refdes or drill evidence', async () => {
    const { api, id, generate, zip, state } = workspace();
    state.pcbScene.pads = [];
    generate.mockResolvedValue(nativeMesh(zip));
    api.open({ format: '3mf' });
    await vi.waitFor(() => expect(id('export3dBoundBadge').textContent).toBe('已登记 3/5'));
    const button = id('btnConfirmExport3d');
    expect(id('export3dUnitLabel').hidden).toBe(true);
    expect(button.textContent).toBe('按毫米转换');
    expect(button.disabled).toBe(false);
    await button.onclick();
    expect(button.textContent).toBe('保存参考 3MF');
    expectCompactReport(id);
    const table = expandInventory(id);
    expect(table.textContent).not.toContain('未核到');
    expect([...table.rows].filter(row => row.textContent.includes('已登记'))).toHaveLength(3);
    expectCompactReport(id);

    // Omitting the paragraph in the modal must not remove the underlying evidence.
    const { quality } = await api.exportFile('3mf', { millimeters: true, allowReference: true });
    expect(quality.open).toBeGreaterThan(0);
    expect(quality.shared).toBeGreaterThan(0);
    expect(quality.warnings.join(' ')).toContain('未核对安装孔');
    expect(quality.missingModels).toEqual(['M1', 'M2']);
  });

  test('board-only, vias and full assembly require separate native requests', async () => {
    const { api, id, generate, save } = workspace();
    api.open({ format: 'stl' });
    await vi.waitFor(() => expect(id('export3dBoundBadge').textContent).toContain('3/5'));
    id('export3dBoardOnly').click();
    expect(id('export3dInventory').hidden).toBe(true);
    const button = id('btnConfirmExport3d');
    await button.onclick();
    expect(generate).toHaveBeenLastCalledWith('Main', 'obj', [], 'Outfit', false);
    expect(id('export3dInventory').hidden).toBe(true);
    expectCompactReport(id);
    await button.onclick();
    expect(save.mock.calls[0][1]).toBe('Main-board.stl');
    id('export3dVias').click();
    await button.onclick();
    expect(generate).toHaveBeenLastCalledWith('Main', 'obj', ['Via'], 'Outfit', false);
    id('export3dBoardOnly').click();
    expect(id('export3dInventory').hidden).toBe(false);
    await button.onclick();
    expect(generate).toHaveBeenLastCalledWith('Main', 'obj', ['Component Model', 'Via'], 'Outfit', false);
    expect(generate).toHaveBeenCalledTimes(3);
    expect(id('export3dBoundBadge').textContent).toContain('3/5');
    expectCompactReport(id);
    const plate = await api.exportFile('step', { boardOnly: true });
    expect(plate.filename).toBe('Main-board.step');
    expect(plate.quality.warnings.join(' ')).not.toContain('未绑定');
    expect(generate).toHaveBeenLastCalledWith('Main', 'step', [], 'Outfit', false);
  });

  test.each(['stl', '3mf'])('only a verified native board may cancel paired internal faces for %s', async format => {
    const { api, generate } = workspace();
    // Two tetrahedra sharing a horizontal interface with opposite winding.
    const obj = tetra() + 'v 0 0 -1\nf 1 2 3\nf 2 1 5\nf 3 2 5\nf 1 3 5\n';
    generate.mockResolvedValue(obj);
    const options = { millimeters: true, allowReference: true, boardOnly: true, format };
    const plate = await api.exportFile(format, options);
    expect(plate.quality).toMatchObject({ triangleCount: 8, outputTriangleCount: 6, removedInternalFaces: 2,
      referenceOnly: false, printableTopology: true, shellCount: 1, spans: [1, 1, 2],
      sourceTopology: { shared: 3, printableTopology: false } });
    const unmodified = { referenceOnly: true, outputTriangleCount: 8 };
    expect((await api.inspectFile(obj, options)).quality).toMatchObject(unmodified);
    expect((await api.exportFile(format, { ...options, boardOnly: false })).quality).toMatchObject(unmodified);
    expect((await api.exportFile(format, { ...options, quick: true })).quality).toMatchObject(unmodified);
    generate.mockResolvedValue(obj + 'f 1 2 3\n');
    expect((await api.exportFile(format, options)).quality).toMatchObject({ referenceOnly: true, outputTriangleCount: 9 });
    generate.mockResolvedValue(obj + tetra(3, 5));
    expect((await api.exportFile(format, options)).quality).toMatchObject({ referenceOnly: true, outputTriangleCount: 12 });
  });

  test.each(['stl', '3mf'])('quick %s can be turned off and back on without regenerating the board', async format => {
    const { api, id, generate, save } = workspace();
    const source = new File([tetra()], 'Main.obj');
    generate.mockResolvedValue(source);
    api.open({ format });
    await vi.waitFor(() => expect(id('export3dBoundBadge').textContent).toContain('3/5'));
    const button = id('btnConfirmExport3d');
    const quick = id('export3dQuick');
    expect(quick.checked).toBe(false);
    quick.click();
    expect(button.textContent).toBe('按毫米转换');
    expect(id('export3dUnitLabel').hidden).toBe(true);
    expect(button.disabled).toBe(false);
    await button.onclick();
    expect(button.textContent).toBe('保存参考 ' + format.toUpperCase());
    expectCompactReport(id);
    const reread = vi.spyOn(source, 'slice');
    quick.click();
    expect(button.textContent).toBe('转换上次的 OBJ');
    await button.onclick();
    expect(button.textContent).toBe('保存 ' + format.toUpperCase());
    quick.click();
    await button.onclick();
    expect(button.textContent).toBe('保存参考 ' + format.toUpperCase());
    expect(save).not.toHaveBeenCalled();
    await button.onclick();
    expect(save.mock.calls[0][1]).toBe('Main-reference.' + format);
    expect(generate).toHaveBeenCalledTimes(1);
    expect(reread).not.toHaveBeenCalled();
  });

  test('does not share parsed meshes across local files, native export options and board revisions', async () => {
    const { api, id, state, generate, save } = workspace();
    const assembly = count => Array.from({ length: count }, (_, i) => tetra(2 * i, 4 * i)).join('');
    generate.mockResolvedValueOnce(assembly(1)).mockResolvedValueOnce(assembly(3)).mockResolvedValueOnce(assembly(4));
    api.open({ format: 'stl' });
    const button = id('btnConfirmExport3d');
    async function checkGeometry(parts) {
      api.setFormat('stl');
      if (!id('export3dUnitLabel').hidden) id('export3dUnits').click();
      if (!id('export3dQuick').checked) id('export3dQuick').click();
      expect(button.disabled).toBe(false);
      await button.onclick();
      expect(button.textContent).toBe('保存参考 STL');
      await button.onclick();
      const data = new DataView(await save.mock.calls.at(-1)[0].arrayBuffer());
      expect(data.getUint32(80, true)).toBe(parts * 4);
    }
    await checkGeometry(1);
    const input = id('export3dFile');
    Object.defineProperty(input, 'files', { value: [new File([assembly(2)], 'Main.obj')] });
    input.onchange();
    await vi.waitFor(() => expect(api.getFormat()).toBe('obj'));
    await checkGeometry(2);
    expect(generate).toHaveBeenCalledTimes(1);
    id('btnExport3dHost').click();
    id('export3dVias').click();
    await checkGeometry(3);
    expect(generate).toHaveBeenLastCalledWith('Main', 'obj', ['Component Model', 'Via'], 'Outfit', false);
    state.canvasRevision++;
    api.refreshFromScene();
    expect(id('export3dQuick').checked).toBe(false);
    await checkGeometry(4);
    expect(generate).toHaveBeenCalledTimes(3);
  });

  test('STL rounding and removed faces cannot leak into a subsequent 3MF conversion', async () => {
    const { api, id, generate, save } = workspace();
    generate.mockResolvedValue(tetra(1e8));
    api.open({ format: 'stl' });
    const button = id('btnConfirmExport3d');
    await button.onclick();
    expect(button.textContent).toBe('保存参考 STL');
    await button.onclick();
    const data = new DataView(await save.mock.calls[0][0].arrayBuffer());
    expect(data.getUint32(80, true)).toBe(2);
    api.setFormat('3mf');
    await button.onclick();
    expect(button.textContent).toBe('保存 3MF');
    await button.onclick();
    const model = await unpack3mf(save.mock.calls[1][0]);
    expect(model.text).toContain('x="100000001"');
    expect(model.text.match(/<triangle\b/g)).toHaveLength(4);
    expect(generate).toHaveBeenCalledTimes(1);
  });

  test('format and quick mode changes during inventory loading retain large-board protection', async () => {
    const { api, id, eda, components, generate } = workspace();
    const pending = Promise.withResolvers();
    eda.pcb_PrimitiveComponent.getAll.mockReturnValueOnce(pending.promise);
    api.open();
    api.setFormat('3mf');
    id('export3dQuick').click();
    pending.resolve(Array(1000).fill(components[0]));
    await vi.waitFor(() => expect(id('export3dLargeLabel').hidden).toBe(false));
    expect(api.getFormat()).toBe('step');
    expect(id('btnConfirmExport3d').disabled).toBe(true);
    expect(generate).not.toHaveBeenCalled();
  });

  test('pre-cancelled exports do not call the native generator or save', async () => {
    const { api, generate, save } = workspace();
    const signal = AbortSignal.abort();
    const result = await api.exportFile('stl', { signal, download: true, millimeters: true });
    expect(result.ok).toBe(false);
    expect(generate).not.toHaveBeenCalled();
    expect(save).not.toHaveBeenCalled();
  });

  test.each(['stl', '3mf'])('prepares a compact %s reference and retries saving without repeating export', async format => {
    const { api, id, generate, save, write, zip } = workspace();
    generate.mockResolvedValue(nativeMesh(zip));
    api.open({ format });
    const button = id('btnConfirmExport3d');
    await vi.waitFor(() => expect(id('export3dBoundBadge').textContent).toContain('3/5'));
    expect(button.textContent).toBe('按毫米转换');
    expect(id('export3dUnitLabel').hidden).toBe(true);
    expect(button.disabled).toBe(false);
    await button.onclick();
    expect(button.textContent).toBe('保存参考 ' + format.toUpperCase());
    expect(id('export3dInspection').hidden).toBe(false);
    expectCompactReport(id);
    expect(save).not.toHaveBeenCalled();
    save.mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    await button.onclick();
    expect(button.textContent).toBe('保存参考 ' + format.toUpperCase());
    expect(id('export3dHostFeedback').textContent).toContain('取消');
    expect(button.disabled).toBe(false);
    await button.onclick();
    expect(save).toHaveBeenCalledTimes(2);
    expect(save.mock.calls[1][1]).toBe('Main-reference.' + format);
    expect(await save.mock.calls[1][0].arrayBuffer()).toEqual(await save.mock.calls[0][0].arrayBuffer());
    expect(generate).toHaveBeenCalledTimes(1);
    expect(write).not.toHaveBeenCalled();
  });

  test('opens a local OBJ ZIP once and can save both reference formats without an active PCB', async () => {
    const { api, id, state, generate, save, write, zip } = workspace();
    state.sample = true;
    api.open();
    const input = id('export3dFile');
    Object.defineProperty(input, 'files', { value: [nativeMesh(zip)] });
    input.onchange();
    const select = id('export3dFormatSelect');
    const button = id('btnConfirmExport3d');
    await vi.waitFor(() => expect(select.value).toBe('obj'));
    expect(select.disabled).toBe(false);
    expect(id('export3dInventory').hidden).toBe(true);
    expect(id('export3dViaLabel').hidden).toBe(true);
    for (const format of ['stl', '3mf']) {
      select.value = format;
      select.onchange();
      expect(id('export3dUnitLabel').hidden).toBe(false);
      if (format === 'stl') {
        expect(id('export3dUnits').checked).toBe(false);
        expect(button.disabled).toBe(true);
      }
      if (!id('export3dUnits').checked) id('export3dUnits').click();
      expect(button.disabled).toBe(false);
      expect(button.textContent).toBe('检查并转换');
      await button.onclick();
      expect(button.textContent).toBe('保存参考 ' + format.toUpperCase());
      expectCompactReport(id);
      await button.onclick();
      expect(save.mock.calls.at(-1)[1]).toBe('Main-reference.' + format);
    }
    expect(save).toHaveBeenCalledTimes(2);
    expect(generate).not.toHaveBeenCalled();
    expect(write).not.toHaveBeenCalled();
  });

  test('keeps short jobs quiet and stops reporting progress after cancelling a slow host', async () => {
    const { api, id, generate } = workspace();
    api.open({ format: 'stl' });
    await vi.waitFor(() => expect(id('export3dBoundBadge').textContent).toContain('3/5'));
    const status = id('export3dHostFeedback');
    let finish;
    generate.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    vi.useFakeTimers();
    try {
      const task = id('btnConfirmExport3d').onclick();
      await vi.advanceTimersByTimeAsync(200);
      expect(generate).toHaveBeenCalledOnce();
      expect(status.hidden).toBe(true);
      await vi.advanceTimersByTimeAsync(1100);
      expect(status.hidden).toBe(false);
      expect(status.textContent).toContain('等待嘉立创生成 OBJ');
      id('btnCancelExport3d').click();
      finish(new Blob([tetra()]));
      await task;
      await vi.advanceTimersByTimeAsync(1500);
      expect(status.textContent).toContain('已停止等待');
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  test('drops late native output after cancellation and refreshes OBJ when plated walls change', async () => {
    const { api, id, generate, save } = workspace();
    const pending = Promise.withResolvers();
    generate.mockReturnValueOnce(pending.promise);
    api.open({ format: '3mf' });
    await vi.waitFor(() => expect(id('export3dBoundBadge').textContent).toContain('3/5'));
    const button = id('btnConfirmExport3d');
    const first = button.onclick();
    await vi.waitFor(() => expect(generate).toHaveBeenCalledTimes(1));
    id('btnCancelExport3d').click();
    pending.resolve(tetra());
    await first;
    expect(id('export3dInspection').hidden).toBe(true);
    await button.onclick();
    expect(button.textContent).toBe('保存 3MF');
    expect(generate).toHaveBeenCalledTimes(2);
    id('export3dVias').click();
    await button.onclick();
    expect(generate).toHaveBeenCalledTimes(3);
    expect(generate).toHaveBeenLastCalledWith('Main', 'obj', ['Component Model', 'Via'], 'Outfit', false);
    expect(save).not.toHaveBeenCalled();
  });

  test('reuses only the same board OBJ across conversions and allows an explicit refresh', async () => {
    const { api, id, generate, context, save } = workspace();
    api.open({ format: 'stl' });
    await vi.waitFor(() => expect(id('export3dBoundBadge').textContent).toContain('3/5'));
    const button = id('btnConfirmExport3d');
    await button.onclick();
    expect(button.textContent).toBe('保存 STL');
    api.setFormat('3mf');
    expect(button.textContent).toBe('转换上次的 OBJ');
    await button.onclick();
    expect(button.textContent).toBe('保存 3MF');
    expect(generate).toHaveBeenCalledTimes(1);
    const refresh = id('btnRecheckExport3d');
    expect(refresh.hidden).toBe(false);
    expect(refresh.textContent).toBe('重新读取');
    await refresh.onclick();
    expect(generate).toHaveBeenCalledTimes(2);
    api.setFormat('stl');
    context.documentUuid = 'other';
    await button.onclick();
    expect(id('export3dHostFeedback').textContent).toContain('切换');
    expect(id('export3dInspection').hidden).toBe(true);
    expect(save).not.toHaveBeenCalled();
    expect(generate).toHaveBeenCalledTimes(2);
  });

  test('opens read-only and requests the exact native assembly only after a click', async () => {
    const { api, write, generate, save, id, doc } = workspace();
    api.bind();
    id('btnExport3d').click();
    await vi.waitFor(() => expect(id('export3dBoundBadge').textContent).toContain('3/5'));
    expandInventory(id);
    doc.querySelector('[data-e3d-filter="missing"]').click();
    expect(id('export3dTableBody').textContent).toContain('M1');
    expect(id('export3dTableBody').textContent).toContain('M2');
    expect(id('export3dTableBody').textContent).not.toContain('FPC1');
    expect(generate).not.toHaveBeenCalled();
    id('btnConfirmExport3d').click();
    await vi.waitFor(() => expect(id('btnConfirmExport3d').textContent).toBe('保存 STEP'));
    expect(generate).toHaveBeenCalledWith('Main', 'step', ['Component Model'], 'Outfit', false);
    expect(save).not.toHaveBeenCalled();
    expectCompactReport(id);
    expect(id('export3dReport').textContent).toContain('展开后 2 个实体');
    id('btnConfirmExport3d').click();
    await vi.waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(await save.mock.calls[0][0].text()).toBe(step);
    expect(save.mock.calls[0][1]).toBe('Main.step');
    expect(generate).toHaveBeenCalledTimes(1);
    expect(write).not.toHaveBeenCalled();
  });

  test('local recheck cannot save or compare to a different board', async () => {
    const { api, id, state, save, generate, write } = workspace();
    state.sample = true;
    api.open();
    expect(id('btnConfirmExport3d').disabled).toBe(true);
    Object.defineProperty(id('export3dFile'), 'files', { value: [new File([step], 'external.stp')] });
    id('export3dFile').onchange();
    await vi.waitFor(() => expect(id('btnConfirmExport3d').textContent).toBe('重新检查'));
    expect(id('export3dInventory').hidden).toBe(true);
    expect(id('export3dBoardTag').textContent).toBe('external.stp');
    expect(id('export3dBoardTag').title).toContain('未与当前 PCB 比对');
    expect(id('export3dJlcDesc').hidden).toBe(true);
    id('btnConfirmExport3d').click();
    await vi.waitFor(() => expect(id('btnConfirmExport3d').textContent).toBe('重新检查'));
    expect(id('export3dInspection').hidden).toBe(false);
    expect(save).not.toHaveBeenCalled();
    expect(write).not.toHaveBeenCalled();
    expect(generate).not.toHaveBeenCalled();
  });

  test('native OBJ and STEP aliases preserve bytes and opt into plated walls explicitly', async () => {
    const { api, generate } = workspace();
    const stepResult = await api.exportFile('stp', { vias: true });
    expect(stepResult.filename).toBe('Main.stp');
    expect(stepResult.quality.unconfirmedModels).toEqual(['USB1']);
    expect(stepResult.quality.unconfirmedDrills).toEqual(['M1']);
    expect(generate).toHaveBeenCalledWith('Main', 'step', ['Component Model', 'Via'], 'Outfit', false);
    const obj = await api.exportFile('obj');
    expect(generate).toHaveBeenCalledWith('Main', 'obj', ['Component Model'], 'Outfit', false);
    expect(await obj.file.text()).toBe('o FPC1\n' + tetra());
    expect(obj.quality.missingModels).toEqual(['M1', 'M2']);
    expect(obj.quality.unconfirmedModels).toEqual(['FPC2', 'USB1']);
    expect(obj.quality.unconfirmedDrills).toEqual(['M1']);
  });

  test.each([null, '', 'v 0 0 0', 'bad', new Blob([])])('empty or invalid host output is not saved, case %#', async value => {
    const { api, generate, save } = workspace();
    generate.mockResolvedValueOnce(value);
    expect((await api.exportFile('step', { download: true })).ok).toBe(false);
    expect(save).not.toHaveBeenCalled();
  });

  test('canvas change during native export invalidates the file', async () => {
    const { api, generate, save, context } = workspace();
    generate.mockImplementation(async () => { context.documentUuid = 'other'; return step; });
    const result = await api.exportFile('step', { download: true });
    expect(result.message).toContain('切换');
    expect(save).not.toHaveBeenCalled();
  });

  test('large board cannot trigger OBJ, plated walls or an unacknowledged STEP request', async () => {
    const { api, components, generate } = workspace();
    components.push(...Array(995).fill(components[0]));
    for (const [f, options] of [['step', {}], ['step', { vias: true, acknowledgeLarge: true }], ['obj', { acknowledgeLarge: true }]]) {
      expect((await api.exportFile(f, options)).ok).toBe(false);
    }
    expect(generate).not.toHaveBeenCalled();
    expect((await api.exportFile('step', { acknowledgeLarge: true })).ok).toBe(true);
    expect(generate).toHaveBeenCalledTimes(1);
  });
});

describe('file geometry and container checks', () => {
  test.each(['stl', '3mf'])('only explicit quick %s references may omit the topology audit', async format => {
    const { api, zip, save } = workspace();
    const options = { format, millimeters: true, allowReference: true, quick: true };
    const result = await api.exportFile(format, options);
    expect(result.quality).toMatchObject({
      topologyChecked: false, printableTopology: false, referenceOnly: true,
      open: null, shared: null, conflicts: null, pinched: null, badVolume: null, shellCount: null,
      outputTriangleCount: 4,
    });
    expect(result.filename).toBe('Main-reference.' + format);
    expect(save).not.toHaveBeenCalled();
    const file = nativeMesh(zip);
    const mixed = await api.inspectFile(file, options);
    expect(mixed.quality).toMatchObject({
      topologyChecked: false, referenceOnly: true, triangleCount: 4, outputTriangleCount: 3, removedDegenerate: 1,
    });
    await expect(api.inspectFile(file, { ...options, allowReference: false })).rejects.toThrow('阻止转换');
    const checked = await api.inspectFile(tetra(), { ...options, quick: 'true' });
    expect(checked.quality).toMatchObject({ topologyChecked: true, referenceOnly: false, printableTopology: true });
    await expect(api.inspectFile(tetra(), { ...options, millimeters: false })).rejects.toThrow('毫米');
    await expect(api.inspectFile(tetra() + 'f 1 2 9\n', options)).rejects.toThrow('不存在');
    await expect(api.inspectFile('v 0 0 0\nf 1 1 1\n', options)).rejects.toThrow('退化');
    const corrupted = new Uint8Array(await file.arrayBuffer());
    corrupted[30 + 'Main.mtl'.length + 2] ^= 1;
    await expect(api.inspectFile(corrupted, options)).rejects.toThrow('校验值');
  });

  test('large 3MF has a Deflate model with valid CRCs and the same faces as the store fallback', async () => {
    const { api } = workspace();
    const obj = Array.from({ length: 2000 }, (_, i) => tetra(2 * i, 4 * i)).join('');
    const options = { format: '3mf', millimeters: true, allowReference: true, quick: true };
    vi.stubGlobal('CompressionStream', CompressionStream);
    const packed = await api.inspectFile(obj, options);
    const model = await unpack3mf(packed.file);
    expect(model.method).toBe(8);
    expect(model.text).toContain('type="surface"');
    expect(model.text.match(/<triangle\b/g)).toHaveLength(8000);
    expect(model.text.match(/<vertex\b/g)).toHaveLength(8000);
    class UnsupportedRawDeflate {
      constructor() { throw new TypeError('deflate-raw unsupported'); }
    }
    for (const unsupported of [undefined, UnsupportedRawDeflate]) {
      vi.stubGlobal('CompressionStream', unsupported);
      const stored = await api.inspectFile(obj, options);
      expect(packed.file.size).toBeLessThan(stored.file.size);
      const fallback = await unpack3mf(stored.file);
      expect(fallback.method).toBe(0);
      expect(fallback.text).toBe(model.text);
    }
  });

  test.each(['stl', '3mf'])('retains usable native triangles in opt-in %s references', async format => {
    const { api, zip, generate, save } = workspace();
    const file = nativeMesh(zip);
    const options = { format, millimeters: true, allowReference: true };
    generate.mockResolvedValue(file);
    expect((await api.exportFile(format, { millimeters: true, download: true })).ok).toBe(false);
    expect(save).not.toHaveBeenCalled();
    const result = await api.inspectFile(file, options);
    expect(result.filename).toBe('Main-reference.' + format);
    expect(result.quality).toMatchObject({
      printableTopology: false, referenceOnly: true, triangleCount: 4, removedDegenerate: 1, outputTriangleCount: 3,
    });
    expect(result.quality.warnings.join()).toContain('参考');
    if (format === 'stl') {
      const view = new DataView(await result.file.arrayBuffer());
      expect(view.getUint32(80, true)).toBe(3);
      expect(view.byteLength).toBe(84 + 3 * 50);
      for (let i = 84; i < view.byteLength; i += 50) {
        const floats = Array.from({ length: 12 }, (_, j) => view.getFloat32(i + j * 4, true));
        expect(floats.every(Number.isFinite)).toBe(true);
        expect(Math.hypot(...floats.slice(0, 3))).toBeCloseTo(1);
      }
    } else {
      const { text: xml } = await unpack3mf(result.file);
      const model = new DOMParser().parseFromString(xml, 'application/xml');
      expect(model.documentElement.getAttribute('unit')).toBe('millimeter');
      const object = model.querySelector('resources object');
      expect(object.getAttribute('type')).toBe('surface');
      expect(model.querySelector('build item').getAttribute('objectid')).toBe(object.getAttribute('id'));
      expect(model.querySelectorAll('triangle')).toHaveLength(3);
      for (const tri of model.querySelectorAll('triangle')) {
        const count = tri.closest('mesh').querySelectorAll('vertex').length;
        const indices = ['v1', 'v2', 'v3'].map(key => Number(tri.getAttribute(key)));
        expect(new Set(indices).size).toBe(3);
        expect(indices.every(i => Number.isInteger(i) && i >= 0 && i < count)).toBe(true);
      }
    }
    const clean = await api.inspectFile(new File([tetra()], 'clean.obj'), options);
    expect(clean.filename).toBe('clean.' + format);
    expect(clean.quality).toMatchObject({ printableTopology: true, referenceOnly: false });
  });

  test.each(['stl', '3mf'])('reference mode never bypasses %s input validation', async format => {
    const { api, zip } = workspace();
    const options = { format, millimeters: true, allowReference: true };
    await expect(api.inspectFile(tetra(), { ...options, millimeters: false })).rejects.toThrow('毫米');
    await expect(api.inspectFile(nativeMesh(zip), { ...options, allowReference: 'true' })).rejects.toThrow('阻止转换');
    await expect(api.inspectFile(tetra() + 'f 1 2 9\n', options)).rejects.toThrow('不存在');
    await expect(api.inspectFile(tetra() + 'v NaN 2 3\n', options)).rejects.toThrow('无效');
    const degenerate = 'v 0 0 0\nf 1 1 1\n';
    await expect(api.inspectFile(degenerate, options)).rejects.toThrow('退化');
    const mixed = zip([{ name: 'board.obj', data: tetra() }, { name: 'part.obj', data: degenerate }]);
    await expect(api.inspectFile(mixed, options)).rejects.toThrow('退化');
  });

  test('rejects disconnected solids in a single STEP shell and missing references', async () => {
    const { api } = workspace();
    const merged = step.replace('#17=CLOSED_SHELL', part(30) + '\n#17=CLOSED_SHELL')
      .replace('#13,#16', '#13,#16,#37,#40,#43,#46');
    await expect(api.inspectFile(new Blob([merged]))).rejects.toThrow('不连通');
    await expect(api.inspectFile(step.replace('#13,#16', '#13,#3000'))).rejects.toThrow('悬空');
    await expect(api.inspectFile(step.replace('#13,#16', '#13'))).rejects.toThrow('开放边');
    await expect(api.inspectFile(step.replace('END-ISO-10303-21;', ''))).rejects.toThrow('不完整');
  });

  test('counts definitions, occurrences and solids separately and rejects cyclic assemblies', async () => {
    const { api } = workspace();
    const parsed = await api.inspectFile(step);
    expect(parsed.quality).toMatchObject({
      solidCount: 1, shellCount: 1, faceCount: 4, unchecked: 0, occurrenceCount: 2, placedSolidCount: 2,
    });
    await expect(api.inspectFile(step.replace('#100,#101', '#101,#100'))).rejects.toThrow('循环');
  });

  test('preserves an OBJ package and rejects corrupted, ambiguous and unsafe archives', async () => {
    const { api, zip } = workspace();
    const files = [{ name: 'board.obj', data: 'mtllib board.mtl\n' + tetra() }, { name: 'board.mtl', data: 'newmtl pcb\n' }];
    const bytes = zip(files);
    const result = await api.inspectFile(new File([bytes], 'assembly.zip'));
    expect(result.zip).toBe(true);
    expect(new Uint8Array(await result.file.arrayBuffer())).toEqual(bytes);
    expect(result.quality.warnings.join()).not.toContain('材质');
    const corrupted = bytes.slice();
    corrupted[30 + files[0].name.length + 9] ^= 1;
    await expect(api.inspectFile(corrupted)).rejects.toThrow('校验值');
    await expect(api.inspectFile(zip([...files, { name: 'x.step', data: step }]))).rejects.toThrow('多个');
    await expect(api.inspectFile(zip([{ name: '../x.obj', data: tetra() }]))).rejects.toThrow('路径');
  });

  test('checks indices, units and actual STL payload at float32 precision', async () => {
    const { api } = workspace();
    const options = { format: 'stl', millimeters: true };
    await expect(api.inspectFile(tetra(), { format: 'stl' })).rejects.toThrow('毫米');
    await expect(api.inspectFile(tetra().replace('1 3 2', '1 9 2'), options)).rejects.toThrow('不存在');
    await expect(api.inspectFile(tetra(1e8), options)).rejects.toThrow('阻止转换');
    const result = await api.inspectFile(tetra().replace('f 1 3 2', 'f -4 -2 -3'), options);
    const view = new DataView(await result.file.arrayBuffer());
    expect(view.getUint32(80, true)).toBe(4);
    expect(view.byteLength).toBe(284);
    expect(result.quality).toMatchObject({ printableTopology: true, shellCount: 1, triangleCount: 4 });
  });

  test('keeps independent closed shells separate in the written 3MF package', async () => {
    const { api } = workspace();
    const result = await api.inspectFile(tetra() + tetra(4, 4), { format: '3mf', millimeters: true });
    expect(result.quality.shellCount).toBe(2);
    const { text: xml } = await unpack3mf(result.file);
    expect(xml).toContain('unit="millimeter"');
    expect(xml.match(/<object id=/g)).toHaveLength(2);
    expect(xml.match(/<item objectid=/g)).toHaveLength(2);
    expect(xml.match(/<vertex x=/g)).toHaveLength(8);
    expect(xml.match(/<triangle v1=/g)).toHaveLength(8);
  });

  test.each([
    [tetra().replace('f 1 3 2', ''), 'open'],
    [tetra() + 'f 1 3 2\n', 'shared'],
    [tetra().replace('1 3 2', '3 1 2'), 'conflicts'],
    [tetra() + 'f 1 1 1\n', 'degenerate'],
    [tetra() + tetra(1, 4), 'pinched'],
    [tetra().replaceAll(/f (\d) (\d) (\d)/g, 'f $2 $1 $3'), 'badVolume'],
  ])('warns about %s (%s) and blocks both printable formats', async (geometry, issue) => {
    const { api } = workspace();
    const obj = await api.inspectFile(geometry);
    expect(obj.quality[issue]).toBeGreaterThan(0);
    expect(obj.quality.printableTopology).toBe(false);
    for (const format of ['stl', '3mf']) {
      await expect(api.inspectFile(geometry, { format, millimeters: true })).rejects.toThrow('阻止转换');
    }
  });
});

describe('read-only signoff path', () => {
  test('large-board preflight clears an old verdict without exporting or requesting another mesh', async () => {
    const { collect, signoff, state, generate, components } = workspace();
    components.push(...Array(1492).fill(components[0]));
    const deps = {
      state, ui: { collision3dResult: { passed: true } }, bridgeRequest: vi.fn(), hasEda: () => true,
      collectHost3DMeshForCollision: collect, EDS: { VerdictBadge: (_, spec) => spec.label }, escapeHtml: String,
    };
    await signoff.runCollision3DCheck(deps);
    expect(generate).not.toHaveBeenCalled();
    expect(deps.bridgeRequest).not.toHaveBeenCalled();
    expect(deps.ui.collision3dResult).toBeNull();
    expect(deps.ui.collision3dError).toMatchObject({ message: expect.stringContaining('--obj') });
    expect(signoff.renderCollision3DSection(deps)).toContain('核验未完成');
  });

  test('signoff uses native parts, respects explicit empty bindings and never passes an empty result', async () => {
    const { collect, signoff, state, generate } = workspace();
    const mesh = await collect();
    expect(generate).toHaveBeenCalledWith('audit3d', 'obj', ['Component Model'], 'Parts', false);
    expect(mesh.eda_components.map(c => c.model_3d_uuid)).toEqual(['real-fpc', 'legacy', 'real-usb', '', '']);
    const deps = {
      state, ui: {}, hasEda: () => true, collectHost3DMeshForCollision: async () => mesh, showBanner: vi.fn(),
      bridgeRequest: vi.fn(async () => ({ ok: true, face_count: 0, solids_count: 0 })),
    };
    await signoff.runCollision3DCheck(deps);
    expect(deps.ui.collision3dResult).toBeNull();
    expect(deps.ui.collision3dError).toMatchObject({ message: expect.stringContaining('实体') });
    expect(deps.showBanner).not.toHaveBeenCalled();
  });
});

test('the CLI guard executes before the native call and refuses an ambiguous PCB', async () => {
  const source = read('../../../src/eprjphys/adapters/lceda_cli_client.py');
  const body = source.match(/_EXPORT_3D_JS = """([\s\S]*?)"""/)[1].replaceAll('\\\\n', '\\n');
  const execute = new Function('eda', '__CLI__', 'return (async () => {' + body + '})();');
  const generate = vi.fn(async () => tetra());
  const eda = {
    dmt_Pcb: { getAllPcbsInfo: async () => [{ name: 'duplicate', uuid: '1' }, { name: 'duplicate', uuid: '2' }] },
    pcb_PrimitiveComponent: { getAll: async () => Array(1000).fill({}) },
    pcb_ManufactureData: { get3DFile: generate },
  };
  expect(await execute(eda, { args: { pcbTitle: 'duplicate' } })).toMatchObject({ error: 'PCB_NOT_FOUND' });
  expect(await execute(eda, {})).toMatchObject({ error: 'LARGE_ASSEMBLY' });
  expect(generate).not.toHaveBeenCalled();
  eda.pcb_PrimitiveComponent.getAll = async () => [{ getState_Model3D: () => ({ uuid: 'model' }) }];
  const result = await execute(eda, {});
  expect(result.objText).toEqual(tetra());
  expect(result.components[0].model3dUuid).toBe('model');
  expect(generate).toHaveBeenCalledWith('audit3d', 'obj', ['Component Model'], 'Parts', false);
});
