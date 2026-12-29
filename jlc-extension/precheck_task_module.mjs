#!/usr/bin/env node
/**
 * Isolated Node 22 sandbox precheck for EprjPhys OTA task modules.
 *
 * Uses only Node 22 stdlib (`node:worker_threads`, `node:vm`, `node:fs`,
 * `node:crypto`, `node:url`) with zero npm dependencies.
 *
 * Usage:
 *   node jlc-extension/precheck_task_module.mjs jlc-extension/task_module.js
 *   node jlc-extension/precheck_task_module.mjs <path> [--timeout 5000] [--json]
 *   node jlc-extension/precheck_task_module.mjs --stdin [--timeout 5000] [--json]
 */

import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { Worker } from 'node:worker_threads';

export const MAX_TASK_MODULE_BYTES = 8_000_000;
export const MIN_PRECHECK_TIMEOUT_MS = 100;
export const MAX_PRECHECK_TIMEOUT_MS = 10_000;
export const DEFAULT_PRECHECK_TIMEOUT_MS = 5_000;
export const EXPECTED_ABI = 1;
export const HANDLER_PREFIX = '/bridge/eprjphys/';
export const MIN_HANDLERS = 1;
export const MAX_HANDLERS = 256;

const WORKER_RESOURCE_LIMITS = Object.freeze({
  maxOldGenerationSizeMb: 64,
  maxYoungGenerationSizeMb: 16,
  stackSizeMb: 4,
});

