"""ZIP archive safety guards (zip-bomb caps and zip-slip path validation)."""

from __future__ import annotations

import zipfile
from collections.abc import Callable, Iterable, Iterator
from pathlib import PurePosixPath

# Zip-bomb guards for streamed `.epro2` / `.zip` archives (checked on metadata AND real bytes).
MAX_ZIP_MEMBER_BYTES: int = 128 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES: int = 256 * 1024 * 1024
MAX_ZIP_COMPRESSION_RATIO: float = 100.0
# Ratio check only applies once a compressed member inflates beyond 64 KiB, so tiny
# highly-repetitive records cannot trigger false positives.
ZIP_RATIO_MIN_BYTES: int = 64 * 1024


class ZipBombError(ValueError):
    """Raised when a ZIP archive violates size, member-count, or compression-ratio guards."""


def check_zip_member_metadata(
    info: zipfile.ZipInfo,
    *,
    max_member_bytes: int = MAX_ZIP_MEMBER_BYTES,
    max_compression_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
    ratio_min_bytes: int = ZIP_RATIO_MIN_BYTES,
) -> None:
    """Reject a member whose declared size or compression ratio looks like a zip bomb."""
    if info.file_size > max_member_bytes:
        raise ZipBombError(
            f"Zip-bomb guard: archive member {info.filename!r} declares {info.file_size} bytes "
            f"(size cap {max_member_bytes} bytes)."
        )
    if (
        info.compress_type != zipfile.ZIP_STORED
        and info.file_size > ratio_min_bytes
        and info.file_size > max_compression_ratio * max(info.compress_size, 1)
    ):
        ratio = info.file_size / max(info.compress_size, 1)
        raise ZipBombError(
            f"Zip-bomb guard: archive member {info.filename!r} compression ratio {ratio:.1f} "
            f"exceeds {max_compression_ratio:.0f}."
        )


def check_zip_archive_metadata(
    members: Iterable[zipfile.ZipInfo],
    *,
    max_member_bytes: int = MAX_ZIP_MEMBER_BYTES,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
    max_compression_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
    ratio_min_bytes: int = ZIP_RATIO_MIN_BYTES,
    max_members: int | None = None,
    member_checker: Callable[[zipfile.ZipInfo], None] | None = None,
) -> None:
    """Pre-flight check of the members we will actually stream (declared sizes only)."""
    total = 0
    for count, info in enumerate(members, start=1):
        if max_members is not None and count > max_members:
            raise ZipBombError(
                f"Zip-bomb guard: archive exceeds the {max_members}-member cap."
            )
        if member_checker is not None:
            member_checker(info)
        else:
            check_zip_member_metadata(
                info,
                max_member_bytes=max_member_bytes,
                max_compression_ratio=max_compression_ratio,
                ratio_min_bytes=ratio_min_bytes,
            )
        total += info.file_size
    if total > max_total_bytes:
        raise ZipBombError(
            f"Zip-bomb guard: selected archive members declare {total} bytes in total "
            f"(size cap {max_total_bytes} bytes)."
        )


class ZipByteBudget:
    """Running total of decompressed bytes and streamed member count across an archive."""

    __slots__ = ("total", "members")

    def __init__(self) -> None:
        self.total = 0
        self.members = 0


def iter_guarded_zip_chunks(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo | str,
    budget: ZipByteBudget,
    *,
    chunk_size: int = 64 * 1024,
    max_member_bytes: int = MAX_ZIP_MEMBER_BYTES,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
    max_compression_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
    ratio_min_bytes: int = ZIP_RATIO_MIN_BYTES,
    max_members: int | None = None,
    member_checker: Callable[[zipfile.ZipInfo], None] | None = None,
) -> Iterator[bytes]:
    """Stream `info` in bounded binary chunks, enforcing caps on *actual* decompressed bytes.

    ZipInfo metadata is attacker-controlled, so the member cap, archive-wide total cap,
    optional member-count cap, and compression ratio are re-checked against bytes really
    produced by the decompressor.
    """
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    zip_info = zf.getinfo(info) if isinstance(info, str) else info
    budget.members += 1
    if max_members is not None and budget.members > max_members:
        raise ZipBombError(
            f"Zip-bomb guard: archive exceeded the {max_members}-member cap while streaming."
        )
    if member_checker is not None:
        member_checker(zip_info)
    else:
        check_zip_member_metadata(
            zip_info,
            max_member_bytes=max_member_bytes,
            max_compression_ratio=max_compression_ratio,
            ratio_min_bytes=ratio_min_bytes,
        )
    member_bytes = 0
    with zf.open(zip_info, "r") as fh:
        try:
            while True:
                read_limit = min(chunk_size, max_member_bytes - member_bytes + 1)
                chunk = fh.read(max(read_limit, 1))
                if not chunk:
                    break
                member_bytes += len(chunk)
                budget.total += len(chunk)
                if member_bytes > max_member_bytes:
                    raise ZipBombError(
                        f"Zip-bomb guard: archive member {zip_info.filename!r} exceeded the "
                        f"{max_member_bytes}-byte size cap while streaming."
                    )
                if budget.total > max_total_bytes:
                    raise ZipBombError(
                        f"Zip-bomb guard: archive exceeded the {max_total_bytes}-byte total "
                        "decompressed size cap while streaming."
                    )
                if (
                    zip_info.compress_type != zipfile.ZIP_STORED
                    and member_bytes > ratio_min_bytes
                    and member_bytes > max_compression_ratio * max(zip_info.compress_size, 1)
                ):
                    raise ZipBombError(
                        f"Zip-bomb guard: archive member {zip_info.filename!r} exceeded compression "
                        f"ratio {max_compression_ratio:.0f} while streaming."
                    )
                yield chunk
        except zipfile.BadZipFile as exc:
            decomp = getattr(fh, "_decompressor", None)
            if (
                zip_info.compress_type != zipfile.ZIP_STORED
                and decomp is not None
                and getattr(decomp, "eof", True) is False
                and getattr(fh, "_left", None) == 0
            ):
                raise ZipBombError(
                    f"Zip-bomb guard: archive member {zip_info.filename!r} declared size "
                    f"({zip_info.file_size} bytes) is smaller than its compressed stream."
                ) from exc
            raise
        decomp = getattr(fh, "_decompressor", None)
        if (
            zip_info.compress_type != zipfile.ZIP_STORED
            and decomp is not None
            and getattr(decomp, "eof", True) is False
            and getattr(fh, "_left", None) == 0
        ):
            raise ZipBombError(
                f"Zip-bomb guard: archive member {zip_info.filename!r} declared size "
                f"({zip_info.file_size} bytes) is smaller than its compressed stream."
            )


