"""JLC EDA Pro (.eprj3 / .epro2 / lceda-pro CLI) parser and discovery utilities."""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import zipfile
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from shapely.geometry import LineString, MultiPolygon, Polygon
from shapely.ops import polygonize, snap, unary_union
from shapely.validation import make_valid

from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    FootprintGraphic,
    KeepoutRegion,
    Model3DBinding,
    NetInfo,
    Pad,
    Point2D,
    PourRegion,
    SilkscreenText,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.net_classification import (
    classify_high_speed_net_name,
    is_ground_like_net,
    is_power_or_supply_net,
    summarize_unassigned_copper,
)
from eprjphys.core.units import (
    EPCB2_POURED_UNIT_MIL,
    EPCB2_UNIT_MIL,
    MIL_TO_MM,
    epcb2_units_to_mm,
    mil_to_m,
    oz_to_m,
)

MIN_LCEDA_VERSION: tuple[int, int, int] = (4, 1, 105)

# Zip-bomb guards for streamed `.epro2` / `.zip` archives (checked on metadata AND real bytes).
MAX_ZIP_MEMBER_BYTES: int = 128 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES: int = 256 * 1024 * 1024
MAX_ZIP_COMPRESSION_RATIO: float = 100.0
# Ratio check only applies once a compressed member inflates beyond 64 KiB, so tiny
# highly-repetitive records cannot trigger false positives.
_ZIP_RATIO_MIN_BYTES: int = 64 * 1024

# POURED unit inference: below this fraction of the parent POUR span, a fill that fits
# both 1-mil and 10-mil interpretations is considered ambiguous.
_POURED_SPAN_CONFIDENCE: float = 0.25
_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")

_PCB_RECORD_TYPES: frozenset[str] = frozenset(
    {
        "LAYER",
        "LAYER_PHYS",
        "LAYER_FILL",
        "NET",
        "NET_CLASS",
        "NETCLASS",
        "RULE",
        "LINE",
        "ARC",
        "VIA",
        "PAD",
        "PAD_NET",
        "COMPONENT",
        "ATTR",
        "POUR",
        "POURED",
        "FILL",
        "TEARDROP",
        "REGION",
        "POLY",
        "STRING",
        "META",
        "PREFERENCE",
    }
)
_PCB_GEOMETRY_RECORD_TYPES: frozenset[str] = frozenset(
    {
        "LINE",
        "ARC",
        "VIA",
        "PAD",
        "PAD_NET",
        "COMPONENT",
        "POUR",
        "POURED",
        "FILL",
        "LAYER_FILL",
        "REGION",
        "POLY",
    }
)
# JLC EDA Pro default solder-mask expansion (2 mil) and tented-via expansion (-25.4 mil).
DEFAULT_SOLDER_MASK_EXPANSION_MM: float = 2.0 * MIL_TO_MM
DEFAULT_VIA_TENT_EXPANSION_MM: float = -25.4 * MIL_TO_MM
# JLC `EAlign` text anchors, indexed by the numeric origin code.
_PCB_TEXT_ALIGN: tuple[str, ...] = (
    "LEFT_BOTTOM", "CENTER_BOTTOM", "RIGHT_BOTTOM",
    "LEFT_MIDDLE", "CENTER_MIDDLE", "RIGHT_MIDDLE",
    "LEFT_TOP", "CENTER_TOP", "RIGHT_TOP",
)
_COPPER_LAYER_TYPES: frozenset[str] = frozenset(
    {"TOP", "BOTTOM", "SIGNAL", "PLANE", "INNER", "INNER_PLANE"}
)
_DEFAULT_LAYER_NAMES: dict[int, str] = {
    1: "Top Layer",
    2: "Bottom Layer",
    3: "Top Silkscreen Layer",
    4: "Bottom Silkscreen Layer",
    11: "Board Outline Layer",
    12: "Multi-Layer",
}
_FOOTPRINT_GRAPHIC_TYPES = frozenset({"LINE", "ARC", "POLY", "FILL"})
_FOOTPRINT_GRAPHIC_LAYERS = frozenset({3, 4, 48})  # Top/bottom silkscreen and component body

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


def _parse_keyed_id(rid: Any) -> list[Any]:
    if isinstance(rid, list):
        return rid
    if isinstance(rid, str) and rid.startswith("["):
        try:
            decoded = json.loads(rid)
            if isinstance(decoded, list):
                return decoded
        except json.JSONDecodeError:
            pass
    return [rid]


def _classify_net(name: str, net_names: set[str] | None = None) -> NetInfo:
    return NetInfo(
        name=name,
        is_ground=is_ground_like_net(name),
        is_power=is_power_or_supply_net(name),
        is_high_speed=classify_high_speed_net_name(name, board_net_names=net_names),
        high_speed_inferred=True,
    )


def _tessellate_arc_mm(
    p1: Point2D,
    p2: Point2D,
    angle_deg: float,
    max_chord_error_mm: float = 0.05,
) -> list[Point2D]:
    """Tessellate a circular arc from p1 to p2 with signed CCW sweep `angle_deg`.

    Returns intermediate points plus the exact endpoint `p2` (excluding `p1`).
    """
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    chord = math.hypot(dx, dy)
    if chord < 1.0e-9 or abs(angle_deg) < 1.0e-6:
        return [p2]

    # Clamp pathological full-circle sweeps slightly away from 360 deg.
    sweep_deg = max(-359.999, min(359.999, float(angle_deg)))
    theta = math.radians(sweep_deg)
    half_abs = abs(theta) * 0.5
    sin_half = math.sin(half_abs)
    if sin_half < 1.0e-9:
        return [p2]

    radius = chord / (2.0 * sin_half)
    tan_half_signed = math.tan(theta * 0.5)
    h = 0.0 if abs(tan_half_signed) > 1.0e12 else (chord * 0.5) / tan_half_signed

    mx = 0.5 * (p1[0] + p2[0])
    my = 0.5 * (p1[1] + p2[1])
    nx = -dy / chord
    ny = dx / chord
    cx = mx + h * nx
    cy = my + h * ny

    if radius <= max_chord_error_mm:
        n_segs = max(2, int(math.ceil(abs(theta) / (math.pi / 4.0))))
    else:
        cos_arg = max(-1.0, min(1.0, 1.0 - max_chord_error_mm / radius))
        dtheta = 2.0 * math.acos(cos_arg)
        n_segs = max(2, int(math.ceil(abs(theta) / max(dtheta, 1.0e-3))))
    n_segs = min(n_segs, 64)

    a1 = math.atan2(p1[1] - cy, p1[0] - cx)
    pts: list[Point2D] = []
    for k in range(1, n_segs):
        ak = a1 + theta * (k / n_segs)
        pts.append((cx + radius * math.cos(ak), cy + radius * math.sin(ak)))
    pts.append(p2)
    return pts


def _arc_midpoint_and_length_mm(
    p1: Point2D,
    p2: Point2D,
    angle_deg: float,
) -> tuple[Point2D, float]:
    """Return ``(arc_mid_mm, exact_arc_length_mm)`` for a circular arc in Y-up mm."""
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    chord = math.hypot(dx, dy)
    mid_chord = (0.5 * (p1[0] + p2[0]), 0.5 * (p1[1] + p2[1]))
    if chord < 1.0e-9 or abs(angle_deg) < 1.0e-6:
        return mid_chord, chord

    sweep_deg = max(-359.999, min(359.999, float(angle_deg)))
    theta = math.radians(sweep_deg)
    sin_half = math.sin(abs(theta) * 0.5)
    if sin_half < 1.0e-9:
        return mid_chord, chord

    radius = chord / (2.0 * sin_half)
    tan_half_signed = math.tan(theta * 0.5)
    h = 0.0 if abs(tan_half_signed) > 1.0e12 else (chord * 0.5) / tan_half_signed
    nx = -dy / chord
    ny = dx / chord
    cx = mid_chord[0] + h * nx
    cy = mid_chord[1] + h * ny
    a_mid = math.atan2(p1[1] - cy, p1[0] - cx) + 0.5 * theta
    return (cx + radius * math.cos(a_mid), cy + radius * math.sin(a_mid)), radius * abs(theta)


def _tessellate_circle_mm(
    cx: float,
    cy: float,
    radius_mm: float,
    max_chord_error_mm: float = 0.05,
) -> tuple[Point2D, ...]:
    if radius_mm <= 1.0e-9:
        return ()
    if radius_mm <= max_chord_error_mm:
        n_segs = 12
    else:
        cos_arg = max(-1.0, min(1.0, 1.0 - max_chord_error_mm / radius_mm))
        dtheta = 2.0 * math.acos(cos_arg)
        n_segs = max(12, int(math.ceil(2.0 * math.pi / max(dtheta, 1.0e-3))))
    n_segs = min(n_segs, 72)
    pts = [
        (
            cx + radius_mm * math.cos(2.0 * math.pi * k / n_segs),
            cy + radius_mm * math.sin(2.0 * math.pi * k / n_segs),
        )
        for k in range(n_segs)
    ]
    pts.append(pts[0])
    return tuple(pts)


def _tessellate_rect_mm(
    x_mm: float,
    y_mm: float,
    w_mm: float,
    h_mm: float,
    angle_deg: float = 0.0,
    corner_radius_mm: float = 0.0,
    max_chord_error_mm: float = 0.05,
) -> tuple[Point2D, ...]:
    """Tessellate JLC EDA rectangle `["R", x, y, w, h, angle, radius]` in Y-up mm.

    Verified empirically on real JLC EDA boards: unrotated local corners run from
    `(0, 0)` across `+w` and down `-h`, then rotate CCW by `angle_deg` around `(x, y)`.
    """
    if w_mm <= 0.0 or h_mm <= 0.0:
        return ()

    r = max(0.0, min(float(corner_radius_mm), 0.5 * min(w_mm, h_mm)))
    if r <= 1.0e-6:
        local_pts: list[Point2D] = [
            (0.0, 0.0),
            (w_mm, 0.0),
            (w_mm, -h_mm),
            (0.0, -h_mm),
            (0.0, 0.0),
        ]
    else:
        # Four quarter-circle rounded corners in CW order around local box [0..w] x [-h..0].
        local_pts = [(r, 0.0), (w_mm - r, 0.0)]
        local_pts.extend(
            _tessellate_arc_mm((w_mm - r, 0.0), (w_mm, -r), -90.0, max_chord_error_mm)
        )
        local_pts.append((w_mm, -(h_mm - r)))
        local_pts.extend(
            _tessellate_arc_mm((w_mm, -(h_mm - r)), (w_mm - r, -h_mm), -90.0, max_chord_error_mm)
        )
        local_pts.append((r, -h_mm))
        local_pts.extend(
            _tessellate_arc_mm((r, -h_mm), (0.0, -(h_mm - r)), -90.0, max_chord_error_mm)
        )
        local_pts.append((0.0, -r))
        local_pts.extend(_tessellate_arc_mm((0.0, -r), (r, 0.0), -90.0, max_chord_error_mm))

    rad = math.radians(angle_deg)
    ca = math.cos(rad)
    sa = math.sin(rad)
    return tuple((x_mm + lx * ca - ly * sa, y_mm + lx * sa + ly * ca) for lx, ly in local_pts)


