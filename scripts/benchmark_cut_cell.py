"""Conservative Cartesian cut-cell and one-patch DC experiments, in sheet squares."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from scipy.linalg import cho_factor, cho_solve
from scipy.sparse import bmat, coo_matrix
from scipy.sparse.linalg import spsolve
from shapely import get_parts, remove_repeated_points
from shapely.affinity import rotate
from shapely.geometry import Point, Polygon, box
from shapely.geometry.polygon import orient

_TOL = 1e-10


def cell_matrix(poly: Polygon, conductivity: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return ordered edges and the hybrid local stiffness on [cell, traces...]."""
    ccw = orient(poly, sign=1)
    edges = []
    for ring in (ccw.exterior, *ccw.interiors):
        points = np.asarray(ring.coords)
        edges.extend(zip(points[:-1], points[1:], strict=True))
    edges = np.asarray(edges)
    delta = edges[:, 1] - edges[:, 0]
    normals = delta[:, [1, 0]] * [1, -1]  # includes edge length
    grad = normals.T / poly.area
    offsets = edges.mean(axis=1) - np.array(poly.centroid.coords[0])
    residual = np.eye(len(edges)) - offsets @ grad
    penalty = 2 * np.sum((normals @ conductivity) * normals, axis=1) / poly.area
    face = poly.area * grad.T @ conductivity @ grad + residual.T @ (penalty[:, None] * residual)
    diff = np.column_stack((-np.ones(len(edges)), np.eye(len(edges))))
    return edges, diff.T @ face @ diff


def response(
    shape: Polygon,
    h: float,
    conductivity: np.ndarray,
    ports: list[Callable[[np.ndarray], bool]],
) -> np.ndarray:
    """Map constrained mean voltages to integrated reactions on the selected boundary arcs.

    All other exterior traces are insulated. A connected component needs at least one
    independent reference. The coupons here have no detached floating islands.
    """
    xmin, ymin, xmax, ymax = shape.bounds
    ids = {}
    measures = [defaultdict(float) for _ in ports]
    rows, cols, data = [], [], []
    for y in np.arange(ymin, ymax - _TOL, h):
        for x in np.arange(xmin, xmax - _TOL, h):
            cut = shape.intersection(box(x, y, x + h, y + h))
            for part in get_parts(cut):
                if part.area < _TOL * h or part.geom_type != "Polygon":
                    continue
                edges, stiffness = cell_matrix(remove_repeated_points(part, _TOL), conductivity)
                local = [len(ids)]
                ids[("cell", len(ids))] = local[0]
                for edge in edges:
                    # Same open segment on two opposite sides -> one trace.
                    key = tuple(sorted(map(tuple, edge.round(10))))
                    idx = ids.setdefault(key, len(ids))
                    local.append(idx)
                    for measure, matches in zip(measures, ports, strict=True):
                        if matches(edge):
                            measure[idx] += np.linalg.norm(edge[1] - edge[0])
                rows.extend(np.repeat(local, len(local)))
                cols.extend(np.tile(local, len(local)))
                data.extend(stiffness.ravel())

    n = len(ids)
    stiffness = coo_matrix((data, (rows, cols)), shape=(n, n))
    mean = np.zeros((len(ports), n))
    for row, measure in zip(mean, measures, strict=True):
        if not measure:
            raise ValueError("No open copper on requested port")
        row[list(measure)] = np.array(list(measure.values())) / sum(measure.values())
    mean = coo_matrix(mean)
    # K u = C^T q, C u = lambda. One sparse factorization, one RHS per coarse face.
    system = bmat([[stiffness, -mean.T], [mean, None]], format="csc")
    rhs = np.vstack((np.zeros((n, len(ports))), np.eye(len(ports))))
    solution = spsolve(system, rhs)
    if not np.isfinite(solution).all():
        raise ValueError("Unanchored component or dependent trace constraints")
    return solution.reshape(rhs.shape)[n:]


def strip_error(angle_deg: float, h: float, transverse: float = 1.0) -> float:
    """Relative resistance error, rotated 6 x 0.16 mm strip with insulating sides."""
    theta = math.radians(angle_deg)
    t = np.array([math.cos(theta), math.sin(theta)])
    s = np.array([-t[1], t[0]])
    length, width = 6.0, 0.16
    shape = Polygon([np.zeros(2), length * t, length * t + width * s, width * s])
    ports = [
        lambda edge: np.max(abs(edge @ t)) < _TOL,
        lambda edge: np.max(abs(edge @ t - length)) < _TOL,
    ]
    k = np.outer(t, t) + transverse * np.outer(s, s)
    block = response(shape, h, k, ports)
    return float(1 / block[0, 0] / (length / width) - 1)


def neck(radius: float):
    shape = box(0, 0, 1, 1)
    for y in (0, 1):
        shape = shape.difference(Point(0.5, y).buffer(radius, quad_segs=8))
    return shape


