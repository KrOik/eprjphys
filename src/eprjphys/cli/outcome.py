"""Translate command payloads and exceptions into process status and stderr JSON."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from typing import Any

import yaml

from eprjphys.core.payload import dumps_canonical, error_envelope, sanitize_error_text
from eprjphys.core.vault_crypto import VaultDecryptionError

_CONFIG_ERRORS = {
    "INVALID_ARGUMENT",
    "INVALID_ARGUMENTS",
    "INVALID_PARAMS",
    "INVALID_CONFIG",
    "VALIDATION_ERROR",
    "WORKSPACE_MISMATCH",
}
_VAULT_HINT = (
    "Open the original workspace with its matching local vault key. "
    "If the workspace was moved, restore the matching key from a secure backup."
)


def _diagnostic(error: dict[str, Any], *, pretty: bool = False) -> int:
    code = error.get("error_code")
    if code in {"VCS_VAULT_LOCKED", "VaultDecryptionError"}:
        error.setdefault("recovery_hints", [_VAULT_HINT])
    print(dumps_canonical(error, pretty=pretty), file=sys.stderr)
    return 2 if code in _CONFIG_ERRORS else 1


def exception_exit_code(exc: Exception, *, pretty: bool) -> int:
    error = error_envelope(exc)
    code = getattr(exc, "error_code", None) or getattr(exc, "code", None)
    if isinstance(code, str) and code:
        error["error_code"] = code
    elif isinstance(exc, VaultDecryptionError):
        error["error_code"] = "VCS_VAULT_LOCKED"
    elif isinstance(exc, (ValueError, yaml.YAMLError)):
        error["error_code"] = "INVALID_ARGUMENT"
    if isinstance(exc, ValueError) and "vault key" in str(exc).lower():
        error["recovery_hints"] = [_VAULT_HINT]
    hints = getattr(exc, "recovery_hints", None)
    if hints:
        error["recovery_hints"] = [sanitize_error_text(str(hint)) for hint in hints]
    return _diagnostic(error, pretty=pretty)


def result_exit_code(result: Mapping[str, Any], *, failure: str | None = None) -> int:
    """Preserve stdout reports, including older local reports with no ok field."""
    if failure is None and result.get("ok", True) and not result.get("error"):
        return 0
    message = result.get("error") or result.get("message") or failure or "Command failed."
    error = error_envelope(str(message), error_type=str(result.get("error_type") or "CommandError"))
    if code := result.get("error_code"):
        error["error_code"] = str(code)
    if (hints := result.get("recovery_hints")) and isinstance(hints, (list, tuple)):
        error["recovery_hints"] = [sanitize_error_text(str(hint)) for hint in hints]
    return _diagnostic(error)
