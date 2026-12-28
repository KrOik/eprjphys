import { Blob, File } from 'node:buffer';
import { readFileSync } from 'node:fs';
import { DecompressionStream } from 'node:stream/web';
import { TextDecoder, TextEncoder } from 'node:util';
import { describe, expect, test, vi } from 'vitest';

const read = name => readFileSync(new URL('../iframe/src/' + name, import.meta.url), 'utf8');
const modules = [...read('index.tpl.html').matchAll(/^@@include js\/(about_(?:modal|geometry_utils|export_3d\w*)\.js)$/gm)]
  .map(m => read('js/' + m[1])).join('\n');
const init = new Function('window', 'document', 'eda', 'state', 'Blob', 'TextEncoder', 'TextDecoder',
  'DecompressionStream', 'readEdaProjectContext', 'hasEda', 'MIL_PER_MM', 'module', 'process',
  [modules, read('js/physics_eda.js'), read('js/ws_signoff_3d.js'),
    'return {api:AboutExport3D, catalog:AboutExport3DCatalog, zip:AboutGeometryUtils.buildStoreZip,',
    'collect:collectHost3DMeshForCollision, signoff:WsSignoff3d};'].join('\n'));

function tetra(offset = 0, start = 0) {
  const vertices = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]];
  return vertices.map(([x, y, z]) => 'v ' + [x + offset, y, z].join(' ') + '\n').join('') +
    [[1, 3, 2], [1, 2, 4], [2, 3, 4], [3, 1, 4]]
      .map(face => 'f ' + face.map(i => i + start).join(' ') + '\n').join('');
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

describe('native board workflow', () => {
  test('opens read-only and requests the exact native assembly only after a click', async () => {
    const { api, write, generate, save, id, doc } = workspace();
    api.bind();
    id('btnExport3d').click();
    await vi.waitFor(() => expect(id('export3dBoundBadge').textContent).toContain('3/5'));
    doc.querySelector('[data-e3d-filter="missing"]').click();
    expect(id('export3dTableBody').textContent).toContain('M1');
    expect(id('export3dTableBody').textContent).toContain('M2');
    expect(id('export3dTableBody').textContent).not.toContain('FPC1');
    expect(generate).not.toHaveBeenCalled();
    id('btnConfirmExport3d').click();
    await vi.waitFor(() => expect(id('btnConfirmExport3d').textContent).toBe('保存 STEP'));
    expect(generate).toHaveBeenCalledWith('Main', 'step', ['Component Model'], 'Outfit', false);
    expect(save).not.toHaveBeenCalled();
    expect(id('export3dQualityNotes').textContent).toContain('USB1');
    expect(id('export3dQualityNotes').textContent).toContain('0/1');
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
    expect(id('export3dJlcDesc').textContent).toContain('未与当前 PCB 比对');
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
    const xml = await result.file.text();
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
    expect(deps.ui.collision3dError).toContain('--obj');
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
    expect(deps.ui.collision3dError).toContain('实体');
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