def _parse_single_subpath(
    tokens: list[Any],
    unit_mil: float,
    max_chord_error_mm: float,
    arc_angle_scale: float,
) -> tuple[Point2D, ...]:
    """Decode one JLC EDA path token array into Y-up mm vertices."""
    if not tokens:
        return ()

    scale = unit_mil * MIL_TO_MM
    first = tokens[0]
    if isinstance(first, str):
        op = first.upper()
        if op == "CIRCLE" and len(tokens) >= 4:
            return _tessellate_circle_mm(
                float(tokens[1]) * scale,
                float(tokens[2]) * scale,
                float(tokens[3]) * scale,
                max_chord_error_mm=max_chord_error_mm,
            )
        if op == "R" and len(tokens) >= 5:
            angle = float(tokens[5]) if len(tokens) >= 6 else 0.0
            radius = float(tokens[6]) * scale if len(tokens) >= 7 else 0.0
            return _tessellate_rect_mm(
                float(tokens[1]) * scale,
                float(tokens[2]) * scale,
                float(tokens[3]) * scale,
                float(tokens[4]) * scale,
                angle_deg=angle,
                corner_radius_mm=radius,
                max_chord_error_mm=max_chord_error_mm,
            )

    pts: list[Point2D] = []
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if isinstance(tok, str):
            op = tok.upper()
            if op in ("ARC", "CARC"):
                if i + 3 < n and pts:
                    angle = float(tokens[i + 1]) * arc_angle_scale
                    end_pt = (float(tokens[i + 2]) * scale, float(tokens[i + 3]) * scale)
                    pts.extend(_tessellate_arc_mm(pts[-1], end_pt, angle, max_chord_error_mm))
                    i += 4
                    continue
                i += 1
            elif op == "L":
                i += 1
            elif op == "CIRCLE" and i + 3 < n:
                return _tessellate_circle_mm(
                    float(tokens[i + 1]) * scale,
                    float(tokens[i + 2]) * scale,
                    float(tokens[i + 3]) * scale,
                    max_chord_error_mm=max_chord_error_mm,
                )
            elif op == "R" and i + 4 < n:
                angle = float(tokens[i + 5]) if i + 5 < n else 0.0
                radius = float(tokens[i + 6]) * scale if i + 6 < n else 0.0
                return _tessellate_rect_mm(
                    float(tokens[i + 1]) * scale,
                    float(tokens[i + 2]) * scale,
                    float(tokens[i + 3]) * scale,
                    float(tokens[i + 4]) * scale,
                    angle_deg=angle,
                    corner_radius_mm=radius,
                    max_chord_error_mm=max_chord_error_mm,
                )
            else:
                i += 1
        elif (
            isinstance(tok, (int, float))
            and i + 1 < n
            and isinstance(tokens[i + 1], (int, float))
        ):
            pt = (float(tok) * scale, float(tokens[i + 1]) * scale)
            if not pts or abs(pt[0] - pts[-1][0]) > 1.0e-9 or abs(pt[1] - pts[-1][1]) > 1.0e-9:
                pts.append(pt)
            i += 2
        else:
            i += 1

    return tuple(pts)


def _parse_path_list(
    raw_path: Any,
    unit_mil: float,
    max_chord_error_mm: float,
    *,
    arc_angle_scale: float = 1.0,
) -> list[tuple[Point2D, ...]]:
    """Decode either a single path token array or a list of subpaths."""
    if not isinstance(raw_path, list) or not raw_path:
        return []
    if isinstance(raw_path[0], list):
        out: list[tuple[Point2D, ...]] = []
        for sub in raw_path:
            if isinstance(sub, list):
                pts = _parse_single_subpath(sub, unit_mil, max_chord_error_mm, arc_angle_scale)
                if pts:
                    out.append(pts)
        return out
    pts = _parse_single_subpath(raw_path, unit_mil, max_chord_error_mm, arc_angle_scale)
    return [pts] if pts else []


def _ring_bbox(ring: tuple[Point2D, ...]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    return (min(xs), min(ys), max(xs), max(ys))


def _bbox_contains(
    outer: tuple[float, float, float, float],
    inner: tuple[float, float, float, float],
    tol: float = 0.0,
) -> bool:
    return (
        inner[0] >= outer[0] - tol
        and inner[1] >= outer[1] - tol
        and inner[2] <= outer[2] + tol
        and inner[3] <= outer[3] + tol
    )


def _extract_shapely_polygons(geom: Any) -> list[Polygon]:
    if geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom] if geom.area > 1.0e-9 else []
    if isinstance(geom, MultiPolygon):
        return [g for g in geom.geoms if g.area > 1.0e-9]
    if hasattr(geom, "geoms"):
        res: list[Polygon] = []
        for sub in geom.geoms:
            res.extend(_extract_shapely_polygons(sub))
        return res
    return []


def _polygon_to_copper_polygons(
    geom: Any,
    net: str,
    layer: str,
) -> list[CopperPolygon]:
    out: list[CopperPolygon] = []
    for poly in _extract_shapely_polygons(geom):
        ext = tuple((float(x), float(y)) for x, y in poly.exterior.coords)
        if len(ext) < 4:
            continue
        holes = tuple(
            tuple((float(x), float(y)) for x, y in interior.coords)
            for interior in poly.interiors
            if len(interior.coords) >= 4
        )
        out.append(CopperPolygon(net=net, layer=layer, exterior_mm=ext, holes_mm=holes))
    return out


def _rings_to_copper_polygons(
    rings: list[tuple[Point2D, ...]],
    net: str,
    layer: str,
) -> list[CopperPolygon]:
    """Build valid CopperPolygon(s) from exterior + hole rings using `make_valid`."""
    valid_rings: list[tuple[Point2D, ...]] = []
    for ring in rings:
        if len(ring) < 3:
            continue
        if ring[0] != ring[-1]:
            ring = (*ring, ring[0])
        if len(ring) >= 4:
            valid_rings.append(ring)

    if not valid_rings:
        return []

    if len(valid_rings) == 1:
        poly = Polygon(valid_rings[0])
        if not poly.is_valid:
            poly = make_valid(poly)
        return _polygon_to_copper_polygons(poly, net=net, layer=layer)

    # Fast path: path[0] is exterior and all remaining rings are holes strictly inside its bbox.
    bboxes = [_ring_bbox(r) for r in valid_rings]
    b0 = bboxes[0]
    if all(_bbox_contains(b0, bi, tol=1.0e-3) for bi in bboxes[1:]):
        poly = Polygon(valid_rings[0], holes=valid_rings[1:])
        if poly.is_valid:
            return _polygon_to_copper_polygons(poly, net=net, layer=layer)

    # General nested contour path: sort by descending area and apply even-odd parity.
    polys = [Polygon(r) for r in valid_rings]
    polys = [p if p.is_valid else make_valid(p) for p in polys]
    flat: list[Polygon] = []
    for p in polys:
        flat.extend(_extract_shapely_polygons(p))
    flat.sort(key=lambda p: p.area, reverse=True)

    depths: list[int] = [0] * len(flat)
    parents: list[int | None] = [None] * len(flat)
    for i, poly in enumerate(flat):
        for j in range(i - 1, -1, -1):
            if flat[j].covers(poly):
                parents[i] = j
                depths[i] = depths[j] + 1
                break

    holes_by_parent: dict[int, list[tuple[Point2D, ...]]] = {}
    for i, parent in enumerate(parents):
        if depths[i] % 2 == 1 and parent is not None:
            holes_by_parent.setdefault(parent, []).append(
                tuple((float(x), float(y)) for x, y in flat[i].exterior.coords)
            )

    result: list[CopperPolygon] = []
    for i, poly in enumerate(flat):
        if depths[i] % 2 == 0:
            ext = tuple((float(x), float(y)) for x, y in poly.exterior.coords)
            combined = Polygon(ext, holes=[*poly.interiors, *holes_by_parent.get(i, ())])
            if not combined.is_valid:
                combined = make_valid(combined)
            result.extend(_polygon_to_copper_polygons(combined, net=net, layer=layer))
    return result


def _assemble_outline(paths: list[tuple[Point2D, ...]]) -> BoardOutline | None:
    """Recover closed board perimeters and cutouts from standalone line and arc paths."""
    raw_rings: list[tuple[Point2D, ...]] = []
    segments: list[LineString] = []
    for path in paths:
        is_closed = (
            len(path) >= 4
            and math.hypot(path[0][0] - path[-1][0], path[0][1] - path[-1][1]) <= 1e-4
        )
        if is_closed:
            closed = path if path[0] == path[-1] else (*path[:-1], path[0])
            raw_rings.append(closed)
        elif len(path) >= 2:
            segments.append(LineString(path))
    if segments:
        # Native exports can round shared endpoints independently and overlap adjacent edges.
        linework = unary_union(segments)
        joined = unary_union(snap(linework, linework, tolerance=0.0001))
        raw_rings.extend(
            tuple((float(x), float(y)) for x, y in poly.exterior.coords)
            for poly in polygonize(joined)
        )

    scored: list[tuple[float, Polygon, tuple[Point2D, ...]]] = []
    for ring in raw_rings:
        if len(ring) < 4:
            continue
        poly = Polygon(ring)
        if not poly.is_valid:
            poly = make_valid(poly)
        area = float(poly.area)
        if area > 1.0e-6:
            scored.append((area, poly, ring))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    ext_area, ext_poly, ext_ring = scored[0]
    ext_centroid = ext_poly.centroid
    cutouts: list[tuple[Point2D, ...]] = []
    seen_cutouts: list[tuple[float, Point2D]] = []
    for area, poly, ring in scored[1:]:
        c = poly.centroid
        # Deduplicate rings that coincide with the exterior or an already-recorded cutout.
        if (
            abs(area - ext_area) <= 1.0e-4 * max(1.0, ext_area)
            and math.hypot(c.x - ext_centroid.x, c.y - ext_centroid.y) <= 1.0e-3
        ):
            continue
        if any(
            abs(area - pa) <= 1.0e-4 * max(1.0, pa)
            and math.hypot(c.x - pc[0], c.y - pc[1]) <= 1.0e-3
            for pa, pc in seen_cutouts
        ):
            continue
        seen_cutouts.append((area, (float(c.x), float(c.y))))
        cutouts.append(ring)
    return BoardOutline(exterior_mm=ext_ring, cutouts_mm=tuple(cutouts))


