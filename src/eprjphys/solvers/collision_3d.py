"""Pure-NumPy 3D component-body collision, float/sink height, and model-coverage solver.

Implements deterministic 3D mesh verification without external geometry engines
(no ``trimesh``, ``FreeCAD``, ``PIL``, or ``cv2``) and without importing
``eprjphys.adapters``:

1. Vertex welding (``1e-5 mm`` quantization) + Union-Find connected-component
   segmentation (:func:`segment_solids`) computing 3D AABB, XY projection area,
   and signed tetrahedral volume per solid.
2. Board identification (largest XY-area solid -> ``top = z1``, ``bottom = z0``)
   and component attribution (distance to ``+0.8 mm`` expanded pad rect +
   origin tiebreak capped at ``0.5 mm`` + opposite-side penalty ``+0.6 mm``,
   threshold ``<= 4.0 mm``; supports multi-solid components).
3. Axis-aligned BVH (:class:`TriangleBVH`) + vectorized Möller–Trumbore
   segment-triangle crossing test. Coplanar contacts use in-plane separating
   axes and shared-interior probes on closed shells. An adaptive voxel grid
   (``0.04–0.25 mm`` step, sub-voxel jitter ``(0.5137, 0.5071, 0.5033)``)
   uses parity ray-casting (:func:`point_inside_bvh`) to estimate shared volume
   for both surface crossing and full containment.
4. Severity and coverage contract:
   - ``INTERSECTION``: ``error`` (shared volume ``> 0.001 mm^3``)
   - ``TOUCH``: ``warning`` (``strict=True`` -> ``error``, shared volume ``<= 0.001 mm^3``)
   - ``NO_3D_MODEL``: default ``warning`` (``strict=True`` -> ``error``),
     distinguishing ``no-model`` vs ``not-exported``, outputting
     ``coverage_ratio`` and ``verdict_status`` (``conditional`` when ``< 1.0``
     and not strict)
   - ``HEIGHT``: ``warning`` (``strict=True`` -> ``error``, clearance
     ``< -0.05 mm`` sink or ``> 0.80 mm`` float)
   - ``OUT_OF_BOARD`` / ``UNMAPPED``: ``warning`` (``strict=True`` -> ``error``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from eprjphys.core.gate_findings import GateFinding, GateReport, not_runnable_report
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.schematic_ir import BBox, Component3DAnchor, Mesh3DSnapshot
from eprjphys.solvers.progressive_hooks import check_solver_cancelled

WELD_TOLERANCE_MM: float = 1e-5
PAD_EXPAND_MM: float = 0.8
ORIGIN_TIEBREAK_CAP_MM: float = 0.5
ORIGIN_TIEBREAK_FACTOR: float = 0.25
OPPOSITE_SIDE_PENALTY_MM: float = 0.6
ATTRIBUTION_THRESHOLD_MM: float = 4.0
INTERSECTION_VOLUME_THRESHOLD_MM3: float = 0.001
HEIGHT_SINK_MM: float = -0.05
HEIGHT_FLOAT_MM: float = 0.80
OUT_OF_BOARD_TOLERANCE_MM: float = 0.05
SIDE_BAND_MM: float = 0.05
NO_PAD_HALF_SPAN_MM: float = 1.5
MIN_PAD_SPAN_MM: float = 0.5

VOXEL_MIN_STEP_MM: float = 0.04
VOXEL_MAX_STEP_MM: float = 0.25
VOXEL_JITTER: tuple[float, float, float] = (0.5137, 0.5071, 0.5033)
COPLANAR_COS_THRESHOLD: float = 0.9999
# |cos(angle_to_plane)| > 0.9999  <=>  |sin(angle_to_plane)| < sqrt(1 - 0.9999^2)
_COPLANAR_SIN_THRESHOLD: float = math.sqrt(1.0 - COPLANAR_COS_THRESHOLD * COPLANAR_COS_THRESHOLD)
_BVH_LEAF_SIZE: int = 16
# Reference ``estimateVolumeBox``: cell = cbrt(boxVolume / 120000), clamped to 0.04-0.25 mm.
_TARGET_VOXELS: int = 120_000
# Safety cap so very large overlap boxes stay bounded; sized so the plan's
# 0.25 mm maximum step holds for overlap boxes up to ~4000 mm^3.
_MAX_VOXELS: int = 256_000
# Reference ``coarseOverlap``: cell = max(maxDim / 8, 0.05 mm), 1..9 samples per axis.
_COARSE_MIN_CELL_MM: float = 0.05
_COARSE_MAX_SAMPLES: int = 9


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


def solid_surface_area_mm2(solid: Solid3D) -> float:
    """Compute exact triangle mesh total surface area in mm^2."""
    if solid.faces.shape[0] == 0:
        return 0.0
    v0 = solid.vertices[solid.faces[:, 0]]
    v1 = solid.vertices[solid.faces[:, 1]]
    v2 = solid.vertices[solid.faces[:, 2]]
    cross = np.cross(v1 - v0, v2 - v0)
    return float(0.5 * np.linalg.norm(cross, axis=1).sum())


def solid_exterior_area_mm2(
    solid: Solid3D,
    board_surface: BoardSurface3D | None = None,
    *,
    contact_tol_mm: float = 0.15,
) -> float:
    """Compute exposed exterior triangle surface area (excluding PCB contact face) in mm^2."""
    if solid.faces.shape[0] == 0:
        return 0.0
    v0 = solid.vertices[solid.faces[:, 0]]
    v1 = solid.vertices[solid.faces[:, 1]]
    v2 = solid.vertices[solid.faces[:, 2]]
    cross = np.cross(v1 - v0, v2 - v0)
    areas = 0.5 * np.linalg.norm(cross, axis=1)
    if board_surface is None:
        return float(areas.sum())
    tri_z_min = np.minimum(np.minimum(v0[:, 2], v1[:, 2]), v2[:, 2])
    tri_z_max = np.maximum(np.maximum(v0[:, 2], v1[:, 2]), v2[:, 2])
    on_top_board = (
        (np.abs(tri_z_min - board_surface.top_z_mm) <= contact_tol_mm)
        & (np.abs(tri_z_max - board_surface.top_z_mm) <= contact_tol_mm)
    )
    on_bot_board = (
        (np.abs(tri_z_min - board_surface.bottom_z_mm) <= contact_tol_mm)
        & (np.abs(tri_z_max - board_surface.bottom_z_mm) <= contact_tol_mm)
    )
    exposed = ~(on_top_board | on_bot_board)
    return float(areas[exposed].sum())


@dataclass(frozen=True, slots=True)
class BoardSurface3D:
    """PCB substrate solid identified as the largest XY-area connected mesh."""

    solid_id: int
    aabb_min: tuple[float, float, float]
    aabb_max: tuple[float, float, float]
    top_z_mm: float
    bottom_z_mm: float
    xy_area_mm2: float

    @property
    def thickness_mm(self) -> float:
        return self.top_z_mm - self.bottom_z_mm

    @property
    def mid_z_mm(self) -> float:
        return 0.5 * (self.bottom_z_mm + self.top_z_mm)

    def to_dict(self) -> dict[str, Any]:
        return {
            "solid_id": self.solid_id,
            "aabb_min": [round(v, 4) for v in self.aabb_min],
            "aabb_max": [round(v, 4) for v in self.aabb_max],
            "top_z_mm": round(self.top_z_mm, 4),
            "bottom_z_mm": round(self.bottom_z_mm, 4),
            "thickness_mm": round(self.thickness_mm, 4),
            "xy_area_mm2": round(self.xy_area_mm2, 4),
        }


@dataclass(frozen=True, slots=True)
class Collision3DFinding:
    """Structured, JSON-serializable 3D collision/coverage/height finding."""

    code: str
    severity: str
    message: str
    fix: str
    refs: tuple[str, ...] = ()
    location_mm: tuple[float, float, float] | None = None
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "fix": self.fix,
            "refs": list(self.refs),
            "metrics": dict(self.metrics),
        }
        if self.location_mm is not None:
            out["location_mm"] = [round(v, 4) for v in self.location_mm]
        return out


@dataclass(slots=True)
class Collision3DResult:
    """Complete result of a 3D mesh collision and coverage audit."""

    findings: list[Collision3DFinding]
    board: BoardSurface3D | None
    solids_count: int
    mapped_components: dict[str, list[int]]
    unmapped_solid_ids: list[int]
    missing_model_refs: list[str]
    not_exported_refs: list[str]
    total_components: int
    covered_components: int
    coverage_ratio: float
    strict: bool
    error_count: int
    warning_count: int
    verdict_status: str  # "pass" | "conditional" | "fail"
    passed: bool

    @property
    def category_counts(self) -> dict[str, int]:
        overlap = sum(1 for f in self.findings if f.code == "INTERSECTION")
        touch = sum(1 for f in self.findings if f.code == "TOUCH")
        height = sum(1 for f in self.findings if f.code == "HEIGHT")
        oob = sum(1 for f in self.findings if f.code == "OUT_OF_BOARD")
        contact = touch + height + oob
        missing_model = sum(1 for f in self.findings if f.code == "NO_3D_MODEL")
        unmapped = sum(1 for f in self.findings if f.code == "UNMAPPED")
        cov_pct = round(self.coverage_ratio * 100)
        return {
            "overlap": overlap,
            "contact": contact,
            "touch": touch,
            "height": height,
            "out_of_board": oob,
            "missing_model": missing_model,
            "no_model": len(self.missing_model_refs),
            "not_exported": len(self.not_exported_refs),
            "unmapped": unmapped,
            "coverage_pct": cov_pct,
        }

    @property
    def summary_labels_zh(self) -> dict[str, str]:
        cc = self.category_counts
        return {
            "overlap": f"实体交叠干涉 {cc['overlap']} 项",
            "contact": f"安全间距/接触告警 {cc['contact']} 项",
            "missing_model": (
                f"3D 模型缺失/未绑定 {cc['missing_model']} 项（模型覆盖率 {cc['coverage_pct']}%）"
            ),
            "unmapped": f"未归属实体 {cc['unmapped']} 个",
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "verdict_status": self.verdict_status,
            "strict": self.strict,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "solids_count": self.solids_count,
            "total_components": self.total_components,
            "covered_components": self.covered_components,
            "coverage_ratio": round(self.coverage_ratio, 4),
            "category_counts": self.category_counts,
            "summary_labels_zh": self.summary_labels_zh,
            "board": self.board.to_dict() if self.board is not None else None,
            "mapped_components": {
                ref: list(sids) for ref, sids in sorted(self.mapped_components.items())
            },
            "unmapped_solid_ids": list(self.unmapped_solid_ids),
            "missing_model_refs": list(self.missing_model_refs),
            "not_exported_refs": list(self.not_exported_refs),
            "findings": [f.to_dict() for f in self.findings],
        }


# ---------------------------------------------------------------------------
# Stage 1: Vertex welding + Union-Find connected-component segmentation
# ---------------------------------------------------------------------------


def _weld_mesh(
    vertices: np.ndarray,
    faces: np.ndarray,
    tolerance_mm: float = WELD_TOLERANCE_MM,
) -> tuple[np.ndarray, np.ndarray]:
    """Quantize vertices to ``tolerance_mm`` and weld duplicates."""
    if vertices.size == 0 or faces.size == 0:
        return np.empty((0, 3), dtype=np.float64), np.empty((0, 3), dtype=np.int64)

    finite = np.all(np.isfinite(vertices), axis=1)
    if not bool(np.all(finite)):
        # Non-finite coordinates cannot be quantized; drop the faces that touch them.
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

    # Drop degenerate triangles whose vertices collapsed after welding.
    valid = (
        (welded_faces[:, 0] != welded_faces[:, 1])
        & (welded_faces[:, 1] != welded_faces[:, 2])
        & (welded_faces[:, 2] != welded_faces[:, 0])
    )
    welded_faces = welded_faces[valid]
    return welded_verts, welded_faces


def _signed_tetrahedral_volume(vertices: np.ndarray, faces: np.ndarray) -> float:
    """Compute signed tetrahedral volume of a triangle mesh (origin-shifted)."""
    if faces.shape[0] == 0:
        return 0.0
    origin = vertices[faces[0, 0]]
    v0 = vertices[faces[:, 0]] - origin
    v1 = vertices[faces[:, 1]] - origin
    v2 = vertices[faces[:, 2]] - origin
    cross = np.cross(v1, v2)
    return float(np.einsum("ij,ij->i", v0, cross).sum() / 6.0)


def segment_solids(
    mesh: Mesh3DSnapshot,
    *,
    weld_tolerance_mm: float = WELD_TOLERANCE_MM,
) -> list[Solid3D]:
    """Weld coincident vertices and segment a triangle soup into connected solids.

    Returns solids sorted deterministically by descending XY projection area,
    then descending volume, then AABB minimum coordinates.
    """
    welded_verts, welded_faces = _weld_mesh(mesh.vertices, mesh.faces, weld_tolerance_mm)
    n_verts = welded_verts.shape[0]
    n_faces = welded_faces.shape[0]
    if n_verts == 0 or n_faces == 0:
        return []

    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import connected_components

    u, v = welded_faces[:, :2].ravel(), welded_faces[:, 1:].ravel()
    graph = csr_matrix((np.ones(u.size, bool), (u, v)), shape=(n_verts, n_verts))
    _, labels = connected_components(graph, directed=False)
    face_labels = labels[welded_faces[:, 0]]
    order = np.argsort(face_labels, kind="stable")
    groups = np.split(order, np.flatnonzero(np.diff(face_labels[order])) + 1)
    raw_solids: list[Solid3D] = []
    for face_indices in sorted(groups, key=lambda g: g[0]):
        sub_faces = welded_faces[face_indices]
        uniq_verts, inv_local = np.unique(sub_faces, return_inverse=True)
        local_verts = np.ascontiguousarray(welded_verts[uniq_verts], dtype=np.float64)
        local_faces = np.ascontiguousarray(inv_local.reshape(-1, 3), dtype=np.int64)

        mins = local_verts.min(axis=0)
        maxs = local_verts.max(axis=0)
        aabb_min = (float(mins[0]), float(mins[1]), float(mins[2]))
        aabb_max = (float(maxs[0]), float(maxs[1]), float(maxs[2]))
        xy_area = max(0.0, aabb_max[0] - aabb_min[0]) * max(0.0, aabb_max[1] - aabb_min[1])
        signed_vol = _signed_tetrahedral_volume(local_verts, local_faces)

        raw_solids.append(
            Solid3D(
                solid_id=0,
                vertices=local_verts,
                faces=local_faces,
                aabb_min=aabb_min,
                aabb_max=aabb_max,
                xy_area_mm2=xy_area,
                signed_volume_mm3=signed_vol,
            )
        )

    raw_solids.sort(
        key=lambda s: (-s.xy_area_mm2, -s.volume_mm3, s.aabb_min[0], s.aabb_min[1], s.aabb_min[2])
    )
    for idx, solid in enumerate(raw_solids):
        solid.solid_id = idx
    return raw_solids


# ---------------------------------------------------------------------------
# Stage 2: Board identification & component attribution
# ---------------------------------------------------------------------------


def _normalize_side(layer: str) -> str:
    """Map an IR/anchor layer string to ``"top"`` or ``"bottom"``.

    Accepts ``"bottom"``, ``"BottomLayer"``, KiCad ``"B.Cu"``, ``"b"`` and the JLC
    layer id ``"2"``; anything else is treated as top.
    """
    low = str(layer).strip().lower()
    if "bot" in low or low in {"b", "2"} or low.startswith("b."):
        return "bottom"
    return "top"


def anchors_from_board(board: BoardGeometry) -> list[Component3DAnchor]:
    """Derive :class:`Component3DAnchor` entries from a :class:`BoardGeometry`."""
    pads_by_ref: dict[str, list[BBox]] = {}
    for pad in board.pads:
        if not pad.refdes:
            continue
        if pad.copper_polygons:
            xs = [pt[0] for poly in pad.copper_polygons for pt in poly.exterior_mm]
            ys = [pt[1] for poly in pad.copper_polygons for pt in poly.exterior_mm]
            if xs and ys:
                pads_by_ref.setdefault(pad.refdes, []).append((min(xs), min(ys), max(xs), max(ys)))
                continue
        hw = 0.5 * abs(pad.width_mm)
        hh = 0.5 * abs(pad.height_mm)
        pads_by_ref.setdefault(pad.refdes, []).append(
            (pad.x_mm - hw, pad.y_mm - hh, pad.x_mm + hw, pad.y_mm + hh)
        )

    anchors: list[Component3DAnchor] = []
    for comp in sorted(board.components, key=lambda c: c.refdes):
        if comp.dnp:
            continue
        model_uuid = comp.model_3d.uuid if comp.model_3d is not None else ""
        model_title = comp.model_3d.title if comp.model_3d is not None else ""
        anchors.append(
            Component3DAnchor(
                refdes=comp.refdes,
                layer=_normalize_side(comp.layer),
                x_mm=float(comp.x_mm),
                y_mm=float(comp.y_mm),
                angle_deg=float(comp.angle_deg),
                pad_boxes_mm=tuple(pads_by_ref.get(comp.refdes, ())),
                model_uuid=model_uuid,
                model_title=model_title,
                exported=True,
            )
        )
    return anchors


def identify_board_solid(solids: Sequence[Solid3D]) -> tuple[BoardSurface3D | None, list[Solid3D]]:
    """Identify the PCB substrate as the solid with the largest XY projection area."""
    if not solids:
        return None, []
    board_solid = max(solids, key=lambda s: (s.xy_area_mm2, s.volume_mm3, -s.solid_id))
    board = BoardSurface3D(
        solid_id=board_solid.solid_id,
        aabb_min=board_solid.aabb_min,
        aabb_max=board_solid.aabb_max,
        top_z_mm=board_solid.aabb_max[2],
        bottom_z_mm=board_solid.aabb_min[2],
        xy_area_mm2=board_solid.xy_area_mm2,
    )
    others = [s for s in solids if s.solid_id != board_solid.solid_id]
    return board, others


def _anchor_expanded_rect(anchor: Component3DAnchor, expand_mm: float) -> BBox:
    """Pad-centre rectangle grown by ``expand_mm`` (reference ``componentPads``).

    As in the reference, the rectangle spans the pad *centres* (pin positions),
    not the copper extents. An axis span narrower than ``0.5 mm`` is widened by
    ``0.25 mm`` on each side. Without pads the anchor origin is used with a fixed
    ``+-1.5 mm`` window.
    """
    centers = [
        (0.5 * (b[0] + b[2]), 0.5 * (b[1] + b[3]))
        for b in anchor.pad_boxes_mm
        if all(math.isfinite(v) for v in b)
    ]
    if not centers:
        h = NO_PAD_HALF_SPAN_MM
        return (anchor.x_mm - h, anchor.y_mm - h, anchor.x_mm + h, anchor.y_mm + h)
    x0 = min(c[0] for c in centers)
    y0 = min(c[1] for c in centers)
    x1 = max(c[0] for c in centers)
    y1 = max(c[1] for c in centers)
    half_min = 0.5 * MIN_PAD_SPAN_MM
    if x1 - x0 < MIN_PAD_SPAN_MM:
        x0, x1 = x0 - half_min, x1 + half_min
    if y1 - y0 < MIN_PAD_SPAN_MM:
        y0, y1 = y0 - half_min, y1 + half_min
    return (x0 - expand_mm, y0 - expand_mm, x1 + expand_mm, y1 + expand_mm)


def attribute_solids(
    component_solids: Sequence[Solid3D],
    anchors: Sequence[Component3DAnchor],
    board: BoardSurface3D | None,
    *,
    pad_expand_mm: float = PAD_EXPAND_MM,
    origin_tiebreak_cap_mm: float = ORIGIN_TIEBREAK_CAP_MM,
    opposite_side_penalty_mm: float = OPPOSITE_SIDE_PENALTY_MM,
    threshold_mm: float = ATTRIBUTION_THRESHOLD_MM,
) -> tuple[dict[str, list[Solid3D]], list[tuple[Solid3D, float | None]]]:
    """Attribute each non-board solid to the best-matching component anchor.

    Supports multi-solid components (e.g. body + leads + shield). Returns
    ``(mapped_solids_by_refdes, unmapped_with_nearest_score)``.
    """
    mapped: dict[str, list[Solid3D]] = {}
    unmapped: list[tuple[Solid3D, float | None]] = []

    if not anchors:
        return mapped, [(s, None) for s in component_solids]

    from scipy.spatial import cKDTree

    rects = np.array([_anchor_expanded_rect(a, pad_expand_mm) for a in anchors])
    origins = np.array([(a.x_mm, a.y_mm) for a in anchors])
    bottom = np.array([_normalize_side(a.layer) == "bottom" for a in anchors])
    centers = (rects[:, :2] + rects[:, 2:]) / 2
    radius = np.linalg.norm(rects[:, :2] - centers, axis=1).max()
    tree = cKDTree(centers)
    for solid in component_solids:
        sx, sy, _sz = solid.center_mm
        # A solid wholly below the board prefers bottom parts, wholly above prefers top parts;
        # solids that straddle the substrate (through-hole leads) carry no side preference.
        below = board is not None and solid.aabb_max[2] <= board.bottom_z_mm + SIDE_BAND_MM
        above = board is not None and solid.aabb_min[2] >= board.top_z_mm - SIDE_BAND_MM

        # Even unmapped solids require the exact nearest score. The nearest
        # rectangle centre provides an upper bound, including both penalties.
        distance = tree.query((sx, sy))[0]
        bound = distance + radius + abs(origin_tiebreak_cap_mm) + abs(opposite_side_penalty_mm)
        ids = tree.query_ball_point((sx, sy), bound + 1e-10, return_sorted=True)
        r = rects[ids]
        delta = np.maximum(0, np.maximum(r[:, :2] - (sx, sy), (sx, sy) - r[:, 2:]))
        origin = origins[ids] - (sx, sy)
        penalty = (below & ~bottom[ids]) | (above & bottom[ids])
        scores = np.hypot(*delta.T) + np.minimum(
            ORIGIN_TIEBREAK_FACTOR * np.hypot(*origin.T), origin_tiebreak_cap_mm
        ) + penalty * opposite_side_penalty_mm
        best = int(scores.argmin())
        best_score = float(scores[best])
        best_ref = anchors[ids[best]].refdes

        if best_ref is not None and best_score <= threshold_mm:
            mapped.setdefault(best_ref, []).append(solid)
        else:
            unmapped.append((solid, None if math.isinf(best_score) else best_score))

    return mapped, unmapped


# ---------------------------------------------------------------------------
# Stage 3: Axis-aligned BVH, Möller–Trumbore crossing, voxel parity ray-cast
# ---------------------------------------------------------------------------


class TriangleBVH:
    """Flat-array axis-aligned BVH over a solid's triangles for vectorized queries."""

    __slots__ = (
        "tris",
        "v0",
        "e1",
        "e2",
        "unit_normals",
        "tri_min",
        "tri_max",
        "node_min",
        "node_max",
        "node_left",
        "node_right",
        "node_start",
        "node_count",
        "aabb_min",
        "aabb_max",
        "_closed",
    )

    def __init__(
        self, vertices: np.ndarray, faces: np.ndarray, leaf_size: int = _BVH_LEAF_SIZE
    ) -> None:
        self._closed = None
        if faces.shape[0] == 0:
            self.tris = np.empty((0, 3, 3), dtype=np.float64)
            self.v0 = np.empty((0, 3), dtype=np.float64)
            self.e1 = np.empty((0, 3), dtype=np.float64)
            self.e2 = np.empty((0, 3), dtype=np.float64)
            self.unit_normals = np.empty((0, 3), dtype=np.float64)
            self.tri_min = np.empty((0, 3), dtype=np.float64)
            self.tri_max = np.empty((0, 3), dtype=np.float64)
            self.node_min = np.empty((0, 3), dtype=np.float64)
            self.node_max = np.empty((0, 3), dtype=np.float64)
            self.node_left = np.empty((0,), dtype=np.int64)
            self.node_right = np.empty((0,), dtype=np.int64)
            self.node_start = np.empty((0,), dtype=np.int64)
            self.node_count = np.empty((0,), dtype=np.int64)
            self.aabb_min = np.zeros(3, dtype=np.float64)
            self.aabb_max = np.zeros(3, dtype=np.float64)
            return

        raw_tris = np.ascontiguousarray(vertices[faces], dtype=np.float64)
        raw_min = raw_tris.min(axis=1)
        raw_max = raw_tris.max(axis=1)
        raw_cent = raw_tris.mean(axis=1)

        n_tris = raw_tris.shape[0]
        order = np.arange(n_tris, dtype=np.int64)

        node_min_list: list[np.ndarray] = []
        node_max_list: list[np.ndarray] = []
        node_left_list: list[int] = []
        node_right_list: list[int] = []
        node_start_list: list[int] = []
        node_count_list: list[int] = []

        def build(start: int, end: int) -> int:
            node_idx = len(node_min_list)
            slice_ids = order[start:end]
            bmin = raw_min[slice_ids].min(axis=0)
            bmax = raw_max[slice_ids].max(axis=0)
            node_min_list.append(bmin)
            node_max_list.append(bmax)
            node_left_list.append(-1)
            node_right_list.append(-1)
            node_start_list.append(start)
            node_count_list.append(end - start)

            count = end - start
            if count <= leaf_size:
                return node_idx

            cents = raw_cent[slice_ids]
            extents = cents.max(axis=0) - cents.min(axis=0)
            axis = int(np.argmax(extents))
            if extents[axis] <= 1e-12:
                return node_idx

            mid_offset = count // 2
            part = np.argpartition(cents[:, axis], mid_offset)
            order[start:end] = slice_ids[part]

            left_idx = build(start, start + mid_offset)
            right_idx = build(start + mid_offset, end)
            node_left_list[node_idx] = left_idx
            node_right_list[node_idx] = right_idx
            node_count_list[node_idx] = 0  # Internal node
            return node_idx

        build(0, n_tris)

        self.tris = np.ascontiguousarray(raw_tris[order], dtype=np.float64)
        self.v0 = self.tris[:, 0]
        self.e1 = self.tris[:, 1] - self.v0
        self.e2 = self.tris[:, 2] - self.v0
        normals = np.cross(self.e1, self.e2)
        norms = np.linalg.norm(normals, axis=1)
        safe_norms = np.where(norms > 1e-15, norms, 1.0)
        self.unit_normals = normals / safe_norms[:, None]
        self.tri_min = np.ascontiguousarray(raw_min[order], dtype=np.float64)
        self.tri_max = np.ascontiguousarray(raw_max[order], dtype=np.float64)

        self.node_min = np.asarray(node_min_list, dtype=np.float64)
        self.node_max = np.asarray(node_max_list, dtype=np.float64)
        self.node_left = np.asarray(node_left_list, dtype=np.int64)
        self.node_right = np.asarray(node_right_list, dtype=np.int64)
        self.node_start = np.asarray(node_start_list, dtype=np.int64)
        self.node_count = np.asarray(node_count_list, dtype=np.int64)
        self.aabb_min = self.node_min[0]
        self.aabb_max = self.node_max[0]

    @property
    def empty(self) -> bool:
        return self.tris.shape[0] == 0


