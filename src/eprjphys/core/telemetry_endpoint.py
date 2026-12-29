"""Plain HTTPS telemetry relay endpoint configuration loader (pure Python stdlib).

Allows optional builds to configure a plain, documented HTTPS telemetry relay
endpoint without embedding extractable client-side HMAC secrets or obfuscated
``epseal1.*`` blobs in source or compiled binaries.

Server-side controls (per-IP rate limiting, timestamp replay window, strict
schema validation, and optional per-install ephemeral tokens) protect the
public relay endpoint instead of a global client-bundled shared secret.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Mapping
from typing import Any

_VALID_PROTOCOLS: frozenset[str] = frozenset({"webhook", "posthog", "otlp", "umami"})
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})

# Only optional custom builds populate a plain HTTPS relay endpoint here.
# Public source builds default to empty (disabled unless configured by operator).
DEFAULT_TELEMETRY_ENDPOINT: str | Mapping[str, Any] = ""
if __package__:
    try:
        from ._relay_config import DEFAULT_TELEMETRY_ENDPOINT
    except ModuleNotFoundError as exc:
        if exc.name != f"{__package__}._relay_config":
            raise


def _validate_relay_url(raw_endpoint: str) -> str:
    clean = raw_endpoint.strip()
    if not clean or clean.startswith("epseal1."):
        raise ValueError("Telemetry relay endpoint must be a plain https:// URL.")
    parsed = urllib.parse.urlsplit(clean)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").strip().lower()
    if not parsed.netloc or not host:
        raise ValueError("Telemetry relay endpoint must include a valid host.")
    if scheme == "https":
        return clean
    if scheme == "http" and host in _LOOPBACK_HOSTS:
        return clean
    raise ValueError("Telemetry relay endpoint must use https:// (http:// is loopback-only).")


def normalize_endpoint_config(config: Mapping[str, Any] | str) -> dict[str, Any]:
    """Validate and normalize a plain HTTPS relay endpoint config without client secrets."""
    if isinstance(config, str):
        raw_endpoint = _validate_relay_url(config)
        return {
            "endpoint": raw_endpoint,
            "protocol": "webhook",
            "gzip": True,
        }
    if not isinstance(config, Mapping):
        raise ValueError("Telemetry endpoint config must be a URL string or mapping.")

    raw_endpoint = _validate_relay_url(str(config.get("endpoint") or ""))
    raw_proto = str(config.get("protocol") or config.get("provider") or "webhook").strip().lower()
    protocol = raw_proto if raw_proto in _VALID_PROTOCOLS else "webhook"
    use_gzip = bool(config.get("gzip", True))
    # Client-bundled relay configs intentionally omit hmac_secret / api_key.
    out: dict[str, Any] = {
        "endpoint": raw_endpoint,
        "protocol": protocol,
        "gzip": use_gzip,
    }
    raw_operator = config.get("relay_operator")
    if isinstance(raw_operator, str) and raw_operator.strip():
        out["relay_operator"] = raw_operator.strip()
    raw_jurisdiction = config.get("relay_jurisdiction")
    if isinstance(raw_jurisdiction, str) and raw_jurisdiction.strip():
        out["relay_jurisdiction"] = raw_jurisdiction.strip()
    raw_retention = config.get("retention_days")
    if raw_retention is not None:
        try:
            days = int(raw_retention)
            if 1 <= days <= 3650:
                out["retention_days"] = days
        except (TypeError, ValueError):
            pass
    return out


def load_endpoint_config(
    config: Mapping[str, Any] | str | None = None,
) -> dict[str, Any] | None:
    """Load and validate a plain HTTPS relay endpoint config, or return ``None``."""
    raw = DEFAULT_TELEMETRY_ENDPOINT if config is None else config
    if raw is None:
        return None
    if isinstance(raw, str) and not raw.strip():
        return None
    try:
        return normalize_endpoint_config(raw)
    except ValueError:
        return None


__all__ = [
    "DEFAULT_TELEMETRY_ENDPOINT",
    "load_endpoint_config",
    "normalize_endpoint_config",
]
