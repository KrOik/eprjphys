import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const EXT_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const JS_DIR = resolve(EXT_DIR, 'iframe/src/js');

function js(name) {
  return readFileSync(resolve(JS_DIR, `${name}.js`), 'utf8');
}

describe('extension connection settings and engine version gating', () => {
  it('blocks incompatible old engines while preserving stop, draining, and reconnect flows', async () => {
    const version = JSON.parse(readFileSync(resolve(EXT_DIR, 'extension.json'), 'utf8')).version;
    const nodes = {};
    const calls = [];
    const node = id => (id === 'edsComputeHud'
      ? null
      : (nodes[id] ||= Object.assign(new EventTarget(), {
        dataset: {},
        style: {},
        classList: { toggle() {}, contains() { return false; } },
        setAttribute() {},
        replaceChildren() {},
      })));

    let ready = 0;
    let failedHealth = null;
    let health = {
      ok: true, service: 'eprjphys', version: '0.3.9', protocol_version: 1,
      instance_id: 'old', jobs: { running: 0, queued: 0 }, lifecycle_state: 'READY',
    };

    const ctx = vm.createContext({
      URL,
      AbortController,
      console,
      setTimeout: () => 0,
      clearTimeout() {},
      setInterval: () => 0,
      clearInterval() {},
      document: { getElementById: node, addEventListener() {} },
      window: { addEventListener() {} },
      localStorage: { getItem() {}, setItem() {} },
      onEngineReady: () => { ready += 1; },
      eda: {
        sys_ClientUrl: {
          request: async (url, _method, _body, { headers }) => {
            const path = new URL(url).pathname;
            calls.push({ path, headers });
            if (path === '/health' && failedHealth) throw failedHealth;
            if (path === '/control/stop') return { status: 409, data: { ok: false, error_code: 'DAEMON_BUSY' } };
            return { data: path === '/status' ? { ...health, service: 'eprjphys-daemon' } : health };
          },
        },
      },
    });

    const engine = vm.runInContext([
      js('bridge_protocol'),
      js('core_state').replaceAll('__EPRJPHYS_VERSION__', version),
      js('bridge_client'),
      js('engine_version'),
      'setConnStatus = ok => { state.connected = ok; }; globalThis.s = state;',
      js('engine_controller'),
      'EngineController',
    ].join('\n'), ctx);

    for (const v of ['0.4.0', 'v0.4.0-dev', '0.4.1', 'v0.4.1-dev', '0.4.2', '0.4.10', '0.5.0+local']) {
      expect(ctx.engineVersionMismatch(v)).toBe(false);
    }
    for (const v of ['0.3.99', 'invalid']) {
      expect(ctx.engineVersionMismatch(v)).toBe(true);
    }

    engine.init();
    await engine.retryNow();
    expect(engine.phase).toBe('INCOMPATIBLE');
    expect(ctx.s.connected).toBe(false);
    expect(ready).toBe(0);
    expect(node('engineStop').hidden).toBe(false);
    await expect(ctx.bridgeRequest('/api/v1/analyze', 'POST', {})).rejects.toThrow(/当前引擎版本较低/);
    await expect(ctx.bridgeRequest('/api/v1/thermal/trial', 'POST', {})).rejects.toThrow(/当前引擎版本较低/);
    expect(calls.map(c => c.path)).toEqual(['/health', '/status', '/api/v1/lifecycle/release']);

    await node('engineRestart').onclick();
    const stop = calls.find(c => c.path === '/control/stop');
    expect(stop.headers['X-EprjPhys-Control']).toBe('stop');
    expect(stop.headers['X-EprjPhys-Instance-Id']).toBe('old');
    expect(node('engineHint').textContent).toMatch(/仍有请求未结束/);
    expect(engine.phase).toBe('INCOMPATIBLE');

    health = { ...health, service: 'eprjphys-daemon', version: '0.4.1', lifecycle_state: 'DRAINING' };
    await engine.retryNow();
    expect(engine.phase).toBe('DRAINING');
    expect(node('engineStop').hidden).toBe(false);
    await ctx.bridgeRequest('/api/v1/jobs/cancel', 'POST', { id: 'test' });
    expect(ready).toBe(0);

    health = { ...health, service: 'eprjphys', version: '0.4.0-dev', lifecycle_state: 'READY' };
    await engine.retryNow();
    expect(engine.phase).toBe('READY');
    expect(ready).toBe(1);
    expect(calls.at(-1).path).toBe('/api/v1/lifecycle/register');
    await ctx.bridgeRequest('/api/v1/analyze', 'POST', {});
    expect(calls.at(-1).headers['X-EprjPhys-Instance-Id']).toBeUndefined();
    await expect(ctx.bridgeRequest('/api/v1/board/thermal', 'POST', {})).rejects.toThrow(/发热仿真需要引擎 v0\.4\.1/);
    expect(calls.at(-1).path).toBe('/api/v1/analyze');

    health = { ...health, service: 'eprjphys-daemon', version: '0.4.1', instance_id: 'new', instance_binding: true };
    await engine.retryNow();
    expect(engine.phase).toBe('READY');
    expect(ready).toBe(2);
    expect(ctx.s.engineBlockReason).toBe('');
    expect(calls.filter(c => c.path === '/api/v1/lifecycle/release')).toHaveLength(2);
    await ctx.bridgeRequest('/api/v1/board/thermal', 'POST', {});
    expect(calls.at(-1).headers['X-EprjPhys-Instance-Id']).toBe('new');

    ctx.s.vcs.ciBusy = true;
    for (const failure of [{ name: 'TimeoutError' }, { httpStatus: 503 }, { name: 'AbortError' }]) {
      failedHealth = Object.assign(new Error('probe interrupted'), failure);
      await engine.retryNow();
      expect(ctx.s.connected).toBe(true);
      expect(ctx.s.engineBlockReason).toBe('');
      expect(ctx.s.engineInstanceId).toBe('new');
    }
    failedHealth = null;
    await engine.retryNow();
    expect(engine.phase).toBe('READY');
  });
});