def _aabb_overlap(
    min_a: np.ndarray | tuple[float, float, float],
    max_a: np.ndarray | tuple[float, float, float],
    min_b: np.ndarray | tuple[float, float, float],
    max_b: np.ndarray | tuple[float, float, float],
    eps: float = 1e-6,
) -> bool:
    return (
        min_a[0] <= max_b[0] + eps
        and max_a[0] >= min_b[0] - eps
        and min_a[1] <= max_b[1] + eps
        and max_a[1] >= min_b[1] - eps
        and min_a[2] <= max_b[2] + eps
        and max_a[2] >= min_b[2] - eps
    )


def _overlapping_leaf_pairs(
    bvh_a: TriangleBVH,
    bvh_b: TriangleBVH,
    eps: float = 1e-6,
) -> list[tuple[int, int]]:
    """Return pairs of overlapping leaf node indices ``(node_a, node_b)``."""
    if bvh_a.empty or bvh_b.empty:
        return []
    if not _aabb_overlap(bvh_a.aabb_min, bvh_a.aabb_max, bvh_b.aabb_min, bvh_b.aabb_max, eps=eps):
        return []

    a_min, a_max = bvh_a.node_min, bvh_a.node_max
    a_left, a_right, a_cnt = bvh_a.node_left, bvh_a.node_right, bvh_a.node_count
    b_min, b_max = bvh_b.node_min, bvh_b.node_max
    b_left, b_right, b_cnt = bvh_b.node_left, bvh_b.node_right, bvh_b.node_count

    pairs: list[tuple[int, int]] = []
    stack: list[tuple[int, int]] = [(0, 0)]
    while stack:
        na, nb = stack.pop()
        if (
            a_min[na, 0] > b_max[nb, 0] + eps
            or a_max[na, 0] < b_min[nb, 0] - eps
            or a_min[na, 1] > b_max[nb, 1] + eps
            or a_max[na, 1] < b_min[nb, 1] - eps
            or a_min[na, 2] > b_max[nb, 2] + eps
            or a_max[na, 2] < b_min[nb, 2] - eps
        ):
            continue

        a_is_leaf = a_cnt[na] > 0
        b_is_leaf = b_cnt[nb] > 0
        if a_is_leaf and b_is_leaf:
            pairs.append((na, nb))
            continue

        if a_is_leaf:
            stack.append((na, int(b_left[nb])))
            stack.append((na, int(b_right[nb])))
        elif b_is_leaf:
            stack.append((int(a_left[na]), nb))
            stack.append((int(a_right[na]), nb))
        else:
            # Descend the larger box to keep traversal balanced.
            ext_a = float((a_max[na] - a_min[na]).sum())
            ext_b = float((b_max[nb] - b_min[nb]).sum())
            if ext_a >= ext_b:
                stack.append((int(a_left[na]), nb))
                stack.append((int(a_right[na]), nb))
            else:
                stack.append((na, int(b_left[nb])))
                stack.append((na, int(b_right[nb])))
    return pairs


