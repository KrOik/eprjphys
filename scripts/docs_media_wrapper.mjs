#!/usr/bin/env node
/**
 * Cross-platform Node launcher for scripts/docs_media.py.
 * Resolution order:
 *   1. $EPRJPHYS_PYTHON
 *   2. .venv/Scripts/python.exe (Windows)
 *   3. .venv/bin/python (POSIX)
 *   4. python3
 *   5. python
 *   6. py -3
 */

import { existsSync } from 'node:fs'
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __filename = fileURLToPath(import.meta.url)
const __dirname = path.dirname(__filename)
const repoRoot = path.resolve(__dirname, '..')
const docsMediaScript = path.join(repoRoot, 'scripts', 'docs_media.py')

function canRun(cmd, prefixArgs = []) {
  try {
    const probe = spawnSync(cmd, [...prefixArgs, '--version'], {
      cwd: repoRoot,
      stdio: 'ignore',
      windowsHide: true,
    })
    return probe.status === 0
  } catch {
    return false
  }
}

function resolvePython() {
  const envPy = (process.env.EPRJPHYS_PYTHON || '').trim()
  if (envPy && canRun(envPy)) {
    return { cmd: envPy, prefixArgs: [] }
  }

  const winVenv = path.join(repoRoot, '.venv', 'Scripts', 'python.exe')
  if (existsSync(winVenv) && canRun(winVenv)) {
    return { cmd: winVenv, prefixArgs: [] }
  }

  const posixVenv = path.join(repoRoot, '.venv', 'bin', 'python')
  if (existsSync(posixVenv) && canRun(posixVenv)) {
    return { cmd: posixVenv, prefixArgs: [] }
  }

  if (canRun('python3')) {
    return { cmd: 'python3', prefixArgs: [] }
  }
  if (canRun('python')) {
    return { cmd: 'python', prefixArgs: [] }
  }
  if (canRun('py', ['-3'])) {
    return { cmd: 'py', prefixArgs: ['-3'] }
  }
  return null
}

const resolved = resolvePython()
if (!resolved) {
  console.error(
    'ERROR: Unable to locate a Python 3 interpreter ' +
      '(checked $EPRJPHYS_PYTHON, .venv/Scripts/python.exe, .venv/bin/python, python3, python, py -3).'
  )
  process.exit(1)
}

const forwardedArgs = process.argv.slice(2)
const res = spawnSync(resolved.cmd, [...resolved.prefixArgs, docsMediaScript, ...forwardedArgs], {
  cwd: repoRoot,
  stdio: 'inherit',
  windowsHide: false,
})

if (res.error) {
  console.error(`ERROR: Failed to run ${resolved.cmd}: ${res.error.message}`)
  process.exit(1)
}
process.exit(res.status ?? 1)
