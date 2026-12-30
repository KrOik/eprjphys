"""Optional graded P1 copper sheets and via barrels with a shared port interface."""

from types import SimpleNamespace

import numpy as np
import shapely
from scipy.sparse import block_diag, coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import splu
from scipy.spatial import Delaunay, cKDTree

from eprjphys.core.units import CU_ALPHA_20C

from .analytical import copper_resistivity
from .mesh_25d import build_board_layer_specs
from .mesh_geometry import (
    to_polygon_geom,
    trace_to_polygon,
)


def triangulate(geom, spacing, vias=(), grading=3):
    from skfem import Basis, ElementTriP1, MeshTri, asm
    from skfem.models.poisson import laplace

    if not 1 <= grading <= 16:
        raise ValueError("via_grading must be 1..16")
    geom = shapely.make_valid(geom)
    # Keep the copper annulus while removing the drilled bore. The same
    # perimeter is used for vertical current injection on both sheets.
    if vias:
        drills = [
            shapely.Point(v.x_mm, v.y_mm).buffer(v.drill_mm / 2, quad_segs=8)
            for v in vias
            if v.drill_mm > 0 and not v.fill_sigma_s_per_m
        ]
        geom = geom.difference(shapely.union_all(drills))
    if geom.is_empty:
        raise ValueError("No copper remains around the drill")
    geom = shapely.set_precision(geom, 1e-8)
    x, y, u, v = geom.bounds
    if (u - x) * (v - y) / spacing**2 > 500000:
        raise ValueError("P1 mesh too large")
    xx, yy = np.mgrid[x:u:spacing, y:v:spacing]
    pts = [np.column_stack([xx.ravel(), yy.ravel()])]
    for via in vias:
        for d in np.geomspace(
            max(0.01, via.drill_mm * 0.5), max(spacing, via.pad_mm), int(grading) + 1
        ):
            t = np.linspace(
                0, 2 * np.pi, max(12, int(2 * np.pi * d * grading / spacing)), endpoint=False
            )
            pts.append(np.column_stack([via.x_mm + d * np.cos(t), via.y_mm + d * np.sin(t)]))
    interior = np.vstack(pts)
    interior = interior[shapely.contains_xy(geom, *interior.T)]
    # A morphological opening flags narrow copper bridges and acute corners.
    necks = geom.difference(geom.buffer(-0.55 * spacing).buffer(0.55 * spacing))
    if not necks.is_empty and grading > 1:
        fine = shapely.get_coordinates(shapely.segmentize(necks.boundary, spacing / grading))
        inside = fine[shapely.contains_xy(geom, *fine.T)]
        if len(inside):
            interior = np.vstack([interior, inside])
    boundary = shapely.segmentize(geom.boundary, spacing)
    lines = shapely.get_parts(boundary)
    edges = np.vstack(
        [np.stack((np.array(line.coords)[:-1], np.array(line.coords)[1:]), 1) for line in lines]
    )
    edges = edges[np.linalg.norm(edges[:, 0] - edges[:, 1], axis=1) > 1e-9]
    if len(interior):
        interior = interior[shapely.distance(shapely.points(interior), boundary) > 1e-7]
    # Recover missing boundary constraints by bisection, including every hole.
    for _ in range(16):
        pts, ids = np.unique(
            np.vstack([edges.reshape(-1, 2), interior]).round(10), axis=0, return_inverse=True
        )
        tri = Delaunay(pts).simplices
        present = {
            tuple(e)
            for e in np.sort(np.vstack([tri[:, [0, 1]], tri[:, [1, 2]], tri[:, [2, 0]]]), axis=1)
        }
        missing = np.array(
            [tuple(e) not in present for e in np.sort(ids[: 2 * len(edges)].reshape(-1, 2), axis=1)]
        )
        if not missing.any():
            break
        a, b = edges[missing].transpose(1, 0, 2)
        mid = (a + b) * 0.5
        edges = np.vstack([edges[~missing], np.stack([a, mid], 1), np.stack([mid, b], 1)])
    else:
        raise ValueError("Cannot recover copper contour. Check for slivers.")
    tri = tri[shapely.contains_xy(geom, *pts[tri].mean(axis=1).T)]
    used, ids = np.unique(tri, return_inverse=True)
    pts = pts[used]
    mesh = MeshTri(np.ascontiguousarray(pts.T), np.ascontiguousarray(ids.reshape(-1, 3).T))
    return pts, asm(laplace, Basis(mesh, ElementTriP1())).tocsr()


def calibrate(thickness_m):
    from shapely.geometry import box

    pts, k = triangulate(box(0, 0, 50, 2), 0.5)
    hot = pts[:, 0] == 50
    free = ~hot & (pts[:, 0] > 0)
    v = hot.astype(float)
    v[free] = splu(k[free][:, free].tocsc()).solve(-(k @ v)[free])
    return float(3000 * copper_resistivity(25) / thickness_m / (v @ (k @ v)))


