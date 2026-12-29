#!/usr/bin/env node
/**
 * Isolated Node 22 sandbox precheck for EprjPhys OTA task modules.
 *
 * Uses only Node 22 stdlib (`node:child_process`, `node:vm`, `node:fs`,
 * `node:crypto`, `node:url`) with zero npm dependencies.
 *
 * Usage:
 *   node jlc-extension/precheck_task_module.mjs jlc-extension/task_module.js
 *   node jlc-extension/precheck_task_module.mjs <path> [--timeout 5000] [--json]
 *   node jlc-extension/precheck_task_module.mjs --stdin [--timeout 5000] [--json]
 */

import { spawn } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

export const MAX_TASK_MODULE_BYTES = 8_000_000;
export const MIN_PRECHECK_TIMEOUT_MS = 100;
export const MAX_PRECHECK_TIMEOUT_MS = 10_000;
export const DEFAULT_PRECHECK_TIMEOUT_MS = 5_000;
export const EXPECTED_ABI = 1;
export const HANDLER_PREFIX = '/bridge/eprjphys/';
export const MIN_HANDLERS = 1;
export const MAX_HANDLERS = 256;

const CHILD_MAX_OLD_SPACE_MB = 64;
const MAX_CHILD_OUTPUT_BYTES = 1_048_576;

