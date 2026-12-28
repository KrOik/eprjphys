// @vitest-environment node
import { readFileSync } from 'node:fs';
import { transformSync } from 'esbuild';
import { expect, test, vi } from 'vitest';

const read = name => readFileSync(new URL('../iframe/src/' + name, import.meta.url), 'utf8');
const scripts = [...read('index.tpl.html').matchAll(/^@@include js\/(about_(?:geometry_utils|export_3d_\w+)\.js)$/gm)]
  .map(m => read('js/' + m[1])).join('\n');
const { code } = transformSync(scripts, { minifyWhitespace: true, charset: 'utf8', legalComments: 'none' });
const tetra = 'v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 3 2\nf 1 2 4\nf 2 3 4\nf 3 1 4\n';

// Run the actual blob source in a separate scope with a clone boundary on
// each message. Track fallback explicitly so startup regressions cannot pass.
function panel({ blocked = false, onStart = null } = {}) {
  const urls = { createObjectURL: blob => blob, revokeObjectURL: vi.fn() };
  const terminate = vi.fn();
  const transfers = [];
  class Worker {
    constructor(blob) {
      if (blocked) throw new Error('worker-src');
      this.terminate = terminate;
      this.port = {
        postMessage: (data, transfer) => this.onmessage({ data: structuredClone(data, { transfer }) }),
      };
      blob.text().then(source => new Function('self', source)(this.port));
    }
    postMessage(data, transfer = []) {
      if (onStart) return onStart();
      transfers.push(transfer.length);
      this.port.onmessage({ data: structuredClone(data, { transfer }) });
    }
  }
  const module = new Function('Worker', 'URL', code +
    '\nreturn {io:AboutExport3DIO, worker:AboutExport3DWorker, mesh:AboutExport3DMesh}')(Worker, urls);
  const fallback = vi.spyOn(module.mesh, 'inspect');
  const inspect = async (obj, format, drills = [], options = {}) => {
    const { entries } = await module.io.identify(new Blob([obj]));
    return module.worker.inspect(entries, format, drills, () => {}, options);
  };
  return { inspect, fallback, terminate, revoke: urls.revokeObjectURL, identify: module.io.identify,
    transfers, createCache: module.worker.createCache };
}

test.each([false, true])('reuse transfers only source geometry and rechecks the target format (blocked: %s)', async blocked => {
  const { inspect, transfers, createCache } = panel({ blocked });
  const cache = createCache();
  const stages = [];
  const options = { cache, cacheKey: new Blob([tetra]), progress: s => stages.push(s) };
  const first = await inspect(tetra, 'stl', [], { ...options, quick: true, allowReference: true });
  expect(stages).toContain('parse');
  expect(stages).toContain('stl');
  expect(first).not.toHaveProperty('parsed');
  stages.length = 0;
  const model = await inspect(tetra, '3mf', [], options);
  expect(model.quality.printableTopology).toBe(true);
  expect(stages).toContain('reuse');
  expect(stages).toContain('audit');
  expect(stages).toContain('3mf');
  expect(stages).not.toContain('parse');
  const stl = await inspect(tetra, 'stl', [], options);
  expect(stl.converted.byteLength).toBe(284);
  if (!blocked) expect(transfers).toEqual([0, 2, 2]);
  cache.clear();
  stages.length = 0;
  await inspect(tetra, 'stl', [], options);
  expect(stages).toContain('parse');
  const open = tetra.slice(0, -8);
  const changed = { ...options, cacheKey: new Blob([open]) };
  stages.length = 0;
  await inspect(open, '3mf', [], { ...changed, quick: true, allowReference: true });
  expect(stages).toContain('parse');
  await expect(inspect(open, 'stl', [], changed)).rejects.toThrow('阻止转换');
  expect(stages).toContain('reuse');
});

test('clearing while parsing prevents a stale worker result repopulating the cache', async () => {
  const { inspect, transfers, createCache } = panel();
  const cache = createCache();
  const options = { cache, cacheKey: new Blob([tetra]) };
  await inspect(tetra, 'stl', [], { ...options, progress: cache.clear });
  await inspect(tetra, 'stl', [], options);
  expect(transfers).toEqual([0, 0]);
});

