"""Local solid geometry and contact measurements on the saved copper stack."""

from __future__ import annotations

from collections import ChainMap, Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass, replace
from threading import Lock

import shapely as sh

from eprjphys.core.json_snapshot import JsonSnapshot, encode_json
from eprjphys.core.net_classification import are_same_assigned_net
from eprjphys.core.pcb_geometry import (
    canonical_layer,
    ordered_copper_layers,
    pad_layers,
    trace_polygon,
    via_copper_polygon,
    via_layers,
)
from eprjphys.core.units import MIL_TO_MM

from .layout_model import footprint_hull
from .pad_probes import PadIndex, label
from .placement_geometry import Motion, land_shape, outline_shape, pair_metrics, project

_EPS = 1e-8
_MAX_BASELINE_BYTES = 512 * 1024


@dataclass(frozen=True, slots=True)
class _Feature:
    kind: str
    index: int
    net: str
    layers: frozenset[str]
    shape: sh.Geometry
    details: dict
    owner: str | None = None
    conductive: bool = True


def _polygon(points, holes=()):
    if len(points) < 3 or any(len(hole) < 3 for hole in holes):
        return None
    poly = sh.Polygon(points, holes)
    if not poly.is_valid:
        poly = poly.buffer(0)
    return None if poly.is_empty else poly


def _bounds(shape):
    return [round(v, 6) for v in shape.bounds]


def part_row(part, moves):
    motion = moves.get(part.refdes)
    xy = motion.center(part) if motion else (part.x_mm, part.y_mm)
    angle = round((part.angle_deg + (motion.degrees if motion else 0)) % 360, 6) % 360
    return dict(
        refdes=part.refdes,
        component_id=part.component_id,
        layer=part.layer,
        xy_mm=[round(x, 6) for x in xy],
        angle_deg=angle,
        # Convert from the unrounded anchor so that a subsequent pose_mil
        # check does not accumulate rounding at every tool boundary.
        pose_mil=[*(round(x / MIL_TO_MM, 8) for x in xy), angle],
        footprint=part.footprint_name or part.footprint,
        dnp=part.dnp,
    )


def _edge(outline, hull):
    if outline is None:
        return {"status": "unknown"}
    inside = outline.covers(hull)
    return dict(
        status="inside" if inside else "overhang",
        gap_mm=round(hull.distance(outline.boundary), 6) if inside else None,
        outside_area_mm2=0.0 if inside else round(hull.difference(outline).area, 6),
    )


def _limited(rows, limit):
    # The shape index owns nested feature details such as clip bounds and keepout types.
    return dict(count=len(rows), omitted=max(0, len(rows) - limit), items=deepcopy(rows[:limit]))


