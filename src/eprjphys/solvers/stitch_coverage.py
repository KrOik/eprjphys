"""Measure connected barrels against real copper, keeping zone intent separate from fill."""

from __future__ import annotations

import math
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import copy
from dataclasses import dataclass, replace

import numpy as np
import shapely as shp
from shapely import LineString, Point, Polygon, box

from eprjphys.core.ir import BoardGeometry, Via
from eprjphys.core.net_classification import (
    board_high_speed_nets,
    is_ground_like_net,
    is_unassigned_net_name,
)
from eprjphys.core.payload import coverage_layer_sort_key, stitch_target_sort_key
from eprjphys.core.pcb_geometry import pad_copper_polygon
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.solvers.geodesic_2d import RasterGrid2D, flood_void_boundary, geodesic_distance_mm
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.stitch_progress import advance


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
    geom = pad_copper_polygon(p, allow_placeholder=True)
    if geom is not None:
        return geom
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


def via_antipad(v, layers, clearance):
    """One physical cut and its inclusive copper-layer span (also used by virtual repour)."""
    if v.start_layer in layers and v.end_layer in layers:
        lo, hi = sorted((layers.index(v.start_layer), layers.index(v.end_layer)))
        span = layers[lo : hi + 1]
    else:
        span = layers or tuple(dict.fromkeys((v.start_layer, v.end_layer)))
    radius = max(v.pad_mm, v.drill_mm) / 2 + clearance
    return Point(v.x_mm, v.y_mm).buffer(radius, quad_segs=12), span


