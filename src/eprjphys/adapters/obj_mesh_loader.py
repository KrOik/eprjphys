"""Guarded Wavefront OBJ / ZIP loader producing :class:`Mesh3DSnapshot`.

Pure stdlib + ``numpy`` (zero ``trimesh``/``FreeCAD``/``PIL`` dependencies).
Supports three-tier input resolution matching the ``gate collision`` contract:

1. In-memory OBJ or ZIP bytes (e.g. streamed from the JLC EDA extension bridge).
2. Explicit ``.obj``/``.zip`` path or existing ``<project>/.tmp/audit3d/board.obj``
   cache (compatible with ``easyeda/easyeda-eprj3-skill`` ``audit3d.js``).
3. Optional CLI exporter callback when no local mesh is available or
   ``refresh_3d=True`` is requested.
"""

from __future__ import annotations

import io
import math
import zipfile
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from eprjphys.adapters.jlc_eprj3 import (
    _check_zip_archive_metadata,
    _iter_guarded_zip_lines,
    _validate_zip_member,
    _ZipByteBudget,
)
from eprjphys.core.schematic_ir import BBox, Component3DAnchor, Mesh3DSnapshot
from eprjphys.core.units import MIL_TO_MM


class ObjMeshExportRequiredError(FileNotFoundError):
    """Raised when no in-memory or cached 3D OBJ mesh exists and no exporter was supplied."""


def _parse_obj_lines(
    lines: Iterable[bytes],
    *,
    verts_out: list[tuple[float, float, float]],
    faces_out: list[tuple[int, int, int]],
    warnings_out: list[str],
) -> None:
    """Stream Wavefront OBJ ``v`` and ``f`` records into ``verts_out`` / ``faces_out``.

    Every ``v`` record occupies an OBJ index slot even when its coordinates are
    malformed (the reference ``audit3d.js`` pushes ``NaN`` there), so later
    faces keep pointing at the right vertices. Faces touching a malformed
    vertex are dropped instead of propagating ``NaN`` into the solver. Face
    indices are resolved after the whole member is read, so a face may refer to
    a vertex defined later in the file; negative indices are relative to the
    vertices read so far, as the OBJ specification requires.
    """
    # OBJ-local vertex slot -> global vertex index, or -1 for a malformed record.
    slot_to_global: list[int] = []
    pending_faces: list[list[int]] = []
    skipped_faces = 0
    bad_vertices = 0
    first = True

    for raw in lines:
        if first:
            first = False
            if raw.startswith(b"\xef\xbb\xbf"):
                raw = raw[3:]
        if not raw:
            continue
        # Fast-path prefix check before decoding full line
        stripped = raw.lstrip()
        if not stripped or stripped.startswith(b"#"):
            continue
        if stripped.startswith(b"v ") or stripped.startswith(b"v\t"):
            parts = stripped.decode("utf-8", errors="replace").split()
            coords: tuple[float, float, float] | None = None
            if len(parts) >= 4:
                try:
                    x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
                except ValueError:
                    pass
                else:
                    if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
                        coords = (x, y, z)
            if coords is None:
                bad_vertices += 1
                slot_to_global.append(-1)
            else:
                slot_to_global.append(len(verts_out))
                verts_out.append(coords)
        elif stripped.startswith(b"f ") or stripped.startswith(b"f\t"):
            parts = stripped.decode("utf-8", errors="replace").split()[1:]
            slots: list[int] = []
            for token in parts:
                v_str = token.split("/", 1)[0]
                try:
                    raw_idx = int(v_str)
                except ValueError:
                    slots = []
                    break
                if raw_idx > 0:
                    slots.append(raw_idx - 1)
                elif raw_idx < 0 and len(slot_to_global) + raw_idx >= 0:
                    slots.append(len(slot_to_global) + raw_idx)
                else:
                    slots = []
                    break
            if len(slots) < 3:
                skipped_faces += 1
                continue
            pending_faces.append(slots)

    slot_count = len(slot_to_global)
    for slots in pending_faces:
        if any(s >= slot_count or slot_to_global[s] < 0 for s in slots):
            skipped_faces += 1
            continue
        indices = [slot_to_global[s] for s in slots]
        # Fan triangulation for arbitrary polygons (triangles, quads, n-gons)
        v0 = indices[0]
        for k in range(1, len(indices) - 1):
            v1 = indices[k]
            v2 = indices[k + 1]
            if v0 != v1 and v1 != v2 and v0 != v2:
                faces_out.append((v0, v1, v2))

    if bad_vertices:
        warnings_out.append(f"Found {bad_vertices} malformed or non-finite OBJ vertex records.")
    if skipped_faces:
        warnings_out.append(f"Skipped {skipped_faces} malformed or out-of-range OBJ face records.")


