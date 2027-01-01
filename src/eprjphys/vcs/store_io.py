"""Atomic I/O, ref validation, directory ZIP packing, and streaming JSONL helpers for VCS store."""

from __future__ import annotations

import io
import os
import re
import tempfile
import time
import zipfile
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from eprjphys.core.atomic_io import atomic_write_bytes, atomic_write_json
from eprjphys.core.zip_guard import (
    ZipByteBudget,
    check_zip_archive_metadata,
    iter_guarded_zip_chunks,
    validate_zip_member,
)
from eprjphys.vcs.store_errors import IntegrityError, VcsError

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_HEX_PREFIX_RE = re.compile(r"^[0-9a-f]{6,64}$")
_INVALID_REF_CHARS_RE = re.compile(r"[\x00-\x20\x7f~^:?*\[\\<>\"|]")
_VALID_CHECK_STATUSES: frozenset[str] = frozenset(
    {"pass", "warn", "fail", "error", "skipped", "pending"}
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _utc_iso(dt: datetime | None = None) -> str:
    value = _utc_now() if dt is None else dt.astimezone(UTC)
    return value.isoformat().replace("+00:00", "Z")


def _parse_utc(text: str) -> datetime:
    normalized = text.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


_atomic_write_bytes = atomic_write_bytes
_atomic_write_json = atomic_write_json
_validate_zip_member = validate_zip_member


def _validate_ref_name(name: str, *, kind: str = "ref") -> str:
    cleaned = name.strip()
    if not cleaned:
        if kind == "tag":
            raise VcsError("发布版本号不能为空（例如 v1.0.0）。", error_code="VCS_INVALID_REF")
        if kind == "branch":
            raise VcsError(
                "分支名称不能为空（例如 feat/usb-routing）。", error_code="VCS_INVALID_REF"
            )
        raise VcsError(f"{kind} name must be non-empty.", error_code="VCS_INVALID_REF")
    if any(ch.isspace() for ch in cleaned):
        if kind == "tag":
            raise VcsError(
                "发布版本号不能包含空格（例如可填 v1.0.0 或 human-edit）；"
                "如果您想填写修改说明并保存当前板卡，请使用上方的「提交版本 (Commit)」",
                error_code="VCS_INVALID_REF",
            )
        if kind == "branch":
            raise VcsError(
                "分支名称不能包含空格（例如可填 feat/usb-routing）。",
                error_code="VCS_INVALID_REF",
            )
    if (
        cleaned == "@"
        or cleaned.startswith("-")
        or cleaned.startswith("/")
        or cleaned.endswith("/")
        or cleaned.endswith(".")
        or "//" in cleaned
        or ".." in cleaned
        or "@{" in cleaned
        or _INVALID_REF_CHARS_RE.search(cleaned)
    ):
        if kind == "tag":
            raise VcsError(
                f"发布版本号格式无效（{name!r}）："
                "不能以 - 开头，不能包含空格或 ~ ^ : ? * [ \\ < > \" | 等特殊字符，"
                "例如可填 v1.0.0。",
                error_code="VCS_INVALID_REF",
            )
        if kind == "branch":
            raise VcsError(
                f"分支名称格式无效（{name!r}）：不能以 - 开头，"
                "不能包含空格或 ~ ^ : ? * [ \\ < > \" | 等特殊字符。",
                error_code="VCS_INVALID_REF",
            )
        raise VcsError(f"Invalid {kind} name: {name!r}", error_code="VCS_INVALID_REF")
    parts = cleaned.split("/")
    if any(
        not part or part in (".", "..") or part.startswith(".") or part.endswith(".lock")
        for part in parts
    ):
        if kind == "tag":
            raise VcsError(
                f"发布版本号格式无效（{name!r}）：路径分段不能以 . 开头、"
                "以 .lock 结尾或含 . / ..，例如可填 v1.0.0。",
                error_code="VCS_INVALID_REF",
            )
        if kind == "branch":
            raise VcsError(
                f"分支名称格式无效（{name!r}）：路径分段不能以 . 开头、以 .lock 结尾或含 . / ..。",
                error_code="VCS_INVALID_REF",
            )
        raise VcsError(f"Invalid {kind} name: {name!r}", error_code="VCS_INVALID_REF")
    return cleaned


def _safe_subpath(base_dir: Path, rel_path: str) -> Path | None:
    """Resolve *rel_path* strictly inside *base_dir*, returning `None` on traversal."""
    if not rel_path or "\x00" in rel_path or "\\" in rel_path:
        return None
    if Path(rel_path).is_absolute():
        return None
    parts = rel_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    base_resolved = base_dir.resolve()
    candidate = (base_dir / rel_path).resolve()
    if candidate == base_resolved or not candidate.is_relative_to(base_resolved):
        return None
    return candidate


def _check_ref_path_collision(
    base_dir: Path,
    ref_path: Path,
    ref_name: str,
    *,
    kind: str,
) -> None:
    """Reject hierarchical ref collisions (e.g. `feat` vs `feat/sub`)."""
    if ref_path.is_dir():
        raise VcsError(
            f"{kind.capitalize()} {ref_name!r} conflicts with existing hierarchical {kind}s.",
            error_code="VCS_REF_CONFLICT",
        )
    base_resolved = base_dir.resolve()
    cur = ref_path.parent
    while cur != base_resolved and cur != cur.parent:
        if cur.exists() and not cur.is_dir():
            raise VcsError(
                f"{kind.capitalize()} {ref_name!r} conflicts with existing {kind} "
                f"{cur.relative_to(base_resolved).as_posix()!r}.",
                error_code="VCS_REF_CONFLICT",
            )
        cur = cur.parent


def _rename_with_retry(src: Path, dst: Path) -> None:
    for delay in (0.02, 0.05, 0.1, 0.2):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) not in {5, 32}:
                raise
            time.sleep(delay)
    os.replace(src, dst)


