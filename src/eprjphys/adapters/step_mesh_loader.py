"""ISO 10303-21 STEP (AP203 / AP214 / AP242) assembly loader producing :class:`Solid3D`.

Supports two backends:
1. Optional OpenCASCADE Python bindings (``OCP``, installed via ``eprjphys[cad]``)
   using ``STEPCAFControl_Reader`` and ``BRepMesh_IncrementalMesh`` for full curved
   B-rep assemblies with names, colors, and nested transforms.
2. Pure-Python ISO 10303-21 Part-21 parser fallback for planar/polyhedral
   ``PRODUCT_DEFINITION`` / ``NEXT_ASSEMBLY_USAGE_OCCURRENCE`` / ``MANIFOLD_SOLID_BREP``
   assemblies. When curved B-rep surfaces are encountered without ``OCP``, raises
   :class:`StepCadExtraRequiredError`.
"""

from __future__ import annotations

import importlib
import math
import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from eprjphys.core.solid_3d import (
    WELD_TOLERANCE_MM,
    Solid3D,
    check_solid_manifold,
)
from eprjphys.core.solid_3d import (
    signed_tetrahedral_volume as _signed_tetrahedral_volume,
)
from eprjphys.core.solid_3d import (
    weld_mesh as _weld_mesh,
)


class StepCadExtraRequiredError(ImportError):
    """Raised when STEP B-rep tessellation requires the optional ``[cad]`` extra (``OCP``)."""


@dataclass(slots=True)
class StepLoadResult:
    """Extracted STEP assembly solids, schema metadata, and diagnostics."""

    solids: list[Solid3D]
    schema: str = ""
    warnings: list[str] = field(default_factory=list)
    source: str = ""
    backend: str = "part21"


_PREDEFINED_STEP_COLORS: dict[str, tuple[float, float, float]] = {
    "red": (1.0, 0.0, 0.0),
    "green": (0.0, 1.0, 0.0),
    "blue": (0.0, 0.0, 1.0),
    "yellow": (1.0, 1.0, 0.0),
    "magenta": (1.0, 0.0, 1.0),
    "cyan": (0.0, 1.0, 1.0),
    "white": (1.0, 1.0, 1.0),
    "black": (0.0, 0.0, 0.0),
}

_CURVED_SURFACE_TYPES: frozenset[str] = frozenset(
    {
        "CYLINDRICAL_SURFACE",
        "CONICAL_SURFACE",
        "SPHERICAL_SURFACE",
        "TOROIDAL_SURFACE",
        "B_SPLINE_SURFACE",
        "B_SPLINE_SURFACE_WITH_KNOTS",
        "RATIONAL_B_SPLINE_SURFACE",
        "SURFACE_OF_REVOLUTION",
        "SURFACE_OF_LINEAR_EXTRUSION",
        "OFFSET_SURFACE",
    }
)


def has_ocp_cad_support() -> bool:
    """Return True if OpenCASCADE Python bindings (``OCP``) are installed."""
    try:
        importlib.import_module("OCP.STEPCAFControl")
        return True
    except ImportError:
        return False


def _detect_step_schema(text: str) -> str:
    """Extract normalized ISO 10303 application protocol (AP203/AP214/AP242) from header."""
    match = re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", text, flags=re.IGNORECASE)
    if not match:
        return ""
    raw = match.group(1).strip()
    upper = raw.upper()
    if "AP242" in upper:
        return "AP242"
    if "AUTOMOTIVE_DESIGN" in upper or "AP214" in upper:
        return "AP214"
    if "CONFIG_CONTROL_DESIGN" in upper or "AP203" in upper:
        return "AP203"
    return raw


def _finalize_solid(
    vertices: np.ndarray,
    faces: np.ndarray,
    *,
    name: str,
    color_rgb: tuple[float, float, float] | None,
    material_tag: str,
    weld_tolerance_mm: float,
    warnings_out: list[str],
) -> Solid3D | None:
    """Weld, check manifoldness, orient, and build a :class:`Solid3D`."""
    verts = np.asarray(vertices, dtype=np.float64).reshape(-1, 3)
    tris = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    if verts.shape[0] == 0 or tris.shape[0] == 0:
        return None

    w_verts, w_faces = _weld_mesh(verts, tris, weld_tolerance_mm)
    if w_verts.shape[0] == 0 or w_faces.shape[0] == 0:
        return None

    is_manifold, boundary_edges, non_manifold_edges = check_solid_manifold(w_verts, w_faces)
    if not is_manifold:
        warnings_out.append(
            f"STEP solid {name or '<unnamed>'!r} is non-manifold or open "
            f"(boundary_edges={boundary_edges}, non_manifold_edges={non_manifold_edges}); "
            "3D voxelization will fall back cleanly."
        )

    signed_vol = _signed_tetrahedral_volume(w_verts, w_faces)
    if is_manifold and signed_vol < 0.0:
        w_faces = np.ascontiguousarray(w_faces[:, [0, 2, 1]], dtype=np.int64)
        signed_vol = -signed_vol

    mins = w_verts.min(axis=0)
    maxs = w_verts.max(axis=0)
    aabb_min = (float(mins[0]), float(mins[1]), float(mins[2]))
    aabb_max = (float(maxs[0]), float(maxs[1]), float(maxs[2]))
    xy_area = max(0.0, aabb_max[0] - aabb_min[0]) * max(0.0, aabb_max[1] - aabb_min[1])

    return Solid3D(
        solid_id=0,
        vertices=np.ascontiguousarray(w_verts, dtype=np.float64),
        faces=np.ascontiguousarray(w_faces, dtype=np.int64),
        aabb_min=aabb_min,
        aabb_max=aabb_max,
        xy_area_mm2=xy_area,
        signed_volume_mm3=signed_vol,
        name=name,
        color_rgb=color_rgb,
        material_tag=material_tag,
        is_manifold=is_manifold,
    )


