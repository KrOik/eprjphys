"""JLC EDA Pro (.eprj3 / .epro2 / lceda-pro CLI) parser and discovery utilities."""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from shapely.geometry import MultiPolygon, Polygon
from shapely.validation import make_valid

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    KeepoutRegion,
    NetInfo,
    Pad,
    Point2D,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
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
        "NET",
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
        "REGION",
        "POLY",
        "META",
        "PREFERENCE",
    }
)
_COPPER_LAYER_TYPES: frozenset[str] = frozenset(
    {"TOP", "BOTTOM", "SIGNAL", "PLANE", "INNER", "INNER_PLANE"}
)
_DEFAULT_LAYER_NAMES: dict[int, str] = {
    1: "Top Layer",
    2: "Bottom Layer",
    11: "Board Outline Layer",
    12: "Multi-Layer",
}

_GND_NET_RE = re.compile(
    r"^(?:[ADP]?GND(?:_|\b|$)\w*|GND\w*|VSS\w*|COM)$",
    re.I,
)
_POWER_NET_RE = re.compile(
    r"^(?:[+-]?\d+(?:[._V]\d*)?V\d*(?:_|\b|$)"
    r"|(?:A|D|P|IO|SYS|CORE)?V(?:CC|DD|BUS|BAT|IN|OUT|SYS|CORE|REF|PP|TT|MEM|IO|REG)\w*"
    r"|P\d+V\d*\w*"
    r"|SYS_\d+V\w*)",
    re.I,
)
_HIGH_SPEED_NET_RE = re.compile(
    r"(?:_[PN]$|(?<![A-Z])D[PM](?![A-Z])|CLK|DQS|DQ\d|MIPI|PCIE|HDMI|USB|ETH|RGMII|SDIO|SPI|SCLK|MDIO|SERDES|LVDS|EDP|DP\d)",
    re.I,
)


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


def _classify_net(name: str) -> NetInfo:
    is_ground = bool(_GND_NET_RE.match(name))
    is_power = (not is_ground) and bool(_POWER_NET_RE.match(name))
    is_hs = (not is_ground) and (not is_power) and bool(_HIGH_SPEED_NET_RE.search(name))
    return NetInfo(name=name, is_power=is_power, is_ground=is_ground, is_high_speed=is_hs)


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
                    angle = float(tokens[i + 1])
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
) -> list[tuple[Point2D, ...]]:
    """Decode either a single path token array or a list of subpaths."""
    if not isinstance(raw_path, list) or not raw_path:
        return []
    if isinstance(raw_path[0], list):
        out: list[tuple[Point2D, ...]] = []
        for sub in raw_path:
            if isinstance(sub, list):
                pts = _parse_single_subpath(sub, unit_mil, max_chord_error_mm)
                if pts:
                    out.append(pts)
        return out
    pts = _parse_single_subpath(raw_path, unit_mil, max_chord_error_mm)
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
        if not poly.is_valid:
            poly = make_valid(poly)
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
        rep = poly.representative_point()
        for j in range(i - 1, -1, -1):
            if flat[j].covers(rep):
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
            combined = Polygon(ext, holes=holes_by_parent.get(i, ()))
            if not combined.is_valid:
                combined = make_valid(combined)
            result.extend(_polygon_to_copper_polygons(combined, net=net, layer=layer))
    return result