def _infer_poured_unit_mil(
    pour_exterior_mm: tuple[Point2D, ...] | None,
    paths_at_default_scale: Iterable[tuple[Point2D, ...]],
) -> tuple[float, str | None]:
    """Detect whether POURED coordinates are 10-mil (JLC EDA 4.1) or 1-mil (synthetic).

    Returns `(unit_mil, reason)`; `reason` is `None` when inference was confident and a
    short deterministic explanation when the parser fell back to / guessed the default.
    """
    if not pour_exterior_mm:
        return EPCB2_POURED_UNIT_MIL, "parent POUR has no outline"

    pour_bbox = _ring_bbox(pour_exterior_mm)
    pour_span = max(pour_bbox[2] - pour_bbox[0], pour_bbox[3] - pour_bbox[1])
    if pour_span <= 1.0e-6:
        return EPCB2_POURED_UNIT_MIL, "parent POUR outline is degenerate"

    bounds = [_ring_bbox(path) for path in paths_at_default_scale if path]
    if not bounds:
        return EPCB2_POURED_UNIT_MIL, "fill paths contain no coordinates"

    tol = max(1.0, 0.15 * pour_span)
    b10 = (
        min(b[0] for b in bounds),
        min(b[1] for b in bounds),
        max(b[2] for b in bounds),
        max(b[3] for b in bounds),
    )
    legacy_scale = EPCB2_UNIT_MIL / EPCB2_POURED_UNIT_MIL
    b1 = (
        b10[0] * legacy_scale,
        b10[1] * legacy_scale,
        b10[2] * legacy_scale,
        b10[3] * legacy_scale,
    )
    fits_10 = _bbox_contains(pour_bbox, b10, tol=tol)
    fits_1 = _bbox_contains(pour_bbox, b1, tol=tol)
    if fits_1 and not fits_10:
        return EPCB2_UNIT_MIL, None
    if fits_10 and not fits_1:
        return EPCB2_POURED_UNIT_MIL, None
    if not fits_10:
        return EPCB2_POURED_UNIT_MIL, "fill extents fit neither 1-mil nor 10-mil scale"
    # Both fit: a 1-mil reading is always a 10x-smaller box, so only trust 10-mil when it
    # actually spans a meaningful fraction of the parent pour.
    span_10 = max(b10[2] - b10[0], b10[3] - b10[1])
    if span_10 >= _POURED_SPAN_CONFIDENCE * pour_span:
        return EPCB2_POURED_UNIT_MIL, None
    return EPCB2_POURED_UNIT_MIL, "fill extents fit both 1-mil and 10-mil scales"


_JLC_ARCHIVE_SUFFIXES: frozenset[str] = frozenset({".epro2", ".zip"})
_JLC_STREAM_SUFFIXES: frozenset[str] = frozenset({".epcb2", ".epru"})


def _is_jlc_zip_file(path: Path) -> bool:
    """Return True if `path` is a plain or vault-sealed ZIP archive."""
    if not path.is_file():
        return False
    from eprjphys.core.vault_crypto import board_zip_source

    try:
        return zipfile.is_zipfile(board_zip_source(path))
    except (OSError, ValueError):
        return False


def _iter_record_lines(
    stream: Iterable[bytes], *, strict: bool = False
) -> Iterator[tuple[str, str]]:
    """Yield `(header_str, payload_str)` pairs from `{header}||{payload}|` lines."""
    for line_no, raw in enumerate(stream, 1):
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        if "||" not in line:
            if strict:
                raise ValueError(
                    f"Invalid JLC record syntax on line {line_no}: missing '||' delimiter."
                )
            continue
        h_str, p_str = line.split("||", 1)
        yield h_str, p_str


def _decode_payload(decoder: json.JSONDecoder, p_str: str) -> tuple[bool, Any]:
    """Decode JSON payload before trailing `|`. Returns `(is_tombstone, value)`."""
    stripped = p_str.lstrip()
    if not stripped or stripped == "|":
        return True, None
    try:
        value, _ = decoder.raw_decode(stripped)
        return False, value
    except json.JSONDecodeError:
        cleaned = stripped.rstrip("|").strip()
        if not cleaned:
            return True, None
        return False, json.loads(cleaned)


def _contains_pcb(stream: Iterable[bytes]) -> bool:
    """Skip schematic-only project streams before ingesting any of their record IDs."""
    decoder = json.JSONDecoder()
    for header, raw in _iter_record_lines(stream):
        if '"DOCHEAD"' not in header:
            continue
        try:
            if json.loads(header).get("type") != "DOCHEAD":
                continue
        except json.JSONDecodeError:
            continue
        tomb, doc = _decode_payload(decoder, raw)
        if not tomb and isinstance(doc, dict) and doc.get("docType") == "PCB":
            return True
    return False