def bridge_conductance(angle_deg: float, divisions: int) -> float:
    """Rotate the same two antipads and both electrode faces relative to the lattice."""
    theta = math.radians(angle_deg)
    t = np.array([math.cos(theta), math.sin(theta)])
    shape = rotate(neck(0.43), angle_deg, origin=(0, 0))
    ports = [
        lambda edge: np.max(abs(edge @ t)) < _TOL,
        lambda edge: np.max(abs(edge @ t - 1)) < _TOL,
    ]
    return float(response(shape, 1 / divisions, np.eye(2), ports)[0, 0])


def side(axis: int, level: int):
    return lambda edge: np.max(np.abs(edge[:, axis] - level)) < _TOL


def tile_response(shape, sides, divisions: int):
    return response(shape, 1 / divisions, np.eye(2), [side(*s) for s in sides])


@dataclass(frozen=True)
class Tile:
    shape: Polygon
    sides: list[tuple[int, int]]
    extract: np.ndarray  # restrict global free voltages to the tile boundary

    def block(self, divisions: int) -> np.ndarray:
        return tile_response(self.shape, self.sides, divisions)


def parallel_tracks(radius: float) -> dict[tuple[int, int], Tile]:
    """6 x 3 sheet, two tracks separated by a 4 x 1 slot, ideal common end electrodes."""
    occupied = [(x, y) for x in range(6) for y in range(3) if y != 1 or x in (0, 5)]
    ids = {"source": 0, "load": 1}
    ports = {}
    for x, y in occupied:
        faces = {}
        for axis, end in [(0, 0), (0, 1), (1, 0), (1, 1)]:
            step = 2 * end - 1
            neighbour = (x + step, y) if axis == 0 else (x, y + step)
            if axis == 0 and neighbour[0] in (-1, 6):
                idx = end
            elif neighbour in occupied:
                idx = ids.setdefault(tuple(sorted(((x, y), neighbour))), len(ids))
            else:
                continue
            faces[axis, end] = idx
        ports[x, y] = faces
    select = np.eye(len(ids))[:, 1:]  # fixed source potential zero
    return {
        cell: Tile(
            neck(radius) if cell == (2, 2) else box(0, 0, 1, 1),
            list(faces),
            select[list(faces.values())],
        )
        for cell, faces in ports.items()
    }


@dataclass(frozen=True)
class PatchResult:
    marked: tuple[int, int]
    eta: float
    coarse_drop: float
    corrected_drop: float
    coarse_current: float
    corrected_current: float
    mismatch_before: float
    mismatch_after: float
    rebuild_error: float


def patch_study(radius: float = 0.43, divisions: int = 16) -> PatchResult:
    """Local h/2 probes, then replace only the highest-ranked cell's response."""
    tiles = parallel_tracks(radius)
    blocks = {key: tile.block(1) for key, tile in tiles.items()}
    coarse = sum(t.extract.T @ blocks[key] @ t.extract for key, t in tiles.items())
    load = np.eye(len(coarse))[0]  # 1 A load, unknowns are drops relative to the source
    factor = cho_factor(coarse)
    voltage = cho_solve(factor, load)
    adjoint = voltage  # K is symmetric, goal is the same load electrode voltage
    scores = {}
    for key, tile in tiles.items():
        p = tile.extract
        defect = (blocks[key] - tile.block(2)) @ (p @ voltage)
        scores[key] = abs((p @ adjoint) @ defect)
    marked = max(scores, key=scores.get)
    patch = tiles[marked]
    fine = patch.block(divisions)
    delta = fine - blocks[marked]
    p = patch.extract
    # One interface solve using the old coarse operator. Never invert the singular delta.
    response_columns = cho_solve(factor, p.T)
    imbalance = delta @ (p @ voltage)
    correction = np.linalg.solve(np.eye(len(delta)) + delta @ p @ response_columns, -imbalance)
    updated = voltage + response_columns @ correction

    # Independent assembly of the mixed-resolution network for verification only.
    mixed = sum(
        t.extract.T @ (fine if key == marked else blocks[key]) @ t.extract
        for key, t in tiles.items()
    )
    reference = np.linalg.solve(mixed, load)
    top = tiles[2, 2]
    before = blocks[2, 2] @ (top.extract @ voltage)
    after = (fine if marked == (2, 2) else blocks[2, 2]) @ (top.extract @ updated)
    return PatchResult(
        marked,
        float(scores[marked]),
        float(voltage[0]),
        float(updated[0]),
        float(-before[0]),
        float(-after[0]),
        float(np.max(abs(mixed @ voltage - load))),
        float(np.max(abs(mixed @ updated - load))),
        float(np.max(abs(updated - reference))),
    )


if __name__ == "__main__":
    for spacing in (0.5, 0.125):
        errors = [
            abs(strip_error(a, spacing, ratio)) for a in range(0, 91, 15) for ratio in (1.0, 0.2)
        ]
        print(f"h_mm={spacing:g} worst rotated strip relative error={max(errors):.3g}")
    for n in (1, 2, 4, 8, 16, 32):
        print(
            f"h_mm={1 / n:g} G_neck/G_sheet at 0 deg={bridge_conductance(0, n):.8f}"
            f" at 45 deg={bridge_conductance(45, n):.8f}"
        )
    print(patch_study())
