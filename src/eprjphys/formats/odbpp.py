"""Pure-Python, archive-safe ODB++ parser (`.tgz`, `.tar.gz`, `.zip`, or directory).

Parses ODB++ `matrix/matrix`, `steps/*/profile`, `steps/*/layers/*/features`,
`steps/*/layers/comp_+_*/components`, and `steps/*/eda/data` into normalized
right-handed Y-up millimeter records using only the Python standard library.
"""

from __future__ import annotations

import contextlib
import gzip
import math
import re
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from eprjphys.core.arc_geometry import tessellate_arc_mm
from eprjphys.core.units import MIL_TO_MM
from eprjphys.core.zip_guard import (
    MAX_ZIP_COMPRESSION_RATIO,
    MAX_ZIP_MEMBER_BYTES,
    MAX_ZIP_TOTAL_BYTES,
    ZIP_RATIO_MIN_BYTES,
    ZipByteBudget,
    check_zip_member_metadata,
    validate_zip_member,
)

Point2D = tuple[float, float]

ODBPP_TAR_SUFFIXES: frozenset[str] = frozenset({".tgz", ".tar.gz"})

_INCH_TO_MM: float = 25.4
_SYM_ROUND_RE = re.compile(r"^r([0-9]+(?:\.[0-9]+)?)$", re.I)
_SYM_SQUARE_RE = re.compile(r"^s([0-9]+(?:\.[0-9]+)?)$", re.I)
_SYM_RECT_RE = re.compile(r"^rect([0-9]+(?:\.[0-9]+)?)x([0-9]+(?:\.[0-9]+)?)", re.I)
_SYM_OVAL_RE = re.compile(r"^oval([0-9]+(?:\.[0-9]+)?)x([0-9]+(?:\.[0-9]+)?)", re.I)
_SYM_DONUT_RE = re.compile(r"^donut_r([0-9]+(?:\.[0-9]+)?)x([0-9]+(?:\.[0-9]+)?)$", re.I)


@dataclass(frozen=True, slots=True)
class OdbppMatrixLayer:
    row: int
    name: str
    layer_type: str  # SIGNAL | POWER_GROUND | MIXED | DIELECTRIC | DRILL | SOLDER_MASK | SILK_SCREEN | COMPONENT
    context: str = "BOARD"
    polarity: str = "POSITIVE"
    start_name: str = ""
    end_name: str = ""


@dataclass(frozen=True, slots=True)
class OdbppTrace:
    net: str
    layer: str
    start_mm: Point2D
    end_mm: Point2D
    width_mm: float
    is_arc: bool = False


