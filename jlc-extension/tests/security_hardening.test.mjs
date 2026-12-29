import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { beforeEach, expect, test, vi } from 'vitest';

const EXT_DIR = path.resolve(import.meta.dirname, '..');
const JS_DIR = path.join(EXT_DIR, 'iframe', 'src', 'js');

beforeEach(() => {
  vi.resetModules();
  localStorage.clear();
  document.body.innerHTML = '<input id="bridgeUrl"><span id="cfgTechSummary"></span>';
});

test('host validateEngineEndpointUrl blocks plaintext remote HTTP and permits loopback and remote HTTPS', async () => {
  const { default: host } = await import('panel:host');
  expect(host.validateEngineEndpointUrl('http://127.0.0.1:49620')).toBe('http://127.0.0.1:49620');
  expect(host.validateEngineEndpointUrl('http://localhost:49620')).toBe('http://localhost:49620');
  expect(host.validateEngineEndpointUrl('http://[::1]:49620')).toBe('http://[::1]:49620');
  expect(host.validateEngineEndpointUrl('https://solver.corp.example:49620')).toBe('https://solver.corp.example:49620');
  expect(host.validateEngineEndpointUrl('http://solver.corp.example:49620')).toBeNull();
  expect(host.validateEngineEndpointUrl('http://192.168.1.50:49620')).toBeNull();
  expect(host.validateEngineEndpointUrl('http://10.0.0.5:49620')).toBeNull();
});

test('startup and VCS initialization do not probe EDA user identity namespaces and default owner to human:engineer', () => {
  const bootSrc = fs.readFileSync(path.join(JS_DIR, 'boot.js'), 'utf8');
  const chromeSrc = fs.readFileSync(path.join(JS_DIR, 'shell_chrome.js'), 'utf8');
  const signoffSrc = fs.readFileSync(path.join(JS_DIR, 'ws_signoff.js'), 'utf8');

  // Static check: identity probing APIs and resolveEdaCustomerCode are removed
  for (const src of [bootSrc, chromeSrc, signoffSrc]) {
    expect(src).not.toContain('resolveEdaCustomerCode');
    expect(src).not.toContain('sys_ClientSystem');
    expect(src).not.toContain('dmt_User');
    expect(src).not.toContain('sys_User');
    expect(src).not.toContain('sys_Account');
    expect(src).not.toContain('edaCustomerCode');
  }

  // Runtime check: mock EDA object with spies on all 5 user identity namespaces
  const identitySpy = vi.fn(() => 'SHOULD_NOT_BE_CALLED');
  const edaMock = {
    sys_Environment: {
      getUserInfo: identitySpy,
      getCurrentUser: identitySpy,
      getAccountInfo: identitySpy,
      getUserName: identitySpy,
      getVersion: () => 'v4.2.0',
    },
    sys_ClientSystem: { getUserInfo: identitySpy, getCurrentUser: identitySpy },
    dmt_User: { getUserInfo: identitySpy, getCurrentUser: identitySpy },
    sys_User: { getUserInfo: identitySpy, getCurrentUser: identitySpy },
    sys_Account: { getUserInfo: identitySpy, getCurrentUser: identitySpy },
  };

  // Extract applyDefaultOwnerFromHealth and execute it against a minimal sandbox
  const ctx = vm.createContext({
    eda: edaMock,
    state: { defaultOwner: '', ownerCustomized: false, vcs: { owner: '' } },
  });

  const fnMatch = bootSrc.match(/function applyDefaultOwnerFromHealth\(\)[\s\S]*?\n  \}/);
  expect(fnMatch).not.toBeNull();
  vm.runInContext(`${fnMatch[0]}\napplyDefaultOwnerFromHealth();`, ctx);

  expect(identitySpy).not.toHaveBeenCalled();
  expect(ctx.state.defaultOwner).toBe('human:engineer');
  expect(ctx.state.vcs.owner).toBe('human:engineer');

  // Explicit user input is preserved
  ctx.state.ownerCustomized = true;
  ctx.state.vcs.owner = 'alice@lab';
  vm.runInContext('applyDefaultOwnerFromHealth();', ctx);
  expect(identitySpy).not.toHaveBeenCalled();
  expect(ctx.state.vcs.owner).toBe('alice@lab');
});

test('hot_update createOtaManager disables JS hot-swapping in store builds', async () => {
  const hotUpdateCode = fs.readFileSync(path.join(EXT_DIR, 'hot_update.js'), 'utf8');
  const hotUpdate = new Function(hotUpdateCode + '\nreturn eprjphysHotUpdate;')();
  const fetchSpy = vi.fn();
  const bundled = {
    abi: 1,
    tag: 'bundled',
    isIdle: () => true,
    setOwnershipGuard: () => {},
    setExecutionDeadline: () => {},
    handlers: { '/bridge/eprjphys/ping': async () => ({ ok: true }) },
  };
  const mgr = hotUpdate.createOtaManager({
    origin: 'http://127.0.0.1:49620',
    bundledModule: bundled,
    fetch: fetchSpy,
    storeBuild: true,
  });
  expect(mgr.getStatus().state).toBe('disabled');
  const res = await mgr.check();
  expect(res).toMatchObject({ ok: false, state: 'disabled', code: 'OTA_DISABLED_IN_STORE_BUILD' });
  expect(fetchSpy).not.toHaveBeenCalled();
  expect(mgr.getModule()).toBe(bundled);
});
