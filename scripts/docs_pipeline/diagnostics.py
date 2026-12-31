"""Failure diagnostic bundle writer and retry-failed index manager."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import PipelinePaths


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def _sanitize_segment(value: str, fallback: str) -> str:
    cleaned = value.replace("\\", "/").strip("/")
    if not cleaned or "/" in cleaned or ".." in cleaned:
        raise ValueError(f"Invalid path segment for diagnostics: {value!r}")
    return cleaned or fallback


def write_failure_bundle(
    paths: PipelinePaths,
    run_id: str,
    scene_id: str,
    *,
    page: Any = None,
    action_log: list[dict[str, Any]] | None = None,
    console_errors: list[Any] | None = None,
    page_errors: list[Any] | None = None,
    http_errors: list[Any] | None = None,
    state_diff: dict[str, Any] | None = None,
    trace_path: Path | None = None,
    error_message: str = "",
) -> Path:
    """Persist diagnostic evidence for a failed scene and update ``last_failed.json``."""
    safe_run_id = _sanitize_segment(run_id, "run")
    safe_scene_id = _sanitize_segment(scene_id, "scene")

    bundle_dir = (paths.diagnostics_dir / safe_run_id / safe_scene_id).resolve()
    bundle_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now(tz=UTC).isoformat()
    extra_notes: list[str] = []

    if page is not None:
        failure_png = bundle_dir / "failure.png"
        try:
            page.screenshot(path=str(failure_png))
        except Exception as exc:
            extra_notes.append(f"failure.png capture failed: {exc}")

    _atomic_write_text(
        bundle_dir / "action_log.json",
        json.dumps(action_log or [], ensure_ascii=False, indent=2, default=str) + "\n",
    )

    errors_payload = {
        "console_errors": list(console_errors or []),
        "page_errors": list(page_errors or []),
        "http_errors": list(http_errors or []),
    }
    _atomic_write_text(
        bundle_dir / "console_and_errors.json",
        json.dumps(errors_payload, ensure_ascii=False, indent=2, default=str) + "\n",
    )

    _atomic_write_text(
        bundle_dir / "state_diff.json",
        json.dumps(state_diff or {}, ensure_ascii=False, indent=2, default=str) + "\n",
    )

    if trace_path is not None and trace_path.is_file():
        dst_trace = bundle_dir / "trace.zip"
        if trace_path.resolve() != dst_trace.resolve():
            shutil.copy2(trace_path, dst_trace)

    error_lines = [
        f"run_id: {safe_run_id}",
        f"scene_id: {safe_scene_id}",
        f"timestamp: {timestamp}",
        "",
        error_message or "(no error message recorded)",
    ]
    if extra_notes:
        error_lines.extend(["", "diagnostic_notes:", *extra_notes])
    _atomic_write_text(bundle_dir / "error.txt", "\n".join(error_lines) + "\n")

    # Update last_failed.json (accumulate scenes within the same run_id)
    last_failed_payload: dict[str, Any] = {
        "run_id": safe_run_id,
        "updated_at": timestamp,
        "failed_scene_ids": [],
        "diagnostics": {},
    }
    if paths.last_failed_path.is_file():
        try:
            existing = json.loads(paths.last_failed_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and existing.get("run_id") == safe_run_id:
                existing_ids = existing.get("failed_scene_ids")
                if isinstance(existing_ids, list):
                    last_failed_payload["failed_scene_ids"] = [
                        str(item) for item in existing_ids
                    ]
                existing_diag = existing.get("diagnostics")
                if isinstance(existing_diag, dict):
                    last_failed_payload["diagnostics"] = dict(existing_diag)
        except Exception:
            pass

    if safe_scene_id not in last_failed_payload["failed_scene_ids"]:
        last_failed_payload["failed_scene_ids"].append(safe_scene_id)
    last_failed_payload["diagnostics"][safe_scene_id] = str(bundle_dir)

    _atomic_write_text(
        paths.last_failed_path,
        json.dumps(last_failed_payload, ensure_ascii=False, indent=2) + "\n",
    )

    return bundle_dir
