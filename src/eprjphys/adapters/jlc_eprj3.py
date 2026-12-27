"""JLC EDA Pro (.eprj3 / .epro2 / lceda-pro CLI) loading and discovery utilities.

This module owns file selection and the archive guards. Record syntax, contours, stackup,
footprints and board assembly live in the sibling `jlc_*` and `copper_contours` modules;
their helpers stay importable from here for existing callers.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import zipfile
import zlib
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from threading import Lock
from weakref import ReferenceType, ref

from eprjphys.adapters.copper_contours import (
    _classify_net,
    _parse_keyed_id,
    _parse_path_list,
    _rings_to_copper_polygons,
    _tessellate_arc_mm,
    _tessellate_circle_mm,
)
from eprjphys.adapters.format_errors import DamagedArchiveError, describe_error
from eprjphys.adapters.jlc_board_assembly import _assemble_board
from eprjphys.adapters.jlc_board_state import _contains_pcb, _ParsedBoardState
from eprjphys.adapters.jlc_layers import (
    DEFAULT_SOLDER_MASK_EXPANSION_MM,
    DEFAULT_VIA_TENT_EXPANSION_MM,
    _build_layers_and_stackup,
    _parse_board_design_rules,
)
from eprjphys.core.device_fields import display_field
from eprjphys.core.ir import BoardGeometry, BoardOutline

MIN_LCEDA_VERSION: tuple[int, int, int] = (4, 1, 105)

# Zip-bomb guards for streamed `.epro2` / `.zip` archives (checked on metadata AND real bytes).
MAX_ZIP_MEMBER_BYTES: int = 128 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES: int = 256 * 1024 * 1024
MAX_ZIP_COMPRESSION_RATIO: float = 100.0
# Ratio check only applies once a compressed member inflates beyond 64 KiB, so tiny
# highly-repetitive records cannot trigger false positives.
_ZIP_RATIO_MIN_BYTES: int = 64 * 1024
_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_JLC_ARCHIVE_SUFFIXES: frozenset[str] = frozenset({".epro2", ".zip"})
_JLC_STREAM_SUFFIXES: frozenset[str] = frozenset({".epcb2", ".epru"})
_LOADED_BOARD_IDS: OrderedDict[tuple[str, int], tuple[ReferenceType[BoardGeometry], str]] = (
    OrderedDict()
)
_LOADED_BOARD_IDS_LOCK = Lock()


def _board_id_cache_key(path: Path | str, board: BoardGeometry) -> tuple[str, int]:
    try:
        resolved = str(Path(path).resolve())
    except OSError:
        resolved = str(path)
    # Revisions in one archive can have identical titles and terminal counts.
    return resolved, id(board)


def _register_loaded_board_id(path: Path | str, board: BoardGeometry, board_id: str) -> None:
    bid = board_id.strip()
    if not bid:
        return
    key = _board_id_cache_key(path, board)
    with _LOADED_BOARD_IDS_LOCK:
        _LOADED_BOARD_IDS[key] = (ref(board), bid)
        _LOADED_BOARD_IDS.move_to_end(key)
        while len(_LOADED_BOARD_IDS) > 128:
            _LOADED_BOARD_IDS.popitem(last=False)


def lookup_loaded_board_id(path: Path | str | bytes, board: BoardGeometry) -> str | None:
    """Return the JLC PCB `META.board` id cached when `load_jlc_board` loaded *board*."""
    if isinstance(path, bytes):
        return None
    key = _board_id_cache_key(path, board)
    with _LOADED_BOARD_IDS_LOCK:
        entry = _LOADED_BOARD_IDS.get(key)
        return entry[1] if entry and entry[0]() is board else None


def _peek_pcb_board_id(state: _ParsedBoardState) -> str:
    """Peek PCB `META.board` before `_assemble_board` drains `state.records`."""
    from eprjphys.adapters.jlc_records import decode_payload

    meta_items = getattr(state.records.get("META"), "_items", None)
    if not meta_items:
        return ""
    board_id = ""
    for _key, (*_where, raw) in meta_items.items():
        try:
            _, payload = decode_payload(raw)
        except Exception:
            continue
        if isinstance(payload, dict):
            val = str(payload.get("board") or "").strip()
            if val:
                board_id = val
    return board_id


def _snapshot_outline_layer_records(state: _ParsedBoardState) -> list[tuple[str, bytes]]:
    """Keep raw bytes of candidate layer-11 outline records before `_assemble_board` pops them."""
    out: list[tuple[str, bytes]] = []
    for rec_type in ("POLY", "LINE", "ARC"):
        bucket = getattr(state.records.get(rec_type), "_items", None)
        if not bucket:
            continue
        for _key, (*_where, raw) in bucket.items():
            if b"11" in raw or (rec_type == "POLY" and b"BOARD_OUTLINE" in raw):
                out.append((rec_type, raw))
    return out


def _recover_snapped_outline(
    raw_records: list[tuple[str, bytes]],
    *,
    arc_max_chord_error_mm: float,
) -> BoardOutline | None:
    """Recover a board outline when EasyEDA Pro arc/line endpoints differ by 0.15..20 um."""
    import math

    from shapely.geometry import LineString, Polygon
    from shapely.ops import polygonize, snap, unary_union
    from shapely.validation import make_valid

    from eprjphys.adapters.jlc_records import decode_payload
    from eprjphys.core.units import EPCB2_UNIT_MIL, MIL_TO_MM

    unit_mm = EPCB2_UNIT_MIL * MIL_TO_MM
    paths: list[tuple[tuple[float, float], ...]] = []
    for rec_type, raw in raw_records:
        try:
            _, pl = decode_payload(raw)
        except Exception:
            continue
        if not isinstance(pl, dict):
            continue
        layer_id = pl.get("layerId") if "layerId" in pl else pl.get("layer")
        is_board_outline = rec_type == "POLY" and (
            str(pl.get("polyType") or "").upper() == "BOARD_OUTLINE"
        )
        if layer_id != 11 and not is_board_outline:
            continue
        if rec_type == "POLY" and pl.get("path"):
            parsed = _parse_path_list(
                pl["path"], unit_mil=EPCB2_UNIT_MIL, max_chord_error_mm=arc_max_chord_error_mm
            )
            paths.extend(parsed)
        elif rec_type == "LINE":
            try:
                sx = float(pl["startX"]) * unit_mm
                sy = float(pl["startY"]) * unit_mm
                ex = float(pl["endX"]) * unit_mm
                ey = float(pl["endY"]) * unit_mm
                if math.hypot(ex - sx, ey - sy) > 1.0e-9:
                    paths.append(((sx, sy), (ex, ey)))
            except (KeyError, TypeError, ValueError):
                continue
        elif rec_type == "ARC":
            try:
                sx = float(pl["startX"]) * unit_mm
                sy = float(pl["startY"]) * unit_mm
                ex = float(pl["endX"]) * unit_mm
                ey = float(pl["endY"]) * unit_mm
                angle = float(pl.get("angle") or pl.get("arcAngle") or 0.0)
                if math.hypot(ex - sx, ey - sy) <= 1.0e-9:
                    continue
                pts = (
                    (sx, sy),
                    *_tessellate_arc_mm(
                        (sx, sy), (ex, ey), angle, max_chord_error_mm=arc_max_chord_error_mm
                    ),
                )
                if len(pts) >= 2:
                    paths.append(pts)
            except (KeyError, TypeError, ValueError):
                continue

    segs = [LineString(p) for p in paths if len(p) >= 2]
    if not segs:
        return None
    linework = unary_union(segs)
    for tol in (0.001, 0.005, 0.02):
        joined = unary_union(snap(linework, linework, tolerance=tol))
        scored: list[tuple[float, Polygon, tuple[tuple[float, float], ...]]] = []
        for poly in polygonize(joined):
            ring = tuple((float(x), float(y)) for x, y in poly.exterior.coords)
            if len(ring) < 4:
                continue
            cand = poly if poly.is_valid else make_valid(poly)
            area = float(cand.area)
            if area > 1.0e-4:
                scored.append((area, cand, ring))
        if not scored:
            continue
        scored.sort(key=lambda item: item[0], reverse=True)
        ext_area, ext_poly, ext_ring = scored[0]
        ext_c = ext_poly.centroid
        cutouts: list[tuple[tuple[float, float], ...]] = []
        seen_c: list[tuple[float, tuple[float, float]]] = []
        for area, poly, ring in scored[1:]:
            c = poly.centroid
            if (
                abs(area - ext_area) <= 1.0e-4 * max(1.0, ext_area)
                and math.hypot(c.x - ext_c.x, c.y - ext_c.y) <= 1.0e-3
            ):
                continue
            if any(
                abs(area - pa) <= 1.0e-4 * max(1.0, pa)
                and math.hypot(c.x - pc[0], c.y - pc[1]) <= 1.0e-3
                for pa, pc in seen_c
            ):
                continue
            seen_c.append((area, (float(c.x), float(c.y))))
            cutouts.append(ring)
        return BoardOutline(exterior_mm=ext_ring, cutouts_mm=tuple(cutouts))
    return None


@dataclass(frozen=True, slots=True)
class LcedaCliStatus:
    available: bool
    executable: str | None
    version_text: str | None
    meets_minimum: bool
    note: str


def parse_version_tuple(version_text: str) -> tuple[int, int, int] | None:
    """Extract major.minor.patch tuple from CLI version output."""
    match = _VERSION_RE.search(version_text)
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def inspect_lceda_cli(executable: str = "lceda-pro") -> LcedaCliStatus:
    """Check whether `lceda-pro` is installed and satisfies v4.1.105+."""
    resolved = shutil.which(executable)
    if not resolved:
        return LcedaCliStatus(
            available=False,
            executable=None,
            version_text=None,
            meets_minimum=False,
            note="not_found",
        )

    # JLCEDA Pro 4.1.126+ prints version in `--help` and rejects `--version` with UNKNOWN_FLAG.
    parsed: tuple[int, int, int] | None = None
    for flag in ("--help", "--version"):
        try:
            proc = subprocess.run(
                [resolved, flag],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        raw = (proc.stdout or proc.stderr or "").strip()
        if not raw or raw.lstrip().startswith("{"):
            # Never treat a JSON error envelope (e.g. UNKNOWN_FLAG) as version text.
            continue
        parsed = parse_version_tuple(raw)
        if parsed is not None:
            break

    version_str = f"{parsed[0]}.{parsed[1]}.{parsed[2]}" if parsed is not None else None
    meets = parsed is not None and parsed >= MIN_LCEDA_VERSION
    min_str = ".".join(str(x) for x in MIN_LCEDA_VERSION)
    if meets:
        note = "ready"
    elif version_str is not None:
        note = f"below_min_{min_str}"
    else:
        note = "version_unknown"
    return LcedaCliStatus(
        available=True,
        executable=Path(resolved).name,
        version_text=version_str,
        meets_minimum=meets,
        note=note,
    )


def _check_zip_member_metadata(info: zipfile.ZipInfo) -> None:
    """Reject a member whose declared size or compression ratio looks like a zip bomb."""
    if info.file_size > MAX_ZIP_MEMBER_BYTES:
        raise ValueError(
            f"Zip-bomb guard: archive member {info.filename!r} declares {info.file_size} bytes "
            f"(size cap {MAX_ZIP_MEMBER_BYTES} bytes)."
        )
    if (
        info.compress_type != zipfile.ZIP_STORED
        and info.file_size > _ZIP_RATIO_MIN_BYTES
        and info.file_size > MAX_ZIP_COMPRESSION_RATIO * max(info.compress_size, 1)
    ):
        ratio = info.file_size / max(info.compress_size, 1)
        raise ValueError(
            f"Zip-bomb guard: archive member {info.filename!r} compression ratio {ratio:.1f} "
            f"exceeds {MAX_ZIP_COMPRESSION_RATIO:.0f}."
        )


def _check_zip_archive_metadata(members: Iterable[zipfile.ZipInfo]) -> None:
    """Pre-flight check of the members we will actually stream (declared sizes only)."""
    total = 0
    for info in members:
        _check_zip_member_metadata(info)
        total += info.file_size
    if total > MAX_ZIP_TOTAL_BYTES:
        raise ValueError(
            f"Zip-bomb guard: selected archive members declare {total} bytes in total "
            f"(size cap {MAX_ZIP_TOTAL_BYTES} bytes)."
        )


class _ZipByteBudget:
    """Running total of decompressed bytes across every streamed archive member."""

    __slots__ = ("total",)

    def __init__(self) -> None:
        self.total = 0


def _iter_guarded_zip_lines(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    budget: _ZipByteBudget,
    *,
    chunk_size: int = 1 << 20,
) -> Iterator[bytes]:
    """Stream `info` as newline-delimited byte lines, enforcing caps on *actual* bytes.

    ZipInfo metadata is attacker-controlled, so the member cap, archive-wide total cap
    and compression ratio are re-checked against bytes really produced by the decompressor.
    Even a member with no newline at all therefore buffers at most `MAX_ZIP_MEMBER_BYTES`.
    """
    _check_zip_member_metadata(info)
    member_bytes = 0
    pending: list[bytes] = []
    with zf.open(info, "r") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            member_bytes += len(chunk)
            budget.total += len(chunk)
            if member_bytes > MAX_ZIP_MEMBER_BYTES:
                raise ValueError(
                    f"Zip-bomb guard: archive member {info.filename!r} exceeded the "
                    f"{MAX_ZIP_MEMBER_BYTES}-byte size cap while streaming."
                )
            if budget.total > MAX_ZIP_TOTAL_BYTES:
                raise ValueError(
                    f"Zip-bomb guard: archive exceeded the {MAX_ZIP_TOTAL_BYTES}-byte total "
                    "decompressed size cap while streaming."
                )
            if (
                info.compress_type != zipfile.ZIP_STORED
                and member_bytes > _ZIP_RATIO_MIN_BYTES
                and member_bytes > MAX_ZIP_COMPRESSION_RATIO * max(info.compress_size, 1)
            ):
                raise ValueError(
                    f"Zip-bomb guard: archive member {info.filename!r} exceeded compression "
                    f"ratio {MAX_ZIP_COMPRESSION_RATIO:.0f} while streaming."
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


def _validate_zip_member(name: str) -> None:
    """Reject zip-slip / absolute / drive-qualified archive member names."""
    if not name or name.startswith(("/", "\\")) or ":" in name:
        raise ValueError(f"Unsafe archive member path rejected: {name!r}")
    norm = name.replace("\\", "/")
    parts = PurePosixPath(norm).parts
    if any(part == ".." for part in parts):
        raise ValueError(f"Zip-slip archive member path rejected: {name!r}")


def _is_jlc_zip_file(path: Path) -> bool:
    """Return True if `path` is a plain or vault-sealed ZIP archive."""
    if not path.is_file():
        return False
    from eprjphys.core.vault_crypto import board_zip_source

    try:
        return zipfile.is_zipfile(board_zip_source(path))
    except (OSError, ValueError):
        return False


@contextmanager
def _open_archive(path: Path) -> Iterator[zipfile.ZipFile]:
    """Open a plain or vault-sealed archive; report damage by file name."""
    from eprjphys.core.vault_crypto import board_zip_source

    try:
        with zipfile.ZipFile(board_zip_source(path), "r") as zf:
            for info in zf.infolist():
                _validate_zip_member(info.filename)
            yield zf
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError) as exc:
        raise DamagedArchiveError(
            f"{path.name}: {describe_error(exc)}. Export or copy the project again."
        ) from exc


def _resolve_jlc_source(path: Path) -> tuple[Path, bool]:
    """Return the file or folder to read and whether it is an archive."""
    if not path.exists():
        raise FileNotFoundError(f"JLC EDA project path does not exist: {path}")
    if path.is_dir():
        return path, False
    suffix = path.suffix.lower()
    if suffix != ".eprj3":
        return path, suffix in _JLC_ARCHIVE_SUFFIXES
    if _is_jlc_zip_file(path):
        return path, True
    folder = path.parent
    if (
        any((folder / sub).is_dir() for sub in ("sch", "pcb", "SCH", "PCB"))
        or any(folder.glob("*.epcb2"))
        or any(folder.glob("*.epru"))
    ):
        return folder, False
    raise ValueError(
        f"Invalid .eprj3 file '{path.name}': expected a packaged ZIP archive "
        "or a folder-format project index."
    )


class _BoardSource:
    """Read the members of one project into a board state."""

    def __init__(self, path: Path, pcb_member: str | None, pcb_ordinal: int | None) -> None:
        self.path = path
        self.pcb_member = pcb_member
        self.pcb_ordinal = pcb_ordinal
        self.state = _ParsedBoardState()

    def _read_pcb(self, stream: Iterable[bytes], member: str, doc_type: str | None) -> None:
        self.state.ingest_stream(
            stream, default_doc_type=doc_type, pcb_ordinal=self.pcb_ordinal, member=member
        )

    def _require_pcb_section(self, message: str) -> None:
        if not self.state.seen_pcb_dochead:
            raise ValueError(message)

    def _require_pcb_records(self, name: str) -> None:
        if not self.state.seen_pcb_dochead and self.state.valid_pcb_records == 0:
            raise ValueError(f"No valid JLC PCB records found in {name}")

    # -- Project folder ------------------------------------------------------

    def read_folder(self) -> None:
        project = self.path / "project.json"
        if project.is_file():
            self.state.ingest_project_json(project.read_bytes())
        self._read_folder_library("*.edev2", "DEVICE")
        boards = sorted(self.path.rglob("*.epcb2"))
        if boards:
            # Ingest optional footprint files first so PAD_NET resolves exact pad coords.
            self._read_folder_library("*.efoo2", "FOOTPRINT")
            board = self._select_file(boards)
            with board.open("rb") as fh:
                self._read_pcb(fh, board.name, "PCB")
            self._require_pcb_records(board.name)
            return
        projects = sorted(self.path.rglob("*.epru"))
        if not projects:
            raise FileNotFoundError(
                f"No .epcb2 or .epru board file found inside directory: {self.path}"
            )
        board = self._select_file(projects)
        with board.open("rb") as fh:
            self._read_pcb(fh, board.name, None)
        self._require_pcb_section(f"No PCB document section found in {board.name}")

    def _read_folder_library(self, pattern: str, doc_type: str) -> None:
        for file in sorted(self.path.rglob(pattern)):
            with file.open("rb") as fh:
                self.state.ingest_stream(
                    fh, default_doc_type=doc_type, default_fp_uuid=file.stem, member=file.name
                )

    def _select_file(self, files: list[Path]) -> Path:
        if self.pcb_member is not None:
            for file in files:
                if file.relative_to(self.path).as_posix() == self.pcb_member:
                    return file
            raise ValueError("PCB file changed. Refresh the PCB directory.")
        candidates = sorted(files, key=lambda p: p.stat().st_size, reverse=True)
        if len(candidates) == 1 or candidates[0].suffix.lower() != ".epru":
            return candidates[0]
        for candidate in candidates:
            with candidate.open("rb") as stream:
                if _contains_pcb(stream):
                    return candidate
        raise ValueError(f"No PCB document section found in {self.path.name}")

    # -- Archive -------------------------------------------------------------

    def read_archive(self) -> None:
        with _open_archive(self.path) as zf:
            self._read_members(zf, zf.infolist())

    def _read_members(self, zf: zipfile.ZipFile, infos: list[zipfile.ZipInfo]) -> None:
        budget = _ZipByteBudget()

        def lines(info: zipfile.ZipInfo) -> Iterator[bytes]:
            return _iter_guarded_zip_lines(zf, info, budget)

        groups = {}
        for info in infos:
            groups.setdefault(info.filename.rsplit(".", 1)[-1].lower(), []).append(info)

        def named(suffix: str) -> list[zipfile.ZipInfo]:
            return groups.get(suffix[1:], [])

        def read_library(members: list[zipfile.ZipInfo], doc_type: str) -> None:
            for info in members:
                self.state.ingest_stream(
                    lines(info),
                    default_doc_type=doc_type,
                    default_fp_uuid=PurePosixPath(info.filename).stem,
                    member=info.filename,
                )

        for info in infos:
            if PurePosixPath(info.filename).name.lower() == "project.json":
                _check_zip_archive_metadata([info])
                self.state.ingest_project_json(b"\n".join(lines(info)))
        devices, footprints = named(".edev2"), named(".efoo2")
        if devices:
            _check_zip_archive_metadata(devices)
            read_library(devices, "DEVICE")

        boards = named(".epcb2")
        projects = self._project_members(named(".epru"), boards, lines)
        if not projects and not boards:
            raise ValueError(
                f"Archive {self.path.name} contains neither .epru nor .epcb2 board files."
            )
        primary = self._select_member(projects or boards)
        _check_zip_archive_metadata([*footprints, primary])
        read_library(footprints, "FOOTPRINT")
        self._read_pcb(lines(primary), primary.filename, None if projects else "PCB")
        if projects:
            self._require_pcb_section(
                f"No PCB document section found in archive {self.path.name} "
                "(schematic-only export?)."
            )
        else:
            self._require_pcb_records(primary.filename)

    def _project_members(self, projects, boards, lines) -> list[zipfile.ZipInfo]:
        """Limit `.epru` members to the one that holds a PCB, when that is not obvious."""
        if self.pcb_member is not None:
            return [] if self.pcb_member.lower().endswith(".epcb2") else projects
        if not projects or (len(projects) == 1 and not boards):
            return projects
        # An archive can have a larger sheet-only member or an independent
        # .epcb2. Keep discovery and loading consistent without mixing libraries.
        _check_zip_archive_metadata(projects)
        for info in sorted(projects, key=lambda i: i.file_size, reverse=True):
            with closing(lines(info)) as stream:
                if _contains_pcb(stream):
                    return [info]
        if not boards:
            raise ValueError(f"No PCB document section found in archive {self.path.name}")
        return []

    def _select_member(self, members: list[zipfile.ZipInfo]) -> zipfile.ZipInfo:
        if self.pcb_member is None:
            return max(members, key=lambda i: i.file_size)
        choices = [i for i in members if i.filename == self.pcb_member]
        if len(choices) != 1:
            raise ValueError("Missing or ambiguous PCB member. Refresh the PCB directory.")
        return choices[0]

    # -- Single record file --------------------------------------------------

    def read_file(self) -> None:
        name, suffix = self.path.name, self.path.suffix.lower()
        if suffix not in _JLC_STREAM_SUFFIXES:
            raise ValueError(
                f"Unsupported board file format '{suffix or '<none>'}' for {name}; "
                "expected .epro2, .eprj3, .epcb2, .epru, or .kicad_pcb."
            )
        from eprjphys.core.vault_crypto import open_board_stream

        with open_board_stream(self.path) as fh:
            self._read_pcb(fh, name, None if suffix == ".epru" else "PCB")
        if suffix == ".epru":
            self._require_pcb_section(f"No PCB document section found in {name}")
        self._require_pcb_records(name)


@dataclass(frozen=True, slots=True)
class PCBSource:
    """Internal selector. Ordinals are local to a member, never global project IDs."""

    member: str | None
    ordinal: int
    title: str
    components: int | None
    pad_nets: int | None
    kicad: bool = False
    document_uuid: str | None = None
    board_id: str = ""


def _scan_jlc_pcb_stream(
    stream: Iterable[bytes], member: str | None, *, standalone: bool
) -> Iterator[PCBSource]:
    from eprjphys.adapters.jlc_records import (
        RecordReader,
        decode_payload,
        is_tombstone,
        record_place,
    )

    entries: list[dict] = []
    entries_by_uuid: dict[str, dict] = {}
    current: dict | None = None
    if standalone:
        current = {
            "ordinal": 1,
            "title": "",
            "parts": set(),
            "pins": set(),
            "document_uuid": None,
            "board_id": "",
            "untouched_standalone": True,
        }
        entries.append(current)
    reader = RecordReader(stream, member=member or "")
    reader.skip_document = current is None
    for line_no, kind, rec_id, raw in reader:
        if current is not None and kind != "DOCHEAD" and current.get("untouched_standalone"):
            # A bare .epcb2 may contain only tracks or pads before its library.
            current["untouched_standalone"] = False
        if kind == "DOCHEAD":
            _, doc = decode_payload(raw, place=record_place(reader.member, line_no, kind))
            if not isinstance(doc, dict):
                continue
            if doc.get("docType") == "PCB":
                raw_uuid = doc.get("uuid")
                norm_uuid = str(raw_uuid).strip() if raw_uuid is not None else ""
                if norm_uuid and norm_uuid in entries_by_uuid:
                    current = entries_by_uuid[norm_uuid]
                elif (
                    current is not None
                    and current.get("untouched_standalone")
                    and not (
                        current["parts"]
                        or current["pins"]
                        or current["title"]
                        or current["board_id"]
                    )
                ):
                    current["document_uuid"] = raw_uuid
                    current["untouched_standalone"] = False
                    if norm_uuid:
                        entries_by_uuid[norm_uuid] = current
                else:
                    current = {
                        "ordinal": len(entries) + 1,
                        "title": "",
                        "parts": set(),
                        "pins": set(),
                        "document_uuid": raw_uuid,
                        "board_id": "",
                        "untouched_standalone": False,
                    }
                    entries.append(current)
                    if norm_uuid:
                        entries_by_uuid[norm_uuid] = current
            else:
                # A standalone export may start with a library document. Its
                # provisional headerless PCB must not consume ordinal 1.
                if current is not None and current.get("untouched_standalone"):
                    entries.pop()
                current = None
            reader.skip_document = current is None
        elif kind == "META" and current is not None:
            _, meta = decode_payload(raw, place=record_place(reader.member, line_no, kind))
            if isinstance(meta, dict):
                current["untouched_standalone"] = False
                new_title = display_field(str(meta.get("title") or "").strip())
                if new_title:
                    current["title"] = new_title
                new_board = str(meta.get("board") or "").strip()
                if new_board:
                    current["board_id"] = new_board
        elif kind in ("COMPONENT", "PAD_NET") and current is not None:
            current["untouched_standalone"] = False
            bucket = current["parts"] if kind == "COMPONENT" else current["pins"]
            rid = str(rec_id)
            if is_tombstone(raw):
                bucket.discard(rid)
            else:
                bucket.add(rid)
    for entry in entries:
        yield PCBSource(
            member,
            entry["ordinal"],
            entry["title"],
            len(entry["parts"]),
            len(entry["pins"]),
            document_uuid=entry["document_uuid"],
            board_id=entry["board_id"],
        )


def _discover_jlc_pcb_documents(path: Path) -> Iterator[PCBSource]:
    if path.is_dir():
        members = sorted(path.rglob("*.epcb2")) or sorted(path.rglob("*.epru"))
        for member in members:
            with member.open("rb") as stream:
                yield from _scan_jlc_pcb_stream(
                    stream,
                    member.relative_to(path).as_posix(),
                    standalone=member.suffix.lower() == ".epcb2",
                )
        return
    suffix = path.suffix.lower()
    if suffix == ".eprj3" and not _is_jlc_zip_file(path):
        yield from _discover_jlc_pcb_documents(path.parent)
        return
    if suffix in {".epro2", ".zip"} or (suffix == ".eprj3" and _is_jlc_zip_file(path)):
        from eprjphys.core.vault_crypto import board_zip_source

        with zipfile.ZipFile(board_zip_source(path)) as zf:
            infos = zf.infolist()
            groups = {".epru": [], ".epcb2": []}
            for item in infos:
                _validate_zip_member(item.filename)
                suffix_key = ("." + item.filename.rsplit(".", 1)[-1]).lower()
                if suffix_key in groups:
                    groups[suffix_key].append(item)
            budget = _ZipByteBudget()
            for ext, members in groups.items():
                _check_zip_archive_metadata(members)
                found = False
                for item in sorted(members, key=lambda z: z.filename):
                    for doc in _scan_jlc_pcb_stream(
                        _iter_guarded_zip_lines(zf, item, budget),
                        item.filename,
                        standalone=ext == ".epcb2",
                    ):
                        found = True
                        yield doc
                if found:
                    break
    elif suffix in {".epru", ".epcb2"}:
        from eprjphys.core.vault_crypto import open_board_stream

        with open_board_stream(path) as stream:
            yield from _scan_jlc_pcb_stream(stream, None, standalone=suffix == ".epcb2")


def load_jlc_board(
    path: Path | str,
    *,
    arc_max_chord_error_mm: float = 0.05,
    pcb_member: str | None = None,
    pcb_ordinal: int | None = None,
) -> BoardGeometry:
    """Load a JLC EDA Pro `.eprj3` directory, `.epcb2` file, or `.epro2` archive.

    Supports both `.eprj3` folders (containing `.epcb2` and optional `.efoo2`
    footprints) and `.epro2` ZIP archives (streaming `.epru` without extraction).
    All returned coordinates are normalized to right-handed Y-up millimeters.
    """
    target, is_archive = _resolve_jlc_source(Path(path))

    def _load_into(member: str | None, ordinal: int | None) -> _BoardSource:
        src = _BoardSource(target, member, ordinal)
        if target.is_dir():
            src.read_folder()
        elif is_archive:
            src.read_archive()
        else:
            src.read_file()
        return src

    source = _load_into(pcb_member, pcb_ordinal)
    # Multi-PCB projects often put a 0-component mechanical faceplate (e.g. front/back panel
    # with mounting holes and silkscreen) as ordinal 1 ahead of the populated main PCB.
    if (
        pcb_ordinal is None
        and source.state.skipped_pcb_docs > 0
        and not source.state.records["COMPONENT"]
    ):
        docs = [
            d
            for d in _discover_jlc_pcb_documents(target)
            if pcb_member is None or d.member == pcb_member
        ]
        populated = [d for d in docs if (d.components or 0) > 0]
        if populated:
            preferred = next((d for d in populated if d.board_id), populated[0])
            source = _load_into(preferred.member, preferred.ordinal)

    board_id = _peek_pcb_board_id(source.state)
    outline_raw = _snapshot_outline_layer_records(source.state)
    board = _assemble_board(
        source.state, default_name=target.stem, max_chord_error_mm=arc_max_chord_error_mm
    )
    if board.outline is None and outline_raw:
        recovered = _recover_snapped_outline(
            outline_raw, arc_max_chord_error_mm=arc_max_chord_error_mm
        )
        if recovered is not None:
            board.outline = recovered
    if board_id:
        _register_loaded_board_id(target, board, board_id)
        if Path(path) != target:
            _register_loaded_board_id(path, board, board_id)
    return board


__all__ = [
    "DEFAULT_SOLDER_MASK_EXPANSION_MM",
    "DEFAULT_VIA_TENT_EXPANSION_MM",
    "MAX_ZIP_COMPRESSION_RATIO",
    "MAX_ZIP_MEMBER_BYTES",
    "MAX_ZIP_TOTAL_BYTES",
    "MIN_LCEDA_VERSION",
    "LcedaCliStatus",
    "_build_layers_and_stackup",
    "_classify_net",
    "_parse_board_design_rules",
    "_parse_keyed_id",
    "_parse_path_list",
    "_rings_to_copper_polygons",
    "_tessellate_arc_mm",
    "_tessellate_circle_mm",
    "inspect_lceda_cli",
    "load_jlc_board",
    "lookup_loaded_board_id",
    "parse_version_tuple",
]
