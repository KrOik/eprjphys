"""Cascaded LC EDA fanout, power stitching, return vias and ground stitching."""

from __future__ import annotations

import heapq
import math
from collections import defaultdict
from dataclasses import dataclass, field, replace
from itertools import islice

import numpy as np
import shapely as shp
from shapely import LineString, Point, Polygon

from eprjphys.core.ir import BoardGeometry, Via
from eprjphys.core.units import MIL_TO_MM
from eprjphys.patching.corridor import on_layer
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.patching.virtual_apply import _apply_add_via
from eprjphys.solvers.geodesic_2d import exact_edt_mm, geodesic_distance_mm
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.stitch_coverage import (
    CopperScene,
    iter_pour_batches,
    measure_board_return_vias,
    pad_shape,
)
from eprjphys.solvers.stitch_progress import advance, complete

STEPS = ("pad", "power", "return", "ground")
SIZES = ((0.60, 0.30), (0.45, 0.25))
CLEARANCE = 0.15


@dataclass(frozen=True)
class UnfixableSpot:
    step: str
    net: str
    x_mm: float
    y_mm: float
    reason: str
    layer: str = ""
    sub_reason: str = ""
    conflict_detail: str = ""
    spacing_deficit_mm: float | None = None
    reason_zh: str = ""
    remedy_zh: str = ""


_LAYER_ZH_MAP: dict[str, str] = {
    "toplayer": "顶层",
    "top": "顶层",
    "top layer": "顶层",
    "f.cu": "顶层",
    "bottomlayer": "底层",
    "bottom": "底层",
    "bot": "底层",
    "bottom layer": "底层",
    "b.cu": "底层",
}


def _layer_zh(layer: str | None) -> str:
    if not layer:
        return ""
    raw = str(layer).strip()
    mapped = _LAYER_ZH_MAP.get(raw.lower())
    if mapped:
        return mapped
    if raw.lower().startswith("innerlayer"):
        suffix = raw[10:].strip()
        return f"内层{suffix}" if suffix else "内层"
    return raw


@dataclass
class StitchPlan:
    patches: list[AdditivePatch] = field(default_factory=list)
    blocked: list[UnfixableSpot] = field(default_factory=list)
    stages: dict = field(default_factory=dict)
    board: BoardGeometry | None = None
    effective_rules: dict = field(default_factory=dict)


def resolve_stitch_rules(
    board: BoardGeometry,
    *,
    min_via_drill_mm: float | None = None,
    min_via_pad_mm: float | None = None,
    clearance_mm: float | None = None,
    hole_clearance_mm: float | None = None,
    default_via_drill_mm: float | None = None,
    default_via_pad_mm: float | None = None,
    default_trace_width_mm: float | None = None,
    min_trace_width_mm: float | None = None,
    max_trace_width_mm: float | None = None,
) -> tuple[tuple[tuple[float, float], ...], float, float, dict]:
    """Resolve DRC-compliant via size ladder and clearances from board rules + overrides."""
    rules = getattr(board, "design_rules", None)
    rule_source = "default"
    if rules is not None:
        rule_source = rules.source

    eff_min_drill = (
        float(min_via_drill_mm)
        if min_via_drill_mm is not None
        else (rules.min_via_drill_mm if rules is not None else None)
    )
    eff_min_pad = (
        float(min_via_pad_mm)
        if min_via_pad_mm is not None
        else (rules.min_via_pad_mm if rules is not None else None)
    )
    eff_clearance = (
        float(clearance_mm)
        if clearance_mm is not None
        else max(
            CLEARANCE,
            float(rules.min_clearance_mm)
            if (rules is not None and rules.min_clearance_mm is not None)
            else CLEARANCE,
        )
    )
    eff_hole_clearance = (
        float(hole_clearance_mm)
        if hole_clearance_mm is not None
        else (
            float(rules.hole_clearance_mm)
            if (rules is not None and rules.hole_clearance_mm is not None)
            else 0.0
        )
    )
    if any(
        v is not None
        for v in (
            min_via_drill_mm,
            min_via_pad_mm,
            clearance_mm,
            hole_clearance_mm,
            default_via_drill_mm,
            default_via_pad_mm,
            default_trace_width_mm,
            min_trace_width_mm,
            max_trace_width_mm,
        )
    ):
        rule_source = "override"

    eps = 1e-6
    candidates: list[tuple[float, float]] = []
    if default_via_pad_mm is not None and default_via_drill_mm is not None:
        ov_pad = round(float(default_via_pad_mm), 4)
        ov_drill = round(float(default_via_drill_mm), 4)
        if (eff_min_pad is None or ov_pad >= eff_min_pad - eps) and (
            eff_min_drill is None or ov_drill >= eff_min_drill - eps
        ):
            candidates.append((ov_pad, ov_drill))
    if rules is not None and rules.default_via_pad_mm and rules.default_via_drill_mm:
        def_pad = round(float(rules.default_via_pad_mm), 4)
        def_drill = round(float(rules.default_via_drill_mm), 4)
        if (eff_min_pad is None or def_pad >= eff_min_pad - eps) and (
            eff_min_drill is None or def_drill >= eff_min_drill - eps
        ):
            candidates.append((def_pad, def_drill))

    for pad, drill in SIZES:
        if (eff_min_pad is None or pad >= eff_min_pad - eps) and (
            eff_min_drill is None or drill >= eff_min_drill - eps
        ):
            candidates.append((pad, drill))

    if eff_min_pad is not None or eff_min_drill is not None:
        floor_drill = round(eff_min_drill if eff_min_drill is not None else 0.30, 4)
        floor_pad = round(
            max(eff_min_pad if eff_min_pad is not None else floor_drill + 0.20, floor_drill + 0.15),
            4,
        )
        candidates.append((floor_pad, floor_drill))

    # Deduplicate (preferring larger standard vias first)
    seen: set[tuple[float, float]] = set()
    sizes_list: list[tuple[float, float]] = []
    for pad, drill in candidates:
        key = (round(pad, 3), round(drill, 3))
        if key not in seen:
            seen.add(key)
            sizes_list.append((round(pad, 4), round(drill, 4)))
    sizes_list.sort(key=lambda s: (s[0], s[1]), reverse=True)
    sizes = tuple(sizes_list) if sizes_list else SIZES

    meta: dict = {
        "source": rule_source,
        "via_sizes_mm": [{"pad_mm": p, "drill_mm": d} for p, d in sizes],
        "clearance_mm": round(eff_clearance, 4),
        "hole_clearance_mm": round(eff_hole_clearance, 4),
    }
    if default_trace_width_mm is not None:
        meta["default_trace_width_mm"] = round(float(default_trace_width_mm), 4)
    if min_trace_width_mm is not None:
        meta["min_trace_width_mm"] = round(float(min_trace_width_mm), 4)
    if max_trace_width_mm is not None:
        meta["max_trace_width_mm"] = round(float(max_trace_width_mm), 4)
    return sizes, eff_clearance, eff_hole_clearance, meta


def _snap(x, y):
    return tuple(round(round(t / MIL_TO_MM) * MIL_TO_MM, 6) for t in (x, y))


def _cuts(geom, disc, radius):
    if not geom.intersects(disc):
        return False
    window = disc.centroid.buffer(3 * radius)
    if geom.covers(window):
        return False
    local = geom.intersection(window)

    def components(shape):
        return sum(g.area > 1e-10 for g in shp.get_parts(shape))

    return components(local.difference(disc)) > components(local)


def _splits_foreign_pour_neck(board, net, x_mm, y_mm, antipad_radius_mm=0.45):
    scene = board if isinstance(board, CopperScene) else CopperScene(board)
    disc = Point(x_mm, y_mm).buffer(antipad_radius_mm)
    return any(_cuts(g, disc, antipad_radius_mm) for (n, _), g in scene.fill.items() if n != net)


