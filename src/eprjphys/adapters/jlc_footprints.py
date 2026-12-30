"""JLC EDA Pro footprint placement, pad shapes and footprint drawings."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from eprjphys.adapters.copper_contours import (
    _parse_path_list,
    _ring_bbox,
    _rings_to_copper_polygons,
    _tessellate_arc_mm,
    _tessellate_rect_mm,
)
from eprjphys.adapters.jlc_layers import _parse_mask_expansion_mm
from eprjphys.core.ir import Pad, Point2D
from eprjphys.core.units import EPCB2_UNIT_MIL, MIL_TO_MM


def jlc_to_mm(value: Any) -> float:
    """Convert a raw 1-mil board length; reject values that are not finite numbers."""
    try:
        mm = float(value) * MIL_TO_MM
    except (TypeError, ValueError, OverflowError):
        mm = math.nan
    if not math.isfinite(mm):
        raise ValueError(f"{value!r} is not a finite number")
    return mm


_mm = jlc_to_mm


def _point_mm(pl: dict[str, Any], x_key: str, y_key: str) -> Point2D:
    """Read a required coordinate pair; the error names the field that is unusable."""
    try:
        x, y = float(pl[x_key]) * MIL_TO_MM, float(pl[y_key]) * MIL_TO_MM
        if math.isfinite(x + y):
            return x, y
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    for key in (x_key, y_key):
        if pl.get(key) is None:
            raise ValueError(f"missing field {key!r}")
        try:
            _mm(pl[key])
        except ValueError as exc:
            raise ValueError(f"field {key!r}: {exc}") from None
    raise ValueError(f"fields {x_key!r} and {y_key!r} are out of range")


class _FootprintPlacement:
    """Translate from the canvas origin, mirror the bottom side, then rotate."""

    __slots__ = ("_cos", "_sin", "anchor_mm", "angle", "bottom", "origin_mm")

    def __init__(
        self,
        anchor_mm: Point2D = (0.0, 0.0),
        origin_mm: Point2D = (0.0, 0.0),
        angle: float = 0.0,
        bottom: bool = False,
    ) -> None:
        self.anchor_mm = anchor_mm
        self.origin_mm = origin_mm
        self.angle = angle
        self.bottom = bottom
        a = math.radians(angle)
        self._cos, self._sin = math.cos(a), math.sin(a)

    def transform(self, path: tuple[Point2D, ...]) -> tuple[Point2D, ...]:
        ox, oy = self.origin_mm
        px, py = self.anchor_mm
        c, s = self._cos, self._sin
        dy = -1.0 if self.bottom else 1.0
        return tuple(
            [
                (px + (x - ox) * c - (y - oy) * dy * s, py + (x - ox) * s + (y - oy) * dy * c)
                for x, y in path
            ]
        )


@dataclass(frozen=True, slots=True)
class _PadShape:
    """A pad in footprint coordinates, decoded once and placed for every component."""

    layer_id: int
    center_mm: Point2D
    paths: tuple[tuple[Point2D, ...], ...]
    width_mm: float
    height_mm: float
    drill_mm: float
    drill_path: tuple[Point2D, ...]
    plated: bool
    solder_mask_mm: float | None
    paste_mask_mm: float | None

    def place(
        self, placement: _FootprintPlacement, *, ref: str, pin: str, net: str, layer: str
    ) -> Pad:
        ((x_mm, y_mm),) = placement.transform((self.center_mm,))
        copper = tuple(
            _rings_to_copper_polygons(
                [placement.transform(path) for path in self.paths], net=net, layer=layer
            )
        )
        width, height = self.width_mm, self.height_mm
        if copper:
            bounds = _ring_bbox(tuple(pt for poly in copper for pt in poly.exterior_mm))
            width, height = bounds[2] - bounds[0], bounds[3] - bounds[1]
        return Pad(
            ref,
            pin,
            net,
            layer,
            x_mm,
            y_mm,
            width,
            height,
            self.drill_mm,
            self.plated,
            copper,
            placement.transform(self.drill_path),
            solder_mask_expansion_mm=self.solder_mask_mm,
            paste_mask_expansion_mm=self.paste_mask_mm,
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
        -0.5 * width,
        0.5 * height,
        width,
        height,
        corner_radius_mm=radius,
        max_chord_error_mm=0.005,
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


def _decode_pad_shape(pl: dict[str, Any]) -> _PadShape:
    """Decode a PAD record without its placement, net and designator."""
    center = (_mm(pl.get("centerX", 0)), _mm(pl.get("centerY", 0)))
    default = pl.get("defaultPad") if isinstance(pl.get("defaultPad"), dict) else {}
    width = max(_mm(default.get("width", pl.get("width", 20))), 0.001)
    height = max(_mm(default.get("height", pl.get("height", 20))), 0.001)
    kind = str(default.get("padType") or "RECT").upper()
    angle = _extract_pad_angle_deg(pl, default)
    if kind == "POLYGON":
        # Polygon pad paths are already in footprint (or standalone board) coordinates.
        paths = _parse_path_list(default.get("path"), EPCB2_UNIT_MIL, 0.005)
    else:
        shape = _pad_silhouette(kind, width, height, _mm(default.get("radius") or 0))
        paths = [_FootprintPlacement(center, angle=angle).transform(shape)]

    hole = pl.get("hole") if isinstance(pl.get("hole"), dict) else {}
    drill_w = _mm(hole.get("width") or 0)
    drill_h = _mm(hole.get("height") or hole.get("width") or 0)
    drill_path: tuple[Point2D, ...] = ()
    if drill_w > 0 and drill_h > 0:
        hole_kind = str(hole.get("holeType") or "ROUND").upper()
        drill_path = _FootprintPlacement(
            center, angle=angle + float(pl.get("relativeAngle") or 0)
        ).transform(_pad_silhouette(hole_kind, drill_w, drill_h, 0))

    # Native V4 saves use `topSolderExpansion` / `bottomSolderExpansion` (mil, null = rule),
    # as read by the reference `padcheck.js`; older/synthetic keys are accepted as fallbacks.
    side, other = ("bottom", "top") if _layer_id_of(pl) == 2 else ("top", "bottom")
    solder_keys = (
        f"{side}SolderExpansion",
        f"{other}SolderExpansion",
        "solderMaskExpansion",
        "maskExpansion",
    )
    paste_keys = (f"{side}PasteExpansion", f"{other}PasteExpansion", "pasteMaskExpansion")
    return _PadShape(
        layer_id=int(pl.get("layerId", 1)),
        center_mm=center,
        paths=tuple(paths),
        width_mm=width,
        height_mm=height,
        drill_mm=max(0.0, min(drill_w, drill_h)),
        drill_path=drill_path,
        plated=bool(pl.get("plated", True)),
        solder_mask_mm=_parse_mask_expansion_mm(_first_present((pl, default), solder_keys)),
        paste_mask_mm=_parse_mask_expansion_mm(_first_present((pl, default), paste_keys)),
    )


def _footprint_graphic_paths(
    kind: str, payload: dict[str, Any], chord_error: float
) -> tuple[tuple[Point2D, ...], ...]:
    if kind in {"POLY", "FILL"}:
        return tuple(_parse_path_list(payload.get("path"), EPCB2_UNIT_MIL, chord_error))
    start = _point_mm(payload, "startX", "startY")
    end = _point_mm(payload, "endX", "endY")
    if kind == "ARC":
        curve = _tessellate_arc_mm(start, end, float(payload.get("angle") or 0), chord_error)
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
