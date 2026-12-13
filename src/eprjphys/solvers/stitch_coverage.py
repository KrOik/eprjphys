"""Measure connected barrels against real copper, keeping zone intent separate from fill."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, replace

import numpy as np
import shapely as shp
from shapely import LineString, Point, Polygon, box

from eprjphys.core.ir import BoardGeometry, Via
from eprjphys.core.net_classification import (
    classify_high_speed_net_name,
    is_ground_like_net,
    is_unassigned_net_name,
)
from eprjphys.core.payload import coverage_layer_sort_key, stitch_target_sort_key
from eprjphys.solvers.geodesic_2d import RasterGrid2D, flood_void_boundary, geodesic_distance_mm


def ground_radius_mm(
    board=None, f_max_mhz=None, rise_time_ns=None, *, epsilon_r=None, ground_mm=3.0
):
    for value in (f_max_mhz, rise_time_ns, epsilon_r, ground_mm):
        if value is not None and (not math.isfinite(value) or value <= 0):
            raise ValueError("Frequency, rise time, permittivity and distance must be positive")
    freq = max(f_max_mhz or 0, 350 / rise_time_ns if rise_time_ns else 0)
    if not freq:
        return ground_mm
    dielectrics = (
        [
            layer_name
            for layer_name in board.stackup
            if layer_name.kind == "dielectric"
            and layer_name.permittivity
            and layer_name.permittivity > 0
        ]
        if board
        else []
    )
    er = epsilon_r or (
        max(dielectrics, key=lambda layer_name: layer_name.thickness_m).permittivity
        if dielectrics
        else 4.5
    )
    return min(ground_mm, 3.0, 299792.458 / (20 * freq * math.sqrt(2 * er)))


def _poly(p):
    geom = Polygon(p.exterior_mm, getattr(p, "holes_mm", ()))
    return geom if geom.is_valid else geom.buffer(0)


def pad_shape(p):
    if p.copper_polygons:
        return shp.union_all([_poly(g) for g in p.copper_polygons])
    return box(
        p.x_mm - p.width_mm / 2,
        p.y_mm - p.height_mm / 2,
        p.x_mm + p.width_mm / 2,
        p.y_mm + p.height_mm / 2,
    )


def through_holes(board, layers):
    def key(v):
        return v.net, round(v.x_mm, 5), round(v.y_mm, 5)

    pths = {}
    for p in board.pads:
        if p.plated and p.drill_mm > 0 and layers:
            v = Via(
                p.net,
                p.x_mm,
                p.y_mm,
                p.drill_mm,
                min(p.width_mm, p.height_mm),
                layers[0],
                layers[-1],
                is_tht_pad=True,
            )
            pths[key(v)] = v
    holes = []
    for v in board.vias:
        if key(v) in pths:
            pths.pop(key(v))
            v = replace(v, is_tht_pad=True)
        holes.append(v)
    return holes + list(pths.values())


class CopperScene:
    """Shared geometry index. The PTH's own annulus is never a connected end."""

    def __init__(self, board: BoardGeometry, pixel_mm=0.1, ground_nets=None):
        self.board = board
        self.layers = [layer_name.name for layer_name in board.copper_layers()]
        self.holes = through_holes(board, self.layers)
        groups, regions, contacts = defaultdict(list), defaultdict(list), defaultdict(list)
        for p in board.polygons:
            if (
                len(p.exterior_mm) >= 3
                and p.layer in self.layers
                and not is_unassigned_net_name(p.net)
            ):
                groups[p.net, p.layer].append(_poly(p))
        for p in board.pours:
            if len(p.exterior_mm) >= 3:
                regions[p.net, p.layer].append((p.order, _poly(p)))
        self.fill = {k: shp.union_all(g) for k, g in groups.items()}
        self.outline = None
        self.warnings = []
        if board.outline:
            self.outline = Polygon(board.outline.exterior_mm, board.outline.cutouts_mm).buffer(0)
            if self.fill and not any(self.outline.intersects(g) for g in self.fill.values()):
                self.warnings.append("outline_disjoint_from_copper")
                self.outline = None
        if self.outline is not None:
            self.fill = {k: g.intersection(self.outline) for k, g in self.fill.items()}
        bounds = (
            self.outline.bounds
            if self.outline is not None
            else replace(board, outline=None).bounding_box_mm() or (0, 0, 1, 1)
        )
        self.grid = RasterGrid2D.from_bounds(bounds, pixel_mm)
        self.zones = {}
        for k, items in groups.items():
            self.zones[k] = regions.get(k) or [
                (0, Polygon(p.exterior))
                for g in items
                for p in shp.get_parts(g)
                if p.geom_type == "Polygon"
            ]
            contacts[k].append(self.fill[k])
        for t in board.traces:
            contacts[t.net, t.layer].append(
                LineString([t.start_mm, t.end_mm]).buffer(t.width_mm / 2)
            )
        for p in board.pads:
            if p.drill_mm <= 0:
                contacts[p.net, p.layer].append(pad_shape(p))
        self.contacts = {k: shp.STRtree(gs) for k, gs in contacts.items()}
        self.connected = {v: self._ends(v) for v in self.holes}
        nets = set(board.nets) | {n for n, _ in groups} | {v.net for v in self.holes}
        self.grounds = (
            set(ground_nets)
            if ground_nets is not None
            else {
                n
                for n in nets
                if is_ground_like_net(n) or (n in board.nets and board.nets[n].is_ground)
            }
        )
        refs = self.layers[1:-1] if len(self.layers) > 2 else self.layers
        self.preferred = {
            n for n in self.grounds if sum((n, layer_name) in groups for layer_name in refs) >= 2
        }
        self.multilayer = sorted(
            n for n in nets if sum((n, layer_name) in groups for layer_name in self.layers) >= 2
        )
        self._masks = {}

    def _ends(self, v):
        if v.start_layer not in self.layers or v.end_layer not in self.layers:
            return ()
        a, b = sorted((self.layers.index(v.start_layer), self.layers.index(v.end_layer)))
        pt = Point(v.x_mm, v.y_mm)
        return tuple(
            layer_name
            for layer_name in self.layers[a : b + 1]
            if (tree := self.contacts.get((v.net, layer_name))) is not None
            and tree.query(pt, predicate="dwithin", distance=v.pad_mm / 2).size
        )

    def reference(self, v, layer):
        i = self.layers.index(layer)
        point = Point(v.x_mm, v.y_mm)
        options = [
            (abs(i - j), j, order, net not in self.preferred, net, ref)
            for (net, ref), zones in self.zones.items()
            if net in self.grounds and ref != layer
            for j in [self.layers.index(ref)]
            for order, zone in zones
            if zone.covers(point)
        ]
        return min(options)[-2:] if options else (None, None)

    def mask(self, key):
        if key not in self._masks:
            self._masks[key] = self.grid.mask(self.fill[key])
        return self._masks[key]

    def entries(self, key, v, *, source=False):
        """Touch an annulus, or hop across only the local signal antipad."""
        grid = self.grid
        px = grid.pixel_mm
        radius = v.pad_mm / 2 + (px if source else max(0.5, 2 * px))
        sl = grid.window(v.x_mm, v.y_mm, radius)
        d = grid.offsets(v.x_mm, v.y_mm, sl)
        mask = self.mask(key)[sl]
        if source:
            rc = np.argwhere(mask & (d <= radius))
        else:
            center = np.subtract(grid.rc(v.x_mm, v.y_mm), [s.start for s in sl])
            # Some imports omit the cutout. Never charge distance from the hole centre.
            edge = mask & (d >= v.drill_mm / 2)
            rc = flood_void_boundary(edge, d <= radius, tuple(center))
        costs = np.maximum(0, d[tuple(rc.T)] - v.drill_mm / 2)
        return rc + [s.start for s in sl], costs

    def distances(self, key, *, multi=False):
        seeds = [
            self.entries(key, v, source=True)
            for v, ends in self.connected.items()
            if v.net == key[0]
            and key[1] in ends
            and (not multi or len(ends) >= 2)
            and self.fill[key].distance(Point(v.x_mm, v.y_mm)) <= v.pad_mm / 2
        ]
        if not seeds:
            return np.full(self.grid.shape, np.inf)
        rc, cost = zip(*seeds, strict=True)
        return geodesic_distance_mm(
            self.mask(key), np.vstack(rc), self.grid.pixel_mm, initial_offsets=np.concatenate(cost)
        )


