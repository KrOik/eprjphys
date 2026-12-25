"""Translate command payloads and exceptions into process status and stderr JSON.

Unified structured error output for all CLI domains (including daemon commands)
with zero eager imports of YAML, vault crypto, or payload modules on the happy path.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from typing import Any

CONFIG_ERRORS: frozenset[str] = frozenset(
    {
        "INVALID_ARGUMENT",
        "INVALID_ARGUMENTS",
        "INVALID_PARAMS",
        "INVALID_CONFIG",
        "VALIDATION_ERROR",
        "WORKSPACE_MISMATCH",
    }
)
_CONFIG_ERRORS = CONFIG_ERRORS

_VAULT_HINT = (
    "Open the original workspace with its matching local vault key. "
    "If the workspace was moved, restore the matching key from a secure backup."
)


def _is_yaml_error(exc: Exception) -> bool:
    yaml_mod = sys.modules.get("yaml")
    if yaml_mod is not None:
        yaml_err = getattr(yaml_mod, "YAMLError", None)
        if yaml_err is not None and isinstance(exc, yaml_err):
            return True
    return False


def _is_vault_decryption_error(exc: Exception) -> bool:
    vc_mod = sys.modules.get("eprjphys.core.vault_crypto")
    if vc_mod is not None:
        v_err = getattr(vc_mod, "VaultDecryptionError", None)
        if v_err is not None and isinstance(exc, v_err):
            return True
    return type(exc).__name__ == "VaultDecryptionError"


def _dumps_fast(payload: Mapping[str, Any], *, pretty: bool = False) -> str:
    if pretty:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _diagnostic(error: dict[str, Any], *, pretty: bool = False, sanitize: bool = True) -> int:
    code = error.get("error_code")
    if code in {"VCS_VAULT_LOCKED", "VaultDecryptionError"}:
        error.setdefault("recovery_hints", [_VAULT_HINT])
    if sanitize:
        from eprjphys.core.payload import dumps_canonical

        rendered = dumps_canonical(error, pretty=pretty)
    else:
        rendered = _dumps_fast(error, pretty=pretty)
    print(rendered, file=sys.stderr)
    return 2 if code in CONFIG_ERRORS else 1


def format_exception_error(exc: Exception, *, sanitize: bool = True) -> dict[str, Any]:
    """Build a structured error envelope for an unhandled CLI exception."""
    if sanitize:
        from eprjphys.core.payload import error_envelope, sanitize_error_text

        error: dict[str, Any] = error_envelope(exc)
        _clean = sanitize_error_text
    else:
        error = {
            "ok": False,
            "error": str(exc),
            "error_type": type(exc).__name__,
        }
        _clean = str

    code = getattr(exc, "error_code", None) or getattr(exc, "code", None)
    if isinstance(code, str) and code:
        error["error_code"] = code
    elif _is_vault_decryption_error(exc):
        error["error_code"] = "VCS_VAULT_LOCKED"
    elif isinstance(exc, ValueError) or _is_yaml_error(exc):
        error["error_code"] = "INVALID_ARGUMENT"
    if isinstance(exc, ValueError) and "vault key" in str(exc).lower():
        error["recovery_hints"] = [_VAULT_HINT]
    hints = getattr(exc, "recovery_hints", None)
    if hints:
        error["recovery_hints"] = [_clean(str(hint)) for hint in hints]
    return error


def format_result_error(
    result: Mapping[str, Any],
    *,
    failure: str | None = None,
    sanitize: bool = True,
) -> dict[str, Any]:
    """Build a structured error envelope for a failed CLI command result."""
    message = str(result.get("error") or result.get("message") or failure or "Command failed.")
    error_type = str(result.get("error_type") or "CommandError")
    if sanitize:
        from eprjphys.core.payload import error_envelope, sanitize_error_text

        error: dict[str, Any] = error_envelope(message, error_type=error_type)
        _clean = sanitize_error_text
    else:
        error = {
            "ok": False,
            "error": message,
            "error_type": error_type,
        }
        _clean = str

    if code := result.get("error_code"):
        error["error_code"] = str(code)
    if (hints := result.get("recovery_hints")) and isinstance(hints, (list, tuple)):
        error["recovery_hints"] = [_clean(str(hint)) for hint in hints]
    return error


def exception_exit_code(
    exc: Exception,
    *,
    pretty: bool = False,
    sanitize: bool = True,
) -> int:
    """Emit structured exception JSON to stderr and return process exit code (1 or 2)."""
    error = format_exception_error(exc, sanitize=sanitize)
    return _diagnostic(error, pretty=pretty, sanitize=sanitize)


def result_exit_code(
    result: Mapping[str, Any],
    *,
    failure: str | None = None,
    pretty: bool = False,
    sanitize: bool = True,
) -> int:
    """Preserve stdout reports, including older local reports with no ok field."""
    if failure is None and result.get("ok", True) and not result.get("error"):
        return 0
    error = format_result_error(result, failure=failure, sanitize=sanitize)
    return _diagnostic(error, pretty=pretty, sanitize=sanitize)


__all__ = [
    "CONFIG_ERRORS",
    "exception_exit_code",
    "format_exception_error",
    "format_result_error",
    "result_exit_code",
]
