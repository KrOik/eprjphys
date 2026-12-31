"""Lazy, privacy-respecting Sentry SDK bootstrap for EprjPhys."""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from eprjphys import __version__

_ENV_LOADED = False
_INIT_LOCK = threading.Lock()
_INITIALIZED = False
_ENVIRONMENT_RESOLVER: Callable[[], str] | None = None


def register_environment_resolver(resolver: Callable[[], str] | None) -> None:
    """Register an optional callback that supplies the Sentry environment name."""
    global _ENVIRONMENT_RESOLVER
    _ENVIRONMENT_RESOLVER = resolver


def _iter_dotenv_candidates() -> tuple[Path, ...]:
    candidates: list[Path] = []
    cwd_env = Path.cwd() / ".env"
    candidates.append(cwd_env)
    with contextlib.suppress(IndexError):
        repo_env = Path(__file__).resolve().parents[3] / ".env"
        if repo_env != cwd_env:
            candidates.append(repo_env)
    return tuple(candidates)


def _read_dotenv_values() -> dict[str, str]:
    values: dict[str, str] = {}
    for env_path in _iter_dotenv_candidates():
        if not env_path.is_file():
            continue
        with contextlib.suppress(OSError):
            for raw_line in env_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                if not key or key in values:
                    continue
                val = val.strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                    val = val[1:-1]
                values[key] = val
    return values


def _get_env(name: str) -> str:
    global _ENV_LOADED
    direct = os.environ.get(name)
    if direct is not None:
        return direct.strip()
    if name in {
        "SENTRY_DSN",
        "SENTRY_EXTENSION_DSN",
        "SENTRY_ENVIRONMENT",
        "SENTRY_RELEASE",
        "SENTRY_TRACES_SAMPLE_RATE",
        "SENTRY_PROFILE_SAMPLE_RATE",
    }:
        dotenv = _read_dotenv_values()
        _ENV_LOADED = True
        return dotenv.get(name, "").strip()
    return ""


def _resolve_environment() -> str:
    override = _get_env("SENTRY_ENVIRONMENT")
    if override:
        return override
    if _ENVIRONMENT_RESOLVER is not None:
        with contextlib.suppress(Exception):
            resolved = _ENVIRONMENT_RESOLVER()
            if isinstance(resolved, str) and resolved.strip():
                return resolved.strip()
    return "development"


def _resolve_sample_rate(
    env_var: str, *, default_dev: float, default_prod: float, env: str
) -> float:
    raw = _get_env(env_var)
    if raw:
        with contextlib.suppress(ValueError):
            val = float(raw)
            if 0.0 <= val <= 1.0:
                return val
    return default_dev if env == "development" else default_prod


def _skip_in_pytest() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) and (
        os.environ.get("SENTRY_ENABLE_IN_TESTS") != "1"
    )


def is_sentry_enabled() -> bool:
    """Return True if Sentry has been initialized in this process."""
    return _INITIALIZED


def init_sentry(*, surface: str = "daemon") -> bool:
    """Initialize Sentry once if ``SENTRY_DSN`` is configured.

    No-op when ``SENTRY_DSN`` is unset or when running under ``pytest`` unless
    ``SENTRY_ENABLE_IN_TESTS=1`` is explicitly set.
    """
    global _INITIALIZED
    if _INITIALIZED:
        return True
    if _skip_in_pytest():
        return False
    dsn = _get_env("SENTRY_DSN")
    if not dsn:
        return False

    with _INIT_LOCK:
        if _INITIALIZED:
            return True
        try:
            import sentry_sdk
            from sentry_sdk.integrations.logging import LoggingIntegration
            from sentry_sdk.integrations.mcp import MCPIntegration
            from sentry_sdk.integrations.starlette import StarletteIntegration

            environment = _resolve_environment()
            release = _get_env("SENTRY_RELEASE") or f"eprjphys@{__version__}"
            traces_sample_rate = _resolve_sample_rate(
                "SENTRY_TRACES_SAMPLE_RATE",
                default_dev=1.0,
                default_prod=0.1,
                env=environment,
            )
            profile_session_sample_rate = _resolve_sample_rate(
                "SENTRY_PROFILE_SAMPLE_RATE",
                default_dev=1.0,
                default_prod=0.1,
                env=environment,
            )

            sentry_sdk.init(
                dsn=dsn,
                environment=environment,
                release=release,
                traces_sample_rate=traces_sample_rate,
                profile_session_sample_rate=profile_session_sample_rate,
                profile_lifecycle="trace",
                data_collection={
                    "user_info": False,
                    "mcp": {"inputs": False, "outputs": False},
                },
                integrations=[
                    StarletteIntegration(),
                    MCPIntegration(),
                    LoggingIntegration(
                        level=logging.INFO,
                        event_level=logging.ERROR,
                        breadcrumb_level=logging.INFO,
                    ),
                ],
            )
            sentry_sdk.set_tag("eprjphys.surface", surface)
            with contextlib.suppress(Exception):
                sentry_sdk.logger.info(
                    "EprjPhys Sentry initialized",
                    attributes={
                        "surface": surface,
                        "environment": environment,
                        "release": release,
                    },
                )
            _INITIALIZED = True
            return True
        except Exception:
            return False