class _Placement:
    """Query solid primitives by spatial index. Track new holes and lines immediately."""

    def __init__(
        self,
        scene,
        step,
        *,
        min_via_drill_mm=None,
        min_via_pad_mm=None,
        clearance_mm=None,
        hole_clearance_mm=None,
        default_via_drill_mm=None,
        default_via_pad_mm=None,
        default_trace_width_mm=None,
        min_trace_width_mm=None,
        max_trace_width_mm=None,
    ):
        self.scene, self.step = scene, step
        (
            self.sizes,
            self.clearance,
            self.hole_clearance,
            self.effective_rules,
        ) = resolve_stitch_rules(
            scene.board,
            min_via_drill_mm=min_via_drill_mm,
            min_via_pad_mm=min_via_pad_mm,
            clearance_mm=clearance_mm,
            hole_clearance_mm=hole_clearance_mm,
            default_via_drill_mm=default_via_drill_mm,
            default_via_pad_mm=default_via_pad_mm,
            default_trace_width_mm=default_trace_width_mm,
            min_trace_width_mm=min_trace_width_mm,
            max_trace_width_mm=max_trace_width_mm,
        )
        self.plan = StitchPlan(effective_rules=self.effective_rules)
        self.extra = defaultdict(list)
        self.voids = defaultdict(list)
        board = scene.board
        solids = [(pad_shape(p), p.net, p.layer, True) for p in board.pads]
        solid_meta: list[tuple[str, str, str | None, str | None]] = [
            (
                "pad",
                f"{p.refdes}.{p.pin}"
                if (p.refdes and p.pin)
                else (p.refdes or p.net or "焊盘"),
                p.net,
                p.layer,
            )
            for p in board.pads
        ]
        solids += [
            (Point(v.x_mm, v.y_mm).buffer(v.pad_mm / 2), v.net, None, True) for v in scene.holes
        ]
        solid_meta += [
            (
                "via",
                (f"通孔焊盘({v.net})" if getattr(v, "is_tht_pad", False) else f"过孔({v.net})")
                if v.net
                else ("通孔焊盘" if getattr(v, "is_tht_pad", False) else "过孔"),
                v.net,
                None,
            )
            for v in scene.holes
        ]
        # Virtual edits append only. Reuse the exact same GEOS buffers at later stages.
        if not hasattr(scene, "trace_obstacles"):
            scene.trace_obstacles = []
        if not hasattr(scene, "trace_obstacle_meta"):
            scene.trace_obstacle_meta = []
        for i in range(len(scene.trace_obstacles), len(board.traces)):
            if i % 512 == 0:
                check_solver_cancelled()
            t = board.traces[i]
            scene.trace_obstacles.append(
                (LineString([t.start_mm, t.end_mm]).buffer(t.width_mm / 2), t.net, t.layer, False)
            )
            scene.trace_obstacle_meta.append(
                ("trace", f"走线({t.net})" if t.net else "走线", t.net, t.layer)
            )
        if len(scene.trace_obstacle_meta) < len(board.traces):
            for i in range(len(scene.trace_obstacle_meta), len(board.traces)):
                t = board.traces[i]
                scene.trace_obstacle_meta.append(
                    ("trace", f"走线({t.net})" if t.net else "走线", t.net, t.layer)
                )
        solids.extend(scene.trace_obstacles[: len(board.traces)])
        solid_meta.extend(scene.trace_obstacle_meta[: len(board.traces)])

        def _ko_blocks_via(k) -> bool:
            pts = getattr(k, "prohibit_types", ())
            return not pts or any(
                str(t).strip().upper() in {"VIA", "VIAS", "ALL", "*"} for t in pts
            )

        def _ko_layer_for_stitch(layer_name: str) -> str | None:
            norm = (layer_name or "").strip().lower().replace("-", "").replace(" ", "")
            if norm in {"", "all", "*", "multilayer", "alllayers"}:
                return None
            return layer_name

        via_keepouts = []
        track_keepouts = []
        self._track_ko_layers = []
        for k in board.keepouts:
            if len(k.exterior_mm) < 3 or not any(on_layer(ly, k.layer) for ly in scene.layers):
                continue
            geom = Polygon(k.exterior_mm).buffer(0)
            if k.blocks_tracks:
                track_keepouts.append(geom)
                self._track_ko_layers.append(k.layer)
            if _ko_blocks_via(k):
                ly = _ko_layer_for_stitch(k.layer)
                via_keepouts.append(geom)
                solids.append((geom, None, ly, True))
                solid_meta.append(("keepout", "禁布区", None, ly))
        self._track_ko_tree = shp.STRtree(track_keepouts)
        self._via_keepouts = via_keepouts
        self._via_ko_mask = None
        self._is_via_ko = np.array([m[0] == "keepout" for m in solid_meta], dtype=bool)
        self.solids = solids
        self.solid_meta = solid_meta
        self._owners = None
        self._trace_nets = np.asarray(
            [None if hard else owner for _, owner, _, hard in solids], dtype=object
        )
        self._codes = {}
        self._free_mask = None
        self._fill_keys = list(scene.fill)
        self._fill_tree = shp.STRtree(list(scene.fill.values()))
        self.tree = shp.STRtree([s[0] for s in solids])
        for shape in scene.fill.values():
            shp.prepare(shape)

    def via_keepout_radius(self, size):
        pad_r = size[0] / 2 + self.clearance
        hole_r = size[1] / 2 + self.hole_clearance if self.hole_clearance > 0 else 0.0
        return max(pad_r, hole_r)

    @staticmethod
    def _bucket(xy):
        # A stub extends at most 1.2 mm, a neck check at most 3 * 0.45 mm.
        return math.floor(xy[0] / 4), math.floor(xy[1] / 4)

    def blocking(self, indices, net):
        # Broad-phase radius includes electrical clearance. Keepouts are tested
        # against the unexpanded land in clear(), not against this larger radius.
        return (self._trace_nets[indices] != net) & ~self._is_via_ko[indices]

    def _raster_owners(self):
        """Classify original cell centres once. 0 = empty, -1 = hard or mixed.

        A cell inside traces of only one net is exempt exclusively for that net.
        Keep the exact snapped disc/line and copper-neck tests in clear().
        """
        grid = self.scene.grid
        owners = np.zeros(grid.shape, dtype=np.int32)
        codes = np.array(
            [
                -1 if hard else self._codes.setdefault(net, len(self._codes) + 1)
                for _, net, _, hard in self.solids
            ],
            dtype=np.int32,
        )
        stride = max(1, 16384 // grid.shape[1])
        for row in range(0, grid.shape[0], stride):
            check_solver_cancelled()
            part = owners[row : row + stride]
            x, y = grid.xy(np.arange(row, row + len(part))[:, None], np.arange(grid.shape[1]))
            x, y = np.broadcast_arrays(x, y)
            hits, shapes = self.tree.query(shp.points(x.ravel(), y.ravel()), predicate="within")
            copper = ~self._is_via_ko[shapes]
            hits, shapes = hits[copper], shapes[copper]
            cell = part.ravel()
            cell[hits] = codes[shapes]
            cell[hits[cell[hits] != codes[shapes]]] = -1
        if self.scene.outline is not None:
            owners[~grid.mask(self.scene.outline)] = -1
        self._owners = owners

    def clearance_mask(self, net):
        if self._owners is None:
            self._raster_owners()
        code = self._codes.get(net)
        if code is None and self._free_mask is not None:
            return self._free_mask
        free = self._owners == 0
        if code is not None:
            free |= self._owners == code
        depth = exact_edt_mm(free, self.scene.grid.pixel_mm)
        snap = math.sqrt(2) * MIL_TO_MM / 2
        min_radius = min(self.via_keepout_radius(s) for s in self.sizes)
        valid = depth >= min_radius - snap
        if self._via_keepouts:
            if self._via_ko_mask is None:
                # Unsnapped candidate centres may move by half a mil per axis.
                pad_r = max(0.0, min(s[0] for s in self.sizes) / 2 - snap)
                restricted = shp.union_all(self._via_keepouts).buffer(pad_r)
                self._via_ko_mask = self.scene.grid.mask(restricted)
            valid &= ~self._via_ko_mask
        if code is None:
            self._free_mask = valid
        return valid

    def _foreign(self, disc, net):
        for idx in self._fill_tree.query(disc):
            key = self._fill_keys[idx]
            if key[0] != net and self.scene.fill[key].intersects(disc):
                yield key, self.scene.fill[key]

    def clear(self, net, xy, size, line=None):
        radius = self.via_keepout_radius(size)
        pt = Point(xy)
        disc = pt.buffer(radius)
        if self.scene.outline is not None and not self.scene.outline.covers(disc):
            return False
        checks = [(disc, None)]
        if line:
            path, layer, width = line
            trace = LineString(path).buffer(width / 2 + self.clearance)
            axis = LineString(path)
            for idx in self._track_ko_tree.query(axis, predicate="dwithin", distance=width / 2):
                if on_layer(layer, self._track_ko_layers[idx]) and (
                    axis.distance(self._track_ko_tree.geometries[idx]) < width / 2 - 1e-10
                ):
                    return False
            if self.scene.outline is not None and not self.scene.outline.covers(trace):
                return False
            checks.append((trace, layer))
        i, j = self._bucket(xy)
        neighbors = [(r, c) for r in range(i - 1, i + 2) for c in range(j - 1, j + 2)]
        for shape, layer in checks:
            for idx in self.tree.query(shape, predicate="intersects"):
                s_geom, other, solid_layer, hard = self.solids[idx]
                if layer and solid_layer and solid_layer != layer:
                    continue
                if self.solid_meta[idx][0] == "keepout":
                    if layer is None and pt.distance(s_geom) < size[0] / 2 - 1e-10:
                        return False
                    continue
                if other != net or (not layer and hard):
                    return False
            if any(
                (owner != net or (not layer and hole)) and shape.intersects(g)
                for cell in neighbors
                for g, owner, hole in self.extra.get(cell, ())
            ):
                return False
        for key, g in self._foreign(disc, net):
            nearby = [
                v
                for cell in neighbors
                for v in self.voids.get((key, cell), ())
                if v.distance(pt) < 3 * radius
            ]
            if nearby:
                g = g.difference(shp.union_all(nearby))
            if _cuts(g, disc, radius):
                return False
        return True

    def add(self, net, xy, size, **params):
        x, y = xy
        top, bottom = self.scene.layers[0], self.scene.layers[-1]
        kind = PatchKind.ADD_STITCHING_VIA
        if "stub_points_mm" in params:
            kind = PatchKind.ADD_PAD_VIA
            params["stub_layer_id"] = self.scene.board.layer_name_to_id().get(
                params["stub_layer"], 1 if params["stub_layer"] == top else 2
            )
            stub = LineString(params["stub_points_mm"]).buffer(params["stub_width_mm"] / 2)
            self.extra[self._bucket(xy)].append((stub, net, False))
        self.extra[self._bucket(xy)].append((Point(xy).buffer(size[0] / 2), net, True))
        disc = Point(xy).buffer(self.via_keepout_radius(size))
        for key, _ in self._foreign(disc, net):
            self.voids[key, self._bucket(xy)].append(disc)
        patch = AdditivePatch(
            f"stitch-{self.step}-{len(self.plan.patches) + 1:05d}",
            kind,
            net,
            f"{top}->{bottom}",
            dict(
                x_mm=x,
                y_mm=y,
                pad_mm=size[0],
                drill_mm=size[1],
                start_layer=top,
                end_layer=bottom,
                **params,
            ),
        )
        self.plan.patches.append(patch)
        return Via(net, x, y, size[1], size[0], top, bottom)

    def block(
        self,
        net,
        xy,
        reason,
        layer="",
        *,
        sub_reason="",
        conflict_detail="",
        spacing_deficit_mm=None,
        reason_zh="",
        remedy_zh="",
    ):
        self.plan.blocked.append(
            UnfixableSpot(
                self.step,
                net,
                float(xy[0]),
                float(xy[1]),
                reason,
                layer,
                sub_reason=sub_reason,
                conflict_detail=conflict_detail,
                spacing_deficit_mm=(
                    round(float(spacing_deficit_mm), 4)
                    if spacing_deficit_mm is not None and math.isfinite(float(spacing_deficit_mm))
                    else None
                ),
                reason_zh=reason_zh,
                remedy_zh=remedy_zh,
            )
        )


def _diagnose_site_conflict(place: _Placement, net: str, xy: tuple[float, float], size=None):
    """Identify the tightest geometric constraint blocking a via placement at `xy`."""
    min_size = size or place.sizes[-1]
    pad_mm, drill_mm = float(min_size[0]), float(min_size[1])
    req_r = place.via_keepout_radius(min_size)
    pt = Point(xy)
    disc = pt.buffer(req_r)
    scene = place.scene

    if scene.outline is not None and not scene.outline.covers(disc):
        edge_dist = (
            float(scene.outline.boundary.distance(pt))
            if scene.outline.covers(pt)
            else 0.0
        )
        deficit = max(0.005, req_r - edge_dist)
        return (
            "board_edge_clearance",
            f"距板框或槽孔边界仅 {edge_dist:.2f} mm（焊盘半径+安全间距需 ≥{req_r:.2f} mm）",
            deficit,
            f"距板框边界净空不足（差 {deficit:.2f} mm）",
            f"建议减小缝合过孔外径（当前最小 {pad_mm:.2f}/{drill_mm:.2f} mm）或放宽板边安全间距",
        )

    best_hit: tuple[float, str, str, str | None, str | None] | None = None
    search_shape = pt.buffer(req_r + 0.05)
    for idx in place.tree.query(search_shape, predicate="intersects"):
        geom, other, on_layer, hard = place.solids[idx]
        if other != net or hard:
            kind, label, owner_net, obs_layer = place.solid_meta[idx]
            eff_req = 0.5 * pad_mm if kind == "keepout" else req_r
            dist = float(geom.distance(pt))
            if dist < eff_req + 1e-6:
                cand = (dist, kind, label, owner_net, obs_layer)
                if best_hit is None or cand[0] < best_hit[0]:
                    best_hit = cand

    i_b, j_b = place._bucket(xy)
    neighbors = [(r, c) for r in range(i_b - 1, i_b + 2) for c in range(j_b - 1, j_b + 2)]
    for cell in neighbors:
        for g, owner, is_hole in place.extra.get(cell, ()):
            if owner != net or is_hole:
                dist = float(g.distance(pt))
                if dist < req_r + 1e-6:
                    kind = "via" if is_hole else "trace"
                    label = f"已规划过孔({owner})" if is_hole else f"扇出短线({owner})"
                    cand = (dist, kind, label, owner, None)
                    if best_hit is None or cand[0] < best_hit[0]:
                        best_hit = cand

    if best_hit is not None:
        dist, kind, label, owner_net, obs_layer = best_hit
        deficit = max(0.005, (0.5 * pad_mm if kind == "keepout" else req_r) - dist)
        layer_prefix = f"{_layer_zh(obs_layer)} " if obs_layer else ""
        if kind == "keepout":
            return (
                "keepout_clearance",
                f"落入或紧邻禁布区（安全间距差 {deficit:.2f} mm）",
                deficit,
                f"受禁布区阻挡（净空差 {deficit:.2f} mm）",
                "建议避开禁布区，或在 EDA 中核对禁布区边界",
            )
        if kind == "pad":
            same_tag = "同网" if owner_net == net else "邻近"
            return (
                "pad_clearance",
                (
                    f"距{layer_prefix}{same_tag}焊盘 {label} 净空不足"
                    f"（需安全间距 ≥{place.clearance:.2f} mm，差 {deficit:.2f} mm）"
                ),
                deficit,
                f"与{layer_prefix}焊盘 {label} 间距不足（差 {deficit:.2f} mm）",
                f"建议减小过孔焊盘外径（当前 {pad_mm:.2f} mm）或适当增大缝合间距",
            )
        if kind == "trace":
            return (
                "foreign_trace_clearance",
                (
                    f"距{layer_prefix}{label} 净空不足"
                    f"（需安全间距 ≥{place.clearance:.2f} mm，差 {deficit:.2f} mm）"
                ),
                deficit,
                f"与{layer_prefix}{label} 净空不足（差 {deficit:.2f} mm）",
                f"建议减小缝合过孔外径（当前 {pad_mm:.2f} mm）、微调邻近信号走线或放宽缝合间距",
            )
        return (
            "via_spacing_deficit",
            f"距邻近{label} 焊盘环宽/孔间距不足（需中心距 ≥{req_r:.2f}+r mm，差 {deficit:.2f} mm）",
            deficit,
            f"与邻近{label} 孔距不足（差 {deficit:.2f} mm）",
            (
                f"该处周围已有过孔，建议增大缝合孔距或减小过孔外径"
                f"（当前 {pad_mm:.2f}/{drill_mm:.2f} mm）"
            ),
        )

    for key, g in place._foreign(disc, net):
        nearby = [
            v
            for cell in neighbors
            for v in place.voids.get((key, cell), ())
            if v.distance(pt) < 3 * req_r
        ]
        if nearby:
            g = g.difference(shp.union_all(nearby))
        if _cuts(g, disc, req_r):
            fk_net, fk_layer = key
            fk_layer_zh = _layer_zh(fk_layer)
            return (
                "foreign_pour_neck_split",
                f"过孔反焊盘隔离圈会割断 {fk_layer_zh} 异网铺铜 ({fk_net}) 的狭窄连接走廊",
                None,
                f"打孔反焊盘会割断 {fk_layer_zh} 异网铺铜 ({fk_net}) 细颈",
                f"建议加宽 {fk_layer_zh} 上的 {fk_net} 铺铜走廊，或减小缝合过孔外径与安全间距",
            )

    return None


def _diagnose_pour_stitch_block(
    place: _Placement,
    fields: list,
    field_idx: int,
    xy: tuple[float, float],
    sl: tuple[slice, slice],
    reach: np.ndarray,
    limit_mm: float,
) -> dict:
    """Explain why `no_legal_stitch` occurred for an uncovered pour region."""
    f = fields[field_idx]
    net = f.net
    layer = f.layer
    layer_zh = _layer_zh(layer)
    scene = place.scene
    grid = scene.grid
    min_size = place.sizes[-1]
    other_layers = [_layer_zh(other.layer) for other in fields if other.layer != layer]
    other_desc = "/".join(other_layers) if other_layers else "对侧参考层"

    eligible_in_reach = np.argwhere(f.eligible[sl] & np.isfinite(reach))
    if eligible_in_reach.size == 0:
        return dict(
            sub_reason="missing_opposite_layer_copper",
            conflict_detail=(
                f"{layer_zh}该区域周边 {limit_mm:.1f} mm 测地范围内，"
                f"{other_desc}缺少重叠的 {net} 铜皮"
            ),
            spacing_deficit_mm=None,
            reason_zh=f"对侧层（{other_desc}）缺少重叠的 {net} 铺铜，无法形成双层缝合落点",
            remedy_zh=(
                f"建议在{other_desc}补充 {net} 铺铜并重铺铜，"
                f"或适当放宽缝合间距（当前 {limit_mm:.1f} mm）"
            ),
        )

    order = np.argsort(reach[tuple(eligible_in_reach.T)], kind="stable")
    probe_rcs = [
        tuple(eligible_in_reach[idx] + [s.start for s in sl]) for idx in order[:8]
    ]

    narrow_sliver = False
    best_conflict = None
    for cand_rc in probe_rcs:
        snapped_xy = _snap(*grid.xy(*cand_rc))
        pt = Point(snapped_xy)
        touched = [
            fld for fld in fields if fld.eligible[cand_rc] and scene.fill[net, fld.layer].covers(pt)
        ]
        conflict = _diagnose_site_conflict(place, net, snapped_xy, min_size)
        if conflict is not None:
            if best_conflict is None or (
                conflict[2] is not None
                and (best_conflict[2] is None or conflict[2] < best_conflict[2])
            ):
                best_conflict = conflict
        elif len(touched) < 2:
            narrow_sliver = True

    if best_conflict is None:
        best_conflict = _diagnose_site_conflict(place, net, _snap(*xy), min_size)

    if best_conflict is not None:
        sub_reason, detail, deficit, reason_zh, remedy_zh = best_conflict
        return dict(
            sub_reason=sub_reason,
            conflict_detail=detail,
            spacing_deficit_mm=deficit,
            reason_zh=reason_zh,
            remedy_zh=remedy_zh,
        )

    if narrow_sliver:
        return dict(
            sub_reason="narrow_copper_or_cutout",
            conflict_detail=(
                f"{layer_zh}与{other_desc}的 {net} 重叠铜皮过窄或紧邻挖空边缘，"
                f"格点对齐后不足以容纳 {min_size[0]:.2f} mm 焊盘环宽"
            ),
            spacing_deficit_mm=None,
            reason_zh=f"双层 {net} 重叠铜皮过窄或位于挖空边缘，焊盘环宽不足",
            remedy_zh=(
                f"建议扩大双层 {net} 铺铜重叠宽度，"
                f"或减小缝合过孔外径（当前 {min_size[0]:.2f} mm）"
            ),
        )

    return dict(
        sub_reason="clearance_or_spacing_blocked",
        conflict_detail=(
            f"{layer_zh}周边 {limit_mm:.1f} mm 范围内所有双层重叠点均受安全间距约束阻挡"
        ),
        spacing_deficit_mm=None,
        reason_zh=f"{layer_zh}周边 {limit_mm:.1f} mm 内无满足安全间距的合法缝合孔位",
        remedy_zh=(
            f"建议适当增大缝合间距、减小过孔外径（当前 {min_size[0]:.2f} mm）"
            "或清理邻近走线净空"
        ),
    )


def _diagnose_pad_fanout_block(place: _Placement, pad, domains: dict, width_mm: float) -> dict:
    """Explain why `no_clear_fanout_or_solid_landing` occurred for an SMD pad."""
    pad_label = f"{pad.refdes}.{pad.pin}" if (pad.refdes and pad.pin) else (pad.refdes or "焊盘")
    layer_zh = _layer_zh(pad.layer)
    min_size = place.sizes[-1]
    landing = domains.get((pad.net, pad.layer, min_size)) or []
    coords = np.rint((_FANOUT_OFFSETS + (pad.x_mm, pad.y_mm)) / MIL_TO_MM) * 254 / 10000
    has_landing = False
    for plane in landing:
        if np.any(shp.intersects_xy(plane, *coords.T)):
            has_landing = True
            break
    if not landing or not has_landing:
        return dict(
            sub_reason="no_opposite_solid_copper",
            conflict_detail=(
                f"{layer_zh}焊盘 {pad_label} 周边 1.2 mm 扇出半径内，其他铜层缺少可承载 "
                f"{min_size[0]:.2f} mm 焊盘的 {pad.net} 实铜铺铜"
            ),
            spacing_deficit_mm=None,
            reason_zh=f"焊盘 {pad_label} 周边 1.2 mm 内他层无可用的 {pad.net} 实铜落点",
            remedy_zh=f"建议在相邻内层或对侧层补充 {pad.net} 铺铜，或在 EDA 中手动拉长扇出走线",
        )

    conflict = _diagnose_site_conflict(place, pad.net, (pad.x_mm, pad.y_mm), min_size)
    if conflict is not None and conflict[0] != "pad_clearance":
        sub_reason, detail, deficit, reason_zh, remedy_zh = conflict
        return dict(
            sub_reason=sub_reason,
            conflict_detail=f"焊盘 {pad_label} 扇出受阻：{detail}",
            spacing_deficit_mm=deficit,
            reason_zh=f"焊盘 {pad_label} 扇出通道受阻（{reason_zh}）",
            remedy_zh=remedy_zh,
        )
    return dict(
        sub_reason="fanout_clearance_blocked",
        conflict_detail=(
            f"{layer_zh}焊盘 {pad_label} 周边 1.2 mm 内扇出过孔 "
            f"({min_size[0]:.2f}/{min_size[1]:.2f} mm) "
            f"与短线 (宽 {width_mm:.2f} mm) 受邻近焊盘/走线净空阻挡"
        ),
        spacing_deficit_mm=None,
        reason_zh=f"焊盘 {pad_label} 周围器件/走线密集，扇出短线或过孔净空不足",
        remedy_zh=(
            f"建议减小扇出过孔外径（当前 {min_size[0]:.2f} mm）或线宽，"
            "或在 EDA 中微调周边走线"
        ),
    )


def _diagnose_outside_ground_block(target) -> dict:
    v = target.via
    uncovered = [_layer_zh(e.layer) for e in target.ends if e.ground_net is None]
    layers_txt = "、".join(dict.fromkeys(uncovered)) if uncovered else "换层端点"
    return dict(
        sub_reason="outside_reference_ground",
        conflict_detail=(
            f"信号换层过孔 ({v.net}) 在 {layers_txt} 对应的相邻层未处于任何参考地铺铜区域内"
        ),
        spacing_deficit_mm=None,
        reason_zh=f"信号孔 {v.net}（{layers_txt}）位于参考地铺铜范围外，无法就近建立回流地孔",
        remedy_zh=(
            "建议扩展相邻参考层的 GND 铺铜边界以覆盖该换层过孔区域，"
            "或将信号过孔移入地平面覆盖区"
        ),
    )


def _diagnose_return_via_block(
    place: _Placement,
    target,
    gnd_net: str,
    refs: list[tuple[str, str]],
    target_distance_mm: float,
) -> dict:
    v = target.via
    min_size = place.sizes[-1]
    ref_layers_zh = "、".join(_layer_zh(r[1]) for r in refs)
    sites = list(_return_sites(v, target_distance_mm, (min_size,)))
    if not sites:
        return dict(
            sub_reason="return_distance_too_small",
            conflict_detail=(
                f"回流搜索半径 {target_distance_mm:.2f} mm 小于信号孔与回流孔最小中心距"
            ),
            spacing_deficit_mm=None,
            reason_zh=f"回流目标距离 {target_distance_mm:.2f} mm 过小，无法容纳回流过孔焊盘间距",
            remedy_zh=f"建议增大回流覆盖距离（当前 {target_distance_mm:.2f} mm）或减小过孔焊盘外径",
        )
    pts = np.asarray([xy for xy, _ in sites])
    overlap = np.ones(len(pts), dtype=bool)
    for key in refs:
        overlap &= shp.intersects_xy(place.scene.fill[key], *pts.T)
    if not np.any(overlap):
        return dict(
            sub_reason="missing_common_reference_overlap",
            conflict_detail=(
                f"信号孔 {v.net} 周边 {target_distance_mm:.2f} mm 内，参考地层（{ref_layers_zh}）"
                f"无公共重叠的 {gnd_net} 实铜区"
            ),
            spacing_deficit_mm=None,
            reason_zh=(
                f"参考地层（{ref_layers_zh}）在 {target_distance_mm:.2f} mm 内"
                f"无公共重叠 {gnd_net} 铜皮"
            ),
            remedy_zh=f"建议补齐 {ref_layers_zh} 的 {gnd_net} 重叠铺铜，或适当放宽回流搜索距离",
        )

    overlap_pts = [tuple(pts[idx].tolist()) for idx in np.flatnonzero(overlap)[:12]]
    best_conflict = None
    for cand_xy in overlap_pts:
        min_center_dist = v.pad_mm / 2 + place.via_keepout_radius(min_size)
        if math.dist((v.x_mm, v.y_mm), cand_xy) < min_center_dist:
            continue
        c = _diagnose_site_conflict(place, gnd_net, cand_xy, min_size)
        if c is not None and (
            best_conflict is None
            or (c[2] is not None and (best_conflict[2] is None or c[2] < best_conflict[2]))
        ):
            best_conflict = c

    if best_conflict is not None:
        sub_reason, detail, deficit, reason_zh, remedy_zh = best_conflict
        return dict(
            sub_reason=sub_reason,
            conflict_detail=f"信号孔 {v.net} 回流补孔受阻：{detail}",
            spacing_deficit_mm=deficit,
            reason_zh=f"信号孔 {v.net} 周边回流孔位受阻（{reason_zh}）",
            remedy_zh=remedy_zh,
        )

    return dict(
        sub_reason="return_geodesic_distance_exceeded",
        conflict_detail=(
            f"信号孔 {v.net} 周边虽有 {gnd_net} 铜皮，但受反焊盘槽隙绕行影响，"
            f"实际回流测地距离超出上限 {target_distance_mm:.2f} mm"
        ),
        spacing_deficit_mm=None,
        reason_zh=(
            f"信号孔 {v.net} 周边地铜被槽隙/反焊盘隔开，"
            f"回流绕行距离超过 {target_distance_mm:.2f} mm"
        ),
        remedy_zh=(
            f"建议将回流距离上限适当调大（当前 {target_distance_mm:.2f} mm），"
            "或修补信号孔旁被割裂的地铜"
        ),
    )


def _doglegs(a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = min(abs(dx), abs(dy))
    if min(length, abs(abs(dx) - abs(dy))) < 1e-7:
        yield [a, b]
        return
    sx, sy = math.copysign(length, dx), math.copysign(length, dy)
    yield [a, (a[0] + sx, a[1] + sy), b]
    yield [a, (b[0] - sx, b[1] - sy), b]


_DIRECTIONS = [(math.cos(math.tau * i / 48), math.sin(math.tau * i / 48)) for i in range(48)]
_FANOUT_OFFSETS = np.array(
    [(step * 0.05 * u, step * 0.05 * v) for u, v in _DIRECTIONS for step in range(1, 25)]
)


def _fanout(p, comp, place, landing, size, width):
    outward = (p.x_mm - comp.x_mm, p.y_mm - comp.y_mm) if comp else (0.0, 0.0)
    norm = math.hypot(*outward)
    shape = pad_shape(p)
    # Use one mil grid at both ends. An off-grid pad centre otherwise creates
    # a spurious micrometre-long dogleg inside the pad on nearly axial fanouts.
    center = _snap(p.x_mm, p.y_mm)
    if not shape.covers(Point(center)):
        center = (p.x_mm, p.y_mm)
    candidates = []
    # Positions are whole mils (exact multiples of 254 ten-thousandths of a mm).
    # Using the integer numerator avoids double rounding decimal half cases.
    coords = np.rint((_FANOUT_OFFSETS + (p.x_mm, p.y_mm)) / MIL_TO_MM) * 254 / 10000
    valid = np.zeros(len(coords), dtype=bool)
    for plane in landing:
        valid |= shp.intersects_xy(plane, *coords.T)
    if not valid.any():
        return False
    ids = np.flatnonzero(valid)
    pts = shp.points(coords[ids])
    radius = place.via_keepout_radius(size)
    feasible = shp.distance(shape, pts) >= radius
    # Inscribed circle is only a rejection filter. Exact disc + stubs follow.
    possible = np.flatnonzero(feasible)
    hits, obstacles = place.tree.query(pts[possible], predicate="dwithin", distance=radius * 0.998)
    feasible[possible[hits[place.blocking(obstacles, p.net)]]] = False
    for idx in ids[feasible]:
        xy = tuple(coords[idx].tolist())
        u, v = _DIRECTIONS[idx // 24]
        align = (outward[0] * u + outward[1] * v) / norm if norm else 1.0
        for points in _doglegs(center, xy):
            if any(
                math.dist(a, b) < MIL_TO_MM - 1e-7
                for a, b in zip(points[:-1], points[1:], strict=True)
            ):
                continue
            length = LineString(points).length
            if length <= 1.2:
                score = 2 * length - math.dist(center, xy) + 0.4 * (1 - align)
                candidates.append((score, xy, points))
    for _, xy, points in sorted(candidates, key=lambda c: c[0]):
        if place.clear(p.net, xy, size, (points, p.layer, width)):
            place.add(
                p.net,
                xy,
                size,
                stub_layer=p.layer,
                stub_width_mm=width,
                stub_points_mm=points,
                refdes=p.refdes,
                pin=p.pin,
            )
            return True
    return False


def _pad_connected(traces, tree, center, nearby):
    parts = shp.get_parts(shp.union_all(traces))
    targets = [Point(v.x_mm, v.y_mm) for v in nearby]
    reached = set(np.flatnonzero(shp.covers(parts, center)))
    if tree is None:
        return any(
            parts[i].distance(point) <= v.pad_mm / 2
            for i in reached
            for point, v in zip(targets, nearby, strict=True)
        )
    hits = set(tree.query(center, predicate="covered_by"))
    through = set()
    for point, v in zip(targets, nearby, strict=True):
        through.update(tree.query(point, predicate="dwithin", distance=v.pad_mm / 2))
    if hits & through:
        return True
    links = defaultdict(set)
    for i, j in tree.query(parts, predicate="intersects").T:
        area = tree.geometries[j]
        if area.touches(parts[i]) and not area.relate_pattern(parts[i], "****1****"):
            continue
        links[i].add(j)
    seen = set()
    while True:
        seen.update(reached)
        for i in reached:
            hits.update(links[i])
            if hits & through or any(
                parts[i].distance(point) <= v.pad_mm / 2
                for point, v in zip(targets, nearby, strict=True)
            ):
                return True
        extra = {i for i, ids in links.items() if ids & hits} - seen
        if not extra:
            return False
        reached = extra


def plan_pad_vias(
    board,
    *,
    nets=None,
    scene=None,
    min_via_drill_mm=None,
    min_via_pad_mm=None,
    clearance_mm=None,
    hole_clearance_mm=None,
    default_via_drill_mm=None,
    default_via_pad_mm=None,
    default_trace_width_mm=None,
    min_trace_width_mm=None,
    max_trace_width_mm=None,
    max_patches_per_kind=None,
):
    scene = scene or CopperScene(board)
    place = _Placement(
        scene,
        "pad",
        min_via_drill_mm=min_via_drill_mm,
        min_via_pad_mm=min_via_pad_mm,
        clearance_mm=clearance_mm,
        hole_clearance_mm=hole_clearance_mm,
        default_via_drill_mm=default_via_drill_mm,
        default_via_pad_mm=default_via_pad_mm,
        default_trace_width_mm=default_trace_width_mm,
        min_trace_width_mm=min_trace_width_mm,
        max_trace_width_mm=max_trace_width_mm,
    )
    comps = {c.refdes: c for c in board.components}
    domains = {}
    inset = {}
    plane_trees = {}

    def order(p):
        return (not p.refdes.upper().startswith("C"), p.refdes, p.pin, p.x_mm, p.y_mm)

    holes = defaultdict(list)
    for v, ends in scene.connected.items():
        if len(ends) >= 2:
            holes[v.net, place._bucket((v.x_mm, v.y_mm))].append((v, ends))
    for index, p in enumerate(sorted(board.pads, key=order)):
        if index % 16 == 0:
            advance(
                "pad", f"{p.refdes} · 焊盘 {index + 1}/{len(board.pads)}", index, len(board.pads)
            )
        if (
            p.drill_mm > 0
            or len(scene.layers) < 2
            or p.layer not in (scene.layers[0], scene.layers[-1])
            or p.net not in (scene.multilayer if nets is None else nets)
        ):
            continue
        comp = comps.get(p.refdes)
        if comp and comp.dnp:
            continue
        center = p.x_mm, p.y_mm
        row, col = place._bucket(center)
        nearby = [
            v
            for i in range(row - 1, row + 2)
            for j in range(col - 1, col + 2)
            for v, ends in holes.get((p.net, (i, j)), ())
            if p.layer in ends and math.dist(center, (v.x_mm, v.y_mm)) <= 1.0
        ]
        if nearby:
            tree = scene.contacts[p.net, p.layer]
            pt = Point(center)
            pieces = tree.geometries[tree.query(pt.buffer(1.5))]
            plane = scene.fill.get((p.net, p.layer))
            traces = [g for g in pieces if g is not plane]
            # Polygons merge through a shared edge or overlapping interiors,
            # never a lone point. Walk just those components, avoiding a new
            # full-plane union for every pad on the same net.
            key = (p.net, p.layer)
            if len(traces) < len(pieces) and key not in plane_trees:
                parts = shp.get_parts(plane)
                shp.prepare(parts)
                plane_trees[key] = shp.STRtree(parts)
            if _pad_connected(traces, plane_trees.get(key), pt, nearby):
                continue
        if max_patches_per_kind is not None and len(place.plan.patches) >= int(
            max_patches_per_kind
        ):
            break
        width = round(
            min(15, max(8, round(min(p.width_mm, p.height_mm) / MIL_TO_MM))) * MIL_TO_MM, 5
        )
        if default_trace_width_mm is not None:
            width = max(width, float(default_trace_width_mm))
        if min_trace_width_mm is not None:
            width = max(width, float(min_trace_width_mm))
        if max_trace_width_mm is not None:
            width = min(width, float(max_trace_width_mm))
        width = round(width, 5)
        for size in place.sizes:
            key = p.net, p.layer, size
            if key not in domains:
                domains[key] = []
                for (n, layer_name), g in scene.fill.items():
                    if n != p.net or layer_name == p.layer:
                        continue
                    check_solver_cancelled()
                    tag = (n, layer_name, size[0])
                    if tag not in inset:
                        inset[tag] = g.buffer(-size[0] / 2)
                        shp.prepare(inset[tag])
                    if not inset[tag].is_empty:
                        domains[key].append(inset[tag])
            landing = domains[key]
            if landing and _fanout(p, comp, place, landing, size, width):
                break
        else:
            place.block(
                p.net,
                center,
                "no_clear_fanout_or_solid_landing",
                p.layer,
                **_diagnose_pad_fanout_block(place, p, domains, width),
            )
    return place.plan


def _hotspots(net, dc, report, threshold, via_warn_utilization=0.8):
    if isinstance(dc, dict):
        dc = dc.get(net)
    if isinstance(report, dict):
        report = report.get(net)
    return [
        (h.x_mm, h.y_mm)
        for h in getattr(dc, "hotspots", ())
        if h.current_density_a_per_mm2 > threshold
    ] + [
        (v.x_mm, v.y_mm)
        for v in getattr(report, "assessments", ())
        if v.net == net and v.utilization > via_warn_utilization
    ]


def _update(field, grid, via):
    radius = field.target_mm
    sl = grid.window(via.x_mm, via.y_mm, 1.5 * radius + via.pad_mm)
    dist = grid.offsets(via.x_mm, via.y_mm, sl)
    mask = field.fill_mask[sl]
    seeds = mask & (dist <= via.pad_mm / 2 + grid.pixel_mm)
    if not seeds.any():
        return
    local = geodesic_distance_mm(
        mask,
        seeds,
        grid.pixel_mm,
        initial_offsets=np.maximum(0, dist[seeds] - via.drill_mm / 2),
        limit_mm=1.5 * radius,
    )
    np.minimum(field.dist_map_mm[sl], local, out=field.dist_map_mm[sl])


def _stitch_net(place, fields, index, hot, total=1):
    scene = place.scene
    grid = scene.grid
    net, radius = fields[0].net, fields[0].target_mm
    px = grid.pixel_mm
    shared = np.logical_or.reduce([f.eligible for f in fields])
    goals = np.full(grid.shape, radius)
    for x, y in hot:
        sl = grid.window(x, y, 5.0)
        goals[sl][grid.offsets(x, y, sl) <= 5] = min(radius, 3.0)
    if not shared.any():
        return
    usable = shared & place.clearance_mask(net)

    def attempt(rc):
        if not usable[rc]:
            return False
        xy = _snap(*grid.xy(*rc))
        point = Point(xy)
        touched = [f for f in fields if f.eligible[rc] and scene.fill[net, f.layer].covers(point)]
        if len(touched) >= 2:
            for size in place.sizes:
                if place.clear(net, xy, size):
                    via = place.add(net, xy, size, stitch_role=place.step + "_pour")
                    for f in touched:
                        _update(f, grid, via)
                    sl = grid.window(*xy, 0.58)
                    usable[sl][grid.offsets(*xy, sl) < 0.58] = False
                    return True
        usable[rc] = False
        return False

    pitch = max(1, int(round(math.sqrt(2) * radius / px)))
    start = (pitch // 2 + index * (pitch // 2)) % pitch
    for r in range(start, grid.shape[0], pitch):
        advance(
            place.step,
            f"{net} · 搜索孔位 · 已规划 {len(place.plan.patches)} 孔",
            fraction=(index + 0.25 + 0.25 * r / grid.shape[0]) / total,
        )
        for c in range(start, grid.shape[1], pitch):
            if any(f.eligible[r, c] and f.dist_map_mm[r, c] > goals[r, c] + 1e-10 for f in fields):
                attempt((r, c))

    # An unreachable finger may need a via at its root. Search backwards on the
    # same copper, never across a slot, and suppress only provably blocked regions.
    pending = [f.fill_mask & ~f.unstitchable for f in fields]
    # Distances and pending sets only shrink. Stale row-block maxima are
    # upper bounds. Refresh lazily, preserving field and row-major tie order.
    pending_heap = []
    # A failed placement used to run a full-board multi-source Dijkstra after
    # every rejection. Save that exact seed set instead. When its next maximum
    # comes up, examine only that tile plus a full distance-limit halo.
    last_seeds = {}
    checked_tiles = {}
    halo = math.ceil(radius / px) + 1
    tile = max(32, min(128, 2 * halo))
    probes = 0

    def refresh(i, start):
        rows = slice(start, start + 16)
        d = fields[i].dist_map_mm[rows]
        pending[i][rows] &= d > goals[rows] + 1e-10
        if pending[i][rows].any():
            scores = np.where(pending[i][rows], d, -1.0)
            j = int(scores.argmax())
            heapq.heappush(pending_heap, (-scores.flat[j], i, start, j))

    for i in range(len(fields)):
        for start in range(0, grid.shape[0], 16):
            refresh(i, start)
    initial_blocks = max(len(pending_heap), 1)
    while pending_heap:
        check_solver_cancelled()
        neg, i, start, j = heapq.heappop(pending_heap)
        rc = (start + j // grid.shape[1], j % grid.shape[1])
        if not pending[i][rc] or fields[i].dist_map_mm[rc] != -neg:
            refresh(i, start)
            continue
        probes += 1
        if probes % 32 == 0:
            advance(
                place.step,
                f"{net} · 补查盲区 {probes} 处 · 已规划 {len(place.plan.patches)} 孔",
                fraction=(index + 1 - 0.5 * len(pending_heap) / initial_blocks) / total,
            )
        if i in last_seeds and not last_seeds[i][rc]:
            corner = tuple(n // tile * tile for n in rc)
            if corner not in checked_tiles[i]:
                checked_tiles[i].add(corner)
                window = tuple(slice(max(0, n - halo), n + tile + halo) for n in corner)
                inside = tuple(
                    slice(n - w.start, n - w.start + tile)
                    for n, w in zip(corner, window, strict=True)
                )
                distance = geodesic_distance_mm(
                    fields[i].fill_mask[window], last_seeds[i][window], px, limit_mm=radius
                )
                pending[i][window][inside] &= np.isfinite(distance[inside])
            if not pending[i][rc]:
                refresh(i, start)
                continue
        heapq.heappush(pending_heap, (neg, i, start, j))
        if attempt(rc):
            pending[i][rc] = False
            continue
        f = fields[i]
        xy = grid.xy(*rc)
        limit = goals[rc]
        sl = grid.window(*xy, limit)
        origin = tuple(np.subtract(rc, [s.start for s in sl]))
        reach = geodesic_distance_mm(f.fill_mask[sl], [origin], px, limit_mm=limit)
        options = np.argwhere(usable[sl] & f.eligible[sl] & np.isfinite(reach))
        order = np.argsort(reach[tuple(options.T)], kind="stable")
        for j in order:
            candidate = tuple(options[j] + [s.start for s in sl])
            if attempt(candidate):
                break
        else:
            place.block(
                net,
                xy,
                "no_legal_stitch",
                f.layer,
                **_diagnose_pour_stitch_block(place, fields, i, xy, sl, reach, float(limit)),
            )
            pending[i][rc] = False
            last_seeds[i] = f.eligible & usable
            checked_tiles[i] = set()
            if not last_seeds[i].any():
                pending[i][:] = False


def plan_pour_stitching(
    board,
    *,
    stitch_class="ground",
    nets=None,
    scene=None,
    ground_nets=None,
    dc_ir_result=None,
    via_check_report=None,
    current_limit_a_mm2=50.0,
    j_error_a_mm2=None,
    via_target_temp_rise_c=None,
    via_warn_utilization=None,
    pixel_mm=0.1,
    min_via_drill_mm=None,
    min_via_pad_mm=None,
    clearance_mm=None,
    hole_clearance_mm=None,
    default_via_drill_mm=None,
    default_via_pad_mm=None,
    max_patches_per_kind=None,
    **distances,
):
    if stitch_class not in ("power", "ground"):
        raise ValueError("Unknown stitching class")
    scene = scene or CopperScene(board, pixel_mm, ground_nets)
    place = _Placement(
        scene,
        stitch_class,
        min_via_drill_mm=min_via_drill_mm,
        min_via_pad_mm=min_via_pad_mm,
        clearance_mm=clearance_mm,
        hole_clearance_mm=hole_clearance_mm,
        default_via_drill_mm=default_via_drill_mm,
        default_via_pad_mm=default_via_pad_mm,
    )
    eff_current_limit = (
        float(j_error_a_mm2) if j_error_a_mm2 is not None else float(current_limit_a_mm2)
    )
    eff_via_warn = float(via_warn_utilization) if via_warn_utilization is not None else 0.8
    if j_error_a_mm2 is not None:
        place.plan.effective_rules["j_error_a_mm2"] = round(float(j_error_a_mm2), 4)
    if via_target_temp_rise_c is not None:
        place.plan.effective_rules["via_target_temp_rise_c"] = round(
            float(via_target_temp_rise_c), 4
        )
    selected = [
        n
        for n in scene.multilayer
        if (nets is None or n in nets) and (n in scene.grounds) == (stitch_class == "ground")
    ]
    batches = iter_pour_batches(scene, selected, stage=stitch_class, **distances)
    for index, fields in enumerate(batches):
        net = selected[index]
        hot = _hotspots(net, dc_ir_result, via_check_report, eff_current_limit, eff_via_warn)
        _stitch_net(place, fields, index, hot, len(selected))
    if max_patches_per_kind is not None:
        place.plan.patches = place.plan.patches[: max(0, int(max_patches_per_kind))]
    return place.plan


def iter_joint_stitch_sites(scene: CopperScene, net: str, **rule_kwargs):
    """Use the existing pour-spacing planner only to propose physical sites.

    The caller rechecks and rescores the proposals on the untouched source, not a
    four-step intermediate with speculative fanout stubs and already-inserted holes.
    """
    kind = "ground" if net in scene.grounds else "power"
    plan = plan_pour_stitching(
        scene.board, scene=scene, stitch_class=kind, nets=[net], **rule_kwargs
    )
    for patch in plan.patches:
        yield {
            "net": net,
            **{
                k: patch.params[k]
                for k in ("x_mm", "y_mm", "drill_mm", "pad_mm", "start_layer", "end_layer")
            },
        }


def _return_distance(scene, v, refs, distance):
    """Reciprocity: solve once per missing reference from the signal's void edge."""
    grid = scene.grid
    sl = grid.window(v.x_mm, v.y_mm, distance + v.pad_mm + 1.0)
    origin = [s.start for s in sl]
    fields = []
    for key in refs:
        rc, costs = scene.entries(key, v)
        mask = scene.mask(key)[sl]
        d = geodesic_distance_mm(
            mask,
            rc - origin,
            grid.pixel_mm,
            initial_offsets=costs,
            limit_mm=distance + 0.6 + grid.pixel_mm,
        )
        fields.append(d)

    def worst_path(xy, size):
        # Use the same cell centres, annulus and barrel offsets as CopperScene.entries.
        # Broadcast over a batch of sites, enumerating only each pad's neighbourhood.
        points = np.asarray(xy)
        x, y = np.atleast_2d(points).T
        radius = size[0] / 2 + grid.pixel_mm
        r = math.ceil(radius / grid.pixel_mm)
        height, width = (min(2 * r + 1, s.stop - s.start) for s in sl)
        if height <= 0 or width <= 0:
            return math.inf if points.ndim == 1 else np.full(len(x), np.inf)
        # Bound scratch arrays even for oversized board rules or a fine grid.
        batch = max(1, 1_000_000 // (height * width))
        if len(x) > batch:
            return np.concatenate(
                [worst_path(points[i : i + batch], size) for i in range(0, len(x), batch)]
            )

        def cells(coords, start, window, count):
            first = np.floor((coords - start) / grid.pixel_mm - r)
            first = first.clip(window.start, window.stop - count).astype(int)
            return first[:, None] + np.arange(count)

        rows = cells(y, grid.y_min_mm, sl[0], height)
        cols = cells(x, grid.x_min_mm, sl[1], width)
        xx, yy = grid.xy(rows, cols)
        dist = np.hypot((xx - x[:, None])[:, None, :], (yy - y[:, None])[:, :, None])
        hop = np.where(dist <= radius, np.maximum(0, dist - size[1] / 2), np.inf)
        worst = np.zeros(len(x))
        for d in fields:
            values = d[rows[:, :, None] - origin[0], cols[:, None, :] - origin[1]]
            worst = np.maximum(worst, (values + hop).min(axis=(1, 2)))
        return float(worst[0]) if points.ndim == 1 else worst

    return worst_path


def _return_sites(v, distance, sizes, snap=_snap):
    for step in range(
        max(1, int((v.pad_mm / 2 + 0.35) / 0.05)),
        math.ceil((distance + v.drill_mm / 2 + 0.35) / 0.05) + 1,
    ):
        for size in sizes:
            for i in range(36):
                a = math.tau * i / 36
                yield (
                    snap(
                        v.x_mm + step * 0.05 * math.cos(a),
                        v.y_mm + step * 0.05 * math.sin(a),
                    ),
                    size,
                )


def _valid_return_sites(v, distance, place, refs, path, limit, net):
    # Test in small batches, then visit feasible sites in original radial order.
    sites = _return_sites(v, distance, place.sizes)
    while batch := list(islice(sites, 128)):
        check_solver_cancelled()
        keep = np.zeros(len(batch), dtype=bool)
        for size in place.sizes:
            ids = [
                i
                for i, (xy, sz) in enumerate(batch)
                if sz == size
                and math.dist((v.x_mm, v.y_mm), xy) >= v.pad_mm / 2 + place.via_keepout_radius(size)
            ]
            if not ids:
                continue
            points = np.asarray([batch[i][0] for i in ids])
            valid = np.ones(len(ids), dtype=bool)
            for key in refs:
                valid &= shp.intersects_xy(place.scene.fill[key], *points.T)
            if valid.any():
                # Reject only points strictly inside the inscribed disc. A surviving
                # site still goes through clear(), in exact candidate order.
                idx = np.flatnonzero(valid)
                hits, obs = place.tree.query(
                    shp.points(points[idx]),
                    predicate="dwithin",
                    distance=place.via_keepout_radius(size) * 0.998,
                )
                valid[idx[hits[place.blocking(obs, net)]]] = False
            if valid.any():
                keep[np.array(ids)[valid]] = path(points[valid], size) <= limit
        for i in np.flatnonzero(keep):
            yield batch[i]


def plan_return_vias(
    board,
    *,
    scene=None,
    ground_nets=None,
    pixel_mm=0.1,
    target_distance_mm=1.5,
    scope="all_non_ground",
    nets=None,
    min_via_drill_mm=None,
    min_via_pad_mm=None,
    clearance_mm=None,
    hole_clearance_mm=None,
    default_via_drill_mm=None,
    default_via_pad_mm=None,
    max_patches_per_kind=None,
):
    scene = scene or CopperScene(board, pixel_mm, ground_nets)
    place = _Placement(
        scene,
        "return",
        min_via_drill_mm=min_via_drill_mm,
        min_via_pad_mm=min_via_pad_mm,
        clearance_mm=clearance_mm,
        hole_clearance_mm=hole_clearance_mm,
        default_via_drill_mm=default_via_drill_mm,
        default_via_pad_mm=default_via_pad_mm,
    )
    audit = measure_board_return_vias(
        board, scene=scene, target_distance_mm=target_distance_mm, scope=scope, nets=nets
    )
    placed = defaultdict(list)
    unserved = audit.unserved
    for index, target in enumerate(unserved):
        advance(
            "return",
            f"{target.via.net} · 待补孔 {index + 1}/{len(unserved)}",
            index,
            len(unserved),
            fraction=0.2 + 0.8 * index / len(unserved),
        )
        v = target.via
        center = (v.x_mm, v.y_mm)
        groups = defaultdict(list)
        for end in target.ends:
            if not end.served and end.ground_net:
                groups[end.ground_net].append((end.ground_net, end.ref_layer))
        if any(e.ground_net is None for e in target.ends):
            place.block(
                v.net,
                center,
                "OUTSIDE_GROUND",
                **_diagnose_outside_ground_block(target),
            )
        for net, missing in groups.items():
            refs = list(dict.fromkeys(missing))
            path = _return_distance(scene, v, refs, target_distance_mm)
            limit = target_distance_mm + scene.grid.pixel_mm
            if any(
                path(xy, size) <= limit
                for xy, size in placed[net]
                if math.dist(center, xy) < target_distance_mm + 1
            ):
                continue
            for xy, size in _valid_return_sites(
                v, target_distance_mm, place, refs, path, limit, net
            ):
                if place.clear(net, xy, size):
                    place.add(
                        net,
                        xy,
                        size,
                        stitch_role="return_via",
                        signal_net=v.net,
                        signal_pad_mm=v.pad_mm,
                        signal_xy_mm=center,
                        signal_layers=target.connected_layers,
                        reference_layers=list(
                            dict.fromkeys(e.ref_layer for e in target.ends if e.ground_net == net)
                        ),
                    )
                    placed[net].append((xy, size))
                    break
            else:
                ret_diag = _diagnose_return_via_block(
                    place, target, net, refs, float(target_distance_mm)
                )
                place.block(
                    net,
                    center,
                    "no_common_return_site",
                    refs[0][1],
                    **ret_diag,
                )
    if max_patches_per_kind is not None:
        place.plan.patches = place.plan.patches[: max(0, int(max_patches_per_kind))]
    return place.plan


def append_stitch_batch(board, patches):
    """Only vias and short stubs are appended. Keep input lists untouched."""
    if not patches:
        return board
    updated = replace(board, traces=list(board.traces), vias=list(board.vias))
    for patch in patches:
        check_solver_cancelled()
        if patch.kind not in (PatchKind.ADD_PAD_VIA, PatchKind.ADD_STITCHING_VIA):
            raise ValueError("Expected stitching vias")
        reason = _apply_add_via(updated, patch)
        if reason:
            raise ValueError(f"Invalid virtual batch {patch.patch_id}: {reason}")
    return updated


def plan_four_step_stitch(
    board,
    *,
    steps=STEPS,
    scene=None,
    power_nets=None,
    ground_nets=None,
    nets=None,
    scope="all_non_ground",
    pixel_mm=0.1,
    target_distance_mm=1.5,
    dc_ir_result=None,
    via_check_report=None,
    before_power=None,
    min_via_drill_mm=None,
    min_via_pad_mm=None,
    clearance_mm=None,
    hole_clearance_mm=None,
    default_via_drill_mm=None,
    default_via_pad_mm=None,
    default_trace_width_mm=None,
    min_trace_width_mm=None,
    max_trace_width_mm=None,
    j_error_a_mm2=None,
    via_target_temp_rise_c=None,
    via_warn_utilization=None,
    max_patches_per_kind=None,
    **distances,
):
    if isinstance(steps, str):
        steps = [s.strip() for s in steps.split(",")]
    if not steps or not set(steps) <= set(STEPS):
        raise ValueError("Choose one or more of pad,power,return,ground")
    via_rule_kwargs = dict(
        min_via_drill_mm=min_via_drill_mm,
        min_via_pad_mm=min_via_pad_mm,
        clearance_mm=clearance_mm,
        hole_clearance_mm=hole_clearance_mm,
        default_via_drill_mm=default_via_drill_mm,
        default_via_pad_mm=default_via_pad_mm,
    )
    trace_rule_kwargs = dict(
        default_trace_width_mm=default_trace_width_mm,
        min_trace_width_mm=min_trace_width_mm,
        max_trace_width_mm=max_trace_width_mm,
    )
    _, _, _, effective_rules = resolve_stitch_rules(board, **via_rule_kwargs, **trace_rule_kwargs)
    if j_error_a_mm2 is not None:
        effective_rules["j_error_a_mm2"] = round(float(j_error_a_mm2), 4)
    if via_target_temp_rise_c is not None:
        effective_rules["via_target_temp_rise_c"] = round(float(via_target_temp_rise_c), 4)
    plan = StitchPlan(board=board, effective_rules=effective_rules)
    scene = scene or CopperScene(board, pixel_mm, ground_nets)
    for step in STEPS:
        if step not in steps:
            continue
        if step != "power" or not before_power:
            advance(step, "建立候选位置索引")
        scene = scene.after_stitch(plan.board)
        if step == "pad":
            batch = plan_pad_vias(
                plan.board,
                scene=scene,
                nets=nets,
                max_patches_per_kind=max_patches_per_kind,
                **via_rule_kwargs,
                **trace_rule_kwargs,
            )
        elif step == "return":
            batch = plan_return_vias(
                plan.board,
                scene=scene,
                target_distance_mm=target_distance_mm,
                scope=scope,
                nets=nets,
                max_patches_per_kind=max_patches_per_kind,
                **via_rule_kwargs,
            )
        else:
            if step == "power" and before_power:
                dc_ir_result, via_check_report = before_power(scene)
                advance(step, "建立候选位置索引")
            batch = plan_pour_stitching(
                plan.board,
                scene=scene,
                stitch_class=step,
                nets=power_nets if step == "power" and power_nets is not None else nets,
                dc_ir_result=dc_ir_result if step == "power" else None,
                via_check_report=via_check_report if step == "power" else None,
                j_error_a_mm2=j_error_a_mm2 if step == "power" else None,
                via_target_temp_rise_c=via_target_temp_rise_c if step == "power" else None,
                via_warn_utilization=via_warn_utilization if step == "power" else None,
                max_patches_per_kind=max_patches_per_kind,
                **via_rule_kwargs,
                **distances,
            )
        before = plan.board
        plan.board = append_stitch_batch(before, batch.patches)
        complete(step)
        plan.stages[step] = (before, plan.board, batch.patches)
        plan.patches.extend(batch.patches)
        plan.blocked.extend(batch.blocked)
    return plan
