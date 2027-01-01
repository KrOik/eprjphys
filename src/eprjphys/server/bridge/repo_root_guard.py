"""Allowed repository root validation shared across HTTP bridge modules."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from eprjphys.services.output_paths import reject_protected_metadata_dirs

from .common import ALLOWED_REPO_ROOTS_ENV, BridgeValidationError
from .workspace import _managed_workspaces_root


def _vcs_allowed_repo_roots(
    extra_roots: Sequence[Path | str] | None = None,
) -> tuple[Path, ...]:
    """Return resolved allowed workspace roots for HTTP bridge VCS/CI operations.

    Always includes ``_managed_workspaces_root()`` plus any explicitly configured
    ``EPRJPHYS_ALLOWED_REPO_ROOTS`` environment entries and server-configured roots.
    Never implicitly falls back to ``Path.cwd()`` or ``/``.
    """
    roots: list[Path] = [_managed_workspaces_root()]
    env_raw = os.environ.get(ALLOWED_REPO_ROOTS_ENV, "")
    if env_raw:
        for item in env_raw.split(os.pathsep):
            cleaned = item.strip()
            if not cleaned:
                continue
            resolved = Path(cleaned).expanduser().resolve()
            if resolved not in roots:
                roots.append(resolved)
    if extra_roots:
        items = (extra_roots,) if isinstance(extra_roots, (str, Path)) else extra_roots
        for item in items:
            cleaned = str(item).strip()
            if not cleaned:
                continue
            resolved = Path(cleaned).expanduser().resolve()
            if resolved not in roots:
                roots.append(resolved)
    return tuple(roots)


def _vcs_validate_repo_root(
    repo_root: str | Path | None,
    *,
    field_name: str = "repo_root",
    context: str = "VCS",
    allowed_roots: Sequence[Path | str] | None = None,
) -> Path:
    """Validate a caller-supplied ``repo_root`` against configured allowed workspace roots."""
    if repo_root is None:
        raise BridgeValidationError(f"{context} '{field_name}' is required.")
    if not isinstance(repo_root, (str, Path)):
        raise BridgeValidationError(f"{context} '{field_name}' must be a non-empty string.")
    cleaned = str(repo_root).strip()
    if not cleaned:
        raise BridgeValidationError(f"{context} '{field_name}' must be a non-empty string.")
    if "\x00" in cleaned:
        raise BridgeValidationError(f"Invalid null byte in {context} '{field_name}'.")

    candidate = Path(cleaned)
    if ".." in candidate.parts or ".." in Path(cleaned.replace("\\", "/")).parts:
        raise BridgeValidationError(
            f"Path traversal ('..') is forbidden in {context} '{field_name}'."
        )

    try:
        resolved = candidate.expanduser().resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise BridgeValidationError(f"Invalid {context} '{field_name}' path.") from exc

    roots = _vcs_allowed_repo_roots(extra_roots=allowed_roots)
    matched_root = next((root for root in roots if resolved.is_relative_to(root)), None)
    if matched_root is None:
        raise BridgeValidationError(
            f"{context} '{field_name}' is outside allowed workspace roots."
        )

    rel_to_root = resolved.relative_to(matched_root)
    try:
        reject_protected_metadata_dirs(rel_to_root, field_name)
    except ValueError as exc:
        raise BridgeValidationError(
            f"{context} '{field_name}' cannot target .git or .eprjphys metadata directories."
        ) from exc

    return resolved