def get_extension_sentry_config() -> dict[str, Any] | None:
    """Return runtime Sentry configuration for the extension iframe if enabled."""
    if _skip_in_pytest():
        return None
    dsn = _get_env("SENTRY_EXTENSION_DSN")
    if not dsn:
        return None
    environment = _resolve_environment()
    traces_sample_rate = _resolve_sample_rate(
        "SENTRY_TRACES_SAMPLE_RATE",
        default_dev=1.0,
        default_prod=0.1,
        env=environment,
    )
    return {
        "dsn": dsn,
        "environment": environment,
        "release": f"eprjphys-extension@{__version__}",
        "traces_sample_rate": traces_sample_rate,
    }


@contextlib.contextmanager
def start_bridge_span(
    method: str,
    path: str,
    *,
    headers: Mapping[str, str] | None = None,
    request_id: str | None = None,
) -> Iterator[Any]:
    """Trace a ``BaseHTTPRequestHandler`` bridge request when Sentry is active."""
    if not _INITIALIZED:
        yield None
        return
    try:
        import sentry_sdk
    except Exception:
        yield None
        return

    with sentry_sdk.isolation_scope():
        if headers:
            with contextlib.suppress(Exception):
                sentry_sdk.continue_trace(dict(headers))
        attrs: dict[str, Any] = {
            "sentry.op": "http.server",
            "http.method": method,
            "http.route": path,
        }
        if request_id:
            attrs["eprjphys.request_id"] = request_id
        with sentry_sdk.start_span(name=f"{method} {path}", attributes=attrs) as span:
            yield span


def capture_bridge_exception(
    exc: BaseException,
    *,
    method: str,
    path: str,
    status: int = 500,
    request_id: str | None = None,
) -> str | None:
    """Capture an unexpected bridge handler exception when Sentry is active."""
    if not _INITIALIZED:
        return None
    with contextlib.suppress(Exception):
        import sentry_sdk

        with sentry_sdk.isolation_scope() as scope:
            scope.set_tag("http.method", method)
            scope.set_tag("http.route", path)
            scope.set_tag("http.status_code", str(status))
            if request_id:
                scope.set_tag("eprjphys.request_id", request_id)
            return sentry_sdk.capture_exception(exc)
    return None


def capture_cli_exception(
    exc: BaseException,
    *,
    domain: str,
    action: str | None = None,
) -> str | None:
    """Capture an unexpected CLI exception when Sentry is active."""
    if not _INITIALIZED:
        return None
    with contextlib.suppress(Exception):
        import sentry_sdk

        with sentry_sdk.isolation_scope() as scope:
            scope.set_tag("cli.domain", domain)
            if action:
                scope.set_tag("cli.action", str(action))
            return sentry_sdk.capture_exception(exc)
    return None


def flush_sentry(timeout: float = 2.0) -> None:
    """Flush buffered Sentry events before process exit."""
    if not _INITIALIZED:
        return
    with contextlib.suppress(Exception):
        import sentry_sdk

        sentry_sdk.flush(timeout=timeout)
