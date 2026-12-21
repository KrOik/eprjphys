"""Geometric limits for through-via previews on the fixed return mesh."""

import numpy as np
import shapely as shp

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

    def polygon(region):
        return shp.Polygon(region.exterior_mm, getattr(region, "holes_mm", ())).buffer(0)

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
    for t in board.traces:
        if t.net != net or t.layer in copper:
            target = obstacles if t.net != net else copper[t.layer]
            target.append(
                shp.LineString([t.start_mm, t.end_mm]).buffer(t.width_mm / 2, quad_segs=32)
            )
    obstacles.extend(polygon(k) for k in board.keepouts if len(k.exterior_mm) >= 3)
    obstacles.extend(pad_shape(p) for p in board.pads if not p.is_placeholder)
    for p in board.pads:
        if p.drill_mm > 0:
            obstacles.append(shp.Point(p.x_mm, p.y_mm).buffer(p.drill_mm / 2, quad_segs=32))
        if len(p.drill_outline_mm) >= 3:
            obstacles.append(shp.Polygon(p.drill_outline_mm).buffer(0))
    obstacles.extend(
        shp.Point(v.x_mm, v.y_mm).buffer(max(v.pad_mm, v.drill_mm) / 2, quad_segs=32)
        for v in board.vias
    )

    def distance(shapes):
        tree = shp.STRtree([g for g in shapes if not g.is_empty])
        if not len(tree):
            return np.full(len(ids), 1000.0)
        return shp.distance(points, tree.geometries.take(tree.nearest(points)))

    def inside_radius(shape):
        shp.prepare(shape)
        return np.where(shp.contains(shape, points), distance(shp.get_parts(shape.boundary)), 0)

    radius = np.minimum(*(inside_radius(shp.union_all(copper[layer])) for layer in ends))
    edge = np.full(len(ids), 1000.0)
    if board.outline and len(board.outline.exterior_mm) >= 3:
        edge = inside_radius(
            shp.Polygon(board.outline.exterior_mm, board.outline.cutouts_mm).buffer(0)
        )
    data = np.column_stack(
        [ids, np.floor(radius * 1000), np.floor(distance(obstacles) * 1000), np.floor(edge * 1000)]
    ).astype(int)
    result["sites"] = data[np.all(data[:, 1:] > 0, axis=1)].tolist()
    return result