def _sort_and_index_solids(solids: list[Solid3D]) -> list[Solid3D]:
    solids.sort(
        key=lambda s: (
            -s.xy_area_mm2,
            -s.volume_mm3,
            round(s.aabb_min[0], 6),
            round(s.aabb_min[1], 6),
            round(s.aabb_min[2], 6),
            s.name,
        )
    )
    for idx, solid in enumerate(solids):
        solid.solid_id = idx
    return solids


# ---------------------------------------------------------------------------
# Backend 1: OpenCASCADE (OCP) XCAF STEP Reader
# ---------------------------------------------------------------------------


def _load_step_with_ocp(
    file_path: Path,
    *,
    schema: str,
    source_label: str,
    linear_deflection_mm: float,
    angular_deflection_rad: float,
    weld_tolerance_mm: float,
    ocp_pkg: Any | None = None,
) -> StepLoadResult:
    """Read an ISO 10303 STEP assembly via OpenCASCADE ``STEPCAFControl_Reader``."""
    if ocp_pkg is not None:
        step_caf = ocp_pkg.STEPCAFControl
        xcaf_doc = ocp_pkg.XCAFDoc
        tdoc_std = ocp_pkg.TDocStd
        tcol_ext = ocp_pkg.TCollection
        tdf_mod = ocp_pkg.TDF
        tdata_std = ocp_pkg.TDataStd
        quantity_mod = ocp_pkg.Quantity
        brep_mod = ocp_pkg.BRep
        brep_mesh = ocp_pkg.BRepMesh
        top_abs = ocp_pkg.TopAbs
        top_exp = ocp_pkg.TopExp
        top_loc = ocp_pkg.TopLoc
        topo_ds = ocp_pkg.TopoDS
        if_select = ocp_pkg.IFSelect
    else:
        step_caf = importlib.import_module("OCP.STEPCAFControl")
        xcaf_doc = importlib.import_module("OCP.XCAFDoc")
        tdoc_std = importlib.import_module("OCP.TDocStd")
        tcol_ext = importlib.import_module("OCP.TCollection")
        tdf_mod = importlib.import_module("OCP.TDF")
        tdata_std = importlib.import_module("OCP.TDataStd")
        quantity_mod = importlib.import_module("OCP.Quantity")
        brep_mod = importlib.import_module("OCP.BRep")
        brep_mesh = importlib.import_module("OCP.BRepMesh")
        top_abs = importlib.import_module("OCP.TopAbs")
        top_exp = importlib.import_module("OCP.TopExp")
        top_loc = importlib.import_module("OCP.TopLoc")
        topo_ds = importlib.import_module("OCP.TopoDS")
        if_select = importlib.import_module("OCP.IFSelect")

    doc = tdoc_std.TDocStd_Document(tcol_ext.TCollection_ExtendedString("MDTV-XCAF"))
    reader = step_caf.STEPCAFControl_Reader()
    reader.SetColorMode(True)
    reader.SetNameMode(True)
    reader.SetPropsMode(True)

    status = reader.ReadFile(str(file_path))
    if status != if_select.IFSelect_RetDone:
        raise ValueError(f"OpenCASCADE failed to read STEP file {source_label!r} (status={status}).")
    if not reader.Transfer(doc):
        raise ValueError(f"OpenCASCADE failed to transfer STEP document {source_label!r}.")

    shape_tool = xcaf_doc.XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    color_tool = xcaf_doc.XCAFDoc_DocumentTool.ColorTool_s(doc.Main())

    def _label_name(label: Any) -> str:
        attr = tdata_std.TDataStd_Name()
        if label.FindAttribute(tdata_std.TDataStd_Name.GetID_s(), attr):
            return str(attr.Get().ToExtString()).strip()
        return ""

    def _label_color(label: Any) -> tuple[float, float, float] | None:
        col = quantity_mod.Quantity_Color()
        get_color_fn = getattr(color_tool, "GetColor_s", None) or color_tool.GetColor
        for ctype in (xcaf_doc.XCAFDoc_ColorSurf, xcaf_doc.XCAFDoc_ColorGen, xcaf_doc.XCAFDoc_ColorCurv):
            try:
                if get_color_fn(label, ctype, col):
                    return (float(col.Red()), float(col.Green()), float(col.Blue()))
            except TypeError:
                continue
        return None

    def _tessellate_shape(shape: Any) -> tuple[np.ndarray, np.ndarray]:
        brep_mesh.BRepMesh_IncrementalMesh(
            shape, float(linear_deflection_mm), False, float(angular_deflection_rad), True
        )
        verts_out: list[tuple[float, float, float]] = []
        faces_out: list[tuple[int, int, int]] = []
        exp = top_exp.TopExp_Explorer(shape, top_abs.TopAbs_FACE)
        face_cast = getattr(topo_ds.TopoDS, "Face_s", None) or topo_ds.TopoDS.Face
        while exp.More():
            face = face_cast(exp.Current())
            loc = top_loc.TopLoc_Location()
            tri = brep_mod.BRep_Tool.Triangulation_s(face, loc)
            if tri is not None:
                trsf = loc.Transformation()
                base_idx = len(verts_out)
                n_nodes = tri.NbNodes()
                for i in range(1, n_nodes + 1):
                    pt = tri.Node(i).Transformed(trsf)
                    verts_out.append((float(pt.X()), float(pt.Y()), float(pt.Z())))
                reversed_face = face.Orientation() == top_abs.TopAbs_REVERSED
                n_tris = tri.NbTriangles()
                for i in range(1, n_tris + 1):
                    t = tri.Triangle(i)
                    n1, n2, n3 = t.Get()
                    i0, i1, i2 = base_idx + n1 - 1, base_idx + n2 - 1, base_idx + n3 - 1
                    if reversed_face:
                        faces_out.append((i0, i2, i1))
                    else:
                        faces_out.append((i0, i1, i2))
            exp.Next()
        return (
            np.asarray(verts_out, dtype=np.float64).reshape(-1, 3),
            np.asarray(faces_out, dtype=np.int64).reshape(-1, 3),
        )

    warnings: list[str] = []
    solids: list[Solid3D] = []

    def _visit_label(
        label: Any,
        parent_loc: Any,
        parent_name: str,
        parent_color: tuple[float, float, float] | None,
    ) -> None:
        name = _label_name(label) or parent_name
        color = _label_color(label) or parent_color
        loc = parent_loc.Multiplied(shape_tool.GetLocation_s(label))

        ref_label = tdf_mod.TDF_Label()
        if shape_tool.IsReference_s(label) and shape_tool.GetReferredShape_s(label, ref_label):
            _visit_label(ref_label, loc, name, color)
            return

        if shape_tool.IsAssembly_s(label):
            children = label_seq_cls()
            shape_tool.GetComponents_s(label, children)
            for i in range(1, children.Length() + 1):
                _visit_label(children.Value(i), loc, name, color)
            return

        shape = shape_tool.GetShape_s(label)
        if shape is None or shape.IsNull():
            return
        placed = shape.Moved(loc)
        solid_exp = top_exp.TopExp_Explorer(placed, top_abs.TopAbs_SOLID)
        found_solid = False
        sub_idx = 0
        while solid_exp.More():
            found_solid = True
            s_shape = solid_exp.Current()
            verts, faces = _tessellate_shape(s_shape)
            s_name = name if sub_idx == 0 else f"{name}_{sub_idx}"
            built = _finalize_solid(
                verts,
                faces,
                name=s_name,
                color_rgb=color,
                material_tag=name,
                weld_tolerance_mm=weld_tolerance_mm,
                warnings_out=warnings,
            )
            if built is not None:
                solids.append(built)
            sub_idx += 1
            solid_exp.Next()

        if not found_solid:
            verts, faces = _tessellate_shape(placed)
            built = _finalize_solid(
                verts,
                faces,
                name=name,
                color_rgb=color,
                material_tag=name,
                weld_tolerance_mm=weld_tolerance_mm,
                warnings_out=warnings,
            )
            if built is not None:
                solids.append(built)

    label_seq_cls = getattr(tdf_mod, "TDF_LabelSequence", None)
    if label_seq_cls is None:
        ocp_collections = (
            getattr(ocp_pkg, "collections", None)
            if ocp_pkg is not None
            else importlib.import_module("OCP.collections")
        )
        label_seq_cls = ocp_collections.Sequence_TDF_Label

    free_shapes = label_seq_cls()
    shape_tool.GetFreeShapes(free_shapes)
    identity_loc = top_loc.TopLoc_Location()
    for i in range(1, free_shapes.Length() + 1):
        _visit_label(free_shapes.Value(i), identity_loc, "", None)

    return StepLoadResult(
        solids=_sort_and_index_solids(solids),
        schema=schema,
        warnings=warnings,
        source=source_label,
        backend="ocp",
    )


