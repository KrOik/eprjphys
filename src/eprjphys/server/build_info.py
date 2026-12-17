"""Deterministic build-stamp and package build metadata helpers.

Pure Python 3.11+ stdlib module with zero dependency on `eprjphys.mcp`,
`eprjphys.cli`, or scientific packages so it can be safely imported by both
the HTTP bridge server and standalone packaging scripts.
"""

from __future__ import annotations

import importlib.metadata
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

BUILD_STAMP_ENV: str = "EPRJPHYS_BUILD_STAMP"
DIST_SEAL_ENV: str = "EPRJPHYS_DIST_SEAL"
GIT_COMMIT_ENV: str = "EPRJPHYS_GIT_COMMIT"
BUILD_STAMP_FALLBACK: str = "source"
NOGIT_LABEL: str = "nogit"
DEFAULT_VERSION: str = "0.1.0"

# Optional module-level constant overrides (e.g. injected by frozen/release builds).
DEFAULT_BUILD_STAMP: str | None = None
DEFAULT_DISTRIBUTION_SEAL: str | None = None

_GIT_HEX_RE = re.compile(r"^[0-9a-fA-F]{4,40}$")
_PYPROJECT_VERSION_RE = re.compile(r'^\s*version\s*=\s*"([^"]+)"\s*$', re.MULTILINE)


def _default_repo_root() -> Path:
    """Infer repository root from `src/eprjphys/server/build_info.py`."""
    return Path(__file__).resolve().parents[3]


def _resolve_package_version(repo_root: Path | None = None) -> str:
    """Resolve package version without importing heavy top-level modules."""
    try:
        dist_ver = importlib.metadata.version("eprjphys").strip()
        if dist_ver:
            return dist_ver
    except importlib.metadata.PackageNotFoundError:
        pass

    root = Path(repo_root).resolve() if repo_root is not None else _default_repo_root()
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            match = _PYPROJECT_VERSION_RE.search(pyproject.read_text(encoding="utf-8"))
            if match and match.group(1).strip():
                return match.group(1).strip()
        except OSError:
            pass

    return DEFAULT_VERSION


def get_git_short_hash(repo_root: Path | str | None = None) -> str:
    """Return short lowercase git commit hash or `'nogit'` if unavailable."""
    env_commit = os.environ.get(GIT_COMMIT_ENV, "").strip()
    if env_commit and _GIT_HEX_RE.match(env_commit):
        return env_commit[:7].lower()

    cwd = Path(repo_root).resolve() if repo_root is not None else _default_repo_root()
    if not cwd.exists():
        return NOGIT_LABEL

    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(cwd),
            # A live MCP reader owns stdin. Git for Windows may block on that pipe.
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return NOGIT_LABEL

    if proc.returncode != 0:
        return NOGIT_LABEL

    short_hash = proc.stdout.strip()
    if not _GIT_HEX_RE.match(short_hash):
        return NOGIT_LABEL
    return short_hash.lower()


def detect_git_revision(path: Path | str | None = None) -> dict[str, object] | None:
    """Detect real Git branch, short HEAD commit, and dirty flag for ``path``.

    Returns ``None`` if ``path`` is not inside a Git working tree or ``git`` is unavailable.
    """
    target = Path(path).resolve() if path is not None else _default_repo_root()
    cwd = target if target.is_dir() else target.parent
    if not cwd.exists():
        return None

    try:
        sha_proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if sha_proc.returncode != 0:
            return None
        short_commit = sha_proc.stdout.strip().lower()
        if not _GIT_HEX_RE.match(short_commit):
            return None

        branch_proc = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        branch = (branch_proc.stdout.strip() if branch_proc.returncode == 0 else "") or "HEAD"

        dirty = False
        st_proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if st_proc.returncode == 0 and st_proc.stdout.strip():
            dirty = True

        display = f"{branch} @{short_commit}" + ("*" if dirty else "")
        return {
            "branch": branch,
            "short_commit": short_commit,
            "dirty": dirty,
            "display": display,
        }
    except (OSError, subprocess.SubprocessError):
        return None


def compute_build_stamp(
    version: str | None,
    repo_root: Path | str | None = None,
    now_utc: datetime | None = None,
) -> str:
    """Compute `<version>+<gitShortHash|nogit>+<YYYYMMDDHHmm>` UTC build stamp.

    Precedence:
    1. Module constant override `DEFAULT_BUILD_STAMP` (if non-empty).
    2. Environment variable `EPRJPHYS_BUILD_STAMP` (if non-empty).
    3. Computed `<version>+<gitShortHash|nogit>+<YYYYMMDDHHmm>` UTC stamp.
    4. `'source'` fallback when `version` is empty/missing.
    """
    if isinstance(DEFAULT_BUILD_STAMP, str) and DEFAULT_BUILD_STAMP.strip():
        return DEFAULT_BUILD_STAMP.strip()

    env_override = os.environ.get(BUILD_STAMP_ENV, "").strip()
    if env_override:
        return env_override

    clean_version = (version or "").strip()
    if not clean_version:
        return BUILD_STAMP_FALLBACK

    git_short = get_git_short_hash(repo_root=repo_root)

    if now_utc is None:
        dt = datetime.now(UTC)
    elif now_utc.tzinfo is None:
        dt = now_utc.replace(tzinfo=UTC)
    else:
        dt = now_utc.astimezone(UTC)

    timestamp = dt.strftime("%Y%m%d%H%M")
    return f"{clean_version}+{git_short}+{timestamp}"


def get_distribution_seal() -> str | None:
    """Return distribution watermark seal override if configured, else ``None``.

    Precedence:
    1. Module constant override `DEFAULT_DISTRIBUTION_SEAL` (if non-empty).
    2. Environment variable `EPRJPHYS_DIST_SEAL` (if non-empty).
    3. ``None`` when unsealed / source checkout.
    """
    if isinstance(DEFAULT_DISTRIBUTION_SEAL, str) and DEFAULT_DISTRIBUTION_SEAL.strip():
        return DEFAULT_DISTRIBUTION_SEAL.strip()

    env_seal = os.environ.get(DIST_SEAL_ENV, "").strip()
    if env_seal:
        return env_seal

    return None


def get_build_info(
    repo_root: Path | str | None = None,
    now_utc: datetime | None = None,
) -> dict[str, str]:
    """Return structured build metadata (`version`, `build_stamp`, `git_commit`).

    Includes `"distribution_seal"` when a non-empty distribution seal is configured.
    """
    resolved_root = Path(repo_root).resolve() if repo_root is not None else _default_repo_root()
    version = _resolve_package_version(resolved_root)
    git_commit = get_git_short_hash(resolved_root)
    build_stamp = compute_build_stamp(version, repo_root=resolved_root, now_utc=now_utc)
    info: dict[str, str] = {
        "version": version,
        "build_stamp": build_stamp,
        "git_commit": git_commit,
    }
    seal = get_distribution_seal()
    if seal:
        info["distribution_seal"] = seal
    return info


__all__ = [
    "BUILD_STAMP_ENV",
    "BUILD_STAMP_FALLBACK",
    "DEFAULT_BUILD_STAMP",
    "DEFAULT_DISTRIBUTION_SEAL",
    "DEFAULT_VERSION",
    "DIST_SEAL_ENV",
    "GIT_COMMIT_ENV",
    "NOGIT_LABEL",
    "compute_build_stamp",
    "detect_git_revision",
    "get_build_info",
    "get_distribution_seal",
    "get_git_short_hash",
]
