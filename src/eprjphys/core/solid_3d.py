"""Core pure-NumPy 3D welded triangle-mesh solid primitives.

Shared between `eprjphys.adapters.step_mesh_loader` and
`eprjphys.solvers.collision_3d` so adapters never depend on solvers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

WELD_TOLERANCE_MM: float = 1e-5


@dataclass(slots=True, eq=False)
class Solid3D:
    """One welded, connected triangle-mesh solid in board millimetres."""

    solid_id: int
    vertices: np.ndarray
    faces: np.ndarray
    aabb_min: tuple[float, float, float]
    aabb_max: tuple[float, float, float]
    xy_area_mm2: float
    signed_volume_mm3: float
    name: str = ""
    color_rgb: tuple[float, float, float] | None = None
    material_tag: str = ""
    refdes: str = ""
    is_manifold: bool = True

    @property
    def volume_mm3(self) -> float:
        return abs(self.signed_volume_mm3)

    @property
    def vertex_count(self) -> int:
        return int(self.vertices.shape[0])

    @property
    def face_count(self) -> int:
        return int(self.faces.shape[0])

    @property
    def center_mm(self) -> tuple[float, float, float]:
        return (
            0.5 * (self.aabb_min[0] + self.aabb_max[0]),
            0.5 * (self.aabb_min[1] + self.aabb_max[1]),
            0.5 * (self.aabb_min[2] + self.aabb_max[2]),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "solid_id": self.solid_id,
            "vertex_count": self.vertex_count,
            "face_count": self.face_count,
            "aabb_min": [round(v, 4) for v in self.aabb_min],
            "aabb_max": [round(v, 4) for v in self.aabb_max],
            "xy_area_mm2": round(self.xy_area_mm2, 4),
            "signed_volume_mm3": round(self.signed_volume_mm3, 6),
            "volume_mm3": round(self.volume_mm3, 6),
        }
        if self.name:
            out["name"] = self.name
        if self.color_rgb is not None:
            out["color_rgb"] = [round(float(c), 4) for c in self.color_rgb]
        if self.material_tag:
            out["material_tag"] = self.material_tag
        if self.refdes:
            out["refdes"] = self.refdes
        if not self.is_manifold:
            out["is_manifold"] = False
        return out


def check_solid_manifold(
    vertices: np.ndarray,
    faces: np.ndarray,
) -> tuple[bool, int, int]:
    """Check whether a triangle mesh is closed and edge-manifold.

    Returns ``(is_manifold, boundary_edge_count, non_manifold_edge_count)``.
    A watertight 2-manifold solid has every undirected edge shared by exactly
    two triangles (``boundary_edge_count == 0`` and ``non_manifold_edge_count == 0``).
    """
    verts = np.asarray(vertices, dtype=np.float64).reshape(-1, 3)
    tris = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    if verts.shape[0] < 4 or tris.shape[0] < 4:
        return False, int(tris.shape[0] * 3), 0
    e0 = tris[:, [0, 1]]
    e1 = tris[:, [1, 2]]
    e2 = tris[:, [2, 0]]
    edges = np.vstack((e0, e1, e2))
    edges.sort(axis=1)
    _, counts = np.unique(edges, axis=0, return_counts=True)
    boundary_edges = int(np.count_nonzero(counts == 1))
    non_manifold_edges = int(np.count_nonzero(counts > 2))
    is_manifold = boundary_edges == 0 and non_manifold_edges == 0
    return is_manifold, boundary_edges, non_manifold_edges


def weld_mesh(
    vertices: np.ndarray,
    faces: np.ndarray,
    tolerance_mm: float = WELD_TOLERANCE_MM,
) -> tuple[np.ndarray, np.ndarray]:
    """Quantize vertices to ``tolerance_mm`` and weld duplicates."""
    if vertices.size == 0 or faces.size == 0:
        return np.empty((0, 3), dtype=np.float64), np.empty((0, 3), dtype=np.int64)

    finite = np.all(np.isfinite(vertices), axis=1)
    if not bool(np.all(finite)):
        faces = faces[np.all(finite[faces], axis=1)]
        vertices = np.where(finite[:, None], vertices, 0.0)
        if faces.size == 0:
            return np.empty((0, 3), dtype=np.float64), np.empty((0, 3), dtype=np.int64)

    inv_tol = 1.0 / tolerance_mm
    quantized = np.ascontiguousarray(np.rint(vertices * inv_tol), dtype=np.int64)
    row_dtype = np.dtype((np.void, quantized.dtype.itemsize * 3))
    q_view = quantized.view(row_dtype).ravel()
    _, first_idx, inverse = np.unique(q_view, return_index=True, return_inverse=True)

    welded_verts = np.ascontiguousarray(vertices[first_idx], dtype=np.float64)
    welded_faces = np.ascontiguousarray(inverse[faces], dtype=np.int64)

    valid = (
        (welded_faces[:, 0] != welded_faces[:, 1])
        & (welded_faces[:, 1] != welded_faces[:, 2])
        & (welded_faces[:, 2] != welded_faces[:, 0])
    )
    welded_faces = welded_faces[valid]
    return welded_verts, welded_faces


def signed_tetrahedral_volume(vertices: np.ndarray, faces: np.ndarray) -> float:
    """Compute signed tetrahedral volume of a triangle mesh (origin-shifted)."""
    if faces.shape[0] == 0:
        return 0.0
    origin = vertices[faces[0, 0]]
    v0 = vertices[faces[:, 0]] - origin
    v1 = vertices[faces[:, 1]] - origin
    v2 = vertices[faces[:, 2]] - origin
    cross = np.cross(v1, v2)
    return float(np.einsum("ij,ij->i", v0, cross).sum() / 6.0)


_weld_mesh = weld_mesh
_signed_tetrahedral_volume = signed_tetrahedral_volume


__all__ = [
    "WELD_TOLERANCE_MM",
    "Solid3D",
    "check_solid_manifold",
    "signed_tetrahedral_volume",
    "weld_mesh",
]