# ---------------------------------------------------------------------------
# Backend 2: Pure-Python ISO 10303-21 Part-21 Planar Assembly Parser
# ---------------------------------------------------------------------------


def _strip_step_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)


def _split_top_level(arg_str: str) -> list[str]:
    """Split a STEP entity argument list by commas at paren depth 0, respecting strings."""
    out: list[str] = []
    buf: list[str] = []
    depth = 0
    in_str = False
    i = 0
    n = len(arg_str)
    while i < n:
        ch = arg_str[i]
        if in_str:
            buf.append(ch)
            if ch == "'":
                if i + 1 < n and arg_str[i + 1] == "'":
                    buf.append("'")
                    i += 1
                else:
                    in_str = False
        else:
            if ch == "'":
                in_str = True
                buf.append(ch)
            elif ch == "(":
                depth += 1
                buf.append(ch)
            elif ch == ")":
                depth -= 1
                buf.append(ch)
            elif ch == "," and depth == 0:
                out.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail or out:
        out.append(tail)
    return out


def _parse_step_value(token: str) -> Any:
    tok = token.strip()
    if not tok or tok in {"$", "*"}:
        return None
    if tok.startswith("'") and tok.endswith("'") and len(tok) >= 2:
        return tok[1:-1].replace("''", "'")
    if tok.startswith("#"):
        return ("ref", int(tok[1:]))
    if tok.startswith(".") and tok.endswith("."):
        upper = tok.upper()
        if upper == ".T.":
            return True
        if upper == ".F.":
            return False
        return tok[1:-1]
    if tok.startswith("(") and tok.endswith(")"):
        inner = tok[1:-1].strip()
        if not inner:
            return ()
        return tuple(_parse_step_value(part) for part in _split_top_level(inner))
    try:
        if any(c in tok for c in (".", "E", "e")):
            return float(tok)
        return int(tok)
    except ValueError:
        return tok


def _ref_id(val: Any) -> int | None:
    if isinstance(val, tuple) and len(val) == 2 and val[0] == "ref":
        return int(val[1])
    return None