const CHILD_EVAL_SCRIPT = `
'use strict';
const vm = require('node:vm');

function emit(payload) {
  process.stdout.write(JSON.stringify(payload) + '\\n');
}

function makeFail(code, message) {
  return { ok: false, code, error: message };
}

const VM_BOOTSTRAP_SCRIPT = \`
'use strict';
(() => {
  let sideEffects = 0;
  function rejectEffect() {
    sideEffects += 1;
    const err = new Error('TOP_LEVEL_SIDE_EFFECT_FORBIDDEN');
    err.code = 'TOP_LEVEL_SIDE_EFFECT_FORBIDDEN';
    throw err;
  }
  const trapHandler = Object.freeze(
    Object.assign(Object.create(null), {
      get: rejectEffect,
      set: rejectEffect,
      has: rejectEffect,
      deleteProperty: rejectEffect,
      ownKeys: rejectEffect,
      getOwnPropertyDescriptor: rejectEffect,
      defineProperty: rejectEffect,
      apply: rejectEffect,
      construct: rejectEffect,
    }),
  );
  const eda = new Proxy(Object.create(null), trapHandler);
  Object.defineProperties(globalThis, {
    eda: { value: eda, writable: false, enumerable: true, configurable: false },
    setTimeout: { value: rejectEffect, writable: false, enumerable: true, configurable: false },
    setInterval: { value: rejectEffect, writable: false, enumerable: true, configurable: false },
    fetch: { value: rejectEffect, writable: false, enumerable: true, configurable: false },
  });
  return () => sideEffects;
})();
\`;

function runPrecheck(input) {
  const {
    code,
    expectedAbi,
    handlerPrefix,
    minHandlers,
    maxHandlers,
    vmTimeoutMs,
  } = input;

  const context = vm.createContext(Object.create(null), {
    microtaskMode: 'afterEvaluate',
    codeGeneration: { strings: false, wasm: false },
  });

  const getSideEffects = vm.runInContext(VM_BOOTSTRAP_SCRIPT, context, {
    filename: 'precheck_bootstrap.js',
    timeout: Math.min(500, vmTimeoutMs),
  });

  const readSideEffects = () => {
    try {
      const count = getSideEffects();
      return typeof count === 'number' && Number.isFinite(count) ? count : 1;
    } catch {
      return 1;
    }
  };

  try {
    const wrapped =
      code +
      '\\n;globalThis.__eprjphysPrecheckResult__ = ' +
      '(typeof eprjphysTaskModule !== "undefined" ? eprjphysTaskModule : null);';

    vm.runInContext(wrapped, context, {
      filename: 'task_module.js',
      timeout: vmTimeoutMs,
      breakOnSigint: true,
    });
  } catch (err) {
    if (
      err &&
      (err.code === 'ERR_SCRIPT_EXECUTION_TIMEOUT' ||
        /Script execution timed out/i.test(String(err.message || '')))
    ) {
      emit(
        makeFail('TASK_MODULE_PRECHECK_TIMEOUT', 'Task module evaluation timed out in VM sandbox.'),
      );
      return;
    }
    if (
      readSideEffects() > 0 ||
      (err &&
        (err.code === 'TOP_LEVEL_SIDE_EFFECT_FORBIDDEN' ||
          String(err.message || '').includes('TOP_LEVEL_SIDE_EFFECT_FORBIDDEN')))
    ) {
      emit(
        makeFail(
          'TOP_LEVEL_SIDE_EFFECT_FORBIDDEN',
          'Top-level side effect detected (eda/timer/fetch access forbidden during module load).',
        ),
      );
      return;
    }
    emit(
      makeFail(
        'TASK_MODULE_EVAL_ERROR',
        err && err.message ? String(err.message) : String(err),
      ),
    );
    return;
  }

  const sideEffectsAfterLoad = readSideEffects();
  if (sideEffectsAfterLoad !== 0) {
    emit(
      makeFail(
        'TOP_LEVEL_SIDE_EFFECT_FORBIDDEN',
        'Top-level side effects must be 0, observed ' + sideEffectsAfterLoad + '.',
      ),
    );
    return;
  }

  const candidate = context.__eprjphysPrecheckResult__;
  if (!candidate || typeof candidate !== 'object') {
    emit(
      makeFail('TASK_MODULE_ABI_MISMATCH', 'Bundle did not define eprjphysTaskModule object.'),
    );
    return;
  }

  if (candidate.abi !== expectedAbi) {
    emit(
      makeFail(
        'TASK_MODULE_ABI_MISMATCH',
        'Expected abi === ' + expectedAbi + ', got ' + String(candidate.abi) + '.',
      ),
    );
    return;
  }

  const requiredFns = ['isIdle', 'setOwnershipGuard', 'setExecutionDeadline'];
  for (const fnName of requiredFns) {
    if (typeof candidate[fnName] !== 'function') {
      emit(
        makeFail('TASK_MODULE_ABI_MISMATCH', 'Missing required function: ' + fnName),
      );
      return;
    }
  }

  const handlers = candidate.handlers;
  if (!handlers || typeof handlers !== 'object' || Array.isArray(handlers)) {
    emit(
      makeFail('TASK_MODULE_HANDLER_INVALID', 'candidate.handlers must be a plain object.'),
    );
    return;
  }

  const keys = Object.keys(handlers);
  if (keys.length < minHandlers || keys.length > maxHandlers) {
    emit(
      makeFail(
        'TASK_MODULE_HANDLER_INVALID',
        'Handler count must be in ' + minHandlers + '..' + maxHandlers + ', got ' + keys.length + '.',
      ),
    );
    return;
  }

  for (const key of keys) {
    if (typeof key !== 'string' || !key.startsWith(handlerPrefix)) {
      emit(
        makeFail(
          'TASK_MODULE_HANDLER_INVALID',
          'Handler key must start with ' + handlerPrefix + ': ' + String(key),
        ),
      );
      return;
    }
    if (typeof handlers[key] !== 'function') {
      emit(
        makeFail('TASK_MODULE_HANDLER_INVALID', 'Handler is not a function: ' + key),
      );
      return;
    }
  }

  let idleResult;
  try {
    idleResult = vm.runInContext(
      'Boolean(globalThis.__eprjphysPrecheckResult__.isIdle())',
      context,
      { timeout: Math.min(500, vmTimeoutMs) },
    );
  } catch (err) {
    const codeName =
      readSideEffects() > 0 || String((err && err.message) || '').includes('TOP_LEVEL_SIDE_EFFECT_FORBIDDEN')
        ? 'TOP_LEVEL_SIDE_EFFECT_FORBIDDEN'
        : 'TASK_MODULE_ABI_MISMATCH';
    emit(
      makeFail(codeName, 'isIdle() failed during precheck: ' + (err && err.message ? err.message : String(err))),
    );
    return;
  }

  if (idleResult !== true) {
    emit(
      makeFail('TASK_MODULE_ABI_MISMATCH', 'Newly loaded task module must report isIdle() === true.'),
    );
    return;
  }

  const finalSideEffects = readSideEffects();
  if (finalSideEffects !== 0) {
    emit(
      makeFail('TOP_LEVEL_SIDE_EFFECT_FORBIDDEN', 'Side effects occurred during precheck validation.'),
    );
    return;
  }

  emit({
    ok: true,
    abi: candidate.abi,
    handlerCount: keys.length,
    handlers: keys,
    sideEffects: finalSideEffects,
  });
}

(async function main() {
  const chunks = [];
  for await (const chunk of process.stdin) {
    chunks.push(typeof chunk === 'string' ? Buffer.from(chunk, 'utf8') : chunk);
  }
  const input = JSON.parse(Buffer.concat(chunks).toString('utf8'));
  runPrecheck(input);
})().catch((err) => {
  emit(
    makeFail(
      (err && err.code) || 'TASK_MODULE_PRECHECK_ERROR',
      err && err.message ? String(err.message) : String(err),
    ),
  );
  process.exitCode = 1;
});
`;