const WORKER_EVAL_SCRIPT = `
'use strict';
const { parentPort, workerData } = require('node:worker_threads');
const vm = require('node:vm');

function makeFail(code, message) {
  return { ok: false, code, error: message };
}

(function runPrecheck() {
  const {
    code,
    expectedAbi,
    handlerPrefix,
    minHandlers,
    maxHandlers,
    vmTimeoutMs,
  } = workerData;

  let sideEffects = 0;
  function rejectEffect() {
    sideEffects += 1;
    const err = new Error('TOP_LEVEL_SIDE_EFFECT_FORBIDDEN');
    err.code = 'TOP_LEVEL_SIDE_EFFECT_FORBIDDEN';
    throw err;
  }

  const eda = new Proxy(
    {},
    {
      get: rejectEffect,
      set: rejectEffect,
      has: rejectEffect,
      deleteProperty: rejectEffect,
      ownKeys: rejectEffect,
      getOwnPropertyDescriptor: rejectEffect,
      defineProperty: rejectEffect,
      apply: rejectEffect,
      construct: rejectEffect,
    },
  );

  const sandbox = {
    eda,
    setTimeout: rejectEffect,
    setInterval: rejectEffect,
    fetch: rejectEffect,
  };

  const context = vm.createContext(sandbox, { microtaskMode: 'afterEvaluate' });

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
      parentPort.postMessage(
        makeFail('TASK_MODULE_PRECHECK_TIMEOUT', 'Task module evaluation timed out in VM sandbox.'),
      );
      return;
    }
    if (
      sideEffects > 0 ||
      (err &&
        (err.code === 'TOP_LEVEL_SIDE_EFFECT_FORBIDDEN' ||
          String(err.message || '').includes('TOP_LEVEL_SIDE_EFFECT_FORBIDDEN')))
    ) {
      parentPort.postMessage(
        makeFail(
          'TOP_LEVEL_SIDE_EFFECT_FORBIDDEN',
          'Top-level side effect detected (eda/timer/fetch access forbidden during module load).',
        ),
      );
      return;
    }
    parentPort.postMessage(
      makeFail(
        'TASK_MODULE_EVAL_ERROR',
        err && err.message ? String(err.message) : String(err),
      ),
    );
    return;
  }

  if (sideEffects !== 0) {
    parentPort.postMessage(
      makeFail(
        'TOP_LEVEL_SIDE_EFFECT_FORBIDDEN',
        'Top-level side effects must be 0, observed ' + sideEffects + '.',
      ),
    );
    return;
  }

  const candidate = context.__eprjphysPrecheckResult__;
  if (!candidate || typeof candidate !== 'object') {
    parentPort.postMessage(
      makeFail('TASK_MODULE_ABI_MISMATCH', 'Bundle did not define eprjphysTaskModule object.'),
    );
    return;
  }

  if (candidate.abi !== expectedAbi) {
    parentPort.postMessage(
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
      parentPort.postMessage(
        makeFail('TASK_MODULE_ABI_MISMATCH', 'Missing required function: ' + fnName),
      );
      return;
    }
  }

  const handlers = candidate.handlers;
  if (!handlers || typeof handlers !== 'object' || Array.isArray(handlers)) {
    parentPort.postMessage(
      makeFail('TASK_MODULE_HANDLER_INVALID', 'candidate.handlers must be a plain object.'),
    );
    return;
  }

  const keys = Object.keys(handlers);
  if (keys.length < minHandlers || keys.length > maxHandlers) {
    parentPort.postMessage(
      makeFail(
        'TASK_MODULE_HANDLER_INVALID',
        'Handler count must be in ' + minHandlers + '..' + maxHandlers + ', got ' + keys.length + '.',
      ),
    );
    return;
  }

  for (const key of keys) {
    if (typeof key !== 'string' || !key.startsWith(handlerPrefix)) {
      parentPort.postMessage(
        makeFail(
          'TASK_MODULE_HANDLER_INVALID',
          'Handler key must start with ' + handlerPrefix + ': ' + String(key),
        ),
      );
      return;
    }
    if (typeof handlers[key] !== 'function') {
      parentPort.postMessage(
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
      sideEffects > 0 || String((err && err.message) || '').includes('TOP_LEVEL_SIDE_EFFECT_FORBIDDEN')
        ? 'TOP_LEVEL_SIDE_EFFECT_FORBIDDEN'
        : 'TASK_MODULE_ABI_MISMATCH';
    parentPort.postMessage(
      makeFail(codeName, 'isIdle() failed during precheck: ' + (err && err.message ? err.message : String(err))),
    );
    return;
  }

  if (idleResult !== true) {
    parentPort.postMessage(
      makeFail('TASK_MODULE_ABI_MISMATCH', 'Newly loaded task module must report isIdle() === true.'),
    );
    return;
  }

  if (sideEffects !== 0) {
    parentPort.postMessage(
      makeFail('TOP_LEVEL_SIDE_EFFECT_FORBIDDEN', 'Side effects occurred during precheck validation.'),
    );
    return;
  }

  parentPort.postMessage({
    ok: true,
    abi: candidate.abi,
    handlerCount: keys.length,
    handlers: keys,
    sideEffects,
  });
})();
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

    const worker = new Worker(WORKER_EVAL_SCRIPT, {
      eval: true,
      workerData: {
        code: codeText,
        expectedAbi: EXPECTED_ABI,
        handlerPrefix: HANDLER_PREFIX,
        minHandlers: MIN_HANDLERS,
        maxHandlers: MAX_HANDLERS,
        vmTimeoutMs,
      },
      resourceLimits: WORKER_RESOURCE_LIMITS,
    });

    function finish(err, value) {
      if (settled) {
        return;
      }
      settled = true;
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
      worker.terminate().catch(() => {});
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

    worker.on('message', (msg) => {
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
      const errCode = (msg && msg.code) || 'TASK_MODULE_PRECHECK_FAILED';
      const errMsg = (msg && msg.error) || errCode;
      finish(createCodedError(errCode, errMsg));
    });

    worker.on('error', (err) => {
      const codeName =
        (err && 'code' in err && typeof err.code === 'string' && err.code) ||
        'TASK_MODULE_PRECHECK_ERROR';
      finish(createCodedError(codeName, err && err.message ? err.message : String(err)));
    });

    worker.on('exit', (exitCode) => {
      if (!settled) {
        finish(
          createCodedError(
            `TASK_MODULE_PRECHECK_EXIT:${exitCode}`,
            `Precheck worker exited unexpectedly with code ${exitCode}.`,
          ),
        );
      }
    });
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