class SceneIndex:
    """Index saved solids once. Buffer long trace and via lists only inside query windows."""

    def __init__(self, index: PadIndex):
        board = index.board
        self.layers = ordered_copper_layers(board)
        self.outline = outline_shape(board.outline)
        self.lands = {}
        self.hulls = {}
        self.unresolved = []
        self.omitted = Counter()
        positions = {id(p): i for i, p in enumerate(board.pads)}
        for p in index.lands:
            self.lands[id(p)] = _Feature(
                "pad",
                positions[id(p)],
                p.net,
                pad_layers(p, self.layers, board=board),
                land_shape(p, {}),
                {"pad": label(p), "xy_mm": project(p, {})},
                p.refdes,
                p.is_conductive,
            )
        for ref, part in index.parts.items():
            if ref in index.duplicates:
                continue
            shapes = [self.lands[id(p)].shape for p in index.by_ref.get(ref, ())]
            hull = footprint_hull(part, shapes)
            if hull.is_empty or not hull.area:
                self.unresolved.append(ref)
                continue
            self.hulls[ref] = hull
        self.refs = tuple(self.hulls)
        self.part_tree = sh.STRtree(list(self.hulls.values()))
        self.solids = list(self.lands.values())
        # Only realized fills count as copper. A requested pour boundary is not a fill.
        for kind, regions in (("fill", board.polygons), ("keepout", board.keepouts)):
            for i, region in enumerate(regions):
                shape = _polygon(region.exterior_mm, getattr(region, "holes_mm", ()))
                if shape is None:
                    self.omitted[kind] += 1
                    continue
                layer = canonical_layer(region.layer, board=board)
                layers = self.layers if layer == "Multi-Layer" else [layer]
                details = {"bounds_mm": _bounds(shape)}
                if kind == "keepout":
                    details["prohibit_types"] = list(region.prohibit_types)
                self.solids.append(
                    _Feature(kind, i, getattr(region, "net", ""), frozenset(layers), shape, details)
                )
        self.solid_tree = sh.STRtree([f.shape for f in self.solids])

        # Keep the original board indices, including when a synthetic THT via is omitted.
        self.lines = []
        boxes = []
        for i, t in enumerate(board.traces):
            r = t.width_mm / 2
            if r <= 0:
                self.omitted["track"] += 1
                continue
            x, y = t.start_mm
            u, v = t.end_mm
            self.lines.append(("track", i))
            boxes.append((min(x, u) - r, min(y, v) - r, max(x, u) + r, max(y, v) + r))
        tht = {
            (p.net, round(p.x_mm, 5), round(p.y_mm, 5))
            for p in index.lands
            if p.drill_mm and p.plated
        }
        for i, via in enumerate(board.vias):
            x, y, r = via.x_mm, via.y_mm, via.pad_mm / 2
            if via.is_tht_pad and (via.net, round(x, 5), round(y, 5)) in tht:
                continue
            if r <= 0:
                self.omitted["via"] += 1
                continue
            self.lines.append(("via", i))
            boxes.append((x - r, y - r, x + r, y + r))
        self.line_tree = sh.STRtree(sh.box(*zip(*boxes, strict=True)) if boxes else [])

    def copper_in(self, board, window):
        for pos in sorted(self.line_tree.query(window)):
            yield self.line_at(board, pos)

    def line_at(self, board, pos):
        kind, i = self.lines[pos]
        if kind == "track":
            t = board.traces[i]
            return _Feature(
                kind,
                i,
                t.net,
                frozenset([canonical_layer(t.layer, board=board)]),
                trace_polygon(t),
                dict(start_mm=list(t.start_mm), end_mm=list(t.end_mm), width_mm=t.width_mm),
            )
        else:
            v = board.vias[i]
            return _Feature(
                kind,
                i,
                v.net,
                via_layers(v, self.layers, board=board),
                via_copper_polygon(v),
                dict(xy_mm=[v.x_mm, v.y_mm], drill_mm=v.drill_mm, pad_mm=v.pad_mm),
            )


class NeighborhoodIndex(PadIndex):
    """Directory and pair-only queries need no copper or hull construction."""

    def __init__(self, board):
        super().__init__(board)
        self._scene = None
        self._scene_lock = Lock()
        self._saved_routes = None
        self._saved_components = None

    @property
    def scene(self) -> SceneIndex:
        # Spatial directories and local measurements can be requested concurrently.
        with self._scene_lock:
            if self._scene is None:
                self._scene = SceneIndex(self)
            return self._scene

    def metrics(self, endpoints, moves, include_routes):
        if moves or not include_routes:
            return pair_metrics(self.board, endpoints, moves, include_routes)
        # Usually only the proposal changes between trials. Retain one fixed port set,
        # never an entire mutable routing network or a virtual copper path.
        key = tuple((label(a), label(b)) for a, b in endpoints)
        previous = self._saved_routes
        if previous and previous[0] == key:
            return previous[1].read()
        result = pair_metrics(self.board, endpoints, moves, include_routes)
        snapshot = JsonSnapshot.fit(encode_json(result), _MAX_BASELINE_BYTES)
        if snapshot is not None:
            self._saved_routes = (key, snapshot)
        return result

    def observe(self, refs, moves, radius, clearance, limit):
        """Reuse the saved neighborhood across actions, including all unabridged contacts."""
        key = (tuple(refs), radius, clearance, limit)
        previous = self._saved_components
        if not moves and previous and previous[0] == key:
            return previous[1].read()
        scene = LocalScene(self, refs, moves, radius, clearance, limit)
        parts, contacts = [], []
        for ref in refs:
            part, hits = scene.inspect(ref)
            parts.append(part)
            contacts.extend(hits)
        state = dict(
            components=parts,
            hull_overlaps=len(scene.overlaps),
            overlap_pairs=[list(pair) for pair in sorted(scene.overlaps)],
            unresolved_hulls=sorted(scene.unresolved),
            omitted_features=dict(scene.omitted),
        )
        if not moves:
            snapshot = JsonSnapshot.fit(encode_json((state, contacts)), _MAX_BASELINE_BYTES)
            if snapshot is not None:
                self._saved_components = (key, snapshot)
        return state, contacts


