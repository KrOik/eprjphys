"""Tests for the guarded Wavefront OBJ loader and EDA component anchor builder."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import numpy as np
import pytest

from eprjphys.adapters import jlc_eprj3
from eprjphys.adapters.obj_mesh_loader import (
    ObjMeshExportRequiredError,
    anchors_from_eda_components,
    find_cached_audit3d_obj,
    load_obj_mesh_snapshot,
    resolve_obj_mesh_snapshot,
)
from eprjphys.core.units import MIL_TO_MM

QUAD_OBJ = b"""# unit quad
o part
v 0 0 0
v 1 0 0
v 1 1 0
v 0 1 0
vt 0 0
vn 0 0 1
f 1/1/1 2/1/1 3/1/1 4/1/1
"""

NEG_OBJ = b"v 0 0 0\nv 2 0 0\nv 0 2 0\nf -3 -2 -1\n"


def _zip_bytes(members: dict[str, bytes], *, compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_quad_fan_triangulation_and_ignored_records() -> None:
    mesh = load_obj_mesh_snapshot(QUAD_OBJ)
    assert mesh.vertex_count == 4
    assert mesh.faces.tolist() == [[0, 1, 2], [0, 2, 3]]
    assert mesh.source == "<memory>"
    assert mesh.vertices.dtype == np.float64


def test_negative_indices_resolve_relative_to_file() -> None:
    mesh = load_obj_mesh_snapshot(NEG_OBJ)
    assert mesh.faces.tolist() == [[0, 1, 2]]


def test_pentagon_fan_and_malformed_faces_warn() -> None:
    data = b"v 0 0 0\nv 1 0 0\nv 2 1 0\nv 1 2 0\nv 0 1 0\nf 1 2 3 4 5\nf 1 2 9\nf 0 1 2\n"
    mesh = load_obj_mesh_snapshot(data)
    assert mesh.faces.tolist() == [[0, 1, 2], [0, 2, 3], [0, 3, 4]]
    assert mesh.warnings and "Skipped 2" in mesh.warnings[0]


def test_zip_with_multiple_obj_members_offsets_indices() -> None:
    payload = _zip_bytes({"b.obj": NEG_OBJ, "a.obj": QUAD_OBJ, "readme.txt": b"x"})
    mesh = load_obj_mesh_snapshot(payload, source_label="bridge")
    # Members are read in sorted name order: a.obj (4 verts) then b.obj (3 verts).
    assert mesh.vertex_count == 7
    assert mesh.faces.tolist() == [[0, 1, 2], [0, 2, 3], [4, 5, 6]]
    assert mesh.source == "bridge"


def test_zip_without_obj_rejected() -> None:
    with pytest.raises(ValueError, match="no .obj"):
        load_obj_mesh_snapshot(_zip_bytes({"x.txt": b"hi"}))


def test_zip_slip_member_rejected() -> None:
    with pytest.raises(ValueError):
        load_obj_mesh_snapshot(_zip_bytes({"../evil.obj": NEG_OBJ}))


def test_zip_bomb_ratio_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jlc_eprj3, "_ZIP_RATIO_MIN_BYTES", 16)
    monkeypatch.setattr(jlc_eprj3, "MAX_ZIP_COMPRESSION_RATIO", 2.0)
    bomb = b"v 0 0 0\n" * 4096
    with pytest.raises(ValueError, match="Zip-bomb guard"):
        load_obj_mesh_snapshot(_zip_bytes({"board.obj": bomb}))


def test_path_loading_and_missing_file(tmp_path: Path) -> None:
    obj = tmp_path / "m.obj"
    obj.write_bytes(QUAD_OBJ)
    mesh = load_obj_mesh_snapshot(obj)
    assert mesh.face_count == 2
    assert mesh.source == str(obj)
    zp = tmp_path / "m.zip"
    zp.write_bytes(_zip_bytes({"m.obj": QUAD_OBJ}))
    assert load_obj_mesh_snapshot(zp).face_count == 2
    with pytest.raises(FileNotFoundError):
        load_obj_mesh_snapshot(tmp_path / "missing.obj")


def _project_with_cache(tmp_path: Path) -> Path:
    project = tmp_path / "board.eprj3"
    project.write_bytes(b"stub")
    cache = tmp_path / ".tmp" / "audit3d"
    cache.mkdir(parents=True)
    (cache / "board.obj").write_bytes(QUAD_OBJ)
    return project


def test_find_cached_audit3d_obj(tmp_path: Path) -> None:
    assert find_cached_audit3d_obj(tmp_path) is None
    project = _project_with_cache(tmp_path)
    expected = tmp_path / ".tmp" / "audit3d" / "board.obj"
    assert find_cached_audit3d_obj(project) == expected
    assert find_cached_audit3d_obj(tmp_path) == expected


def test_resolve_priority_bytes_then_cache_then_exporter(tmp_path: Path) -> None:
    project = _project_with_cache(tmp_path)
    calls: list[Path] = []

    def exporter(p: Path) -> bytes:
        calls.append(p)
        return NEG_OBJ

    by_bytes = resolve_obj_mesh_snapshot(obj_bytes=NEG_OBJ, project_path=project, exporter=exporter)
    assert by_bytes.source == "bridge:memory" and by_bytes.face_count == 1

    cached = resolve_obj_mesh_snapshot(project_path=project, exporter=exporter)
    assert cached.face_count == 2 and calls == []

    refreshed = resolve_obj_mesh_snapshot(project_path=project, refresh_3d=True, exporter=exporter)
    assert refreshed.face_count == 1 and refreshed.source == "cli:export"
    assert calls == [project]


def test_resolve_explicit_path_beats_refresh(tmp_path: Path) -> None:
    obj = tmp_path / "explicit.obj"
    obj.write_bytes(NEG_OBJ)
    mesh = resolve_obj_mesh_snapshot(obj_path=obj, refresh_3d=True)
    assert mesh.face_count == 1


def test_resolve_without_source_raises(tmp_path: Path) -> None:
    with pytest.raises(ObjMeshExportRequiredError):
        resolve_obj_mesh_snapshot(project_path=tmp_path)
    with pytest.raises(ObjMeshExportRequiredError):
        resolve_obj_mesh_snapshot()


def test_anchors_from_reference_components_json() -> None:
    payload = {
        "pcb": "PCB1",
        "rows": [
            {
                "d": "U1",
                "layer": 1,
                "x": 1000,
                "y": 500,
                "rot": 90,
                "fp": "SOIC-8",
                "model": {"uuid": "abc", "name": "SOIC8_3D"},
                "pins": [{"x": 950, "y": 500}, {"x": 1050, "y": 520}, {"x": "nan", "y": 0}],
            },
            {"d": "TP1", "layer": 2, "x": 0, "y": -100, "model": None, "pins": []},
            {"d": "", "x": 0, "y": 0},
            {"d": "BAD", "x": None, "y": 0},
        ],
    }
    anchors = anchors_from_eda_components(payload)
    assert [a.refdes for a in anchors] == ["TP1", "U1"]
    tp1, u1 = anchors
    assert tp1.layer == "bottom" and not tp1.has_model
    assert tp1.y_mm == pytest.approx(-100 * MIL_TO_MM)
    assert u1.layer == "top" and u1.has_model and u1.model_title == "SOIC8_3D"
    assert u1.x_mm == pytest.approx(25.4) and u1.y_mm == pytest.approx(12.7)
    assert u1.angle_deg == 90.0
    assert u1.attributes == {"footprint": "SOIC-8"}
    assert len(u1.pad_boxes_mm) == 2
    assert u1.pad_boxes_mm[0] == pytest.approx((24.13, 12.7, 24.13, 12.7))


def test_anchors_from_primitive_component_shape_and_flags() -> None:
    rows = [
        {
            "designator": "C1",
            "layer": "BOTTOM",
            "x_mm": 3.0,
            "y_mm": 4.0,
            "rotation": 180,
            "model_uuid": "m1",
            "pads": [{"x_mm": 2.5, "y_mm": 4.0, "width_mm": 0.6, "height_mm": 0.4}],
        },
        {
            "designator": "R1",
            "x": 0,
            "y": 100,
            "model3dUuid": "m2",
            "pads": [{"x": 0, "y": 100, "width": 20, "height": 10}],
        },
    ]
    anchors = anchors_from_eda_components(rows, exported_refdes={"C1"}, flip_y=True)
    c1, r1 = anchors
    assert c1.layer == "bottom" and c1.exported
    assert c1.y_mm == pytest.approx(-4.0)
    assert c1.pad_boxes_mm[0] == pytest.approx((2.2, -4.2, 2.8, -3.8))
    assert not r1.exported and r1.model_uuid == "m2"
    w, h = 20 * MIL_TO_MM, 10 * MIL_TO_MM
    assert r1.pad_boxes_mm[0] == pytest.approx((-w / 2, -2.54 - h / 2, w / 2, -2.54 + h / 2))


def test_anchors_ignore_garbage_payloads() -> None:
    assert anchors_from_eda_components(None) == []
    assert anchors_from_eda_components("U1") == []
    assert anchors_from_eda_components({"components": [1, "x"]}) == []


def test_malformed_vertex_keeps_index_slot() -> None:
    # Reference audit3d.js pushes NaN for a bad ``v`` line, so OBJ indices after it
    # must not shift; faces using the bad vertex are dropped, not filled with NaN.
    data = b"v 0 0 0\nv bad 0 0\nv 1 0 0\nv 0 1 0\nv 1 1 nan\nf 1 3 4\nf 1 2 3\nf 3 4 5\n"
    mesh = load_obj_mesh_snapshot(data)
    assert mesh.vertex_count == 3
    assert mesh.faces.tolist() == [[0, 1, 2]]
    assert np.isfinite(mesh.vertices).all()
    assert any("2 malformed" in w for w in mesh.warnings)
    assert any("Skipped 2" in w for w in mesh.warnings)


def test_forward_reference_and_bom_and_crlf() -> None:
    data = b"\xef\xbb\xbfv 0 0 0\r\nf 1 2 3\r\nv 1 0 0\r\nv 0 1 0\r\n"
    mesh = load_obj_mesh_snapshot(data)
    assert mesh.vertex_count == 3
    assert mesh.faces.tolist() == [[0, 1, 2]]
    assert mesh.warnings == []


def test_negative_index_is_per_member_in_zip() -> None:
    payload = _zip_bytes({"a.obj": NEG_OBJ, "b.obj": NEG_OBJ})
    mesh = load_obj_mesh_snapshot(payload)
    assert mesh.faces.tolist() == [[0, 1, 2], [3, 4, 5]]


def test_negative_index_before_vertices_is_skipped() -> None:
    mesh = load_obj_mesh_snapshot(b"v 0 0 0\nf -1 -2 -3\nv 1 0 0\nv 0 1 0\n")
    assert mesh.face_count == 0
    assert mesh.warnings and "Skipped 1" in mesh.warnings[0]


def test_degenerate_fan_triangles_dropped() -> None:
    mesh = load_obj_mesh_snapshot(b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 2 3\n")
    assert mesh.faces.tolist() == [[0, 1, 2]]


def test_coordinates_are_not_scaled_or_flipped() -> None:
    mesh = load_obj_mesh_snapshot(b"v 12.5 -3.25 1.6\nv 13 -3 1.6\nv 12 -4 2\nf 1 2 3\n")
    assert mesh.vertices[0].tolist() == [12.5, -3.25, 1.6]


def test_reference_board_obj_is_zip_despite_suffix(tmp_path: Path) -> None:
    # audit3d.js writes the get3DFile ZIP to ``.tmp/audit3d/board.obj``.
    project = tmp_path / "proj.eprj3"
    project.write_bytes(b"stub")
    cache = tmp_path / ".tmp" / "audit3d"
    cache.mkdir(parents=True)
    (cache / "board.obj").write_bytes(
        _zip_bytes({"Parts/U1.obj": QUAD_OBJ, "Parts/U2.obj": NEG_OBJ})
    )
    mesh = resolve_obj_mesh_snapshot(project_path=project)
    assert mesh.vertex_count == 7 and mesh.face_count == 3
    assert mesh.source == str(cache / "board.obj")


def test_cache_found_from_epcb2_document(tmp_path: Path) -> None:
    pcb = tmp_path / "pcb" / "main.epcb2"
    pcb.parent.mkdir()
    pcb.write_bytes(b"stub")
    cache = tmp_path / ".tmp" / "audit3d"
    cache.mkdir(parents=True)
    (cache / "board.obj").write_bytes(QUAD_OBJ)
    assert find_cached_audit3d_obj(pcb) == cache / "board.obj"


def test_empty_cache_file_ignored_and_exporter_path_result(tmp_path: Path) -> None:
    cache = tmp_path / ".tmp" / "audit3d"
    cache.mkdir(parents=True)
    (cache / "board.obj").write_bytes(b"")
    assert find_cached_audit3d_obj(tmp_path) is None
    out = tmp_path / "exported.obj"
    out.write_bytes(QUAD_OBJ)
    mesh = resolve_obj_mesh_snapshot(project_path=tmp_path, exporter=lambda _p: out)
    assert mesh.face_count == 2 and mesh.source == str(out)


def test_corrupt_zip_raises_value_error(tmp_path: Path) -> None:
    good = _zip_bytes({"m.obj": QUAD_OBJ})
    bad = tmp_path / "bad.zip"
    bad.write_bytes(good[:10] + b"\x00" * 20 + good[30:])
    with pytest.raises(ValueError):
        load_obj_mesh_snapshot(bad)


def test_exported_flag_strings() -> None:
    rows = [
        {"d": "U1", "x": 0, "y": 0, "model": {"uuid": "a"}, "exported": "false"},
        {"d": "U2", "x": 0, "y": 0, "model": {"uuid": "b"}},
    ]
    u1, u2 = anchors_from_eda_components(rows)
    assert not u1.exported and u2.exported