test('aborting after transfer never reuses detached buffers or loses the original source', async () => {
  const { inspect, transfers, createCache } = panel();
  const options = { cache: createCache(), cacheKey: new Blob([tetra]) };
  await inspect(tetra, 'stl', [], options);
  const ctrl = new AbortController();
  await expect(inspect(tetra, '3mf', [], { ...options, signal: ctrl.signal,
    progress(stage) { if (stage === 'reuse') ctrl.abort(); },
  })).rejects.toThrow('停止');
  const result = await inspect(tetra, 'stl', [], options);
  expect(result.converted.byteLength).toBe(284);
  expect(transfers).toEqual([0, 2, 0]);
});

test('serialized native payload retains bytes across base64 chunks and rejects early padding', async () => {
  const { identify } = panel();
  const text = '# ' + 'a'.repeat(210000) + '\n' + tetra;
  const b64 = Buffer.from(text).toString('base64');
  const payload = { fileBase64: 'data:application/octet-stream;base64,' + b64.slice(0, 10) + '\r\n' + b64.slice(10) };
  const { blob } = await identify(payload, 'obj');
  expect(await blob.text()).toBe(text);
  const broken = b64.slice(0, 262143) + '=' + b64.slice(262144);
  await expect(identify(broken, 'obj')).rejects.toThrow('无法读取');
  const stop = vi.fn().mockImplementationOnce(() => {}).mockImplementationOnce(() => {})
    .mockImplementation(() => { throw new Error('停止'); });
  await expect(identify(payload, 'obj', stop)).rejects.toThrow('停止');
});

test('packed worker transfers STL and 3MF and returns drill matches by original object identity', async () => {
  const { inspect, fallback, terminate, revoke } = panel();
  const stl = await inspect(tetra, 'stl');
  expect(stl.converted.byteLength).toBe(284);
  const model = await inspect(tetra.slice(0, -8), '3mf', [], { allowReference: true });
  expect(model.quality.referenceOnly).toBe(true);
  expect(await new Blob([model.converted]).text()).toContain('<triangle ');
  const hole = { x: 0, y: 0, d: 2 };
  let ring = '';
  for (let z = 0; z <= 1; z++) {
    for (let i = 0; i < 8; i++) {
      const a = (2 * i + 1) * Math.PI / 8;
      ring += 'v ' + Math.cos(a) + ' ' + Math.sin(a) + ' ' + z + '\n';
    }
  }
  for (let i = 1; i <= 8; i++) ring += 'f ' + i + ' ' + (i % 8 + 1) + ' ' + (i + 8) + '\n';
  const checked = await inspect(ring, 'obj', [hole]);
  expect(checked.quality.matchedDrills.has(hole)).toBe(true);
  expect(fallback).not.toHaveBeenCalled();
  expect(terminate).toHaveBeenCalledTimes(3);
  expect(revoke).toHaveBeenCalledTimes(3);
});

test('validation errors and cancellation release the worker without retrying on the panel', async () => {
  const bad = panel();
  await expect(bad.inspect(tetra.slice(0, -8), 'stl')).rejects.toThrow('阻止转换');
  const ctrl = new AbortController();
  const stopped = panel({ onStart: () => ctrl.abort() });
  await expect(stopped.inspect(tetra, 'stl', [], { signal: ctrl.signal })).rejects.toThrow('停止');
  for (const { terminate, revoke, fallback } of [bad, stopped]) {
    expect(terminate).toHaveBeenCalledOnce();
    expect(revoke).toHaveBeenCalledOnce();
    expect(fallback).not.toHaveBeenCalled();
  }
});

test('host policies blocking worker startup use the same parser and release the script URL', async () => {
  const { inspect, fallback, revoke } = panel({ blocked: true });
  const r = await inspect(tetra, 'stl');
  expect(r.converted.byteLength).toBe(284);
  expect(fallback).toHaveBeenCalledOnce();
  expect(revoke).toHaveBeenCalledOnce();
});
