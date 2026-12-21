"""Geometric high-speed trace reference-plane split & full-board return-path pre-check."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import InitVar, dataclass, field, replace
from enum import StrEnum
from typing import Any, Literal

import numpy as np
import shapely
from shapely import STRtree, make_valid, prepare
from shapely.geometry import LineString, MultiLineString, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from eprjphys.core.ir import BoardGeometry, CopperPolygon, TraceSegment, Via
from eprjphys.core.net_classification import (
    are_same_assigned_net,
    board_high_speed_nets,
    is_ground_like_net,
    is_power_or_supply_net,
    is_unassigned_net_name,
)
from eprjphys.core.net_classification import (
    is_high_speed_net as is_high_speed_net,
)
from eprjphys.core.payload import crossing_sort_key, make_finding_id
from eprjphys.solvers.geodesic_2d import RasterGrid2D, flood_void_boundary, geodesic_distance_mm
from eprjphys.solvers.layout_copper import register_clean_board_polygons
from eprjphys.solvers.raster_ops import LayerSpatialIndex, geometry_map, geometry_stage
from eprjphys.solvers.return_voids import AntipadVia, PlaneSources, screen_reference_gaps
from eprjphys.solvers.stitch_coverage import (
    CopperScene,
    measure_board_return_vias,
    through_holes,
)
from eprjphys.solvers.stitch_coverage import (
    pad_shape as _stitch_pad_shape,
)

Point2D = tuple[float, float]


class ReturnPathIssueKind(StrEnum):
    SPLIT_CROSSING = "split_crossing"
    ANTIPAD_VOID = "antipad_void"
    LAYER_TRANSITION = "layer_transition"


@dataclass(frozen=True, slots=True)
class SplitCrossing:
    start_mm: Point2D
    end_mm: Point2D
    length_mm: float
    suggested_stitching_via_mm: Point2D


@dataclass(slots=True)
class ReturnPathCheckResult:
    net: str
    layer: str
    ref_layer: str
    trace_length_mm: float
    uncovered_length_mm: float
    coverage_ratio: float
    crossings: list[SplitCrossing] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return len(self.crossings) == 0


@dataclass(frozen=True, slots=True)
class BoardReturnPathCrossing:
    """Ranked board-level return-path discontinuity with stitching-via candidate."""

    net: str
    layer: str
    ref_layer: str
    kind: ReturnPathIssueKind
    start_mm: Point2D
    end_mm: Point2D
    length_mm: float
    trace_width_mm: float
    severity_score: float
    suggested_stitching_via_mm: Point2D
    stitching_net: str = "GND"
    reference_layers_checked: tuple[str, ...] = ()
    note: str = ""
    end_ref_layer: str = ""
    field_result: dict = field(default_factory=dict, compare=False, hash=False)
    candidate_drill_mm: float = 0.3
    candidate_pad_mm: float = 0.6
    max_transition_via_dist_mm: float = 2.5
    merged_count: int = 1
    antipad_vias: tuple[AntipadVia, ...] = ()

    @property
    def finding_id(self) -> str:
        x, y = ((a + b) / 2 for a, b in zip(self.start_mm, self.end_mm, strict=True))
        return make_finding_id("return_path", self.net, self.layer, x, y, self.kind.value)


@dataclass
class BoardReturnPathReport:
    """Full-board high-speed return-path scan summary."""

    board_name: str
    scanned_nets: list[str]
    trace_results: list[ReturnPathCheckResult] = field(default_factory=list)
    crossings: list[BoardReturnPathCrossing] = field(default_factory=list)
    layer_transitions: list[BoardReturnPathCrossing] = field(default_factory=list)
    reference_layer_map: dict[str, tuple[str, ...]] = field(default_factory=dict)
    via_audit: InitVar[Any] = None
    screened_via_escapes: int = 0

    def __post_init__(self, via_audit: Any) -> None:
        self.via_audit: Any = via_audit

    @property
    def passed(self) -> bool:
        return len(self.crossings) == 0

    @property
    def evidence(self) -> str:
        count = sum("before" in c.field_result for c in self.crossings)
        if not count:
            return "geometry_only"
        return "local_ac" if count == len(self.crossings) else "geometry_and_local_ac"

    @property
    def total_crossings(self) -> int:
        return len(self.crossings)


def _clean_polygon(
    exterior_mm: Sequence[Point2D],
    holes_mm: Sequence[Sequence[Point2D]] = (),
) -> BaseGeometry | None:
    if len(exterior_mm) < 3:
        return None
    valid_holes = [list(h) for h in holes_mm if len(h) >= 3]
    poly = Polygon(exterior_mm, valid_holes)
    if poly.is_empty:
        return None
    cleaned = poly if poly.is_valid else make_valid(poly)
    return None if cleaned.is_empty else cleaned


def _extract_lines(geom: object) -> list[LineString]:
    if isinstance(geom, LineString):
        return [geom] if geom.length > 1.0e-6 else []
    if isinstance(geom, MultiLineString):
        return [line for line in geom.geoms if line.length > 1.0e-6]
    if hasattr(geom, "geoms"):
        lines: list[LineString] = []
        for sub in geom.geoms:  # type: ignore[attr-defined]
            lines.extend(_extract_lines(sub))
        return lines
    return []


def check_trace_return_path(
    trace_coords_mm: Sequence[Point2D],
    ref_polygons_mm: Sequence[Sequence[Point2D]],
    ref_cutouts_mm: Sequence[Sequence[Point2D]] = (),
    net_name: str = "",
    layer_name: str = "TopLayer",
    ref_layer_name: str = "Inner1_GND",
    min_gap_mm: float = 0.05,
) -> ReturnPathCheckResult:
    """Project a trace onto adjacent reference copper and flag plane-split crossings."""
    if len(trace_coords_mm) < 2:
        raise ValueError("Trace must have at least two coordinate points.")

    trace = LineString(trace_coords_mm)
    total_len = float(trace.length)
    if total_len <= 0.0:
        raise ValueError("Trace length must be positive.")

    ref_polys = [g for pts in ref_polygons_mm if (g := _clean_polygon(pts)) is not None]
    if ref_polys:
        ref_copper = unary_union(ref_polys)
        cutouts = [g for pts in ref_cutouts_mm if (g := _clean_polygon(pts)) is not None]
        if cutouts:
            ref_copper = ref_copper.difference(unary_union(cutouts))
        uncovered = trace.difference(ref_copper)
    else:
        uncovered = trace

    crossings: list[SplitCrossing] = []
    uncovered_len = 0.0
    for seg in _extract_lines(uncovered):
        seg_len = float(seg.length)
        if seg_len < min_gap_mm:
            continue
        uncovered_len += seg_len
        coords = list(seg.coords)
        mid = seg.interpolate(0.5, normalized=True)
        crossings.append(
            SplitCrossing(
                start_mm=(float(coords[0][0]), float(coords[0][1])),
                end_mm=(float(coords[-1][0]), float(coords[-1][1])),
                length_mm=seg_len,
                suggested_stitching_via_mm=(float(mid.x), float(mid.y)),
            )
        )

    coverage = max(0.0, min(1.0, 1.0 - uncovered_len / total_len))
    return ReturnPathCheckResult(
        net=net_name,
        layer=layer_name,
        ref_layer=ref_layer_name,
        trace_length_mm=total_len,
        uncovered_length_mm=uncovered_len,
        coverage_ratio=coverage,
        crossings=crossings,
    )


def _is_reference_net(net_name: str, board: BoardGeometry) -> bool:
    if is_unassigned_net_name(net_name):
        return False
    if net_name in board.nets:
        info = board.nets[net_name]
        if info.is_ground or info.is_power:
            return True
    return bool(is_ground_like_net(net_name) or is_power_or_supply_net(net_name))


def _is_ground_net(net_name: str, board: BoardGeometry) -> bool:
    if is_unassigned_net_name(net_name):
        return False
    if net_name in board.nets and board.nets[net_name].is_ground:
        return True
    return bool(is_ground_like_net(net_name))


def adjacent_copper_layers(board: BoardGeometry) -> dict[str, tuple[str, ...]]:
    """Map each copper layer to its immediately adjacent copper layer(s) by stackup index.

    Outer microstrip layers have 1 adjacent layer; inner stripline layers have 2.
    """
    ordered = board.copper_layers()
    names = [layer.name for layer in ordered]
    mapping: dict[str, tuple[str, ...]] = {}
    for idx, name in enumerate(names):
        neighbors: list[str] = []
        if idx - 1 >= 0:
            neighbors.append(names[idx - 1])
        if idx + 1 < len(names):
            neighbors.append(names[idx + 1])
        mapping[name] = tuple(neighbors)
    return mapping


class _LazyContactTrees(dict):
    """Lazily materialize `CopperScene.contacts[(net, layer)]` STRtrees on demand."""

    def __init__(self, scene: CopperScene, raw_traces: dict, raw_pads: dict) -> None:
        super().__init__()
        self._scene = scene
        self._raw_traces = raw_traces
        self._raw_pads = raw_pads
        self._all_keys = set(scene.fill) | set(raw_traces) | set(raw_pads)

    def _build(self, key: tuple[str, str]) -> STRtree | None:
        if key not in self._all_keys:
            return None
        gs: list[BaseGeometry] = []
        if key in self._scene.fill:
            gs.append(self._scene.fill[key])
        trs = self._raw_traces.get(key)
        if trs:
            lns = shapely.linestrings([(t.start_mm, t.end_mm) for t in trs])
            hws = np.asarray([t.width_mm * 0.5 for t in trs], dtype=float)
            gs.extend(shapely.buffer(lns, hws).tolist())
        pds = self._raw_pads.get(key)
        if pds:
            gs.extend(_stitch_pad_shape(p) for p in pds)
        tree = STRtree(gs)
        super().__setitem__(key, tree)
        return tree

    def __contains__(self, key: object) -> bool:
        return super().__contains__(key) or key in self._all_keys

    def __getitem__(self, key: tuple[str, str]) -> STRtree:
        if super().__contains__(key):
            return super().__getitem__(key)
        tree = self._build(key)
        if tree is None:
            raise KeyError(key)
        return tree

    def get(self, key: tuple[str, str], default: Any = None) -> Any:
        if super().__contains__(key):
            return super().__getitem__(key)
        tree = self._build(key)
        return default if tree is None else tree


class _FastCopperScene(CopperScene):
    """Twin-deduplicated, vectorized `CopperScene` drop-in with lazy contact trees."""

    def __init__(self, board: BoardGeometry, pixel_mm: float = 0.1, ground_nets: Any = None):
        self.board = board
        self.layers = [layer_name.name for layer_name in board.copper_layers()]
        layer_to_idx = {name: i for i, name in enumerate(self.layers)}
        self.holes = through_holes(board, self.layers)

        self._valid_poly_by_id: dict[int, BaseGeometry] = {}
        twin_buckets: dict[tuple, list[tuple[CopperPolygon, int]]] = defaultdict(list)
        unique_polys: list[CopperPolygon] = []
        poly_to_uid: list[tuple[CopperPolygon, int]] = []
        for p in board.polygons:
            if (
                len(p.exterior_mm) >= 3
                and p.layer in layer_to_idx
                and not is_unassigned_net_name(p.net)
            ):
                sig = (
                    len(p.exterior_mm),
                    len(p.holes_mm),
                    p.exterior_mm[0],
                    p.exterior_mm[len(p.exterior_mm) // 2],
                    p.holes_mm[0][0] if p.holes_mm and p.holes_mm[0] else None,
                )
                uid_found = -1
                for prev_p, prev_uid in twin_buckets[sig]:
                    if prev_p.exterior_mm == p.exterior_mm and prev_p.holes_mm == p.holes_mm:
                        uid_found = prev_uid
                        break
                if uid_found < 0:
                    uid_found = len(unique_polys)
                    unique_polys.append(p)
                    twin_buckets[sig].append((p, uid_found))
                poly_to_uid.append((p, uid_found))

        def _build_unique_poly(cp: CopperPolygon) -> tuple[BaseGeometry, bool]:
            raw_g = Polygon(cp.exterior_mm, cp.holes_mm)
            ok_g = bool(raw_g.is_valid)
            return (raw_g if ok_g else raw_g.buffer(0)), ok_g

        if len(unique_polys) >= 3:
            # Sort heaviest-first so multi-thousand-hole reference planes run concurrently.
            order_u = sorted(
                range(len(unique_polys)),
                key=lambda idx_u: -(
                    len(unique_polys[idx_u].exterior_mm)
                    + 8 * len(unique_polys[idx_u].holes_mm)
                ),
            )
            built_ordered = list(
                geometry_map(lambda i_u: (i_u, _build_unique_poly(unique_polys[i_u])), order_u)
            )
            built_u: list[tuple[BaseGeometry, bool]] = [None] * len(unique_polys)  # type: ignore[list-item]
            for i_u, res_u in built_ordered:
                built_u[i_u] = res_u
        else:
            built_u = [_build_unique_poly(cp) for cp in unique_polys]

        groups: dict[tuple[str, str], list[BaseGeometry]] = defaultdict(list)
        all_built_by_id: dict[int, BaseGeometry] = {}
        for p, uid in poly_to_uid:
            reused_g, reused_ok = built_u[uid]
            groups[p.net, p.layer].append(reused_g)
            if not any(len(h) < 3 for h in p.holes_mm):
                all_built_by_id[id(p)] = reused_g
            if reused_ok:
                self._valid_poly_by_id[id(p)] = reused_g
        register_clean_board_polygons(board, all_built_by_id)

        regions: dict[tuple[str, str], list[tuple[int, BaseGeometry]]] = defaultdict(list)
        for p in board.pours:
            if len(p.exterior_mm) >= 3:
                rg = Polygon(p.exterior_mm, getattr(p, "holes_mm", ()))
                regions[p.net, p.layer].append((p.order, rg if rg.is_valid else rg.buffer(0)))

        self.fill = {
            k: (g[0] if len(g) == 1 else shapely.union_all(g)) for k, g in groups.items()
        }
        self.outline = None
        self.warnings = []
        if board.outline:
            self.outline = Polygon(board.outline.exterior_mm, board.outline.cutouts_mm).buffer(0)
            prepare(self.outline)
            if self.fill and not any(self.outline.intersects(g) for g in self.fill.values()):
                self.warnings.append("outline_disjoint_from_copper")
                self.outline = None
        if self.outline is not None:
            clipped_by_id: dict[int, BaseGeometry] = {}
            new_fill: dict[tuple[str, str], BaseGeometry] = {}
            for k, g in self.fill.items():
                gid = id(g)
                cg = clipped_by_id.get(gid)
                if cg is None:
                    if g.geom_type == "Polygon" and self.outline.covers(Polygon(g.exterior)):
                        cg = g
                    else:
                        cg = g.intersection(self.outline)
                    clipped_by_id[gid] = cg
                new_fill[k] = cg
            self.fill = new_fill

        bounds = (
            self.outline.bounds
            if self.outline is not None
            else replace(board, outline=None).bounding_box_mm() or (0, 0, 1, 1)
        )
        self.grid = RasterGrid2D.from_bounds(bounds, pixel_mm)

        zones_by_gid: dict[int, list[tuple[int, BaseGeometry]]] = {}
        self.zones = {}
        for k, items in groups.items():
            if k in regions:
                zlist = regions[k]
                for _, zg in zlist:
                    prepare(zg)
                self.zones[k] = zlist
            elif len(items) == 1 and id(items[0]) in zones_by_gid:
                self.zones[k] = zones_by_gid[id(items[0])]
            else:
                zlist = []
                for g in items:
                    for part in shapely.get_parts(g):
                        if part.geom_type == "Polygon":
                            zp = Polygon(part.exterior)
                            prepare(zp)
                            zlist.append((0, zp))
                if len(items) == 1:
                    zones_by_gid[id(items[0])] = zlist
                self.zones[k] = zlist

        raw_traces: dict[tuple[str, str], list[TraceSegment]] = defaultdict(list)
        for t in board.traces:
            raw_traces[t.net, t.layer].append(t)
        raw_pads: dict[tuple[str, str], list[Any]] = defaultdict(list)
        for p in board.pads:
            if p.drill_mm <= 0:
                raw_pads[p.net, p.layer].append(p)
        self.contacts = _LazyContactTrees(self, raw_traces, raw_pads)

        holes_by_key: dict[tuple[str, str], list[tuple[int, Via]]] = defaultdict(list)
        for idx_h, v in enumerate(self.holes):
            ia = layer_to_idx.get(v.start_layer)
            ib = layer_to_idx.get(v.end_layer)
            if ia is None or ib is None:
                continue
            lo, hi = (ia, ib) if ia <= ib else (ib, ia)
            for lyr in self.layers[lo : hi + 1]:
                holes_by_key[v.net, lyr].append((idx_h, v))

        hit_layers: list[list[str]] = [[] for _ in range(len(self.holes))]
        for k, vh_list in holes_by_key.items():
            fill_g = self.fill.get(k)
            trs = raw_traces.get(k)
            pds = raw_pads.get(k)
            if fill_g is None and not trs and not pds:
                continue
            m_cnt = len(vh_list)
            v_xy = np.asarray([(v.x_mm, v.y_mm) for _, v in vh_list], dtype=float)
            v_r = np.asarray([v.pad_mm * 0.5 for _, v in vh_list], dtype=float)
            hit = np.zeros(m_cnt, dtype=bool)

            if fill_g is not None and not fill_g.is_empty:
                prepare(fill_g)
                in_fill = np.asarray(shapely.covers(fill_g, shapely.points(v_xy)), dtype=bool)
                if in_fill.any():
                    hit[in_fill] = True

            rem = np.flatnonzero(~hit)
            if len(rem) and trs:
                sub_v_xy = v_xy[rem]
                sub_v_r = v_r[rem]
                m_sub = len(rem)
                ends = np.asarray([(t.start_mm, t.end_mm) for t in trs], dtype=float)
                hws = np.asarray([t.width_mm * 0.5 for t in trs], dtype=float)
                tx0, ty0 = ends[:, 0, 0], ends[:, 0, 1]
                tdx = ends[:, 1, 0] - tx0
                tdy = ends[:, 1, 1] - ty0
                tlen2 = tdx * tdx + tdy * tdy
                if m_sub * len(trs) <= 1024:
                    vi_arr = np.repeat(np.arange(m_sub, dtype=np.intp), len(trs))
                    ti_arr = np.tile(np.arange(len(trs), dtype=np.intp), m_sub)
                else:
                    t_boxes = shapely.box(
                        np.minimum(tx0, ends[:, 1, 0]) - hws,
                        np.minimum(ty0, ends[:, 1, 1]) - hws,
                        np.maximum(tx0, ends[:, 1, 0]) + hws,
                        np.maximum(ty0, ends[:, 1, 1]) + hws,
                    )
                    q_boxes = shapely.box(
                        sub_v_xy[:, 0] - sub_v_r - 1e-6,
                        sub_v_xy[:, 1] - sub_v_r - 1e-6,
                        sub_v_xy[:, 0] + sub_v_r + 1e-6,
                        sub_v_xy[:, 1] + sub_v_r + 1e-6,
                    )
                    vi_arr, ti_arr = STRtree(t_boxes).query(q_boxes)
                if len(vi_arr):
                    px_q = sub_v_xy[vi_arr, 0] - tx0[ti_arr]
                    py_q = sub_v_xy[vi_arr, 1] - ty0[ti_arr]
                    l2_q = tlen2[ti_arr]
                    safe_l2 = np.where(l2_q > 0.0, l2_q, 1.0)
                    proj = np.where(
                        l2_q > 0.0,
                        np.clip((px_q * tdx[ti_arr] + py_q * tdy[ti_arr]) / safe_l2, 0.0, 1.0),
                        0.0,
                    )
                    dist_q = np.hypot(px_q - proj * tdx[ti_arr], py_q - proj * tdy[ti_arr])
                    hw_q = hws[ti_arr]
                    rv_q = sub_v_r[vi_arr]
                    sure_t = dist_q <= hw_q * 0.994 + rv_q - 1e-9
                    if sure_t.any():
                        hit[rem[vi_arr[sure_t]]] = True
                    band_t = (~sure_t) & (dist_q <= hw_q + rv_q + 1e-9)
                    if band_t.any():
                        for v_sub, t_sub in zip(
                            vi_arr[band_t].tolist(), ti_arr[band_t].tolist(), strict=True
                        ):
                            real_v = int(rem[v_sub])
                            if hit[real_v]:
                                continue
                            tr_o = trs[t_sub]
                            buf_t = LineString([tr_o.start_mm, tr_o.end_mm]).buffer(
                                tr_o.width_mm * 0.5
                            )
                            if (
                                buf_t.distance(
                                    Point(float(sub_v_xy[v_sub, 0]), float(sub_v_xy[v_sub, 1]))
                                )
                                <= float(sub_v_r[v_sub])
                            ):
                                hit[real_v] = True

            rem = np.flatnonzero(~hit)
            if len(rem) and pds:
                simple_p = [p for p in pds if not p.copper_polygons]
                custom_p = [p for p in pds if p.copper_polygons]
                if simple_p:
                    px_a = np.asarray([p.x_mm for p in simple_p], dtype=float)
                    py_a = np.asarray([p.y_mm for p in simple_p], dtype=float)
                    pw_a = np.asarray([p.width_mm * 0.5 for p in simple_p], dtype=float)
                    ph_a = np.asarray([p.height_mm * 0.5 for p in simple_p], dtype=float)
                    for r_idx in rem.tolist():
                        dx_p = np.maximum(0.0, np.abs(v_xy[r_idx, 0] - px_a) - pw_a)
                        dy_p = np.maximum(0.0, np.abs(v_xy[r_idx, 1] - py_a) - ph_a)
                        if float(np.min(np.hypot(dx_p, dy_p))) <= float(v_r[r_idx]) + 1e-12:
                            hit[r_idx] = True
                rem = np.flatnonzero(~hit)
                if len(rem) and custom_p:
                    c_geoms = [_stitch_pad_shape(p) for p in custom_p]
                    for r_idx in rem.tolist():
                        pt_r = Point(float(v_xy[r_idx, 0]), float(v_xy[r_idx, 1]))
                        rad_r = float(v_r[r_idx])
                        if any(cg.distance(pt_r) <= rad_r for cg in c_geoms):
                            hit[r_idx] = True

            rem = np.flatnonzero(~hit)
            if len(rem) and fill_g is not None and not fill_g.is_empty:
                rem_circles = shapely.buffer(
                    shapely.points(v_xy[rem]), v_r[rem], quad_segs=16
                )
                graze_f = np.asarray(shapely.intersects(fill_g, rem_circles), dtype=bool)
                if graze_f.any():
                    hit[rem[graze_f]] = True

            lyr_name = k[1]
            for pos_h in np.flatnonzero(hit).tolist():
                hit_layers[vh_list[pos_h][0]].append(lyr_name)

        for h_lyrs in hit_layers:
            if len(h_lyrs) > 1:
                h_lyrs.sort(key=layer_to_idx.__getitem__)
        self.connected = {
            v: tuple(hit_layers[idx_h]) for idx_h, v in enumerate(self.holes)
        }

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
        self._mask_by_gid: dict[int, np.ndarray] = {}
        self._dist_cache: dict[tuple, np.ndarray] = {}
        self._ordered_ref_zones: dict[
            str, list[tuple[str, str, BaseGeometry, float, float, float, float, bool]]
        ] = {}
        self._ref_memo: dict[tuple[float, float, str], tuple[str | None, str | None]] = {}
        self._refs_memo: dict[tuple[float, float, str], tuple[tuple[str, str], ...]] = {}

    def _ensure_ordered_ref_zones(self, layer: str):
        z_list = self._ordered_ref_zones.get(layer)
        if z_list is None:
            i = self.layers.index(layer)
            raw_opts = []
            for (net, ref), zones in self.zones.items():
                if net not in self.grounds or ref == layer:
                    continue
                j = self.layers.index(ref)
                not_pref = net not in self.preferred
                d_ij = abs(i - j)
                for order, zone in zones:
                    if zone.is_empty:
                        continue
                    raw_opts.append((d_ij, j, order, not_pref, net, ref, zone))
            raw_opts.sort(key=lambda item: item[:6])
            z_list = []
            for d_ij, _j, _ord, _np, net_o, ref_o, zone_g in raw_opts:
                bx0, by0, bx1, by1 = zone_g.bounds
                rect_a = (bx1 - bx0) * (by1 - by0)
                is_rect = rect_a > 0.0 and abs(float(zone_g.area) - rect_a) <= 1e-4 * rect_a
                if not is_rect:
                    prepare(zone_g)
                z_list.append((d_ij, net_o, ref_o, zone_g, bx0, by0, bx1, by1, is_rect))
            self._ordered_ref_zones[layer] = z_list
        return z_list

    def references(self, v: Via, layer: str) -> tuple[tuple[str, str], ...]:
        mkey = (v.x_mm, v.y_mm, layer)
        cached = self._refs_memo.get(mkey)
        if cached is not None:
            return cached
        z_list = self._ensure_ordered_ref_zones(layer)
        vx, vy = v.x_mm, v.y_mm
        pt: Point | None = None
        min_d: int | None = None
        res_list: list[tuple[str, str]] = []
        for d_ij, net_o, ref_o, zone_g, bx0, by0, bx1, by1, is_rect in z_list:
            if min_d is not None and d_ij > min_d:
                break
            if vx < bx0 or vx > bx1 or vy < by0 or vy > by1:
                continue
            hit = is_rect
            if not hit:
                if pt is None:
                    pt = Point(vx, vy)
                hit = zone_g.covers(pt)
            if hit:
                if min_d is None:
                    min_d = d_ij
                pair = (net_o, ref_o)
                if pair not in res_list:
                    res_list.append(pair)
        res = tuple(res_list)
        if len(self._refs_memo) < 65536:
            self._refs_memo[mkey] = res
        return res

    def reference(self, v: Via, layer: str) -> tuple[str | None, str | None]:
        mkey = (v.x_mm, v.y_mm, layer)
        cached = self._ref_memo.get(mkey)
        if cached is not None:
            return cached
        refs = self.references(v, layer)
        res: tuple[str | None, str | None] = refs[0] if refs else (None, None)
        if len(self._ref_memo) < 65536:
            self._ref_memo[mkey] = res
        return res

    def _fast_grid_mask(self, fg: BaseGeometry) -> np.ndarray:
        if fg.is_empty:
            return np.zeros(self.grid.shape, dtype=bool)
        if fg.geom_type not in ("Polygon", "MultiPolygon"):
            return self.grid.mask(fg)
        parts = [p for p in shapely.get_parts(fg) if p.geom_type == "Polygon" and not p.is_empty]
        if not parts:
            return np.zeros(self.grid.shape, dtype=bool)
        if sum(len(p.interiors) for p in parts) < 16:
            return self.grid.mask(fg)
        grid = self.grid
        rows, cols = grid.shape
        px = grid.pixel_mm
        xmin, ymin = grid.x_min_mm, grid.y_min_mm
        xs = xmin + (np.arange(cols, dtype=float) + 0.5) * px
        ys = ymin + (np.arange(rows, dtype=float) + 0.5) * px
        out_m = np.zeros((rows, cols), dtype=bool)
        for p in parts:
            bx0, by0, bx1, by1 = p.bounds
            c0 = max(0, int(math.floor((bx0 - xmin) / px)))
            c1 = min(cols, int(math.ceil((bx1 - xmin) / px)) + 1)
            r0 = max(0, int(math.floor((by0 - ymin) / px)))
            r1 = min(rows, int(math.ceil((by1 - ymin) / px)) + 1)
            if r0 >= r1 or c0 >= c1:
                continue
            ext_p = Polygon(p.exterior)
            prepare(ext_p)
            pm = shapely.contains_xy(ext_p, xs[None, c0:c1], ys[r0:r1, None])
            for hr in p.interiors:
                hx0, hy0, hx1, hy1 = hr.bounds
                hc0 = max(c0, int(math.floor((hx0 - xmin) / px)))
                hc1 = min(c1, int(math.ceil((hx1 - xmin) / px)) + 1)
                hr0 = max(r0, int(math.floor((hy0 - ymin) / px)))
                hr1 = min(r1, int(math.ceil((hy1 - ymin) / px)) + 1)
                if hr0 >= hr1 or hc0 >= hc1:
                    continue
                sub = pm[hr0 - r0 : hr1 - r0, hc0 - c0 : hc1 - c0]
                if not sub.any():
                    continue
                sub[shapely.intersects_xy(Polygon(hr), xs[None, hc0:hc1], ys[hr0:hr1, None])] = (
                    False
                )
            out_m[r0:r1, c0:c1] |= pm
        return out_m

    def mask(self, key: tuple[str, str]) -> np.ndarray:
        if key not in self._masks:
            fg = self.fill[key]
            gid = id(fg)
            arr = self._mask_by_gid.get(gid)
            if arr is None:
                arr = self._fast_grid_mask(fg)
                self._mask_by_gid[gid] = arr
            self._masks[key] = arr
        return self._masks[key]

    def precompute_ground_distances(self, keys: Sequence[tuple[str, str]]) -> None:
        """Rasterize masks and solve geodesic distance fields concurrently across distinct pours."""
        uniq_jobs: dict[tuple, tuple[tuple[str, str], BaseGeometry, list[Via]]] = {}
        key_to_sig: list[tuple[tuple[str, str], BaseGeometry, tuple]] = []
        for key in keys:
            if key not in self.fill:
                continue
            fill_g = self.fill[key]
            if fill_g.is_empty:
                continue
            cands = [
                v
                for v, ends in self.connected.items()
                if v.net == key[0] and key[1] in ends
            ]
            if not cands:
                continue
            prepare(fill_g)
            c_xy = np.asarray([(v.x_mm, v.y_mm) for v in cands], dtype=float)
            c_r = np.asarray([v.pad_mm * 0.5 for v in cands], dtype=float)
            c_pts = shapely.points(c_xy)
            ok = np.asarray(shapely.covers(fill_g, c_pts), dtype=bool)
            rem = np.flatnonzero(~ok)
            if len(rem):
                rem_disks = shapely.buffer(c_pts[rem], c_r[rem] + 0.6, quad_segs=16)
                hit_rem = np.asarray(shapely.intersects(fill_g, rem_disks), dtype=bool)
                if hit_rem.any():
                    ok[rem[hit_rem]] = True
            seed_vias = [cands[k] for k in np.flatnonzero(ok).tolist()]
            if not seed_vias:
                continue
            cache_sig = (
                id(fill_g),
                tuple((v.x_mm, v.y_mm, v.drill_mm, v.pad_mm) for v in seed_vias),
            )
            key_to_sig.append((key, fill_g, cache_sig))
            if (
                cache_sig not in self._dist_cache
                and cache_sig not in uniq_jobs
                and not any(id(fg_prev) == id(fill_g) for _, fg_prev, _ in uniq_jobs.values())
            ):
                uniq_jobs[cache_sig] = (key, fill_g, seed_vias)

        if len(uniq_jobs) < 2:
            return

        grid = self.grid
        px = grid.pixel_mm

        def _solve_dist_job(
            item: tuple[tuple, tuple[tuple[str, str], BaseGeometry, list[Via]]],
        ) -> tuple[tuple, int, np.ndarray, np.ndarray]:
            csig, (_k_ref, fg_j, sv_list) = item
            gid_j = id(fg_j)
            mask_j = self._mask_by_gid.get(gid_j)
            if mask_j is None:
                mask_j = self._fast_grid_mask(fg_j)
            seed_rcs = []
            seed_costs = []
            for v_s in sv_list:
                rad_s = v_s.pad_mm * 0.5 + px
                sl_s = grid.window(v_s.x_mm, v_s.y_mm, rad_s)
                d_s = grid.offsets(v_s.x_mm, v_s.y_mm, sl_s)
                rc_s = np.argwhere(mask_j[sl_s] & (d_s <= rad_s))
                if not rc_s.size:
                    ext_r = v_s.pad_mm * 0.5 + max(0.6, 2.5 * px)
                    sl_s = grid.window(v_s.x_mm, v_s.y_mm, ext_r)
                    d_s = grid.offsets(v_s.x_mm, v_s.y_mm, sl_s)
                    center_s = np.subtract(grid.rc(v_s.x_mm, v_s.y_mm), [s.start for s in sl_s])
                    edge_s = mask_j[sl_s] & (d_s >= v_s.drill_mm * 0.5)
                    rc_s = flood_void_boundary(edge_s, d_s <= ext_r, tuple(center_s))
                if not rc_s.size:
                    continue
                cost_s = np.maximum(0.0, d_s[tuple(rc_s.T)] - v_s.drill_mm * 0.5)
                seed_rcs.append(rc_s + [s.start for s in sl_s])
                seed_costs.append(cost_s)
            if not seed_rcs:
                return csig, gid_j, mask_j, np.full(grid.shape, np.inf)
            dist_j = geodesic_distance_mm(
                mask_j,
                np.vstack(seed_rcs),
                px,
                initial_offsets=np.concatenate(seed_costs),
            )
            return csig, gid_j, mask_j, dist_j

        for csig_o, gid_o, mask_o, dist_o in geometry_map(
            _solve_dist_job, list(uniq_jobs.items())
        ):
            self._mask_by_gid[gid_o] = mask_o
            self._dist_cache[csig_o] = dist_o
        for k_item, fg_item, _ in key_to_sig:
            if id(fg_item) in self._mask_by_gid:
                self._masks[k_item] = self._mask_by_gid[id(fg_item)]

    def distances(self, key: tuple[str, str], *, multi: bool = False) -> np.ndarray:
        fill_g = self.fill[key]
        if fill_g.is_empty:
            return np.full(self.grid.shape, np.inf)
        cands = [
            v
            for v, ends in self.connected.items()
            if v.net == key[0] and key[1] in ends and (not multi or len(ends) >= 2)
        ]
        if not cands:
            return np.full(self.grid.shape, np.inf)
        prepare(fill_g)
        c_xy = np.asarray([(v.x_mm, v.y_mm) for v in cands], dtype=float)
        c_r = np.asarray([v.pad_mm * 0.5 for v in cands], dtype=float)
        c_pts = shapely.points(c_xy)
        ok = np.asarray(shapely.covers(fill_g, c_pts), dtype=bool)
        rem = np.flatnonzero(~ok)
        if len(rem):
            rem_disks = shapely.buffer(c_pts[rem], c_r[rem], quad_segs=16)
            hit_rem = np.asarray(shapely.intersects(fill_g, rem_disks), dtype=bool)
            if hit_rem.any():
                ok[rem[hit_rem]] = True
        seed_vias = [cands[k] for k in np.flatnonzero(ok).tolist()]
        if not seed_vias:
            return np.full(self.grid.shape, np.inf)
        cache_sig = (
            id(fill_g),
            tuple((v.x_mm, v.y_mm, v.drill_mm, v.pad_mm) for v in seed_vias),
        )
        cached = self._dist_cache.get(cache_sig)
        if cached is not None:
            return cached
        seeds = [self.entries(key, v, source=True) for v in seed_vias]
        seeds = [(rc_i, c_i) for rc_i, c_i in seeds if rc_i.size]
        if not seeds:
            return np.full(self.grid.shape, np.inf)
        rc, cost = zip(*seeds, strict=True)
        res = geodesic_distance_mm(
            self.mask(key), np.vstack(rc), self.grid.pixel_mm, initial_offsets=np.concatenate(cost)
        )
        self._dist_cache[cache_sig] = res
        return res


def _collect_layer_reference_geoms(
    board: BoardGeometry,
    layer: str,
    poly_cache: dict[int, BaseGeometry] | None = None,
) -> tuple[list[BaseGeometry], list[tuple[str, BaseGeometry]], str]:
    """Keep each opening tied to its original reference net before combining planes."""
    polys: list[CopperPolygon] = [
        p for p in board.polygons_on_layer(layer) if not is_unassigned_net_name(p.net)
    ]
    if not polys:
        return [], [], "GND"

    ref_candidates = [p for p in polys if _is_reference_net(p.net, board)]
    if not ref_candidates:
        ref_candidates = polys

    area_by_net: dict[str, float] = {}
    geoms: list[BaseGeometry] = []
    sources: list[tuple[str, BaseGeometry]] = []

    for poly in ref_candidates:
        cleaned = poly_cache.get(id(poly)) if poly_cache is not None else None
        if cleaned is None:
            cleaned = _clean_polygon(poly.exterior_mm, poly.holes_mm)
        if cleaned is not None and not cleaned.is_empty:
            geoms.append(cleaned)
            area_by_net[poly.net] = area_by_net.get(poly.net, 0.0) + float(cleaned.area)
            sources.append((poly.net, cleaned))

    if not geoms:
        return [], [], "GND"

    gnd_nets = [(net, area) for net, area in area_by_net.items() if _is_ground_net(net, board)]
    if gnd_nets:
        dominant_net = max(gnd_nets, key=lambda item: item[1])[0]
    else:
        dominant_net = max(area_by_net.items(), key=lambda item: item[1])[0]

    return geoms, sources, dominant_net


class _TraceClearance:
    """Index conservative envelopes and only buffer traces near a suggestion."""

    def __init__(self, traces: Sequence[TraceSegment], clearance: float):
        self._traces = traces
        self._radius = np.asarray([t.width_mm for t in traces], dtype=float) * 0.5 + clearance
        ends = np.asarray([(t.start_mm, t.end_mm) for t in traces], dtype=float)
        self._x0 = ends[:, 0, 0]
        self._y0 = ends[:, 0, 1]
        self._dx = ends[:, 1, 0] - self._x0
        self._dy = ends[:, 1, 1] - self._y0
        self._len2 = self._dx * self._dx + self._dy * self._dy
        self._r2 = self._radius * self._radius
        lo = np.minimum(ends[:, 0], ends[:, 1]) - self._radius[:, None]
        hi = np.maximum(ends[:, 0], ends[:, 1]) + self._radius[:, None]
        self._index = LayerSpatialIndex(shapely.box(*lo.T, *hi.T))

    def blocks_point(self, pt: Point, allowed_net: str) -> bool:
        px, py = pt.x, pt.y
        for idx in self._index.query(pt):
            trace = self._traces[idx]
            if are_same_assigned_net(trace.net, allowed_net):
                continue
            l2 = float(self._len2[idx])
            if l2 <= 1.0e-18:
                continue
            x0 = float(self._x0[idx])
            y0 = float(self._y0[idx])
            dx = float(self._dx[idx])
            dy = float(self._dy[idx])
            t_proj = ((px - x0) * dx + (py - y0) * dy) / l2
            if t_proj < 0.0:
                t_proj = 0.0
            elif t_proj > 1.0:
                t_proj = 1.0
            qx = px - (x0 + t_proj * dx)
            qy = py - (y0 + t_proj * dy)
            if qx * qx + qy * qy <= float(self._r2[idx]):
                return True
        return False

    def blocked_mask(self, pts: np.ndarray, coords_xy: np.ndarray, allowed_net: str) -> np.ndarray:
        n = len(pts)
        blocked = np.zeros(n, dtype=bool)
        p_idx, t_idx = self._index._tree.query(pts)
        if len(p_idx) == 0:
            return blocked
        for pi_v, ti_v in zip(p_idx.tolist(), t_idx.tolist(), strict=True):
            if blocked[pi_v]:
                continue
            trace = self._traces[ti_v]
            if are_same_assigned_net(trace.net, allowed_net):
                continue
            l2 = float(self._len2[ti_v])
            if l2 <= 1.0e-18:
                continue
            px = float(coords_xy[pi_v, 0])
            py = float(coords_xy[pi_v, 1])
            x0 = float(self._x0[ti_v])
            y0 = float(self._y0[ti_v])
            dx = float(self._dx[ti_v])
            dy = float(self._dy[ti_v])
            t_proj = ((px - x0) * dx + (py - y0) * dy) / l2
            if t_proj < 0.0:
                t_proj = 0.0
            elif t_proj > 1.0:
                t_proj = 1.0
            qx = px - (x0 + t_proj * dx)
            qy = py - (y0 + t_proj * dy)
            if qx * qx + qy * qy <= float(self._r2[ti_v]):
                blocked[pi_v] = True
        return blocked


_OBSTACLE_INDEX_CACHE: list[
    tuple[tuple[Any, ...], BoardGeometry, _ForeignObstacleIndex]
] = []


_RECENT_VIA_AUDITS: list[tuple[tuple[Any, ...], BoardGeometry, Any]] = []


def _via_audit_board_sig(board: BoardGeometry) -> tuple[Any, ...]:
    return (
        id(board),
        len(board.traces),
        id(board.traces[-1]) if board.traces else 0,
        len(board.pads),
        id(board.pads[-1]) if board.pads else 0,
        len(board.vias),
        id(board.vias[-1]) if board.vias else 0,
        len(board.polygons),
        id(board.polygons[-1]) if board.polygons else 0,
    )


def get_cached_return_via_audit(board: BoardGeometry) -> Any:
    """Return the most recent `measure_board_return_vias` audit for an unchanged `board`."""
    sig = _via_audit_board_sig(board)
    for c_sig, c_board, c_audit in reversed(_RECENT_VIA_AUDITS):
        if c_sig == sig and c_board is board:
            return c_audit
    return None


def alias_foreign_obstacle_index(src_board: BoardGeometry, alias_board: BoardGeometry) -> None:
    """Share `_ForeignObstacleIndex(src_board)` with a polygon-trimmed `alias_board`."""
    if len(alias_board.traces) + len(alias_board.pads) + len(alias_board.vias) < 512:
        return
    src_idx = _ForeignObstacleIndex(src_board)
    sig = (
        id(alias_board),
        len(alias_board.traces),
        id(alias_board.traces[-1]) if alias_board.traces else 0,
        len(alias_board.pads),
        id(alias_board.pads[-1]) if alias_board.pads else 0,
        len(alias_board.vias),
        id(alias_board.vias[-1]) if alias_board.vias else 0,
        len(alias_board.keepouts),
        round(0.25, 6),
    )
    if len(_OBSTACLE_INDEX_CACHE) >= 4:
        _OBSTACLE_INDEX_CACHE.pop(0)
    _OBSTACLE_INDEX_CACHE.append((sig, alias_board, src_idx))


class _ForeignObstacleIndex:
    """Lazy per-layer STRtree index for fast stitching-via clearance checks."""

    def __new__(cls, board: BoardGeometry, clearance_mm: float = 0.25) -> _ForeignObstacleIndex:
        if len(board.traces) + len(board.pads) + len(board.vias) < 512:
            inst = super().__new__(cls)
            inst._initialized = False  # type: ignore[attr-defined]
            return inst
        sig = (
            id(board),
            len(board.traces),
            id(board.traces[-1]) if board.traces else 0,
            len(board.pads),
            id(board.pads[-1]) if board.pads else 0,
            len(board.vias),
            id(board.vias[-1]) if board.vias else 0,
            len(board.keepouts),
            round(float(clearance_mm), 6),
        )
        for c_sig, c_board, c_inst in _OBSTACLE_INDEX_CACHE:
            if c_sig == sig and c_board is board:
                return c_inst
        inst = super().__new__(cls)
        inst._initialized = False  # type: ignore[attr-defined]
        if len(_OBSTACLE_INDEX_CACHE) >= 3:
            _OBSTACLE_INDEX_CACHE.pop(0)
        _OBSTACLE_INDEX_CACHE.append((sig, board, inst))
        return inst

    def __init__(self, board: BoardGeometry, clearance_mm: float = 0.25) -> None:
        if getattr(self, "_initialized", False):
            return
        self._initialized = True
        self._board = board
        self._clearance_mm = clearance_mm
        self._global_geoms: list[tuple[BaseGeometry, str | None]] | None = None
        self._global_tree: STRtree | None = None
        self._global_via_start: int = 0
        self._global_via_xy: np.ndarray | None = None
        self._global_via_radii: np.ndarray | None = None
        self._global_via_disks: dict[int, BaseGeometry] = {}
        self._layer_entries: dict[str, list[tuple[BaseGeometry, str | None]]] = {}
        self._layer_trees: dict[str, STRtree | None] = {}
        self._traces: dict[str, list[TraceSegment]] | None = None
        self._pads_by_layer: dict[str, list] | None = None
        self._keepouts_by_layer: dict[str, list] | None = None
        self._track_clearances: dict[str, _TraceClearance] = {}

    def _ensure_grouped(self) -> None:
        if self._pads_by_layer is None:
            pads_map: dict[str, list] = {}
            for pad in self._board.pads:
                key = "multilayer" if pad.layer.lower() == "multilayer" else pad.layer
                pads_map.setdefault(key, []).append(pad)
            self._pads_by_layer = pads_map
        if self._keepouts_by_layer is None:
            ko_map: dict[str, list] = {}
            for ko in self._board.keepouts:
                key = "all" if ko.layer.lower() in {"all", "*", "multilayer"} else ko.layer
                ko_map.setdefault(key, []).append(ko)
            self._keepouts_by_layer = ko_map

    def _ensure_global(self) -> tuple[list[tuple[BaseGeometry, str | None]], STRtree | None]:
        if self._global_geoms is not None:
            return self._global_geoms, self._global_tree
        self._ensure_grouped()
        assert self._pads_by_layer is not None and self._keepouts_by_layer is not None
        entries: list[tuple[BaseGeometry, str | None]] = []
        clr = self._clearance_mm
        for ko in self._keepouts_by_layer.get("all", ()):
            cleaned = _clean_polygon(ko.exterior_mm)
            if cleaned is not None:
                entries.append((cleaned.buffer(clr), None))
        for pad in self._pads_by_layer.get("multilayer", ()):
            hx = pad.width_mm / 2.0 + clr
            hy = pad.height_mm / 2.0 + clr
            entries.append(
                (
                    Polygon(
                        [
                            (pad.x_mm - hx, pad.y_mm - hy),
                            (pad.x_mm + hx, pad.y_mm - hy),
                            (pad.x_mm + hx, pad.y_mm + hy),
                            (pad.x_mm - hx, pad.y_mm + hy),
                        ]
                    ),
                    pad.net,
                )
            )
        self._global_via_start = len(entries)
        vias = self._board.vias
        if vias:
            vxy = np.asarray([(v.x_mm, v.y_mm) for v in vias], dtype=float)
            radii = np.asarray([v.pad_mm for v in vias], dtype=float) * 0.5 + clr
            vboxes = shapely.box(
                vxy[:, 0] - radii,
                vxy[:, 1] - radii,
                vxy[:, 0] + radii,
                vxy[:, 1] + radii,
            )
            self._global_via_xy = vxy
            self._global_via_radii = radii
            entries.extend(zip(vboxes.tolist(), (v.net for v in vias), strict=True))
        self._global_geoms = entries
        self._global_tree = STRtree([g for g, _ in entries]) if entries else None
        return entries, self._global_tree

    def _ensure_layer(
        self, layer: str
    ) -> tuple[list[tuple[BaseGeometry, str | None]], STRtree | None]:
        if layer in self._layer_entries:
            return self._layer_entries[layer], self._layer_trees[layer]
        self._ensure_grouped()
        assert self._pads_by_layer is not None and self._keepouts_by_layer is not None
        entries: list[tuple[BaseGeometry, str | None]] = []
        clr = self._clearance_mm
        for ko in self._keepouts_by_layer.get(layer, ()):
            cleaned = _clean_polygon(ko.exterior_mm)
            if cleaned is not None:
                entries.append((cleaned.buffer(clr), None))
        if self._traces is None:
            self._traces = {}
            for trace in self._board.traces:
                self._traces.setdefault(trace.layer, []).append(trace)
        tracks = self._traces.get(layer, ())
        if tracks:
            self._track_clearances[layer] = _TraceClearance(tracks, clr)
        for pad in self._pads_by_layer.get(layer, ()):
            hx = pad.width_mm / 2.0 + clr
            hy = pad.height_mm / 2.0 + clr
            entries.append(
                (
                    Polygon(
                        [
                            (pad.x_mm - hx, pad.y_mm - hy),
                            (pad.x_mm + hx, pad.y_mm - hy),
                            (pad.x_mm + hx, pad.y_mm + hy),
                            (pad.x_mm - hx, pad.y_mm + hy),
                        ]
                    ),
                    pad.net,
                )
            )
        self._layer_entries[layer] = entries
        self._layer_trees[layer] = STRtree([g for g, _ in entries]) if entries else None
        return entries, self._layer_trees[layer]

    def blocks_point(self, pt: Point, allowed_net: str, layers: Sequence[str]) -> bool:
        g_entries, g_tree = self._ensure_global()
        px, py = pt.x, pt.y
        if g_tree is not None:
            v_start = self._global_via_start
            v_xy = self._global_via_xy
            v_rad = self._global_via_radii
            for idx in g_tree.query(pt):
                i_int = int(idx)
                geom_g, net = g_entries[i_int]
                if are_same_assigned_net(net, allowed_net):
                    continue
                if i_int >= v_start and v_xy is not None and v_rad is not None:
                    vi = i_int - v_start
                    dx = px - float(v_xy[vi, 0])
                    dy = py - float(v_xy[vi, 1])
                    d2 = dx * dx + dy * dy
                    rv = float(v_rad[vi])
                    if d2 > rv * rv:
                        continue
                    if d2 <= (rv * 0.995) ** 2:
                        return True
                    disk = self._global_via_disks.get(vi)
                    if disk is None:
                        disk = Point(float(v_xy[vi, 0]), float(v_xy[vi, 1])).buffer(
                            rv, quad_segs=16
                        )
                        self._global_via_disks[vi] = disk
                    if disk.intersects(pt):
                        return True
                elif geom_g.intersects(pt):
                    return True
        for layer in layers:
            l_entries, l_tree = self._ensure_layer(layer)
            tracks = self._track_clearances.get(layer)
            if tracks is not None and tracks.blocks_point(pt, allowed_net):
                return True
            if l_tree is not None:
                for idx in l_tree.query(pt):
                    geom_l, net = l_entries[int(idx)]
                    if not are_same_assigned_net(net, allowed_net) and geom_l.intersects(pt):
                        return True
        return False

    def first_clear_index(
        self,
        pts_arr: np.ndarray,
        coords_xy: np.ndarray,
        cand_indices: np.ndarray,
        allowed_net: str,
        layers: Sequence[str],
    ) -> int | None:
        if len(cand_indices) == 0:
            return None
        sub_pts = pts_arr[cand_indices]
        sub_xy = coords_xy[cand_indices]
        alive = np.ones(len(cand_indices), dtype=bool)

        g_entries, g_tree = self._ensure_global()
        if g_tree is not None:
            v_start = self._global_via_start
            v_xy = self._global_via_xy
            v_rad = self._global_via_radii
            pi_arr, gi_arr = g_tree.query(sub_pts)
            for p_sub, i_int in zip(pi_arr.tolist(), gi_arr.tolist(), strict=True):
                if not alive[p_sub]:
                    continue
                geom_g, net = g_entries[i_int]
                if are_same_assigned_net(net, allowed_net):
                    continue
                if i_int >= v_start and v_xy is not None and v_rad is not None:
                    vi = i_int - v_start
                    dx = float(sub_xy[p_sub, 0] - v_xy[vi, 0])
                    dy = float(sub_xy[p_sub, 1] - v_xy[vi, 1])
                    d2 = dx * dx + dy * dy
                    rv = float(v_rad[vi])
                    if d2 > rv * rv:
                        continue
                    if d2 <= (rv * 0.995) ** 2:
                        alive[p_sub] = False
                        continue
                    disk = self._global_via_disks.get(vi)
                    if disk is None:
                        disk = Point(float(v_xy[vi, 0]), float(v_xy[vi, 1])).buffer(
                            rv, quad_segs=16
                        )
                        self._global_via_disks[vi] = disk
                    if disk.intersects(sub_pts[p_sub]):
                        alive[p_sub] = False
                elif geom_g.intersects(sub_pts[p_sub]):
                    alive[p_sub] = False
            if not alive.any():
                return None

        for layer in layers:
            rem = np.flatnonzero(alive)
            if len(rem) == 0:
                return None
            l_entries, l_tree = self._ensure_layer(layer)
            tracks = self._track_clearances.get(layer)
            if tracks is not None:
                blk_t = tracks.blocked_mask(sub_pts[rem], sub_xy[rem], allowed_net)
                if blk_t.any():
                    alive[rem[blk_t]] = False
                    rem = np.flatnonzero(alive)
                    if len(rem) == 0:
                        return None
            if l_tree is not None:
                pi_l, li_l = l_tree.query(sub_pts[rem])
                for p_loc, idx_l in zip(pi_l.tolist(), li_l.tolist(), strict=True):
                    r_sub = int(rem[p_loc])
                    if not alive[r_sub]:
                        continue
                    geom_l, net = l_entries[idx_l]
                    if not are_same_assigned_net(net, allowed_net) and geom_l.intersects(
                        sub_pts[r_sub]
                    ):
                        alive[r_sub] = False
        win = np.flatnonzero(alive)
        return int(cand_indices[int(win[0])]) if len(win) > 0 else None


def _as_ref_geoms(
    ref_copper: BaseGeometry | Sequence[BaseGeometry] | None,
) -> tuple[BaseGeometry, ...]:
    if ref_copper is None:
        return ()
    if isinstance(ref_copper, BaseGeometry):
        return () if ref_copper.is_empty else (ref_copper,)
    return tuple(g for g in ref_copper if g is not None and not g.is_empty)


def _suggest_edge_stitching_via(
    seg: LineString,
    trace_width_mm: float,
    ref_copper: BaseGeometry | Sequence[BaseGeometry] | None,
    obstacle_index: _ForeignObstacleIndex | None,
    allowed_net: str,
    layers: Sequence[str],
) -> Point2D:
    """Place a stitching-via candidate near the split edge over reference copper."""
    coords = list(seg.coords)
    p0 = (float(coords[0][0]), float(coords[0][1]))
    p1 = (float(coords[-1][0]), float(coords[-1][1]))
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    length = math.hypot(dx, dy)
    if length <= 1.0e-9:
        ux, uy = 1.0, 0.0
    else:
        ux, uy = dx / length, dy / length
    # Unit normal perpendicular to trace direction.
    nx, ny = -uy, ux

    lateral_base = max(0.55, trace_width_mm / 2.0 + 0.45)
    # Probe near split edges first (pulled back slightly over adjacent reference copper).
    candidates: list[Point2D] = []
    for edge_pt, tangent_sign in ((p0, -1.0), (p1, 1.0)):
        for pullback in (0.35, 0.65, 0.0):
            for lat_mult in (1.0, 1.5, 2.0):
                for side in (1.0, -1.0):
                    cx = (
                        edge_pt[0]
                        + tangent_sign * pullback * ux
                        + side * lateral_base * lat_mult * nx
                    )
                    cy = (
                        edge_pt[1]
                        + tangent_sign * pullback * uy
                        + side * lateral_base * lat_mult * ny
                    )
                    candidates.append((cx, cy))

    # Prefer candidate that sits on reference copper AND clears foreign obstacles.
    coords_xy = np.asarray(candidates, dtype=float)
    pts_arr = shapely.points(coords_xy)
    ref_geoms = _as_ref_geoms(ref_copper)
    if ref_geoms:
        on_ref = np.zeros(len(candidates), dtype=bool)
        for rg in ref_geoms:
            on_ref |= np.asarray(shapely.covers(rg, pts_arr), dtype=bool)
        ref_hits = np.flatnonzero(on_ref)
        if len(ref_hits) > 0:
            if obstacle_index is None:
                return candidates[int(ref_hits[0])]
            hit_clear = obstacle_index.first_clear_index(
                pts_arr, coords_xy, ref_hits, allowed_net, layers
            )
            if hit_clear is not None:
                return candidates[hit_clear]
            return candidates[int(ref_hits[0])]

    if obstacle_index is None:
        return candidates[0] if candidates else p0
    all_idx = np.arange(len(candidates), dtype=np.intp)
    any_clear = obstacle_index.first_clear_index(pts_arr, coords_xy, all_idx, allowed_net, layers)
    if any_clear is not None:
        return candidates[any_clear]

    return candidates[0] if candidates else p0


def _suggest_transition_stitching_via(
    via: Via,
    ref_copper: BaseGeometry | Sequence[BaseGeometry] | None,
    obstacle_index: _ForeignObstacleIndex | None,
    allowed_net: str,
    layers: Sequence[str],
) -> Point2D:
    """Place a return-path stitching via near a high-speed layer-transition signal via."""
    base_r = max(0.9, via.pad_mm + 0.45)
    candidates: list[Point2D] = []
    for radius in (base_r, base_r + 0.4, base_r + 0.8):
        for k in range(8):
            angle = k * (math.pi / 4.0)
            candidates.append(
                (via.x_mm + radius * math.cos(angle), via.y_mm + radius * math.sin(angle))
            )

    coords_xy = np.asarray(candidates, dtype=float)
    pts_arr = shapely.points(coords_xy)
    ref_geoms = _as_ref_geoms(ref_copper)
    if ref_geoms:
        on_ref = np.zeros(len(candidates), dtype=bool)
        for rg in ref_geoms:
            on_ref |= np.asarray(shapely.covers(rg, pts_arr), dtype=bool)
        ref_hits = np.flatnonzero(on_ref)
        if len(ref_hits) > 0:
            if obstacle_index is None:
                return candidates[int(ref_hits[0])]
            hit_clear = obstacle_index.first_clear_index(
                pts_arr, coords_xy, ref_hits, allowed_net, layers
            )
            if hit_clear is not None:
                return candidates[hit_clear]

    if obstacle_index is None:
        return candidates[0]
    all_idx = np.arange(len(candidates), dtype=np.intp)
    any_clear = obstacle_index.first_clear_index(pts_arr, coords_xy, all_idx, allowed_net, layers)
    if any_clear is not None:
        return candidates[any_clear]

    return candidates[0]


def _trace_uncovered_segments(
    trace: TraceSegment,
    ref_copper: BaseGeometry | None,
    min_gap_mm: float,
    eroded_cache: dict[tuple[int, float], BaseGeometry] | None = None,
) -> tuple[float, list[LineString]]:
    """Check trace footprint `buffer(w/2)` against `ref_copper` and return uncovered spans."""
    line = LineString([trace.start_mm, trace.end_mm])
    total_len = float(line.length)
    if total_len <= 1.0e-9:
        return 0.0, []
    if ref_copper is None or ref_copper.is_empty:
        return total_len, [line] if total_len >= min_gap_mm else []

    half_w = max(0.0, float(trace.width_mm) / 2.0)
    if half_w > 1.0e-6:
        # Trace footprint is fully covered iff centerline stays inside ref_copper eroded by w/2.
        # Cache eroded geometry by (id(ref_copper), half_w) so large poured planes
        # with thousands of antipad holes are eroded once per width instead of per segment.
        cache_key = (id(ref_copper), half_w)
        if eroded_cache is not None and cache_key in eroded_cache:
            eroded = eroded_cache[cache_key]
        else:
            eroded = ref_copper.buffer(-half_w)
            prepare(eroded)
            if eroded_cache is not None:
                eroded_cache[cache_key] = eroded
        if not eroded.is_empty and eroded.covers(line):
            return total_len, []
        uncovered_geom = line if eroded.is_empty else line.difference(eroded)
    else:
        if ref_copper.covers(line):
            return total_len, []
        uncovered_geom = line.difference(ref_copper)

    segments = [seg for seg in _extract_lines(uncovered_geom) if float(seg.length) >= min_gap_mm]
    return total_len, segments


def _via_layer_span(via: Via, layer_order: dict[str, int]) -> set[str]:
    if via.start_layer not in layer_order or via.end_layer not in layer_order:
        return {via.start_layer, via.end_layer}
    i0 = layer_order[via.start_layer]
    i1 = layer_order[via.end_layer]
    lo, hi = (i0, i1) if i0 <= i1 else (i1, i0)
    return {name for name, idx in layer_order.items() if lo <= idx <= hi}


def _local_trace_gap(
    line: LineString,
    refs: Sequence[BaseGeometry],
    half_w: float,
) -> BaseGeometry | None:
    tx0, ty0, tx1, ty1 = line.bounds
    delta = half_w + 1.0e-3
    rx0, ry0, rx1, ry1 = tx0 - delta, ty0 - delta, tx1 + delta, ty1 + delta
    clipped = []
    for rg in refs:
        cg = shapely.clip_by_rect(rg, rx0, ry0, rx1, ry1)
        if not cg.is_empty:
            clipped.append(cg)
    if not clipped:
        return line
    loc_ref = clipped[0] if len(clipped) == 1 else shapely.union_all(clipped)
    if half_w > 1.0e-6:
        loc_ref = loc_ref.buffer(-half_w)
        if loc_ref.is_empty:
            return line
    diff = line.difference(loc_ref)
    return None if diff.is_empty else diff


def _indexed_trace_gaps(
    traces: Sequence[TraceSegment],
    references: dict[str, Sequence[BaseGeometry]],
    min_gap_mm: float,
) -> Iterator[tuple[float, list[LineString]]]:
    """Batch independent reference-plane overlays, preserving board order.

    Uses prepared `Point` midpoint + `PreparedLineString` boundary culling to discard
    covered traces in O(log V) without `Polygon.covers(Polygon)`, then clips reference
    planes locally around boundary-crossing traces via `shapely.clip_by_rect` so two
    perforated stripline planes never require full-board `unary_union` or erosion.
    """
    ends_xy = np.asarray([(t.start_mm, t.end_mm) for t in traces], dtype=float)
    lines = shapely.linestrings(ends_xy)
    lengths = shapely.length(lines)
    mid_xy_all = (ends_xy[:, 0] + ends_xy[:, 1]) * 0.5
    mids = shapely.points(mid_xy_all)
    gaps: np.ndarray = lines.copy()
    groups: dict[tuple[str, float | None], list[int]] = {}
    missing = {layer for layer, refs in references.items() if not refs}
    bnd_tree_by_id: dict[int, STRtree] = {}
    for refs in references.values():
        for rg in refs:
            rid = id(rg)
            if rid not in bnd_tree_by_id:
                bnd_items: list[BaseGeometry] = []
                for part in shapely.get_parts(rg):
                    if part.geom_type != "Polygon" or part.is_empty:
                        continue
                    ext_xy = shapely.get_coordinates(part.exterior)
                    if len(ext_xy) >= 2:
                        ext_segs = shapely.linestrings(
                            np.stack((ext_xy[:-1], ext_xy[1:]), axis=1)
                        )
                        bnd_items.extend(ext_segs.tolist())
                    ih_list = list(part.interiors)
                    if ih_list:
                        ih_b = shapely.bounds(ih_list)
                        small_m = ((ih_b[:, 2] - ih_b[:, 0]) <= 2.5) & (
                            (ih_b[:, 3] - ih_b[:, 1]) <= 2.5
                        )
                        for idx_ih, ih_r in enumerate(ih_list):
                            if small_m[idx_ih]:
                                bnd_items.append(ih_r)
                            else:
                                ih_xy = shapely.get_coordinates(ih_r)
                                if len(ih_xy) >= 2:
                                    bnd_items.extend(
                                        shapely.linestrings(
                                            np.stack((ih_xy[:-1], ih_xy[1:]), axis=1)
                                        ).tolist()
                                    )
                if bnd_items:
                    bnd_tree_by_id[rid] = STRtree(bnd_items)
                else:
                    bnd_tree_by_id[rid] = STRtree(shapely.get_parts(rg.boundary))

    for i, trace in enumerate(traces):
        if lengths[i] <= 1.0e-9 or trace.layer in missing:
            continue
        half = max(0.0, float(trace.width_mm) / 2.0)
        key = (trace.layer, half if half > 1.0e-6 else None)
        groups.setdefault(key, []).append(i)

    tile_jobs: list[tuple[Sequence[BaseGeometry], float, list[np.ndarray]]] = []
    for (sig_layer, width), group in groups.items():
        refs = references[sig_layer]
        if not refs:
            continue
        first = traces[group[0]]
        half_w = float(first.width_mm) * 0.5 if width is not None else 0.0
        ids = np.asarray(group, dtype=np.intp)
        for rg in refs:
            btree = bnd_tree_by_id[id(rg)]
            in_mid = np.asarray(shapely.covers(rg, mids[ids]), dtype=bool)
            if in_mid.any():
                near_bnd = np.zeros(len(ids), dtype=bool)
                pad_d = half_w + 1.0e-5
                sub_ends = ends_xy[ids]
                lo_xy = np.minimum(sub_ends[:, 0], sub_ends[:, 1]) - pad_d
                hi_xy = np.maximum(sub_ends[:, 0], sub_ends[:, 1]) + pad_d
                q_boxes = shapely.box(lo_xy[:, 0], lo_xy[:, 1], hi_xy[:, 0], hi_xy[:, 1])
                q_hits = btree.query(q_boxes)
                if q_hits.shape[1] > 0:
                    near_bnd[q_hits[0]] = True
                trivially_covered = in_mid & ~near_bnd
                if trivially_covered.any():
                    gaps[ids[trivially_covered]] = None
                    ids = ids[~trivially_covered]
                    if len(ids) == 0:
                        break
        if len(ids) == 0:
            continue
        # Group surviving boundary-near traces into 10x10 mm spatial tiles so each tile clips &
        # erodes the 60k-vertex reference planes ONCE instead of per tracesegment.
        tiles_map: dict[tuple[int, int], list[int]] = defaultdict(list)
        long_tiles: list[np.ndarray] = []
        for idx_tr in ids.tolist():
            if lengths[idx_tr] > 16.0:
                long_tiles.append(np.asarray([idx_tr], dtype=np.intp))
            else:
                tx_i = int(math.floor(float(mid_xy_all[idx_tr, 0]) * 0.1))
                ty_i = int(math.floor(float(mid_xy_all[idx_tr, 1]) * 0.1))
                tiles_map[tx_i, ty_i].append(idx_tr)
        all_tiles = [
            *(np.asarray(t_ids, dtype=np.intp) for t_ids in tiles_map.values()),
            *long_tiles,
        ]
        chunk_t = 6
        for j in range(0, len(all_tiles), chunk_t):
            tile_jobs.append((refs, half_w, all_tiles[j : j + chunk_t]))

    def _tile_overlay(
        refs_j: Sequence[BaseGeometry], hw_j: float, t_ids: np.ndarray
    ) -> list[BaseGeometry | None]:
        if len(t_ids) == 1:
            return [_local_trace_gap(lines[int(t_ids[0])], refs_j, hw_j)]
        sub_e = ends_xy[t_ids]
        delta = hw_j + 1.0e-3
        rx0 = float(np.minimum(sub_e[:, 0, 0], sub_e[:, 1, 0]).min()) - delta
        ry0 = float(np.minimum(sub_e[:, 0, 1], sub_e[:, 1, 1]).min()) - delta
        rx1 = float(np.maximum(sub_e[:, 0, 0], sub_e[:, 1, 0]).max()) + delta
        ry1 = float(np.maximum(sub_e[:, 0, 1], sub_e[:, 1, 1]).max()) + delta
        clipped = []
        for rg in refs_j:
            cg = shapely.clip_by_rect(rg, rx0, ry0, rx1, ry1)
            if not cg.is_empty:
                clipped.append(cg)
        if not clipped:
            return [lines[int(k)] for k in t_ids]
        loc_ref = clipped[0] if len(clipped) == 1 else shapely.union_all(clipped)
        if hw_j > 1.0e-6:
            loc_ref = loc_ref.buffer(-hw_j)
            if loc_ref.is_empty:
                return [lines[int(k)] for k in t_ids]
        diffs = shapely.difference(lines[t_ids], loc_ref)
        empty_m = shapely.is_empty(diffs)
        return [None if empty_m[m_i] else diffs[m_i] for m_i in range(len(t_ids))]

    def overlay(
        job: tuple[Sequence[BaseGeometry], float, list[np.ndarray]],
    ) -> list[tuple[np.ndarray, list[BaseGeometry | None]]]:
        refs_j, hw_j, tiles_j = job
        return [(t_ids, _tile_overlay(refs_j, hw_j, t_ids)) for t_ids in tiles_j]

    with geometry_stage("solver.return_planes", len(traces)):
        for tile_batch in geometry_map(overlay, tile_jobs):
            for ids_t, result_t in tile_batch:
                for idx_item, g_item in zip(ids_t.tolist(), result_t, strict=True):
                    gaps[idx_item] = g_item
    for trace, length, gap in zip(traces, lengths, gaps, strict=True):
        if length <= 1.0e-9:
            yield 0.0, []
        elif trace.layer in missing:
            # Without a reference the scalar check accepts the entire trace,
            # even below the tolerance used for extracting overlay pieces.
            yield float(length), [gap] if length >= min_gap_mm else []
        elif gap is None:
            yield float(length), []
        else:
            yield float(length), [
                seg for seg in _extract_lines(gap) if float(seg.length) >= min_gap_mm
            ]


def scan_return_geometry(
    board: BoardGeometry,
    high_speed_nets: Sequence[str] | None = None,
    *,
    min_gap_mm: float = 0.05,
    max_transition_via_dist_mm: float = 2.5,
    require_all_stripline_refs: bool = False,
    transition_metric: Literal["geodesic", "euclidean"] = "geodesic",
    include_all_non_ground_vias: bool = False,
    parallel_traces: bool = False,
    merge_radius_mm: float = 3.0,
) -> BoardReturnPathReport:
    """Scan all high-speed traces and signal vias on `board` for return-path discontinuities.

    - Auto-detects high-speed/differential/clock nets when `high_speed_nets` is None.
    - Uses `board.copper_layers()` stackup order (1 adjacent plane for microstrip,
      both adjacent planes for stripline).
    - Preserves `CopperPolygon.holes_mm` (antipads/voids) and checks full trace width
      footprint (`buffer(w/2)`).
    - Distinguishes `SPLIT_CROSSING`, `ANTIPAD_VOID`, and `LAYER_TRANSITION` (signal via
      missing a nearby reference stitching via).
    - Returns crossings ranked by descending `severity_score`.
    """
    copper_layers = board.copper_layers()
    layer_order = {layer.name: idx for idx, layer in enumerate(copper_layers)}
    adj_map = adjacent_copper_layers(board)

    if high_speed_nets is not None:
        target_nets = sorted({net for net in high_speed_nets if not is_unassigned_net_name(net)})
    else:
        candidate_nets = (
            set(board.nets.keys())
            | {t.net for t in board.traces if t.net}
            | {v.net for v in board.vias if v.net}
            | {p.net for p in board.pads if p.drill_mm and p.plated}
        )
        target_nets = sorted(board_high_speed_nets(board, candidate_nets))

    target_net_set = set(target_nets)
    if transition_metric not in ("geodesic", "euclidean"):
        raise ValueError("Unknown transition metric")

    need_via_audit = transition_metric == "geodesic" and bool(
        include_all_non_ground_vias or target_net_set
    )
    fast_scene = (
        _FastCopperScene(board)
        if (need_via_audit or len(board.polygons) >= 6)
        else None
    )
    shared_poly_cache = fast_scene._valid_poly_by_id if fast_scene is not None else None

    # Pre-collect reference copper polygons per copper layer without full-board `unary_union`.
    ref_geoms_by_layer: dict[str, list[BaseGeometry]] = {}
    sources: PlaneSources = {}
    ref_net_by_layer: dict[str, str] = {}
    prepared_ref_ids: set[int] = set()
    for layer in copper_layers:
        geoms_l, sources[layer.name], dom_net = _collect_layer_reference_geoms(
            board, layer.name, poly_cache=shared_poly_cache
        )
        if require_all_stripline_refs and len(geoms_l) > 1:
            merged_l = unary_union(geoms_l)
            geoms_l = [] if merged_l.is_empty else [merged_l]
        for g_l in geoms_l:
            if id(g_l) not in prepared_ref_ids:
                prepare(g_l)
                prepared_ref_ids.add(id(g_l))
        ref_geoms_by_layer[layer.name] = geoms_l
        ref_net_by_layer[layer.name] = dom_net

    if True:

        # Pre-build adjacent reference lists and stitching metadata ONCE per
        # signal layer without expensive full-board `unary_union` across perforated planes.
        refs_by_sig: dict[str, tuple[BaseGeometry, ...]] = {}
        primary_ref_by_sig: dict[str, tuple[str, str]] = {}
        for layer in copper_layers:
            adj_layers = adj_map.get(layer.name, ())
            if not adj_layers:
                continue
            available_refs = [
                (
                    rl,
                    ref_geoms_by_layer.get(rl, []),
                    ref_net_by_layer.get(rl, "GND"),
                )
                for rl in adj_layers
            ]
            non_empty_geoms = [
                g for _, gl, _ in available_refs for g in gl if not g.is_empty
            ]
            missing = [rl for rl, gl, _ in available_refs if not gl]
            if not non_empty_geoms or (require_all_stripline_refs and missing):
                sig_refs: tuple[BaseGeometry, ...] = ()
            elif len(non_empty_geoms) == 1:
                sig_refs = (non_empty_geoms[0],)
            elif not require_all_stripline_refs:
                sig_refs = tuple(sorted(non_empty_geoms, key=lambda g: g.area, reverse=True))
            else:
                combined = non_empty_geoms[0]
                for extra in non_empty_geoms[1:]:
                    combined = combined.intersection(extra)
                if combined.is_empty:
                    sig_refs = ()
                else:
                    prepare(combined)
                    sig_refs = (combined,)
            refs_by_sig[layer.name] = sig_refs

            primary_ref_layer = next(
                (rl for rl, gl, _ in available_refs if gl), adj_layers[0]
            )
            stitching_net = ref_net_by_layer.get(primary_ref_layer, "GND")
            for rl, gl, dom_net in available_refs:
                if gl and _is_ground_net(dom_net, board):
                    primary_ref_layer = rl
                    stitching_net = dom_net
                    break
            if require_all_stripline_refs and missing:
                primary_ref_layer = missing[0]
            primary_ref_by_sig[layer.name] = (primary_ref_layer, stitching_net)

        obstacle_index = _ForeignObstacleIndex(board)
        eroded_cache: dict[tuple[int, float], BaseGeometry] = {}

        trace_results: list[ReturnPathCheckResult] = []
        all_crossings: list[BoardReturnPathCrossing] = []
        layer_transitions: list[BoardReturnPathCrossing] = []

        # 1. Scan eligible traces against adjacent copper reference layers.
        traces = [
            t for t in board.traces if t.net in target_net_set and t.layer in primary_ref_by_sig
        ]
        if len(traces) >= 64:
            checks = _indexed_trace_gaps(traces, refs_by_sig, 0.0)
        else:
            def _scalar_check(t: TraceSegment) -> tuple[float, list[LineString]]:
                s_refs = refs_by_sig[t.layer]
                if len(s_refs) <= 1:
                    return _trace_uncovered_segments(
                        t, s_refs[0] if s_refs else None, 0.0, eroded_cache=eroded_cache
                    )
                ln = LineString([t.start_mm, t.end_mm])
                tlen = float(ln.length)
                if tlen <= 1.0e-9:
                    return 0.0, []
                hw = max(0.0, float(t.width_mm) * 0.5)
                gap_g = _local_trace_gap(ln, s_refs, hw)
                if gap_g is None:
                    return tlen, []
                return tlen, _extract_lines(gap_g)

            checks = (_scalar_check(t) for t in traces)
        raw_trace_items = [
            (trace, total_len, uncovered_segs)
            for trace, (total_len, uncovered_segs) in zip(traces, checks, strict=True)
            if total_len > 0.0
        ]
        screen = screen_reference_gaps(
            board,
            raw_trace_items,
            sources,
            adj_map,
            min_gap_mm,
            require_all_refs=require_all_stripline_refs,
        )
        # Vectorize 36-site edge-stitching suggestions per signal layer.
        _pullbacks = np.asarray([0.35, 0.65, 0.0], dtype=float)
        _lat_mults = np.asarray([1.0, 1.5, 2.0], dtype=float)
        _sides = np.asarray([1.0, -1.0], dtype=float)
        _grid_t = np.repeat(
            np.concatenate((-_pullbacks, _pullbacks)), len(_lat_mults) * len(_sides)
        )
        _grid_e = np.repeat(np.asarray([0, 1], dtype=np.intp), 18)
        _grid_n = np.tile(np.outer(_lat_mults, _sides).ravel(), 6)

        precomp_seg_meta: dict[tuple[int, int], tuple[Point2D, Point2D, float, Point2D]] = {}
        segs_by_layer: dict[str, list[tuple[int, int, LineString, float]]] = defaultdict(list)
        for t_idx, (tr_o, _, u_segs) in enumerate(raw_trace_items):
            for s_idx, seg_o in enumerate(u_segs):
                segs_by_layer[tr_o.layer].append((t_idx, s_idx, seg_o, tr_o.width_mm))

        for sig_lyr, l_items in segs_by_layer.items():
            adj_layers = adj_map[sig_lyr]
            sig_refs = refs_by_sig[sig_lyr]
            _, stitching_net = primary_ref_by_sig[sig_lyr]
            obs_layers = (sig_lyr, *adj_layers)
            n_s = len(l_items)

            p0_arr = np.empty((n_s, 2), dtype=float)
            p1_arr = np.empty((n_s, 2), dtype=float)
            len_arr = np.empty(n_s, dtype=float)
            lat_arr = np.empty(n_s, dtype=float)
            for k_s, (_, _, seg_o, tw_mm) in enumerate(l_items):
                c_list = list(seg_o.coords)
                x0_s, y0_s = float(c_list[0][0]), float(c_list[0][1])
                x1_s, y1_s = float(c_list[-1][0]), float(c_list[-1][1])
                p0_arr[k_s] = (x0_s, y0_s)
                p1_arr[k_s] = (x1_s, y1_s)
                len_arr[k_s] = float(seg_o.length)
                lat_arr[k_s] = max(0.55, tw_mm * 0.5 + 0.45)

            dxy = p1_arr - p0_arr
            chord_len = np.hypot(dxy[:, 0], dxy[:, 1])
            safe_cl = np.where(chord_len > 1.0e-9, chord_len, 1.0)
            ux = np.where(chord_len > 1.0e-9, dxy[:, 0] / safe_cl, 1.0)
            uy = np.where(chord_len > 1.0e-9, dxy[:, 1] / safe_cl, 0.0)
            nx, ny = -uy, ux
            ends_pair = np.stack((p0_arr, p1_arr), axis=1)  # (n_s, 2, 2)
            base_xy = ends_pair[:, _grid_e, :]  # (n_s, 36, 2)
            cx_mat = (
                base_xy[:, :, 0]
                + _grid_t[None, :] * ux[:, None]
                + (lat_arr[:, None] * _grid_n[None, :]) * nx[:, None]
            )
            cy_mat = (
                base_xy[:, :, 1]
                + _grid_t[None, :] * uy[:, None]
                + (lat_arr[:, None] * _grid_n[None, :]) * ny[:, None]
            )
            cands_flat = np.column_stack((cx_mat.ravel(), cy_mat.ravel()))
            pts_flat = shapely.points(cands_flat)

            chosen_xy: list[Point2D | None] = [None] * n_s
            if sig_refs:
                on_ref_flat = np.zeros(len(cands_flat), dtype=bool)
                for rg in sig_refs:
                    on_ref_flat |= np.asarray(shapely.covers(rg, pts_flat), dtype=bool)
                on_ref_mat = on_ref_flat.reshape(n_s, 36)
                ref_flat_ids = np.flatnonzero(on_ref_flat)
                clear_on_ref = np.ones(len(ref_flat_ids), dtype=bool)
                if len(ref_flat_ids) > 0:
                    # Batch obstacle clearance across all on-reference candidates on this layer.
                    sub_pts = pts_flat[ref_flat_ids]
                    sub_xy = cands_flat[ref_flat_ids]
                    g_entries, g_tree = obstacle_index._ensure_global()
                    if g_tree is not None:
                        v_start = obstacle_index._global_via_start
                        v_xy_o = obstacle_index._global_via_xy
                        v_rad_o = obstacle_index._global_via_radii
                        pi_a, gi_a = g_tree.query(sub_pts)
                        for p_sub, i_int in zip(pi_a.tolist(), gi_a.tolist(), strict=True):
                            if not clear_on_ref[p_sub]:
                                continue
                            geom_g, net_o = g_entries[i_int]
                            if are_same_assigned_net(net_o, stitching_net):
                                continue
                            if i_int >= v_start and v_xy_o is not None and v_rad_o is not None:
                                vi = i_int - v_start
                                dx_o = float(sub_xy[p_sub, 0]) - float(v_xy_o[vi, 0])
                                dy_o = float(sub_xy[p_sub, 1]) - float(v_xy_o[vi, 1])
                                d2_o = dx_o * dx_o + dy_o * dy_o
                                rv_o = float(v_rad_o[vi])
                                if d2_o > rv_o * rv_o:
                                    continue
                                if d2_o <= (rv_o * 0.995) ** 2:
                                    clear_on_ref[p_sub] = False
                                    continue
                                disk = obstacle_index._global_via_disks.get(vi)
                                if disk is None:
                                    disk = Point(
                                        float(v_xy_o[vi, 0]), float(v_xy_o[vi, 1])
                                    ).buffer(rv_o, quad_segs=16)
                                    obstacle_index._global_via_disks[vi] = disk
                                if disk.intersects(sub_pts[p_sub]):
                                    clear_on_ref[p_sub] = False
                            elif geom_g.intersects(sub_pts[p_sub]):
                                clear_on_ref[p_sub] = False
                    for o_lyr in obs_layers:
                        rem_c = np.flatnonzero(clear_on_ref)
                        if len(rem_c) == 0:
                            break
                        l_entries, l_tree = obstacle_index._ensure_layer(o_lyr)
                        tracks_o = obstacle_index._track_clearances.get(o_lyr)
                        if tracks_o is not None:
                            blk_t = tracks_o.blocked_mask(
                                sub_pts[rem_c], sub_xy[rem_c], stitching_net
                            )
                            if blk_t.any():
                                clear_on_ref[rem_c[blk_t]] = False
                                rem_c = np.flatnonzero(clear_on_ref)
                                if len(rem_c) == 0:
                                    break
                        if l_tree is not None:
                            rem_pts_l = sub_pts[rem_c]
                            pi_l, li_l = l_tree.query(rem_pts_l)
                            for p_loc, idx_l in zip(pi_l.tolist(), li_l.tolist(), strict=True):
                                real_p = int(rem_c[p_loc])
                                if not clear_on_ref[real_p]:
                                    continue
                                geom_l, net_l = l_entries[idx_l]
                                if not are_same_assigned_net(
                                    net_l, stitching_net
                                ) and geom_l.intersects(rem_pts_l[p_loc]):
                                    clear_on_ref[real_p] = False

                clear_flat = np.zeros(len(cands_flat), dtype=bool)
                clear_flat[ref_flat_ids[clear_on_ref]] = True
                clear_mat = clear_flat.reshape(n_s, 36)
                for k_s in range(n_s):
                    row_ref = on_ref_mat[k_s]
                    if row_ref.any():
                        row_clr = clear_mat[k_s]
                        j_pick = (
                            int(np.argmax(row_clr))
                            if row_clr.any()
                            else int(np.argmax(row_ref))
                        )
                        chosen_xy[k_s] = (float(cx_mat[k_s, j_pick]), float(cy_mat[k_s, j_pick]))

            for k_s, (t_idx, s_idx, _, _) in enumerate(l_items):
                st_pt = chosen_xy[k_s]
                if st_pt is None:
                    # Fallback when no candidate landed on reference copper.
                    s0, s1 = k_s * 36, (k_s + 1) * 36
                    any_c = obstacle_index.first_clear_index(
                        pts_flat[s0:s1],
                        cands_flat[s0:s1],
                        np.arange(36, dtype=np.intp),
                        stitching_net,
                        obs_layers,
                    )
                    j_fb = 0 if any_c is None else any_c
                    st_pt = (float(cx_mat[k_s, j_fb]), float(cy_mat[k_s, j_fb]))
                precomp_seg_meta[t_idx, s_idx] = (
                    (float(p0_arr[k_s, 0]), float(p0_arr[k_s, 1])),
                    (float(p1_arr[k_s, 0]), float(p1_arr[k_s, 1])),
                    float(len_arr[k_s]),
                    st_pt,
                )

        for t_idx, (trace, total_len, uncovered_segs) in enumerate(raw_trace_items):
            adj_layers = adj_map[trace.layer]
            primary_ref_layer, stitching_net = primary_ref_by_sig[trace.layer]
            seg_crossings: list[SplitCrossing] = []
            uncovered_len = 0.0
            for s_idx in range(len(uncovered_segs)):
                start_pt, end_pt, seg_len, stitch_pt = precomp_seg_meta[t_idx, s_idx]
                barrels = screen.antipads.get((t_idx, s_idx), ())
                gap_ref = (
                    barrels[0].ref_layer
                    if len({v.ref_layer for v in barrels}) == 1
                    else primary_ref_layer
                )
                uncovered_len += seg_len
                kind = (
                    ReturnPathIssueKind.ANTIPAD_VOID
                    if barrels
                    else ReturnPathIssueKind.SPLIT_CROSSING
                )

                seg_crossings.append(
                    SplitCrossing(
                        start_mm=start_pt,
                        end_mm=end_pt,
                        length_mm=seg_len,
                        suggested_stitching_via_mm=stitch_pt,
                    )
                )

                layer_weight = 1.25 if len(adj_layers) == 1 else 1.0
                kind_weight = 1.0 if kind == ReturnPathIssueKind.SPLIT_CROSSING else 0.85
                # A continuous loss of reference must retain its length-based
                # severity even when the router inserts many short facets.
                span = screen.contiguous_lengths.get((t_idx, s_idx), seg_len)
                severity = (
                    span * layer_weight * kind_weight
                    + 0.5 * (seg_len / max(total_len, 1e-6))
                )

                all_crossings.append(
                    BoardReturnPathCrossing(
                        net=trace.net,
                        layer=trace.layer,
                        ref_layer=gap_ref,
                        kind=kind,
                        antipad_vias=barrels,
                        start_mm=start_pt,
                        end_mm=end_pt,
                        length_mm=seg_len,
                        trace_width_mm=trace.width_mm,
                        severity_score=round(severity, 4),
                        suggested_stitching_via_mm=stitch_pt,
                        stitching_net=stitching_net,
                        reference_layers_checked=adj_layers,
                        note=(
                            f"{kind.value} ({seg_len:.2f} mm) on {trace.layer} over "
                            f"{'/'.join(adj_layers)}."
                        ),
                    )
                )

            coverage = max(0.0, min(1.0, 1.0 - uncovered_len / total_len))
            trace_results.append(
                ReturnPathCheckResult(
                    net=trace.net,
                    layer=trace.layer,
                    ref_layer=primary_ref_layer,
                    trace_length_mm=total_len,
                    uncovered_length_mm=uncovered_len,
                    coverage_ratio=coverage,
                    crossings=seg_crossings,
                )
            )

        # 2. Scan high-speed signal vias (layer transitions) for nearby stitching vias.
        via_audit: Any = None
        if need_via_audit:
            if fast_scene is not None:
                v_nets_filter = None if include_all_non_ground_vias else target_net_set
                assume_span = not include_all_non_ground_vias
                needed_gnd_keys: set[tuple[str, str]] = set()
                for v_h, conn_h in fast_scene.connected.items():
                    if v_h.net in fast_scene.grounds or is_unassigned_net_name(v_h.net):
                        continue
                    if v_nets_filter is not None and v_h.net not in v_nets_filter:
                        continue
                    eff_conn = conn_h
                    if (
                        assume_span
                        and not eff_conn
                        and not v_h.is_tht_pad
                        and v_h.start_layer != v_h.end_layer
                        and v_h.start_layer in fast_scene.layers
                        and v_h.end_layer in fast_scene.layers
                    ):
                        eff_conn = (v_h.start_layer, v_h.end_layer)
                    if len(eff_conn) >= 2:
                        for lyr_c in eff_conn:
                            for rk in fast_scene.references(v_h, lyr_c):
                                if rk in fast_scene.fill:
                                    needed_gnd_keys.add(rk)  # type: ignore[arg-type]
                if len(needed_gnd_keys) >= 2:
                    fast_scene.precompute_ground_distances(sorted(needed_gnd_keys))
            audit = measure_board_return_vias(
                board,
                scene=fast_scene,
                nets=None if include_all_non_ground_vias else target_net_set,
                target_distance_mm=max_transition_via_dist_mm,
                assume_unconnected_span=not include_all_non_ground_vias,
            )
            via_audit = audit
            if len(board.traces) + len(board.vias) >= 256:
                if len(_RECENT_VIA_AUDITS) >= 3:
                    _RECENT_VIA_AUDITS.pop(0)
                _RECENT_VIA_AUDITS.append((_via_audit_board_sig(board), board, audit))
            prepared_fills: set[int] = set()
            if include_all_non_ground_vias:
                target_nets = sorted(target_net_set | {t.via.net for t in audit.targets})
            unserved_meta: list[
                tuple[Any, Via, str, str, str, str, str, tuple[str, ...], Any, tuple[str, ...]]
            ] = []
            for target in audit.unserved:
                via = target.via
                start, end = target.connected_layers[0], target.connected_layers[-1]
                missing = next(e for e in target.ends if not e.served)
                first = missing.ref_layer or primary_ref_by_sig.get(start, (end, "GND"))[0]
                last = next(
                    (
                        e.ref_layer
                        for e in reversed(target.ends)
                        if e.ref_layer and e.ref_layer != first
                    ),
                    primary_ref_by_sig.get(end, (start, "GND"))[0],
                )
                net = missing.ground_net or "GND"
                refs = tuple(dict.fromkeys(e.ref_layer for e in target.ends if e.ref_layer))
                ref_fill = audit.scene.fill.get((net, first))
                if ref_fill is not None and id(ref_fill) not in prepared_fills:
                    prepare(ref_fill)
                    prepared_fills.add(id(ref_fill))
                obs_lyrs_u = tuple(dict.fromkeys((start, end, *refs)))
                unserved_meta.append(
                    (target, via, start, end, first, last, net, refs, ref_fill, obs_lyrs_u)
                )

            n_unserved = len(unserved_meta)
            unserved_pts: list[Point2D] = [(0.0, 0.0)] * n_unserved
            unserved_has_drc_site = [True] * n_unserved
            if n_unserved > 0:
                _ang8 = np.arange(8, dtype=float) * (math.pi / 4.0)
                _cos8 = np.cos(_ang8)
                _sin8 = np.sin(_ang8)
                _dr3 = np.asarray([0.0, 0.4, 0.8], dtype=float)
                u_vx = np.asarray([m[1].x_mm for m in unserved_meta], dtype=float)
                u_vy = np.asarray([m[1].y_mm for m in unserved_meta], dtype=float)
                u_br = np.maximum(
                    0.9, np.asarray([m[1].pad_mm for m in unserved_meta], dtype=float) + 0.45
                )
                # Shape (n_unserved, 3, 8) -> (n_unserved, 24)
                u_rad = u_br[:, None, None] + _dr3[None, :, None]
                u_cx = (u_vx[:, None, None] + u_rad * _cos8[None, None, :]).reshape(n_unserved, 24)
                u_cy = (u_vy[:, None, None] + u_rad * _sin8[None, None, :]).reshape(n_unserved, 24)
                u_flat_xy = np.column_stack((u_cx.ravel(), u_cy.ravel()))
                u_flat_pts = shapely.points(u_flat_xy)

                u_on_ref = np.zeros(n_unserved * 24, dtype=bool)
                u_has_ref = np.zeros(n_unserved, dtype=bool)
                by_fill: dict[int, tuple[Any, list[int]]] = {}
                for idx_u, m in enumerate(unserved_meta):
                    rf = m[8]
                    if rf is not None and not rf.is_empty:
                        u_has_ref[idx_u] = True
                        fid = id(rf)
                        if fid not in by_fill:
                            by_fill[fid] = (rf, [])
                        by_fill[fid][1].append(idx_u)
                for rf_g, u_ids in by_fill.values():
                    f_idx = (
                        np.asarray(u_ids, dtype=np.intp)[:, None] * 24
                        + np.arange(24, dtype=np.intp)[None, :]
                    ).ravel()
                    u_on_ref[f_idx] = np.asarray(
                        shapely.covers(rf_g, u_flat_pts[f_idx]), dtype=bool
                    )

                def _batch_clear_mask(
                    flat_indices: np.ndarray, allowed_n: str, o_layers: tuple[str, ...]
                ) -> np.ndarray:
                    clr = np.ones(len(flat_indices), dtype=bool)
                    if len(flat_indices) == 0 or obstacle_index is None:
                        return clr
                    s_pts = u_flat_pts[flat_indices]
                    s_xy = u_flat_xy[flat_indices]
                    g_entries, g_tree = obstacle_index._ensure_global()
                    if g_tree is not None:
                        v_start = obstacle_index._global_via_start
                        v_xy_o = obstacle_index._global_via_xy
                        v_rad_o = obstacle_index._global_via_radii
                        pi_a, gi_a = g_tree.query(s_pts)
                        for p_sub, i_int in zip(pi_a.tolist(), gi_a.tolist(), strict=True):
                            if not clr[p_sub]:
                                continue
                            geom_g, net_o = g_entries[i_int]
                            if are_same_assigned_net(net_o, allowed_n):
                                continue
                            if i_int >= v_start and v_xy_o is not None and v_rad_o is not None:
                                vi = i_int - v_start
                                dx_o = float(s_xy[p_sub, 0]) - float(v_xy_o[vi, 0])
                                dy_o = float(s_xy[p_sub, 1]) - float(v_xy_o[vi, 1])
                                d2_o = dx_o * dx_o + dy_o * dy_o
                                rv_o = float(v_rad_o[vi])
                                if d2_o > rv_o * rv_o:
                                    continue
                                if d2_o <= (rv_o * 0.995) ** 2:
                                    clr[p_sub] = False
                                    continue
                                disk = obstacle_index._global_via_disks.get(vi)
                                if disk is None:
                                    disk = Point(
                                        float(v_xy_o[vi, 0]), float(v_xy_o[vi, 1])
                                    ).buffer(rv_o, quad_segs=16)
                                    obstacle_index._global_via_disks[vi] = disk
                                if disk.intersects(s_pts[p_sub]):
                                    clr[p_sub] = False
                            elif geom_g.intersects(s_pts[p_sub]):
                                clr[p_sub] = False
                    for o_lyr in o_layers:
                        rem_c = np.flatnonzero(clr)
                        if len(rem_c) == 0:
                            break
                        l_entries, l_tree = obstacle_index._ensure_layer(o_lyr)
                        tracks_o = obstacle_index._track_clearances.get(o_lyr)
                        if tracks_o is not None:
                            blk_t = tracks_o.blocked_mask(s_pts[rem_c], s_xy[rem_c], allowed_n)
                            if blk_t.any():
                                clr[rem_c[blk_t]] = False
                                rem_c = np.flatnonzero(clr)
                                if len(rem_c) == 0:
                                    break
                        if l_tree is not None:
                            rem_pts_l = s_pts[rem_c]
                            pi_l, li_l = l_tree.query(rem_pts_l)
                            for p_loc, idx_l in zip(pi_l.tolist(), li_l.tolist(), strict=True):
                                real_p = int(rem_c[p_loc])
                                if not clr[real_p]:
                                    continue
                                geom_l, net_l = l_entries[idx_l]
                                if not are_same_assigned_net(
                                    net_l, allowed_n
                                ) and geom_l.intersects(rem_pts_l[p_loc]):
                                    clr[real_p] = False
                    return clr

                by_obs_grp: dict[tuple[str, tuple[str, ...]], list[int]] = defaultdict(list)
                for idx_u, m in enumerate(unserved_meta):
                    by_obs_grp[m[6], m[9]].append(idx_u)

                u_on_ref_mat = u_on_ref.reshape(n_unserved, 24)
                for (allowed_n, o_layers), grp_ids in by_obs_grp.items():
                    grp_arr = np.asarray(grp_ids, dtype=np.intp)
                    grp_flat = (
                        grp_arr[:, None] * 24 + np.arange(24, dtype=np.intp)[None, :]
                    ).ravel()
                    ref_sub = np.flatnonzero(u_on_ref[grp_flat])
                    ref_clr_flat = np.zeros(len(grp_flat), dtype=bool)
                    if len(ref_sub) > 0:
                        ref_clr_flat[ref_sub] = _batch_clear_mask(
                            grp_flat[ref_sub], allowed_n, o_layers
                        )
                    ref_clr_mat = ref_clr_flat.reshape(len(grp_ids), 24)
                    need_fb_local: list[int] = []
                    for loc_i, idx_u in enumerate(grp_ids):
                        if u_has_ref[idx_u] and u_on_ref_mat[idx_u].any():
                            if obstacle_index is None:
                                j_p = int(np.argmax(u_on_ref_mat[idx_u]))
                                unserved_pts[idx_u] = (
                                    float(u_cx[idx_u, j_p]),
                                    float(u_cy[idx_u, j_p]),
                                )
                                continue
                            if ref_clr_mat[loc_i].any():
                                j_p = int(np.argmax(ref_clr_mat[loc_i]))
                                unserved_pts[idx_u] = (
                                    float(u_cx[idx_u, j_p]),
                                    float(u_cy[idx_u, j_p]),
                                )
                                continue
                        if obstacle_index is None:
                            unserved_pts[idx_u] = (float(u_cx[idx_u, 0]), float(u_cy[idx_u, 0]))
                        else:
                            need_fb_local.append(idx_u)
                    if need_fb_local:
                        fb_arr = np.asarray(need_fb_local, dtype=np.intp)
                        fb_flat = (
                            fb_arr[:, None] * 24 + np.arange(24, dtype=np.intp)[None, :]
                        ).ravel()
                        fb_clr = _batch_clear_mask(fb_flat, allowed_n, o_layers).reshape(
                            len(need_fb_local), 24
                        )
                        for loc_f, idx_u in enumerate(need_fb_local):
                            if fb_clr[loc_f].any():
                                j_p = int(np.argmax(fb_clr[loc_f]))
                                unserved_pts[idx_u] = (
                                    float(u_cx[idx_u, j_p]),
                                    float(u_cy[idx_u, j_p]),
                                )
                            else:
                                unserved_has_drc_site[idx_u] = False
                                unserved_pts[idx_u] = (
                                    float(u_cx[idx_u, 0]),
                                    float(u_cy[idx_u, 0]),
                                )

            for idx_u, (
                target,
                via,
                start,
                end,
                first,
                last,
                net,
                refs,
                _rf,
                _ol,
            ) in enumerate(unserved_meta):
                if obstacle_index is not None and not unserved_has_drc_site[idx_u]:
                    # No DRC-compliant stitching via site exists nearby (e.g., dense BGA fanout);
                    # suppress unactionable missing-return-via warning.
                    continue
                pt = unserved_pts[idx_u]
                d = target.distance_mm
                extra = (
                    d - max_transition_via_dist_mm
                    if math.isfinite(d)
                    else max_transition_via_dist_mm
                )
                xy = (via.x_mm, via.y_mm)
                crossing = BoardReturnPathCrossing(
                    via.net,
                    f"{start}->{end}",
                    first,
                    ReturnPathIssueKind.LAYER_TRANSITION,
                    xy,
                    xy,
                    0.0,
                    via.pad_mm,
                    round(1.5 + 0.4 * extra, 4),
                    pt,
                    net,
                    refs,
                    f"No {net} return within {max_transition_via_dist_mm:.2f} mm through copper.",
                    last,
                    max_transition_via_dist_mm=max_transition_via_dist_mm,
                )
                layer_transitions.append(crossing)
                all_crossings.append(crossing)
    ref_vias = [
        v
        for v in board.vias
        if transition_metric == "euclidean" and _is_reference_net(v.net, board)
    ]
    ref_via_spans = [_via_layer_span(rv, layer_order) for rv in ref_vias]
    ref_via_tree = STRtree([Point(rv.x_mm, rv.y_mm) for rv in ref_vias]) if ref_vias else None
    for via in board.vias if transition_metric == "euclidean" else ():
        if (
            _is_ground_net(via.net, board)
            if include_all_non_ground_vias
            else via.net not in target_net_set
        ):
            continue
        if via.start_layer == via.end_layer:
            continue

        start_refs = adj_map.get(via.start_layer, ())
        end_refs = adj_map.get(via.end_layer, ())
        # Only flag if the start/end layers reference different planes (return current must jump).
        if set(start_refs) == set(end_refs) and start_refs:
            continue

        first = primary_ref_by_sig.get(via.start_layer, (via.end_layer, "GND"))[0]
        last = primary_ref_by_sig.get(via.end_layer, (via.start_layer, "GND"))[0]
        if first == last:
            continue
        needed_layers = set(start_refs) | set(end_refs)
        nearest_dist = float("inf")
        if ref_via_tree is not None:
            via_pt = Point(via.x_mm, via.y_mm)
            for idx in ref_via_tree.query(via_pt.buffer(max_transition_via_dist_mm)):
                rv_idx = int(idx)
                if not {first, last} <= ref_via_spans[rv_idx]:
                    continue
                if ref_vias[rv_idx].net != ref_net_by_layer.get(first, "GND"):
                    continue
                rv = ref_vias[rv_idx]
                dist = math.hypot(rv.x_mm - via.x_mm, rv.y_mm - via.y_mm)
                if dist < nearest_dist:
                    nearest_dist = dist

        if nearest_dist <= max_transition_via_dist_mm:
            continue

        ref_layer_label = first
        stitching_net = ref_net_by_layer.get(ref_layer_label, "GND")
        ref_copper = ref_geoms_by_layer.get(ref_layer_label, ())
        stitch_pt = _suggest_transition_stitching_via(
            via,
            ref_copper,
            obstacle_index,
            stitching_net,
            (via.start_layer, via.end_layer, *needed_layers),
        )
        effective_dist = (
            nearest_dist if math.isfinite(nearest_dist) else max_transition_via_dist_mm * 2.0
        )
        severity = round(1.5 + max(0.0, effective_dist - max_transition_via_dist_mm) * 0.4, 4)

        crossing = BoardReturnPathCrossing(
            net=via.net,
            layer=f"{via.start_layer}->{via.end_layer}",
            ref_layer=ref_layer_label,
            end_ref_layer=last,
            max_transition_via_dist_mm=max_transition_via_dist_mm,
            kind=ReturnPathIssueKind.LAYER_TRANSITION,
            start_mm=(via.x_mm, via.y_mm),
            end_mm=(via.x_mm, via.y_mm),
            length_mm=0.0,
            trace_width_mm=via.pad_mm,
            severity_score=severity,
            suggested_stitching_via_mm=stitch_pt,
            stitching_net=stitching_net,
            reference_layers_checked=tuple(sorted(needed_layers)),
            note=(
                f"High-speed via transition {via.start_layer}->{via.end_layer} has no "
                f"{stitching_net} return via within {max_transition_via_dist_mm:.1f} mm."
            ),
        )
        layer_transitions.append(crossing)
        all_crossings.append(crossing)

    if merge_radius_mm > 0.0 and len(all_crossings) > 1:
        all_crossings = _merge_nearby_crossings(all_crossings, merge_radius_mm=merge_radius_mm)
        layer_transitions = [
            c for c in all_crossings if c.kind == ReturnPathIssueKind.LAYER_TRANSITION
        ]
    else:
        all_crossings.sort(key=crossing_sort_key)
        layer_transitions.sort(key=crossing_sort_key)

    return BoardReturnPathReport(
        board_name=board.name,
        scanned_nets=target_nets,
        trace_results=trace_results,
        crossings=all_crossings,
        layer_transitions=layer_transitions,
        reference_layer_map=adj_map,
        via_audit=via_audit,
        screened_via_escapes=screen.screened_via_escapes,
    )


def _point_to_segment_dist_sq(
    px: float, py: float, ax: float, ay: float, bx: float, by: float
) -> float:
    dx = bx - ax
    dy = by - ay
    len_sq = dx * dx + dy * dy
    if len_sq <= 1.0e-12:
        ux = px - ax
        uy = py - ay
        return ux * ux + uy * uy
    t = ((px - ax) * dx + (py - ay) * dy) / len_sq
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    proj_x = ax + t * dx
    proj_y = ay + t * dy
    ux = px - proj_x
    uy = py - proj_y
    return ux * ux + uy * uy


def _segments_intersect(
    a0: Point2D, a1: Point2D, b0: Point2D, b1: Point2D
) -> bool:
    def _orient(p: Point2D, q: Point2D, r: Point2D) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    o1 = _orient(a0, a1, b0)
    o2 = _orient(a0, a1, b1)
    o3 = _orient(b0, b1, a0)
    o4 = _orient(b0, b1, a1)
    return (o1 * o2 < 0.0) and (o3 * o4 < 0.0)


def _segment_distance_mm(
    a0: Point2D, a1: Point2D, b0: Point2D, b1: Point2D
) -> float:
    if _segments_intersect(a0, a1, b0, b1):
        return 0.0
    d2 = min(
        _point_to_segment_dist_sq(a0[0], a0[1], b0[0], b0[1], b1[0], b1[1]),
        _point_to_segment_dist_sq(a1[0], a1[1], b0[0], b0[1], b1[0], b1[1]),
        _point_to_segment_dist_sq(b0[0], b0[1], a0[0], a0[1], a1[0], a1[1]),
        _point_to_segment_dist_sq(b1[0], b1[1], a0[0], a0[1], a1[0], a1[1]),
    )
    return math.sqrt(max(0.0, d2))


def _same_crossing_segment(a: BoardReturnPathCrossing, b: BoardReturnPathCrossing) -> bool:
    # Proximity is handled by clustering. Only coincident segments are
    # duplicates, or adjacent short facets will silently lose copper length.
    tol = 1e-6
    same_dir = (
        math.hypot(a.start_mm[0] - b.start_mm[0], a.start_mm[1] - b.start_mm[1]) <= tol
        and math.hypot(a.end_mm[0] - b.end_mm[0], a.end_mm[1] - b.end_mm[1]) <= tol
    )
    if same_dir:
        return True
    return (
        math.hypot(a.start_mm[0] - b.end_mm[0], a.start_mm[1] - b.end_mm[1]) <= tol
        and math.hypot(a.end_mm[0] - b.start_mm[0], a.end_mm[1] - b.start_mm[1]) <= tol
    )


def _merge_nearby_crossings(
    crossings: Sequence[BoardReturnPathCrossing],
    *,
    merge_radius_mm: float = 3.0,
) -> list[BoardReturnPathCrossing]:
    """Merge adjacent/duplicate return-path crossings on the same net, layer, ref, and kind.

    A single routed trace is composed of many TraceSegments and may pass over adjacent via
    antipads or bends inside a split. Clustering nearby triggers within `merge_radius_mm`
    collapses them into one representative finding with `merged_count` recorded.
    """
    radius = float(merge_radius_mm)
    if radius <= 0.0 or len(crossings) <= 1:
        out = list(crossings)
        out.sort(key=crossing_sort_key)
        return out

    groups: dict[tuple[str, str, str, ReturnPathIssueKind], list[BoardReturnPathCrossing]] = (
        defaultdict(list)
    )
    for c in crossings:
        groups[(c.net, c.layer, c.ref_layer, c.kind)].append(c)

    merged: list[BoardReturnPathCrossing] = []
    for (_, _, _, kind), group in groups.items():
        n = len(group)
        if n == 1:
            merged.append(group[0])
            continue
        group_radius = min(radius, 0.5) if kind == ReturnPathIssueKind.LAYER_TRANSITION else radius

        parent = list(range(n))

        def _find(x: int, parent=parent) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def _union(x: int, y: int, parent=parent, find=_find) -> None:
            rx, ry = find(x), find(y)
            if rx != ry:
                parent[ry] = rx

        bboxes = [
            (
                min(c.start_mm[0], c.end_mm[0]) - group_radius,
                min(c.start_mm[1], c.end_mm[1]) - group_radius,
                max(c.start_mm[0], c.end_mm[0]) + group_radius,
                max(c.start_mm[1], c.end_mm[1]) + group_radius,
            )
            for c in group
        ]
        for i in range(n):
            ax0, ay0, ax1, ay1 = bboxes[i]
            ci = group[i]
            for j in range(i + 1, n):
                cj = group[j]
                bx0 = min(cj.start_mm[0], cj.end_mm[0])
                by0 = min(cj.start_mm[1], cj.end_mm[1])
                bx1 = max(cj.start_mm[0], cj.end_mm[0])
                by1 = max(cj.start_mm[1], cj.end_mm[1])
                if ax1 < bx0 or bx1 < ax0 or ay1 < by0 or by1 < ay0:
                    continue
                if (
                    _segment_distance_mm(ci.start_mm, ci.end_mm, cj.start_mm, cj.end_mm)
                    <= group_radius
                ):
                    _union(i, j)

        clusters: dict[int, list[BoardReturnPathCrossing]] = defaultdict(list)
        for i, c in enumerate(group):
            clusters[_find(i)].append(c)

        for cluster in clusters.values():
            if len(cluster) == 1:
                merged.append(cluster[0])
                continue
            cluster.sort(key=crossing_sort_key)
            primary = cluster[0]
            unique_members: list[BoardReturnPathCrossing] = []
            for m in cluster:
                if not any(_same_crossing_segment(m, u) for u in unique_members):
                    unique_members.append(m)
            total_merged = sum(m.merged_count for m in cluster)
            if primary.kind == ReturnPathIssueKind.LAYER_TRANSITION:
                merged_len = 0.0
            else:
                merged_len = round(math.fsum(m.length_mm for m in unique_members), 4)
            merged_sev = max(m.severity_score for m in cluster)
            note = (
                f"{primary.kind.value} ({merged_len:.3f} mm total) on {primary.layer} "
                f"over {'/'.join(primary.reference_layers_checked)} "
                f"(merged {total_merged} nearby triggers)."
                if primary.kind != ReturnPathIssueKind.LAYER_TRANSITION
                else f"{primary.note} (merged {total_merged} nearby triggers)"
            )
            merged.append(
                replace(
                    primary,
                    length_mm=merged_len,
                    severity_score=merged_sev,
                    merged_count=total_merged,
                    antipad_vias=tuple(sorted({v for c in cluster for v in c.antipad_vias})),
                    note=note,
                )
            )

    merged.sort(key=crossing_sort_key)
    return merged
