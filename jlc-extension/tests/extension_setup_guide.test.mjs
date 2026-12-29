import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const EXT_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const REPO_ROOT = resolve(EXT_DIR, '..');

describe('extension setup guide command generation', () => {
  it.each(['dev', 'release'])('generates safe loopback setup commands in %s mode and rejects unsafe URLs', mode => {
    const version = JSON.parse(readFileSync(resolve(EXT_DIR, 'extension.json'), 'utf8')).version;
    const pyproject = readFileSync(resolve(REPO_ROOT, 'pyproject.toml'), 'utf8');
    const engineVersion = pyproject.match(/^version\s*=\s*"([^"]+)"/m)?.[1];
    expect(engineVersion).toBeTruthy();

    let js = readFileSync(resolve(EXT_DIR, 'iframe/src/js/core_state.js'), 'utf8');
    js = js
      .replaceAll('__EPRJPHYS_VERSION__', version)
      .replaceAll('__EPRJPHYS_BUILD_CHANNEL__', mode)
      .replaceAll('__EPRJPHYS_ATTESTATION_FP__', '0de81f3d7120800d:test');

    const ctx = vm.createContext({ URL, Date, JSON, Math, Number, String, Map, Set, Object, Array, RegExp });
    vm.runInContext(`${js}\nglobalThis.__fn = engineSetupCommands;`, ctx);
    const engineSetupCommands = ctx.__fn;

    for (const url of [
      'https://127.0.0.1', 'https://remote.invalid', 'http://example.org',
      'http://localhost:0', 'http://localhost:70000', 'http://127.0.0.1; echo hi',
      'http://name:token@localhost', 'http://localhost/path', 'bad url',
    ]) {
      expect(engineSetupCommands(url)).toBeNull();
    }

    const file = `eprjphys-${engineVersion}-py3-none-any.whl`;
    const wheel = mode === 'dev'
      ? `.\\${file}`
      : `https://github.com/KrOik/eprjphys/releases/download/v${version}/${file}`;

    const cases = [
      ['', '127.0.0.1', '49620'],
      ['http://localhost:51515/', 'localhost', '51515'],
      ['http://[::1]:51515', '::1', '51515'],
    ];
    for (const [url, host, port] of cases) {
      const cmd = engineSetupCommands(url);
      expect(cmd.install).toBe(`uv tool install --python ">=3.11" --reinstall-package eprjphys "${wheel}"`);
      expect(cmd.pip).toBe(`python -m pip install "${wheel}"`);
      expect(cmd.start).toBe(`eprjphys daemon start --host ${host} --port ${port}`);
      expect(cmd.prompt).toContain('AGENT-SETUP.md');
      expect(cmd.prompt).toContain(file);
      expect(cmd.prompt).toContain(version);
      expect(cmd.prompt).toContain(port);
      expect(cmd.prompt).not.toContain('--enable-unsafe');
      expect(cmd.prompt).toContain(cmd.config);
      expect(cmd.prompt).toContain(cmd.codex);
    }
  });
});
