# AGENTS.md

This file documents the repository layout, local verification commands matching `.github/workflows/ci.yml`, and guardrails for developers and coding agents working in `KrOik/eprjphys`.

## Repository Overview

- `src/eprjphys/` — Python physics engine, MCP server, and CLI (`requires-python >= 3.11`, CI runs Python 3.12 via `uv`).
- `tests/` — Python `pytest` test suite.
- `scripts/` — Repository static guards, contract validators, and benchmarks.
- `jlc-extension/` — JLC EDA Pro extension (Node.js `>= 22.12`, ESLint, `tsc --checkJs`, Vitest, and `build_eext.py`).
- `docs/guide/` — VitePress documentation site (Node.js 22).
- `.github/workflows/ci.yml` — Modular GitHub Actions CI workflow reporting the `ci-required` status check.

## Local CI Verification Commands

Run all commands from the repository root.

### 1. Static Guards (`static-guards`)

```bash
uv sync --locked --no-dev
uv run python scripts/check_runtime_dependencies.py
uv run python scripts/check_layout.py
uv run python scripts/check_tool_contract.py
uv run python scripts/check_versions.py
uv run python scripts/check_ui_spec.py
```

Additional repository hygiene and lint checks (run locally to verify your changes; scheduled to be gated in `static-guards` once pre-existing baseline failures are resolved):

```bash
uv run python scripts/check_repo_hygiene.py --tracked
uv run ruff check src tests scripts
uv run ruff format --check src tests scripts
```

### 2. Python Tests (`python-tests`)

```bash
uv sync --locked --extra dev --extra fem
uv run pytest
```

To run a single test file while iterating:

```bash
uv run pytest tests/test_naming_policy.py
```

### 3. Extension Checks (`extension-check`)

Requires Node.js `>= 22.12` and `uv` (invoked by `npm run build` for `build_eext.py --check-only --precheck`).

```bash
npm ci --prefix jlc-extension
npm run check --prefix jlc-extension
```

`npm run check` runs ESLint, `tsc --checkJs --noEmit`, Vitest (`vitest run`), `build_eext.py --check-only --precheck`, and `node tools/lint-panel.mjs`.

### 4. Documentation Build (`docs-build`)

Requires Node.js 22.

```bash
npm ci --prefix docs/guide
npm run docs:build --prefix docs/guide
```

## Guardrails

- **Root layout allowlist**: Top-level files and directories are validated by `scripts/check_layout.py` (`ROOT_FILES` and `ROOT_DIRECTORIES`). Do not add untracked or unallowlisted files/directories at the repository root.
- **Version synchronization**: `pyproject.toml` owns the project version. Run `uv run python scripts/check_versions.py` after changing release metadata or public copy (including `.github/workflows/*.yml`).
- **Extension panel sources**: Edit source partials under `jlc-extension/iframe/src/`; do not hand-edit or commit generated `jlc-extension/iframe/index.html`.
- **CI status check**: Pull requests to `main` are gated on the `ci-required` aggregator job in `.github/workflows/ci.yml`.
