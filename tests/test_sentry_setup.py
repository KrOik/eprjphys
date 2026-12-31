"""Unit tests for lazy, privacy-respecting Sentry setup."""

from __future__ import annotations

import pytest

from eprjphys.core import sentry_setup
from eprjphys.server.bridge.common import _CORS_ALLOW_HEADERS


def test_cors_allow_headers_include_sentry_tracing() -> None:
    headers = {h.strip().lower() for h in _CORS_ALLOW_HEADERS.split(",")}
    assert "sentry-trace" in headers
    assert "baggage" in headers


def test_init_sentry_skips_in_pytest_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sentry_setup, "_INITIALIZED", False)
    monkeypatch.setenv("SENTRY_DSN", "https://00000000000000000000000000000000@o1.ingest.us.sentry.io/1")
    monkeypatch.delenv("SENTRY_ENABLE_IN_TESTS", raising=False)
    assert sentry_setup.init_sentry(surface="test") is False
    assert sentry_setup.is_sentry_enabled() is False


def test_init_sentry_noop_without_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sentry_setup, "_INITIALIZED", False)
    monkeypatch.setenv("SENTRY_ENABLE_IN_TESTS", "1")
    monkeypatch.setenv("SENTRY_DSN", "")
    assert sentry_setup.init_sentry(surface="test") is False
    assert sentry_setup.is_sentry_enabled() is False


def test_get_extension_sentry_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SENTRY_ENABLE_IN_TESTS", "1")
    monkeypatch.setenv("SENTRY_EXTENSION_DSN", "")
    assert sentry_setup.get_extension_sentry_config() is None

    dsn = "https://11111111111111111111111111111111@o1.ingest.us.sentry.io/2"
    monkeypatch.setenv("SENTRY_EXTENSION_DSN", dsn)
    monkeypatch.setenv("SENTRY_ENVIRONMENT", "development")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "1.0")
    cfg = sentry_setup.get_extension_sentry_config()
    assert cfg is not None
    assert cfg["dsn"] == dsn
    assert cfg["environment"] == "development"
    assert cfg["traces_sample_rate"] == 1.0
    assert cfg["release"].startswith("eprjphys-extension@")
