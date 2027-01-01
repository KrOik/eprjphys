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


def check_zip_member_metadata(
    info: zipfile.ZipInfo,
    *,
    max_member_bytes: int = MAX_ZIP_MEMBER_BYTES,
    max_compression_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
    ratio_min_bytes: int = ZIP_RATIO_MIN_BYTES,
) -> None:
    """Reject a member whose declared size or compression ratio looks like a zip bomb."""
    if info.file_size > max_member_bytes:
        raise ValueError(
            f"Zip-bomb guard: archive member {info.filename!r} declares {info.file_size} bytes "
            f"(size cap {max_member_bytes} bytes)."
        )
    if (
        info.compress_type != zipfile.ZIP_STORED
        and info.file_size > ratio_min_bytes
        and info.file_size > max_compression_ratio * max(info.compress_size, 1)
    ):
        ratio = info.file_size / max(info.compress_size, 1)
        raise ValueError(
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
    member_checker: Callable[[zipfile.ZipInfo], None] | None = None,
) -> None:
    """Pre-flight check of the members we will actually stream (declared sizes only)."""
    total = 0
    for info in members:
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
        raise ValueError(
            f"Zip-bomb guard: selected archive members declare {total} bytes in total "
            f"(size cap {max_total_bytes} bytes)."
        )


class ZipByteBudget:
    """Running total of decompressed bytes across every streamed archive member."""

    __slots__ = ("total",)

    def __init__(self) -> None:
        self.total = 0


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
    member_checker: Callable[[zipfile.ZipInfo], None] | None = None,
) -> Iterator[bytes]:
    """Stream `info` as newline-delimited byte lines, enforcing caps on *actual* bytes.

    ZipInfo metadata is attacker-controlled, so the member cap, archive-wide total cap
    and compression ratio are re-checked against bytes really produced by the decompressor.
    Even a member with no newline at all therefore buffers at most `max_member_bytes`.
    """
    if member_checker is not None:
        member_checker(info)
    else:
        check_zip_member_metadata(
            info,
            max_member_bytes=max_member_bytes,
            max_compression_ratio=max_compression_ratio,
            ratio_min_bytes=ratio_min_bytes,
        )
    member_bytes = 0
    pending: list[bytes] = []
    with zf.open(info, "r") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            member_bytes += len(chunk)
            budget.total += len(chunk)
            if member_bytes > max_member_bytes:
                raise ValueError(
                    f"Zip-bomb guard: archive member {info.filename!r} exceeded the "
                    f"{max_member_bytes}-byte size cap while streaming."
                )
            if budget.total > max_total_bytes:
                raise ValueError(
                    f"Zip-bomb guard: archive exceeded the {max_total_bytes}-byte total "
                    "decompressed size cap while streaming."
                )
            if (
                info.compress_type != zipfile.ZIP_STORED
                and member_bytes > ratio_min_bytes
                and member_bytes > max_compression_ratio * max(info.compress_size, 1)
            ):
                raise ValueError(
                    f"Zip-bomb guard: archive member {info.filename!r} exceeded compression "
                    f"ratio {max_compression_ratio:.0f} while streaming."
                )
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


def read_guarded_zip_member(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    budget: ZipByteBudget,
    *,
    chunk_size: int = 64 * 1024,
    max_member_bytes: int = MAX_ZIP_MEMBER_BYTES,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
    max_compression_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
    ratio_min_bytes: int = ZIP_RATIO_MIN_BYTES,
    member_checker: Callable[[zipfile.ZipInfo], None] | None = None,
) -> bytes:
    """Stream `info` into bytes while enforcing size and ratio caps on *actual* inflated bytes."""
    if member_checker is not None:
        member_checker(info)
    else:
        check_zip_member_metadata(
            info,
            max_member_bytes=max_member_bytes,
            max_compression_ratio=max_compression_ratio,
            ratio_min_bytes=ratio_min_bytes,
        )
    member_bytes = 0
    chunks: list[bytes] = []
    with zf.open(info, "r") as fh:
        while True:
            read_limit = min(chunk_size, max_member_bytes - member_bytes + 1)
            chunk = fh.read(max(read_limit, 1))
            if not chunk:
                break
            member_bytes += len(chunk)
            budget.total += len(chunk)
            if member_bytes > max_member_bytes:
                raise ValueError(
                    f"Zip-bomb guard: archive member {info.filename!r} exceeded the "
                    f"{max_member_bytes}-byte size cap while streaming."
                )
            if budget.total > max_total_bytes:
                raise ValueError(
                    f"Zip-bomb guard: archive exceeded the {max_total_bytes}-byte total "
                    "decompressed size cap while streaming."
                )
            if (
                info.compress_type != zipfile.ZIP_STORED
                and member_bytes > ratio_min_bytes
                and member_bytes > max_compression_ratio * max(info.compress_size, 1)
            ):
                raise ValueError(
                    f"Zip-bomb guard: archive member {info.filename!r} exceeded compression "
                    f"ratio {max_compression_ratio:.0f} while streaming."
                )
            chunks.append(chunk)
    return b"".join(chunks)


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
    "ZipByteBudget",
    "check_zip_archive_metadata",
    "check_zip_member_metadata",
    "iter_guarded_zip_lines",
    "read_guarded_zip_member",
    "validate_zip_member",
]
