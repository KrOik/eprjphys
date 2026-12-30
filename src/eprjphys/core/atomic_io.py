"""Atomic file write helpers with fsync and Windows-safe rename retry."""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` atomically via a same-directory temp file + fsync + replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        for delay in (0.02, 0.05, 0.1, 0.2):
            try:
                os.replace(tmp_path, path)
                return
            except OSError as exc:
                if getattr(exc, "winerror", None) not in {5, 32}:
                    raise
                time.sleep(delay)
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, payload: Any) -> None:
    """Serialize ``payload`` as deterministic UTF-8 JSON and write atomically to ``path``."""
    text = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    atomic_write_bytes(path, text.encode("utf-8"))


__all__ = [
    "atomic_write_bytes",
    "atomic_write_json",
]
