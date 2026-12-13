"""Verified single-hole repairs and unreserved geodesic seeds for joint synthesis."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

import numpy as np
import shapely as shp

from eprjphys.core.ir import BoardGeometry, Point2D, Via
from eprjphys.core.payload import make_finding_id
from eprjphys.patching.models import AdditivePatch
from eprjphys.patching.stitch_planner import _Placement, _return_distance, _return_sites, _snap
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.solvers.return_geometry import BoardReturnPathCrossing, ReturnPathIssueKind
from eprjphys.solvers.stitch_coverage import ReturnTarget, measure_board_return_vias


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


def _ranked_sites(place, net, goals, distance, size, border, snap):
    """Group by the exact set of independently resolved transitions at each site."""
    scene = place.scene
    limit = distance + scene.grid.pixel_mm
    fills = {layer: g for (n, layer), g in scene.fill.items() if n == net}
    keys = list(goals)
    centers = shp.points([(g.via.x_mm, g.via.y_mm) for g in goals.values()])
    tree = shp.STRtree(centers)
    reach = limit + (size[1] + max(g.via.drill_mm for g in goals.values())) / 2
    blocked = np.array([hard or owner != net for _, owner, _, hard in place.solids], dtype=bool)
    radius = place.via_keepout_radius(size)
    for i, goal in enumerate(goals.values()):
        nearby = tree.query(centers[i], predicate="dwithin", distance=2 * reach)
        sites = dict.fromkeys(xy for xy, _ in _return_sites(goal.via, distance, [size], snap))
        if not sites:
            continue
        coords = np.asarray(list(sites))
        points = shp.points(coords)
        # Distinct layers of actual filled copper, never zone outlines.
        hits = {layer: shp.intersects(g, points) for layer, g in fills.items()}
        valid = np.sum(list(hits.values()), axis=0) >= 2
        if border is not None:
            valid &= shp.intersects(border, points)
        # Cull fixed obstructions in one spatial query, including large keepouts.
        # Final checks still account for other selected holes and foreign pours.
        rows, obstacles = place.tree.query(points, predicate="dwithin", distance=radius)
        valid[rows[blocked[obstacles]]] = False
        if not valid.any():
            continue
        paths = {}
        for j in sorted(nearby):
            key = keys[j]
            other = goals[key]
            mask = valid & shp.dwithin(centers[j], points, reach)
            for layer in other.refs:
                mask &= hits[layer]
            if mask.any():
                path = np.full(len(points), np.inf)
                path[mask] = other.path(coords[mask], size)
                paths[key] = path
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
    audit = measure_board_return_vias(
        board, nets=nets, target_distance_mm=distance, assume_unconnected_span=True
    )
    scene = audit.scene
    if scene.warnings:
        return []
    place = _Placement(scene, "return", clearance_mm=clearance)
    radius = place.via_keepout_radius(size)
    border = scene.outline.buffer(-(size[0] / 2 + edge)) if scene.outline is not None else None
    groups: dict[str, dict[str, _Goal]] = defaultdict(dict)
    for target in audit.unserved:
        key = _target_id(target)
        c = requested.get(key)
        if c is None or c.stitching_net not in scene.multilayer:
            continue
        refs = {(e.ground_net, e.ref_layer) for e in target.ends}
        if any(n != c.stitching_net or (n, layer) not in scene.fill for n, layer in refs):
            continue
        missing = sorted({(e.ground_net, e.ref_layer) for e in target.ends if not e.served})
        groups[c.stitching_net][key] = _Goal(
            target.via,
            c,
            tuple(sorted(layer for _, layer in refs)),
            _return_distance(scene, target.via, missing, distance),
        )

    # Each local field is solved once. By reciprocity its value at a candidate
    # annulus is the single-via trial, independent of all other proposed holes.
    best = {}
    for net, goals in groups.items():
        for covered, worst, xy, pt in _ranked_sites(
            place, net, goals, distance, size, border, snap
        ):
            if covered in best and best[covered][0] < worst:
                continue
            if not place.clear(net, xy, size) or not clear(net, xy):
                continue
            score = (worst, -_margin(place, pt, net, radius), xy, net)
            if covered not in best or score < best[covered]:
                best[covered] = score

    # Prefer the largest marginal coverage. Recheck spacing against earlier
    # winners, and assign each finding to just one independently effective hole.
    resolved: set[str] = set()
    patches = []
    while best and len(patches) < max_count:
        covered = min(best, key=lambda ids: (-len(set(ids) - resolved), best[ids], ids))
        _, _, xy, net = best.pop(covered)
        ids = sorted(set(covered) - resolved)
        if not ids:
            break
        if not place.clear(net, xy, size):
            continue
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
    trial, summary = apply_patches_to_geometry(board, patches)
    if summary.skipped_patches:
        return []
    after = measure_board_return_vias(
        trial, nets=nets, target_distance_mm=distance, assume_unconnected_span=True
    )
    if {_target_id(t) for t in after.unserved} - {_target_id(t) for t in audit.unserved}:
        return []
    served = {_target_id(t) for t in after.targets if t.served}
    return patches if resolved <= served else []
