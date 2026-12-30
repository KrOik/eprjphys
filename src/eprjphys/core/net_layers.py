"""Per-net copper layer profiles for initial PCB view selection, not a copper union."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from math import fsum, hypot, isfinite

from eprjphys.core.ir import BoardGeometry, CopperPolygon, Point2D

_MULTILAYER_NAMES = frozenset({"multi-layer", "multilayer", "multi", "all", "through", "tht"})


@dataclass(slots=True)
class NetLayerStat:
    """Additive geometry statistics on one occupied copper layer of one net."""

    layer: str
    pour_area_mm2: float = 0.0
    trace_count: int = 0
    trace_length_mm: float = 0.0
    trace_area_mm2: float = 0.0
    pad_count: int = 0
    pad_area_mm2: float = 0.0

    @property
    def routing_area_mm2(self) -> float:
        return self.pour_area_mm2 + self.trace_area_mm2


@dataclass(frozen=True, slots=True)
class NetLayerProfile:
    """The selected IR layer name and occupied layers in physical stack order."""

    primary_layer: str | None = None
    layer_stats: tuple[NetLayerStat, ...] = ()

    @property
    def layer_count(self) -> int:
        return len(self.layer_stats)


def _ring_area(points: tuple[Point2D, ...]) -> float:
    if len(points) < 3:
        return 0.0
    # Translate to the first vertex: the closing edge contributes zero even for
    # an open ring, and a far-away EDA origin will not swamp a small polygon.
    x0, y0 = points[0]
    twice_area = fsum(
        (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0) for (x1, y1), (x2, y2) in pairwise(points)
    )
    return abs(twice_area) * 0.5


def polygon_area(poly: CopperPolygon) -> float:
    """Return the net positive area (mm^2) of a copper polygon minus its holes."""
    return max(0.0, _ring_area(poly.exterior_mm) - fsum(map(_ring_area, poly.holes_mm)))


_polygon_area = polygon_area


def _primary_layer(stats: tuple[NetLayerStat, ...]) -> str | None:
    if not stats:
        return None
    if len(stats) == 1:
        return stats[0].layer
    # Compare every candidate against the largest area. Pairwise approximate
    # equality is not transitive and would make a three-layer sort order-dependent.
    largest = max(row.routing_area_mm2 for row in stats)
    cutoff = largest - max(0.25, 0.08 * largest)
    # max retains the first (earliest stack layer) on an exact tie.
    return max(
        (row for row in stats if row.routing_area_mm2 >= cutoff),
        key=lambda row: (row.trace_count, row.trace_length_mm, row.pad_area_mm2),
    ).layer


def compute_board_net_layer_profiles(board: BoardGeometry) -> dict[str, NetLayerProfile]:
    """Aggregate actual polygons, routed segments and pads in one pass over the IR.

    Unfilled pour boundaries and via barrels are not planar routing areas. Pad
    footprints break ties only; their copper is not added to the routing score.
    """
    order = {layer.name: i for i, layer in enumerate(board.copper_layers())}
    layers = tuple(order)
    outer = layers if len(layers) <= 2 else (layers[0], layers[-1])
    by_net: dict[str, dict[str, NetLayerStat]] = {name: {} for name in board.nets if name}

    def stat(net: str, layer: str) -> NetLayerStat:
        rows = by_net.setdefault(net, {})
        if layer not in rows:
            rows[layer] = NetLayerStat(layer)
        return rows[layer]

    for poly in board.polygons:
        if not poly.net or poly.layer not in order:
            continue
        area = _polygon_area(poly)
        if area > 0.0 and isfinite(area):
            stat(poly.net, poly.layer).pour_area_mm2 += area

    for trace in board.traces:
        if not trace.net or trace.layer not in order:
            continue
        x, y = trace.start_mm
        length = hypot(trace.end_mm[0] - x, trace.end_mm[1] - y)
        if length <= 1e-6 or not isfinite(length):
            continue
        row = stat(trace.net, trace.layer)
        row.trace_count += 1
        row.trace_length_mm += length
        row.trace_area_mm2 += length * max(0.0, trace.width_mm)

    for pad in board.pads:
        if not pad.net or not pad.is_conductive:
            continue
        # Match DC mesh placement: Multi-Layer and plated through-hole pads
        # span the outer faces unless explicit per-layer copper polygons specify
        # their exact occupied copper layers.
        is_multi = pad.layer.strip().lower() in _MULTILAYER_NAMES or (
            pad.plated and pad.drill_mm > 0.0
        )
        if is_multi:
            default_layers = outer
        elif pad.layer in order:
            default_layers = (pad.layer,)
        else:
            default_layers = ()

        if pad.copper_polygons:
            layer_areas: dict[str, list[float]] = {}
            shared_areas: list[float] = []
            for cp in pad.copper_polygons:
                cp_area = _polygon_area(cp)
                if cp.layer in order:
                    layer_areas.setdefault(cp.layer, []).append(cp_area)
                elif cp.layer.strip().lower() in _MULTILAYER_NAMES or is_multi or pad.layer in order:
                    shared_areas.append(cp_area)
            if shared_areas:
                for layer in default_layers:
                    layer_areas.setdefault(layer, []).extend(shared_areas)
            for layer, areas in layer_areas.items():
                row = stat(pad.net, layer)
                row.pad_count += 1
                row.pad_area_mm2 += fsum(areas)
        else:
            if not default_layers:
                continue
            area = max(0.0, pad.width_mm) * max(0.0, pad.height_mm)
            for layer in default_layers:
                row = stat(pad.net, layer)
                row.pad_count += 1
                row.pad_area_mm2 += area

    profiles = {}
    for net, rows in by_net.items():
        stats = tuple(rows[name] for name in sorted(rows, key=order.__getitem__))
        profiles[net] = NetLayerProfile(_primary_layer(stats), stats)
    return profiles