class TriangleBlock:
    def __init__(self, board, net, grid, contacts, refs, grading):
        layers, vias = build_board_layer_specs(board, net)
        mesh = grid.copper(net)
        self.ids = list(contacts)
        self.floating = sorted({p.island for p in contacts.values()} - refs)
        self.sheets = []
        self.map = []
        nodes = {}
        size = 0
        for i, spec in enumerate(layers):
            geom = shapely.union_all(
                [*map(to_polygon_geom, spec.polygons), *map(trace_to_polygon, spec.traces)]
            )
            if spec.antipads:
                geom = geom.difference(
                    shapely.union_all(list(map(to_polygon_geom, spec.antipads)))
                )
            if geom.is_empty:
                continue
            levels = {layer.name: j for j, layer in enumerate(layers)}
            drilled = [
                v
                for v in vias
                if min(levels[v.start_layer], levels[v.end_layer])
                <= i
                <= max(levels[v.start_layer], levels[v.end_layer])
            ]
            pts, k = triangulate(geom, grid.dx_mm, drilled, grading)
            ids = np.flatnonzero(mesh.copper_coords[:, 0] == i)
            _, r, c = mesh.copper_coords[ids].T
            xy = np.column_stack([grid.x_coords_mm[c], grid.y_coords_mm[r]])
            mapping = ids[cKDTree(xy).query(pts)[1]]
            self.map.extend(mapping)
            nodes[i] = (pts, cKDTree(pts), size)
            self.sheets.append((k, spec, mapping))
            size += len(pts)
        self.coords = mesh.copper_coords[self.map]
        self.mesh = mesh
        self.scatter = np.zeros((size, len(contacts)))
        for j, p in enumerate(contacts.values()):
            for term, i, _ in p.entries:
                pts, tree, offset = nodes[i]
                inside = shapely.intersects_xy(to_polygon_geom(term.region), *pts.T)
                selected = (
                    np.flatnonzero(inside) if inside.any() else [tree.query(term.region[:2])[1]]
                )
                self.scatter[offset + np.array(selected), j] += 1 / (len(selected) * len(p.entries))
        edges = []
        for meta in mesh.via_meta:
            for seg in meta.segments:
                ends = []
                for layer in mesh.copper_coords[[seg.u_cells[0], seg.v_cells[0]], 0]:
                    pts, tree, offset = nodes[layer]
                    center = [meta.via.x_mm, meta.via.y_mm]
                    theta = np.arange(16) * np.pi / 8
                    ring = center + (meta.via.drill_mm / 2) * np.column_stack(
                        (np.cos(theta), np.sin(theta))
                    )
                    ends.append(offset + tree.query(ring)[1])
                edges.extend((a, b, 1 / (16 * seg.r_seg_20c)) for a, b in zip(*ends, strict=True))
        self.vias = edges

    def reduce(self, temperature, currents):
        local = self.mesh.node_values(temperature)
        blocks = []
        for k, spec, mapping in self.sheets:
            alpha = spec.tcr_per_c if spec.tcr_per_c is not None else CU_ALPHA_20C
            g_nodes = (
                spec.thickness_m
                / copper_resistivity(20)
                / (1.0 + alpha * (local[mapping] - 20.0))
            )
            kc = k.tocoo()
            off = kc.row != kc.col
            r_off = kc.row[off]
            c_off = kc.col[off]
            v_off = kc.data[off] * 0.5 * (g_nodes[r_off] + g_nodes[c_off])
            n_sh = len(g_nodes)
            diag = np.zeros(n_sh, dtype=np.float64)
            np.subtract.at(diag, r_off, v_off)
            idx_d = np.arange(n_sh, dtype=r_off.dtype)
            blocks.append(
                coo_matrix(
                    (np.r_[v_off, diag], (np.r_[r_off, idx_d], np.r_[c_off, idx_d])),
                    shape=(n_sh, n_sh),
                ).tocsr()
            )
        a = block_diag(blocks, format="csr")
        if self.vias:
            t_all = local[self.map]
            vias_arr = np.asarray(self.vias, dtype=np.float64)
            u = vias_arr[:, 0].astype(int)
            v = vias_arr[:, 1].astype(int)
            g_20c = vias_arr[:, 2]
            t_via = 0.5 * (t_all[u] + t_all[v])
            g = g_20c / (1.0 + CU_ALPHA_20C * (t_via - 20.0))
            a += coo_matrix(
                (
                    np.r_[g, g, -g, -g],
                    (np.r_[u, v, u, v], np.r_[u, v, v, u]),
                ),
                shape=a.shape,
            ).tocsr()
        count, labels = connected_components(a)
        free = np.ones(a.shape[0], bool)
        for j in range(count):
            free[np.flatnonzero(labels == j)[0]] = False
        self.matrix = a
        self.solution = np.zeros_like(self.scatter)
        self.solution[free] = splu(a[free][:, free].tocsc()).solve(self.scatter[free])
        return self.scatter.T @ self.solution @ currents

    def recover(self, temperature, amps, offsets, *_):
        v = self.solution @ amps
        m = self.matrix.tocoo()
        losses = -0.5 * m.data * (v[m.row] - v[m.col]) ** 2
        heat = np.zeros_like(temperature)
        np.add.at(heat, tuple(self.coords[m.row].T), losses)
        field = np.zeros_like(temperature)
        for key in self.floating:
            v[self.mesh.labels[self.map] == key[1]] += offsets[key]
        np.add.at(field, tuple(self.coords.T), v)
        counts = np.zeros_like(field)
        np.add.at(counts, tuple(self.coords.T), 1)
        return SimpleNamespace(
            voltage_v=field / np.maximum(1, counts),
            joule_power_map_w=heat,
            copper_mask=self.mesh.copper_mask,
        )