function createCodedError(code, message) {
  return Object.assign(new Error(message || code), { code });
}

export function validatePrecheckInputs(code, options = {}) {
  const rawBuf =
    typeof code === 'string'
      ? Buffer.from(code, 'utf8')
      : Buffer.isBuffer(code)
        ? code
        : code instanceof Uint8Array
          ? Buffer.from(code.buffer, code.byteOffset, code.byteLength)
          : null;

  if (!rawBuf || rawBuf.byteLength < 1 || rawBuf.byteLength > MAX_TASK_MODULE_BYTES) {
    throw createCodedError(
      'INVALID_TASK_MODULE_SIZE',
      `Task module byte length must be within 1..${MAX_TASK_MODULE_BYTES}, got ${rawBuf ? rawBuf.byteLength : 0}.`,
    );
  }

  const timeoutMs = options.timeoutMs === undefined ? DEFAULT_PRECHECK_TIMEOUT_MS : options.timeoutMs;
  if (
    typeof timeoutMs !== 'number' ||
    !Number.isInteger(timeoutMs) ||
    timeoutMs < MIN_PRECHECK_TIMEOUT_MS ||
    timeoutMs > MAX_PRECHECK_TIMEOUT_MS
  ) {
    throw createCodedError(
      'INVALID_PRECHECK_TIMEOUT',
      `timeoutMs must be an integer in [${MIN_PRECHECK_TIMEOUT_MS}, ${MAX_PRECHECK_TIMEOUT_MS}], got ${String(timeoutMs)}.`,
    );
  }

  return {
    rawBuf,
    codeText: rawBuf.toString('utf8'),
    timeoutMs,
    sha256: crypto.createHash('sha256').update(rawBuf).digest('hex'),
  };
}

export async function precheckTaskModule(code, options = {}) {
  const { rawBuf, codeText, timeoutMs, sha256 } = validatePrecheckInputs(code, options);
  const vmTimeoutMs = Math.min(2_000, timeoutMs);

  return await new Promise((resolve, reject) => {
    let settled = false;
    let timer = null;
    const stdoutChunks = [];
    let stdoutBytes = 0;
    const stderrChunks = [];
    let stderrBytes = 0;

    const childEnv = { ...process.env };
    delete childEnv.NODE_OPTIONS;

    const child = spawn(
      process.execPath,
      [
        '--permission',
        `--max-old-space-size=${CHILD_MAX_OLD_SPACE_MB}`,
        '-e',
        CHILD_EVAL_SCRIPT,
      ],
      {
        stdio: ['pipe', 'pipe', 'pipe'],
        env: childEnv,
        windowsHide: true,
      },
    );

    function finish(err, value) {
      if (settled) {
        return;
      }
      settled = true;
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
      if (child.exitCode === null && child.signalCode === null) {
        try {
          child.kill('SIGKILL');
        } catch {
          // Ignore errors if the child already exited.
        }
      }
      if (err) {
        reject(err);
      } else {
        resolve(value);
      }
    }

    timer = setTimeout(() => {
      finish(
        createCodedError(
          'TASK_MODULE_PRECHECK_TIMEOUT',
          `Task module precheck exceeded timeout (${timeoutMs}ms).`,
        ),
      );
    }, timeoutMs);
    if (typeof timer.unref === 'function') {
      timer.unref();
    }

    child.stdout.on('data', (chunk) => {
      const buf = typeof chunk === 'string' ? Buffer.from(chunk, 'utf8') : chunk;
      if (stdoutBytes < MAX_CHILD_OUTPUT_BYTES) {
        stdoutChunks.push(buf);
        stdoutBytes += buf.byteLength;
      }
    });

    child.stderr.on('data', (chunk) => {
      const buf = typeof chunk === 'string' ? Buffer.from(chunk, 'utf8') : chunk;
      if (stderrBytes < MAX_CHILD_OUTPUT_BYTES) {
        stderrChunks.push(buf);
        stderrBytes += buf.byteLength;
      }
    });

    child.on('error', (err) => {
      const codeName =
        (err && 'code' in err && typeof err.code === 'string' && err.code) ||
        'TASK_MODULE_PRECHECK_ERROR';
      finish(createCodedError(codeName, err && err.message ? err.message : String(err)));
    });

    child.on('close', (exitCode, signal) => {
      if (settled) {
        return;
      }
      const stdoutText = Buffer.concat(stdoutChunks).toString('utf8').trim();
      const stderrText = Buffer.concat(stderrChunks).toString('utf8').trim();

      let msg = null;
      if (stdoutText) {
        const lines = stdoutText.split(/\r?\n/);
        for (let i = lines.length - 1; i >= 0; i -= 1) {
          const line = lines[i].trim();
          if (!line) {
            continue;
          }
          try {
            msg = JSON.parse(line);
            break;
          } catch {
            // Keep scanning earlier lines if needed.
          }
        }
      }

      if (msg && msg.ok === true) {
        finish(null, {
          ok: true,
          abi: msg.abi,
          handlerCount: msg.handlerCount,
          handlers: msg.handlers,
          sideEffects: msg.sideEffects,
          bytes: rawBuf.byteLength,
          sha256,
        });
        return;
      }

      if (msg && typeof msg === 'object') {
        const errCode = msg.code || 'TASK_MODULE_PRECHECK_FAILED';
        const errMsg = msg.error || errCode;
        finish(createCodedError(errCode, errMsg));
        return;
      }

      const exitTag = exitCode !== null ? String(exitCode) : String(signal || 'unknown');
      const detail = stderrText ? `: ${stderrText.slice(0, 300)}` : '.';
      finish(
        createCodedError(
          `TASK_MODULE_PRECHECK_EXIT:${exitTag}`,
          `Precheck child exited unexpectedly with ${exitTag}${detail}`,
        ),
      );
    });

    const payload = JSON.stringify({
      code: codeText,
      expectedAbi: EXPECTED_ABI,
      handlerPrefix: HANDLER_PREFIX,
      minHandlers: MIN_HANDLERS,
      maxHandlers: MAX_HANDLERS,
      vmTimeoutMs,
    });

    child.stdin.on('error', () => {});
    child.stdin.end(payload, 'utf8');
  });
}