def _pack_directory_zip_bytes(dir_path: Path) -> bytes:
    """Pack a directory (e.g. `.eprj3`) into deterministic ZIP bytes for CAS storage."""
    buf = io.BytesIO()
    files: list[Path] = []
    for p in dir_path.rglob("*"):
        if p.is_symlink():
            raise IntegrityError(f"Symlink not allowed in board directory: {p.name!r}")
        if p.is_file():
            files.append(p)
    files.sort(key=lambda p: p.relative_to(dir_path).as_posix())
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in files:
            rel = file_path.relative_to(dir_path).as_posix()
            _validate_zip_member(rel)
            info = zipfile.ZipInfo(rel, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, file_path.read_bytes())
    return buf.getvalue()


def _unpack_directory_zip_bytes(data: bytes, output_dir: Path) -> int:
    """Safely unpack deterministic directory ZIP bytes into *output_dir*."""
    output_dir.mkdir(parents=True, exist_ok=True)
    root_resolved = output_dir.resolve()
    total_bytes = 0
    budget = ZipByteBudget()
    with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
        entries: list[tuple[zipfile.ZipInfo, Path]] = []
        for info in zf.infolist():
            _validate_zip_member(info.filename)
            if info.is_dir():
                continue
            dest = (output_dir / info.filename).resolve()
            if not dest.is_relative_to(root_resolved):
                raise IntegrityError(f"Unsafe archive extraction path rejected: {info.filename!r}")
            entries.append((info, dest))
        check_zip_archive_metadata(info for info, _ in entries)
        for info, dest in entries:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=dest.parent,
                    prefix=f".{dest.name}.",
                    suffix=".tmp",
                    delete=False,
                ) as fh:
                    tmp_path = Path(fh.name)
                    for chunk in iter_guarded_zip_chunks(zf, info, budget):
                        fh.write(chunk)
                        total_bytes += len(chunk)
                    fh.flush()
                    os.fsync(fh.fileno())
                _rename_with_retry(tmp_path, dest)
            except BaseException:
                if tmp_path is not None:
                    tmp_path.unlink(missing_ok=True)
                raise
    return total_bytes


def _scopes_conflict(scope_a: str, scope_b: str) -> bool:
    a = scope_a.strip().lower() or "board"
    b = scope_b.strip().lower() or "board"
    return a == "board" or b == "board" or a == b


def _validate_waiver(waiver: dict[str, Any] | None) -> tuple[bool, str]:
    if not isinstance(waiver, dict):
        return False, "No waiver provided."
    approved_by = str(waiver.get("approved_by") or "").strip()
    reason = str(waiver.get("reason") or "").strip()
    if not approved_by or not reason:
        return False, "Waiver requires non-empty 'approved_by' and 'reason'."
    expires_raw = waiver.get("expires_on")
    if expires_raw is not None and str(expires_raw).strip():
        try:
            exp_date = date.fromisoformat(str(expires_raw).strip())
        except ValueError:
            return (
                False,
                f"Invalid waiver 'expires_on' date: {expires_raw!r} (expected YYYY-MM-DD).",
            )
        if exp_date < _utc_now().date():
            return False, f"Waiver expired on {exp_date.isoformat()}."
    return True, ""


def _iter_jsonl_lines_reverse(path: Path, *, chunk_size: int = 65536) -> Iterator[str]:
    """Stream non-empty lines from *path* in reverse (newest-first) without loading the whole file.

    Splits on ASCII `0x0A` (`\\n`) in raw bytes before UTF-8 decoding, so multi-byte
    characters straddling a chunk boundary are never corrupted. Strips an optional
    UTF-8 BOM on line 1 and stays linear-time on lines longer than *chunk_size*.
    """
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        pos = fh.tell()
        carry_parts: list[bytes] = []
        while pos > 0:
            read_len = min(chunk_size, pos)
            pos -= read_len
            fh.seek(pos)
            chunk = fh.read(read_len)
            if b"\n" not in chunk:
                carry_parts.append(chunk)
                continue
            parts = chunk.split(b"\n")
            tail = parts[-1]
            if carry_parts:
                carry_parts.append(tail)
                tail = b"".join(reversed(carry_parts))
                carry_parts.clear()
            if tail:
                line = tail.decode("utf-8", errors="replace").strip()
                if line:
                    yield line
            for raw in reversed(parts[1:-1]):
                if raw:
                    line = raw.decode("utf-8", errors="replace").strip()
                    if line:
                        yield line
            if parts[0]:
                carry_parts.append(parts[0])
        if carry_parts:
            first_raw = b"".join(reversed(carry_parts))
            line = first_raw.decode("utf-8-sig", errors="replace").strip()
            if line:
                yield line


__all__ = [
    "_HEX_PREFIX_RE",
    "_INVALID_REF_CHARS_RE",
    "_SHA256_RE",
    "_VALID_CHECK_STATUSES",
    "_atomic_write_bytes",
    "_atomic_write_json",
    "_check_ref_path_collision",
    "_iter_jsonl_lines_reverse",
    "_pack_directory_zip_bytes",
    "_parse_utc",
    "_rename_with_retry",
    "_safe_subpath",
    "_scopes_conflict",
    "_unpack_directory_zip_bytes",
    "_utc_iso",
    "_utc_now",
    "_validate_ref_name",
    "_validate_waiver",
]