def _parse_part21_entities(text: str) -> dict[int, tuple[str, list[Any]]]:
    cleaned = _strip_step_comments(text)
    data_match = re.search(r"\bDATA\s*;", cleaned, flags=re.IGNORECASE)
    if not data_match:
        raise ValueError("Invalid STEP file: missing DATA section.")
    body = cleaned[data_match.end() :]
    end_match = re.search(r"\bENDSEC\s*;", body, flags=re.IGNORECASE)
    if end_match:
        body = body[: end_match.start()]

    # Split statements on ';' outside single-quoted strings.
    statements: list[str] = []
    buf: list[str] = []
    in_str = False
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if in_str:
            buf.append(ch)
            if ch == "'":
                if i + 1 < n and body[i + 1] == "'":
                    buf.append("'")
                    i += 1
                else:
                    in_str = False
        else:
            if ch == "'":
                in_str = True
                buf.append(ch)
            elif ch == ";":
                stmt = "".join(buf).strip()
                if stmt:
                    statements.append(stmt)
                buf = []
            else:
                buf.append(ch)
        i += 1

    entities: dict[int, tuple[str, list[Any]]] = {}
    ent_re = re.compile(r"^#(\d+)\s*=\s*([A-Z0-9_]+)\s*\((.*)\)$", flags=re.DOTALL | re.IGNORECASE)
    for stmt in statements:
        m = ent_re.match(stmt)
        if not m:
            continue
        eid = int(m.group(1))
        etype = m.group(2).upper()
        raw_args = m.group(3).strip()
        args = [_parse_step_value(a) for a in _split_top_level(raw_args)] if raw_args else []
        entities[eid] = (etype, args)
    return entities


