# AGENTS.md

Guidelines for coding agents and contributors working in `eprjphys`.

## Python Environment Setup

Install locked development dependencies with `uv`:

```bash
uv sync --locked --extra dev
```

For FEM solver dependencies, add `--extra fem`:

```bash
uv sync --locked --extra dev --extra fem
```

## Required Lint & Format Checks

Ruff rules are configured in `pyproject.toml` (`[tool.ruff]` and `[tool.ruff.lint]`) and enforced in CI (`.github/workflows/ruff.yml`) and `.pre-commit-config.yaml`.

Before committing or opening a pull request, run the exact same checks as CI:

```bash
uv run ruff check src tests scripts
uv run ruff format --check src tests scripts
```

To format Python files locally:

```bash
uv run ruff format src tests scripts
```

Do not disable or ignore configured Ruff rules in `pyproject.toml` to bypass failures.

## Testing

Run the Python test suite with:

```bash
uv run pytest
```

For targeted runs, pass specific test files (for example, `uv run pytest tests/test_thermal_study.py`).

## Git Blame

Bulk formatting commits are listed in `.git-blame-ignore-revs`. To ignore them locally:

```bash
git config blame.ignoreRevsFile .git-blame-ignore-revs
```