def _load_obj_from_zip(
    zf: zipfile.ZipFile,
    *,
    source_label: str,
) -> Mesh3DSnapshot:
    infos = [i for i in zf.infolist() if not i.is_dir()]
    for info in infos:
        _validate_zip_member(info.filename)
    obj_members = sorted(
        (i for i in infos if i.filename.lower().endswith(".obj")),
        key=lambda i: i.filename,
    )
    if not obj_members:
        raise ValueError(f"ZIP archive {source_label!r} contains no .obj mesh files.")
    _check_zip_archive_metadata(obj_members)
    budget = _ZipByteBudget()
    verts: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []
    warnings: list[str] = []
    for info in obj_members:
        _parse_obj_lines(
            _iter_guarded_zip_lines(zf, info, budget),
            verts_out=verts,
            faces_out=faces,
            warnings_out=warnings,
        )
    return Mesh3DSnapshot(
        vertices=np.asarray(verts, dtype=np.float64).reshape(-1, 3),
        faces=np.asarray(faces, dtype=np.int64).reshape(-1, 3),
        source=source_label,
        warnings=warnings,
    )


def load_obj_mesh_snapshot(
    source: Path | str | bytes,
    *,
    source_label: str = "",
) -> Mesh3DSnapshot:
    """Parse a Wavefront ``.obj`` file, ``.zip`` archive, or in-memory bytes into a snapshot.

    ZIP inputs are validated against compression-ratio and byte-budget limits
    before streaming. Supports ``v`` vertices, arbitrary ``f`` polygon fan
    triangulation, and both positive and negative vertex indices.
    """
    if isinstance(source, (bytes, bytearray, memoryview)):
        source = bytes(source)
        label = source_label or "<memory>"
        if zipfile.is_zipfile(io.BytesIO(source)):
            try:
                with zipfile.ZipFile(io.BytesIO(source), "r") as zf:
                    return _load_obj_from_zip(zf, source_label=label)
            except zipfile.BadZipFile as exc:
                raise ValueError(f"Corrupt 3D mesh ZIP archive {label!r}: {exc}") from exc
        verts: list[tuple[float, float, float]] = []
        faces: list[tuple[int, int, int]] = []
        warnings: list[str] = []
        _parse_obj_lines(
            source.splitlines(),
            verts_out=verts,
            faces_out=faces,
            warnings_out=warnings,
        )
        return Mesh3DSnapshot(
            vertices=np.asarray(verts, dtype=np.float64).reshape(-1, 3),
            faces=np.asarray(faces, dtype=np.int64).reshape(-1, 3),
            source=label,
            warnings=warnings,
        )

    target = Path(source)
    if not target.is_file():
        raise FileNotFoundError(f"3D mesh file does not exist: {target}")
    label = source_label or str(target)

    # The reference ``audit3d.js`` writes a ZIP archive under the name ``board.obj``,
    # so the content signature, not the suffix, decides.
    if target.suffix.lower() == ".zip" or zipfile.is_zipfile(target):
        try:
            from eprjphys.core.vault_crypto import board_zip_source

            with zipfile.ZipFile(board_zip_source(target), "r") as zf:
                return _load_obj_from_zip(zf, source_label=label)
        except zipfile.BadZipFile as exc:
            raise ValueError(f"Corrupt 3D mesh ZIP archive {label!r}: {exc}") from exc

    verts = []
    faces = []
    warnings = []
    with target.open("rb") as fh:
        _parse_obj_lines(fh, verts_out=verts, faces_out=faces, warnings_out=warnings)
    return Mesh3DSnapshot(
        vertices=np.asarray(verts, dtype=np.float64).reshape(-1, 3),
        faces=np.asarray(faces, dtype=np.int64).reshape(-1, 3),
        source=label,
        warnings=warnings,
    )


def find_cached_audit3d_obj(project_path: Path | str) -> Path | None:
    """Locate a cached ``<project>/.tmp/audit3d/board.obj`` (or ``.zip``) if present.

    ``project_path`` may be the project folder, a file inside it (``.eprj3``
    index, ``.epro2``), or a ``pcb/<name>.epcb2`` document; for the latter the
    reference ``audit3d.js`` uses the grandparent folder as the project root.
    """
    target = Path(project_path)
    roots: list[Path] = []
    if target.is_file():
        roots.append(target.parent)
        if target.suffix.lower() == ".epcb2":
            roots.append(target.parent.parent)
    else:
        roots.append(target)
    for root in roots:
        audit_dir = root / ".tmp" / "audit3d"
        for name in ("board.obj", "audit3d.obj", "board.zip"):
            candidate = audit_dir / name
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
    return None