def _axis2_to_matrix(entities: dict[int, tuple[str, list[Any]]], axis_id: int | None) -> np.ndarray:
    """Convert a STEP ``AXIS2_PLACEMENT_3D`` entity into a 4x4 homogeneous transform."""
    mat = np.eye(4, dtype=np.float64)
    if axis_id is None or axis_id not in entities:
        return mat
    etype, args = entities[axis_id]
    if etype != "AXIS2_PLACEMENT_3D":
        return mat

    origin = np.zeros(3, dtype=np.float64)
    loc_id = _ref_id(args[1]) if len(args) > 1 else None
    if loc_id is not None and loc_id in entities:
        _, pt_args = entities[loc_id]
        if len(pt_args) > 1 and isinstance(pt_args[1], tuple) and len(pt_args[1]) >= 3:
            origin = np.array([float(pt_args[1][0]), float(pt_args[1][1]), float(pt_args[1][2])])

    z_dir = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    z_id = _ref_id(args[2]) if len(args) > 2 else None
    if z_id is not None and z_id in entities:
        _, d_args = entities[z_id]
        if len(d_args) > 1 and isinstance(d_args[1], tuple) and len(d_args[1]) >= 3:
            v = np.array([float(d_args[1][0]), float(d_args[1][1]), float(d_args[1][2])])
            norm = float(np.linalg.norm(v))
            if norm > 1e-12:
                z_dir = v / norm

    x_dir = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    x_id = _ref_id(args[3]) if len(args) > 3 else None
    if x_id is not None and x_id in entities:
        _, d_args = entities[x_id]
        if len(d_args) > 1 and isinstance(d_args[1], tuple) and len(d_args[1]) >= 3:
            v = np.array([float(d_args[1][0]), float(d_args[1][1]), float(d_args[1][2])])
            v = v - np.dot(v, z_dir) * z_dir
            norm = float(np.linalg.norm(v))
            if norm > 1e-12:
                x_dir = v / norm
    else:
        ref = np.array([1.0, 0.0, 0.0]) if abs(z_dir[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
        x_dir = ref - np.dot(ref, z_dir) * z_dir
        x_dir /= max(float(np.linalg.norm(x_dir)), 1e-12)

    y_dir = np.cross(z_dir, x_dir)
    mat[:3, 0] = x_dir
    mat[:3, 1] = y_dir
    mat[:3, 2] = z_dir
    mat[:3, 3] = origin
    return mat


def _triangulate_planar_polygon(pts_3d: np.ndarray, expected_normal: np.ndarray) -> list[tuple[int, int, int]]:
    """Triangulate a simple 3D planar polygon via 2D ear-clipping."""
    n = pts_3d.shape[0]
    if n < 3:
        return []
    if n == 3:
        cross = np.cross(pts_3d[1] - pts_3d[0], pts_3d[2] - pts_3d[0])
        if float(np.dot(cross, expected_normal)) < 0.0:
            return [(0, 2, 1)]
        return [(0, 1, 2)]

    norm = float(np.linalg.norm(expected_normal))
    if norm <= 1e-12:
        # Compute Newell normal
        nxt = np.roll(pts_3d, -1, axis=0)
        expected_normal = np.cross(pts_3d, nxt).sum(axis=0)
        norm = float(np.linalg.norm(expected_normal))
        if norm <= 1e-12:
            return []
    n_hat = expected_normal / norm
    ref = np.array([1.0, 0.0, 0.0]) if abs(n_hat[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    u_axis = ref - np.dot(ref, n_hat) * n_hat
    u_axis /= max(float(np.linalg.norm(u_axis)), 1e-12)
    v_axis = np.cross(n_hat, u_axis)

    rel = pts_3d - pts_3d[0]
    p2 = np.column_stack((rel @ u_axis, rel @ v_axis))

    # Signed area in 2D; ensure CCW orientation relative to expected_normal.
    area2 = float(np.sum(p2[:, 0] * np.roll(p2[:, 1], -1) - np.roll(p2[:, 0], -1) * p2[:, 1]))
    ring_order = list(range(n))
    if area2 < 0.0:
        ring_order.reverse()

    px: list[float] = p2[:, 0].tolist()
    py: list[float] = p2[:, 1].tolist()

    prev_idx = [0] * n
    next_idx = [0] * n
    for k in range(n):
        v = ring_order[k]
        prev_idx[v] = ring_order[k - 1]
        next_idx[v] = ring_order[(k + 1) % n]

    def _is_reflex_or_collinear(v: int) -> bool:
        u = prev_idx[v]
        w = next_idx[v]
        return (px[v] - px[u]) * (py[w] - py[u]) - (py[v] - py[u]) * (px[w] - px[u]) <= 1e-12

    reflex: set[int] = {v for v in ring_order if _is_reflex_or_collinear(v)}

    tris: list[tuple[int, int, int]] = []
    remaining = n
    curr = ring_order[0]
    failed_steps = 0

    while remaining > 3:
        ear_clipped = False
        if curr not in reflex:
            i_prev = prev_idx[curr]
            i_next = next_idx[curr]
            ax = px[i_prev]
            ay = py[i_prev]
            bx = px[curr]
            by = py[curr]
            cx = px[i_next]
            cy = py[i_next]

            min_x = ax if ax < bx else bx
            if cx < min_x:
                min_x = cx
            min_x -= 1e-12
            max_x = ax if ax > bx else bx
            if cx > max_x:
                max_x = cx
            max_x += 1e-12
            min_y = ay if ay < by else by
            if cy < min_y:
                min_y = cy
            min_y -= 1e-12
            max_y = ay if ay > by else by
            if cy > max_y:
                max_y = cy
            max_y += 1e-12

            abx = bx - ax
            aby = by - ay
            bcx = cx - bx
            bcy = cy - by
            cax = ax - cx
            cay = ay - cy

            blocked = False
            for j in reflex:
                if j in (i_prev, curr, i_next):
                    continue
                jx = px[j]
                if jx < min_x or jx > max_x:
                    continue
                jy = py[j]
                if jy < min_y or jy > max_y:
                    continue
                if (
                    abx * (jy - ay) - aby * (jx - ax) >= -1e-12
                    and bcx * (jy - by) - bcy * (jx - bx) >= -1e-12
                    and cax * (jy - cy) - cay * (jx - cx) >= -1e-12
                ):
                    blocked = True
                    break

            if not blocked:
                tris.append((i_prev, curr, i_next))
                next_idx[i_prev] = i_next
                prev_idx[i_next] = i_prev
                remaining -= 1
                reflex.discard(curr)
                if _is_reflex_or_collinear(i_prev):
                    reflex.add(i_prev)
                else:
                    reflex.discard(i_prev)
                if _is_reflex_or_collinear(i_next):
                    reflex.add(i_next)
                else:
                    reflex.discard(i_next)
                curr = i_next
                failed_steps = 0
                ear_clipped = True

        if not ear_clipped:
            curr = next_idx[curr]
            failed_steps += 1
            if failed_steps >= remaining:
                # Degenerate/collinear fallback: fan from current vertex
                rem: list[int] = []
                node = curr
                for _ in range(remaining):
                    rem.append(node)
                    node = next_idx[node]
                v0 = rem[0]
                for k in range(1, remaining - 1):
                    tris.append((v0, rem[k], rem[k + 1]))
                remaining = 0
                break

    if remaining == 3:
        v1 = next_idx[curr]
        v2 = next_idx[v1]
        tris.append((curr, v1, v2))
    return tris


def _resolve_step_color(
    entities: dict[int, tuple[str, list[Any]]],
    target_id: int,
    styled_by_item: dict[int, list[int]],
) -> tuple[float, float, float] | None:
    """Walk STEP style graph from a geometry item to an RGB tuple in [0, 1]."""
    style_ids = styled_by_item.get(target_id, ())
    if not style_ids:
        return None
    visited: set[int] = set()
    stack = list(style_ids)
    while stack:
        eid = stack.pop()
        if eid in visited or eid not in entities:
            continue
        visited.add(eid)
        etype, args = entities[eid]
        if etype == "COLOUR_RGB" and len(args) >= 4:
            try:
                return (float(args[1]), float(args[2]), float(args[3]))
            except (TypeError, ValueError):
                return None
        if etype == "DRAUGHTING_PRE_DEFINED_COLOUR" and len(args) >= 1:
            cname = str(args[0] or "").strip().lower()
            if cname in _PREDEFINED_STEP_COLORS:
                return _PREDEFINED_STEP_COLORS[cname]
        for a in args:
            rid = _ref_id(a)
            if rid is not None:
                stack.append(rid)
            elif isinstance(a, tuple):
                for item in a:
                    sub_id = _ref_id(item)
                    if sub_id is not None:
                        stack.append(sub_id)
    return None


def _extract_manifold_solid_brep(
    entities: dict[int, tuple[str, list[Any]]],
    brep_id: int,
) -> tuple[str, np.ndarray, np.ndarray]:
    """Extract name, vertices, and triangles from a planar ``MANIFOLD_SOLID_BREP``."""
    etype, args = entities[brep_id]
    if etype != "MANIFOLD_SOLID_BREP":
        raise ValueError(f"Expected MANIFOLD_SOLID_BREP for #{brep_id}, got {etype}")
    name = str(args[0] or "").strip() if args else ""
    shell_id = _ref_id(args[1]) if len(args) > 1 else None
    if shell_id is None or shell_id not in entities:
        return name, np.zeros((0, 3), dtype=np.float64), np.zeros((0, 3), dtype=np.int64)
    _, shell_args = entities[shell_id]
    face_refs = shell_args[1] if len(shell_args) > 1 and isinstance(shell_args[1], tuple) else ()

    def _point_xyz(pt_id: int) -> tuple[float, float, float]:
        _, p_args = entities[pt_id]
        coords = p_args[1]
        return (float(coords[0]), float(coords[1]), float(coords[2]))

    def _vertex_xyz(vtx_id: int) -> tuple[float, float, float]:
        v_type, v_args = entities[vtx_id]
        if v_type == "VERTEX_POINT":
            pid = _ref_id(v_args[1])
            if pid is not None and pid in entities:
                return _point_xyz(pid)
        elif v_type == "CARTESIAN_POINT":
            return _point_xyz(vtx_id)
        raise ValueError(f"Unsupported STEP vertex entity #{vtx_id} ({v_type}).")

    verts_out: list[tuple[float, float, float]] = []
    faces_out: list[tuple[int, int, int]] = []

    for f_ref in face_refs:
        fid = _ref_id(f_ref)
        if fid is None or fid not in entities:
            continue
        f_type, f_args = entities[fid]
        if f_type not in {"ADVANCED_FACE", "FACE_SURFACE"}:
            continue
        bounds = f_args[1] if len(f_args) > 1 and isinstance(f_args[1], tuple) else ()
        geom_id = _ref_id(f_args[2]) if len(f_args) > 2 else None
        same_sense = bool(f_args[3]) if len(f_args) > 3 and isinstance(f_args[3], bool) else True

        face_normal = np.array([0.0, 0.0, 0.0], dtype=np.float64)
        if geom_id is not None and geom_id in entities:
            g_type, g_args = entities[geom_id]
            if g_type in _CURVED_SURFACE_TYPES:
                raise StepCadExtraRequiredError(
                    f"STEP entity #{geom_id} ({g_type}) requires OpenCASCADE (OCP) B-rep "
                    "tessellation. Install the optional CAD extra: pip install 'eprjphys[cad]'."
                )
            if g_type == "PLANE":
                ax_id = _ref_id(g_args[1]) if len(g_args) > 1 else None
                face_normal = _axis2_to_matrix(entities, ax_id)[:3, 2]
                if not same_sense:
                    face_normal = -face_normal

        for b_ref in bounds:
            bid = _ref_id(b_ref)
            if bid is None or bid not in entities:
                continue
            b_type, b_args = entities[bid]
            if b_type not in {"FACE_OUTER_BOUND", "FACE_BOUND"}:
                continue
            loop_id = _ref_id(b_args[1]) if len(b_args) > 1 else None
            if loop_id is None or loop_id not in entities:
                continue
            l_type, l_args = entities[loop_id]
            loop_pts: list[tuple[float, float, float]] = []
            if l_type == "POLY_LOOP":
                pt_refs = l_args[1] if len(l_args) > 1 and isinstance(l_args[1], tuple) else ()
                for pr in pt_refs:
                    pid = _ref_id(pr)
                    if pid is not None and pid in entities:
                        loop_pts.append(_point_xyz(pid))
            elif l_type == "EDGE_LOOP":
                oe_refs = l_args[1] if len(l_args) > 1 and isinstance(l_args[1], tuple) else ()
                for oer in oe_refs:
                    oeid = _ref_id(oer)
                    if oeid is None or oeid not in entities:
                        continue
                    oe_type, oe_args = entities[oeid]
                    if oe_type != "ORIENTED_EDGE":
                        continue
                    ec_id = _ref_id(oe_args[3]) if len(oe_args) > 3 else None
                    oe_orient = bool(oe_args[4]) if len(oe_args) > 4 and isinstance(oe_args[4], bool) else True
                    if ec_id is None or ec_id not in entities:
                        continue
                    ec_type, ec_args = entities[ec_id]
                    if ec_type != "EDGE_CURVE":
                        continue
                    v_start_id = _ref_id(ec_args[1]) if len(ec_args) > 1 else None
                    v_end_id = _ref_id(ec_args[2]) if len(ec_args) > 2 else None
                    pick_id = v_start_id if oe_orient else v_end_id
                    if pick_id is not None and pick_id in entities:
                        loop_pts.append(_vertex_xyz(pick_id))

            if len(loop_pts) < 3:
                continue
            pts_arr = np.asarray(loop_pts, dtype=np.float64)
            local_tris = _triangulate_planar_polygon(pts_arr, face_normal)
            base_idx = len(verts_out)
            verts_out.extend(loop_pts)
            for t0, t1, t2 in local_tris:
                faces_out.append((base_idx + t0, base_idx + t1, base_idx + t2))

    return (
        name,
        np.asarray(verts_out, dtype=np.float64).reshape(-1, 3),
        np.asarray(faces_out, dtype=np.int64).reshape(-1, 3),
    )


def _load_step_part21(
    text: str,
    *,
    schema: str,
    source_label: str,
    weld_tolerance_mm: float,
) -> StepLoadResult:
    """Parse planar ISO 10303-21 STEP assemblies (AP203 / AP214 / AP242) in pure Python."""
    entities = _parse_part21_entities(text)

    # Index STYLED_ITEM -> target geometry entity ID
    styled_by_item: dict[int, list[int]] = {}
    for eid, (etype, args) in entities.items():
        if etype == "STYLED_ITEM" and len(args) >= 3:
            target_id = _ref_id(args[2])
            if target_id is not None:
                styled_by_item.setdefault(target_id, []).append(eid)

    # Map PRODUCT_DEFINITION -> name and list of shape representation IDs
    pd_names: dict[int, str] = {}
    for eid, (etype, args) in entities.items():
        if etype == "PRODUCT_DEFINITION":
            name = str(args[0] or "").strip() if args else ""
            if not name and len(args) > 2:
                pdf_id = _ref_id(args[2])
                if pdf_id is not None and pdf_id in entities:
                    _, pdf_args = entities[pdf_id]
                    prod_id = _ref_id(pdf_args[2]) if len(pdf_args) > 2 else None
                    if prod_id is not None and prod_id in entities:
                        _, p_args = entities[prod_id]
                        name = str(p_args[1] or p_args[0] or "").strip()
            pd_names[eid] = name

    # PRODUCT_DEFINITION_SHAPE links either a PRODUCT_DEFINITION or a NAUO
    pds_to_def: dict[int, int] = {}
    def_to_pds: dict[int, list[int]] = {}
    for eid, (etype, args) in entities.items():
        if etype == "PRODUCT_DEFINITION_SHAPE" and len(args) >= 3:
            def_id = _ref_id(args[2])
            if def_id is not None:
                pds_to_def[eid] = def_id
                def_to_pds.setdefault(def_id, []).append(eid)

    # SHAPE_DEFINITION_REPRESENTATION: PDS -> SHAPE_REPRESENTATION
    pd_to_reps: dict[int, list[int]] = {}
    for _eid, (etype, args) in entities.items():
        if etype == "SHAPE_DEFINITION_REPRESENTATION" and len(args) >= 2:
            pds_id = _ref_id(args[0])
            rep_id = _ref_id(args[1])
            if pds_id in pds_to_def and rep_id is not None:
                pd_to_reps.setdefault(pds_to_def[pds_id], []).append(rep_id)

    # Map NEXT_ASSEMBLY_USAGE_OCCURRENCE -> (parent_pd, child_pd, occ_name)
    nauo_edges: dict[int, list[tuple[int, int, str, int]]] = {}
    child_pds: set[int] = set()
    for eid, (etype, args) in entities.items():
        if etype == "NEXT_ASSEMBLY_USAGE_OCCURRENCE" and len(args) >= 5:
            occ_name = str(args[1] or args[0] or "").strip()
            parent_pd = _ref_id(args[3])
            child_pd = _ref_id(args[4])
            if parent_pd is not None and child_pd is not None:
                nauo_edges.setdefault(parent_pd, []).append((child_pd, eid, occ_name, eid))
                child_pds.add(child_pd)

    # Map NAUO -> 4x4 transform matrix via CONTEXT_DEPENDENT_SHAPE_REPRESENTATION
    nauo_transforms: dict[int, np.ndarray] = {}
    for _eid, (etype, args) in entities.items():
        if etype == "CONTEXT_DEPENDENT_SHAPE_REPRESENTATION" and len(args) >= 2:
            rel_id = _ref_id(args[0])
            pds_id = _ref_id(args[1])
            nauo_id = pds_to_def.get(pds_id) if pds_id is not None else None
            if nauo_id is None or rel_id is None or rel_id not in entities:
                continue
            r_type, r_args = entities[rel_id]
            trsf_id = None
            if r_type == "REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION" and len(r_args) >= 5:
                trsf_id = _ref_id(r_args[4])
            else:
                for a in r_args:
                    rid = _ref_id(a)
                    if rid is not None and rid in entities and entities[rid][0] == "ITEM_DEFINED_TRANSFORMATION":
                        trsf_id = rid
                        break
            if trsf_id is not None and trsf_id in entities:
                _, t_args = entities[trsf_id]
                ax1 = _ref_id(t_args[2]) if len(t_args) > 2 else None
                ax2 = _ref_id(t_args[3]) if len(t_args) > 3 else None
                m1 = _axis2_to_matrix(entities, ax1)
                m2 = _axis2_to_matrix(entities, ax2)
                # ITEM_DEFINED_TRANSFORMATION maps from transform_item_1 (local) to transform_item_2 (parent).
                nauo_transforms[nauo_id] = m2 @ np.linalg.inv(m1)

    # Pre-cache extracted MANIFOLD_SOLID_BREP meshes
    brep_cache: dict[int, tuple[str, np.ndarray, np.ndarray, tuple[float, float, float] | None]] = {}
    for eid, (etype, _args) in entities.items():
        if etype == "MANIFOLD_SOLID_BREP":
            b_name, b_verts, b_faces = _extract_manifold_solid_brep(entities, eid)
            b_color = _resolve_step_color(entities, eid, styled_by_item)
            brep_cache[eid] = (b_name, b_verts, b_faces, b_color)

    warnings: list[str] = []
    solids: list[Solid3D] = []
    emitted_breps: set[int] = set()

    def _apply_matrix(verts: np.ndarray, mat: np.ndarray) -> np.ndarray:
        if verts.shape[0] == 0:
            return verts
        return verts @ mat[:3, :3].T + mat[:3, 3]

    def _emit_rep(rep_id: int, mat: np.ndarray, label_prefix: str) -> None:
        if rep_id not in entities:
            return
        _r_type, r_args = entities[rep_id]
        items = r_args[1] if len(r_args) > 1 and isinstance(r_args[1], tuple) else ()
        for item_ref in items:
            iid = _ref_id(item_ref)
            if iid is None or iid not in brep_cache:
                continue
            emitted_breps.add(iid)
            b_name, b_verts, b_faces, b_color = brep_cache[iid]
            solid_name = b_name or label_prefix
            if label_prefix and b_name and label_prefix != b_name:
                solid_name = f"{label_prefix}:{b_name}"
            transformed = _apply_matrix(b_verts, mat)
            built = _finalize_solid(
                transformed,
                b_faces,
                name=solid_name,
                color_rgb=b_color,
                material_tag=b_name or label_prefix,
                weld_tolerance_mm=weld_tolerance_mm,
                warnings_out=warnings,
            )
            if built is not None:
                solids.append(built)

    def _visit_pd(pd_id: int, mat: np.ndarray, name_hint: str, depth: int = 0) -> None:
        if depth > 32:
            return
        effective_name = name_hint or pd_names.get(pd_id, "")
        for rep_id in pd_to_reps.get(pd_id, ()):
            _emit_rep(rep_id, mat, effective_name)
        for child_pd, nauo_id, occ_name, _ in sorted(nauo_edges.get(pd_id, ()), key=lambda x: (x[2], x[1])):
            child_mat = mat @ nauo_transforms.get(nauo_id, np.eye(4, dtype=np.float64))
            child_name = occ_name or pd_names.get(child_pd, "")
            _visit_pd(child_pd, child_mat, child_name, depth + 1)

    root_pds = sorted(pd_id for pd_id in pd_names if pd_id not in child_pds)
    for root_id in root_pds:
        _visit_pd(root_id, np.eye(4, dtype=np.float64), pd_names.get(root_id, ""))

    # Fallback: emit any standalone MANIFOLD_SOLID_BREP not reachable from a PRODUCT_DEFINITION
    for brep_id in sorted(brep_cache):
        if brep_id in emitted_breps:
            continue
        b_name, b_verts, b_faces, b_color = brep_cache[brep_id]
        built = _finalize_solid(
            b_verts,
            b_faces,
            name=b_name,
            color_rgb=b_color,
            material_tag=b_name,
            weld_tolerance_mm=weld_tolerance_mm,
            warnings_out=warnings,
        )
        if built is not None:
            solids.append(built)

    return StepLoadResult(
        solids=_sort_and_index_solids(solids),
        schema=schema,
        warnings=warnings,
        source=source_label,
        backend="part21",
    )


def load_step_solids(
    source: Path | str | bytes,
    *,
    source_label: str = "",
    linear_deflection_mm: float = 0.05,
    angular_deflection_rad: float = 0.5,
    weld_tolerance_mm: float = WELD_TOLERANCE_MM,
    prefer_ocp: bool = True,
    _ocp_module: Any = None,
) -> StepLoadResult:
    """Load an ISO 10303 AP203, AP214, or AP242 STEP file/bytes into material-tagged :class:`Solid3D` meshes.

    Uses OpenCASCADE (``OCP``, optional ``[cad]`` extra) when installed, and falls
    back to the pure-Python ISO 10303-21 planar assembly parser otherwise.
    """
    if not math.isfinite(linear_deflection_mm) or linear_deflection_mm <= 0.0:
        raise ValueError("linear_deflection_mm must be positive and finite.")
    if not math.isfinite(angular_deflection_rad) or angular_deflection_rad <= 0.0:
        raise ValueError("angular_deflection_rad must be positive and finite.")

    temp_path: Path | None = None
    if isinstance(source, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(source)
        label = source_label or "<memory.step>"
        text = raw_bytes.decode("utf-8", errors="replace")
        file_path: Path | None = None
    else:
        file_path = Path(source)
        if not file_path.is_file():
            raise FileNotFoundError(f"STEP file does not exist: {file_path}")
        label = source_label or str(file_path)
        raw_bytes = file_path.read_bytes()
        text = raw_bytes.decode("utf-8", errors="replace")

    schema = _detect_step_schema(text)
    use_ocp = _ocp_module is not None or (prefer_ocp and has_ocp_cad_support())
    if use_ocp:
        try:
            if file_path is None:
                with tempfile.NamedTemporaryFile(suffix=".step", delete=False) as tf:
                    tf.write(raw_bytes)
                    temp_path = Path(tf.name)
                target_path = temp_path
            else:
                target_path = file_path
            return _load_step_with_ocp(
                target_path,
                schema=schema,
                source_label=label,
                linear_deflection_mm=linear_deflection_mm,
                angular_deflection_rad=angular_deflection_rad,
                weld_tolerance_mm=weld_tolerance_mm,
                ocp_pkg=_ocp_module,
            )
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    return _load_step_part21(
        text,
        schema=schema,
        source_label=label,
        weld_tolerance_mm=weld_tolerance_mm,
    )


def load_step_solids_sequence(
    sources: Sequence[Path | str | bytes],
    **kwargs: Any,
) -> StepLoadResult:
    """Load and merge multiple STEP files deterministically into one :class:`StepLoadResult`."""
    all_solids: list[Solid3D] = []
    warnings: list[str] = []
    schemas: list[str] = []
    backend = "part21"
    for src in sources:
        res = load_step_solids(src, **kwargs)
        all_solids.extend(res.solids)
        warnings.extend(res.warnings)
        if res.schema and res.schema not in schemas:
            schemas.append(res.schema)
        if res.backend == "ocp":
            backend = "ocp"
    return StepLoadResult(
        solids=_sort_and_index_solids(all_solids),
        schema=",".join(schemas),
        warnings=warnings,
        source=f"{len(sources)} STEP files",
        backend=backend,
    )


__all__ = [
    "StepCadExtraRequiredError",
    "StepLoadResult",
    "has_ocp_cad_support",
    "load_step_solids",
    "load_step_solids_sequence",
]