function parseCliArgs(argv) {
  let filePath = null;
  let readStdin = false;
  let timeoutMs = DEFAULT_PRECHECK_TIMEOUT_MS;
  let jsonOut = false;

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--stdin') {
      readStdin = true;
    } else if (arg === '--json') {
      jsonOut = true;
    } else if (arg === '--timeout') {
      i += 1;
      if (i >= argv.length) {
        throw createCodedError('INVALID_PRECHECK_TIMEOUT', '--timeout requires an integer value.');
      }
      const parsed = Number(argv[i]);
      timeoutMs = parsed;
    } else if (arg.startsWith('--timeout=')) {
      timeoutMs = Number(arg.slice('--timeout='.length));
    } else if (!arg.startsWith('-') && filePath === null) {
      filePath = arg;
    } else {
      throw createCodedError('INVALID_CLI_ARGUMENT', `Unknown argument: ${arg}`);
    }
  }

  if (!readStdin && !filePath) {
    throw createCodedError(
      'INVALID_CLI_ARGUMENT',
      'Usage: node precheck_task_module.mjs <task_module.js|--stdin> [--timeout <ms>] [--json]',
    );
  }

  return { filePath, readStdin, timeoutMs, jsonOut };
}

async function readAllStdin() {
  const chunks = [];
  for await (const chunk of process.stdin) {
    chunks.push(typeof chunk === 'string' ? Buffer.from(chunk, 'utf8') : chunk);
  }
  return Buffer.concat(chunks);
}

async function runCli() {
  try {
    const { filePath, readStdin, timeoutMs, jsonOut } = parseCliArgs(process.argv.slice(2));
    const buf = readStdin
      ? await readAllStdin()
      : fs.readFileSync(path.resolve(process.cwd(), filePath));
    const result = await precheckTaskModule(buf, { timeoutMs });
    if (jsonOut) {
      process.stdout.write(JSON.stringify(result) + '\n');
    } else {
      process.stdout.write(
        `PRECHECK PASSED: abi=${result.abi} handlers=${result.handlerCount} bytes=${result.bytes} sha256=${result.sha256}\n`,
      );
    }
    process.exitCode = 0;
  } catch (err) {
    const payload = {
      ok: false,
      code: (err && err.code) || 'TASK_MODULE_PRECHECK_FAILED',
      error: err && err.message ? err.message : String(err),
    };
    process.stderr.write(JSON.stringify(payload) + '\n');
    process.exitCode = 1;
  }
}

const isDirectEntry =
  process.argv[1] &&
  import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href;

if (isDirectEntry) {
  runCli();
}
