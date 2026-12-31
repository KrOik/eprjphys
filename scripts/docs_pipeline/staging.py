"""Atomic staging transaction for validated tutorial assets."""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import PipelinePaths


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_rel_path(dest_rel_path: str) -> Path:
    norm = dest_rel_path.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm or norm.startswith("/"):
        raise ValueError(f"Destination path must be repository-relative: {dest_rel_path!r}")
    rel = Path(norm)
    if ".." in rel.parts:
        raise ValueError(f"Path traversal not allowed in destination path: {dest_rel_path!r}")
    return rel


def _atomic_write_from_file(src_path: Path, dest_path: Path) -> None:
    """Atomically write *src_path* bytes into *dest_path* using same-directory temp + replace."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dest_path.name}.",
        suffix=".tmp",
        dir=str(dest_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as dst_fh, src_path.open("rb") as src_fh:
            shutil.copyfileobj(src_fh, dst_fh, length=65536)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())
        os.replace(tmp_path, dest_path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


class StagingTransaction:
    """Manages per-run staging files and atomic, skip-if-unchanged commits."""

    def __init__(self, paths: PipelinePaths, run_id: str) -> None:
        if not run_id or "/" in run_id or "\\" in run_id or ".." in run_id:
            raise ValueError(f"Invalid run_id for staging transaction: {run_id!r}")
        self.paths = paths
        self.run_id = run_id
        self.run_staging_dir = (paths.staging_dir / run_id).resolve()

    def stage_path(self, dest_rel_path: str) -> Path:
        """Return staging path under ``paths.staging_dir / run_id`` and create parent dirs."""
        rel = _normalize_rel_path(dest_rel_path)
        target = (self.run_staging_dir / rel).resolve()
        if not target.is_relative_to(self.run_staging_dir):
            raise ValueError(f"Staged path escaped staging root: {dest_rel_path!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def commit_scene_assets(
        self,
        staged_pairs: Sequence[tuple[Path, str]],
    ) -> list[dict[str, Any]]:
        """Verify all staged files and atomically commit only assets whose bytes changed."""
        repo_root_resolved = self.paths.repo_root.resolve()
        validated: list[tuple[Path, Path, str, str, int]] = []

        for staged_path, dest_rel_path in staged_pairs:
            rel = _normalize_rel_path(dest_rel_path)
            dest_path = (repo_root_resolved / rel).resolve()
            if not dest_path.is_relative_to(repo_root_resolved):
                raise ValueError(
                    f"Destination path escaped repository root: {dest_rel_path!r}"
                )
            if not staged_path.is_file():
                raise FileNotFoundError(f"Staged asset does not exist: {staged_path}")
            size_bytes = staged_path.stat().st_size
            if size_bytes <= 0:
                raise ValueError(f"Staged asset is empty: {staged_path}")
            staged_sha = _sha256_file(staged_path)
            validated.append(
                (staged_path, dest_path, rel.as_posix(), staged_sha, size_bytes)
            )

        results: list[dict[str, Any]] = []
        for staged_path, dest_path, rel_posix, staged_sha, size_bytes in validated:
            if dest_path.is_file():
                existing_sha = _sha256_file(dest_path)
                if existing_sha == staged_sha:
                    results.append(
                        {
                            "dest_rel_path": rel_posix,
                            "dest_path": str(dest_path),
                            "status": "unchanged_skipped",
                            "sha256": staged_sha,
                            "bytes": size_bytes,
                        }
                    )
                    continue
                status = "updated"
            else:
                status = "created"

            _atomic_write_from_file(staged_path, dest_path)
            results.append(
                {
                    "dest_rel_path": rel_posix,
                    "dest_path": str(dest_path),
                    "status": status,
                    "sha256": staged_sha,
                    "bytes": size_bytes,
                }
            )

        return results

    def cleanup(self) -> None:
        """Remove this transaction's temporary staging directory if present."""
        if self.run_staging_dir.exists():
            shutil.rmtree(self.run_staging_dir, ignore_errors=True)