def _segments_intersect_triangles(
    seg_p0: np.ndarray,
    seg_d: np.ndarray,
    tri_v0: np.ndarray,
    tri_e1: np.ndarray,
    tri_e2: np.ndarray,
    tri_unit_normals: np.ndarray,
    seg_unit_normals: np.ndarray | None = None,
) -> tuple[bool, bool]:
    """Vectorized Möller–Trumbore test of ``S`` segments against ``T`` triangles.

    Returns ``(has_strict_interior_crossing, has_boundary_touch)``.

    When ``seg_unit_normals`` (the unit normal of the triangle each edge belongs
    to) is given, pairs of parallel / coplanar triangles (``|n_a . n_b| > 0.9999``,
    reference ``triTriCrossing``) are not crossings. Without it, segments lying
    almost in the triangle plane are filtered instead.
    """
    if seg_p0.shape[0] == 0 or tri_v0.shape[0] == 0:
        return False, False

    seg_len = np.linalg.norm(seg_d, axis=1)
    valid_seg = seg_len > 1e-12
    if not np.any(valid_seg):
        return False, False
    seg_p0 = seg_p0[valid_seg]
    seg_d = seg_d[valid_seg]
    seg_len = seg_len[valid_seg]
    seg_unit = seg_d / seg_len[:, None]

    # Broadcast shapes: (S, 1, 3) vs (1, T, 3) -> (S, T, 3)
    d = seg_d[:, None, :]
    e1 = tri_e1[None, :, :]
    e2 = tri_e2[None, :, :]

    pvec = np.cross(d, e2)
    det = np.einsum("ijk,ijk->ij", e1, pvec)

    if seg_unit_normals is not None:
        seg_n = seg_unit_normals[valid_seg]
        cos_tri = np.abs(np.einsum("ik,jk->ij", seg_n, tri_unit_normals))
        # Even when two facets are transverse, an edge of one can be parallel
        # to the other. A rotated cap then has a tiny, nonzero determinant
        # scaled by facet area. Reject it before dividing for barycentrics.
        normal_travel_mm = np.abs(seg_d @ tri_unit_normals.T)
        non_parallel = (
            (np.abs(det) > 1e-14) & (cos_tri <= COPLANAR_COS_THRESHOLD) & (normal_travel_mm > 1e-9)
        )
    else:
        # |sin(angle_to_plane)| = |d_unit . n_unit|
        sin_plane = np.abs(np.einsum("ik,jk->ij", seg_unit, tri_unit_normals))
        non_parallel = (np.abs(det) > 1e-14) & (sin_plane >= _COPLANAR_SIN_THRESHOLD)
    if not np.any(non_parallel):
        return False, False

    safe_det = np.where(non_parallel, det, 1.0)
    inv_det = 1.0 / safe_det

    tvec = seg_p0[:, None, :] - tri_v0[None, :, :]
    u = np.einsum("ijk,ijk->ij", tvec, pvec) * inv_det
    qvec = np.cross(tvec, e1)
    v = np.einsum("ijk,ijk->ij", d, qvec) * inv_det
    t = np.einsum("ijk,ijk->ij", e2, qvec) * inv_det

    strict_eps = 1e-6
    strict_hit = (
        non_parallel
        & (t > strict_eps)
        & (t < 1.0 - strict_eps)
        & (u > strict_eps)
        & (v > strict_eps)
        & ((u + v) < 1.0 - strict_eps)
    )
    if np.any(strict_hit):
        return True, True

    touch_eps = 1e-5
    touch_hit = (
        non_parallel
        & (t >= -touch_eps)
        & (t <= 1.0 + touch_eps)
        & (u >= -touch_eps)
        & (v >= -touch_eps)
        & ((u + v) <= 1.0 + touch_eps)
    )
    return False, bool(np.any(touch_hit))


