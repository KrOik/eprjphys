"""Schema version constants and structured exception hierarchy for Hardware VCS."""

from __future__ import annotations

from pathlib import Path
from typing import Any

REPO_SCHEMA_VERSION: str = "eprjphys/vcs-repo/v1"
LOCKS_SCHEMA_VERSION: str = "eprjphys/vcs-locks/v1"
EXPERIMENTS_SCHEMA_VERSION: str = "eprjphys/vcs-experiments/v1"
REVIEWS_SCHEMA_VERSION: str = "eprjphys/vcs-reviews/v1"
REVIEW_BUNDLE_SCHEMA_VERSION: str = "eprjphys/vcs-review-bundle/v1"


class VcsError(RuntimeError):
    """Base error raised by Hardware VCS operations."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "VCS_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.details = dict(details) if details is not None else {}


class RepoNotInitializedError(VcsError):
    """Raised when a VCS operation is attempted before `HardwareRepo.init()`."""

    def __init__(self, root_dir: Path) -> None:
        super().__init__(
            f"Hardware VCS repository is not initialized at {root_dir.name!r} (.eprjphys missing).",
            error_code="VCS_NOT_INITIALIZED",
        )


class RefNotFoundError(VcsError):
    """Raised when a commit, branch, tag, or HEAD ref cannot be resolved."""

    def __init__(self, ref: str, detail: str = "") -> None:
        msg = f"Reference not found: {ref!r}" + (f" ({detail})" if detail else "")
        super().__init__(msg, error_code="VCS_REF_NOT_FOUND", details={"ref": ref})


class IntegrityError(VcsError):
    """Raised when a CAS blob or restored board file fails SHA-256 verification."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, error_code="VCS_INTEGRITY_ERROR", details=details)


class LockConflictError(VcsError):
    """Raised when an SVN-style lock lease blocks a write, acquire, or release."""

    def __init__(
        self,
        message: str,
        *,
        lock: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            error_code="VCS_LOCK_CONFLICT",
            details={"lock": dict(lock)} if lock is not None else None,
        )
        self.lock = dict(lock) if lock is not None else None


class StaleBaseError(VcsError):
    """Raised when the base SHA-256 has drifted from HEAD or the lock's recorded base."""

    def __init__(
        self,
        message: str,
        *,
        expected_sha256: str | None = None,
        actual_sha256: str | None = None,
    ) -> None:
        super().__init__(
            message,
            error_code="VCS_STALE_BASE",
            details={
                "expected_sha256": expected_sha256,
                "actual_sha256": actual_sha256,
            },
        )
        self.expected_sha256 = expected_sha256
        self.actual_sha256 = actual_sha256


class TagGateError(VcsError):
    """Raised when creating a protected tag fails required CI/check gates."""

    def __init__(
        self,
        message: str,
        *,
        missing_checks: list[str] | None = None,
        failed_checks: list[str] | None = None,
    ) -> None:
        super().__init__(
            message,
            error_code="VCS_TAG_GATE_FAILED",
            details={
                "missing_checks": list(missing_checks or ()),
                "failed_checks": list(failed_checks or ()),
            },
        )
        self.missing_checks = list(missing_checks or ())
        self.failed_checks = list(failed_checks or ())


class ProtectedBranchError(VcsError):
    """Raised when a destructive operation targets a branch protected by `eprjphys.yaml`."""

    def __init__(self, branch: str, pattern: str) -> None:
        super().__init__(
            f"Branch {branch!r} is protected by manifest rule {pattern!r}.",
            error_code="VCS_PROTECTED_BRANCH",
            details={"branch": branch, "pattern": pattern},
        )
        self.branch = branch
        self.pattern = pattern


__all__ = [
    "EXPERIMENTS_SCHEMA_VERSION",
    "LOCKS_SCHEMA_VERSION",
    "REPO_SCHEMA_VERSION",
    "IntegrityError",
    "LockConflictError",
    "ProtectedBranchError",
    "RefNotFoundError",
    "RepoNotInitializedError",
    "StaleBaseError",
    "TagGateError",
    "VcsError",
]