def resolve_obj_mesh_snapshot(
    *,
    obj_bytes: bytes | None = None,
    obj_path: Path | str | None = None,
    project_path: Path | str | None = None,
    refresh_3d: bool = False,
    exporter: Callable[[Path], Path | bytes] | None = None,
) -> Mesh3DSnapshot:
    """Load a 3D mesh following the 3-tier priority contract:

    1. In-memory ``obj_bytes`` (OBJ or ZIP stream from host extension bridge).
    2. Explicit ``obj_path``, else cached ``<project>/.tmp/audit3d/board.obj``
       (the cache, not the explicit path, is skipped when ``refresh_3d=True``).
    3. ``exporter(project_path)`` fallback hook (typically headless CLI export);
       raises :class:`ObjMeshExportRequiredError` if unavailable.
    """
    if obj_bytes is not None:
        return load_obj_mesh_snapshot(obj_bytes, source_label="bridge:memory")

    if obj_path is not None:
        # An explicit file is always honoured; ``refresh_3d`` only bypasses the cache.
        return load_obj_mesh_snapshot(obj_path)

    if project_path is not None and not refresh_3d:
        cached = find_cached_audit3d_obj(project_path)
        if cached is not None:
            return load_obj_mesh_snapshot(cached)

    if exporter is not None and project_path is not None:
        exported = exporter(Path(project_path))
        return load_obj_mesh_snapshot(
            exported,
            source_label="cli:export" if isinstance(exported, bytes) else str(exported),
        )

    hint = (
        f"No cached 3D OBJ found under {project_path} (.tmp/audit3d/board.obj) "
        if project_path is not None
        else "No 3D OBJ source supplied "
    )
    raise ObjMeshExportRequiredError(
        f"{hint}and no CLI 3D exporter was provided. Pass an OBJ/ZIP file, "
        "in-memory bridge bytes, or run with headless CLI export enabled."
    )


# ---------------------------------------------------------------------------
# Component anchors from ``pcb_PrimitiveComponent.getAll()`` style JSON
# ---------------------------------------------------------------------------
#
# Coordinate convention: the client API reports placement and pin coordinates in
# mil, in the same frame as the ``.epcb2`` document. ``jlc_eprj3`` maps that frame
# to IR millimetres by scaling only (``epcb2_units_to_mm``), and the reference
# ``audit3d.js`` compares the same ``mil * MIL_TO_MM`` values directly with the OBJ
# export without negating Y. Anchors therefore use ``value_mil * MIL_TO_MM`` with
# no Y flip, which keeps them in the same Y-up board frame as both the IR and
# the exported mesh. ``flip_y=True`` exists only for a payload that was taken
# from a screen-space (Y-down) source.