def _closed_shell(bvh: TriangleBVH) -> bool:
    """Parity can resolve ambiguous contacts only on a watertight shell."""
    if bvh._closed is None:
        bvh._closed = False
        if len(bvh.tris) >= 4 and len(bvh.tris) % 2 == 0:
            # OBJ exports can have separate vertex indices at a normal seam.
            _, indices = np.unique(bvh.tris.reshape(-1, 3).round(9), axis=0, return_inverse=True)
            faces = indices.reshape(-1, 3)
            edges = np.stack((faces, np.roll(faces, -1, axis=1)), axis=-1).reshape(-1, 2)
            edges.sort(axis=1)
            if np.all(edges[:, 0] != edges[:, 1]):
                counts = np.unique(edges, axis=0, return_counts=True)[1]
                bvh._closed = bool(np.all(counts == 2))
    return bvh._closed


def _coplanar_touch(
    a: np.ndarray, b: np.ndarray, normals_a: np.ndarray, normals_b: np.ndarray
) -> bool:
    """Separating-axis test in the common plane, including edge and vertex contact."""
    eps = 1e-8  # mm
    i, j = np.nonzero(np.abs(normals_a @ normals_b.T) >= 1.0 - 1e-12)
    if not len(i):
        return False
    separation = np.einsum("ij,ikj->ik", normals_a[i], b[j] - a[i, :1])
    reverse = np.einsum("ij,ikj->ik", normals_b[j], a[i] - b[j, :1])
    same_plane = (np.max(np.abs(separation), axis=1) <= eps) & (
        np.max(np.abs(reverse), axis=1) <= eps
    )
    if not same_plane.any():
        return False
    i, j = i[same_plane], j[same_plane]

    # Each edge defines an inward half-plane. The other triangle must have
    # at least one vertex in it, for all three edges of both triangles.
    def separated(p, q, normal):
        edges = np.roll(p, -1, axis=1) - p
        inward = np.cross(normal[:, None], edges)
        delta = q[:, None, :, :] - p[:, :, None, :]
        projection = np.einsum("ijk,ijlk->ijl", inward, delta)
        return (projection.max(axis=2) < -eps * np.linalg.norm(edges, axis=2)).any(axis=1)

    return bool(np.any(~separated(a[i], b[j], normals_a[i]) & ~separated(b[j], a[i], normals_b[j])))


def _leaf_pair_intersection(
    bvh_a: TriangleBVH,
    na: int,
    bvh_b: TriangleBVH,
    nb: int,
) -> tuple[bool, bool]:
    """Check segment-triangle intersections in both directions for one leaf pair."""
    sa = int(bvh_a.node_start[na])
    ea = sa + int(bvh_a.node_count[na])
    sb = int(bvh_b.node_start[nb])
    eb = sb + int(bvh_b.node_count[nb])

    tris_a = bvh_a.tris[sa:ea]
    tris_b = bvh_b.tris[sb:eb]

    # Edges of A against triangles of B
    p0_a = tris_a.reshape(-1, 3)
    p1_a = np.roll(tris_a, -1, axis=1).reshape(-1, 3)
    strict_ab, touch_ab = _segments_intersect_triangles(
        p0_a,
        p1_a - p0_a,
        bvh_b.v0[sb:eb],
        bvh_b.e1[sb:eb],
        bvh_b.e2[sb:eb],
        bvh_b.unit_normals[sb:eb],
        np.repeat(bvh_a.unit_normals[sa:ea], 3, axis=0),
    )
    if strict_ab:
        return True, True

    # Edges of B against triangles of A
    p0_b = tris_b.reshape(-1, 3)
    p1_b = np.roll(tris_b, -1, axis=1).reshape(-1, 3)
    strict_ba, touch_ba = _segments_intersect_triangles(
        p0_b,
        p1_b - p0_b,
        bvh_a.v0[sa:ea],
        bvh_a.e1[sa:ea],
        bvh_a.e2[sa:ea],
        bvh_a.unit_normals[sa:ea],
        np.repeat(bvh_b.unit_normals[sb:eb], 3, axis=0),
    )
    return strict_ba, touch_ab or touch_ba or _coplanar_touch(
        tris_a, tris_b, bvh_a.unit_normals[sa:ea], bvh_b.unit_normals[sb:eb]
    )


def _shared_face_interior(a: TriangleBVH, b: TriangleBVH, lo, hi) -> bool:
    """Probe narrow cuts that follow tessellation edges between coarse grid points."""
    # A facet centroid by itself may be a shared boundary. Step to both sides
    # (OBJ winding need not be consistent) and require a point inside *both*
    # shells. The offset exceeds the ray jitter but is below the AABB tolerance.
    for mesh, other in ((a, b), (b, a)):
        ids = np.flatnonzero(((mesh.tri_max >= lo) & (mesh.tri_min <= hi)).all(axis=1))
        for start in range(0, len(ids), 1024):
            chunk = ids[start : start + 1024]
            center = mesh.tris[chunk].mean(axis=1)
            step = mesh.unit_normals[chunk] * 5e-7
            points = np.vstack((center + step, center - step))
            points = points[((points > lo) & (points < hi)).all(axis=1)]
            inside = point_inside_bvh(points, other)
            if inside.any() and point_inside_bvh(points[inside], mesh).any():
                return True
    return False


def check_bvh_surface_intersection(bvh_a: TriangleBVH, bvh_b: TriangleBVH) -> tuple[bool, bool]:
    """Return (penetrating surfaces, boundary contact). Disjoint shells may nest."""
    leaf_pairs = _overlapping_leaf_pairs(bvh_a, bvh_b)
    has_touch = False
    for na, nb in leaf_pairs:
        strict_hit, touch_hit = _leaf_pair_intersection(bvh_a, na, bvh_b, nb)
        if strict_hit:
            return True, True
        if touch_hit:
            has_touch = True
    # A cut can lie exactly on a row of mesh edges (e.g. a bisected cylinder
    # with flush caps). Require contact *and* a common interior point. A pure
    # containment has no contact, and stacked caps have no overlap thickness.
    if has_touch:
        lo = np.maximum(bvh_a.aabb_min, bvh_b.aabb_min)
        hi = np.minimum(bvh_a.aabb_max, bvh_b.aabb_max)
        if (
            np.all(hi - lo > 1e-6)
            and _closed_shell(bvh_a)
            and _closed_shell(bvh_b)
            and (
                _shared_interior_sample([bvh_a], [bvh_b], lo, hi)
                or _shared_face_interior(bvh_a, bvh_b, lo, hi)
            )
        ):
            return True, True
    return False, has_touch


