"""Verified single-hole repairs and unreserved geodesic seeds for joint synthesis."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np
import shapely as shp

from eprjphys.core.ir import BoardGeometry, Point2D, Via
from eprjphys.core.payload import crossing_sort_key, make_finding_id
from eprjphys.core.units import MIL_TO_MM
from eprjphys.patching.models import AdditivePatch
from eprjphys.patching.stitch_planner import _Placement, _return_distance, _snap
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.solvers.geodesic_2d import geodesic_distance_mm
from eprjphys.solvers.return_geometry import (
    BoardReturnPathCrossing,
    ReturnPathIssueKind,
    get_cached_return_via_audit,
)
from eprjphys.solvers.stitch_coverage import (
    ReturnTarget,
    measure_board_return_vias,
)


def _target_id(target: ReturnTarget) -> str:
    v, layers = target.via, target.connected_layers
    return make_finding_id(
        "return_path", v.net, f"{layers[0]}->{layers[-1]}", v.x_mm, v.y_mm, "layer_transition"
    )


@dataclass
class _Goal:
    via: Via
    crossing: BoardReturnPathCrossing | None
    refs: tuple[str, ...]
    path: Callable[[np.ndarray, tuple[float, float]], np.ndarray]


def _margin(place, point, net, radius):
    """Extra clearance to fixed obstacles, capped at the existing 0.25 mm margin."""
    best = radius + 0.25
    for idx in place.tree.query(point, predicate="dwithin", distance=best):
        shape, owner, _, hard = place.solids[idx]
        if hard or owner != net:
            best = min(best, point.distance(shape))
    return best - radius


_RING_ANGLES = np.arange(36, dtype=float) * (math.tau / 36.0)
_RING_COS = np.cos(_RING_ANGLES)
_RING_SIN = np.sin(_RING_ANGLES)


def _fast_return_sites(via: Via, distance: float, snap) -> list[Point2D]:
    s_lo = max(1, int((via.pad_mm / 2.0 + 0.35) / 0.05))
    s_hi = math.ceil((distance + via.drill_mm / 2.0 + 0.35) / 0.05) + 1
    if s_lo >= s_hi:
        return []
    radii = np.arange(s_lo, s_hi, dtype=float)[:, None] * 0.05
    xs = (via.x_mm + radii * _RING_COS[None, :]).ravel()
    ys = (via.y_mm + radii * _RING_SIN[None, :]).ravel()
    probe = snap(0.123456, 0.654321)
    # Detect standard 1-mil (MIL_TO_MM) grid snap for vectorized rounding
    expected_probe = (
        round(round(0.123456 / MIL_TO_MM) * MIL_TO_MM, 6),
        round(round(0.654321 / MIL_TO_MM) * MIL_TO_MM, 6),
    )
    if probe == expected_probe:
        sx = np.round(np.round(xs / MIL_TO_MM) * MIL_TO_MM, 6)
        sy = np.round(np.round(ys / MIL_TO_MM) * MIL_TO_MM, 6)
        sx[sx == 0.0] = 0.0
        sy[sy == 0.0] = 0.0
        return list(dict.fromkeys(zip(sx.tolist(), sy.tolist(), strict=True)))
    return list(dict.fromkeys(snap(x, y) for x, y in zip(xs.tolist(), ys.tolist(), strict=True)))


def _ranked_sites(
    place, net, goals, distance, size, border, snap, clear_fn=None, allowed_xy=None
):
    """Group by the exact set of independently resolved transitions at each site."""
    scene = place.scene
    limit = distance + scene.grid.pixel_mm
    fills = {layer: g for (n, layer), g in scene.fill.items() if n == net}
    if len(fills) < 2:
        return
    keys = list(goals)
    goal_list = list(goals.values())
    centers = shp.points([(g.via.x_mm, g.via.y_mm) for g in goal_list])
    tree = shp.STRtree(centers)
    reach = limit + (size[1] + max(g.via.drill_mm for g in goal_list)) / 2
    blocked_geoms = [shape for shape, owner, _, hard in place.solids if hard or owner != net]
    blocked_tree = shp.STRtree(blocked_geoms) if blocked_geoms else None
    radius = place.via_keepout_radius(size)

    # Pre-collect and deduplicate all candidate coordinates across all goals so
    # obstacle & multi-layer pour checks run ONCE per unique site instead of per goal.
    goal_site_lists = [_fast_return_sites(g.via, distance, snap) for g in goal_list]
    unique_xy = list(dict.fromkeys(xy for slist in goal_site_lists for xy in slist))
    if not unique_xy:
        return
    xy_to_uidx = {xy: idx for idx, xy in enumerate(unique_xy)}
    u_coords = np.asarray(unique_xy, dtype=float)
    u_points = shp.points(u_coords)
    if allowed_xy is not None:
        u_valid = np.asarray([xy in allowed_xy for xy in unique_xy], dtype=bool)
        if not u_valid.any():
            return
    else:
        u_valid = np.ones(len(unique_xy), dtype=bool)
    if border is not None:
        shp.prepare(border)
        v_b = np.flatnonzero(u_valid)
        u_valid[v_b[~shp.intersects(border, u_points[v_b])]] = False
    if blocked_tree is not None and u_valid.any():
        v_ids = np.flatnonzero(u_valid)
        v_pts = u_points[v_ids]
        # Bounding-box query first, then use PreparedPolygonIntersects on large polygons
        # (since GEOS dwithin does not use PreparedPolygon's R-tree index).
        vx, vy = u_coords[v_ids, 0], u_coords[v_ids, 1]
        q_boxes = shp.box(vx - radius, vy - radius, vx + radius, vy + radius)
        q_rows, q_obs = blocked_tree.query(q_boxes)
        if len(q_rows):
            obs_arr = np.asarray(blocked_geoms, dtype=object)[q_obs]
            pt_arr = v_pts[q_rows]
            obs_nc = shp.get_num_coordinates(obs_arr)
            big_m = obs_nc >= 64
            hit_mask = np.zeros(len(q_rows), dtype=bool)
            if (~big_m).any():
                sm_i = np.flatnonzero(~big_m)
                hit_mask[sm_i] = shp.dwithin(obs_arr[sm_i], pt_arr[sm_i], radius)
            if big_m.any():
                bg_i = np.flatnonzero(big_m)
                for uo in np.unique(q_obs[bg_i]).tolist():
                    shp.prepare(blocked_geoms[uo])
                u_qr, inv_qr = np.unique(q_rows[bg_i], return_inverse=True)
                inner_r = max(0.0, radius * 0.980785 - 1e-7)
                in_disks = shp.buffer(v_pts[u_qr], inner_r, quad_segs=4)[inv_qr]
                sure_b = np.asarray(shp.intersects(obs_arr[bg_i], in_disks), dtype=bool)
                if sure_b.any():
                    hit_mask[bg_i[sure_b]] = True
                rem_b = bg_i[~sure_b]
                if len(rem_b):
                    u_qr2, inv_qr2 = np.unique(q_rows[rem_b], return_inverse=True)
                    out_disks = shp.buffer(v_pts[u_qr2], radius + 1e-6, quad_segs=4)[inv_qr2]
                    cand_b = np.asarray(shp.intersects(obs_arr[rem_b], out_disks), dtype=bool)
                    if cand_b.any():
                        chk_b = rem_b[cand_b]
                        hit_mask[chk_b] = shp.dwithin(obs_arr[chk_b], pt_arr[chk_b], radius)
            if hit_mask.any():
                u_valid[v_ids[np.unique(q_rows[hit_mask])]] = False
    if not u_valid.any():
        return

    v_ids = np.flatnonzero(u_valid)
    v_pts = u_points[v_ids]
    u_hits = {}
    layer_count = np.zeros(len(v_ids), dtype=np.int32)
    for layer, g in fills.items():
        shp.prepare(g)
        sub_hit = shp.intersects(g, v_pts)
        full_m = np.zeros(len(unique_xy), dtype=bool)
        full_m[v_ids] = sub_hit
        u_hits[layer] = full_m
        layer_count += sub_hit
    u_valid[v_ids[layer_count < 2]] = False
    if not u_valid.any():
        return
    if clear_fn is not None:
        surviving = np.flatnonzero(u_valid).tolist()
        for uid in surviving:
            if not clear_fn(net, unique_xy[uid]):
                u_valid[uid] = False
        if not u_valid.any():
            return

    final_v_ids = np.flatnonzero(u_valid)
    final_v_pts = u_points[final_v_ids]
    final_v_coords = u_coords[final_v_ids]
    goal_u_dist: dict[int, np.ndarray | None] = {}

    def _goal_dist_array(j_idx: int) -> np.ndarray | None:
        if j_idx in goal_u_dist:
            return goal_u_dist[j_idx]
        other = goals[keys[j_idx]]
        sub_mask = shp.dwithin(centers[j_idx], final_v_pts, reach)
        for layer in other.refs:
            sub_mask &= u_hits[layer][final_v_ids]
        if not sub_mask.any():
            goal_u_dist[j_idx] = None
            return None
        arr = np.full(len(unique_xy), np.inf)
        arr[final_v_ids[sub_mask]] = other.path(final_v_coords[sub_mask], size)
        goal_u_dist[j_idx] = arr
        return arr

    for i, sites_list in enumerate(goal_site_lists):
        if not sites_list:
            continue
        u_idx = np.asarray([xy_to_uidx[xy] for xy in sites_list], dtype=np.intp)
        if not u_valid[u_idx].any():
            continue
        coords = u_coords[u_idx]
        points = u_points[u_idx]
        nearby = tree.query(centers[i], predicate="dwithin", distance=2 * reach)
        paths = {}
        for j in sorted(nearby):
            g_arr = _goal_dist_array(int(j))
            if g_arr is None:
                continue
            sub_path = g_arr[u_idx]
            if np.isfinite(sub_path).any():
                paths[keys[int(j)]] = sub_path
        if not paths:
            continue
        values = np.stack(list(paths.values()))
        served = values <= limit
        worst = np.where(served, values, 0.0).max(axis=0)
        indexes = np.flatnonzero(served.any(axis=0))
        for j in indexes[np.argsort(worst[indexes], kind="stable")]:
            ids = tuple(key for key, ok in zip(paths, served[:, j], strict=True) if ok)
            yield ids, worst[j], (float(coords[j, 0]), float(coords[j, 1])), points[j]


def iter_joint_return_sites(scene, net, *, distance=1.5):
    """Expose alternatives *before* reserving holes in the legacy placement plan.

    The geodesic serves only as an eligibility test here. The electrical optimizer
    can select two different sites for the same set of unserved layer transitions.
    """
    if net not in scene.multilayer or net not in scene.grounds:
        return
    audit = measure_board_return_vias(scene.board, scene=scene, target_distance_mm=distance)
    goals = {}
    for target in audit.unserved:
        refs = {(e.ground_net, e.ref_layer) for e in target.ends}
        if not refs or any(n != net or (n, layer) not in scene.fill for n, layer in refs):
            continue
        missing = sorted({(net, e.ref_layer) for e in target.ends if not e.served})
        goals[_target_id(target)] = _Goal(
            target.via, None, tuple(sorted(layer for _, layer in refs)),
            _return_distance(scene, target.via, missing, distance),
        )
    if not goals:
        return
    place = _Placement(scene, "return")
    size = place.sizes[0]
    seen = set()
    for _, _, xy, _ in _ranked_sites(place, net, goals, distance, size, None, _snap):
        if xy not in seen and place.clear(net, xy, size):
            seen.add(xy)
            yield dict(net=net, x_mm=xy[0], y_mm=xy[1], pad_mm=size[0], drill_mm=size[1])


def _verify_return_trial(
    board: BoardGeometry,
    patches: Sequence[AdditivePatch],
    audit: Any,
    resolved: set[str],
    distance: float,
    size: tuple[float, float],
) -> bool:
    """Verify patched return vias locally using the exact forward geodesic rule."""
    scene = audit.scene
    shell = replace(
        board,
        traces=[],
        polygons=[],
        pads=[],
        components=[],
        keepouts=[],
        pours=[],
    )
    patched_shell, summary = apply_patches_to_geometry(shell, patches)
    if summary.skipped_patches:
        return False
    added_vias = patched_shell.vias[len(board.vias) :]
    if not added_vias or any(v.net not in scene.grounds for v in added_vias):
        return False

    valid_added = [
        v
        for v in added_vias
        if v.drill_mm > 0 and v.pad_mm >= v.drill_mm and v.plating_m > 0
    ]
    trial_holes = [*scene.holes, *valid_added]
    trial_connected = {
        v: (scene.connected[v] if v in scene.connected else scene._ends(v))
        for v in valid_added
    }

    patch_pts = [(float(p.params["x_mm"]), float(p.params["y_mm"])) for p in patches]
    check_r = 2.0 * distance + size[0] + 2.0
    check_r2 = check_r * check_r
    unserved_before = {_target_id(t) for t in audit.unserved}

    targets_to_check: list[tuple[str, ReturnTarget]] = [
        (tid, t)
        for t in audit.targets
        if not t.exempt and (tid := _target_id(t)) in resolved
    ]
    _ = (patch_pts, check_r2, unserved_before)

    if not targets_to_check:
        return False

    grid = scene.grid
    px = grid.pixel_mm
    max_gnd_pad = max(
        (v.pad_mm for v in trial_holes if v.net in scene.grounds),
        default=max(size[0], 1.0),
    )
    gnd_vias_by_net: dict[str, list[Via]] = defaultdict(list)
    for v in trial_holes:
        if v.net in scene.grounds:
            gnd_vias_by_net[v.net].append(v)

    seed_cache: dict[tuple[int, str, str], tuple[np.ndarray, np.ndarray] | None] = {}
    via_obj_keepalive: list[Via] = []

    def _via_seed(v: Via, key: tuple[str, str]) -> tuple[np.ndarray, np.ndarray] | None:
        ckey = (id(v), key[0], key[1])
        if ckey in seed_cache:
            return seed_cache[ckey]
        via_obj_keepalive.append(v)
        v_conn = scene.connected[v] if v in scene.connected else trial_connected.get(v, ())
        if key[1] not in v_conn:
            seed_cache[ckey] = None
            return None
        if not shp.dwithin(scene.fill[key], shp.Point(v.x_mm, v.y_mm), v.pad_mm / 2 + 1e-9):
            seed_cache[ckey] = None
            return None
        res = scene.entries(key, v, source=True)
        seed_cache[ckey] = res if len(res[0]) > 0 else None
        return seed_cache[ckey]

    served_after: set[str] = set()
    limit_tol = distance + px
    for tid, t in targets_to_check:
        if not t.ends:
            t_served = False
        else:
            t_served = True
            vx, vy = t.via.x_mm, t.via.y_mm
            win_r = distance + t.via.pad_mm / 2.0 + max_gnd_pad + max(1.0, 4.0 * px)
            sl = grid.window(vx, vy, win_r)
            r0, r1 = sl[0].start, sl[0].stop
            c0, c1 = sl[1].start, sl[1].stop
            search_r = win_r + max_gnd_pad + 3.0 * px
            search_r2 = search_r * search_r
            for end in t.ends:
                if end.served:
                    continue
                key = (end.ground_net, end.ref_layer)
                if key not in scene.fill or key[0] is None or key[1] is None:
                    t_served = False
                    break
                rc, cost = scene.entries(key, t.via)
                if len(rc) == 0:
                    t_served = False
                    break
                seed_rcs: list[np.ndarray] = []
                seed_costs: list[np.ndarray] = []
                for gv in gnd_vias_by_net.get(key[0], ()):
                    if (gv.x_mm - vx) ** 2 + (gv.y_mm - vy) ** 2 > search_r2:
                        continue
                    seed = _via_seed(gv, key)
                    if seed is None:
                        continue
                    s_rc, s_cost = seed
                    in_win = (
                        (s_rc[:, 0] >= r0)
                        & (s_rc[:, 0] < r1)
                        & (s_rc[:, 1] >= c0)
                        & (s_rc[:, 1] < c1)
                    )
                    if in_win.any():
                        seed_rcs.append(s_rc[in_win] - [r0, c0])
                        seed_costs.append(s_cost[in_win])
                if not seed_rcs:
                    t_served = False
                    break
                d_win = geodesic_distance_mm(
                    scene.mask(key)[sl],
                    np.vstack(seed_rcs),
                    px,
                    initial_offsets=np.concatenate(seed_costs),
                    limit_mm=distance + 2.0 * px,
                )
                d_end = float(
                    np.min(d_win[rc[:, 0] - r0, rc[:, 1] - c0] + cost, initial=np.inf)
                )
                if d_end > limit_tol:
                    t_served = False
                    break
        if not t_served and tid not in unserved_before:
            return False
        if t_served:
            served_after.add(tid)

    return resolved <= served_after


def plan_verified_returns(
    board: BoardGeometry,
    crossings: Sequence[BoardReturnPathCrossing],
    *,
    size: tuple[float, float],
    clearance: float,
    edge: float,
    snap: Callable[[float, float], Point2D],
    clear: Callable[[str, Point2D], bool],
    max_count: int,
    via_audit: Any = None,
) -> list[AdditivePatch]:
    # A barrel cannot change the trace/pour footprint tested by split and void
    # checks. Their independent AC trials belong to the ground-return study.
    requested = {
        c.finding_id: c for c in crossings if c.kind == ReturnPathIssueKind.LAYER_TRANSITION
    }
    if not requested or max_count <= 0:
        return []
    nets = {c.net for c in requested.values()}
    # One scan has one limit. Never apply a looser rule to a mixed external input.
    distance = min(c.max_transition_via_dist_mm for c in requested.values())
    if via_audit is None:
        via_audit = get_cached_return_via_audit(board)
    can_reuse = (
        via_audit is not None
        and getattr(via_audit, "scene", None) is not None
        and via_audit.scene.board is board
        and math.isclose(
            float(via_audit.target_distance_mm), float(distance), rel_tol=0.0, abs_tol=1e-9
        )
        and requested.keys() <= {_target_id(t) for t in via_audit.targets if not t.exempt}
    )
    audit = (
        via_audit
        if can_reuse
        else measure_board_return_vias(
            board, nets=nets, target_distance_mm=distance, assume_unconnected_span=True
        )
    )
    scene = audit.scene
    if scene.warnings:
        return []
    eligible: list[
        tuple[ReturnTarget, str, BoardReturnPathCrossing, set[tuple[str | None, str | None]]]
    ] = []
    for target in audit.unserved:
        key = _target_id(target)
        c = requested.get(key)
        if c is None or c.stitching_net not in scene.multilayer:
            continue
        refs = {(e.ground_net, e.ref_layer) for e in target.ends}
        if any(n != c.stitching_net or (n, layer) not in scene.fill for n, layer in refs):
            continue
        eligible.append((target, key, c, refs))
    if not eligible:
        return []

    goal_cap = max(max_count * 8, 40)
    if len(audit.unserved) > goal_cap and len(eligible) > goal_cap:
        eligible.sort(key=lambda item: crossing_sort_key(item[2]))
        eligible = eligible[:goal_cap]

    pre_checked_clear: dict[tuple[str, Point2D], bool] = {}

    def _memo_clear(net_name: str, xy_pt: Point2D) -> bool:
        ck = (net_name, xy_pt)
        res = pre_checked_clear.get(ck)
        if res is None:
            res = bool(clear(net_name, xy_pt))
            pre_checked_clear[ck] = res
        return res

    # Restrict _Placement obstacle buffering to primitives near candidate sites that survive
    # fast vectorized hole & foreign-trace bbox/distance culling on large boards.
    place_scene = scene
    allowed_xy: set[Point2D] | None = None
    if len(board.traces) + len(board.pads) > 4000:
        import copy as _copy

        hole_clr = (
            float(getattr(board.design_rules, "hole_clearance_mm", None) or 0.0)
            if board.design_rules is not None
            else 0.0
        )
        pad_clr_r = size[0] * 0.5 + clearance
        keep_r = max(pad_clr_r, size[1] * 0.5 + hole_clr)
        all_sites = list(
            dict.fromkeys(
                xy_s
                for target, *_ in eligible
                for xy_s in _fast_return_sites(target.via, distance, snap)
            )
        )
        if not all_sites:
            return []
        s_arr = np.asarray(all_sites, dtype=float)
        s_alive = np.ones(len(all_sites), dtype=bool)
        if scene.outline is not None:
            obx0, oby0, obx1, oby1 = scene.outline.bounds
            s_alive &= (
                (s_arr[:, 0] >= obx0)
                & (s_arr[:, 0] <= obx1)
                & (s_arr[:, 1] >= oby0)
                & (s_arr[:, 1] <= oby1)
            )

        hx = np.asarray([vh.x_mm for vh in scene.holes], dtype=float) if scene.holes else None
        hy = np.asarray([vh.y_mm for vh in scene.holes], dtype=float) if scene.holes else None
        hr = (
            np.asarray([vh.pad_mm * 0.5 for vh in scene.holes], dtype=float)
            if scene.holes
            else None
        )
        if scene.holes and s_alive.any():
            safe_kr = keep_r * 0.99 - 1.0e-5
            h_excl = hr + safe_kr
            htree = shp.STRtree(shp.box(hx - h_excl, hy - h_excl, hx + h_excl, hy + h_excl))
            al_idx = np.flatnonzero(s_alive)
            q_s, q_h = htree.query(shp.points(s_arr[al_idx]))
            if len(q_s):
                si_g = al_idx[q_s]
                dx_h = s_arr[si_g, 0] - hx[q_h]
                dy_h = s_arr[si_g, 1] - hy[q_h]
                lim_h = h_excl[q_h]
                dead_h = (dx_h * dx_h + dy_h * dy_h) < (lim_h * lim_h)
                if dead_h.any():
                    s_alive[np.unique(si_g[dead_h])] = False

        stitch_nets = {c.stitching_net for _, _, c, _ in eligible}
        only_net = next(iter(stitch_nets)) if len(stitch_nets) == 1 else None
        cand_traces = (
            [tr for tr in board.traces if tr.net != only_net]
            if only_net is not None
            else list(board.traces)
        )
        t_lo = t_hi = None
        if cand_traces:
            t_ends = np.asarray([(tr.start_mm, tr.end_mm) for tr in cand_traces], dtype=float)
            t_hw = np.asarray([tr.width_mm * 0.5 for tr in cand_traces], dtype=float)
            t_lo = np.minimum(t_ends[:, 0], t_ends[:, 1]) - t_hw[:, None]
            t_hi = np.maximum(t_ends[:, 0], t_ends[:, 1]) + t_hw[:, None]
            # Fast NumPy bbox pre-cull around the <=40 goal via centers before building GEOS boxes.
            goal_r = (
                distance
                + max(t_g.via.drill_mm for t_g, *_ in eligible) * 0.5
                + 0.40
                + keep_r
                + 0.28
            )
            near_goal = np.zeros(len(cand_traces), dtype=bool)
            for t_g, *_ in eligible:
                gx, gy = t_g.via.x_mm, t_g.via.y_mm
                near_goal |= (
                    (t_hi[:, 0] >= gx - goal_r)
                    & (t_lo[:, 0] <= gx + goal_r)
                    & (t_hi[:, 1] >= gy - goal_r)
                    & (t_lo[:, 1] <= gy + goal_r)
                )
            if not near_goal.all():
                keep_ti = np.flatnonzero(near_goal)
                cand_traces = [cand_traces[k] for k in keep_ti.tolist()]
                t_ends = t_ends[keep_ti]
                t_hw = t_hw[keep_ti]
                t_lo = t_lo[keep_ti]
                t_hi = t_hi[keep_ti]
            if cand_traces and only_net is not None and s_alive.any():
                safe_pr = pad_clr_r * 0.99 - 1.0e-5
                ttree = shp.STRtree(
                    shp.box(
                        t_lo[:, 0] - safe_pr,
                        t_lo[:, 1] - safe_pr,
                        t_hi[:, 0] + safe_pr,
                        t_hi[:, 1] + safe_pr,
                    )
                )
                al_idx = np.flatnonzero(s_alive)
                al_pts = shp.points(s_arr[al_idx])
                q_s, q_t = ttree.query(al_pts)
                if len(q_s):
                    u_qt, inv_qt = np.unique(q_t, return_inverse=True)
                    hit_segs = shp.linestrings(t_ends[u_qt])
                    dists = shp.distance(hit_segs[inv_qt], al_pts[q_s])
                    dead_t = dists < (t_hw[q_t] + safe_pr)
                    if dead_t.any():
                        s_alive[np.unique(al_idx[q_s[dead_t]])] = False

        if not s_alive.any():
            return []
        al_indices = np.flatnonzero(s_alive).tolist()
        allowed_xy = {all_sites[idx_a] for idx_a in al_indices}
        surv_xy = s_arr[s_alive]
        site_reach = keep_r + 0.26
        stree = shp.STRtree(
            shp.box(
                surv_xy[:, 0] - site_reach,
                surv_xy[:, 1] - site_reach,
                surv_xy[:, 0] + site_reach,
                surv_xy[:, 1] + site_reach,
            )
        )

        if cand_traces and t_lo is not None and t_hi is not None:
            t_q, _ = stree.query(shp.box(t_lo[:, 0], t_lo[:, 1], t_hi[:, 0], t_hi[:, 1]))
            local_traces = [cand_traces[i] for i in np.unique(t_q).tolist()]
        else:
            local_traces = []

        if board.pads:
            goal_r_p = (
                distance
                + max(t_g.via.drill_mm for t_g, *_ in eligible) * 0.5
                + 0.40
                + site_reach
            )
            px_all = np.asarray([pd.x_mm for pd in board.pads], dtype=float)
            py_all = np.asarray([pd.y_mm for pd in board.pads], dtype=float)
            pr_all = np.asarray(
                [
                    max(pd.width_mm, pd.height_mm) * 0.5 if not pd.copper_polygons else 5.0
                    for pd in board.pads
                ],
                dtype=float,
            )
            near_p = np.zeros(len(board.pads), dtype=bool)
            for t_g, *_ in eligible:
                gx, gy = t_g.via.x_mm, t_g.via.y_mm
                lim_p = goal_r_p + pr_all
                near_p |= (np.abs(px_all - gx) <= lim_p) & (np.abs(py_all - gy) <= lim_p)
            cand_pad_ids = np.flatnonzero(near_p).tolist()
            if cand_pad_ids:
                p_b = []
                for idx_pd in cand_pad_ids:
                    pd = board.pads[idx_pd]
                    if not pd.copper_polygons:
                        hw = pd.width_mm * 0.5
                        hh = pd.height_mm * 0.5
                        p_b.append((pd.x_mm - hw, pd.y_mm - hh, pd.x_mm + hw, pd.y_mm + hh))
                    else:
                        xs = [pt[0] for sub in pd.copper_polygons for pt in sub.exterior_mm]
                        ys = [pt[1] for sub in pd.copper_polygons for pt in sub.exterior_mm]
                        if xs:
                            p_b.append((min(xs), min(ys), max(xs), max(ys)))
                        else:
                            p_b.append((pd.x_mm, pd.y_mm, pd.x_mm, pd.y_mm))
                pb_arr = np.asarray(p_b, dtype=float)
                p_q, _ = stree.query(
                    shp.box(pb_arr[:, 0], pb_arr[:, 1], pb_arr[:, 2], pb_arr[:, 3])
                )
                local_pads = [board.pads[cand_pad_ids[i]] for i in np.unique(p_q).tolist()]
            else:
                local_pads = []
        else:
            local_pads = []

        if scene.holes and hx is not None and hy is not None and hr is not None:
            goal_r_h = (
                distance
                + max(t_g.via.drill_mm for t_g, *_ in eligible) * 0.5
                + 0.40
                + site_reach
            )
            near_h = np.zeros(len(scene.holes), dtype=bool)
            for t_g, *_ in eligible:
                gx, gy = t_g.via.x_mm, t_g.via.y_mm
                lim_h_g = goal_r_h + hr
                near_h |= (np.abs(hx - gx) <= lim_h_g) & (np.abs(hy - gy) <= lim_h_g)
            cand_h_ids = np.flatnonzero(near_h)
            if len(cand_h_ids):
                shx, shy, shr = hx[cand_h_ids], hy[cand_h_ids], hr[cand_h_ids]
                h_q, _ = stree.query(shp.box(shx - shr, shy - shr, shx + shr, shy + shr))
                local_holes = [
                    scene.holes[int(cand_h_ids[i])] for i in np.unique(h_q).tolist()
                ]
            else:
                local_holes = []
        else:
            local_holes = []

        local_fill = {
            k_f: g_f
            for k_f, g_f in scene.fill.items()
            if k_f[0] in stitch_nets
            or (not g_f.is_empty and len(stree.query(shp.box(*g_f.bounds))) > 0)
        }
        place_scene = _copy.copy(scene)
        place_scene.board = replace(board, traces=local_traces, pads=local_pads)
        place_scene.holes = local_holes
        place_scene.fill = local_fill

    place = _Placement(place_scene, "return", clearance_mm=clearance)
    radius = place.via_keepout_radius(size)
    border = scene.outline.buffer(-(size[0] / 2 + edge)) if scene.outline is not None else None

    def _lazy_return_distance(sc, via_obj, missing_refs, dist_mm):
        solver = None

        def _eval(coords_arr, via_size):
            nonlocal solver
            if solver is None:
                solver = _return_distance(sc, via_obj, missing_refs, dist_mm)
            return solver(coords_arr, via_size)

        return _eval

    groups: dict[str, dict[str, _Goal]] = defaultdict(dict)
    for target, key, c, refs in eligible:
        missing = sorted({(e.ground_net, e.ref_layer) for e in target.ends if not e.served})
        groups[c.stitching_net][key] = _Goal(
            target.via,
            c,
            tuple(sorted(layer for _, layer in refs if layer is not None)),
            _lazy_return_distance(scene, target.via, missing, distance),
        )

    # Each local field is solved once on demand when free sites exist nearby.
    # Defer expensive inner-plane neck splitting checks (`place.clear`) until a site
    # reaches the head of the greedy priority queue (`<= max_count` winners).
    cands_by_covered: dict[tuple[str, ...], list[tuple[float, float, Point2D, str]]] = defaultdict(
        list
    )
    margin_cache: dict[tuple[str, Point2D], float] = {}
    for net, goals in groups.items():
        for covered, worst, xy, pt in _ranked_sites(
            place,
            net,
            goals,
            distance,
            size,
            border,
            snap,
            clear_fn=None,
            allowed_xy=allowed_xy,
        ):
            mkey = (net, xy)
            neg_m = margin_cache.get(mkey)
            if neg_m is None:
                neg_m = -_margin(place, pt, net, radius)
                margin_cache[mkey] = neg_m
            cands_by_covered[covered].append((float(worst), neg_m, xy, net))

    for clist in cands_by_covered.values():
        clist.sort()

    # Prefer the largest marginal coverage. Recheck spacing against earlier
    # winners, and assign each finding to just one independently effective hole.
    resolved: set[str] = set()
    patches = []
    dead_base_sites: set[tuple[str, Point2D]] = set()
    while cands_by_covered and len(patches) < max_count:
        covered = min(
            cands_by_covered,
            key=lambda ids: (-len(set(ids) - resolved), cands_by_covered[ids][0], ids),
        )
        ids = sorted(set(covered) - resolved)
        if not ids:
            break
        _, _, xy, net = cands_by_covered[covered][0]
        if (
            (net, xy) in dead_base_sites
            or not _memo_clear(net, xy)
            or not place.clear(net, xy, size)
        ):
            if not patches:
                dead_base_sites.add((net, xy))
            cands_by_covered[covered].pop(0)
            if not cands_by_covered[covered]:
                del cands_by_covered[covered]
            continue
        del cands_by_covered[covered]
        c = groups[net][ids[0]].crossing
        assert c is not None
        place.add(
            net,
            xy,
            size,
            signal_net=c.net,
            crossing_kind=c.kind.value,
            stitch_role="return_via",
            dual_layer_copper=True,
            resolved_finding_ids=ids,
        )
        patches.append(
            replace(
                place.plan.patches[-1],
                patch_id=f"p_svia_{len(patches) + 1:02d}",
                layer=c.ref_layer,
                fallback_advice="",
            )
        )
        resolved.update(ids)

    if not patches:
        return []
    # Only GND barrels change: the reference polygons and signal traces are
    # immutable. Replay the actual batch once using the detector's forward solve.
    return (
        patches
        if _verify_return_trial(board, patches, audit, resolved, distance, size)
        else []
    )