_LAYER_BOTTOM_TOKENS = frozenset({"2", "bottom", "bot", "b", "bottomlayer", "bottom_layer"})


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _first_key(item: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in item and item[key] is not None:
            return item[key]
    return None


def _coord_mm(item: Mapping[str, Any], axis: str, y_sign: float) -> float | None:
    """Read ``<axis>_mm`` as mm, else ``<axis>`` as mil (scaled by ``MIL_TO_MM``)."""
    sign = y_sign if axis == "y" else 1.0
    mm = _finite_float(item.get(f"{axis}_mm"))
    if mm is not None:
        return mm * sign
    mil = _finite_float(item.get(axis))
    return None if mil is None else mil * MIL_TO_MM * sign


def _side_from_layer(raw: Any) -> str:
    """Placement side; the reference treats only layer ``2`` as bottom."""
    token = str(raw if raw is not None else "").strip().lower().replace(" ", "")
    return "bottom" if token in _LAYER_BOTTOM_TOKENS else "top"


def _model_fields(item: Mapping[str, Any]) -> tuple[str, str]:
    model = _first_key(item, "model", "model3d", "model3D", "model_3d")
    if isinstance(model, Mapping):
        uuid = _first_key(model, "uuid", "modelUuid", "id")
        title = _first_key(model, "name", "title")
    elif isinstance(model, str):
        uuid, title = model, None
    else:
        uuid = _first_key(item, "model_uuid", "model3dUuid", "model_3d_uuid")
        title = _first_key(item, "model_title", "model3dTitle", "model_3d_title")
    return str(uuid or "").strip(), str(title or "").strip()


def _pad_box_mm(pad: Any, y_sign: float) -> BBox | None:
    if isinstance(pad, Mapping):
        x = _coord_mm(pad, "x", y_sign)
        y = _coord_mm(pad, "y", y_sign)
        if x is None or y is None:
            return None
        w_mm = _finite_float(pad.get("width_mm"))
        h_mm = _finite_float(pad.get("height_mm"))
        if w_mm is None:
            w_mil = _finite_float(pad.get("width"))
            w_mm = 0.0 if w_mil is None else w_mil * MIL_TO_MM
        if h_mm is None:
            h_mil = _finite_float(pad.get("height"))
            h_mm = 0.0 if h_mil is None else h_mil * MIL_TO_MM
        hw, hh = 0.5 * abs(w_mm), 0.5 * abs(h_mm)
        return (x - hw, y - hh, x + hw, y + hh)
    if isinstance(pad, Sequence) and not isinstance(pad, (str, bytes)) and len(pad) >= 2:
        x_mil, y_mil = _finite_float(pad[0]), _finite_float(pad[1])
        if x_mil is None or y_mil is None:
            return None
        x, y = x_mil * MIL_TO_MM, y_mil * MIL_TO_MM * y_sign
        return (x, y, x, y)
    return None


def _component_rows(payload: Any) -> list[Any]:
    if isinstance(payload, Mapping):
        rows = _first_key(payload, "rows", "components", "eda_components")
        return list(rows) if isinstance(rows, Sequence) and not isinstance(rows, str) else []
    if isinstance(payload, Sequence) and not isinstance(payload, (str, bytes)):
        return list(payload)
    return []


def anchors_from_eda_components(
    payload: Any,
    *,
    exported_refdes: Collection[str] | None = None,
    flip_y: bool = False,
) -> list[Component3DAnchor]:
    """Build :class:`Component3DAnchor` entries from client component JSON.

    Accepts a list of rows or a mapping with ``rows`` / ``components`` (the
    reference ``audit3d.js`` ``components.json`` shape ``{"pcb", "rows": [...]}``).
    Each row may use the reference keys ``d, layer, x, y, rot, model{uuid,name},
    pins[{x,y}]`` or the ``pcb_PrimitiveComponent`` names ``designator, rotation,
    pads[{x, y, width, height}]``. Coordinates are mil unless given as ``*_mm``.
    Pin points become zero-size pad boxes; pads with ``width``/``height`` become
    their axis-aligned box. ``exported_refdes``, when given, marks every other
    component with a model as ``exported=False``. Rows without a designator or
    with a non-finite origin are skipped. Output is sorted by refdes.
    """
    y_sign = -1.0 if flip_y else 1.0
    exported_set = {str(r) for r in exported_refdes} if exported_refdes is not None else None
    anchors: dict[str, Component3DAnchor] = {}
    for row in _component_rows(payload):
        if not isinstance(row, Mapping):
            continue
        refdes = str(_first_key(row, "d", "designator", "refdes") or "").strip()
        if not refdes or refdes in anchors:
            continue
        x = _coord_mm(row, "x", y_sign)
        y = _coord_mm(row, "y", y_sign)
        if x is None or y is None:
            continue
        angle = _finite_float(_first_key(row, "rot", "rotation", "angle_deg")) or 0.0
        uuid, title = _model_fields(row)
        raw_pads = _first_key(row, "pins", "pads")
        boxes: list[BBox] = []
        if isinstance(raw_pads, Sequence) and not isinstance(raw_pads, (str, bytes)):
            for pad in raw_pads:
                box = _pad_box_mm(pad, y_sign)
                if box is not None:
                    boxes.append(box)
        if exported_set is not None:
            exported = refdes in exported_set
        else:
            flag = row.get("exported", True)
            if isinstance(flag, str):
                exported = flag.strip().lower() not in {"false", "0", "no", "off", ""}
            else:
                exported = bool(flag)
        attributes: dict[str, Any] = {}
        footprint = _first_key(row, "fp", "footprint")
        if isinstance(footprint, Mapping):
            footprint = footprint.get("name") or footprint.get("title")
        if footprint:
            attributes["footprint"] = str(footprint)
        anchors[refdes] = Component3DAnchor(
            refdes=refdes,
            layer=_side_from_layer(_first_key(row, "layer", "side")),
            x_mm=x,
            y_mm=y,
            angle_deg=angle,
            pad_boxes_mm=tuple(boxes),
            model_uuid=uuid,
            model_title=title,
            exported=exported,
            attributes=attributes,
        )
    return [anchors[k] for k in sorted(anchors)]


__all__ = [
    "ObjMeshExportRequiredError",
    "anchors_from_eda_components",
    "find_cached_audit3d_obj",
    "load_obj_mesh_snapshot",
    "resolve_obj_mesh_snapshot",
]