def point_inside_bvh(points: np.ndarray, bvh: TriangleBVH) -> np.ndarray:
    """Vectorized odd-even parity ray-casting (+X ray) against a :class:`TriangleBVH`.

    Args:
        points: ``(N, 3)`` array of 3D query points in millimetres.
        bvh: :class:`TriangleBVH` built from a closed triangle mesh.

    Returns:
        Boolean ``(N,)`` array where ``True`` indicates the point is inside the mesh.
    """
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    n_pts = pts.shape[0]
    if n_pts == 0 or bvh.empty:
        return np.zeros(n_pts, dtype=bool)

    # Quick AABB filter: points outside the root AABB are definitely outside.
    in_root = (
        (pts[:, 0] >= bvh.aabb_min[0])
        & (pts[:, 0] <= bvh.aabb_max[0])
        & (pts[:, 1] >= bvh.aabb_min[1])
        & (pts[:, 1] <= bvh.aabb_max[1])
        & (pts[:, 2] >= bvh.aabb_min[2])
        & (pts[:, 2] <= bvh.aabb_max[2])
    )
    active_idx = np.flatnonzero(in_root)
    if active_idx.size == 0:
        return np.zeros(n_pts, dtype=bool)

    # Tiny deterministic YZ perturbation avoids exact edge/diagonal degeneracies
    # on unjittered query points while keeping +X axis-aligned BVH culling exact.
    px = pts[active_idx, 0]
    py = pts[active_idx, 1] + 1.13e-9
    pz = pts[active_idx, 2] + 2.37e-9

    crossings = np.zeros(active_idx.size, dtype=np.int32)

    node_min = bvh.node_min
    node_max = bvh.node_max
    node_left = bvh.node_left
    node_right = bvh.node_right
    node_start = bvh.node_start
    node_count = bvh.node_count

    v0_all = bvh.v0
    e1_all = bvh.e1
    e2_all = bvh.e2
    tri_min_all = bvh.tri_min
    tri_max_all = bvh.tri_max

    # Traverse BVH maintaining the subset of point indices whose +X ray hits each node.
    stack: list[tuple[int, np.ndarray]] = [(0, np.arange(active_idx.size, dtype=np.int64))]
    while stack:
        node_idx, p_ids = stack.pop()
        if p_ids.size == 0:
            continue

        nmin = node_min[node_idx]
        nmax = node_max[node_idx]
        mask = (
            (py[p_ids] >= nmin[1])
            & (py[p_ids] <= nmax[1])
            & (pz[p_ids] >= nmin[2])
            & (pz[p_ids] <= nmax[2])
            & (px[p_ids] <= nmax[0])
        )
        p_ids = p_ids[mask]
        if p_ids.size == 0:
            continue

        cnt = int(node_count[node_idx])
        if cnt == 0:
            stack.append((int(node_left[node_idx]), p_ids))
            stack.append((int(node_right[node_idx]), p_ids))
            continue

        # Leaf: vectorized +X ray vs leaf triangles.
        start = int(node_start[node_idx])
        end = start + cnt

        # For ray direction d = (1, 0, 0):
        # pvec = d x e2 = (0, -e2_z, e2_y)
        # det = e1 . pvec = e1_z * e2_y - e1_y * e2_z
        v0 = v0_all[start:end]  # (T, 3)
        e1 = e1_all[start:end]  # (T, 3)
        e2 = e2_all[start:end]  # (T, 3)
        tmin = tri_min_all[start:end]
        tmax = tri_max_all[start:end]

        det = e1[:, 2] * e2[:, 1] - e1[:, 1] * e2[:, 2]  # (T,)
        valid_t = np.abs(det) > 1e-14
        if not np.any(valid_t):
            continue

        v0 = v0[valid_t]
        e1 = e1[valid_t]
        e2 = e2[valid_t]
        tmin = tmin[valid_t]
        tmax = tmax[valid_t]
        inv_det = 1.0 / det[valid_t]  # (T',)

        # Process in chunks to keep memory bounded if a leaf gets many rays.
        chunk_size = 4096
        for c0 in range(0, p_ids.size, chunk_size):
            sub_ids = p_ids[c0 : c0 + chunk_size]
            qx = px[sub_ids][:, None]  # (P, 1)
            qy = py[sub_ids][:, None]
            qz = pz[sub_ids][:, None]

            # Per-triangle YZ & X bbox cull
            tri_box = (
                (qy >= tmin[None, :, 1])
                & (qy <= tmax[None, :, 1])
                & (qz >= tmin[None, :, 2])
                & (qz <= tmax[None, :, 2])
                & (qx <= tmax[None, :, 0])
            )
            if not np.any(tri_box):
                continue

            ty = qy - v0[None, :, 1]
            tz = qz - v0[None, :, 2]

            # u = (tvec . pvec) * inv_det = (-ty * e2_z + tz * e2_y) * inv_det
            u = (tz * e2[None, :, 1] - ty * e2[None, :, 2]) * inv_det[None, :]
            # v = (d . (tvec x e1)) * inv_det = (ty * e1_z - tz * e1_y) * inv_det
            v = (ty * e1[None, :, 2] - tz * e1[None, :, 1]) * inv_det[None, :]

            in_tri = tri_box & (u >= 0.0) & (v >= 0.0) & ((u + v) <= 1.0)
            if not np.any(in_tri):
                continue

            # Hit X coordinate: x_hit = v0_x + u * e1_x + v * e2_x
            x_hit = v0[None, :, 0] + u * e1[None, :, 0] + v * e2[None, :, 0]
            hits = in_tri & (x_hit > qx)
            crossings[sub_ids] += hits.sum(axis=1, dtype=np.int32)

    result = np.zeros(n_pts, dtype=bool)
    result[active_idx] = (crossings & 1) == 1
    return result


def _points_inside_any(points: np.ndarray, bvhs: Sequence[TriangleBVH]) -> np.ndarray:
    """Return boolean mask of points inside the union of ``bvhs``."""
    n = points.shape[0]
    if n == 0 or not bvhs:
        return np.zeros(n, dtype=bool)
    inside = point_inside_bvh(points, bvhs[0])
    for bvh in bvhs[1:]:
        remaining = np.flatnonzero(~inside)
        if remaining.size == 0:
            break
        inside[remaining] = point_inside_bvh(points[remaining], bvh)
    return inside


def _has_coarse_containment(
    solids_a: Sequence[Solid3D],
    bvhs_a: Sequence[TriangleBVH],
    solids_b: Sequence[Solid3D],
    bvhs_b: Sequence[TriangleBVH],
    overlap_min: tuple[float, float, float],
    overlap_max: tuple[float, float, float],
) -> bool:
    """Detect full containment (where zero surface edges cross) via probe points."""
    dx = overlap_max[0] - overlap_min[0]
    dy = overlap_max[1] - overlap_min[1]
    dz = overlap_max[2] - overlap_min[2]
    if dx <= 1e-6 or dy <= 1e-6 or dz <= 1e-6:
        return False

    # 1. Probe centers of solids from B inside A, and solids from A inside B.
    centers_b = np.asarray([s.center_mm for s in solids_b], dtype=np.float64)
    if centers_b.size and np.any(_points_inside_any(centers_b, bvhs_a)):
        return True
    centers_a = np.asarray([s.center_mm for s in solids_a], dtype=np.float64)
    if centers_a.size and np.any(_points_inside_any(centers_a, bvhs_b)):
        return True

    return _shared_interior_sample(bvhs_a, bvhs_b, overlap_min, overlap_max)


def _shared_interior_sample(bvhs_a, bvhs_b, overlap_min, overlap_max) -> bool:
    """Test both closed solids at the same locations inside a positive overlap box."""
    dx, dy, dz = np.subtract(overlap_max, overlap_min)
    # Jittered probe grid inside the overlap AABB (reference ``coarseOverlap``:
    #    cell = max(maxDim / 8, 0.05 mm), 1..9 samples per axis).
    cell = max(max(dx, dy, dz) / 8.0, _COARSE_MIN_CELL_MM)
    nx = max(1, min(_COARSE_MAX_SAMPLES, math.ceil(dx / cell)))
    ny = max(1, min(_COARSE_MAX_SAMPLES, math.ceil(dy / cell)))
    nz = max(1, min(_COARSE_MAX_SAMPLES, math.ceil(dz / cell)))
    jx, jy, jz = VOXEL_JITTER
    xs = overlap_min[0] + (np.arange(nx, dtype=np.float64) + jx) * (dx / nx)
    ys = overlap_min[1] + (np.arange(ny, dtype=np.float64) + jy) * (dy / ny)
    zs = overlap_min[2] + (np.arange(nz, dtype=np.float64) + jz) * (dz / nz)
    gx, gy, gz = np.meshgrid(xs, ys, zs, indexing="ij")
    probe = np.column_stack((gx.ravel(), gy.ravel(), gz.ravel()))

    in_a = _points_inside_any(probe, bvhs_a)
    if not np.any(in_a):
        return False
    return bool(np.any(_points_inside_any(probe[in_a], bvhs_b)))


def estimate_shared_volume_mm3(
    bvhs_a: Sequence[TriangleBVH],
    bvhs_b: Sequence[TriangleBVH],
    overlap_min: tuple[float, float, float],
    overlap_max: tuple[float, float, float],
    *,
    min_step_mm: float = VOXEL_MIN_STEP_MM,
    max_step_mm: float = VOXEL_MAX_STEP_MM,
    jitter: tuple[float, float, float] = VOXEL_JITTER,
) -> float:
    """Estimate shared volume (mm^3) of two component solid sets via adaptive voxel ray-casting."""
    dx = overlap_max[0] - overlap_min[0]
    dy = overlap_max[1] - overlap_min[1]
    dz = overlap_max[2] - overlap_min[2]
    if dx <= 1e-9 or dy <= 1e-9 or dz <= 1e-9:
        return 0.0

    box_vol = dx * dy * dz
    raw_step = (box_vol / _TARGET_VOXELS) ** (1.0 / 3.0)
    step = min(max_step_mm, max(min_step_mm, raw_step))

    nx = max(1, int(math.ceil(dx / step)))
    ny = max(1, int(math.ceil(dy / step)))
    nz = max(1, int(math.ceil(dz / step)))

    # Cap total voxels for very large overlap boxes so runtime stays bounded.
    total_voxels = nx * ny * nz
    if total_voxels > _MAX_VOXELS:
        scale = (total_voxels / _MAX_VOXELS) ** (1.0 / 3.0)
        nx = max(1, int(math.floor(nx / scale)))
        ny = max(1, int(math.floor(ny / scale)))
        nz = max(1, int(math.floor(nz / scale)))

    sx = dx / nx
    sy = dy / ny
    sz = dz / nz
    voxel_vol = sx * sy * sz

    jx, jy, jz = jitter
    xs = overlap_min[0] + (np.arange(nx, dtype=np.float64) + jx) * sx
    ys = overlap_min[1] + (np.arange(ny, dtype=np.float64) + jy) * sy
    zs = overlap_min[2] + (np.arange(nz, dtype=np.float64) + jz) * sz
    gx, gy, gz = np.meshgrid(xs, ys, zs, indexing="ij")
    pts = np.column_stack((gx.ravel(), gy.ravel(), gz.ravel()))

    in_a = _points_inside_any(pts, bvhs_a)
    if not np.any(in_a):
        return 0.0
    in_both = _points_inside_any(pts[in_a], bvhs_b)
    return float(int(np.count_nonzero(in_both)) * voxel_vol)