def _infer_poured_unit_mil(
    pour_exterior_mm: tuple[Point2D, ...] | None,
    poured_items: list[dict[str, Any]],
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

    xs: list[float] = []
    ys: list[float] = []
    for item in poured_items:
        for sub in item.get("path", ()):
            if not isinstance(sub, list):
                continue
            i = 0
            while i < len(sub):
                tok = sub[i]
                if isinstance(tok, str):
                    i += 2 if tok.upper() in ("ARC", "CARC") else 1
                elif (
                    isinstance(tok, (int, float))
                    and i + 1 < len(sub)
                    and isinstance(sub[i + 1], (int, float))
                ):
                    xs.append(float(tok))
                    ys.append(float(sub[i + 1]))
                    i += 2
                    if len(xs) >= 32:
                        break
                else:
                    i += 1
            if len(xs) >= 32:
                break
        if len(xs) >= 32:
            break

    if not xs:
        return EPCB2_POURED_UNIT_MIL, "fill paths contain no coordinates"

    tol = max(1.0, 0.15 * pour_span)
    raw_min_x, raw_max_x = min(xs), max(xs)
    raw_min_y, raw_max_y = min(ys), max(ys)

    b10 = (
        raw_min_x * EPCB2_POURED_UNIT_MIL * MIL_TO_MM,
        raw_min_y * EPCB2_POURED_UNIT_MIL * MIL_TO_MM,
        raw_max_x * EPCB2_POURED_UNIT_MIL * MIL_TO_MM,
        raw_max_y * EPCB2_POURED_UNIT_MIL * MIL_TO_MM,
    )
    b1 = (
        raw_min_x * EPCB2_UNIT_MIL * MIL_TO_MM,
        raw_min_y * EPCB2_UNIT_MIL * MIL_TO_MM,
        raw_max_x * EPCB2_UNIT_MIL * MIL_TO_MM,
        raw_max_y * EPCB2_UNIT_MIL * MIL_TO_MM,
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


def _iter_record_lines(stream: Iterable[bytes]) -> Iterator[tuple[str, str]]:
    """Yield `(header_str, payload_str)` pairs from `{header}||{payload}|` lines."""
    for raw in stream:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line or "||" not in line:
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


class _ParsedBoardState:
    """Mutable accumulator for streaming JLC EDA `.epcb2` / `.epru` ingestion."""

    def __init__(self) -> None:
        self.decoder = json.JSONDecoder()
        self.seen_pcb_dochead = False
        self.board_title: str | None = None
        self.fp_pads: dict[str, dict[str, dict[str, Any]]] = {}
        self.records: dict[str, dict[str, dict[str, Any]]] = {t: {} for t in _PCB_RECORD_TYPES}

    def ingest_stream(
        self,
        stream: Iterable[bytes],
        *,
        default_doc_type: str | None,
        default_fp_uuid: str | None = None,
    ) -> None:
        current_doc_type = default_doc_type
        current_doc_uuid = default_fp_uuid
        dec = self.decoder

        for h_str, p_str in _iter_record_lines(stream):
            # Fast pre-filter: always inspect DOCHEAD to switch sub-document context.
            if '"DOCHEAD"' in h_str:
                try:
                    hdr = json.loads(h_str)
                except json.JSONDecodeError:
                    continue
                if hdr.get("type") == "DOCHEAD":
                    is_tomb, payload = _decode_payload(dec, p_str)
                    if not is_tomb and isinstance(payload, dict):
                        current_doc_type = str(payload.get("docType") or "")
                        current_doc_uuid = str(payload.get("uuid") or "")
                        if current_doc_type == "PCB":
                            self.seen_pcb_dochead = True
                    continue

            if current_doc_type == "FOOTPRINT":
                if '"PAD"' not in h_str:
                    continue
                try:
                    hdr = json.loads(h_str)
                except json.JSONDecodeError:
                    continue
                if hdr.get("type") != "PAD":
                    continue
                rid = str(hdr.get("id", ""))
                if not current_doc_uuid or not rid:
                    continue
                is_tomb, payload = _decode_payload(dec, p_str)
                fp_map = self.fp_pads.setdefault(current_doc_uuid, {})
                if is_tomb:
                    fp_map.pop(rid, None)
                elif isinstance(payload, dict):
                    fp_map[rid] = payload
                continue

            if current_doc_type != "PCB":
                continue

            try:
                hdr = json.loads(h_str)
            except json.JSONDecodeError:
                continue
            rec_type = hdr.get("type")
            if rec_type not in _PCB_RECORD_TYPES:
                continue
            rid = str(hdr.get("id", ""))
            is_tomb, payload = _decode_payload(dec, p_str)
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
    if phys_entries:
        phys_entries.sort(key=lambda item: (item[0], item[1]))
        copper_z = [z for z, pid, _ in phys_entries if pid in copper_ids]
        z_min = min(copper_z) if copper_z else -1
        z_max = max(copper_z) if copper_z else -1

        seq_index = 1
        diel_count = 0
        seen_cu_ids: set[int] = set()
        for z_idx, phys_id, pl in phys_entries:
            thick_mil = float(pl.get("thickness") or 0.0)
            eps_raw = float(pl.get("permittivity") or 0.0)
            eps = eps_raw if eps_raw > 0.0 else None
            lt_raw = float(pl.get("lossTangent") or pl.get("loss_tangent") or 0.0)
            loss_tan = lt_raw if lt_raw > 0.0 else None
            if phys_id in copper_ids:
                seen_cu_ids.add(phys_id)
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
                        loss_tangent=loss_tan,
                    )
                )
                seq_index += 1

        # Append any active copper layer absent from LAYER_PHYS cleanly.
        for missing_lid in sorted(copper_ids - seen_cu_ids):
            thick_m = oz_to_m(1.0) if missing_lid in (1, 2) else oz_to_m(0.5)
            stackup.append(
                StackupLayer(
                    name=layer_id_to_name[missing_lid],
                    index=seq_index,
                    kind="copper",
                    thickness_m=thick_m,
                    material="copper",
                    layer_id=missing_lid,
                )
            )
            seq_index += 1
    else:
        ordered_cu: list[int] = []
        if 1 in copper_ids:
            ordered_cu.append(1)
        ordered_cu.extend(sorted(lid for lid in copper_ids if lid not in (1, 2)))
        if 2 in copper_ids:
            ordered_cu.append(2)

        seq_index = 1
        for idx, lid in enumerate(ordered_cu):
            thick_m = oz_to_m(1.0) if lid in (1, 2) else oz_to_m(0.5)
            stackup.append(
                StackupLayer(
                    name=layer_id_to_name[lid],
                    index=seq_index,
                    kind="copper",
                    thickness_m=thick_m,
                    material="copper",
                    layer_id=lid,
                )
            )
            seq_index += 1
            if idx + 1 < len(ordered_cu):
                stackup.append(
                    StackupLayer(
                        name=f"FR4_{idx + 1}",
                        index=seq_index,
                        kind="dielectric",
                        thickness_m=0.2e-3,
                        material="FR4",
                        permittivity=4.5,
                    )
                )
                seq_index += 1

    return layer_id_to_name, copper_ids, stackup