def read_guarded_zip_member(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo | str,
    budget: ZipByteBudget,
    *,
    chunk_size: int = 64 * 1024,
    max_member_bytes: int = MAX_ZIP_MEMBER_BYTES,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
    max_compression_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
    ratio_min_bytes: int = ZIP_RATIO_MIN_BYTES,
    max_members: int | None = None,
    member_checker: Callable[[zipfile.ZipInfo], None] | None = None,
) -> bytes:
    """Read an entire ZIP member into memory while enforcing streaming zip-bomb guards."""
    chunks = list(
        iter_guarded_zip_chunks(
            zf,
            info,
            budget,
            chunk_size=chunk_size,
            max_member_bytes=max_member_bytes,
            max_total_bytes=max_total_bytes,
            max_compression_ratio=max_compression_ratio,
            ratio_min_bytes=ratio_min_bytes,
            max_members=max_members,
            member_checker=member_checker,
        )
    )
    return b"".join(chunks)


def iter_guarded_zip_lines(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    budget: ZipByteBudget,
    *,
    chunk_size: int = 1 << 20,
    max_member_bytes: int = MAX_ZIP_MEMBER_BYTES,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
    max_compression_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
    ratio_min_bytes: int = ZIP_RATIO_MIN_BYTES,
    max_members: int | None = None,
    member_checker: Callable[[zipfile.ZipInfo], None] | None = None,
) -> Iterator[bytes]:
    """Stream `info` as newline-delimited byte lines, enforcing caps on *actual* bytes.

    ZipInfo metadata is attacker-controlled, so the member cap, archive-wide total cap
    and compression ratio are re-checked against bytes really produced by the decompressor.
    Even a member with no newline at all therefore buffers at most `max_member_bytes`.
    """
    pending: list[bytes] = []
    for chunk in iter_guarded_zip_chunks(
        zf,
        info,
        budget,
        chunk_size=chunk_size,
        max_member_bytes=max_member_bytes,
        max_total_bytes=max_total_bytes,
        max_compression_ratio=max_compression_ratio,
        ratio_min_bytes=ratio_min_bytes,
        max_members=max_members,
        member_checker=member_checker,
    ):
        # Split only the new chunk so very long single-line records stay linear-time.
        parts = chunk.split(b"\n")
        if len(parts) == 1:
            pending.append(chunk)
            continue
        pending.append(parts[0])
        yield b"".join(pending)
        yield from parts[1:-1]
        pending = [parts[-1]] if parts[-1] else []
    if pending:
        yield b"".join(pending)


def validate_zip_member(name: str) -> None:
    """Reject zip-slip / absolute / drive-qualified archive member names."""
    if not name or name.startswith(("/", "\\")) or ":" in name:
        raise ValueError(f"Unsafe archive member path rejected: {name!r}")
    norm = name.replace("\\", "/")
    parts = PurePosixPath(norm).parts
    if any(part == ".." for part in parts):
        raise ValueError(f"Zip-slip archive member path rejected: {name!r}")


__all__ = [
    "MAX_ZIP_COMPRESSION_RATIO",
    "MAX_ZIP_MEMBER_BYTES",
    "MAX_ZIP_TOTAL_BYTES",
    "ZIP_RATIO_MIN_BYTES",
    "ZipBombError",
    "ZipByteBudget",
    "check_zip_archive_metadata",
    "check_zip_member_metadata",
    "iter_guarded_zip_chunks",
    "iter_guarded_zip_lines",
    "read_guarded_zip_member",
    "validate_zip_member",
]