@dataclass(frozen=True, slots=True)
class OdbppPolygon:
    net: str
    layer: str
    exterior_mm: tuple[Point2D, ...]
    holes_mm: tuple[tuple[Point2D, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class OdbppPad:
    refdes: str
    pin: str
    net: str
    layer: str
    x_mm: float
    y_mm: float
    width_mm: float
    height_mm: float
    drill_mm: float = 0.0
    plated: bool = True


@dataclass(frozen=True, slots=True)
class OdbppVia:
    net: str
    x_mm: float
    y_mm: float
    drill_mm: float
    pad_mm: float
    start_layer: str
    end_layer: str
    plated: bool = True


@dataclass(frozen=True, slots=True)
class OdbppComponent:
    refdes: str
    layer: str
    x_mm: float
    y_mm: float
    angle_deg: float = 0.0
    package_name: str = ""
    part_name: str = ""


@dataclass(slots=True)
class OdbppDocument:
    name: str
    step_name: str = ""
    units: str = "INCH"
    matrix_layers: list[OdbppMatrixLayer] = field(default_factory=list)
    layer_attrs: dict[str, dict[str, str]] = field(default_factory=dict)
    outline_mm: tuple[Point2D, ...] = ()
    cutouts_mm: list[tuple[Point2D, ...]] = field(default_factory=list)
    nets: list[str] = field(default_factory=list)
    traces: list[OdbppTrace] = field(default_factory=list)
    polygons: list[OdbppPolygon] = field(default_factory=list)
    vias: list[OdbppVia] = field(default_factory=list)
    pads: list[OdbppPad] = field(default_factory=list)
    components: list[OdbppComponent] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _has_tar_gz_suffix(path: Path) -> bool:
    low = path.name.lower()
    return low.endswith(".tar.gz") or low.endswith(".tgz")


def _normalize_member_path(name: str) -> str:
    norm = name.replace("\\", "/").lstrip("./")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.rstrip("/")


def _find_odbpp_root_prefix(names: list[str]) -> str | None:
    """Return common ODB++ root prefix ('' or 'subdir/') if `matrix/matrix` & `steps/` exist."""
    normalized = [_normalize_member_path(n) for n in names if n]
    lower_set = {n.lower() for n in normalized}
    if "matrix/matrix" in lower_set and any(n.startswith("steps/") for n in lower_set):
        return ""
    for n in normalized:
        low = n.lower()
        if low.endswith("/matrix/matrix"):
            prefix = n[: -len("matrix/matrix")]
            prefix_low = prefix.lower()
            if any(m.startswith(prefix_low + "steps/") for m in lower_set):
                return prefix
    return None


def is_odbpp_directory(path: Path | str) -> bool:
    """Return True if *path* is an extracted ODB++ directory tree."""
    target = Path(path)
    if not target.is_dir():
        return False
    if (target / "matrix" / "matrix").is_file() and (target / "steps").is_dir():
        return True
    try:
        children = [c for c in target.iterdir() if c.is_dir()]
    except OSError:
        return False
    if len(children) == 1:
        sub = children[0]
        if (sub / "matrix" / "matrix").is_file() and (sub / "steps").is_dir():
            return True
    return False


def is_odbpp_zip(path: Path | str) -> bool:
    """Return True if *path* is a `.zip` archive containing ODB++ `matrix/matrix` and `steps/`."""
    target = Path(path)
    if not target.is_file() or target.suffix.lower() != ".zip":
        return False
    try:
        with zipfile.ZipFile(target, "r") as zf:
            names = zf.namelist()
    except (zipfile.BadZipFile, OSError):
        return False
    return _find_odbpp_root_prefix(names) is not None


def is_odbpp_tar(path: Path | str) -> bool:
    """Return True if *path* is a `.tgz` or `.tar.gz` file."""
    target = Path(path)
    return target.is_file() and _has_tar_gz_suffix(target)


def is_odbpp_path(path: Path | str) -> bool:
    """Return True if *path* is an ODB++ directory, `.tgz`, `.tar.gz`, or ODB++ `.zip`."""
    target = Path(path)
    return is_odbpp_directory(target) or is_odbpp_tar(target) or is_odbpp_zip(target)


# --------------------------------------------------------------------------------------
# Guarded Archive Reader (ZIP, TAR.GZ / TGZ, Directory)
# --------------------------------------------------------------------------------------


class _OdbppTree:
    """In-memory safe view of relevant ODB++ text files loaded under byte-budget guards."""

    __slots__ = ("files", "root_name")

    def __init__(self, files: dict[str, bytes], root_name: str) -> None:
        self.files = files
        self.root_name = root_name

    def get_text(self, rel_path: str) -> str | None:
        key = rel_path.lower().lstrip("/")
        raw = self.files.get(key)
        if raw is None:
            gz = self.files.get(key + ".gz")
            if gz is not None:
                raw = _safe_gunzip(gz, rel_path + ".gz")
        if raw is None:
            return None
        return raw.decode("utf-8", errors="replace")

    def list_prefix(self, prefix: str) -> list[str]:
        low = prefix.lower().lstrip("/")
        return sorted(k for k in self.files if k.startswith(low))


def _safe_gunzip(
    data: bytes,
    label: str,
    *,
    max_member_bytes: int = MAX_ZIP_MEMBER_BYTES,
    max_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    comp_size = max(len(data), 1)
    with gzip.GzipFile(fileobj=_BytesView(data), mode="rb") as gz:
        while True:
            chunk = gz.read(1 << 18)
            if not chunk:
                break
            total += len(chunk)
            if total > max_member_bytes:
                raise ValueError(
                    f"Archive bomb guard: gzipped member {label!r} exceeded {max_member_bytes} bytes."
                )
            if total > ZIP_RATIO_MIN_BYTES and total > max_ratio * comp_size:
                raise ValueError(
                    f"Archive bomb guard: gzipped member {label!r} exceeded compression ratio {max_ratio:.0f}."
                )
            chunks.append(chunk)
    return b"".join(chunks)


class _BytesView:
    """Minimal binary stream wrapper to avoid importing io at module top when unneeded."""

    def __init__(self, data: bytes) -> None:
        import io

        self._buf = io.BytesIO(data)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._buf.seek(offset, whence)

    def tell(self) -> int:
        return self._buf.tell()


def _is_relevant_odbpp_relpath(rel_low: str) -> bool:
    if rel_low in {"matrix/matrix", "misc/info"}:
        return True
    if not rel_low.startswith("steps/"):
        return False
    parts = rel_low.split("/")
    if len(parts) == 3 and parts[2] in {"profile", "profile.gz", "stephdr"}:
        return True
    if len(parts) == 4 and parts[2] == "eda" and parts[3] in {"data", "data.gz"}:
        return True
    return (
        len(parts) == 5
        and parts[2] == "layers"
        and parts[4] in {"features", "features.gz", "attrlist", "components", "components.gz"}
    )


def _read_guarded_zip_bytes(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    budget: ZipByteBudget,
    *,
    max_member_bytes: int = MAX_ZIP_MEMBER_BYTES,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
    max_compression_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
) -> bytes:
    check_zip_member_metadata(
        info,
        max_member_bytes=max_member_bytes,
        max_compression_ratio=max_compression_ratio,
    )
    chunks: list[bytes] = []
    member_bytes = 0
    with zf.open(info, "r") as fh:
        while True:
            chunk = fh.read(1 << 18)
            if not chunk:
                break
            member_bytes += len(chunk)
            budget.total += len(chunk)
            if member_bytes > max_member_bytes:
                raise ValueError(
                    f"Zip-bomb guard: archive member {info.filename!r} exceeded {max_member_bytes} bytes."
                )
            if budget.total > max_total_bytes:
                raise ValueError(
                    f"Zip-bomb guard: archive exceeded {max_total_bytes} total decompressed bytes."
                )
            if (
                info.compress_type != zipfile.ZIP_STORED
                and member_bytes > ZIP_RATIO_MIN_BYTES
                and member_bytes > max_compression_ratio * max(info.compress_size, 1)
            ):
                raise ValueError(
                    f"Zip-bomb guard: archive member {info.filename!r} exceeded compression "
                    f"ratio {max_compression_ratio:.0f}."
                )
            chunks.append(chunk)
    return b"".join(chunks)


def _load_odbpp_zip(
    path: Path,
    *,
    max_member_bytes: int = MAX_ZIP_MEMBER_BYTES,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
    max_compression_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
) -> _OdbppTree:
    budget = ZipByteBudget()
    files: dict[str, bytes] = {}
    with zipfile.ZipFile(path, "r") as zf:
        infos = zf.infolist()
        for info in infos:
            validate_zip_member(info.filename)
        prefix = _find_odbpp_root_prefix([info.filename for info in infos])
        if prefix is None:
            raise ValueError(f"ZIP archive {path.name!r} does not contain ODB++ matrix/matrix and steps/.")
        prefix_low = prefix.lower()
        for info in infos:
            if info.is_dir():
                continue
            norm = _normalize_member_path(info.filename)
            norm_low = norm.lower()
            if prefix_low and not norm_low.startswith(prefix_low):
                continue
            rel_low = norm_low[len(prefix_low) :]
            if not _is_relevant_odbpp_relpath(rel_low):
                continue
            files[rel_low] = _read_guarded_zip_bytes(
                zf,
                info,
                budget,
                max_member_bytes=max_member_bytes,
                max_total_bytes=max_total_bytes,
                max_compression_ratio=max_compression_ratio,
            )
    return _OdbppTree(files, path.stem)


def _load_odbpp_tar(
    path: Path,
    *,
    max_member_bytes: int = MAX_ZIP_MEMBER_BYTES,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
    max_compression_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
) -> _OdbppTree:
    comp_archive_bytes = max(path.stat().st_size, 1)
    budget = ZipByteBudget()
    raw_members: list[tuple[str, bytes]] = []
    all_names: list[str] = []

    try:
        with tarfile.open(path, mode="r:*") as tf:
            for member in tf:
                raw_name = member.name
                if raw_name in {".", "./", ""}:
                    continue
                # Strip leading './' before path-traversal check so standard GNU tar archives work.
                check_name = raw_name[2:] if raw_name.startswith("./") else raw_name
                if check_name:
                    validate_zip_member(check_name)
                if member.issym() or member.islnk() or member.isdev():
                    raise ValueError(f"Unsafe archive link/device member rejected: {raw_name!r}")
                norm = _normalize_member_path(raw_name)
                all_names.append(norm)
                if not member.isfile():
                    continue
                if member.size > max_member_bytes:
                    raise ValueError(
                        f"Tar-bomb guard: archive member {raw_name!r} declares {member.size} bytes "
                        f"(size cap {max_member_bytes} bytes)."
                    )
                extracted = tf.extractfile(member)
                if extracted is None:
                    continue
                chunks: list[bytes] = []
                member_bytes = 0
                with extracted:
                    while True:
                        chunk = extracted.read(1 << 18)
                        if not chunk:
                            break
                        member_bytes += len(chunk)
                        budget.total += len(chunk)
                        if member_bytes > max_member_bytes:
                            raise ValueError(
                                f"Tar-bomb guard: archive member {raw_name!r} exceeded {max_member_bytes} bytes."
                            )
                        if budget.total > max_total_bytes:
                            raise ValueError(
                                f"Tar-bomb guard: archive exceeded {max_total_bytes} total decompressed bytes."
                            )
                        if (
                            budget.total > ZIP_RATIO_MIN_BYTES
                            and budget.total > max_compression_ratio * comp_archive_bytes
                        ):
                            raise ValueError(
                                f"Tar-bomb guard: archive exceeded compression ratio {max_compression_ratio:.0f}."
                            )
                        chunks.append(chunk)
                raw_members.append((norm.lower(), b"".join(chunks)))
    except (tarfile.TarError, OSError) as exc:
        raise ValueError(f"Invalid ODB++ tar archive {path.name!r}: {exc}") from exc

    prefix = _find_odbpp_root_prefix(all_names)
    if prefix is None:
        raise ValueError(f"Tar archive {path.name!r} does not contain ODB++ matrix/matrix and steps/.")
    prefix_low = prefix.lower()
    files: dict[str, bytes] = {}
    for norm_low, payload in raw_members:
        if prefix_low and not norm_low.startswith(prefix_low):
            continue
        rel_low = norm_low[len(prefix_low) :]
        if _is_relevant_odbpp_relpath(rel_low):
            files[rel_low] = payload

    stem = path.name[:-7] if path.name.lower().endswith(".tar.gz") else path.stem
    return _OdbppTree(files, stem or "board")


def _load_odbpp_dir(
    path: Path,
    *,
    max_member_bytes: int = MAX_ZIP_MEMBER_BYTES,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
) -> _OdbppTree:
    root = path
    if not (root / "matrix" / "matrix").is_file():
        subdirs = [c for c in root.iterdir() if c.is_dir()]
        if len(subdirs) == 1 and (subdirs[0] / "matrix" / "matrix").is_file():
            root = subdirs[0]
        else:
            raise ValueError(f"Directory {path} does not contain ODB++ matrix/matrix.")

    files: dict[str, bytes] = {}
    total = 0
    for file_path in sorted(root.rglob("*")):
        if not file_path.is_file() or file_path.is_symlink():
            continue
        rel_low = file_path.relative_to(root).as_posix().lower()
        if not _is_relevant_odbpp_relpath(rel_low):
            continue
        size = file_path.stat().st_size
        if size > max_member_bytes or total + size > max_total_bytes:
            raise ValueError(f"ODB++ file {rel_low!r} exceeds size cap.")
        total += size
        files[rel_low] = file_path.read_bytes()
    return _OdbppTree(files, path.name)


# --------------------------------------------------------------------------------------
# ODB++ Text Section Parsers
# --------------------------------------------------------------------------------------


def _parse_matrix(text: str) -> tuple[list[str], list[OdbppMatrixLayer]]:
    steps: list[str] = []
    layers: list[OdbppMatrixLayer] = []
    block_kind: str | None = None
    block_kv: dict[str, str] = {}

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.upper().startswith("STEP") and "{" in line:
            block_kind = "STEP"
            block_kv = {}
            continue
        if line.upper().startswith("LAYER") and "{" in line:
            block_kind = "LAYER"
            block_kv = {}
            continue
        if line == "}":
            if block_kind == "STEP":
                sname = block_kv.get("NAME", "").strip()
                if sname:
                    steps.append(sname)
            elif block_kind == "LAYER":
                lname = block_kv.get("NAME", "").strip()
                if lname:
                    try:
                        row = int(block_kv.get("ROW", str(len(layers) + 1)))
                    except ValueError:
                        row = len(layers) + 1
                    layers.append(
                        OdbppMatrixLayer(
                            row=row,
                            name=lname,
                            layer_type=block_kv.get("TYPE", "SIGNAL").strip().upper(),
                            context=block_kv.get("CONTEXT", "BOARD").strip().upper(),
                            polarity=block_kv.get("POLARITY", "POSITIVE").strip().upper(),
                            start_name=block_kv.get("START_NAME", "").strip(),
                            end_name=block_kv.get("END_NAME", "").strip(),
                        )
                    )
            block_kind = None
            block_kv = {}
            continue
        if block_kind is not None and "=" in line:
            k, v = line.split("=", 1)
            block_kv[k.strip().upper()] = v.strip()

    layers.sort(key=lambda item: item.row)
    return steps, layers


def _parse_kv_file(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip().upper()] = v.strip()
    return out


def _unit_scale(unit_str: str) -> float:
    return 1.0 if unit_str.strip().upper() == "MM" else _INCH_TO_MM


def _symbol_dims_mm(sym: str, units: str) -> tuple[float, float]:
    """Decode ODB++ standard symbol (`r10`, `s20`, `rect40x20`, `oval50x25`) to `(w_mm, h_mm)`.

    Per ODB++ spec, standard symbol dimensions are in mils when `UNITS=INCH`
    and in microns when `UNITS=MM`.
    """
    sym_scale = 1.0e-3 if units.upper() == "MM" else MIL_TO_MM
    m = _SYM_ROUND_RE.match(sym)
    if m:
        d = float(m.group(1)) * sym_scale
        return (d, d)
    m = _SYM_SQUARE_RE.match(sym)
    if m:
        s = float(m.group(1)) * sym_scale
        return (s, s)
    m = _SYM_RECT_RE.match(sym)
    if m:
        return (float(m.group(1)) * sym_scale, float(m.group(2)) * sym_scale)
    m = _SYM_OVAL_RE.match(sym)
    if m:
        return (float(m.group(1)) * sym_scale, float(m.group(2)) * sym_scale)
    m = _SYM_DONUT_RE.match(sym)
    if m:
        d = float(m.group(1)) * sym_scale
        return (d, d)
    return (0.2, 0.2)


def _close_ring(pts: list[Point2D]) -> tuple[Point2D, ...]:
    if len(pts) < 3:
        return ()
    cleaned: list[Point2D] = [pts[0]]
    for pt in pts[1:]:
        if math.hypot(pt[0] - cleaned[-1][0], pt[1] - cleaned[-1][1]) > 1.0e-7:
            cleaned.append(pt)
    if len(cleaned) < 3:
        return ()
    if math.hypot(cleaned[-1][0] - cleaned[0][0], cleaned[-1][1] - cleaned[0][1]) > 1.0e-7:
        cleaned.append(cleaned[0])
    return tuple(cleaned) if len(cleaned) >= 4 else ()


def _tessellate_odb_arc(start: Point2D, end: Point2D, center: Point2D, cw: bool) -> list[Point2D]:
    r = math.hypot(start[0] - center[0], start[1] - center[1])
    if r < 1.0e-9:
        return [end]
    a1 = math.atan2(start[1] - center[1], start[0] - center[0])
    a2 = math.atan2(end[1] - center[1], end[0] - center[0])
    delta = a2 - a1
    if cw:
        if delta >= 0.0:
            delta -= 2.0 * math.pi
    else:
        if delta <= 0.0:
            delta += 2.0 * math.pi
    sweep_deg = math.degrees(delta)
    if abs(sweep_deg) < 1.0e-4:
        return [end]
    pts = tessellate_arc_mm(start, end, sweep_deg)
    return list(pts[1:]) if len(pts) > 1 else [end]


def _parse_surfaces_from_lines(
    lines: list[str],
    default_units: str,
) -> list[tuple[tuple[Point2D, ...], tuple[tuple[Point2D, ...], ...]]]:
    """Parse ODB++ `S` / `OB` / `OS` / `OC` / `OE` / `SE` surface blocks into (exterior, holes)."""
    units = default_units
    scale = _unit_scale(units)
    results: list[tuple[tuple[Point2D, ...], tuple[tuple[Point2D, ...], ...]]] = []
    in_surface = False
    islands: list[tuple[Point2D, ...]] = []
    holes: list[tuple[Point2D, ...]] = []
    cur_pts: list[Point2D] = []
    cur_is_hole = False

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("U "):
            units = line.split()[1].upper()
            scale = _unit_scale(units)
            continue
        if line.startswith("S "):
            in_surface = True
            islands = []
            holes = []
            continue
        if not in_surface:
            continue
        if line == "SE":
            if islands:
                results.append((islands[0], tuple(holes)))
                for extra in islands[1:]:
                    results.append((extra, ()))
            in_surface = False
            continue
        parts = line.split()
        cmd = parts[0]
        if cmd == "OB" and len(parts) >= 4:
            cur_pts = [(float(parts[1]) * scale, float(parts[2]) * scale)]
            cur_is_hole = parts[3].upper() == "H"
        elif cmd == "OS" and len(parts) >= 3:
            cur_pts.append((float(parts[1]) * scale, float(parts[2]) * scale))
        elif cmd == "OC" and len(parts) >= 6:
            end_pt = (float(parts[1]) * scale, float(parts[2]) * scale)
            c_pt = (float(parts[3]) * scale, float(parts[4]) * scale)
            cw = parts[5].upper() in {"Y", "CW", "1", "TRUE"}
            if cur_pts:
                cur_pts.extend(_tessellate_odb_arc(cur_pts[-1], end_pt, c_pt, cw))
            else:
                cur_pts.append(end_pt)
        elif cmd == "OE":
            ring = _close_ring(cur_pts)
            if ring:
                if cur_is_hole:
                    holes.append(ring)
                else:
                    islands.append(ring)
            cur_pts = []
    return results


def _parse_eda_data(
    text: str,
) -> tuple[list[str], dict[tuple[int, int], str], list[str], dict[int, str]]:
    """Parse `steps/<step>/eda/data` for nets, layer-feature net assignments, and layer names.

    Returns:
        - `nets`: ordered list of net names
        - `fid_to_net`: mapping `(layer_index, feature_index) -> net_name`
        - `eda_layers`: ordered list of `LYR` layer names from `eda/data`
        - `pkg_names`: mapping `pkg_index -> pkg_name`
    """
    nets: list[str] = []
    fid_to_net: dict[tuple[int, int], str] = {}
    eda_layers: list[str] = []
    pkg_names: dict[int, str] = {}
    current_net = ""
    pkg_idx = 0

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        cmd = parts[0]
        if cmd == "LYR" and len(parts) >= 2:
            eda_layers.extend(parts[1:])
        elif cmd == "NET" and len(parts) >= 2:
            current_net = parts[1]
            nets.append(current_net)
        elif cmd == "FID" and len(parts) >= 4 and current_net:
            # FID C <layer_idx> <feature_idx>
            if parts[1].upper() == "C":
                with contextlib.suppress(ValueError):
                    fid_to_net[(int(parts[2]), int(parts[3]))] = current_net
        elif cmd == "PKG" and len(parts) >= 2:
            pkg_names[pkg_idx] = parts[1]
            pkg_idx += 1

    return nets, fid_to_net, eda_layers, pkg_names


def _parse_feature_attrs(
    attr_part: str,
    attr_names: dict[int, str],
    attr_texts: dict[int, str],
) -> dict[str, str]:
    out: dict[str, str] = {}
    if not attr_part:
        return out
    # Strip trailing ID=... metadata after semicolon if present
    clean = attr_part.split(";")[0].strip()
    for token in clean.split(","):
        token = token.strip()
        if not token:
            continue
        if "=" in token:
            k_raw, v_raw = token.split("=", 1)
            try:
                k_name = attr_names.get(int(k_raw), k_raw)
            except ValueError:
                k_name = k_raw
            try:
                v_val = attr_texts.get(int(v_raw), v_raw)
            except ValueError:
                v_val = v_raw
            out[k_name] = v_val
        else:
            try:
                k_name = attr_names.get(int(token), token)
            except ValueError:
                k_name = token
            out[k_name] = "1"
    return out


def _parse_layer_features(
    text: str,
    *,
    layer_name: str,
    layer_idx: int | None,
    is_drill: bool,
    start_layer: str,
    end_layer: str,
    default_units: str,
    fid_to_net: dict[tuple[int, int], str],
    doc: OdbppDocument,
) -> None:
    units = default_units
    scale = _unit_scale(units)
    symbols: dict[int, str] = {}
    attr_names: dict[int, str] = {}
    attr_texts: dict[int, str] = {}

    feat_idx = 0
    in_surface = False
    surf_net = ""
    surf_islands: list[tuple[Point2D, ...]] = []
    surf_holes: list[tuple[Point2D, ...]] = []
    cur_pts: list[Point2D] = []
    cur_is_hole = False

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("U "):
            units = line.split()[1].upper()
            scale = _unit_scale(units)
            continue
        if line.startswith("$"):
            parts = line[1:].split(None, 1)
            if len(parts) == 2:
                with contextlib.suppress(ValueError):
                    symbols[int(parts[0])] = parts[1].strip()
            continue
        if line.startswith("@"):
            parts = line[1:].split(None, 1)
            if len(parts) == 2:
                with contextlib.suppress(ValueError):
                    attr_names[int(parts[0])] = parts[1].strip()
            continue
        if line.startswith("&"):
            parts = line[1:].split(None, 1)
            if len(parts) == 2:
                with contextlib.suppress(ValueError):
                    attr_texts[int(parts[0])] = parts[1].strip()
            continue

        if in_surface:
            if line == "SE":
                if surf_islands:
                    doc.polygons.append(
                        OdbppPolygon(
                            net=surf_net,
                            layer=layer_name,
                            exterior_mm=surf_islands[0],
                            holes_mm=tuple(surf_holes),
                        )
                    )
                    for extra in surf_islands[1:]:
                        doc.polygons.append(
                            OdbppPolygon(net=surf_net, layer=layer_name, exterior_mm=extra)
                        )
                in_surface = False
                feat_idx += 1
                continue
            parts = line.split()
            cmd = parts[0]
            if cmd == "OB" and len(parts) >= 4:
                cur_pts = [(float(parts[1]) * scale, float(parts[2]) * scale)]
                cur_is_hole = parts[3].upper() == "H"
            elif cmd == "OS" and len(parts) >= 3:
                cur_pts.append((float(parts[1]) * scale, float(parts[2]) * scale))
            elif cmd == "OC" and len(parts) >= 6:
                end_pt = (float(parts[1]) * scale, float(parts[2]) * scale)
                c_pt = (float(parts[3]) * scale, float(parts[4]) * scale)
                cw = parts[5].upper() in {"Y", "CW", "1", "TRUE"}
                if cur_pts:
                    cur_pts.extend(_tessellate_odb_arc(cur_pts[-1], end_pt, c_pt, cw))
                else:
                    cur_pts.append(end_pt)
            elif cmd == "OE":
                ring = _close_ring(cur_pts)
                if ring:
                    if cur_is_hole:
                        surf_holes.append(ring)
                    else:
                        surf_islands.append(ring)
                cur_pts = []
            continue

        body, _, attr_part = line.partition(";")
        parts = body.split()
        if not parts:
            continue
        cmd = parts[0]
        attrs = _parse_feature_attrs(attr_part, attr_names, attr_texts)
        net_name = ""
        if layer_idx is not None:
            net_name = fid_to_net.get((layer_idx, feat_idx), "")
        if not net_name:
            net_name = attrs.get(".net_name") or attrs.get("net") or ""

        if cmd == "L" and len(parts) >= 6:
            xs, ys, xe, ye = (float(parts[i]) * scale for i in range(1, 5))
            sym_idx = int(parts[5])
            w_mm, _ = _symbol_dims_mm(symbols.get(sym_idx, "r8"), units)
            if not is_drill:
                doc.traces.append(
                    OdbppTrace(
                        net=net_name,
                        layer=layer_name,
                        start_mm=(xs, ys),
                        end_mm=(xe, ye),
                        width_mm=w_mm,
                    )
                )
            feat_idx += 1
        elif cmd == "A" and len(parts) >= 11:
            xs, ys, xe, ye, xc, yc = (float(parts[i]) * scale for i in range(1, 7))
            sym_idx = int(parts[7])
            cw = parts[10].upper() in {"Y", "CW", "1", "TRUE"}
            w_mm, _ = _symbol_dims_mm(symbols.get(sym_idx, "r8"), units)
            if not is_drill:
                p1, p2, c_pt = (xs, ys), (xe, ye), (xc, yc)
                arc_pts = [p1, *_tessellate_odb_arc(p1, p2, c_pt, cw)]
                for a_pt, b_pt in zip(arc_pts, arc_pts[1:], strict=False):
                    if math.hypot(b_pt[0] - a_pt[0], b_pt[1] - a_pt[1]) > 1.0e-7:
                        doc.traces.append(
                            OdbppTrace(
                                net=net_name,
                                layer=layer_name,
                                start_mm=a_pt,
                                end_mm=b_pt,
                                width_mm=w_mm,
                                is_arc=True,
                            )
                        )
            feat_idx += 1
        elif cmd == "P" and len(parts) >= 4:
            x, y = float(parts[1]) * scale, float(parts[2]) * scale
            sym_idx = int(parts[3])
            w_mm, h_mm = _symbol_dims_mm(symbols.get(sym_idx, "r20"), units)
            if is_drill:
                drill_type = attrs.get(".drill", "plated").lower()
                plated = drill_type != "non_plated"
                drill_mm = max(w_mm, h_mm)
                doc.vias.append(
                    OdbppVia(
                        net=net_name,
                        x_mm=x,
                        y_mm=y,
                        drill_mm=drill_mm,
                        pad_mm=drill_mm * 1.6,
                        start_layer=start_layer,
                        end_layer=end_layer,
                        plated=plated,
                    )
                )
            elif ".via" in attrs or attrs.get(".pad_usage", "").lower() == "via":
                pad_mm = max(w_mm, h_mm)
                doc.vias.append(
                    OdbppVia(
                        net=net_name,
                        x_mm=x,
                        y_mm=y,
                        drill_mm=pad_mm * 0.5,
                        pad_mm=pad_mm,
                        start_layer=start_layer,
                        end_layer=end_layer,
                        plated=True,
                    )
                )
            else:
                doc.pads.append(
                    OdbppPad(
                        refdes="",
                        pin="",
                        net=net_name,
                        layer=layer_name,
                        x_mm=x,
                        y_mm=y,
                        width_mm=w_mm,
                        height_mm=h_mm,
                    )
                )
            feat_idx += 1
        elif cmd == "S" and len(parts) >= 2:
            in_surface = True
            surf_net = net_name
            surf_islands = []
            surf_holes = []
            cur_pts = []
            cur_is_hole = False


def _parse_components_file(
    text: str,
    *,
    copper_layer: str,
    default_units: str,
    nets: list[str],
    pkg_names: dict[int, str],
    doc: OdbppDocument,
) -> None:
    units = default_units
    scale = _unit_scale(units)
    cur_refdes = ""

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("U "):
            units = line.split()[1].upper()
            scale = _unit_scale(units)
            continue
        body = line.split(";")[0].strip()
        parts = body.split()
        if not parts:
            continue
        if parts[0] == "CMP" and len(parts) >= 7:
            try:
                pkg_ref = int(parts[1])
            except ValueError:
                pkg_ref = -1
            cx = float(parts[2]) * scale
            cy = float(parts[3]) * scale
            rot = float(parts[4])
            refdes = parts[6]
            part_name = parts[7] if len(parts) >= 8 else ""
            cur_refdes = refdes
            doc.components.append(
                OdbppComponent(
                    refdes=refdes,
                    layer=copper_layer,
                    x_mm=cx,
                    y_mm=cy,
                    angle_deg=rot,
                    package_name=pkg_names.get(pkg_ref, ""),
                    part_name=part_name,
                )
            )
        elif parts[0] == "TOP" and len(parts) >= 7 and cur_refdes:
            pin_num = parts[1]
            px = float(parts[2]) * scale
            py = float(parts[3]) * scale
            try:
                net_idx = int(parts[6])
            except ValueError:
                net_idx = -1
            net_name = nets[net_idx] if 0 <= net_idx < len(nets) else ""
            doc.pads.append(
                OdbppPad(
                    refdes=cur_refdes,
                    pin=pin_num,
                    net=net_name,
                    layer=copper_layer,
                    x_mm=px,
                    y_mm=py,
                    width_mm=0.8,
                    height_mm=0.8,
                )
            )


def parse_odbpp(
    path: Path | str,
    *,
    max_member_bytes: int = MAX_ZIP_MEMBER_BYTES,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
    max_compression_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
) -> OdbppDocument:
    """Parse an ODB++ directory, `.tgz`, `.tar.gz`, or `.zip` into an :class:`OdbppDocument`."""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"ODB++ path does not exist: {target}")

    if target.is_dir():
        tree = _load_odbpp_dir(
            target,
            max_member_bytes=max_member_bytes,
            max_total_bytes=max_total_bytes,
        )
    elif target.suffix.lower() == ".zip":
        tree = _load_odbpp_zip(
            target,
            max_member_bytes=max_member_bytes,
            max_total_bytes=max_total_bytes,
            max_compression_ratio=max_compression_ratio,
        )
    elif _has_tar_gz_suffix(target):
        tree = _load_odbpp_tar(
            target,
            max_member_bytes=max_member_bytes,
            max_total_bytes=max_total_bytes,
            max_compression_ratio=max_compression_ratio,
        )
    else:
        raise ValueError(f"Unsupported ODB++ container format: {target.name!r}")

    matrix_text = tree.get_text("matrix/matrix")
    if matrix_text is None:
        raise ValueError(f"ODB++ package {target.name!r} is missing matrix/matrix.")

    steps, matrix_layers = _parse_matrix(matrix_text)
    if not steps:
        # Infer step name from steps/<step>/ paths
        step_candidates = sorted(
            {p.split("/")[1] for p in tree.list_prefix("steps/") if len(p.split("/")) >= 3}
        )
        steps = step_candidates
    if not steps:
        raise ValueError(f"ODB++ package {target.name!r} has no steps.")

    step_name = steps[0]
    misc_info = _parse_kv_file(tree.get_text("misc/info") or "")
    step_hdr = _parse_kv_file(tree.get_text(f"steps/{step_name}/stephdr") or "")
    units = step_hdr.get("UNITS") or misc_info.get("UNITS") or "INCH"

    doc = OdbppDocument(
        name=tree.root_name,
        step_name=step_name,
        units=units.upper(),
        matrix_layers=matrix_layers,
    )

    # Profile (board outline)
    profile_text = tree.get_text(f"steps/{step_name}/profile")
    if profile_text:
        surfaces = _parse_surfaces_from_lines(profile_text.splitlines(), doc.units)
        if surfaces:
            doc.outline_mm = surfaces[0][0]
            doc.cutouts_mm.extend(surfaces[0][1])

    # EDA data (nets, FID links, packages)
    eda_text = tree.get_text(f"steps/{step_name}/eda/data")
    fid_to_net: dict[tuple[int, int], str] = {}
    eda_layers: list[str] = []
    pkg_names: dict[int, str] = {}
    if eda_text:
        doc.nets, fid_to_net, eda_layers, pkg_names = _parse_eda_data(eda_text)
    eda_layer_idx = {lname.lower(): idx for idx, lname in enumerate(eda_layers)}

    copper_names = [
        ml.name
        for ml in matrix_layers
        if ml.context == "BOARD" and ml.layer_type in {"SIGNAL", "POWER_GROUND", "MIXED"}
    ]
    top_copper = copper_names[0] if copper_names else "top"
    bot_copper = copper_names[-1] if copper_names else top_copper

    # Parse layers (copper, drill, dielectric attributes, component layers)
    for ml in matrix_layers:
        if ml.context != "BOARD":
            continue
        l_low = ml.name.lower()
        attr_text = tree.get_text(f"steps/{step_name}/layers/{l_low}/attrlist")
        if attr_text:
            doc.layer_attrs[ml.name] = _parse_kv_file(attr_text)

        if ml.layer_type in {"SIGNAL", "POWER_GROUND", "MIXED", "DRILL"}:
            feat_text = tree.get_text(f"steps/{step_name}/layers/{l_low}/features")
            if feat_text:
                is_drill = ml.layer_type == "DRILL"
                s_layer = ml.start_name or top_copper
                e_layer = ml.end_name or bot_copper
                _parse_layer_features(
                    feat_text,
                    layer_name=ml.name,
                    layer_idx=eda_layer_idx.get(l_low),
                    is_drill=is_drill,
                    start_layer=s_layer,
                    end_layer=e_layer,
                    default_units=doc.units,
                    fid_to_net=fid_to_net,
                    doc=doc,
                )
        elif ml.layer_type == "COMPONENT":
            comp_text = tree.get_text(f"steps/{step_name}/layers/{l_low}/components")
            if comp_text:
                target_copper = bot_copper if "bot" in l_low else top_copper
                _parse_components_file(
                    comp_text,
                    copper_layer=target_copper,
                    default_units=doc.units,
                    nets=doc.nets,
                    pkg_names=pkg_names,
                    doc=doc,
                )

    return doc


__all__ = [
    "ODBPP_TAR_SUFFIXES",
    "OdbppComponent",
    "OdbppDocument",
    "OdbppMatrixLayer",
    "OdbppPad",
    "OdbppPolygon",
    "OdbppTrace",
    "OdbppVia",
    "is_odbpp_directory",
    "is_odbpp_path",
    "is_odbpp_tar",
    "is_odbpp_zip",
    "parse_odbpp",
]
