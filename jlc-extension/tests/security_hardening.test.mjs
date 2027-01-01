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
  const sandboxState = { defaultOwner: '', ownerCustomized: false, vcs: { owner: '' } };
  const ctx = vm.createContext({
    eda: edaMock,
    state: sandboxState,
    AppStore: {
      patchUi: (patch) => Object.assign(sandboxState, patch),
      patchVcs: (patch) => Object.assign(sandboxState.vcs, patch),
    },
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

test('store mode performs zero writes to window.parent.document in src/index.js and shell_chrome.js', () => {
  const protocolSrc = fs.readFileSync(path.join(JS_DIR, 'bridge_protocol.js'), 'utf8');
  const indexSrc = fs
    .readFileSync(path.join(EXT_DIR, 'src', 'index.js'), 'utf8')
    .replace('/* @@bridge-protocol */', protocolSrc)
    .replaceAll('__EPRJPHYS_BUILD_CHANNEL__', 'store')
    .replaceAll('__EPRJPHYS_VERSION__', '0.4.3');

  const createElementSpy = vi.fn();
  const appendChildSpy = vi.fn();
  const setPropertySpy = vi.fn();
  const setAttrSpy = vi.fn();
  const dispatchEventSpy = vi.fn();
  const canvasFocusSpy = vi.fn();
  const localBlurSpy = vi.fn();

  const mockCanvas = {
    tagName: 'CANVAS',
    tabIndex: -1,
    hasAttribute: () => false,
    setAttribute: setAttrSpy,
    removeAttribute: vi.fn(),
    getAttribute: () => null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    focus: canvasFocusSpy,
    dispatchEvent: dispatchEventSpy,
    getBoundingClientRect: () => ({ left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600 }),
  };
  const mockDialog = {
    style: { setProperty: setPropertySpy, removeProperty: vi.fn() },
    setAttribute: setAttrSpy,
  };
  const mockParentDoc = {
    head: { appendChild: appendChildSpy },
    body: { appendChild: appendChildSpy, dispatchEvent: dispatchEventSpy },
    documentElement: { appendChild: appendChildSpy },
    activeElement: null,
    hidden: false,
    hasFocus: () => true,
    getElementById: () => null,
    createElement: createElementSpy,
    querySelectorAll: () => [mockCanvas],
    querySelector: () => null,
  };
  const mockParentWin = {
    document: mockParentDoc,
    KeyboardEvent: class FakeKeyboardEvent {
      constructor(type, init) {
        this.type = type;
        Object.assign(this, init);
      }
    },
    focus: vi.fn(),
    dispatchEvent: dispatchEventSpy,
  };
  const mockLocalDoc = {
    activeElement: { blur: localBlurSpy },
  };

  // Instrument src/index.js in store mode to expose host DOM helpers directly
  const instrumentedIndex = indexSrc.replace(
    'getBuildInfo,',
    'getBuildInfo, ensureCollapsedStylesheet, setStyleImportant, focusPanelCanvas, dispatchEscapeToHostCanvas, returnPanelFocus, localPanelFrame,',
  );
  const hostSandbox = {
    window: { parent: mockParentWin, document: mockLocalDoc, localStorage: undefined },
    document: mockLocalDoc,
    console,
    setTimeout,
    clearTimeout,
    URL,
  };
  vm.createContext(hostSandbox);
  vm.runInContext(instrumentedIndex, hostSandbox);

  const exported = hostSandbox.edaEsbuildExportName;
  expect(exported.getBuildInfo().buildChannel).toBe('store');
  expect(exported.localPanelFrame()).toBeNull();

  exported.ensureCollapsedStylesheet(mockParentDoc);
  exported.setStyleImportant(mockDialog, 'width', 'width', '200px');
  exported.focusPanelCanvas(mockCanvas);
  const escaped = exported.dispatchEscapeToHostCanvas(mockParentWin, mockParentDoc, mockCanvas);
  const returned = exported.returnPanelFocus(mockParentWin, null, mockDialog, mockLocalDoc, exported.dispatchEscapeToHostCanvas);

  expect(escaped).toBe(false);
  expect(returned).toBe(false);
  expect(createElementSpy).not.toHaveBeenCalled();
  expect(appendChildSpy).not.toHaveBeenCalled();
  expect(setPropertySpy).not.toHaveBeenCalled();
  expect(setAttrSpy).not.toHaveBeenCalled();
  expect(canvasFocusSpy).not.toHaveBeenCalled();
  expect(dispatchEventSpy).not.toHaveBeenCalled();
  expect(localBlurSpy).toHaveBeenCalledTimes(1);

  // Also test shell_chrome.js releaseFocusToHostCanvas & dispatchEscapeToHost in store mode
  const chromeSrc = fs.readFileSync(path.join(JS_DIR, 'shell_chrome.js'), 'utf8');
  const fnDispatch = chromeSrc.match(/function dispatchEscapeToHost\([\s\S]*?\n  \}/);
  const fnRelease = chromeSrc.match(/function releaseFocusToHostCanvas\([\s\S]*?\n  \}/);
  expect(fnDispatch).not.toBeNull();
  expect(fnRelease).not.toBeNull();

  const chromeBlurSpy = vi.fn();
  const returnPanelFocusSpy = vi.fn();
  class FakeHTMLElement {
    blur() {
      chromeBlurSpy();
    }
  }
  const chromeSandbox = {
    EXT_IS_STORE_BUILD: true,
    HTMLElement: FakeHTMLElement,
    document: { activeElement: new FakeHTMLElement() },
    window: { parent: mockParentWin },
    localPanelFrame: () => ({ parentElement: mockDialog }),
    returnPanelFocus: returnPanelFocusSpy,
  };
  vm.createContext(chromeSandbox);
  vm.runInContext(`${fnDispatch[0]}\n${fnRelease[0]}`, chromeSandbox);

  expect(chromeSandbox.dispatchEscapeToHost(mockParentWin, mockParentDoc, mockCanvas)).toBe(false);
  expect(chromeSandbox.releaseFocusToHostCanvas({ forwardEscape: true })).toBe(false);
  expect(returnPanelFocusSpy).not.toHaveBeenCalled();
  expect(dispatchEventSpy).not.toHaveBeenCalled();
  expect(chromeBlurSpy).toHaveBeenCalledTimes(1);
});

test('EpOtaCatalogs ignores opts.publicKeyRawB64 in store mode and accepts IPv6 loopback [::1]', async () => {
  const crypto = await import('node:crypto');
  const otaSrc = fs.readFileSync(path.join(JS_DIR, 'ota_catalog_client.js'), 'utf8');

  // Generate an ephemeral Ed25519 keypair and sign a catalog payload
  const { publicKey, privateKey } = crypto.generateKeyPairSync('ed25519');
  const spkiDer = publicKey.export({ type: 'spki', format: 'der' });
  const rawPubB64 = spkiDer.subarray(spkiDer.length - 32).toString('base64');

  const packBody = {
    schema_version: 1,
    revision: '2026.12.30-test',
    catalogs: { topology_block_rules: [] },
  };
  const canonicalJson = '{"catalogs":{"topology_block_rules":[]},"revision":"2026.12.30-test","schema_version":1}';
  const sigB64 = crypto.sign(null, Buffer.from(canonicalJson, 'utf8'), privateKey).toString('base64');
  const signedPayload = {
    ...packBody,
    signature: sigB64,
    signature_alg: 'Ed25519',
  };

  // Helper to evaluate ota_catalog_client.js in a sandbox with a given EXT_IS_STORE_BUILD flag
  const loadClient = (isStoreBuild) => {
    const sandbox = {
      EXT_IS_STORE_BUILD: isStoreBuild,
      EXT_IS_VERIFIED_RELEASE: false,
      console,
      TextEncoder,
      Uint8Array,
      Int16Array,
      BigInt,
      localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
      window: { fetch: vi.fn() },
    };
    vm.createContext(sandbox);
    vm.runInContext(`${otaSrc}\nthis.EpOtaCatalogs = EpOtaCatalogs;`, sandbox);
    return sandbox.EpOtaCatalogs;
  };

  // Dev mode allows custom publicKeyRawB64 override for local testing
  const devClient = loadClient(false);
  expect(devClient.verifyPayloadSignature(signedPayload, { publicKeyRawB64: rawPubB64 }).ok).toBe(true);

  // Store mode MUST ignore opts.publicKeyRawB64 and verify strictly against OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64
  const storeClient = loadClient(true);
  const storeResult = storeClient.verifyPayloadSignature(signedPayload, { publicKeyRawB64: rawPubB64 });
  expect(storeResult).toEqual({ ok: false, error: 'OTA_CATALOG_SIGNATURE_INVALID' });

  // Store mode accepts IPv6 loopback http://[::1] and http://[::1]:49620 in syncIfNeeded
  const fetcherSpy = vi.fn().mockResolvedValue({
    schema_version: 1,
    active: false,
    revision: '0',
  });
  const syncIpv6 = await storeClient.syncIfNeeded('2026.12.30-test', {
    origin: 'http://[::1]:49620',
    fetcher: fetcherSpy,
    force: true,
  });
  expect(syncIpv6.ok).toBe(true);
  expect(syncIpv6.reason).not.toBe('OTA_ORIGIN_NOT_LOOPBACK');
  expect(fetcherSpy).toHaveBeenCalledWith('/api/v1/ota/catalogs');

  const syncIpv6Bare = await storeClient.syncIfNeeded('2026.12.30-test', {
    origin: 'http://[::1]',
    fetcher: fetcherSpy,
    force: true,
  });
  expect(syncIpv6Bare.ok).toBe(true);

  // Non-loopback origin is still rejected
  const syncRemote = await storeClient.syncIfNeeded('2026.12.30-test', {
    origin: 'http://192.168.1.50:49620',
    fetcher: fetcherSpy,
    force: true,
  });
  expect(syncRemote.ok).toBe(false);
  expect(syncRemote.reason).toBe('OTA_ORIGIN_NOT_LOOPBACK');
});