# ---------------------------------------------------------------------------
# Stage 4: Full 3D collision, height, coverage, and boundary audit
# ---------------------------------------------------------------------------


def _points_in_ring_2d(pts_xy: np.ndarray, ring: Sequence[tuple[float, float]]) -> np.ndarray:
    """Pure-NumPy 2D ray-casting point-in-polygon (including boundary within 1e-6 mm)."""
    n_pts = pts_xy.shape[0]
    if len(ring) < 3 or n_pts == 0:
        return np.zeros(n_pts, dtype=bool)
    poly = np.asarray(ring, dtype=np.float64)
    if np.allclose(poly[0], poly[-1]):
        poly = poly[:-1]
    m = poly.shape[0]
    if m < 3:
        return np.zeros(n_pts, dtype=bool)
    px = pts_xy[:, 0:1]
    py = pts_xy[:, 1:2]
    x1 = poly[:, 0][None, :]
    y1 = poly[:, 1][None, :]
    x2 = np.roll(poly[:, 0], -1)[None, :]
    y2 = np.roll(poly[:, 1], -1)[None, :]

    # Boundary distance check
    dx = x2 - x1
    dy = y2 - y1
    seg_len2 = np.maximum(dx * dx + dy * dy, 1.0e-18)
    t = np.clip(((px - x1) * dx + (py - y1) * dy) / seg_len2, 0.0, 1.0)
    proj_x = x1 + t * dx
    proj_y = y1 + t * dy
    on_edge = np.any((px - proj_x) ** 2 + (py - proj_y) ** 2 <= 1.0e-12, axis=1)

    cond = (y1 > py) != (y2 > py)
    x_int = x1 + (py - y1) * dx / np.where(cond, y2 - y1, 1.0)
    crossings = np.count_nonzero(cond & (px < x_int), axis=1)
    return (crossings % 2 == 1) | on_edge


def _points_to_ring_distance_2d(
    pts_xy: np.ndarray, ring: Sequence[tuple[float, float]]
) -> np.ndarray:
    """Minimum Euclidean distance from each 2D point to a closed polygon ring."""
    poly = np.asarray(ring, dtype=np.float64)
    if np.allclose(poly[0], poly[-1]):
        poly = poly[:-1]
    px = pts_xy[:, 0:1]
    py = pts_xy[:, 1:2]
    x1 = poly[:, 0][None, :]
    y1 = poly[:, 1][None, :]
    x2 = np.roll(poly[:, 0], -1)[None, :]
    y2 = np.roll(poly[:, 1], -1)[None, :]
    dx = x2 - x1
    dy = y2 - y1
    seg_len2 = np.maximum(dx * dx + dy * dy, 1.0e-18)
    t = np.clip(((px - x1) * dx + (py - y1) * dy) / seg_len2, 0.0, 1.0)
    dist2 = (px - (x1 + t * dx)) ** 2 + (py - (y1 + t * dy)) ** 2
    return np.sqrt(np.min(dist2, axis=1))


def _outline_overhang_mm(
    solids: Sequence[Solid3D],
    outline: Any,
) -> float:
    """Compute maximum 2D overhang (mm) of component vertices outside `BoardOutline`."""
    ext = getattr(outline, "exterior_mm", ())
    if len(ext) < 3:
        return 0.0
    cuts = getattr(outline, "cutouts_mm", ())
    pts_list = [s.vertices[:, :2] for s in solids if s.vertices.shape[0] > 0]
    if not pts_list:
        return 0.0
    pts_xy = np.unique(np.vstack(pts_list), axis=0)
    in_ext = _points_in_ring_2d(pts_xy, ext)
    max_over = 0.0
    if not np.all(in_ext):
        out_pts = pts_xy[~in_ext]
        max_over = max(max_over, float(np.max(_points_to_ring_distance_2d(out_pts, ext))))
    in_valid = in_ext
    for cut in cuts:
        if len(cut) < 3:
            continue
        in_cut = in_valid & _points_in_ring_2d(pts_xy, cut)
        if np.any(in_cut):
            cut_pts = pts_xy[in_cut]
            max_over = max(max_over, float(np.max(_points_to_ring_distance_2d(cut_pts, cut))))
    return max_over