def _transform_footprint_pad(
    comp_x_mil: float,
    comp_y_mil: float,
    comp_angle_deg: float,
    comp_on_bottom: bool,
    pad_x_mil: float,
    pad_y_mil: float,
) -> Point2D:
    """Transform footprint-local pad coords into board Y-up mm coordinates.

    Empirically verified to 0.000 mil against real JLC EDA Pro boards:
    - Top layer: rotate `(px, py)` CCW by `comp_angle_deg`.
    - Bottom layer: mirror `py -> -py` first, then rotate CCW by `comp_angle_deg`.
    """
    lx = pad_x_mil
    ly = -pad_y_mil if comp_on_bottom else pad_y_mil
    rad = math.radians(comp_angle_deg)
    ca = math.cos(rad)
    sa = math.sin(rad)
    wx_mil = comp_x_mil + lx * ca - ly * sa
    wy_mil = comp_y_mil + lx * sa + ly * ca
    return (epcb2_units_to_mm(wx_mil), epcb2_units_to_mm(wy_mil))


def _resolve_pad_layer_id(fp_pad_layer_id: int, comp_layer_id: int) -> int:
    if fp_pad_layer_id == 12:
        return 12
    if comp_layer_id == 2:
        if fp_pad_layer_id == 1:
            return 2
        if fp_pad_layer_id == 2:
            return 1
    return fp_pad_layer_id if fp_pad_layer_id in (1, 2) else comp_layer_id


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
    outline: BoardOutline | None = None
    parse_warnings: list[str] = []

    # LINE -> TraceSegment
    for pl in state.records["LINE"].values():
        lid = int(pl.get("layerId", 0))
        if lid not in copper_ids:
            continue
        net = str(pl.get("netName") or "")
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
            )
        )

    # ARC -> tessellated TraceSegments
    for pl in state.records["ARC"].values():
        lid = int(pl.get("layerId", 0))
        if lid not in copper_ids:
            continue
        net = str(pl.get("netName") or "")
        if net:
            net_names.add(net)
        p1 = (epcb2_units_to_mm(pl["startX"]), epcb2_units_to_mm(pl["startY"]))
        p2 = (epcb2_units_to_mm(pl["endX"]), epcb2_units_to_mm(pl["endY"]))
        angle = float(pl.get("angle", 0.0))
        width_mm = max(epcb2_units_to_mm(pl.get("width", 0.0)), 1.0e-4)
        pts = [p1, *_tessellate_arc_mm(p1, p2, angle, max_chord_error_mm)]
        lname = layer_name(lid)
        for a, b in zip(pts, pts[1:], strict=False):
            if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0e-9:
                traces.append(
                    TraceSegment(net=net, layer=lname, start_mm=a, end_mm=b, width_mm=width_mm)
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
        vias.append(
            Via(
                net=net,
                x_mm=epcb2_units_to_mm(pl["centerX"]),
                y_mm=epcb2_units_to_mm(pl["centerY"]),
                drill_mm=drill_mm,
                pad_mm=pad_mm,
                start_layer=s_layer,
                end_layer=e_layer,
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

        unit_mil, unit_reason = _infer_poured_unit_mil(parent_pour.exterior_mm, pour_fills)
        if unit_reason is not None:
            parse_warnings.append(
                f"POURED {pour_id!r} (net={parent_pour.net!r}, layer={parent_pour.layer!r}): "
                f"poured-copper unit inference ambiguous ({unit_reason}); "
                f"assumed default {unit_mil:g}-mil units."
            )
        scale_mm = unit_mil * MIL_TO_MM

        for item in pour_fills:
            if not isinstance(item, dict):
                continue
            raw_path = item.get("path", [])
            is_fill = bool(item.get("fill", True))
            if is_fill:
                rings = _parse_path_list(raw_path, unit_mil, max_chord_error_mm)
                if rings:
                    polygons.extend(
                        _rings_to_copper_polygons(
                            rings, net=parent_pour.net, layer=parent_pour.layer
                        )
                    )
            else:
                stroke_w_raw = float(item.get("strokeWidth") or 0.0)
                if stroke_w_raw <= 0.0:
                    continue
                stroke_w_mm = stroke_w_raw * scale_mm
                subpaths = _parse_path_list(raw_path, unit_mil, max_chord_error_mm)
                for pts in subpaths:
                    for a, b in zip(pts, pts[1:], strict=False):
                        if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0e-9:
                            traces.append(
                                TraceSegment(
                                    net=parent_pour.net,
                                    layer=parent_pour.layer,
                                    start_mm=a,
                                    end_mm=b,
                                    width_mm=stroke_w_mm,
                                )
                            )

    # FILL -> CopperPolygon
    for pl in state.records["FILL"].values():
        lid = int(pl.get("layerId", 0))
        if lid not in copper_ids:
            continue
        net = str(pl.get("netName") or "")
        if net:
            net_names.add(net)
        rings = _parse_path_list(pl.get("path", []), EPCB2_UNIT_MIL, max_chord_error_mm)
        if rings:
            polygons.extend(_rings_to_copper_polygons(rings, net=net, layer=layer_name(lid)))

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
    outline_rings: list[tuple[Point2D, ...]] = []
    for pl in state.records["POLY"].values():
        ptype = str(pl.get("polyType") or "").upper()
        lid = int(pl.get("layerId", 0))
        if ptype == "BOARD_OUTLINE" or lid == 11:
            subpaths = _parse_path_list(pl.get("path", []), EPCB2_UNIT_MIL, max_chord_error_mm)
            for ring in subpaths:
                if len(ring) >= 3:
                    closed = ring if ring[0] == ring[-1] else (*ring, ring[0])
                    outline_rings.append(closed)
        elif lid in copper_ids:
            net = str(pl.get("netName") or "")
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
                                net=net, layer=lname, start_mm=a, end_mm=b, width_mm=width_mm
                            )
                        )

    if outline_rings:
        outline_rings.sort(key=lambda r: Polygon(r).area, reverse=True)
        outline = BoardOutline(
            exterior_mm=outline_rings[0],
            cutouts_mm=tuple(outline_rings[1:]),
        )

    # ATTR -> component attributes map
    comp_attrs: dict[str, dict[str, str]] = {}
    for pl in state.records["ATTR"].values():
        parent_id = str(pl.get("parentId") or "")
        key_name = str(pl.get("key") or "")
        if parent_id and key_name in ("Designator", "Footprint", "Value", "Name"):
            comp_attrs.setdefault(parent_id, {})[key_name] = str(pl.get("value") or "")

    # COMPONENT -> Component
    comp_raw: dict[str, dict[str, Any]] = {}
    comp_refdes: dict[str, str] = {}
    for comp_id, pl in state.records["COMPONENT"].items():
        comp_raw[comp_id] = pl
        attrs = comp_attrs.get(comp_id, {})
        inline_attrs = pl.get("attrs") if isinstance(pl.get("attrs"), dict) else {}
        refdes = attrs.get("Designator") or str(inline_attrs.get("Designator") or "") or comp_id
        comp_refdes[comp_id] = refdes
        lid = int(pl.get("layerId", 1))
        components.append(
            Component(
                refdes=refdes,
                component_id=comp_id,
                layer=layer_name(lid),
                x_mm=epcb2_units_to_mm(pl.get("x", 0.0)),
                y_mm=epcb2_units_to_mm(pl.get("y", 0.0)),
                angle_deg=float(pl.get("angle", 0.0)),
                footprint=attrs.get("Footprint", ""),
                value=attrs.get("Value") or attrs.get("Name", ""),
                part_class=str(inline_attrs.get("JLCPCB Part Class") or ""),
            )
        )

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

        comp_pl = comp_raw.get(comp_id)
        if comp_pl is None:
            continue
        refdes = comp_refdes.get(comp_id, comp_id)
        comp_lid = int(comp_pl.get("layerId", 1))
        fp_uid = comp_attrs.get(comp_id, {}).get("Footprint", "")

        fp_pad = state.fp_pads.get(fp_uid, {}).get(pad_eid)
        if fp_pad is None and fp_uid:
            fp_pad = fp_pads_by_num.get(fp_uid, {}).get(pin_num)

        if fp_pad is not None:
            x_mm, y_mm = _transform_footprint_pad(
                float(comp_pl.get("x", 0.0)),
                float(comp_pl.get("y", 0.0)),
                float(comp_pl.get("angle", 0.0)),
                comp_on_bottom=(comp_lid == 2),
                pad_x_mil=float(fp_pad.get("centerX", 0.0)),
                pad_y_mil=float(fp_pad.get("centerY", 0.0)),
            )
            default_pad = (
                fp_pad.get("defaultPad") if isinstance(fp_pad.get("defaultPad"), dict) else {}
            )
            w_mm = max(epcb2_units_to_mm(default_pad.get("width", 20.0)), 1.0e-3)
            h_mm = max(epcb2_units_to_mm(default_pad.get("height", 20.0)), 1.0e-3)
            hole = fp_pad.get("hole") if isinstance(fp_pad.get("hole"), dict) else None
            drill_mil = float(hole.get("width") or 0.0) if hole else 0.0
            drill_mm = epcb2_units_to_mm(drill_mil) if drill_mil > 0.0 else 0.0
            plated = bool(fp_pad.get("plated", True))
            fp_pad_lid = int(fp_pad.get("layerId", 1))
            eff_lid = _resolve_pad_layer_id(fp_pad_lid, comp_lid)
            pad_layer_name = layer_name(eff_lid)
            is_tht = plated and (eff_lid == 12 or drill_mm > 0.0)
        else:
            x_mm = epcb2_units_to_mm(comp_pl.get("x", 0.0))
            y_mm = epcb2_units_to_mm(comp_pl.get("y", 0.0))
            w_mm = epcb2_units_to_mm(20.0)
            h_mm = epcb2_units_to_mm(20.0)
            drill_mm = 0.0
            plated = True
            pad_layer_name = layer_name(comp_lid)
            is_tht = False

        pads.append(
            Pad(
                refdes=refdes,
                pin=pin_num,
                net=net,
                layer=pad_layer_name,
                x_mm=x_mm,
                y_mm=y_mm,
                width_mm=w_mm,
                height_mm=h_mm,
                drill_mm=drill_mm,
                plated=plated,
            )
        )
        if is_tht and net and len(copper_layers) >= 2:
            eff_drill = max(drill_mm, 0.2)
            vias.append(
                Via(
                    net=net,
                    x_mm=x_mm,
                    y_mm=y_mm,
                    drill_mm=eff_drill,
                    pad_mm=max(w_mm, h_mm, eff_drill + 0.2),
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
        default_pad = pl.get("defaultPad") if isinstance(pl.get("defaultPad"), dict) else {}
        w_mm = max(epcb2_units_to_mm(default_pad.get("width", pl.get("width", 20.0))), 1.0e-3)
        h_mm = max(epcb2_units_to_mm(default_pad.get("height", pl.get("height", 20.0))), 1.0e-3)
        hole = pl.get("hole") if isinstance(pl.get("hole"), dict) else None
        drill_mil = float(hole.get("width") or 0.0) if hole else 0.0
        drill_mm = epcb2_units_to_mm(drill_mil) if drill_mil > 0.0 else 0.0
        plated = bool(pl.get("plated", True))
        x_mm = epcb2_units_to_mm(pl.get("centerX", 0.0))
        y_mm = epcb2_units_to_mm(pl.get("centerY", 0.0))
        pads.append(
            Pad(
                refdes=str(pl.get("refdes") or "PAD"),
                pin=str(pl.get("num") or rid),
                net=net,
                layer=layer_name(lid),
                x_mm=x_mm,
                y_mm=y_mm,
                width_mm=w_mm,
                height_mm=h_mm,
                drill_mm=drill_mm,
                plated=plated,
            )
        )
        if plated and (lid == 12 or drill_mm > 0.0) and net and len(copper_layers) >= 2:
            eff_drill = max(drill_mm, 0.2)
            vias.append(
                Via(
                    net=net,
                    x_mm=x_mm,
                    y_mm=y_mm,
                    drill_mm=eff_drill,
                    pad_mm=max(w_mm, h_mm, eff_drill + 0.2),
                    start_layer=top_copper_name,
                    end_layer=bot_copper_name,
                    is_tht_pad=True,
                )
            )

    nets = {name: _classify_net(name) for name in sorted(net_names)}

    return BoardGeometry(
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
    )


def load_jlc_board(
    path: Path | str,
    *,
    arc_max_chord_error_mm: float = 0.05,
) -> BoardGeometry:
    """Load a JLC EDA Pro `.eprj3` directory, `.epcb2` file, or `.epro2` archive.

    Supports both `.eprj3` folders (containing `.epcb2` and optional `.efoo2`
    footprints) and `.epro2` ZIP archives (streaming `.epru` without extraction).
    All returned coordinates are normalized to right-handed Y-up millimeters.
    """
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"JLC EDA project path does not exist: {target}")

    state = _ParsedBoardState()
    default_name = target.stem

    if target.is_dir():
        epcb_files = sorted(target.rglob("*.epcb2"))
        if not epcb_files:
            epru_files = sorted(target.rglob("*.epru"))
            if not epru_files:
                raise FileNotFoundError(
                    f"No .epcb2 or .epru board file found inside directory: {target}"
                )
            board_file = max(epru_files, key=lambda p: p.stat().st_size)
            with board_file.open("rb") as fh:
                state.ingest_stream(fh, default_doc_type=None)
            if not state.seen_pcb_dochead:
                raise ValueError(f"No PCB document section found in {board_file.name}")
        else:
            # Ingest optional footprint files first so PAD_NET resolves exact pad coords.
            for efoo in sorted(target.rglob("*.efoo2")):
                with efoo.open("rb") as fh:
                    state.ingest_stream(
                        fh, default_doc_type="FOOTPRINT", default_fp_uuid=efoo.stem
                    )
            board_file = max(epcb_files, key=lambda p: p.stat().st_size)
            with board_file.open("rb") as fh:
                state.ingest_stream(fh, default_doc_type="PCB")
    elif target.suffix.lower() in (".epro2", ".zip"):
        with zipfile.ZipFile(target, "r") as zf:
            infos = zf.infolist()
            for info in infos:
                _validate_zip_member(info.filename)

            epru_members = [i for i in infos if i.filename.lower().endswith(".epru")]
            epcb_members = [i for i in infos if i.filename.lower().endswith(".epcb2")]
            efoo_members = [i for i in infos if i.filename.lower().endswith(".efoo2")]
            budget = _ZipByteBudget()
            if epru_members:
                primary = max(epru_members, key=lambda i: i.file_size)
                _check_zip_archive_metadata([primary])
                state.ingest_stream(
                    _iter_guarded_zip_lines(zf, primary, budget), default_doc_type=None
                )
                if not state.seen_pcb_dochead:
                    raise ValueError(
                        f"No PCB document section found in archive {target.name} "
                        "(schematic-only export?)."
                    )
            elif epcb_members:
                primary = max(epcb_members, key=lambda i: i.file_size)
                _check_zip_archive_metadata([*efoo_members, primary])
                for info in efoo_members:
                    state.ingest_stream(
                        _iter_guarded_zip_lines(zf, info, budget),
                        default_doc_type="FOOTPRINT",
                        default_fp_uuid=PurePosixPath(info.filename).stem,
                    )
                state.ingest_stream(
                    _iter_guarded_zip_lines(zf, primary, budget), default_doc_type="PCB"
                )
            else:
                raise ValueError(
                    f"Archive {target.name} contains neither .epru nor .epcb2 board files."
                )
    else:
        suffix = target.suffix.lower()
        default_doc = None if suffix == ".epru" else "PCB"
        with target.open("rb") as fh:
            state.ingest_stream(fh, default_doc_type=default_doc)
        if suffix == ".epru" and not state.seen_pcb_dochead:
            raise ValueError(f"No PCB document section found in {target.name}")

    return _assemble_board(
        state, default_name=default_name, max_chord_error_mm=arc_max_chord_error_mm
    )
