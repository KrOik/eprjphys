"""Deterministic build-stamp and package build metadata helpers.

Pure Python 3.11+ stdlib module with zero dependency on `eprjphys.mcp`,
`eprjphys.cli`, or scientific packages so it can be safely imported by both
the HTTP bridge server and standalone packaging scripts.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import os
import re
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

ABI_FINGERPRINT_ENV: str = "EPRJPHYS_ABI_FINGERPRINT"
BUILD_STAMP_ENV: str = "EPRJPHYS_BUILD_STAMP"
DIST_SEAL_ENV: str = "EPRJPHYS_DIST_SEAL"
GIT_COMMIT_ENV: str = "EPRJPHYS_GIT_COMMIT"
BUILD_STAMP_FALLBACK: str = "source"
NOGIT_LABEL: str = "nogit"
DEFAULT_VERSION: str = "0+unknown"

# Only packaged wheels have generated distribution metadata. This module can
# also be loaded directly via importlib by the extension builder.
DEFAULT_BUILD_STAMP: str | None = None
DEFAULT_DISTRIBUTION_SEAL: str | None = None
for _dist_path in (
    Path(__file__).resolve().with_name("_distribution.py"),
    Path(__file__).resolve().parents[1] / "server" / "_distribution.py",
):
    if _dist_path.is_file():
        _dist_spec = importlib.util.spec_from_file_location("_eprjphys_dist_meta", _dist_path)
        if _dist_spec is not None and _dist_spec.loader is not None:
            _dist = importlib.util.module_from_spec(_dist_spec)
            _dist_spec.loader.exec_module(_dist)
            DEFAULT_BUILD_STAMP = _dist.DEFAULT_BUILD_STAMP
            DEFAULT_DISTRIBUTION_SEAL = _dist.DEFAULT_DISTRIBUTION_SEAL
            break

_GIT_HEX_RE = re.compile(r"^[0-9a-fA-F]{4,64}$")


def _default_repo_root() -> Path:
    """Infer repository root from `src/eprjphys/server/build_info.py`."""
    here = Path(__file__).resolve()
    return here.parents[3] if len(here.parents) > 3 else here.parents[-1]


def _read_pyproject_version(root: Path) -> str | None:
    """Read `[project].version` from `root / pyproject.toml` when it belongs to `eprjphys`."""
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return None
    try:
        with pyproject.open("rb") as stream:
            info = tomllib.load(stream).get("project", {})
    except (OSError, tomllib.TOMLDecodeError):
        return None
    if not isinstance(info, dict) or info.get("name") != "eprjphys":
        return None
    ver = str(info.get("version") or "").strip()
    return ver or None


def _is_source_checkout() -> bool:
    """Return True when this module is loaded from a `src/eprjphys/...` source checkout."""
    here = Path(__file__).resolve()
    return len(here.parents) >= 3 and here.parents[2].name == "src"


def _resolve_package_version(repo_root: Path | None = None) -> str:
    """Resolve package version deterministically without importing heavy top-level modules.

    Matches `eprjphys.version.package_version()` precedence regardless of import order:
    1. `pyproject.toml` at an explicitly supplied `repo_root` (if valid for `eprjphys`).
    2. `pyproject.toml` at the source checkout root (when running from `src/eprjphys/`).
    3. Already-loaded `eprjphys.__version__` (for frozen/runtime-injected builds).
    4. Installed package metadata (`importlib.metadata.version("eprjphys")`).
    5. `DEFAULT_VERSION` fallback (`"0+unknown"`).
    """
    if repo_root is not None:
        explicit_ver = _read_pyproject_version(Path(repo_root).resolve())
        if explicit_ver:
            return explicit_ver

    if _is_source_checkout():
        checkout_ver = _read_pyproject_version(_default_repo_root())
        if checkout_ver:
            return checkout_ver

    runtime_version = getattr(sys.modules.get("eprjphys"), "__version__", None)
    if runtime_version:
        return str(runtime_version).strip()

    try:
        dist_ver = importlib.metadata.version("eprjphys").strip()
        if dist_ver:
            return dist_ver
    except importlib.metadata.PackageNotFoundError:
        pass

    return DEFAULT_VERSION


def get_git_short_hash(repo_root: Path | str | None = None) -> str:
    """Return short lowercase git commit hash or `'nogit'` if unavailable."""
    env_commit = os.environ.get(GIT_COMMIT_ENV, "").strip()
    if env_commit and _GIT_HEX_RE.match(env_commit):
        return env_commit[:7].lower()

    cwd = Path(repo_root).resolve() if repo_root is not None else _default_repo_root()
    if not cwd.is_dir():
        return NOGIT_LABEL
    return _git_hash(cwd, subprocess.run, _head_stamp(cwd))


def _head_stamp(cwd):
    for folder in (cwd, *cwd.parents):
        head = folder / ".git" / "HEAD"
        try:
            stat = head.stat()
            marker = head.read_text(encoding="utf-8", errors="replace").strip()
            if marker.startswith("ref: "):
                ref = head.parent / marker[5:]
                if ref.is_file():
                    return stat.st_mtime_ns, ref.stat().st_mtime_ns
            return stat.st_mtime_ns, stat.st_size
        except OSError:
            continue
    return None


@lru_cache(maxsize=32)
def _git_hash(cwd, run, stamp):

    # A transient Git timeout during a cold start must not split client/daemon ABI.
    for attempt in range(2):
        try:
            proc = run(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=str(cwd),
                # A live MCP reader owns stdin. Git for Windows may block on that pipe.
                stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5.0,
                check=False,
            )
        except subprocess.TimeoutExpired:
            if attempt == 0:
                continue
            return NOGIT_LABEL
        except (OSError, subprocess.SubprocessError):
            return NOGIT_LABEL
        break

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
    if not cwd.is_dir():
        return None
    result = _git_status(cwd, subprocess.run, _head_stamp(cwd), int(time.monotonic() / 3))
    return result.copy() if result else None


@lru_cache(maxsize=64)
def _git_status(cwd, run, stamp, period):
    options = dict(cwd=str(cwd), stdin=subprocess.DEVNULL,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                   timeout=5.0, check=False)
    try:
        proc = run(["git", "status", "--porcelain=v2", "--branch"], **options)
        if proc.returncode:
            return None
        lines = proc.stdout.splitlines()
        fields = dict(line[2:].split(" ", 1) for line in lines
                      if line.startswith("# branch.") and " " in line[2:])
        if "branch.oid" in fields:
            short_commit = fields["branch.oid"][:7].lower()
            branch = fields.get("branch.head", "HEAD")
            if branch == "(detached)":
                branch = "HEAD"
        else:
            # Some Git-compatible clients do not emit branch headers.
            short_commit = run(["git", "rev-parse", "--short", "HEAD"], **options).stdout.strip()
            branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], **options).stdout.strip()
        if not _GIT_HEX_RE.fullmatch(short_commit):
            return None
        dirty = any(line and not line.startswith("# ") for line in lines)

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
    *,
    git_short: str | None = None,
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

    if git_short is None:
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
    build_stamp = compute_build_stamp(
        version, repo_root=resolved_root, now_utc=now_utc, git_short=git_commit
    )
    info: dict[str, str] = {
        "version": version,
        "build_stamp": build_stamp,
        "git_commit": git_commit,
    }
    seal = get_distribution_seal()
    if seal:
        info["distribution_seal"] = seal
    return info


def _compute_source_tree_digest(repo_root: Path) -> str:
    """Identify the actual Python/native implementation, independent of installation time."""
    pkg_dir = repo_root / "src" / "eprjphys"
    if not pkg_dir.is_dir():
        candidate = Path(__file__).resolve().parent.parent
        pkg_dir = candidate if candidate.is_dir() else pkg_dir

    hasher = hashlib.sha256()
    if not pkg_dir.is_dir():
        hasher.update(b"missing-pkg-dir")
        return hasher.hexdigest()

    # Two clients may have installed the same wheel at different times. A Git
    # subprocess can also time out independently on either side of the handshake.
    # Keep Git metadata in the displayed build stamp, outside this identity.
    entries = sorted(
        path.relative_to(pkg_dir).as_posix()
        for path in pkg_dir.rglob("*")
        if path.suffix in {".py", ".pyd", ".so"} and "__pycache__" not in path.parts
    )
    for rel in entries:
        try:
            with (pkg_dir / rel).open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").digest()
        except FileNotFoundError:  # Package updated while enumerating files.
            continue
        hasher.update(rel.encode("utf-8") + b"\0" + digest)
    return hasher.hexdigest()


_COMPILED_BUILD_INFO_FALLBACK_LOADER: Callable[[], Any | None] | None = None


def register_compiled_build_info_fallback(loader: Callable[[], Any | None] | None) -> None:
    """Register an optional compatibility loader for legacy compiled build metadata."""
    global _COMPILED_BUILD_INFO_FALLBACK_LOADER
    _COMPILED_BUILD_INFO_FALLBACK_LOADER = loader


def _load_compiled_build_constants() -> dict[str, str] | None:
    """Load optional `eprjphys.core._compiled_build_info` constants baked into compiled wheels."""
    mod: Any | None = None
    try:
        mod = importlib.import_module("eprjphys.core._compiled_build_info")
    except ImportError:
        if _COMPILED_BUILD_INFO_FALLBACK_LOADER is not None:
            mod = _COMPILED_BUILD_INFO_FALLBACK_LOADER()
    if mod is None:
        return None

    wheel_sha = str(getattr(mod, "WHEEL_TREE_SHA256", "") or "").strip()
    git_commit = str(getattr(mod, "GIT_COMMIT", "") or "").strip()
    build_ts = str(getattr(mod, "BUILD_TIMESTAMP_UTC", "") or "").strip()
    if not (wheel_sha or git_commit or build_ts):
        return None
    return {
        "wheel_tree_sha256": wheel_sha,
        "git_commit": git_commit,
        "build_timestamp_utc": build_ts,
    }


def get_abi_fingerprint(
    tool_catalog_hash: str = "",
    *,
    repo_root: Path | str | None = None,
) -> str:
    """Return deterministic build/ABI fingerprint for zero-skew daemon handshake.

    Precedence:
    1. Environment override `EPRJPHYS_ABI_FINGERPRINT` (when non-empty), mixed with
       `tool_catalog_hash` if supplied.
    2. Baked `eprjphys.core._compiled_build_info` constants in protected `.pyd` wheels.
    3. Deterministic SHA-256 of `version + source_content_digest`
       (plus `tool_catalog_hash`) in editable/source mode.
    """
    env_fp = os.environ.get(ABI_FINGERPRINT_ENV, "").strip()
    if env_fp:
        if not tool_catalog_hash:
            return env_fp
        digest = hashlib.sha256(f"{env_fp}|catalog:{tool_catalog_hash}".encode()).hexdigest()
        return f"abi1-{digest[:24]}"

    resolved_root = Path(repo_root).resolve() if repo_root is not None else _default_repo_root()
    compiled_module = sys.modules.get("eprjphys.core._compiled_build_info")
    if compiled_module is None and _COMPILED_BUILD_INFO_FALLBACK_LOADER is not None:
        compiled_module = _COMPILED_BUILD_INFO_FALLBACK_LOADER()
    calculate = _abi if repo_root is None else _abi.__wrapped__
    return calculate(tool_catalog_hash, resolved_root, _load_compiled_build_constants,
                     _compute_source_tree_digest, compiled_module)


@lru_cache(maxsize=32)
def _abi(tool_catalog_hash, resolved_root, load_constants, source_digest, _compiled_module):
    version = _resolve_package_version(resolved_root)
    # Clients communicate over HTTP. Pure Python installs of the same source
    # share a protocol identity across supported Python minor versions.
    compiled = load_constants()
    hasher = hashlib.sha256()
    if compiled is not None:
        hasher.update(b"mode:compiled\n")
        python_abi = (
            f"{sys.implementation.name}-{sys.version_info.major}.{sys.version_info.minor}-"
            f"{sys.platform}"
        )
        hasher.update(f"version:{version}\n".encode())
        hasher.update(f"python_abi:{python_abi}\n".encode())
        hasher.update(f"wheel_sha:{compiled['wheel_tree_sha256']}\n".encode())
        hasher.update(f"git_commit:{compiled['git_commit']}\n".encode())
        hasher.update(f"build_ts:{compiled['build_timestamp_utc']}\n".encode())
    else:
        tree_digest = source_digest(resolved_root)
        hasher.update(b"mode:source\n")
        hasher.update(f"version:{version}\n".encode())
        hasher.update(f"tree_digest:{tree_digest}\n".encode())

    hasher.update(f"catalog:{tool_catalog_hash.strip()}\n".encode())
    return f"abi1-{hasher.hexdigest()[:24]}"


get_abi_fingerprint.cache_clear = _abi.cache_clear
get_git_short_hash.cache_clear = _git_hash.cache_clear
detect_git_revision.cache_clear = _git_status.cache_clear


__all__ = [
    "ABI_FINGERPRINT_ENV",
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
    "get_abi_fingerprint",
    "get_build_info",
    "get_distribution_seal",
    "get_git_short_hash",
    "register_compiled_build_info_fallback",
]