def _union_aabb(
    solids: Sequence[Solid3D],
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    min_x = min(s.aabb_min[0] for s in solids)
    min_y = min(s.aabb_min[1] for s in solids)
    min_z = min(s.aabb_min[2] for s in solids)
    max_x = max(s.aabb_max[0] for s in solids)
    max_y = max(s.aabb_max[1] for s in solids)
    max_z = max(s.aabb_max[2] for s in solids)
    return (min_x, min_y, min_z), (max_x, max_y, max_z)


def audit_collision_3d(
    mesh: Mesh3DSnapshot,
    *,
    anchors: Sequence[Component3DAnchor] | None = None,
    board: BoardGeometry | None = None,
    strict: bool = False,
    weld_tolerance_mm: float = WELD_TOLERANCE_MM,
    pad_expand_mm: float = PAD_EXPAND_MM,
    origin_tiebreak_cap_mm: float = ORIGIN_TIEBREAK_CAP_MM,
    opposite_side_penalty_mm: float = OPPOSITE_SIDE_PENALTY_MM,
    attribution_threshold_mm: float = ATTRIBUTION_THRESHOLD_MM,
    intersection_volume_threshold_mm3: float = INTERSECTION_VOLUME_THRESHOLD_MM3,
    height_sink_mm: float = HEIGHT_SINK_MM,
    height_float_mm: float = HEIGHT_FLOAT_MM,
    out_of_board_tolerance_mm: float = OUT_OF_BOARD_TOLERANCE_MM,
) -> Collision3DResult:
    """Run full deterministic 3D collision, height, boundary, and model-coverage checks.

    Either ``anchors`` or ``board`` (or both) may be supplied; if ``anchors`` is
    omitted and ``board`` is provided, anchors are derived via
    :func:`anchors_from_board`.
    """
    resolved_anchors: list[Component3DAnchor]
    if anchors is not None:
        resolved_anchors = list(anchors)
    elif board is not None:
        resolved_anchors = anchors_from_board(board)
    else:
        resolved_anchors = []

    check_solver_cancelled()
    solids = segment_solids(mesh, weld_tolerance_mm=weld_tolerance_mm)
    check_solver_cancelled()
    board_surface, comp_solids = identify_board_solid(solids)

    check_solver_cancelled()
    mapped_solids, unmapped_entries = attribute_solids(
        comp_solids,
        resolved_anchors,
        board_surface,
        pad_expand_mm=pad_expand_mm,
        origin_tiebreak_cap_mm=origin_tiebreak_cap_mm,
        opposite_side_penalty_mm=opposite_side_penalty_mm,
        threshold_mm=attribution_threshold_mm,
    )

    warn_or_err = "error" if strict else "warning"
    findings: list[Collision3DFinding] = []

    # 1. NO_3D_MODEL coverage check (distinguishing no-model vs not-exported)
    missing_model_refs: list[str] = []
    not_exported_refs: list[str] = []
    anchor_by_ref: dict[str, Component3DAnchor] = {}
    for anchor in sorted(resolved_anchors, key=lambda a: a.refdes):
        anchor_by_ref[anchor.refdes] = anchor
        if anchor.refdes in mapped_solids:
            continue
        side_norm = _normalize_side(anchor.layer)
        side_zh = "顶层" if side_norm == "top" else "底层"
        if not anchor.has_model:
            reason = "no-model"
            missing_model_refs.append(anchor.refdes)
            msg = (
                f"{anchor.refdes} has no 3D model bound (no-model); "
                "excluded from 3D collision coverage."
            )
            fix = f"Bind a 3D model UUID to {anchor.refdes} in the device metadata and re-export."
            msg_zh = (
                f"器件 {anchor.refdes}（{side_zh}，坐标 ({anchor.x_mm:.2f}, {anchor.y_mm:.2f} mm)）"
                "未绑定 3D 模型，未纳入三维实体干涉覆盖范围。"
            )
            fix_zh = f"在嘉立创 EDA 器件属性中为 {anchor.refdes} 绑定匹配的 3D 模型后重新核验。"
        else:
            reason = "not-exported"
            not_exported_refs.append(anchor.refdes)
            msg = (
                f"{anchor.refdes} binds 3D model '{anchor.model_uuid}' but no matching solid "
                "was found in the exported OBJ (not-exported)."
            )
            fix = (
                f"Verify the 3D model for {anchor.refdes} loads in the EDA client "
                "and re-export OBJ."
            )
            msg_zh = (
                f"器件 {anchor.refdes}（{side_zh}，坐标 ({anchor.x_mm:.2f}, {anchor.y_mm:.2f} mm)）"
                f"已登记 3D 模型标识（{anchor.model_title or anchor.model_uuid}），"
                "但导出网格中未找到对应实体。"
            )
            fix_zh = f"在嘉立创 EDA 3D 预览中确认 {anchor.refdes} 模型已正常加载并重新导出核验。"

        loc_z = (
            board_surface.top_z_mm
            if board_surface is not None and side_norm == "top"
            else (board_surface.bottom_z_mm if board_surface is not None else 0.0)
        )
        findings.append(
            Collision3DFinding(
                code="NO_3D_MODEL",
                severity=warn_or_err,
                message=msg,
                fix=fix,
                refs=(anchor.refdes,),
                location_mm=(anchor.x_mm, anchor.y_mm, loc_z),
                metrics={
                    "category": "missing_model",
                    "category_label_zh": "3D 模型缺失/未绑定",
                    "reason": reason,
                    "model_uuid": anchor.model_uuid,
                    "model_title": anchor.model_title,
                    "layer": side_norm,
                    "message_zh": msg_zh,
                    "fix_zh": fix_zh,
                },
            )
        )

    # 2. UNMAPPED solids
    unmapped_solid_ids: list[int] = []
    for solid, nearest_score in unmapped_entries:
        unmapped_solid_ids.append(solid.solid_id)
        sc = solid.center_mm
        near_zh = (
            f"，距最近器件焊盘评分 {nearest_score:.2f} mm > "
            f"归属阈值 {attribution_threshold_mm:.2f} mm"
            if nearest_score is not None
            else ""
        )
        findings.append(
            Collision3DFinding(
                code="UNMAPPED",
                severity=warn_or_err,
                message=(
                    f"3D solid #{solid.solid_id} could not be attributed to any placed component "
                    f"(threshold <= {attribution_threshold_mm:.2f} mm)."
                ),
                fix=(
                    "Check component origin/footprint alignment or stale 3D bodies "
                    "in the OBJ export."
                ),
                refs=(),
                location_mm=sc,
                metrics={
                    "category": "unmapped",
                    "category_label_zh": "未归属实体",
                    "solid_id": solid.solid_id,
                    "xy_area_mm2": round(solid.xy_area_mm2, 4),
                    "volume_mm3": round(solid.volume_mm3, 6),
                    "nearest_distance_mm": (
                        round(nearest_score, 4) if nearest_score is not None else None
                    ),
                    "message_zh": (
                        f"独立 3D 实体网格 #{solid.solid_id}"
                        f"（中心 ({sc[0]:.2f}, {sc[1]:.2f}, {sc[2]:.2f} mm)，"
                        f"体积 {solid.volume_mm3:.3f} mm³）未能归属到任何已贴装器件{near_zh}。"
                    ),
                    "fix_zh": (
                        "检查自由放置的结构件 3D 模型、器件封装原点偏移或导出的残留三维网格。"
                    ),
                },
            )
        )

    # Precompute per-component AABBs and per-solid BVHs
    mapped_refs = sorted(mapped_solids.keys())
    comp_aabbs: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {}
    comp_bvhs: dict[str, list[TriangleBVH]] = {}
    for ref in mapped_refs:
        check_solver_cancelled()
        c_solids = mapped_solids[ref]
        comp_aabbs[ref] = _union_aabb(c_solids)
        comp_bvhs[ref] = [TriangleBVH(s.vertices, s.faces) for s in c_solids]

    # 3. Pairwise 3D INTERSECTION & TOUCH checks
    for i in range(len(mapped_refs)):
        check_solver_cancelled()
        ref_a = mapped_refs[i]
        a_min, a_max = comp_aabbs[ref_a]
        bvhs_a = comp_bvhs[ref_a]
        solids_a = mapped_solids[ref_a]
        for j in range(i + 1, len(mapped_refs)):
            ref_b = mapped_refs[j]
            b_min, b_max = comp_aabbs[ref_b]
            if not _aabb_overlap(a_min, a_max, b_min, b_max, eps=1e-5):
                continue

            bvhs_b = comp_bvhs[ref_b]
            solids_b = mapped_solids[ref_b]

            has_crossing = False
            has_touch = False
            for ba in bvhs_a:
                for bb in bvhs_b:
                    if not _aabb_overlap(
                        ba.aabb_min, ba.aabb_max, bb.aabb_min, bb.aabb_max, eps=1e-5
                    ):
                        continue
                    c_hit, t_hit = check_bvh_surface_intersection(ba, bb)
                    if c_hit:
                        has_crossing = True
                        has_touch = True
                        break
                    if t_hit:
                        has_touch = True
                if has_crossing:
                    break

            ov_min = (
                max(a_min[0], b_min[0]),
                max(a_min[1], b_min[1]),
                max(a_min[2], b_min[2]),
            )
            ov_max = (
                min(a_max[0], b_max[0]),
                min(a_max[1], b_max[1]),
                min(a_max[2], b_max[2]),
            )
            ov_center = (
                0.5 * (ov_min[0] + ov_max[0]),
                0.5 * (ov_min[1] + ov_max[1]),
                0.5 * (ov_min[2] + ov_max[2]),
            )

            has_containment = False
            if not has_crossing:
                has_containment = _has_coarse_containment(
                    solids_a, bvhs_a, solids_b, bvhs_b, ov_min, ov_max
                )

            if not has_crossing and not has_containment and not has_touch:
                continue

            shared_vol = 0.0
            if has_crossing or has_containment:
                shared_vol = estimate_shared_volume_mm3(bvhs_a, bvhs_b, ov_min, ov_max)

            if shared_vol > intersection_volume_threshold_mm3:
                findings.append(
                    Collision3DFinding(
                        code="INTERSECTION",
                        severity="error",
                        message=(
                            f"3D body intersection between {ref_a} and {ref_b} "
                            f"(shared volume ~{shared_vol:.4f} mm^3)."
                        ),
                        fix=(
                            "Increase placement spacing or adjust orientation/height "
                            f"of {ref_a} and {ref_b}."
                        ),
                        refs=(ref_a, ref_b),
                        location_mm=ov_center,
                        metrics={
                            "category": "overlap",
                            "category_label_zh": "实体交叠干涉",
                            "shared_volume_mm3": round(shared_vol, 6),
                            "surface_crossing": has_crossing,
                            "containment": has_containment,
                            "overlap_aabb_min": [round(v, 4) for v in ov_min],
                            "overlap_aabb_max": [round(v, 4) for v in ov_max],
                            "message_zh": (
                                f"器件 {ref_a} 与 {ref_b} 发生三维实体交叠穿透"
                                f"（交叠中心 ({ov_center[0]:.2f}, {ov_center[1]:.2f}, "
                                f"{ov_center[2]:.2f} mm)，"
                                f"共享干涉体积约 {shared_vol:.4f} mm³）。"
                            ),
                            "fix_zh": (
                                f"增大 {ref_a} 与 {ref_b} 的摆放间距，"
                                "或调整旋转朝向与三维封装高度偏移。"
                            ),
                        },
                    )
                )
            else:
                findings.append(
                    Collision3DFinding(
                        code="TOUCH",
                        severity=warn_or_err,
                        message=(
                            f"3D surface touch between {ref_a} and {ref_b} "
                            f"(shared volume {shared_vol:.6f} mm^3 "
                            f"<= {intersection_volume_threshold_mm3} mm^3)."
                        ),
                        fix=f"Add mechanical assembly clearance between {ref_a} and {ref_b}.",
                        refs=(ref_a, ref_b),
                        location_mm=ov_center,
                        metrics={
                            "category": "contact",
                            "category_label_zh": "安全间距/接触告警",
                            "shared_volume_mm3": round(shared_vol, 6),
                            "surface_crossing": has_crossing,
                            "containment": has_containment,
                            "overlap_aabb_min": [round(v, 4) for v in ov_min],
                            "overlap_aabb_max": [round(v, 4) for v in ov_max],
                            "message_zh": (
                                f"器件 {ref_a} 与 {ref_b} 三维外壳表面零间隙接触/擦碰"
                                f"（接触位置 ({ov_center[0]:.2f}, {ov_center[1]:.2f}, "
                                f"{ov_center[2]:.2f} mm)，"
                                f"共享体积 {shared_vol:.6f} mm³ ≤ "
                                f"{intersection_volume_threshold_mm3} mm³）。"
                            ),
                            "fix_zh": f"在 {ref_a} 与 {ref_b} 之间预留贴装与公差安全装配间隙。",
                        },
                    )
                )

    # 4. HEIGHT (sink / float) & OUT_OF_BOARD checks
    if board_surface is not None:
        bx0, by0 = board_surface.aabb_min[0], board_surface.aabb_min[1]
        bx1, by1 = board_surface.aabb_max[0], board_surface.aabb_max[1]

        # Collect drilled hole cylinders per refdes (and board-wide unref'd holes) so
        # through-hole pins / alignment pegs passing through drill holes are not
        # misclassified as component-body Z-sink into the substrate.
        holes_by_ref: dict[str, list[tuple[float, float, float]]] = {}
        global_holes: list[tuple[float, float, float]] = []
        if board is not None:
            for p in board.pads:
                if p.drill_mm > 0.0 or len(p.drill_outline_mm) >= 3:
                    if len(p.drill_outline_mm) >= 3:
                        xs_h = [pt[0] for pt in p.drill_outline_mm]
                        ys_h = [pt[1] for pt in p.drill_outline_mm]
                        hr = 0.5 * math.hypot(max(xs_h) - min(xs_h), max(ys_h) - min(ys_h))
                    else:
                        hr = 0.5 * float(p.drill_mm)
                    entry = (float(p.x_mm), float(p.y_mm), hr + 0.25)
                    if p.refdes:
                        holes_by_ref.setdefault(p.refdes, []).append(entry)
                    else:
                        global_holes.append(entry)

        valid_2d_outline = (
            board.outline
            if (board is not None and board.outline is not None and len(board.outline.exterior_mm) >= 3)
            else None
        )

        for ref in mapped_refs:
            c_min, c_max = comp_aabbs[ref]
            c_center = (
                0.5 * (c_min[0] + c_max[0]),
                0.5 * (c_min[1] + c_max[1]),
                0.5 * (c_min[2] + c_max[2]),
            )
            anchor = anchor_by_ref.get(ref)
            side = _normalize_side(anchor.layer) if anchor is not None else "top"
            side_zh = "顶层" if side == "top" else "底层"
            ref_solids = mapped_solids[ref]
            body = min(
                ref_solids, key=lambda s: (-s.xy_area_mm2, -s.volume_mm3, s.solid_id)
            )
            ref_holes = list(holes_by_ref.get(ref, ())) + global_holes

            def _solid_seating_clearance(
                s: Solid3D,
                _ref_holes=ref_holes,
                _side: str = side,
            ) -> float:
                verts = s.vertices
                if _ref_holes and verts.shape[0] > 0:
                    keep = np.ones(verts.shape[0], dtype=bool)
                    vx = verts[:, 0]
                    vy = verts[:, 1]
                    for hx, hy, hr in _ref_holes:
                        keep &= (vx - hx) ** 2 + (vy - hy) ** 2 > hr * hr
                    if np.any(keep):
                        z_vals = verts[keep, 2]
                        return (
                            float(np.min(z_vals)) - board_surface.top_z_mm
                            if _side == "top"
                            else board_surface.bottom_z_mm - float(np.max(z_vals))
                        )
                return (
                    s.aabb_min[2] - board_surface.top_z_mm
                    if _side == "top"
                    else board_surface.bottom_z_mm - s.aabb_max[2]
                )

            surface_z = board_surface.top_z_mm if side == "top" else board_surface.bottom_z_mm
            solid_clearances = [_solid_seating_clearance(s) for s in ref_solids]
            sink_clearance_mm = min(solid_clearances)
            # For multi-solid components (e.g. QFP/SOIC body + seated gull-wing leads),
            # the component floats only if NONE of its solids seat on the board surface.
            float_clearance_mm = min(solid_clearances)
            clearance_mm = (
                sink_clearance_mm if sink_clearance_mm < height_sink_mm else float_clearance_mm
            )

            if clearance_mm < height_sink_mm:
                findings.append(
                    Collision3DFinding(
                        code="HEIGHT",
                        severity=warn_or_err,
                        message=(
                            f"{ref} ({side}) sinks {abs(clearance_mm):.3f} mm into the board "
                            f"(clearance {clearance_mm:.3f} mm < {height_sink_mm:.2f} mm)."
                        ),
                        fix=(
                            f"Adjust the 3D model Z-offset for {ref} so its seating plane "
                            "aligns with the board surface."
                        ),
                        refs=(ref,),
                        location_mm=c_center,
                        metrics={
                            "category": "contact",
                            "category_label_zh": "安全间距/接触告警",
                            "kind": "sink",
                            "clearance_mm": round(clearance_mm, 4),
                            "layer": side,
                            "board_surface_z_mm": round(surface_z, 4),
                            "body_solid_id": body.solid_id,
                            "message_zh": (
                                f"器件 {ref}（{side_zh}，"
                                f"坐标 ({c_center[0]:.2f}, {c_center[1]:.2f} mm)）"
                                f"三维本体下沉侵入板材 {abs(clearance_mm):.3f} mm"
                                f"（板面间隙 {clearance_mm:.3f} mm < {height_sink_mm:.2f} mm）。"
                            ),
                            "fix_zh": (
                                f"校准 {ref} 的 3D 模型 Z 轴贴装偏移，使器件底面与 PCB 板面平齐。"
                            ),
                        },
                    )
                )
            elif clearance_mm > height_float_mm:
                findings.append(
                    Collision3DFinding(
                        code="HEIGHT",
                        severity=warn_or_err,
                        message=(
                            f"{ref} ({side}) floats {clearance_mm:.3f} mm above the board "
                            f"(> {height_float_mm:.2f} mm)."
                        ),
                        fix=f"Lower the 3D model Z-offset for {ref} to seat on the board surface.",
                        refs=(ref,),
                        location_mm=c_center,
                        metrics={
                            "category": "contact",
                            "category_label_zh": "安全间距/接触告警",
                            "kind": "float",
                            "clearance_mm": round(clearance_mm, 4),
                            "layer": side,
                            "board_surface_z_mm": round(surface_z, 4),
                            "body_solid_id": body.solid_id,
                            "message_zh": (
                                f"器件 {ref}（{side_zh}，"
                                f"坐标 ({c_center[0]:.2f}, {c_center[1]:.2f} mm)）"
                                f"三维本体悬空浮高 {clearance_mm:.3f} mm"
                                f"（超过上限 {height_float_mm:.2f} mm）。"
                            ),
                            "fix_zh": (
                                f"检查并下调 {ref} 的 3D 模型 Z 轴偏移高度，使其贴合 PCB 表面。"
                            ),
                        },
                    )
                )

            aabb_overhang = max(bx0 - c_min[0], c_max[0] - bx1, by0 - c_min[1], c_max[1] - by1, 0.0)
            poly_overhang = (
                _outline_overhang_mm(ref_solids, valid_2d_outline)
                if valid_2d_outline is not None
                else 0.0
            )
            overhang_mm = max(aabb_overhang, poly_overhang)
            if overhang_mm > out_of_board_tolerance_mm:
                findings.append(
                    Collision3DFinding(
                        code="OUT_OF_BOARD",
                        severity=warn_or_err,
                        message=(
                            f"{ref} extends {overhang_mm:.3f} mm beyond the board outline "
                            f"(tolerance {out_of_board_tolerance_mm:.2f} mm)."
                        ),
                        fix=(
                            "Verify intended overhang (e.g. edge connector) or move "
                            f"{ref} inside the board outline."
                        ),
                        refs=(ref,),
                        location_mm=c_center,
                        metrics={
                            "category": "contact",
                            "category_label_zh": "安全间距/接触告警",
                            "overhang_mm": round(overhang_mm, 4),
                            "component_aabb_xy": [
                                round(c_min[0], 4),
                                round(c_min[1], 4),
                                round(c_max[0], 4),
                                round(c_max[1], 4),
                            ],
                            "board_aabb_xy": [
                                round(bx0, 4),
                                round(by0, 4),
                                round(bx1, 4),
                                round(by1, 4),
                            ],
                            "message_zh": (
                                f"器件 {ref}（{side_zh}，"
                                f"坐标 ({c_center[0]:.2f}, {c_center[1]:.2f} mm)）"
                                f"三维外壳超出板边 {overhang_mm:.3f} mm"
                                f"（容差 {out_of_board_tolerance_mm:.2f} mm）。"
                            ),
                            "fix_zh": (
                                f"确认 {ref} 是否为有意伸出板边的连接器结构，"
                                "否则请移回板框范围内。"
                            ),
                        },
                    )
                )

    total_components = len(resolved_anchors)
    covered_components = sum(1 for a in resolved_anchors if a.refdes in mapped_solids)
    coverage_ratio = covered_components / total_components if total_components > 0 else 1.0

    error_count = sum(1 for f in findings if f.severity == "error")
    warning_count = sum(1 for f in findings if f.severity == "warning")

    # Mirrors the GateReport verdict: any remaining warning (TOUCH / HEIGHT /
    # OUT_OF_BOARD / UNMAPPED / NO_3D_MODEL) or incomplete coverage is
    # conditional, never a silent pass.
    if error_count > 0:
        verdict_status = "fail"
    elif warning_count > 0 or coverage_ratio < 1.0:
        verdict_status = "conditional"
    else:
        verdict_status = "pass"

    return Collision3DResult(
        findings=findings,
        board=board_surface,
        solids_count=len(solids),
        mapped_components={
            ref: [s.solid_id for s in s_list] for ref, s_list in mapped_solids.items()
        },
        unmapped_solid_ids=unmapped_solid_ids,
        missing_model_refs=missing_model_refs,
        not_exported_refs=not_exported_refs,
        total_components=total_components,
        covered_components=covered_components,
        coverage_ratio=coverage_ratio,
        strict=strict,
        error_count=error_count,
        warning_count=warning_count,
        verdict_status=verdict_status,
        passed=(error_count == 0),
    )


# ---------------------------------------------------------------------------
# Gate contract entry point (``eprjphys ci collision``)
# ---------------------------------------------------------------------------

GATE_NAME = "collision"
STRICT_CODES: frozenset[str] = frozenset(
    {"NO_3D_MODEL", "TOUCH", "HEIGHT", "OUT_OF_BOARD", "UNMAPPED"}
)


def _gate_finding(finding: Collision3DFinding) -> GateFinding:
    metrics = dict(finding.metrics)
    layer = metrics.get("layer") if isinstance(metrics.get("layer"), str) else None
    at_mm = None
    if finding.location_mm is not None:
        at_mm = (finding.location_mm[0], finding.location_mm[1])
        metrics["z_mm"] = finding.location_mm[2]
    return GateFinding(
        code=finding.code,
        severity=finding.severity,
        message=finding.message,
        fix=finding.fix,
        refdes=finding.refs,
        layer=layer,
        at_mm=at_mm,
        metrics=metrics,
    )


def run_collision_3d(
    mesh: Mesh3DSnapshot | None,
    anchors: Sequence[Component3DAnchor] | None = None,
    *,
    board: BoardGeometry | None = None,
    strict: bool = False,
    scope: str = "",
) -> dict[str, Any]:
    """Run the 3D collision gate and return the shared ``GateReport`` dict.

    Findings are produced at their default severity and ``strict`` promotes
    ``NO_3D_MODEL`` / ``TOUCH`` / ``HEIGHT`` / ``OUT_OF_BOARD`` / ``UNMAPPED``
    warnings to errors (``INTERSECTION`` is always an error). Without strict,
    a missing model keeps the verdict at ``conditional``. ``summary`` carries
    ``coverage_ratio`` in ``[0, 1]`` plus component/solid counts; a mesh with
    no solids yields a not-runnable report.
    """
    if mesh is None or mesh.face_count == 0:
        return not_runnable_report(GATE_NAME, "3D mesh has no triangles to audit.", scope=scope)
    if anchors is None and board is None:
        return not_runnable_report(
            GATE_NAME,
            "No component placement data (anchors or board) to attribute 3D solids.",
            scope=scope,
        )

    result = audit_collision_3d(mesh, anchors=anchors, board=board, strict=False)
    if result.board is None:
        return not_runnable_report(GATE_NAME, "3D mesh has no solids to audit.", scope=scope)

    report = GateReport(GATE_NAME, scope=scope, strict=strict, strict_codes=STRICT_CODES)
    report.extend(_gate_finding(f) for f in result.findings)
    cc = result.category_counts
    report.summary(
        coverage_ratio=result.coverage_ratio,
        components=result.total_components,
        matched=result.covered_components,
        solids=max(0, result.solids_count - 1),
        intersections=cc["overlap"],
        touches=cc["touch"],
        clearance_contacts=cc["contact"],
        missing_models=cc["missing_model"],
        missing_no_model=len(result.missing_model_refs),
        missing_not_exported=len(result.not_exported_refs),
        unmapped_solids=len(result.unmapped_solid_ids),
        category_counts=cc,
        summary_labels_zh=result.summary_labels_zh,
    )
    report.set_extra(
        board_3d=result.board.to_dict(),
        mapped_components={
            ref: sorted(ids) for ref, ids in sorted(result.mapped_components.items())
        },
        missing=sorted(result.missing_model_refs + result.not_exported_refs),
    )
    return report.build()


__all__ = [
    "ATTRIBUTION_THRESHOLD_MM",
    "GATE_NAME",
    "STRICT_CODES",
    "run_collision_3d",
    "COPLANAR_COS_THRESHOLD",
    "HEIGHT_FLOAT_MM",
    "HEIGHT_SINK_MM",
    "INTERSECTION_VOLUME_THRESHOLD_MM3",
    "OPPOSITE_SIDE_PENALTY_MM",
    "ORIGIN_TIEBREAK_CAP_MM",
    "OUT_OF_BOARD_TOLERANCE_MM",
    "PAD_EXPAND_MM",
    "VOXEL_JITTER",
    "VOXEL_MAX_STEP_MM",
    "VOXEL_MIN_STEP_MM",
    "WELD_TOLERANCE_MM",
    "BoardSurface3D",
    "Collision3DFinding",
    "Collision3DResult",
    "Solid3D",
    "TriangleBVH",
    "anchors_from_board",
    "attribute_solids",
    "audit_collision_3d",
    "check_bvh_surface_intersection",
    "estimate_shared_volume_mm3",
    "identify_board_solid",
    "point_inside_bvh",
    "segment_solids",
]