def _cut_foreign_vias(fill, vias, layers, clearance):
    cuts = defaultdict(list)
    for v in vias:
        disc, span = via_antipad(v, layers, clearance)
        for layer in span:
            cuts[layer].append((v.net, disc))
    dirty = set()
    for key, g in fill.items():
        net, layer = key
        foreign = [
            disc for owner, disc in cuts.get(layer, ()) if owner != net and g.intersects(disc)
        ]
        if foreign:
            fill[key] = g.difference(shp.union_all(foreign))
            dirty.add(key)
    return dirty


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
        self.fill = {}
        for k, g in groups.items():
            check_solver_cancelled()
            self.fill[k] = shp.union_all(g)
        self.outline = None
        self.warnings = []
        if board.outline:
            self.outline = Polygon(board.outline.exterior_mm, board.outline.cutouts_mm).buffer(0)
            if self.fill and not any(self.outline.intersects(g) for g in self.fill.values()):
                self.warnings.append("outline_disjoint_from_copper")
                self.outline = None
        if self.outline is not None:
            self.fill = {k: g.intersection(self.outline) for k, g in self.fill.items()}
        pour_clear = (
            float(board.design_rules.min_clearance_mm)
            if board.design_rules and board.design_rules.min_clearance_mm is not None
            else 0.2
        )
        self._pour_clear = pour_clear
        # Preserve pre-antipad copper for local return-entry checks. A virtually
        # opened signal annulus must not provide a shortcut across a pre-existing slot.
        self._precut_fill = self.fill.copy()
        if self.fill and self.holes:
            _cut_foreign_vias(self.fill, self.holes, self.layers, pour_clear)
        bounds = (
            self.outline.bounds
            if self.outline is not None
            else replace(board, outline=None).bounding_box_mm() or (0, 0, 1, 1)
        )
        self.grid = RasterGrid2D.from_bounds(bounds, pixel_mm)
        self.zones = {}
        for k, items in groups.items():
            raw_zones = regions.get(k) or [
                (0, Polygon(p.exterior))
                for g in items
                for p in shp.get_parts(g)
                if p.geom_type == "Polygon"
            ]
            self.zones[k] = raw_zones
            if self.outline is not None:
                self.zones[k] = [(order, z.intersection(self.outline)) for order, z in raw_zones]
            contacts[k].append(self.fill[k])
        for i, t in enumerate(board.traces):
            if i % 512 == 0:
                check_solver_cancelled()
            contacts[t.net, t.layer].append(
                LineString([t.start_mm, t.end_mm]).buffer(t.width_mm / 2)
            )
        for p in board.pads:
            if p.drill_mm <= 0:
                contacts[p.net, p.layer].append(pad_shape(p))
        self.contacts = {k: shp.STRtree(gs) for k, gs in contacts.items()}
        self.connected = {}
        for i, v in enumerate(self.holes):
            if i % 128 == 0:
                check_solver_cancelled()
            self.connected[v] = self._ends(v)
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

    def after_stitch(self, board):
        """Append-only virtual stage. Update foreign pour antipads and invalidate changed masks."""
        if board is self.board:
            return self
        if self.outline is None and board.bounding_box_mm() != self.board.bounding_box_mm():
            return CopperScene(board, self.grid.pixel_mm, self.grounds)
        scene = copy(self)
        scene.board = board
        scene.holes = through_holes(board, self.layers)
        scene.fill = self.fill.copy()
        scene._masks = self._masks.copy()
        scene.contacts = self.contacts.copy()
        pour_clear = getattr(self, "_pour_clear", 0.2)
        new_vias = board.vias[len(self.board.vias) :]
        dirty_fill_keys = (
            _cut_foreign_vias(scene.fill, new_vias, self.layers, pour_clear)
            if new_vias else set()
        )
        for key in dirty_fill_keys:
            scene._masks.pop(key, None)

        added = defaultdict(list)
        # Polygon-only signal copper is fixed; a stub can move only an actual
        # pour, as in virtual_apply. Do not subtract it from solid signal metal.
        repourable = {(p.net, p.layer) for p in board.pours}
        for t in board.traces[len(self.board.traces) :]:
            added[t.net, t.layer].append(LineString([t.start_mm, t.end_mm]).buffer(t.width_mm / 2))
            if scene.fill:
                t_cut = LineString([t.start_mm, t.end_mm]).buffer(
                    t.width_mm / 2 + pour_clear, quad_segs=8
                )
                for key, f_geom in list(scene.fill.items()):
                    if (key in repourable or key[0] in self.grounds) and (
                        key[1] == t.layer and key[0] != t.net and f_geom.intersects(t_cut)
                    ):
                        scene.fill[key] = f_geom.difference(t_cut)
                        scene._masks.pop(key, None)
                        dirty_fill_keys.add(key)

        for key in dirty_fill_keys:
            other_geoms = [
                g for g in self.contacts[key].geometries if g != self.fill.get(key)
            ] if key in self.contacts else []
            other_geoms.append(scene.fill[key])
            other_geoms.extend(added.pop(key, ()))
            scene.contacts[key] = shp.STRtree(other_geoms)

        for key, traces in added.items():
            if key in self.contacts:
                traces.extend(self.contacts[key].geometries)
            scene.contacts[key] = shp.STRtree(traces)
        changed = {net for net, _ in added} | {net for net, _ in dirty_fill_keys}
        scene.connected = {
            v: self.connected[v] if v in self.connected and v.net not in changed else scene._ends(v)
            for v in scene.holes
        }
        return scene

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

    def references(self, v, layer):
        """Return all ground-plane keys at the minimum layer distance covering `v`."""
        i = self.layers.index(layer)
        point = Point(v.x_mm, v.y_mm)
        radius = 0.5 * max(v.pad_mm, v.drill_mm) + getattr(self, "_pour_clear", 0.2) + 0.05
        options = [
            (abs(i - j), j, order, net not in self.preferred, net, ref)
            for (net, ref), zones in self.zones.items()
            if net in self.grounds and ref != layer
            for j in [self.layers.index(ref)]
            for order, zone in zones
            if zone.covers(point) or zone.distance(point) <= radius
        ]
        if not options:
            return ()
        options.sort()
        min_d = options[0][0]
        seen = []
        for item in options:
            if item[0] > min_d:
                break
            pair = (item[-2], item[-1])
            if pair not in seen:
                seen.append(pair)
        return tuple(seen)

    def reference(self, v, layer):
        refs = self.references(v, layer)
        return refs[0] if refs else (None, None)

    def mask(self, key):
        if key not in self._masks:
            self._masks[key] = self.grid.mask(self.fill[key])
        return self._masks[key]

    def entries(self, key, v, *, source=False):
        """Touch an annulus, or hop across only the local signal/thermal antipad."""
        grid = self.grid
        px = grid.pixel_mm
        radius = v.pad_mm / 2 + (px if source else max(0.5, 2 * px))
        sl = grid.window(v.x_mm, v.y_mm, radius)
        d = grid.offsets(v.x_mm, v.y_mm, sl)
        mask = self.mask(key)[sl]
        if source:
            rc = np.argwhere(mask & (d <= radius))
            if not rc.size:
                # Thermal-relief GND vias sit inside a clearance ring in `fill`
                # and connect via spokes; seed from the thermal-relief rim.
                ext_r = v.pad_mm / 2 + max(0.6, 2.5 * px)
                sl = grid.window(v.x_mm, v.y_mm, ext_r)
                d = grid.offsets(v.x_mm, v.y_mm, sl)
                mask = self.mask(key)[sl]
                center = np.subtract(grid.rc(v.x_mm, v.y_mm), [s.start for s in sl])
                edge = mask & (d >= v.drill_mm / 2)
                rc = flood_void_boundary(edge, d <= ext_r, tuple(center))
        else:
            center = np.subtract(grid.rc(v.x_mm, v.y_mm), [s.start for s in sl])
            # Some imports omit the cutout. Never charge distance from the hole centre.
            edge = mask & (d >= v.drill_mm / 2)
            rc = flood_void_boundary(edge, d <= radius, tuple(center))
            if not rc.size:
                # Dense BGA / diff-pair merged antipads can exceed 0.5 mm clearance.
                ext_r = v.pad_mm / 2 + max(1.25, 4 * px)
                sl = grid.window(v.x_mm, v.y_mm, ext_r)
                d = grid.offsets(v.x_mm, v.y_mm, sl)
                mask = self.mask(key)[sl]
                center = np.subtract(grid.rc(v.x_mm, v.y_mm), [s.start for s in sl])
                edge = mask & (d >= v.drill_mm / 2)
                rc = flood_void_boundary(edge, d <= ext_r, tuple(center))
        if not source and rc.size:
            before = getattr(self, "_precut_fill", {}).get(key)
            center_point = Point(v.x_mm, v.y_mm)
            if (
                before is not None and before.covers(center_point)
                and not self.fill[key].covers(center_point)
            ):
                # Crossing the synthetic antipad is permitted; crossing an old slot is not.
                cells = rc + [s.start for s in sl]
                x, y = grid.xy(*cells.T)
                coords = np.empty((len(rc), 2, 2))
                coords[:, 0, :] = (v.x_mm, v.y_mm)
                coords[:, 1, :] = np.column_stack((x, y))
                rc = rc[shp.covers(before, shp.linestrings(coords))]
        costs = np.maximum(0, d[tuple(rc.T)] - v.drill_mm / 2)
        return rc + [s.start for s in sl], costs

    def distances(self, key, *, multi=False):
        check_solver_cancelled()
        seeds = [
            self.entries(key, v, source=True)
            for v, ends in self.connected.items()
            if v.net == key[0]
            and key[1] in ends
            and (not multi or len(ends) >= 2)
            and self.fill[key].distance(Point(v.x_mm, v.y_mm)) <= v.pad_mm / 2 + 0.6
        ]
        seeds = [(rc_i, c_i) for rc_i, c_i in seeds if rc_i.size]
        if not seeds:
            return np.full(self.grid.shape, np.inf)
        rc, cost = zip(*seeds, strict=True)
        mask = self.mask(key)
        # A simple path visits at most N pixels, even through a labyrinth.
        offsets = np.concatenate(cost)
        bound = offsets.max() + math.sqrt(2) * self.grid.pixel_mm * np.count_nonzero(mask)
        return geodesic_distance_mm(
            mask, np.vstack(rc), self.grid.pixel_mm, initial_offsets=offsets, limit_mm=bound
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
            check_solver_cancelled()
            if key[0] in scene.grounds:
                fields[key] = scene.distances(key)
    fast = (
        board_high_speed_nets(board, {v.net for v in scene.connected})
        if scope == "high_speed_only" else None
    )
    for i, (v, connected) in enumerate(scene.connected.items()):
        if i % 32 == 0:
            advance("vias", f"检查过孔 {i + 1}/{len(scene.connected)}", i, len(scene.connected))
            advance("return", "定位缺少回流路径的过孔", fraction=0.2 * i / len(scene.connected))
        if v.net in scene.grounds or is_unassigned_net_name(v.net):
            continue
        if nets is not None and v.net not in nets:
            continue
        if fast is not None and v.net not in fast:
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
            get_refs = getattr(scene, "references", None)
            layer_ref_sets = []
            for layer in connected:
                cands_k = get_refs(v, layer) if callable(get_refs) else (scene.reference(v, layer),)
                if not cands_k:
                    cands_k = ((None, None),)
                layer_ref_sets.append((layer, cands_k))
            # If all connected layers share a common valid reference plane (e.g. Top & S03
            # both adjacent to GND02), return current stays on the same reference plane.
            common_refs = set(layer_ref_sets[0][1])
            for _, cands_k in layer_ref_sets[1:]:
                common_refs &= set(cands_k)
            common_valid = [k for k in common_refs if k in scene.fill]
            if common_valid:
                shared_key = common_valid[0]
                for layer, _ in layer_ref_sets:
                    results.append(ReturnEnd(layer, *shared_key, 0.0, True))
            else:
                for layer, cands_k in layer_ref_sets:
                    best_key = cands_k[0]
                    best_distance = math.inf
                    for key in cands_k:
                        distance = math.inf
                        if key in scene.fill:
                            if key not in fields:
                                fields[key] = scene.distances(key)
                            rc, cost = scene.entries(key, v)
                            distance = float(
                                np.min(fields[key][tuple(rc.T)] + cost, initial=np.inf)
                            )
                        if distance < best_distance:
                            best_distance = distance
                            best_key = key
                            if best_distance <= target_distance_mm + scene.grid.pixel_mm:
                                break
                    results.append(
                        ReturnEnd(
                            layer,
                            *best_key,
                            best_distance,
                            best_distance <= target_distance_mm + scene.grid.pixel_mm,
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


def iter_pour_batches(scene, selected, *, stage="pours", **distances):
    """Bound outstanding rasters. Only independent immutable nets overlap.

    Each raster owns its cells. New holes are still committed by the consumer
    in serial order, including checks against all previously placed holes.
    """
    budget = current_performance_budget()
    parallel = (
        budget and budget.cpu_threads >= 2 and budget.available_ram_mb > 1600 and len(selected) >= 4
    )

    def compute(net):
        check_solver_cancelled()
        return measure_pour_stitch_coverage(scene.board, scene=scene, nets=[net], **distances)

    def progress(i):
        advance(stage, f"{selected[i]} · 网络 {i + 1}/{len(selected)}", i, len(selected))

    if not parallel:
        for i, net in enumerate(selected):
            progress(i)
            yield compute(net)
        return
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="pour-grid") as executor:
        queue = []
        for i in range(len(selected)):
            progress(i)
            while len(queue) < 2 and i + len(queue) < len(selected):
                net = selected[i + len(queue)]
                queue.append(executor.submit(copy_context().run, compute, net))
            yield queue.pop(0).result()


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
    selected = [n for n in scene.multilayer if nets is None or n in nets]
    for n in selected:
        check_solver_cancelled()
        radius = ground_mm if n in scene.grounds else power_mm
        zones = {}
        for key in scene.fill:
            if key[0] == n:
                zone = shp.union_all([z for _, z in scene.zones[key]])
                zones[key] = scene.mask(key) & scene.grid.mask(zone)
        shared = np.sum(list(zones.values()), axis=0) >= 2
        for key, zone in zones.items():
            check_solver_cancelled()
            mask = scene.mask(key)
            eligible = shared & zone
            d = scene.distances(key, multi=True)
            unreachable = mask & ~eligible & (d > radius + 1e-10)
            if unreachable.any() and eligible.any():
                reachable = geodesic_distance_mm(mask, eligible, px, limit_mm=radius)
                unreachable &= ~np.isfinite(reachable)
            fields.append(CoverageLayer(*key, radius, mask, d, unreachable, eligible, px))
    return sorted(fields, key=coverage_layer_sort_key)
