"""Geometric limits for through-via previews on the fixed return mesh."""

import numpy as np
import shapely as shp

from eprjphys.solvers.layout_copper import get_clean_board_polygons
from eprjphys.solvers.stitch_coverage import pad_shape


def trial_sites(board, mesh, net):
    """Return sparse cell IDs and free radii in micrometres, independent of UI rules."""
    layers = [layer.name for layer in board.copper_layers()]
    result = {
        "rules": board.design_rules.to_compact_dict() if board.design_rules else {},
        "sites": [],
    }
    if len(layers) < 2 or not {layers[0], layers[-1]} <= set(mesh.layer_names):
        return result
    ends = (layers[0], layers[-1])
    a, b = (mesh.layer_names.index(layer) for layer in ends)
    mask = mesh.active_mask[a] & mesh.active_mask[b] & mesh.copper_mask[a] & mesh.copper_mask[b]
    rows, cols = np.nonzero(mask)
    if not len(rows):
        return result
    points = shp.points(mesh.x_coords_mm[cols], mesh.y_coords_mm[rows])
    ids = np.flatnonzero(mask)

    clean_wkb = get_clean_board_polygons(board)

    def polygon(region):
        if clean_wkb is not None:
            raw_wkb = clean_wkb.get(id(region))
            if raw_wkb is not None:
                return shp.from_wkb(raw_wkb)
        holes = getattr(region, "holes_mm", ())
        poly = shp.Polygon(region.exterior_mm, holes)
        return poly if poly.is_valid else poly.buffer(0)

    copper = {layer: [] for layer in ends}
    obstacles = []
    for p in board.polygons:
        if len(p.exterior_mm) < 3:
            continue
        if p.net != net:
            obstacles.append(polygon(p))
        elif p.layer in copper:
            copper[p.layer].append(polygon(p))
    # Prefer actual filled polygons, which include voids, over raw pour boundaries.
    filled = {(p.layer, p.net) for p in board.polygons}
    for p in board.pours:
        if p.net != net and (p.layer, p.net) not in filled and len(p.exterior_mm) >= 3:
            obstacles.append(polygon(p))

    obs_traces = [t for t in board.traces if t.net != net]
    if obs_traces:
        lines = shp.linestrings([(t.start_mm, t.end_mm) for t in obs_traces])
        radii = np.asarray([max(float(t.width_mm), 0.0) * 0.5 for t in obs_traces], dtype=float)
        obstacles.extend(shp.buffer(lines, radii, quad_segs=12).tolist())
    for layer in ends:
        cu_traces = [t for t in board.traces if t.net == net and t.layer == layer]
        if cu_traces:
            lines = shp.linestrings([(t.start_mm, t.end_mm) for t in cu_traces])
            radii = np.asarray([max(float(t.width_mm), 0.0) * 0.5 for t in cu_traces], dtype=float)
            copper[layer].extend(shp.buffer(lines, radii, quad_segs=12).tolist())

    obstacles.extend(polygon(k) for k in board.keepouts if len(k.exterior_mm) >= 3)
    obstacles.extend(pad_shape(p) for p in board.pads if not p.is_placeholder)

    drill_pads = [p for p in board.pads if p.drill_mm > 0]
    if drill_pads:
        dpts = shp.points(
            [p.x_mm for p in drill_pads],
            [p.y_mm for p in drill_pads],
        )
        drad = np.asarray([float(p.drill_mm) * 0.5 for p in drill_pads], dtype=float)
        obstacles.extend(shp.buffer(dpts, drad, quad_segs=12).tolist())
    for p in board.pads:
        if len(p.drill_outline_mm) >= 3:
            poly = shp.Polygon(p.drill_outline_mm)
            obstacles.append(poly if poly.is_valid else poly.buffer(0))
    if board.vias:
        vpts = shp.points([v.x_mm for v in board.vias], [v.y_mm for v in board.vias])
        vrad = np.asarray(
            [max(float(v.pad_mm), float(v.drill_mm)) * 0.5 for v in board.vias], dtype=float
        )
        obstacles.extend(shp.buffer(vpts, vrad, quad_segs=12).tolist())

    def nearest_distances(tree, samples):
        # The nearest-neighbour search already computed exact GEOS distances.
        # Restore input order explicitly and avoid a second full-ring traversal.
        pairs, distances = tree.query_nearest(samples, all_matches=False, return_distance=True)
        out = np.full(len(samples), 1000.0)
        out[pairs[0]] = distances
        return out

    def inside_radius(shape):
        if shape.is_empty:
            return np.zeros(len(ids), dtype=float)
        shp.prepare(shape)
        inside = shp.contains(shape, points)
        out = np.zeros(len(ids), dtype=float)
        if np.any(inside):
            # Index consecutive runs of long rings. Each edge appears exactly
            # once, including the closing edge and every hole boundary.
            parts = shp.get_parts(shape.boundary)
            lengths = shp.get_num_coordinates(parts)
            pieces = list(parts[(lengths > 0) & (lengths <= 65)])
            for ring in parts[lengths > 65]:
                xy = shp.get_coordinates(ring)
                pieces.extend(shp.LineString(xy[k : k + 65]) for k in range(0, len(xy) - 1, 64))
            tree = shp.STRtree(pieces)
            if len(tree):
                in_pts = points[inside]
                out[inside] = nearest_distances(tree, in_pts)
            else:
                out[inside] = 1000.0
        return out

    radius = np.minimum(
        *(
            inside_radius(
                copper[layer][0] if len(copper[layer]) == 1 else shp.union_all(copper[layer])
            )
            for layer in ends
        )
    )
    edge = np.full(len(ids), 1000.0)
    if board.outline and len(board.outline.exterior_mm) >= 3:
        # Validate requested points before snapping, including concavities and cutouts.
        # Match the JSON disk cache on fresh solves as well as cache hits.
        result["outline_mm"] = {
            "exterior": [list(point) for point in board.outline.exterior_mm],
            "cutouts": [[list(point) for point in ring] for ring in board.outline.cutouts_mm],
        }
        out_poly = shp.Polygon(board.outline.exterior_mm, board.outline.cutouts_mm)
        edge = inside_radius(out_poly if out_poly.is_valid else out_poly.buffer(0))
    # Only query obstacle distances for cells that actually lie inside copper and board outline.
    alive = (radius > 0.0) & (edge > 0.0)
    obs_dist = np.zeros(len(ids), dtype=float)
    if np.any(alive):
        valid_obs = [g for g in obstacles if not g.is_empty]
        if not valid_obs:
            obs_dist[alive] = 1000.0
        else:
            tree = shp.STRtree(valid_obs)
            alive_pts = points[alive]
            obs_dist[alive] = nearest_distances(tree, alive_pts)
    data = np.column_stack(
        [ids, np.floor(radius * 1000), np.floor(obs_dist * 1000), np.floor(edge * 1000)]
    ).astype(int)
    result["sites"] = data[np.all(data[:, 1:] > 0, axis=1)].tolist()
    return result