class LocalScene:
    """Overlay transformed lands on immutable saved copper. Tracks never follow a preview."""

    def __init__(
        self,
        index: NeighborhoodIndex,
        refs: list[str],
        moves: dict[str, Motion],
        radius: float,
        clearance: float | None,
        limit: int,
    ):
        self.index = index
        self.saved = index.scene
        self.moves = moves
        self.radius = radius
        self.clearance = clearance
        self.limit = limit
        self.overlaps = set()
        self.outline = self.saved.outline
        self.unresolved = self.saved.unresolved
        self.omitted = self.saved.omitted
        missing = sorted(set(refs) - self.saved.hulls.keys())
        if missing:
            raise ValueError(f"No resolved footprint or land geometry for {missing}.")
        self.hulls = ChainMap({}, self.saved.hulls)
        self.lands = ChainMap({}, self.saved.lands)
        self.moved = []
        for ref, motion in moves.items():
            self.hulls[ref] = motion.apply(self.hulls[ref])
            for p in self.index.by_ref.get(ref, ()):
                land = self.lands[id(p)]
                new = replace(
                    land,
                    shape=motion.apply(land.shape),
                    details=dict(land.details, xy_mm=project(p, moves)),
                )
                self.lands[id(p)] = new
                self.moved.append(new)

    def _window(self, ref):
        x0, y0, x1, y1 = self.hulls[ref].bounds
        r = max(self.radius, self.clearance or 0) + _EPS
        return sh.box(x0 - r, y0 - r, x1 + r, y1 + r)

    def _proximity(self, ref):
        hull = self.hulls[ref]
        side = canonical_layer(self.index.parts[ref].layer, board=self.index.board)
        others = []
        nearby = {self.saved.refs[i] for i in self.saved.part_tree.query(self._window(ref))}
        for r in nearby.union(self.moves):
            if r == ref or canonical_layer(self.index.parts[r].layer, board=self.index.board) != side:
                continue
            other = self.hulls[r]
            gap = hull.distance(other)
            if gap <= self.radius + _EPS:
                area = hull.intersection(other).area if gap == 0 else 0.0
                if area > _EPS:
                    self.overlaps.add(tuple(sorted((r, ref))))
                others.append(dict(refdes=r, gap_mm=round(gap, 6), overlap_mm2=round(area, 6)))
        others.sort(key=lambda v: (v["gap_mm"], -v["overlap_mm2"], v["refdes"]))
        return others

    def _around(self, ref):
        hull = self.hulls[ref]
        reach = max(self.radius, self.clearance or 0)
        window = self._window(ref)
        candidates = [
            self.saved.solids[i]
            for i in self.saved.solid_tree.query(window)
            if self.saved.solids[i].owner not in self.moves
        ]
        candidates.extend(self.moved)
        candidates.extend(self.saved.copper_in(self.index.board, window))
        for feature in sorted(candidates, key=lambda f: (f.kind, f.index)):
            if feature.owner != ref and hull.distance(feature.shape) <= reach + _EPS:
                yield feature

    def _candidates(self, lands):
        # A single large BGA can face thousands of tracks. A second, part-local tree
        # avoids checking every track against every land while retaining exact gaps.
        if len(lands) <= 8:
            return lambda shape: lands
        index = sh.STRtree([f.shape for f in lands])
        radius = (self.clearance or 0) + _EPS

        def near(shape):
            x0, y0, x1, y1 = shape.bounds
            bounds = sh.box(x0 - radius, y0 - radius, x1 + radius, y1 + radius)
            return (lands[i] for i in sorted(index.query(bounds)))

        return near

    def inspect(self, ref):
        part = self.index.parts[ref]
        hull = self.hulls[ref]
        row = part_row(part, self.moves)
        lands = [self.lands[id(p)] for p in self.index.by_ref.get(ref, ())]
        row["pads"] = [
            dict(
                deepcopy(f.details), net=f.net, layers=sorted(f.layers), bounds_mm=_bounds(f.shape)
            )
            for f in lands
        ]
        neighbors = self._proximity(ref)
        row.update(
            hull_bounds_mm=_bounds(hull),
            hull_xy_mm=[[round(x, 6), round(y, 6)] for x, y in hull.exterior.coords],
            edge=_edge(self.outline, hull),
            neighbors=_limited(neighbors, self.limit),
            hull_overlaps=sum(ref in pair for pair in self.overlaps),
        )
        nearby = defaultdict(list)
        contacts, conflicts, keepouts = [], [], []
        candidates = self._candidates(lands)
        for other in self._around(ref):
            distance = hull.distance(other.shape)
            meta = dict(
                kind=other.kind,
                index=other.index,
                net=other.net,
                layers=sorted(other.layers),
                **other.details,
            )
            if distance <= self.radius:
                nearby[other.kind].append(dict(meta, hull_gap_mm=round(distance, 6)))
            if other.kind == "keepout":
                if distance <= _EPS and (
                    canonical_layer(part.layer, board=self.index.board) in other.layers
                    or any(not other.layers.isdisjoint(f.layers) for f in lands)
                ):
                    keepouts.append(meta)
                continue
            if distance > (self.clearance or 0) + _EPS:
                continue
            for land in candidates(other.shape):
                if land.layers.isdisjoint(other.layers):
                    continue
                gap = land.shape.distance(other.shape)
                touches = gap <= _EPS
                entry = dict(
                    pad=land.details["pad"],
                    land_index=land.index,
                    kind=other.kind,
                    index=other.index,
                    net=other.net,
                    gap_mm=round(gap, 6),
                    layers=sorted(land.layers & other.layers),
                )
                if other.kind == "pad":
                    entry["other_pad"] = other.details["pad"]
                conductors = land.conductive and other.conductive
                if conductors and are_same_assigned_net(land.net, other.net):
                    if touches:
                        contacts.append(entry)
                    continue
                if touches or gap + _EPS < (self.clearance or 0):
                    code = "touch" if touches else "below_screening_gap"
                    if not conductors:
                        code = "hole_intersection" if touches else "hole_nearby"
                    conflicts.append(dict(entry, reason=code))
        conflicts.sort(key=lambda v: (v["gap_mm"], v["kind"], v["index"], v["pad"]))
        row.update(
            nearby={
                kind: _limited(sorted(values, key=lambda e: e["hull_gap_mm"]), self.limit)
                for kind, values in nearby.items()
            },
            keepout_intersections=_limited(keepouts, self.limit),
            placement_prohibitions=sum(
                self.index.board.keepouts[k["index"]].blocks_placement for k in keepouts
            ),
            same_net_contacts=_limited(contacts, self.limit),
            copper_flags=_limited(conflicts, self.limit),
        )
        return row, contacts