@dataclass(frozen=True)
class ReturnEnd:
    layer: str
    ground_net: str | None
    ref_layer: str | None
    distance_mm: float
    served: bool


@dataclass(frozen=True)
class ReturnTarget:
    via: Via
    connected_layers: tuple
    ends: tuple[ReturnEnd, ...]

    @property
    def exempt(self):
        return len(self.connected_layers) < 2

    @property
    def served(self):
        return bool(self.ends) and all(e.served for e in self.ends)

    @property
    def distance_mm(self):
        return max((e.distance_mm for e in self.ends), default=0.0)


@dataclass
class ReturnAudit:
    scene: CopperScene
    targets: list[ReturnTarget]
    fields: dict
    target_distance_mm: float

    @property
    def unserved(self):
        return [t for t in self.targets if not t.exempt and not t.served]

    @property
    def exempt_count(self):
        return sum(t.exempt for t in self.targets)


def measure_board_return_vias(
    board,
    *,
    ground_nets=None,
    pixel_mm=0.1,
    target_distance_mm=1.5,
    scope="all_non_ground",
    include_fields=False,
    scene=None,
    nets=None,
    assume_unconnected_span=False,
):
    if scope not in ("all_non_ground", "high_speed_only"):
        raise ValueError("Invalid via scope")
    if not math.isfinite(target_distance_mm) or target_distance_mm <= 0:
        raise ValueError("Expected a positive return distance")
    scene = scene or CopperScene(board, pixel_mm, ground_nets)
    fields, targets = {}, []
    if include_fields:
        for key in sorted(scene.fill):
            if key[0] in scene.grounds:
                fields[key] = scene.distances(key)
    for v, connected in scene.connected.items():
        if v.net in scene.grounds or is_unassigned_net_name(v.net):
            continue
        if nets is not None and v.net not in nets:
            continue
        info = board.nets.get(v.net)
        if scope == "high_speed_only" and (
            info
            and info.is_power
            or not classify_high_speed_net_name(
                v.net, board_net_names=board.nets.keys(), marked=bool(info and info.is_high_speed)
            )
        ):
            continue
        if (
            assume_unconnected_span
            and not connected
            and not v.is_tht_pad
            and v.start_layer != v.end_layer
            and v.start_layer in scene.layers
            and v.end_layer in scene.layers
        ):
            connected = (v.start_layer, v.end_layer)
        results = []
        if len(connected) >= 2:
            for layer in connected:
                key = scene.reference(v, layer)
                distance = math.inf
                if key in scene.fill:
                    if key not in fields:
                        fields[key] = scene.distances(key)
                    rc, cost = scene.entries(key, v)
                    distance = float(np.min(fields[key][tuple(rc.T)] + cost, initial=np.inf))
                results.append(
                    ReturnEnd(
                        layer, *key, distance, distance <= target_distance_mm + scene.grid.pixel_mm
                    )
                )
        targets.append(ReturnTarget(v, connected, tuple(results)))
    return ReturnAudit(
        scene,
        sorted(targets, key=stitch_target_sort_key),
        fields if include_fields else {},
        target_distance_mm,
    )