class _ParsedBoardState:
    """Mutable accumulator for streaming JLC EDA `.epcb2` / `.epru` ingestion."""

    def __init__(self) -> None:
        self.decoder = json.JSONDecoder()
        self.seen_pcb_dochead = False
        self.valid_pcb_records = 0
        self.skipped_pcb_docs = 0
        self.selected_pcb_ordinal = 1
        self.board_title: str | None = None
        self.fp_pads: dict[str, dict[str, dict[str, Any]]] = {}
        self.fp_origins_mil: dict[str, Point2D] = {}
        self.fp_names: dict[str, str] = {}
        self.fp_graphics: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
        self.device_3d: dict[str, Model3DBinding] = {}
        self.fp_3d: dict[str, Model3DBinding] = {}
        self._device_attrs: dict[str, dict[str, str]] = {}
        self.records: dict[str, dict[str, dict[str, Any]]] = {t: {} for t in _PCB_RECORD_TYPES}

    def _record_device_3d(self, dev_uuid: str, attrs: dict[str, Any]) -> None:
        if not dev_uuid:
            return
        bucket = self._device_attrs.setdefault(dev_uuid, {})
        for key in ("3D Model", "3D Model Title", "3D Model Transform", "Footprint"):
            val = attrs.get(key)
            if val is not None and str(val).strip():
                bucket[key] = str(val).strip()
        model_uuid = bucket.get("3D Model", "")
        if model_uuid:
            binding = Model3DBinding(
                uuid=model_uuid,
                title=bucket.get("3D Model Title", ""),
                transform=bucket.get("3D Model Transform", ""),
            )
            self.device_3d[dev_uuid] = binding
            fp_uid = bucket.get("Footprint", "")
            if fp_uid:
                self.fp_3d[fp_uid] = binding

    def ingest_project_json(self, raw_bytes: bytes) -> None:
        """Extract device 3D model bindings from a `.eprj3` / `.epro2` `project.json`."""
        try:
            data = json.loads(raw_bytes.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Corrupt project.json: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("Corrupt project.json: expected a JSON object.")
        devices = data.get("devices")
        if not isinstance(devices, dict):
            return
        for dev_uuid, entry in devices.items():
            if not isinstance(entry, dict):
                continue
            attrs = entry.get("attributes")
            if isinstance(attrs, dict):
                self._record_device_3d(str(dev_uuid), attrs)
            else:
                self._record_device_3d(str(dev_uuid), entry)

    def resolve_3d_binding(
        self, merged_attrs: dict[str, str], fp_uid: str
    ) -> Model3DBinding | None:
        direct_uuid = str(merged_attrs.get("3D Model") or "").strip()
        if direct_uuid:
            return Model3DBinding(
                uuid=direct_uuid,
                title=str(merged_attrs.get("3D Model Title") or "").strip(),
                transform=str(merged_attrs.get("3D Model Transform") or "").strip(),
            )
        dev_uid = (
            str(merged_attrs.get("Device") or merged_attrs.get("deviceUuid") or "").strip()
            or _device_name_uuid(merged_attrs)
        )
        if dev_uid and dev_uid in self.device_3d:
            return self.device_3d[dev_uid]
        if fp_uid and fp_uid in self.fp_3d:
            return self.fp_3d[fp_uid]
        return None

    def ingest_stream(
        self,
        stream: Iterable[bytes],
        *,
        default_doc_type: str | None,
        default_fp_uuid: str | None = None,
        pcb_ordinal: int | None = None,
    ) -> None:
        current_doc_type = None if pcb_ordinal and pcb_ordinal > 1 else default_doc_type
        current_doc_uuid = default_fp_uuid
        pcb_number = 0
        pcb_ordinals_by_uuid: dict[str, int] = {}
        selected_ordinal = pcb_ordinal if pcb_ordinal is not None else 1
        self.selected_pcb_ordinal = selected_ordinal
        dec = self.decoder

        for h_str, p_str in _iter_record_lines(stream, strict=True):
            if (
                current_doc_type not in ("PCB", "FOOTPRINT", "DEVICE")
                and '"DOCHEAD"' not in h_str
            ):
                continue
            try:
                hdr = json.loads(h_str)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JLC record header JSON: {exc}") from exc
            if not isinstance(hdr, dict):
                raise ValueError("Invalid JLC record header: expected a JSON object.")
            rec_type = hdr.get("type")

            # Always inspect DOCHEAD to switch sub-document context.
            if rec_type == "DOCHEAD":
                is_tomb, payload = _decode_payload(dec, p_str)
                if is_tomb or not isinstance(payload, dict):
                    raise ValueError("Invalid DOCHEAD payload: expected a JSON object.")
                current_doc_type = str(payload.get("docType") or "")
                current_doc_uuid = str(payload.get("uuid") or "")
                if current_doc_type == "PCB":
                    norm_uuid = current_doc_uuid.strip()
                    if norm_uuid and norm_uuid in pcb_ordinals_by_uuid:
                        doc_ordinal = pcb_ordinals_by_uuid[norm_uuid]
                    else:
                        pcb_number += 1
                        doc_ordinal = pcb_number
                        if norm_uuid:
                            pcb_ordinals_by_uuid[norm_uuid] = doc_ordinal
                        # One geometry must never contain several independent PCBs.
                        if pcb_ordinal is None and pcb_number > 1:
                            self.skipped_pcb_docs += 1
                            if not any(self.records[t] for t in _PCB_GEOMETRY_RECORD_TYPES):
                                for bucket in self.records.values():
                                    bucket.clear()
                                self.valid_pcb_records = 0
                                selected_ordinal = doc_ordinal
                                self.selected_pcb_ordinal = selected_ordinal
                    if doc_ordinal != selected_ordinal:
                        current_doc_type = None
                        continue
                    self.seen_pcb_dochead = True
                continue

            if current_doc_type == "FOOTPRINT":
                if not current_doc_uuid:
                    continue
                if (
                    rec_type not in ("PAD", "CANVAS", "META")
                    and rec_type not in _FOOTPRINT_GRAPHIC_TYPES
                ):
                    continue

                is_tomb, payload = _decode_payload(dec, p_str)
                if rec_type == "META":
                    if is_tomb:
                        self.fp_names.pop(current_doc_uuid, None)
                    elif isinstance(payload, dict):
                        self.fp_names[current_doc_uuid] = str(payload.get("title") or "")
                    continue
                if rec_type == "CANVAS":
                    if is_tomb:
                        self.fp_origins_mil.pop(current_doc_uuid, None)
                    elif isinstance(payload, dict):
                        self.fp_origins_mil[current_doc_uuid] = (
                            float(payload.get("originX") or 0.0),
                            float(payload.get("originY") or 0.0),
                        )
                    continue

                rid = str(hdr.get("id", ""))
                if not rid:
                    continue
                if rec_type in _FOOTPRINT_GRAPHIC_TYPES:
                    graphics = self.fp_graphics.setdefault(current_doc_uuid, {})
                    key = (rec_type, rid)
                    if is_tomb:
                        graphics.pop(key, None)
                    elif isinstance(payload, dict):
                        if payload.get("layerId") in _FOOTPRINT_GRAPHIC_LAYERS:
                            graphics[key] = payload
                        else:
                            graphics.pop(key, None)
                    continue
                fp_map = self.fp_pads.setdefault(current_doc_uuid, {})
                if is_tomb:
                    fp_map.pop(rid, None)
                elif isinstance(payload, dict):
                    fp_map[rid] = payload
                continue

            if current_doc_type == "DEVICE":
                if not current_doc_uuid:
                    continue
                if rec_type not in ("META", "ATTR"):
                    continue
                is_tomb, payload = _decode_payload(dec, p_str)
                if is_tomb or not isinstance(payload, dict):
                    continue
                if rec_type == "META":
                    attrs = payload.get("attributes")
                    if isinstance(attrs, dict):
                        self._record_device_3d(current_doc_uuid, attrs)
                    self._record_device_3d(current_doc_uuid, payload)
                elif rec_type == "ATTR":
                    k = str(payload.get("key") or "")
                    v = payload.get("value")
                    if k and v is not None:
                        self._record_device_3d(current_doc_uuid, {k: v})
                continue

            if current_doc_type != "PCB":
                continue

            if rec_type not in _PCB_RECORD_TYPES:
                continue
            rid = str(hdr.get("id", ""))
            is_tomb, payload = _decode_payload(dec, p_str)
            self.valid_pcb_records += 1
            bucket = self.records[rec_type]
            if is_tomb:
                bucket.pop(rid, None)
            elif isinstance(payload, dict):
                bucket[rid] = payload


def _build_layers_and_stackup(
    layer_records: dict[str, dict[str, Any]],
    layer_phys_records: dict[str, dict[str, Any]],
) -> tuple[dict[int, str], set[int], list[StackupLayer]]:
    """Build canonical layer-ID mapping and ordered `StackupLayer` list."""
    layer_id_to_name: dict[int, str] = dict(_DEFAULT_LAYER_NAMES)
    layer_id_to_color: dict[int, str] = {}
    copper_ids: set[int] = set()
    used_copper_names: dict[str, int] = {}

    for rid, pl in layer_records.items():
        key = _parse_keyed_id(rid)
        lid_raw = pl.get("layerId", key[1] if len(key) >= 2 else None)
        if not isinstance(lid_raw, int):
            continue
        lid = int(lid_raw)
        ltype = str(pl.get("layerType", "")).upper()
        use = bool(pl.get("use", True))
        raw_name = str(pl.get("layerName", "")).strip()
        raw_color = str(pl.get("activeColor") or pl.get("color") or pl.get("layerColor") or "")
        raw_color = raw_color.strip()
        if raw_color:
            layer_id_to_color[lid] = raw_color
        is_copper = (lid in (1, 2) and use) or (
            use and (ltype in _COPPER_LAYER_TYPES or 15 <= lid <= 46)
        )
        canonical_name = raw_name or _DEFAULT_LAYER_NAMES.get(lid) or f"Layer_{lid}"
        if is_copper:
            if canonical_name in used_copper_names and used_copper_names[canonical_name] != lid:
                raise ValueError(
                    f"Duplicate copper layer name {canonical_name!r} "
                    f"(layer IDs {used_copper_names[canonical_name]} and {lid})."
                )
            used_copper_names[canonical_name] = lid
            copper_ids.add(lid)
        layer_id_to_name[lid] = canonical_name

    if not copper_ids:
        copper_ids = {1, 2}

    # Parse LAYER_PHYS entries keyed by ["LAYER_PHYS", phys_layer_id].
    phys_entries: list[tuple[int, int, dict[str, Any]]] = []
    for rid, pl in layer_phys_records.items():
        key = _parse_keyed_id(rid)
        if len(key) < 2 or not isinstance(key[1], int):
            continue
        phys_id = int(key[1])
        z_index = int(pl.get("zIndex", 0))
        phys_entries.append((z_index, phys_id, pl))

    stackup: list[StackupLayer] = []
    physical = {lid: data for _, lid, data in phys_entries}
    if phys_entries and copper_ids.issubset(physical):
        phys_entries.sort(key=lambda item: (item[0], item[1]))
        copper_z = [z for z, pid, _ in phys_entries if pid in copper_ids]
        z_min = min(copper_z) if copper_z else -1
        z_max = max(copper_z) if copper_z else -1

        seq_index = 1
        diel_count = 0
        for z_idx, phys_id, pl in phys_entries:
            thick_mil = float(pl.get("thickness") or 0.0)
            eps_raw = float(pl.get("permittivity") or 0.0)
            eps = eps_raw if eps_raw > 0.0 else None
            lt_raw = float(pl.get("lossTangent") or pl.get("loss_tangent") or 0.0)
            loss_tan = lt_raw if lt_raw > 0.0 else None
            if phys_id in copper_ids:
                if thick_mil > 0.0:
                    thick_m = mil_to_m(thick_mil)
                else:
                    thick_m = oz_to_m(1.0) if phys_id in (1, 2) else oz_to_m(0.5)
                stackup.append(
                    StackupLayer(
                        name=layer_id_to_name[phys_id],
                        index=seq_index,
                        kind="copper",
                        thickness_m=thick_m,
                        material="copper",
                        layer_id=phys_id,
                        color=layer_id_to_color.get(phys_id),
                    )
                )
                seq_index += 1
            elif z_min < z_idx < z_max:
                diel_count += 1
                mat = str(pl.get("material") or "").strip() or "FR4"
                thick_m = mil_to_m(thick_mil) if thick_mil > 0.0 else 0.15e-3
                stackup.append(
                    StackupLayer(
                        name=f"{mat}_{diel_count}",
                        index=seq_index,
                        kind="dielectric",
                        thickness_m=thick_m,
                        material=mat,
                        layer_id=phys_id,
                        permittivity=eps or 4.5,
                        assumed=tuple(
                            k
                            for k, v in (("permittivity", eps), ("thickness_m", thick_mil))
                            if not v
                        ),
                        loss_tangent=loss_tan,
                    )
                )
                seq_index += 1
    else:
        # The editor may enable additional signal layers while retaining only
        # the old two-layer LAYER_PHYS records. Never append an inner layer
        # below Bottom. Retain measured foil and flag inferred spacing.
        ordered_cu: list[int] = []
        if 1 in copper_ids:
            ordered_cu.append(1)
        ordered_cu.extend(sorted(lid for lid in copper_ids if lid not in (1, 2)))
        if 2 in copper_ids:
            ordered_cu.append(2)

        gap_m, permittivity = 0.2e-3, 4.5
        if 1 in physical and 2 in physical and len(ordered_cu) > 2:
            z1, z2 = sorted((physical[1].get("zIndex", 0), physical[2].get("zIndex", 0)))
            cores = [pl for z, pid, pl in phys_entries if z1 < z < z2 and pid not in copper_ids]
            if len(cores) == 1:
                core = cores[0]
                permittivity = float(core.get("permittivity") or 4.5)
                old_gap_m = mil_to_m(float(core.get("thickness") or 0.0))
                new_foil_m = len(copper_ids - physical.keys()) * oz_to_m(0.5)
                if old_gap_m > new_foil_m:
                    gap_m = (old_gap_m - new_foil_m) / (len(ordered_cu) - 1)

        seq_index = 1
        for idx, lid in enumerate(ordered_cu):
            known_mil = float(physical.get(lid, {}).get("thickness") or 0.0)
            thick_m = (
                mil_to_m(known_mil) if known_mil > 0 else oz_to_m(1.0 if lid in (1, 2) else 0.5)
            )
            stackup.append(
                StackupLayer(
                    name=layer_id_to_name[lid],
                    index=seq_index,
                    kind="copper",
                    thickness_m=thick_m,
                    material="copper",
                    layer_id=lid,
                    color=layer_id_to_color.get(lid),
                    assumed=("thickness_m",) if physical and not known_mil else (),
                )
            )
            seq_index += 1
            if idx + 1 < len(ordered_cu):
                stackup.append(
                    StackupLayer(
                        name=f"FR4_{idx + 1}",
                        index=seq_index,
                        kind="dielectric",
                        thickness_m=gap_m,
                        material="FR4",
                        permittivity=permittivity,
                        assumed=("thickness_m", "permittivity") if physical else (),
                    )
                )
                seq_index += 1

    return layer_id_to_name, copper_ids, stackup


@dataclass(frozen=True, slots=True)
class _FootprintPlacement:
    anchor_mm: Point2D = (0.0, 0.0)
    origin_mm: Point2D = (0.0, 0.0)
    angle: float = 0.0
    bottom: bool = False

    def transform(self, path: tuple[Point2D, ...]) -> tuple[Point2D, ...]:
        """Translate from the canvas origin, mirror the bottom side, then rotate."""
        ox, oy = self.origin_mm
        px, py = self.anchor_mm
        a = math.radians(self.angle)
        c, s = math.cos(a), math.sin(a)
        dy = -1.0 if self.bottom else 1.0
        return tuple(
            (px + (x - ox) * c - (y - oy) * dy * s, py + (x - ox) * s + (y - oy) * dy * c)
            for x, y in path
        )


def _extract_pad_angle_deg(pad_payload: dict[str, Any], default_pad: dict[str, Any]) -> float:
    for src in (pad_payload, default_pad):
        for key in ("padAngle", "rotation", "angle"):
            val = src.get(key)
            if val is not None:
                try:
                    return float(val)
                except (TypeError, ValueError):
                    continue
    return 0.0


def _pad_silhouette(kind: str, width: float, height: float, radius: float) -> tuple[Point2D, ...]:
    if kind in {"ELLIPSE", "ROUND"}:
        n = 32
        points = tuple(
            (0.5 * width * math.cos(math.tau * k / n), 0.5 * height * math.sin(math.tau * k / n))
            for k in range(n)
        )
        return (*points, points[0])
    if kind in {"OVAL", "SLOT"}:
        radius = 0.5 * min(width, height)
    return _tessellate_rect_mm(
        -0.5 * width, 0.5 * height, width, height,
        corner_radius_mm=radius, max_chord_error_mm=0.005,
    )


def _layer_id_of(pl: dict[str, Any]) -> int | None:
    lid = pl.get("layerId")
    return lid if isinstance(lid, int) and not isinstance(lid, bool) else None


def _first_present(sources: tuple[dict[str, Any], ...], keys: tuple[str, ...]) -> Any:
    """Return the first non-null value of `keys` (in key order) across `sources`."""
    for key in keys:
        for src in sources:
            val = src.get(key)
            if val is not None:
                return val
    return None


def _device_name_uuid(attrs: dict[str, Any]) -> str:
    """Return the DEVICE uuid carried by a COMPONENT `DeviceName` JSON attribute."""
    raw = attrs.get("DeviceName")
    parsed: Any = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return ""
    if isinstance(parsed, dict) and isinstance(parsed.get("uuid"), str):
        return parsed["uuid"].strip()
    return ""


def _parse_mask_expansion_mm(raw: Any) -> float | None:
    """Parse JLC solder/paste mask expansion (mil) to mm; None means inherit rule."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val * MIL_TO_MM if math.isfinite(val) else None
    if isinstance(raw, dict):
        mode = str(raw.get("mode") or raw.get("type") or "").upper()
        if mode in {"RULE", "AUTO", "DEFAULT"}:
            return None
        if mode in {"TENT", "TENTED", "COVER", "COVERED", "CLOSE", "NONE"}:
            return DEFAULT_VIA_TENT_EXPANSION_MM
        for key in ("value", "expansion", "top", "bottom", "size"):
            if key in raw:
                parsed = _parse_mask_expansion_mm(raw[key])
                if parsed is not None:
                    return parsed
        return None
    if isinstance(raw, str):
        text = raw.strip().upper()
        if text in {"", "RULE", "AUTO", "DEFAULT"}:
            return None
        if text in {"TENT", "TENTED", "COVER", "COVERED", "CLOSE"}:
            return DEFAULT_VIA_TENT_EXPANSION_MM
        try:
            val = float(text)
        except ValueError:
            return None
        return val * MIL_TO_MM if math.isfinite(val) else None
    return None


def _decode_pad(
    pl: dict[str, Any], placement: _FootprintPlacement, *, ref: str, pin: str, net: str, layer: str
) -> Pad:
    local_center = (
        epcb2_units_to_mm(pl.get("centerX", 0)), epcb2_units_to_mm(pl.get("centerY", 0)),
    )
    (x_mm, y_mm), = placement.transform((local_center,))
    default = pl.get("defaultPad") if isinstance(pl.get("defaultPad"), dict) else {}
    width = max(epcb2_units_to_mm(default.get("width", pl.get("width", 20))), 0.001)
    height = max(epcb2_units_to_mm(default.get("height", pl.get("height", 20))), 0.001)
    kind = str(default.get("padType") or "RECT").upper()
    angle = _extract_pad_angle_deg(pl, default)
    if kind == "POLYGON":
        # Polygon pad paths are already in footprint (or standalone board) coordinates.
        paths = _parse_path_list(default.get("path"), EPCB2_UNIT_MIL, 0.005)
    else:
        shape = _pad_silhouette(kind, width, height, epcb2_units_to_mm(default.get("radius") or 0))
        paths = [_FootprintPlacement(local_center, angle=angle).transform(shape)]
    copper = tuple(_rings_to_copper_polygons(
        [placement.transform(path) for path in paths], net=net, layer=layer,
    ))
    if copper:
        bounds = _ring_bbox(tuple(pt for poly in copper for pt in poly.exterior_mm))
        width, height = bounds[2] - bounds[0], bounds[3] - bounds[1]

    hole = pl.get("hole") if isinstance(pl.get("hole"), dict) else {}
    drill_w = epcb2_units_to_mm(hole.get("width") or 0)
    drill_h = epcb2_units_to_mm(hole.get("height") or hole.get("width") or 0)
    drill_outline: tuple[Point2D, ...] = ()
    if drill_w > 0 and drill_h > 0:
        hole_kind = str(hole.get("holeType") or "ROUND").upper()
        drill_shape = _pad_silhouette(hole_kind, drill_w, drill_h, 0)
        drill_placement = _FootprintPlacement(
            local_center, angle=angle + float(pl.get("relativeAngle") or 0),
        )
        drill_outline = placement.transform(drill_placement.transform(drill_shape))
    # Native V4 saves use `topSolderExpansion` / `bottomSolderExpansion` (mil, null = rule),
    # as read by the reference `padcheck.js`; older/synthetic keys are accepted as fallbacks.
    side = "bottom" if _layer_id_of(pl) == 2 else "top"
    other = "top" if side == "bottom" else "bottom"
    solder_mask_mm = _parse_mask_expansion_mm(
        _first_present(
            (pl, default),
            (
                f"{side}SolderExpansion",
                f"{other}SolderExpansion",
                "solderMaskExpansion",
                "maskExpansion",
            ),
        )
    )
    paste_mask_mm = _parse_mask_expansion_mm(
        _first_present(
            (pl, default),
            (f"{side}PasteExpansion", f"{other}PasteExpansion", "pasteMaskExpansion"),
        )
    )
    return Pad(
        ref, pin, net, layer, x_mm, y_mm, width, height,
        max(0.0, min(drill_w, drill_h)), bool(pl.get("plated", True)), copper, drill_outline,
        solder_mask_expansion_mm=solder_mask_mm,
        paste_mask_expansion_mm=paste_mask_mm,
    )


def _footprint_graphic_paths(
    kind: str, payload: dict[str, Any], chord_error: float,
) -> tuple[tuple[Point2D, ...], ...]:
    if kind in {"POLY", "FILL"}:
        return tuple(_parse_path_list(payload.get("path"), EPCB2_UNIT_MIL, chord_error))
    start = (epcb2_units_to_mm(payload["startX"]), epcb2_units_to_mm(payload["startY"]))
    end = (epcb2_units_to_mm(payload["endX"]), epcb2_units_to_mm(payload["endY"]))
    if kind == "ARC":
        curve = _tessellate_arc_mm(start, end, float(payload.get("angle", 0)), chord_error)
        return ((start, *curve),)
    return ((start, end),)


def _resolve_pad_layer_id(fp_pad_layer_id: int, comp_layer_id: int) -> int:
    if fp_pad_layer_id == 12:
        return 12
    if comp_layer_id == 2:
        if fp_pad_layer_id == 1:
            return 2
        if fp_pad_layer_id == 2:
            return 1
    return fp_pad_layer_id if fp_pad_layer_id in (1, 2) else comp_layer_id


def _positive_mil_to_mm(raw: Any, *, scale: float = 1.0) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    val = float(raw) * scale
    if not math.isfinite(val) or val <= 0.0:
        return None
    return val * MIL_TO_MM


def _parse_board_design_rules(rule_records: dict[str, dict[str, Any]]) -> BoardDesignRules | None:
    """Extract default JLC EDA manufacturing/DRC rules from RULE records."""
    if not rule_records:
        return None

    def _rule_priority(pl: dict[str, Any]) -> int:
        state = str(pl.get("ruleState") or "").upper()
        return 0 if state == "DEFAULT" else 1

    ordered = sorted(rule_records.items(), key=lambda kv: (_rule_priority(kv[1]), kv[0]))

    min_via_drill_mm: float | None = None
    default_via_drill_mm: float | None = None
    min_via_pad_mm: float | None = None
    default_via_pad_mm: float | None = None
    min_clearance_mm: float | None = None
    track_to_track_mm: float | None = None
    hole_clearance_mm: float | None = None
    min_trace_width_mm: float | None = None
    default_trace_width_mm: float | None = None
    edge_clearance_mm: float | None = None
    min_annular_ring_mm: float | None = None
    solder_mask_expansion_mm: float | None = None
    via_solder_mask_expansion_mm: float | None = None
    min_track_angle_deg: float | None = None

    for rid, pl in ordered:
        key = _parse_keyed_id(rid)
        category = str(key[1]).upper() if len(key) >= 2 else ""
        ctx = pl.get("ruleContext")
        if not isinstance(ctx, dict):
            continue

        if category == "RADIUS" and min_via_drill_mm is None and min_via_pad_mm is None:
            # JLC viaSize stores radii in mil: minInner/defInner (hole), minRadius/defRadius (pad).
            min_via_drill_mm = _positive_mil_to_mm(ctx.get("minInner"), scale=2.0)
            default_via_drill_mm = _positive_mil_to_mm(ctx.get("defInner"), scale=2.0)
            min_via_pad_mm = _positive_mil_to_mm(ctx.get("minRadius"), scale=2.0)
            default_via_pad_mm = _positive_mil_to_mm(ctx.get("defRadius"), scale=2.0)
            if min_annular_ring_mm is None:
                min_annular_ring_mm = _positive_mil_to_mm(
                    ctx.get("minAnnularRing") or ctx.get("minRing")
                )
        elif category == "SAFE" and min_clearance_mm is None:
            spacing_list = ctx.get("safeSpacing")
            if isinstance(spacing_list, list):
                vals: list[float] = []
                track_limits: list[float] = []
                for entry in spacing_list:
                    if not isinstance(entry, dict) or not entry.get("isOpen", True):
                        continue
                    matrix = entry.get("content")
                    if not isinstance(matrix, list):
                        continue
                    # SAFE uses a lower triangle. The first diagonal entry is
                    # track-to-track. Drill, outline and other non-copper rows
                    # must not skew the typical copper spacing.
                    if matrix and isinstance(matrix[0], list) and matrix[0]:
                        gap = _positive_mil_to_mm(matrix[0][0])
                        if gap is not None:
                            track_limits.append(gap)
                    for row in matrix[:7]:
                        if not isinstance(row, list):
                            continue
                        for cell in row:
                            mm = _positive_mil_to_mm(cell)
                            if mm is not None:
                                vals.append(mm)
                if vals:
                    vals.sort()
                    min_clearance_mm = vals[len(vals) // 2]
                    if track_limits:
                        track_to_track_mm = max(track_limits)
        elif category == "OTHER":
            if hole_clearance_mm is None:
                hole_clearance_mm = _positive_mil_to_mm(ctx.get("holeClearance"))
            if edge_clearance_mm is None:
                edge_clearance_mm = _positive_mil_to_mm(
                    ctx.get("boardOutlineClearance")
                    or ctx.get("edgeClearance")
                    or ctx.get("outlineClearance")
                )
            if min_annular_ring_mm is None:
                min_annular_ring_mm = _positive_mil_to_mm(
                    ctx.get("minAnnularRing") or ctx.get("minRing")
                )
            if solder_mask_expansion_mm is None:
                solder_mask_expansion_mm = _parse_mask_expansion_mm(
                    ctx.get("solderMaskExpansion")
                    if ctx.get("solderMaskExpansion") is not None
                    else ctx.get("maskExpansion")
                )
            if via_solder_mask_expansion_mm is None:
                via_solder_mask_expansion_mm = _parse_mask_expansion_mm(
                    ctx.get("viaSolderMaskExpansion")
                    if ctx.get("viaSolderMaskExpansion") is not None
                    else ctx.get("viaMaskExpansion")
                )
                if via_solder_mask_expansion_mm is None:
                    tent = ctx.get("viaTenting")
                    if tent is None:
                        tent = ctx.get("coverVia")
                    if isinstance(tent, bool):
                        via_solder_mask_expansion_mm = (
                            DEFAULT_VIA_TENT_EXPANSION_MM
                            if tent
                            else DEFAULT_SOLDER_MASK_EXPANSION_MM
                        )
            if min_track_angle_deg is None:
                raw_ang = ctx.get("minAngle") or ctx.get("minTrackAngle")
                if not isinstance(raw_ang, bool) and isinstance(raw_ang, (int, float)):
                    ang = float(raw_ang)
                    if math.isfinite(ang) and 0.0 < ang < 180.0:
                        min_track_angle_deg = ang
        elif category in {"SOLDER_MASK", "MASK"}:
            if solder_mask_expansion_mm is None:
                solder_mask_expansion_mm = _parse_mask_expansion_mm(
                    ctx.get("solderMaskExpansion")
                    if ctx.get("solderMaskExpansion") is not None
                    else ctx.get("expansion", ctx.get("maskExpansion"))
                )
            if via_solder_mask_expansion_mm is None:
                via_solder_mask_expansion_mm = _parse_mask_expansion_mm(
                    ctx.get("viaSolderMaskExpansion")
                    if ctx.get("viaSolderMaskExpansion") is not None
                    else ctx.get("viaExpansion")
                )
        elif category == "TRACK" and min_trace_width_mm is None:
            track = ctx.get("track")
            if isinstance(track, dict) and track.get("isOpen", True):
                content = track.get("content")
                if isinstance(content, list):
                    for entry in content:
                        if not isinstance(entry, dict):
                            continue
                        w_min = _positive_mil_to_mm(entry.get("stroMin"))
                        w_def = _positive_mil_to_mm(entry.get("stroDef"))
                        if w_min is not None:
                            min_trace_width_mm = (
                                w_min
                                if min_trace_width_mm is None
                                else min(min_trace_width_mm, w_min)
                            )
                        if w_def is not None and default_trace_width_mm is None:
                            default_trace_width_mm = w_def
            if min_track_angle_deg is None:
                raw_ang = ctx.get("minAngle") or ctx.get("minTrackAngle")
                if not isinstance(raw_ang, bool) and isinstance(raw_ang, (int, float)):
                    ang = float(raw_ang)
                    if math.isfinite(ang) and 0.0 < ang < 180.0:
                        min_track_angle_deg = ang

    if all(
        v is None
        for v in (
            min_via_drill_mm,
            default_via_drill_mm,
            min_via_pad_mm,
            default_via_pad_mm,
            min_clearance_mm,
            hole_clearance_mm,
            min_trace_width_mm,
            default_trace_width_mm,
            edge_clearance_mm,
            min_annular_ring_mm,
            solder_mask_expansion_mm,
            via_solder_mask_expansion_mm,
            min_track_angle_deg,
        )
    ):
        return None

    return BoardDesignRules(
        min_via_drill_mm=min_via_drill_mm,
        default_via_drill_mm=default_via_drill_mm,
        min_via_pad_mm=min_via_pad_mm,
        default_via_pad_mm=default_via_pad_mm,
        min_clearance_mm=min_clearance_mm,
        track_to_track_mm=track_to_track_mm,
        hole_clearance_mm=hole_clearance_mm,
        min_trace_width_mm=min_trace_width_mm,
        default_trace_width_mm=default_trace_width_mm,
        source="jlc_rule",
        edge_clearance_mm=edge_clearance_mm,
        min_annular_ring_mm=min_annular_ring_mm,
        solder_mask_expansion_mm=(
            solder_mask_expansion_mm
            if solder_mask_expansion_mm is not None
            else DEFAULT_SOLDER_MASK_EXPANSION_MM
        ),
        via_solder_mask_expansion_mm=(
            via_solder_mask_expansion_mm
            if via_solder_mask_expansion_mm is not None
            else DEFAULT_VIA_TENT_EXPANSION_MM
        ),
        min_track_angle_deg=min_track_angle_deg,
    )


def _assemble_board(
    state: _ParsedBoardState,
    default_name: str,
    max_chord_error_mm: float,
) -> BoardGeometry:
    meta = next(iter(state.records["META"].values()), {})
    board_name = str(meta.get("title") or "").strip() or default_name
    if board_name.upper() == "PCB" and default_name:
        board_name = default_name

    pref = next(iter(state.records["PREFERENCE"].values()), {})
    raw_pref_cfg = pref.get("preferenceConfig")
    stackup_preset = (
        str(raw_pref_cfg).strip()
        if isinstance(raw_pref_cfg, str) and raw_pref_cfg.strip()
        else None
    )

    layer_id_to_name, copper_ids, stackup = _build_layers_and_stackup(
        state.records["LAYER"], state.records["LAYER_PHYS"]
    )
    plane_ids = set()
    for rid, layer in state.records["LAYER"].items():
        if str(layer.get("layerType", "")).upper() in {"PLANE", "INNER_PLANE"}:
            key = _parse_keyed_id(rid)
            plane_ids.add(layer.get("layerId", key[1] if len(key) >= 2 else None))
    copper_layers = [layer for layer in stackup if layer.kind == "copper"]
    top_copper_name = copper_layers[0].name
    bot_copper_name = copper_layers[-1].name

    def layer_name(lid: int) -> str:
        return layer_id_to_name.get(lid, f"Layer_{lid}")

    # Nets
    net_names: set[str] = set()
    for rid in state.records["NET"]:
        key = _parse_keyed_id(rid)
        if len(key) >= 2 and isinstance(key[1], str) and key[1]:
            net_names.add(key[1])

    traces: list[TraceSegment] = []
    polygons: list[CopperPolygon] = []
    vias: list[Via] = []
    pads: list[Pad] = []
    keepouts: list[KeepoutRegion] = []
    components: list[Component] = []
    pours: list[PourRegion] = []
    silkscreen_texts: list[SilkscreenText] = []
    outline_paths: list[tuple[Point2D, ...]] = []
    parse_warnings: list[str] = []
    if state.skipped_pcb_docs:
        if state.selected_pcb_ordinal > 1:
            parse_warnings.append(
                f"Multiple PCB documents: skipped empty placeholder PCB(s) and loaded PCB "
                f"{state.selected_pcb_ordinal} of {state.skipped_pcb_docs + 1}. "
                "Select a PCB explicitly to inspect another document."
            )
        else:
            parse_warnings.append(
                f"Multiple PCB documents: loaded only the first of {state.skipped_pcb_docs + 1}. "
                "Select a PCB explicitly to inspect another document."
            )

    # LINE -> TraceSegment (and Layer 11 board-outline segments)
    for pl in state.records["LINE"].values():
        lid = int(pl.get("layerId", 0))
        if lid == 11:
            if any(pl.get(k) is None for k in ("startX", "startY", "endX", "endY")):
                continue
            p1 = (epcb2_units_to_mm(pl["startX"]), epcb2_units_to_mm(pl["startY"]))
            p2 = (epcb2_units_to_mm(pl["endX"]), epcb2_units_to_mm(pl["endY"]))
            if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) > 1.0e-9:
                outline_paths.append((p1, p2))
            continue
        if lid not in copper_ids:
            continue
        net = str(pl.get("netName") or "")
        if lid in plane_ids and not net:
            continue  # Native plane split boundary; the copper is in LAYER_FILL.
        if net:
            net_names.add(net)
        p1 = (epcb2_units_to_mm(pl["startX"]), epcb2_units_to_mm(pl["startY"]))
        p2 = (epcb2_units_to_mm(pl["endX"]), epcb2_units_to_mm(pl["endY"]))
        if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) <= 1.0e-9:
            continue
        width_mm = max(epcb2_units_to_mm(pl.get("width", 0.0)), 1.0e-4)
        traces.append(
            TraceSegment(
                net=net,
                layer=layer_name(lid),
                start_mm=p1,
                end_mm=p2,
                width_mm=width_mm,
                editable=not (pl.get("locked") or pl.get("primitiveLock") or pl.get("lock")),
            )
        )

    # ARC -> tessellated TraceSegments (and Layer 11 board-outline arcs)
    next_arc_id = 1
    for pl in state.records["ARC"].values():
        lid = int(pl.get("layerId", 0))
        if lid == 11:
            if any(pl.get(k) is None for k in ("startX", "startY", "endX", "endY")):
                continue
            p1 = (epcb2_units_to_mm(pl["startX"]), epcb2_units_to_mm(pl["startY"]))
            p2 = (epcb2_units_to_mm(pl["endX"]), epcb2_units_to_mm(pl["endY"]))
            angle = float(pl.get("angle", 0.0))
            pts = (p1, *_tessellate_arc_mm(p1, p2, angle, max_chord_error_mm))
            if len(pts) >= 2:
                outline_paths.append(pts)
            continue
        if lid not in copper_ids:
            continue
        net = str(pl.get("netName") or "")
        if lid in plane_ids and not net:
            continue
        if net:
            net_names.add(net)
        p1 = (epcb2_units_to_mm(pl["startX"]), epcb2_units_to_mm(pl["startY"]))
        p2 = (epcb2_units_to_mm(pl["endX"]), epcb2_units_to_mm(pl["endY"]))
        angle = float(pl.get("angle", 0.0))
        width_mm = max(epcb2_units_to_mm(pl.get("width", 0.0)), 1.0e-4)
        pts = [p1, *_tessellate_arc_mm(p1, p2, angle, max_chord_error_mm)]
        chords = [
            (a, b)
            for a, b in zip(pts, pts[1:], strict=False)
            if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0e-9
        ]
        if not chords:
            continue
        arc_mid, arc_len = _arc_midpoint_and_length_mm(p1, p2, angle)
        aid = next_arc_id
        next_arc_id += 1
        per_chord_len = arc_len / len(chords)
        lname = layer_name(lid)
        for a, b in chords:
            traces.append(
                TraceSegment(
                    net=net,
                    layer=lname,
                    start_mm=a,
                    end_mm=b,
                    width_mm=width_mm,
                    editable=False,
                    is_arc=True,
                    arc_id=aid,
                    arc_mid_mm=arc_mid,
                    arc_length_mm=per_chord_len,
                )
            )

    # VIA -> Via
    for pl in state.records["VIA"].values():
        net = str(pl.get("netName") or "")
        if net:
            net_names.add(net)
        start_lid = pl.get("startLayerId")
        end_lid = pl.get("endLayerId")
        s_layer = (
            layer_name(int(start_lid))
            if isinstance(start_lid, int) and int(start_lid) in copper_ids
            else top_copper_name
        )
        e_layer = (
            layer_name(int(end_lid))
            if isinstance(end_lid, int) and int(end_lid) in copper_ids
            else bot_copper_name
        )
        drill_mm = max(epcb2_units_to_mm(pl.get("holeDiameter", 8.0)), 1.0e-3)
        pad_mm = max(epcb2_units_to_mm(pl.get("viaDiameter", 14.0)), drill_mm)
        # `padcheck.js`: a null `topSolderExpansion` means the rule default (tented).
        via_mask_mm = _parse_mask_expansion_mm(
            _first_present(
                (pl,),
                (
                    "topSolderExpansion",
                    "bottomSolderExpansion",
                    "solderMaskExpansion",
                    "maskExpansion",
                ),
            )
        )
        if via_mask_mm is None:
            for flag_key in ("tented", "solderMaskTenting", "coverOil", "isTenting"):
                if isinstance(pl.get(flag_key), bool):
                    via_mask_mm = (
                        DEFAULT_VIA_TENT_EXPANSION_MM
                        if pl[flag_key]
                        else DEFAULT_SOLDER_MASK_EXPANSION_MM
                    )
                    break
        vias.append(
            Via(
                net=net,
                x_mm=epcb2_units_to_mm(pl["centerX"]),
                y_mm=epcb2_units_to_mm(pl["centerY"]),
                drill_mm=drill_mm,
                pad_mm=pad_mm,
                start_layer=s_layer,
                end_layer=e_layer,
                solder_mask_expansion_mm=via_mask_mm,
            )
        )

    # POUR -> PourRegion (index by pour_id for POURED join)
    pour_by_id: dict[str, PourRegion] = {}
    for pour_id, pl in state.records["POUR"].items():
        lid = int(pl.get("layerId", 0))
        if lid not in copper_ids:
            continue
        net = str(pl.get("netName") or "")
        if net:
            net_names.add(net)
        subpaths = _parse_path_list(pl.get("path", []), EPCB2_UNIT_MIL, max_chord_error_mm)
        ext = subpaths[0] if subpaths else ()
        region = PourRegion(
            pour_id=pour_id,
            net=net,
            layer=layer_name(lid),
            exterior_mm=ext,
            name=str(pl.get("name") or ""),
            order=int(pl.get("order") or 0),
        )
        pours.append(region)
        pour_by_id[pour_id] = region

    # POURED -> CopperPolygon (fill=True) + thermal-relief spoke TraceSegments (fill=False)
    for rid, pl in state.records["POURED"].items():
        key = _parse_keyed_id(rid)
        if len(key) < 2:
            continue
        pour_id = str(key[1])
        parent_pour = pour_by_id.get(pour_id)
        if parent_pour is None:
            continue
        pour_fills = pl.get("pourFill")
        if not isinstance(pour_fills, list) or not pour_fills:
            continue

        decoded_fills = []
        for item in pour_fills:
            if not isinstance(item, dict):
                continue
            stroke = None if item.get("fill", True) else float(item.get("strokeWidth") or 0.0)
            if stroke is not None and stroke <= 0.0:
                continue
            paths = _parse_path_list(
                item.get("path"), EPCB2_POURED_UNIT_MIL, max_chord_error_mm
            )
            decoded_fills.append((stroke, paths))
        unit_mil, unit_reason = _infer_poured_unit_mil(
            parent_pour.exterior_mm, (path for _, paths in decoded_fills for path in paths)
        )
        if unit_reason is not None:
            parse_warnings.append(
                f"POURED {pour_id!r} (net={parent_pour.net!r}, layer={parent_pour.layer!r}): "
                f"poured-copper unit inference ambiguous ({unit_reason}); "
                f"assumed default {unit_mil:g}-mil units."
            )
        coordinate_scale = unit_mil / EPCB2_POURED_UNIT_MIL
        for stroke, paths in decoded_fills:
            if coordinate_scale != 1.0:
                paths = [
                    tuple((x * coordinate_scale, y * coordinate_scale) for x, y in path)
                    for path in paths
                ]
            if stroke is None:
                polygons.extend(
                    _rings_to_copper_polygons(paths, net=parent_pour.net, layer=parent_pour.layer)
                )
            else:
                stroke_w_mm = stroke * unit_mil * MIL_TO_MM
                traces.extend(
                    TraceSegment(
                        net=parent_pour.net,
                        layer=parent_pour.layer,
                        start_mm=a,
                        end_mm=b,
                        width_mm=stroke_w_mm,
                        editable=False,
                    )
                    for pts in paths
                    for a, b in zip(pts, pts[1:], strict=False)
                    if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0e-9
                )

    def add_copper_fill(pl: dict[str, Any], lid: int, *, arc_angle_scale: float = 1.0) -> None:
        if lid in copper_ids:
            net = str(pl.get("netName") or "")
            if net:
                net_names.add(net)
            rings = _parse_path_list(
                pl.get("path"),
                EPCB2_UNIT_MIL,
                max_chord_error_mm,
                arc_angle_scale=arc_angle_scale,
            )
            polygons.extend(_rings_to_copper_polygons(rings, net=net, layer=layer_name(lid)))

    # FILL and TEARDROP are filled copper, with coordinates in mil and arcs in degrees.
    for record_type in ("FILL", "TEARDROP"):
        for pl in state.records[record_type].values():
            add_copper_fill(pl, int(pl.get("layerId", 0)))

    # Generated negative-plane copper uses mil coordinates and tenths of a degree for ARC.
    for rid, pl in state.records["LAYER_FILL"].items():
        key = _parse_keyed_id(rid)
        fills = pl.get("fill")
        if len(key) >= 2 and isinstance(key[1], int) and isinstance(fills, list):
            for fill in fills:
                if isinstance(fill, dict):
                    add_copper_fill(fill, key[1], arc_angle_scale=0.1)

    # REGION -> KeepoutRegion (PROHIBIT keepouts)
    for pl in state.records["REGION"].values():
        rtype = str(pl.get("regionType") or "").upper()
        prohibit = tuple(str(x).upper() for x in (pl.get("prohibitType") or ()) if x)
        if rtype != "PROHIBIT" and not prohibit:
            continue
        lid = int(pl.get("layerId", 12))
        lname = layer_name(lid)
        reason = f"{rtype.lower()}:{','.join(prohibit).lower()}" if prohibit else "prohibit"
        rings = _parse_path_list(pl.get("path", []), EPCB2_UNIT_MIL, max_chord_error_mm)
        for ring in rings:
            if len(ring) >= 3:
                closed = ring if ring[0] == ring[-1] else (*ring, ring[0])
                keepouts.append(
                    KeepoutRegion(
                        layer=lname,
                        exterior_mm=closed,
                        reason=reason,
                        prohibit_types=prohibit,
                    )
                )

    # POLY -> BoardOutline (BOARD_OUTLINE / layer 11) & copper polylines
    for pl in state.records["POLY"].values():
        ptype = str(pl.get("polyType") or "").upper()
        lid = int(pl.get("layerId", 0))
        if ptype == "BOARD_OUTLINE" or lid == 11:
            outline_paths.extend(
                _parse_path_list(pl.get("path", []), EPCB2_UNIT_MIL, max_chord_error_mm)
            )
        elif lid in copper_ids:
            net = str(pl.get("netName") or "")
            if lid in plane_ids and not net:
                continue
            if net:
                net_names.add(net)
            width_mm = max(epcb2_units_to_mm(pl.get("width", 0.0)), 1.0e-4)
            subpaths = _parse_path_list(pl.get("path", []), EPCB2_UNIT_MIL, max_chord_error_mm)
            lname = layer_name(lid)
            for pts in subpaths:
                for a, b in zip(pts, pts[1:], strict=False):
                    if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0e-9:
                        traces.append(
                            TraceSegment(
                                net=net, layer=lname, start_mm=a, end_mm=b,
                                width_mm=width_mm, editable=False,
                            )
                        )

    outline = _assemble_outline(outline_paths)

    # STRING -> SilkscreenText (Layer 3 Top Silkscreen / Layer 4 Bottom Silkscreen)
    for pl in state.records["STRING"].values():
        lid = int(pl.get("layerId", 0))
        if lid not in (3, 4):
            continue
        text = str(pl.get("text") or pl.get("content") or pl.get("string") or "").strip()
        if not text:
            continue
        x_mm = epcb2_units_to_mm(pl.get("x", pl.get("centerX", 0.0)))
        y_mm = epcb2_units_to_mm(pl.get("y", pl.get("centerY", 0.0)))
        font_size_mm = max(
            epcb2_units_to_mm(pl.get("fontSize") or pl.get("height") or 60.0), 0.1
        )
        angle_deg = float(pl.get("angle", pl.get("rotation", 0.0)) or 0.0)
        raw_origin = pl.get("origin", pl.get("align"))
        if isinstance(raw_origin, int) and not isinstance(raw_origin, bool):
            origin = (
                _PCB_TEXT_ALIGN[raw_origin]
                if 0 <= raw_origin < len(_PCB_TEXT_ALIGN)
                else "CENTER_MIDDLE"
            )
        else:
            origin = str(raw_origin or "CENTER_MIDDLE")
        silkscreen_texts.append(
            SilkscreenText(
                layer=layer_name(lid),
                text=text,
                x_mm=x_mm,
                y_mm=y_mm,
                font_size_mm=font_size_mm,
                angle_deg=angle_deg,
                origin=origin,
            )
        )

    # ATTR -> component attributes map
    comp_attrs: dict[str, dict[str, str]] = {}
    for pl in state.records["ATTR"].values():
        parent_id = str(pl.get("parentId") or "")
        key_name = str(pl.get("key") or "")
        if parent_id and key_name:
            comp_attrs.setdefault(parent_id, {})[key_name] = str(pl.get("value") or "")

    # COMPONENT -> Component
    comp_placements: dict[str, _FootprintPlacement] = {}
    comps_by_id: dict[str, Component] = {}
    fp_graphics = {
        uid: [
            (
                pl["layerId"], _footprint_graphic_paths(kind, pl, max_chord_error_mm),
                epcb2_units_to_mm(pl.get("width", 0)), kind == "FILL",
            )
            for (kind, _), pl in graphics.items()
        ]
        for uid, graphics in state.fp_graphics.items()
    }
    for comp_id, pl in state.records["COMPONENT"].items():
        attrs = comp_attrs.get(comp_id, {})
        inline_attrs = pl.get("attrs") if isinstance(pl.get("attrs"), dict) else {}
        refdes = attrs.get("Designator") or str(inline_attrs.get("Designator") or "") or comp_id
        lid = int(pl.get("layerId", 1))
        dev_uid = str(attrs.get("Device") or inline_attrs.get("Device") or "")
        fp_uid = (
            attrs.get("Footprint")
            or str(inline_attrs.get("Footprint") or "")
            or (state._device_attrs.get(dev_uid, {}).get("Footprint", "") if dev_uid else "")
        )
        ox, oy = state.fp_origins_mil.get(fp_uid, (0.0, 0.0))
        placement = _FootprintPlacement(
            anchor_mm=(epcb2_units_to_mm(pl.get("x", 0)), epcb2_units_to_mm(pl.get("y", 0))),
            origin_mm=(epcb2_units_to_mm(ox), epcb2_units_to_mm(oy)),
            angle=float(pl.get("angle", 0)),
            bottom=(lid == 2),
        )
        comp_placements[comp_id] = placement
        graphics = fp_graphics.get(fp_uid, [])
        has_silk = any(g_lid == 3 and paths for g_lid, paths, _, _ in graphics)
        outline_graphics = []
        for g_lid, paths, width, filled in graphics:
            if not paths or (g_lid == 48 and has_silk):
                continue
            on_other_side = g_lid == 4
            graphic_layer = layer_name(2 if placement.bottom != on_other_side else 1)
            outline_graphics.append(FootprintGraphic(
                graphic_layer, tuple(placement.transform(path) for path in paths), width, filled,
            ))
        from .device_fields import _device_attributes

        merged = {**inline_attrs, **attrs}
        model_3d = state.resolve_3d_binding(merged, fp_uid)
        comp = Component(
            attributes=_device_attributes(merged),
            dnp=str(merged.get("DNP", "")).lower() in {"true", "1", "yes"},
            refdes=refdes,
            component_id=comp_id,
            layer=layer_name(lid),
            x_mm=placement.anchor_mm[0],
            y_mm=placement.anchor_mm[1],
            angle_deg=placement.angle,
            footprint=fp_uid,
            value=str(merged.get("Value") or merged.get("Name") or ""),
            part_class=str(inline_attrs.get("JLCPCB Part Class") or ""),
            footprint_name=state.fp_names.get(fp_uid, ""),
            footprint_graphics=tuple(outline_graphics),
            model_3d=model_3d,
        )
        comps_by_id[comp_id] = comp
        components.append(comp)

    # Index footprint pads by (fp_uuid, pad_eid) and fallback (fp_uuid, pin_num)
    fp_pads_by_num: dict[str, dict[str, dict[str, Any]]] = {}
    for fp_uid, pad_map in state.fp_pads.items():
        by_num: dict[str, dict[str, Any]] = {}
        for pad_pl in pad_map.values():
            num = str(pad_pl.get("num") or "")
            if num and num not in by_num:
                by_num[num] = pad_pl
        fp_pads_by_num[fp_uid] = by_num

    # PAD_NET -> Pad (+ synthetic Via for plated THT pads)
    fallback_pad_count = 0
    for rid, pl in state.records["PAD_NET"].items():
        key = _parse_keyed_id(rid)
        if len(key) < 3:
            continue
        comp_id = str(key[1])
        pin_num = str(key[2])
        pad_eid = str(key[3]) if len(key) >= 4 else ""
        net = str(pl.get("padNet") or "")
        if net:
            net_names.add(net)

        comp = comps_by_id.get(comp_id)
        if comp is None:
            continue
        placement = comp_placements[comp_id]
        comp_lid = int(state.records["COMPONENT"][comp_id].get("layerId", 1))
        fp_uid = comp.footprint

        fp_pad = state.fp_pads.get(fp_uid, {}).get(pad_eid)
        if fp_pad is None and fp_uid:
            fp_pad = fp_pads_by_num.get(fp_uid, {}).get(pin_num)

        if fp_pad is not None:
            fp_pad_lid = int(fp_pad.get("layerId", 1))
            eff_lid = _resolve_pad_layer_id(fp_pad_lid, comp_lid)
            pad = _decode_pad(
                fp_pad, placement, ref=comp.refdes, pin=pin_num, net=net, layer=layer_name(eff_lid),
            )
            is_tht = pad.plated and (eff_lid == 12 or pad.drill_mm > 0.0)
        else:
            size = epcb2_units_to_mm(20.0)
            pad = Pad(
                comp.refdes, pin_num, net, comp.layer, comp.x_mm, comp.y_mm,
                size, size, is_placeholder=True,
            )
            is_tht = False
            if net:
                fallback_pad_count += 1

        pads.append(pad)
        if is_tht and net and len(copper_layers) >= 2:
            eff_drill = max(pad.drill_mm, 0.2)
            vias.append(
                Via(
                    net=net,
                    x_mm=pad.x_mm,
                    y_mm=pad.y_mm,
                    drill_mm=eff_drill,
                    pad_mm=max(pad.width_mm, pad.height_mm, eff_drill + 0.2),
                    start_layer=top_copper_name,
                    end_layer=bot_copper_name,
                    is_tht_pad=True,
                )
            )

    # Standalone PCB PAD records (free pads outside footprints)
    for rid, pl in state.records["PAD"].items():
        net = str(pl.get("netName") or "")
        if net:
            net_names.add(net)
        lid = int(pl.get("layerId", 1))
        pad = _decode_pad(
            pl, _FootprintPlacement(), ref=str(pl.get("refdes") or "PAD"),
            pin=str(pl.get("num") or rid), net=net, layer=layer_name(lid),
        )
        pads.append(pad)
        if pad.plated and (lid == 12 or pad.drill_mm > 0.0) and net and len(copper_layers) >= 2:
            eff_drill = max(pad.drill_mm, 0.2)
            vias.append(
                Via(
                    net=net,
                    x_mm=pad.x_mm,
                    y_mm=pad.y_mm,
                    drill_mm=eff_drill,
                    pad_mm=max(pad.width_mm, pad.height_mm, eff_drill + 0.2),
                    start_layer=top_copper_name,
                    end_layer=bot_copper_name,
                    is_tht_pad=True,
                )
            )

    if fallback_pad_count > 0:
        parse_warnings.append(
            f"Footprint library missing for {fallback_pad_count} pads; fell back to component "
            "centers. Export a full .epro2/.eprj3 archive for accurate pad coordinates."
        )

    nets = {name: _classify_net(name, net_names) for name in sorted(net_names)}
    design_rules = _parse_board_design_rules(state.records["RULE"])

    board = BoardGeometry(
        name=board_name,
        source_eda="jlc-eprj3",
        stackup=stackup,
        nets=nets,
        polygons=polygons,
        traces=traces,
        vias=vias,
        pads=pads,
        keepouts=keepouts,
        components=components,
        outline=outline,
        pours=pours,
        layer_id_to_name=layer_id_to_name,
        parse_warnings=parse_warnings,
        stackup_preset=stackup_preset,
        design_rules=design_rules,
        silkscreen_texts=silkscreen_texts,
    )
    from eprjphys.core.interface_profiles import parse_net_class

    groups = {}
    rules = {}
    for rid, pl in state.records["NET"].items():
        key = _parse_keyed_id(rid)
        n = pl.get("netClass") or pl.get("netClassName")
        if isinstance(n, str) and len(key) > 1:
            groups.setdefault(n, set()).add(key[1])
    for kind in ("NET_CLASS", "NETCLASS", "RULE"):
        for pl in state.records[kind].values():
            name = pl.get("netClass") or pl.get("name")
            if not isinstance(name, str):
                continue
            members = pl.get("nets") or pl.get("netNames") or []
            if isinstance(members, list):
                groups.setdefault(name, set()).update(n for n in members if isinstance(n, str))
            rules.setdefault(name, {}).update(pl)
    board.net_classes = [
        parse_net_class(n, ns, rules.get(n)) for n, ns in sorted(groups.items()) if ns
    ]
    summary = summarize_unassigned_copper(board)
    if summary.is_mostly_unassigned:
        board.parse_warnings.append(summary.warning)
    return board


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
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"JLC EDA project path does not exist: {target}")

    is_zip_archive = False
    if target.is_file() and target.suffix.lower() == ".eprj3":
        if _is_jlc_zip_file(target):
            is_zip_archive = True
        elif (
            any((target.parent / sub).is_dir() for sub in ("sch", "pcb", "SCH", "PCB"))
            or any(target.parent.glob("*.epcb2"))
            or any(target.parent.glob("*.epru"))
        ):
            target = target.parent
        else:
            raise ValueError(
                f"Invalid .eprj3 file '{target.name}': expected a packaged ZIP archive "
                "or a folder-format project index."
            )
    state = _ParsedBoardState()
    default_name = target.stem

    def select_file(files):
        if pcb_member is None:
            candidates = sorted(files, key=lambda p: p.stat().st_size, reverse=True)
            if len(candidates) > 1 and candidates[0].suffix.lower() == ".epru":
                for candidate in candidates:
                    with candidate.open("rb") as stream:
                        if _contains_pcb(stream):
                            return candidate
                raise ValueError(f"No PCB document section found in {target.name}")
            return candidates[0]
        for f in files:
            if f.relative_to(target).as_posix() == pcb_member:
                return f
        raise ValueError("PCB file changed. Refresh the PCB directory.")

    def select_archive_member(files):
        if pcb_member is None:
            return max(files, key=lambda i: i.file_size)
        choices = [i for i in files if i.filename == pcb_member]
        if len(choices) != 1:
            raise ValueError("Missing or ambiguous PCB member. Refresh the PCB directory.")
        return choices[0]

    if target.is_dir():
        proj_json = target / "project.json"
        if proj_json.is_file():
            state.ingest_project_json(proj_json.read_bytes())
        for edev in sorted(target.rglob("*.edev2")):
            with edev.open("rb") as fh:
                state.ingest_stream(
                    fh, default_doc_type="DEVICE", default_fp_uuid=edev.stem
                )
        epcb_files = sorted(target.rglob("*.epcb2"))
        if not epcb_files:
            epru_files = sorted(target.rglob("*.epru"))
            if not epru_files:
                raise FileNotFoundError(
                    f"No .epcb2 or .epru board file found inside directory: {target}"
                )
            board_file = select_file(epru_files)
            with board_file.open("rb") as fh:
                state.ingest_stream(fh, default_doc_type=None, pcb_ordinal=pcb_ordinal)
            if not state.seen_pcb_dochead:
                raise ValueError(f"No PCB document section found in {board_file.name}")
        else:
            # Ingest optional footprint files first so PAD_NET resolves exact pad coords.
            for efoo in sorted(target.rglob("*.efoo2")):
                with efoo.open("rb") as fh:
                    state.ingest_stream(
                        fh, default_doc_type="FOOTPRINT", default_fp_uuid=efoo.stem
                    )
            board_file = select_file(epcb_files)
            with board_file.open("rb") as fh:
                state.ingest_stream(fh, default_doc_type="PCB", pcb_ordinal=pcb_ordinal)
            if not state.seen_pcb_dochead and state.valid_pcb_records == 0:
                raise ValueError(f"No valid JLC PCB records found in {board_file.name}")
    elif is_zip_archive or target.suffix.lower() in _JLC_ARCHIVE_SUFFIXES:
        from eprjphys.core.vault_crypto import board_zip_source

        with zipfile.ZipFile(board_zip_source(target), "r") as zf:
            infos = zf.infolist()
            for info in infos:
                _validate_zip_member(info.filename)

            epru_members = [i for i in infos if i.filename.lower().endswith(".epru")]
            epcb_members = [i for i in infos if i.filename.lower().endswith(".epcb2")]
            efoo_members = [i for i in infos if i.filename.lower().endswith(".efoo2")]
            edev_members = [i for i in infos if i.filename.lower().endswith(".edev2")]
            proj_members = [
                i for i in infos if PurePosixPath(i.filename).name.lower() == "project.json"
            ]
            budget = _ZipByteBudget()
            for info in proj_members:
                _check_zip_archive_metadata([info])
                raw_chunks = list(_iter_guarded_zip_lines(zf, info, budget))
                state.ingest_project_json(b"".join(raw_chunks))
            if edev_members:
                _check_zip_archive_metadata(edev_members)
                for info in edev_members:
                    state.ingest_stream(
                        _iter_guarded_zip_lines(zf, info, budget),
                        default_doc_type="DEVICE",
                        default_fp_uuid=PurePosixPath(info.filename).stem,
                    )
            if pcb_member is not None and pcb_member.lower().endswith(".epcb2"):
                epru_members = []
            elif pcb_member is None and epru_members and (len(epru_members) > 1 or epcb_members):
                # An archive can have a larger sheet-only member or an independent
                # .epcb2. Keep discovery and loading consistent without mixing libraries.
                _check_zip_archive_metadata(epru_members)
                for info in sorted(epru_members, key=lambda i: i.file_size, reverse=True):
                    with closing(_iter_guarded_zip_lines(zf, info, budget)) as stream:
                        if _contains_pcb(stream):
                            epru_members = [info]
                            break
                else:
                    if not epcb_members:
                        raise ValueError(f"No PCB document section found in archive {target.name}")
                    epru_members = []
            if epru_members:
                primary = select_archive_member(epru_members)
                _check_zip_archive_metadata([*efoo_members, primary])
                for info in efoo_members:
                    state.ingest_stream(
                        _iter_guarded_zip_lines(zf, info, budget),
                        default_doc_type="FOOTPRINT",
                        default_fp_uuid=PurePosixPath(info.filename).stem,
                    )
                state.ingest_stream(
                    _iter_guarded_zip_lines(zf, primary, budget), default_doc_type=None,
                    pcb_ordinal=pcb_ordinal,
                )
                if not state.seen_pcb_dochead:
                    raise ValueError(
                        f"No PCB document section found in archive {target.name} "
                        "(schematic-only export?)."
                    )
            elif epcb_members:
                primary = select_archive_member(epcb_members)
                _check_zip_archive_metadata([*efoo_members, primary])
                for info in efoo_members:
                    state.ingest_stream(
                        _iter_guarded_zip_lines(zf, info, budget),
                        default_doc_type="FOOTPRINT",
                        default_fp_uuid=PurePosixPath(info.filename).stem,
                    )
                state.ingest_stream(
                    _iter_guarded_zip_lines(zf, primary, budget), default_doc_type="PCB",
                    pcb_ordinal=pcb_ordinal,
                )
                if not state.seen_pcb_dochead and state.valid_pcb_records == 0:
                    raise ValueError(f"No valid JLC PCB records found in {primary.filename}")
            else:
                raise ValueError(
                    f"Archive {target.name} contains neither .epru nor .epcb2 board files."
                )
    else:
        suffix = target.suffix.lower()
        if suffix not in _JLC_STREAM_SUFFIXES:
            raise ValueError(
                f"Unsupported board file format '{suffix or '<none>'}' for {target.name}; "
                "expected .epro2, .eprj3, .epcb2, .epru, or .kicad_pcb."
            )
        default_doc = None if suffix == ".epru" else "PCB"
        from eprjphys.core.vault_crypto import open_board_stream

        with open_board_stream(target) as fh:
            state.ingest_stream(fh, default_doc_type=default_doc, pcb_ordinal=pcb_ordinal)
        if suffix == ".epru" and not state.seen_pcb_dochead:
            raise ValueError(f"No PCB document section found in {target.name}")
        if not state.seen_pcb_dochead and state.valid_pcb_records == 0:
            raise ValueError(f"No valid JLC PCB records found in {target.name}")

    return _assemble_board(
        state, default_name=default_name, max_chord_error_mm=arc_max_chord_error_mm
    )
