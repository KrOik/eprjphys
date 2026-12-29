"""Automated checks verifying removal of US PostHog web tracking and presence of Privacy Policy links."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_checker():
    script_path = REPO_ROOT / "scripts" / "check_web_privacy.py"
    spec = importlib.util.spec_from_file_location("check_web_privacy", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_web_privacy_source_guardrails() -> None:
    checker = _load_checker()
    errors = checker.check_source(REPO_ROOT)
    assert errors == [], "Web privacy guardrails failed:\n" + "\n".join(errors)


def test_web_privacy_dist_when_built() -> None:
    dist_dir = REPO_ROOT / "docs" / "guide" / ".vitepress" / "dist"
    if not dist_dir.is_dir():
        return
    checker = _load_checker()
    errors = checker.check_dist(dist_dir)
    assert errors == [], "Built site privacy guardrails failed:\n" + "\n".join(errors)