@dataclass
class CoverageLayer:
    net: str
    layer: str
    target_mm: float
    fill_mask: np.ndarray
    dist_map_mm: np.ndarray
    unstitchable: np.ndarray
    eligible: np.ndarray
    pixel_mm: float

    @property
    def uncovered(self):
        return self.fill_mask & ~self.unstitchable & (self.dist_map_mm > self.target_mm + 1e-10)

    @property
    def uncovered_mm2(self):
        return float(np.count_nonzero(self.uncovered) * self.pixel_mm**2)

    @property
    def unstitchable_mm2(self):
        return float(np.count_nonzero(self.unstitchable) * self.pixel_mm**2)


def measure_pour_stitch_coverage(
    board,
    *,
    ground_nets=None,
    pixel_mm=0.1,
    ground_mm=3.0,
    power_mm=10.0,
    f_max_mhz=None,
    rise_time_ns=None,
    nets=None,
    scene=None,
):
    scene = scene or CopperScene(board, pixel_mm, ground_nets)
    ground_mm = ground_radius_mm(board, f_max_mhz, rise_time_ns, ground_mm=ground_mm)
    if not math.isfinite(power_mm) or power_mm <= 0:
        raise ValueError("Expected a positive power distance")
    px = scene.grid.pixel_mm
    fields = []
    for n in scene.multilayer:
        if nets is not None and n not in nets:
            continue
        radius = ground_mm if n in scene.grounds else power_mm
        zones = {}
        for key in scene.fill:
            if key[0] == n:
                zone = shp.union_all([z for _, z in scene.zones[key]])
                zones[key] = scene.mask(key) & scene.grid.mask(zone)
        shared = np.sum(list(zones.values()), axis=0) >= 2
        for key, zone in zones.items():
            mask = scene.mask(key)
            eligible = shared & zone
            d = scene.distances(key, multi=True)
            unreachable = mask & ~eligible & (d > radius + 1e-10)
            if unreachable.any() and eligible.any():
                reachable = geodesic_distance_mm(mask, eligible, px, limit_mm=radius)
                unreachable &= ~np.isfinite(reachable)
            fields.append(CoverageLayer(*key, radius, mask, d, unreachable, eligible, px))
    return sorted(fields, key=coverage_layer_sort_key)
